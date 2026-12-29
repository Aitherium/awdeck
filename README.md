# awdeck — Aither World Deck

Turn a JSON outline into a narrated MP4, and read back which voice actually spoke it.

```bash
export AWVOICE_TTS_URL=http://127.0.0.1:8084/voice/synthesize
awdeck doctor                                     # is the plane reachable?
awdeck render slides.json --out talk.mp4 --voice onyx
```

## Why the manifest exists

A rendered video looks identical whether a neural voice plane narrated it or a
2010-era desktop speech synthesiser did. The artifact cannot be audited by looking
at it, so `awdeck` writes a sidecar that can be:

```json
{
  "deck": "talk",
  "slides": 15,
  "duration_s": 507.92,
  "narration": {
    "path": "plane",
    "voice": "onyx",
    "voice_served": "en-GB-SoniaNeural",
    "voices_served": ["en-GB-SoniaNeural"],
    "provider": "awvoice:http://127.0.0.1:8084/voice/synthesize",
    "plane_reachable": true,
    "slides_narrated": 15,
    "slides_degraded": 0
  }
}
```

Three fields carry the weight:

- **`path`** — `plane` or `local-fallback`, and it is **worst-case across the whole
  deck**, not the last slide. One degraded slide out of fifteen makes the deck
  `local-fallback`. A fallback taken while `plane_reachable` is true is a silent
  downgrade, and `check_media_narration_plane.py` (MNP003) fails the build on it.
- **`slides_degraded`** — how many slides took the degraded path. `0` is the only
  number that means what you hope it means.
- **`voice_served`** / **`voices_served`** — what the service actually produced, read
  back from its own response rather than assumed from the request.

## Fail-closed by default

`awdeck` will **not** narrate off-plane unless you ask:

```
$ awdeck render slides.json --out x.mp4
awdeck: voice plane unreachable (AWVOICE_TTS_URL=None) and fallback not allowed.
Fix the plane, or pass allow_fallback=True and accept a recorded downgrade.
```

That default exists because of a measured incident (2026-09-19): one long-job
transport failure was read as "the fleet is down", a six-minute video was narrated
by Windows SAPI while the voice plane was healthy the whole time, and the only
thing that caught it was a human listening to it.

## Known defect in the voice plane

`/voice/synthesize` accepts a `voice` parameter and, as measured on 2026-09-19,
serves `en-GB-SoniaNeural` regardless — all six advertised names and three real
edge voice names returned the same speaker. `awdeck` cannot fix that, so it
records it: `voice_served` will differ from `voice`, and the CLI prints a NOTE.

## Slides format

A JSON array. Three layouts; `notes` is the narration script for that slide.

```json
[
  {"layout": "title",   "title": "...", "subtitle": "...", "notes": "..."},
  {"layout": "bullets", "title": "...", "bullets": ["..."], "notes": "..."},
  {"layout": "quote",   "title": "...", "quote": "...",    "notes": "..."}
]
```

## Requires

`ffmpeg` and `ffprobe` on PATH, Pillow, and a voice-shaped HTTP service at
`AWVOICE_TTS_URL` accepting `{text, voice, format, return_base64}`.

Pairs with [`awvoice`](../awvoice) (the speech brick this speaks through), `awsh`,
`awdk`, `mediaforge` and `awrtifact`.
