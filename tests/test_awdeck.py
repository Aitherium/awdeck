"""Tests for awdeck — the behaviour that exists because of a real incident.

The load-bearing test is `test_refuses_silent_downgrade`: on 2026-09-19 a render
fell back to a desktop speech synthesiser while the voice plane was healthy, and
nothing failed. That must now raise.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from awdeck import narrate  # noqa: E402
from awdeck.narrate import FALLBACK, PLANE, NarrationPath, synthesize  # noqa: E402
from awdeck.render import render_frame  # noqa: E402


class TestNarrationPath:
    def test_silent_downgrade_is_fallback_while_reachable(self):
        n = NarrationPath(FALLBACK, "sapi", "windows-sapi", plane_reachable=True)
        assert n.is_silent_downgrade

    def test_honest_fallback_is_not_a_downgrade(self):
        n = NarrationPath(FALLBACK, "sapi", "windows-sapi", plane_reachable=False)
        assert not n.is_silent_downgrade

    def test_plane_render_is_never_a_downgrade(self):
        n = NarrationPath(PLANE, "onyx", "awvoice:x", plane_reachable=True)
        assert not n.is_silent_downgrade

    def test_voice_substitution_is_detected(self):
        n = NarrationPath(PLANE, "onyx", "awvoice:x", True, voice_served="en-GB-SoniaNeural")
        assert n.voice_substituted

    def test_no_substitution_when_served_matches(self):
        n = NarrationPath(PLANE, "onyx", "awvoice:x", True, voice_served="onyx")
        assert not n.voice_substituted

    def test_as_dict_carries_the_auditable_fields(self):
        n = NarrationPath(PLANE, "onyx", "awvoice:x", True, voice_served="sonia")
        d = n.as_dict()
        for key in ("path", "voice", "voice_served", "provider", "plane_reachable"):
            assert key in d


class TestFailClosed:
    def test_refuses_silent_downgrade(self, tmp_path, monkeypatch):
        """Plane reachable, synthesis fails: raise rather than quietly degrade."""
        monkeypatch.setattr(narrate, "tts_url", lambda env=None: "http://voice/synthesize")
        monkeypatch.setattr(narrate, "probe_plane", lambda url, timeout=4.0: True)

        def boom(text, out, voice):
            raise RuntimeError("stream closed")

        monkeypatch.setattr(narrate, "_synthesize_plane", boom)

        with pytest.raises(RuntimeError, match="Refusing to silently downgrade"):
            synthesize("hello", tmp_path / "a.mp3", allow_fallback=False)

    def test_refuses_when_plane_unreachable_and_no_fallback(self, tmp_path, monkeypatch):
        monkeypatch.setattr(narrate, "tts_url", lambda env=None: None)
        monkeypatch.setattr(narrate, "probe_plane", lambda url, timeout=4.0: False)

        with pytest.raises(RuntimeError, match="fallback not allowed"):
            synthesize("hello", tmp_path / "a.mp3", allow_fallback=False)

    def test_records_the_downgrade_when_explicitly_allowed(self, tmp_path, monkeypatch):
        monkeypatch.setattr(narrate, "tts_url", lambda env=None: None)
        monkeypatch.setattr(narrate, "probe_plane", lambda url, timeout=4.0: False)
        monkeypatch.setattr(
            narrate, "_synthesize_local", lambda t, o, v: Path(o).write_bytes(b"\x00")
        )

        got = synthesize("hello", tmp_path / "a.wav", allow_fallback=True)
        assert got.path == FALLBACK
        assert got.plane_reachable is False
        assert not got.is_silent_downgrade


class TestPlaneSynthesis:
    def test_rejects_a_path_only_response(self, tmp_path, monkeypatch):
        """Bytes travel, paths do not — a path-only answer must raise, not write."""
        import io
        import urllib.request

        body = json.dumps({
            "success": True, "audio_base64": None,
            "audio_path": "/data/voice/x.mp3", "voice": "en-GB-SoniaNeural",
        }).encode()

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setenv("AWVOICE_TTS_URL", "http://voice/synthesize")
        monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Resp(body))

        with pytest.raises(RuntimeError, match="no audio_base64"):
            narrate._synthesize_plane("hi", tmp_path / "a.mp3", "onyx")

    def test_returns_the_voice_actually_served(self, tmp_path, monkeypatch):
        import base64
        import io
        import urllib.request

        body = json.dumps({
            "success": True,
            "audio_base64": base64.b64encode(b"ID3audio").decode(),
            "voice": "en-GB-SoniaNeural",
        }).encode()

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setenv("AWVOICE_TTS_URL", "http://voice/synthesize")
        monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Resp(body))

        out = tmp_path / "a.mp3"
        served = narrate._synthesize_plane("hi", out, "onyx")
        assert served == "en-GB-SoniaNeural"
        assert out.read_bytes() == b"ID3audio"


class TestProbe:
    def test_no_url_is_not_reachable(self):
        assert narrate.probe_plane(None) is False

    def test_a_4xx_counts_as_reachable(self, monkeypatch):
        """Something answered. That is the distinction the incident turned on."""
        import urllib.error
        import urllib.request

        def raise_405(*a, **k):
            raise urllib.error.HTTPError("u", 405, "Method Not Allowed", {}, None)

        monkeypatch.setattr(urllib.request, "urlopen", raise_405)
        assert narrate.probe_plane("http://voice/synthesize") is True


class TestAggregate:
    """A deck verdict must be worst-case across slides, never just the last one.

    Found by an adversarial audit on 2026-09-19: `render()` overwrote a single
    `narration` variable each slide, so a deck where slide 3 degraded and slide 15
    did not reported `path: "plane"` and sailed past MNP003 — a hole in the one
    guarantee the manifest exists to give.
    """

    def test_one_degraded_slide_poisons_the_deck(self):
        from awdeck.render import aggregate

        tracks = [
            NarrationPath(PLANE, "onyx", "p", True, voice_served="sonia"),
            NarrationPath(FALLBACK, "sapi", "windows-sapi", True),
            NarrationPath(PLANE, "onyx", "p", True, voice_served="sonia"),
        ]
        got = aggregate(tracks)
        assert got["path"] == FALLBACK
        assert got["plane_reachable"] is True  # so MNP003 fires
        assert got["slides_degraded"] == 1
        assert got["slides_narrated"] == 3

    def test_an_all_plane_deck_stays_plane(self):
        from awdeck.render import aggregate

        got = aggregate([NarrationPath(PLANE, "onyx", "p", True, voice_served="sonia")] * 3)
        assert got["path"] == PLANE
        assert got["slides_degraded"] == 0

    def test_reachable_is_true_if_the_plane_was_up_at_any_point(self):
        """Plane up for slide 1, down by slide 2: the fallback is still a downgrade."""
        from awdeck.render import aggregate

        got = aggregate([
            NarrationPath(PLANE, "onyx", "p", True, voice_served="sonia"),
            NarrationPath(FALLBACK, "sapi", "windows-sapi", False),
        ])
        assert got["path"] == FALLBACK
        assert got["plane_reachable"] is True

    def test_mixed_voices_are_all_recorded(self):
        from awdeck.render import aggregate

        got = aggregate([
            NarrationPath(PLANE, "onyx", "p", True, voice_served="sonia"),
            NarrationPath(PLANE, "onyx", "p", True, voice_served="ryan"),
        ])
        assert got["voices_served"] == ["ryan", "sonia"]

    def test_no_tracks_is_an_empty_verdict_not_a_pass(self):
        from awdeck.render import aggregate

        assert aggregate([]) == {}


@pytest.mark.skipif(sys.platform != "win32", reason="frame fonts are Windows Segoe UI")
class TestFrames:
    @pytest.mark.parametrize("slide", [
        {"layout": "title", "title": "T", "subtitle": "s"},
        {"layout": "bullets", "title": "T", "bullets": ["a", "b"]},
        {"layout": "quote", "title": "T", "quote": "q"},
    ])
    def test_each_layout_renders_full_frame(self, tmp_path, slide):
        from PIL import Image

        out = tmp_path / "f.png"
        render_frame(slide, out)
        assert Image.open(out).size == (1920, 1080)
