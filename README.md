# Media Renamer

Renames and organises movie and TV files into the layout Jellyfin expects. You drop files into an
inbox folder and preview the new names in a web page. In a later phase they are moved into your
`Movies` and `TV` folders, with undo.

```
Movies/Dune (2021)/Dune (2021).mkv
Movies/Dune (2021)/Dune (2021).en.srt
Movies/Dune (2021)/featurettes/Making of Dune.mkv
TV/The Expanse/Season 01/The Expanse S01E01 - Dulcinea.mkv
```

## Status

| Phase | What | State |
| --- | --- | --- |
| 0 | Project, Docker setup, test corpus tool | done |
| 1 | Scan inbox, parse names, Jellyfin naming, preview page | done |
| 2 | TMDB matching, review controls, `[tmdbid-…]` tags | next |
| 3 | Apply and undo with a journal | planned |
| 4 | Go live, Jellyfin rescan after apply | planned |

Nothing moves files yet: the app is read-only until phase 3.

## Run with Docker

1. Mount your network share on the Docker host, for example at `/mnt/media`, with
   `inbox`, `Movies` and `TV` folders inside it.
2. `cp .env.example .env` and set `MEDIA_SHARE`, `PUID` and `PGID` (the user that owns the files).
3. `docker compose up -d --build`
4. Open `http://<server>:8080`.

Mount the share's root as a single volume. Moves between the inbox and the library then stay on
one filesystem, so they are instant renames rather than copies.

## Run locally

```
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
MR_INBOX=./corpus MR_MOVIES_DIR=./out/Movies MR_TV_DIR=./out/TV uvicorn mediarenamer.web:app --reload
pytest
```

## Try it on your real file names without risk

```
find /mnt/media/inbox -type f > names.txt
python tools/make_corpus.py names.txt corpus/ --strip /mnt/media/inbox
```

This creates empty files with the same names, so you can preview (and later apply and undo) safely.

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `MR_MEDIA_ROOT` | `/media` | Base for the three folders below |
| `MR_INBOX` | `$MR_MEDIA_ROOT/inbox` | Folder to scan |
| `MR_MOVIES_DIR` | `$MR_MEDIA_ROOT/Movies` | Movie library |
| `MR_TV_DIR` | `$MR_MEDIA_ROOT/TV` | TV library |
| `MR_MIN_VIDEO_SIZE_MB` | `0` | Skip videos smaller than this |
| `TMDB_API_KEY` | none | Needed from phase 2 |

This product uses the TMDB API but is not endorsed or certified by TMDB (from phase 2).
