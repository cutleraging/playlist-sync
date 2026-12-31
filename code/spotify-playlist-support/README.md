# Spotify playlist support

Spotify is used as a metadata/catalog service. The implementation calls
`spotdl save` without placing Spotify audio in the library, scores independently
hosted candidates, and keeps every new mapping in `PENDING` review state.

Production entry points are promoted to `code/spotify_playlist.py`,
`code/find_spotify_matches.sh`, and `code/download_spotify_matches.sh`. The
`prototype/` entry points are compatibility shims retained with the plan and
fixtures. Persistent state is stored beside the existing playlist archives as
`.playlist-archives/spotify__<playlist>.mappings.tsv`; actual source IDs alone
are written to the matching `.txt` yt-dlp archive.

Run deterministic tests with:

```sh
python3 -B -m unittest discover \
    -s code/spotify-playlist-support/tests -p 'test_*.py' -v
```

For an isolated sync control-flow smoke test, use the fixture configuration,
the fake spotDL executable, `YT_DLP_BIN=/usr/bin/true`, and `NORMALIZE_TRACK_METADATA=0`.
Review the generated manifest before changing a mapping to `APPROVED`.
