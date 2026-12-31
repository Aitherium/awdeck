"""Narration with a PREFERRED plane and an honest fallback.

The whole point of this module is the thing that went wrong on 2026-09-19: a
session hit one long-job transport failure, concluded "the fleet is down", and
silently narrated a video with a 2010-era Windows SAPI voice while the voice
plane was healthy the entire time. Nothing recorded that choice, so nothing
could catch it.

So: every synthesis records WHICH path produced it and whether the plane was
reachable at the time. `check_media_narration_plane.py` fails the build when a
fallback was taken while the plane answered.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

PLANE = "plane"
FALLBACK = "local-fallback"

DEFAULT_PROBE_TIMEOUT = 4.0


@dataclass
class NarrationPath:
    """How a narration track was produced, and what was true when it was."""

    path: str
    voice: str
    provider: str
    plane_reachable: bool
    voice_served: str = ""
    checked_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    detail: str = ""

    @property
    def is_silent_downgrade(self) -> bool:
        """A fallback taken while the plane was answering. The defect."""
        return self.path == FALLBACK and self.plane_reachable

    @property
    def voice_substituted(self) -> bool:
        """Asked for one voice, got another, and nothing said so."""
        return bool(self.voice_served) and self.voice_served != self.voice

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "voice": self.voice,
            "voice_served": self.voice_served,
            "provider": self.provider,
            "plane_reachable": self.plane_reachable,
            "checked_at": self.checked_at,
            "detail": self.detail,
        }


def tts_url(environment: dict[str, str] | None = None) -> str | None:
    env = environment if environment is not None else os.environ
    return env.get("AWVOICE_TTS_URL") or None


def _is_http_url(url: str | None) -> bool:
    if not url:
        return False
    from urllib.parse import urlparse

    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def probe_plane(url: str | None, timeout: float = DEFAULT_PROBE_TIMEOUT) -> bool:
    """Is the voice plane answering RIGHT NOW?

    Deliberately cheap and deliberately separate from synthesis: the failure we
    are guarding against is concluding "unreachable" from an unrelated error.
    """
    if not _is_http_url(url):
        return False
    try:
        req = urllib.request.Request(url, method="OPTIONS")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status < 500
    except urllib.error.HTTPError as exc:
        # A 4xx means something answered. That is reachable.
        return exc.code < 500
    except Exception:
        return False


def _synthesize_plane(text: str, out: Path, voice: str, url: str | None = None) -> str:
    """POST to the voice plane, write bytes, return the voice it ACTUALLY served.

    `return_base64` matters: the service otherwise answers with a path inside its
    own container, and the caller shares no filesystem with it. Bytes travel,
    paths do not.

    The returned voice is not decoration. Measured 2026-09-19: `/voice/synthesize`
    declares a `voice` parameter and serves `en-GB-SoniaNeural` whatever you ask
    for, so the only way to know what you got is to read it back.
    """
    import base64  # noqa: PLC0415
    import binascii  # noqa: PLC0415
    import json  # noqa: PLC0415

    url = url or tts_url()
    if not _is_http_url(url):
        raise RuntimeError(f"voice plane URL must be http(s), got {url!r}")
    payload = json.dumps({
        "text": text,
        "voice": voice,
        "format": "mp3",
        "return_base64": True,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    api_key = (os.environ.get("AWVOICE_API_KEY") or "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=120) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError(f"voice plane returned invalid JSON: {exc}") from exc
    if not isinstance(body, dict) or not body.get("success"):
        err = body.get("error") if isinstance(body, dict) else "non-object response"
        raise RuntimeError(f"voice plane refused: {err!r}")
    b64 = body.get("audio_base64")
    if not b64:
        raise RuntimeError(
            "voice plane returned no audio_base64 — it answered with a path "
            f"({body.get('audio_path')!r}) this process cannot read"
        )
    try:
        audio_bytes = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError, TypeError) as exc:
        raise RuntimeError(f"voice plane returned invalid audio_base64: {exc}") from exc
    out.write_bytes(audio_bytes)
    return body.get("voice") or voice


def _synthesize_local(text: str, out: Path, voice: str) -> None:
    """Windows SAPI. The last resort, never the default."""
    if sys.platform != "win32":
        raise RuntimeError("no local TTS fallback on this platform")
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.SetOutputToWaveFile($env:AWDECK_OUT_PATH); "
        "$s.Speak([Console]::In.ReadToEnd()); "
        "$s.Dispose()"
    )
    env = {**os.environ, "AWDECK_OUT_PATH": str(out)}
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        input=text.encode("utf-8"),
        env=env,
        check=True,
    )


def synthesize(
    text: str,
    out: Path,
    voice: str = "onyx",
    *,
    allow_fallback: bool = False,
    environment: dict[str, str] | None = None,
) -> NarrationPath:
    """Speak `text` into `out`, preferring the plane.

    `allow_fallback` is OFF by default on purpose. A caller that wants the
    degraded voice has to say so, and the manifest records that it happened.
    """
    url = tts_url(environment)
    reachable = probe_plane(url)

    if reachable:
        try:
            served = _synthesize_plane(text, out, voice, url)
            return NarrationPath(PLANE, voice, f"awvoice:{url}", True, voice_served=served)
        except Exception as exc:  # plane answered the probe then failed the call
            if not allow_fallback:
                raise RuntimeError(
                    f"voice plane reachable at {url} but synthesis failed: {exc}. "
                    "Refusing to silently downgrade; pass allow_fallback=True to override."
                ) from exc
            _synthesize_local(text, out, voice)
            return NarrationPath(
                FALLBACK, voice, "windows-sapi", True,
                detail=f"plane reachable but synthesis raised: {exc}",
            )

    if not allow_fallback:
        raise RuntimeError(
            f"voice plane unreachable (AWVOICE_TTS_URL={url!r}) and fallback not allowed. "
            "Fix the plane, or pass allow_fallback=True and accept a recorded downgrade."
        )
    _synthesize_local(text, out, voice)
    return NarrationPath(
        FALLBACK, voice, "windows-sapi", False,
        detail="plane did not answer the probe",
    )


def have_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None
