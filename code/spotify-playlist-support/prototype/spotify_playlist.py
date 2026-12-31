#!/usr/bin/env python3
"""Compatibility entry point for the validated production Spotify helper."""

from pathlib import Path
import sys


CODE_DIRECTORY = Path(__file__).resolve().parents[2]
if str(CODE_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(CODE_DIRECTORY))

from spotify_playlist import *  # noqa: F401,F403,E402


if __name__ == "__main__":
    raise SystemExit(main())
