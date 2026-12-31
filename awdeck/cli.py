"""awdeck — Aither World Deck. Turn a slides outline into a narrated video."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .narrate import probe_plane, tts_url
from .render import render


def _self_test() -> int:
    """Exit 0 only when each guard is PROVEN to still fire. Never 0 on silence."""
    import tempfile

    from . import narrate as _n

    failures: list[str] = []
    real_probe, real_url, real_plane = _n.probe_plane, _n.tts_url, _n._synthesize_plane
    try:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "a.mp3"

            # arm 1 — plane reachable, synthesis fails: must RAISE, not degrade.
            _n.tts_url = lambda env=None: "http://voice/synthesize"
            _n.probe_plane = lambda url, timeout=4.0: True

            def _boom(text, o, v, url=None):
                raise RuntimeError("stream closed")

            _n._synthesize_plane = _boom
            try:
                _n.synthesize("x", out, allow_fallback=False)
            except RuntimeError as exc:
                if (
                    "Refusing to silently downgrade" not in str(exc)
                    or "stream closed" not in str(exc)
                ):
                    failures.append(f"arm 1: wrong error: {exc}")
            else:
                failures.append("arm 1: a silent downgrade was ALLOWED")

            # arm 2 — plane unreachable, fallback not allowed: must RAISE.
            _n.tts_url = lambda env=None: None
            _n.probe_plane = lambda url, timeout=4.0: False
            refused = False
            try:
                _n.synthesize("x", out, allow_fallback=False)
            except RuntimeError:
                refused = True  # correct: no plane and no permission
            if not refused:
                failures.append("arm 2: rendered with no plane and no permission")

            # arm 3 — a downgrade taken on purpose is recorded, not hidden.
            n = _n.NarrationPath(_n.FALLBACK, "sapi", "windows-sapi", plane_reachable=True)
            if not n.is_silent_downgrade:
                failures.append("arm 3: is_silent_downgrade did not flag the defect")

            # arm 4 — a substituted voice is visible.
            sub = _n.NarrationPath(_n.PLANE, "onyx", "p", True, voice_served="en-GB-SoniaNeural")
            if not sub.voice_substituted:
                failures.append("arm 4: voice substitution was not detected")
    finally:
        _n.probe_plane, _n.tts_url, _n._synthesize_plane = real_probe, real_url, real_plane

    if failures:
        for f in failures:
            print(f"SELF-TEST FAIL: {f}", file=sys.stderr)
        return 1
    print("awdeck self-test OK: 4 arms, the fail-closed guards still fire")
    return 0


def main(argv: list[str] | None = None) -> int:
    # GENERATED repo-state intercept (gen_aw_doctor.py) -- do not edit
    try:
        from awgit import state as _aw_state
    except Exception:
        _aw_state = None
    if _aw_state is not None:
        _sv = locals().get("argv")
        if _aw_state.cli_banner(_sv if _sv is not None else __import__("sys").argv[1:]):
            return 0
    ap = argparse.ArgumentParser(prog="awdeck", description=__doc__)
    # The family contract is `awXXX --self-test` (34 of the bricks do this), so
    # the FLAG has to work, not only the subcommand. `required=True` on the
    # subparsers made the bare flag exit 2 with "the following arguments are
    # required: cmd" — which reads as a broken CLI, not as a passing self-test.
    ap.add_argument("--self-test", action="store_true", help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd")

    r = sub.add_parser("render", help="slides.json -> narrated mp4 + manifest")
    r.add_argument("slides", type=Path)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--voice", default="onyx")
    r.add_argument(
        "--allow-fallback",
        action="store_true",
        help="permit a degraded local voice; the manifest records that it happened",
    )

    sub.add_parser("doctor", help="is the voice plane reachable?")
    sub.add_parser("self-test", help="prove the fail-closed guard still fires")
    args = ap.parse_args(argv)

    if getattr(args, "self_test", False) or args.cmd == "self-test":
        return _self_test()

    if args.cmd is None:
        ap.print_help(sys.stderr)
        return 2

    if args.cmd == "doctor":
        url = tts_url()
        ok = probe_plane(url)
        print(f"AWVOICE_TTS_URL = {url or '(unset)'}")
        print(f"plane reachable = {ok}")
        return 0 if ok else 1

    try:
        manifest = render(
            args.slides,
            args.out,
            voice=args.voice,
            allow_fallback=args.allow_fallback,
        )
    except RuntimeError as exc:
        print(f"awdeck: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(manifest, indent=2))
    n = manifest["narration"]
    if n.get("path") == "local-fallback" and n.get("plane_reachable"):
        print("\nWARNING: degraded voice while the plane was up (MNP003)", file=sys.stderr)
        return 1
    if n.get("voice_served") and n["voice_served"] != n.get("voice"):
        print(
            f"\nNOTE: asked for {n['voice']!r}, served {n['voice_served']!r}",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
