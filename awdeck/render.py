"""Slides JSON -> frames -> narrated mp4, with a manifest that records the truth.

The manifest (`<name>.deck.json`) is the point. A rendered video looks identical
whether it was narrated by the voice plane or by a 2010-era speech synthesiser,
so the artifact alone cannot be audited. The sidecar can.
"""

from __future__ import annotations

import json
import os
import subprocess
import wave
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .narrate import FALLBACK, PLANE, NarrationPath, have_ffmpeg, synthesize

W, H = 1920, 1080
BG = (13, 17, 23)
FG = (230, 237, 243)
DIM = (139, 148, 158)
ACCENT = (79, 142, 247)

# Fonts are resolved across platforms, not pinned to one. The first version
# hardcoded C:/Windows/Fonts and the frame tests skipped on non-win32, so a
# brick advertised as pip-installable would have raised OSError on the first
# slide for every Linux and macOS user, with CI structurally unable to see it.
_DEFAULT_FONT_DIRS = (
    Path("C:/Windows/Fonts"),
    Path("/usr/share/fonts"),
    Path("/usr/local/share/fonts"),
    Path.home() / ".fonts",
    Path("/Library/Fonts"),
    Path("/System/Library/Fonts"),
)
_FONT_CANDIDATES = {
    "bold": ["segoeuib.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "Arial Bold.ttf"],
    "body": ["segoeui.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf", "Arial.ttf"],
    "italic": [
        "segoeuii.ttf",
        "DejaVuSans-Oblique.ttf",
        "LiberationSans-Italic.ttf",
        "Arial Italic.ttf",
    ],
}


def _font_dirs(override: str = "") -> tuple[Path, ...]:
    if override:
        return (Path(override),)
    return _DEFAULT_FONT_DIRS


@lru_cache(maxsize=None)
def _font_path_for(kind: str, override: str) -> str:
    dirs = _font_dirs(override)
    for name in _FONT_CANDIDATES[kind]:
        for d in dirs:
            hit = d / name
            if hit.exists():
                return str(hit)
            # Linux nests fonts (…/truetype/dejavu/DejaVuSans.ttf)
            if d.is_dir():
                found = next(iter(sorted(d.rglob(name))), None)
                if found is not None:
                    return str(found)
    raise RuntimeError(
        f"awdeck: no {kind} font found. Tried {_FONT_CANDIDATES[kind]} under "
        f"{[str(d) for d in dirs]}. Set AWDECK_FONT_DIR to a directory "
        "containing a TrueType face."
    )


def _font_path(kind: str) -> str:
    return _font_path_for(kind, os.environ.get("AWDECK_FONT_DIR") or "")


def _font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(_font_path(kind), size)


def _wrap(draw, text: str, fnt, max_w: int) -> list[str]:
    lines: list[str] = []
    cur = ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if draw.textlength(trial, font=fnt) <= max_w:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def _draw_title(d, slide) -> None:
    fnt = _font("bold", 86)
    lines = _wrap(d, str(slide.get("title", "")), fnt, W - 320)
    y = H // 2 - (len(lines) * 104) // 2 - 40
    for ln in lines:
        d.text(((W - d.textlength(ln, font=fnt)) / 2, y), ln, font=fnt, fill=FG)
        y += 104
    d.rectangle([W // 2 - 90, y + 26, W // 2 + 90, y + 32], fill=ACCENT)
    if slide.get("subtitle"):
        sf = _font("body", 40)
        for ln in _wrap(d, str(slide["subtitle"]), sf, W - 480):
            d.text(((W - d.textlength(ln, font=sf)) / 2, y + 78), ln, font=sf, fill=DIM)
            y += 54


def _draw_bullets(d, slide) -> None:
    tf = _font("bold", 64)
    x0, y = 150, 150
    for ln in _wrap(d, str(slide.get("title", "")), tf, W - 300):
        d.text((x0, y), ln, font=tf, fill=FG)
        y += 78
    d.rectangle([x0, y + 16, x0 + 130, y + 23], fill=ACCENT)
    y += 92

    bullets = slide.get("bullets", [])
    bf = _font("body", 44 if len(bullets) <= 5 else 40)
    gap = 96 if len(bullets) <= 5 else 84
    for b in bullets:
        d.ellipse([x0 + 6, y + 20, x0 + 24, y + 38], fill=ACCENT)
        for i, ln in enumerate(_wrap(d, str(b), bf, W - 420)):
            d.text((x0 + 56, y), ln, font=bf, fill=FG if i == 0 else DIM)
            y += 56
        y += gap - 56


def _draw_quote(d, slide) -> None:
    d.rectangle([150, 300, 162, H - 300], fill=ACCENT)
    qf = _font("italic", 62)
    lines = _wrap(d, str(slide.get("quote", "")), qf, W - 480)
    y = H // 2 - (len(lines) * 84) // 2 - 30
    for ln in lines:
        d.text((220, y), ln, font=qf, fill=FG)
        y += 84
    d.text((220, y + 40), str(slide.get("title", "")), font=_font("body", 36), fill=DIM)


_LAYOUTS = {"title": _draw_title, "quote": _draw_quote, "bullets": _draw_bullets}


def render_frame(slide: dict, path: Path) -> None:
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    _LAYOUTS.get(slide.get("layout", "bullets"), _draw_bullets)(draw, slide)
    img.save(path)


def _is_wav_file(path: Path) -> bool:
    if path.suffix.lower() == ".wav":
        return True
    try:
        with path.open("rb") as fh:
            head = fh.read(12)
        return len(head) == 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    except OSError:
        return False


def _audio_seconds(path: Path) -> float:
    if _is_wav_file(path):
        with wave.open(str(path), "rb") as w:
            return w.getnframes() / float(w.getframerate())
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return float(out.stdout.strip())


def _concat_line(p: Path) -> str:
    """One ffmpeg concat-demuxer entry, with a literal quote escaped.

    The demuxer ends a single-quoted token at the first `'`, so a path
    containing one (`/out/dave's talk/`) silently truncates into a different
    filename. The escape is: close, emit an escaped quote, reopen.
    """
    raw = p.as_posix()
    if "\n" in raw or "\r" in raw:
        raise ValueError(f"awdeck: concat path cannot contain newlines: {raw!r}")
    escaped = raw.replace("'", "'\\''")
    return f"file '{escaped}'\n"


def aggregate(tracks: list[NarrationPath]) -> dict:
    """Collapse per-slide narration into ONE honest verdict for the whole deck.

    Worst-case wins. A deck is only `plane` if EVERY slide was narrated by the
    plane: recording just the last slide's path would let slide 3 degrade while
    slide 15 succeeded, and the manifest would say `plane` with the gate green —
    a hole in the exact guarantee this file exists to provide.
    """
    if not tracks:
        return {}
    degraded = [t for t in tracks if t.path == FALLBACK]
    worst = degraded[0] if degraded else tracks[0]
    served = sorted({t.voice_served for t in tracks if t.voice_served})

    out = worst.as_dict()
    out["path"] = FALLBACK if degraded else PLANE
    # reachable = was the plane up at ANY point? If it was, every fallback here
    # is a silent downgrade and MNP003 must fire.
    out["plane_reachable"] = any(t.plane_reachable for t in tracks)
    out["voices_served"] = served
    out["voice_served"] = served[0] if len(served) == 1 else ",".join(served)
    out["slides_narrated"] = len(tracks)
    out["slides_degraded"] = len(degraded)
    return out


def render(
    slides_path: Path,
    out_path: Path,
    *,
    voice: str = "onyx",
    allow_fallback: bool = False,
    workdir: Path | None = None,
) -> dict:
    """Render the deck. Returns the manifest dict (also written beside the mp4)."""
    if not have_ffmpeg():
        raise RuntimeError("ffmpeg not found on PATH")

    slides = json.loads(slides_path.read_text(encoding="utf-8"))
    if not isinstance(slides, list) or not slides:
        raise RuntimeError("slides outline must be a non-empty JSON list")
    work = workdir or out_path.parent / f".{out_path.stem}-work"
    work.mkdir(parents=True, exist_ok=True)

    clips: list[Path] = []
    tracks: list[NarrationPath] = []

    for i, slide in enumerate(slides):
        png = work / f"s{i:02d}.png"
        audio = work / f"s{i:02d}.mp3"
        clip = work / f"s{i:02d}.mp4"

        render_frame(slide, png)
        tracks.append(
            synthesize(
                slide.get("notes", slide.get("title", "")),
                audio,
                voice=voice,
                allow_fallback=allow_fallback,
            )
        )
        dur = _audio_seconds(audio) + 0.7

        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error",
             "-loop", "1", "-i", str(png), "-i", str(audio),
             "-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p",
             "-r", "30", "-t", f"{dur:.2f}",
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
             str(clip)],
            check=True,
        )
        clips.append(clip)

    listing = work / "concat.txt"
    listing.write_text("".join(_concat_line(c) for c in clips), encoding="utf-8")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", str(listing), "-c", "copy", str(out_path)],
        check=True,
    )

    manifest = {
        "tool": "awdeck",
        "deck": out_path.stem,
        "rendered_at": datetime.now(timezone.utc).isoformat(),
        "slides": len(slides),
        "duration_s": round(_audio_seconds(out_path), 2),
        "narration": aggregate(tracks),
    }
    out_path.with_suffix(".deck.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    return manifest
