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
| 2 | TMDB matching, review controls, `[tmdbid-…]` tags | done |
| 3 | Apply and undo with a journal | next |
| 4 | Go live, Jellyfin rescan after apply | planned |

Nothing moves files yet: the app is read-only until phase 3.

## Run it on your computer

You need Python 3.12 or newer.

```
git clone https://github.com/chrisstew/media-renamer
cd media-renamer
python -m venv .venv
.venv\Scripts\activate          # Windows
source .venv/bin/activate        # macOS / Linux
pip install -e ".[dev]"
```

Try it on sample files first (it creates empty files, nothing real is touched):

```
media-renamer demo
media-renamer serve --inbox demo/inbox --movies demo/Movies --tv demo/TV --open
```

Then point it at your own folders. Either pass them as flags, or copy `.env.example` to `.env`,
fill in `MR_INBOX`, `MR_MOVIES_DIR` and `MR_TV_DIR`, and just run:

```
media-renamer serve --open       # web UI at http://localhost:8080
media-renamer plan               # same plan, printed in the terminal
```

Useful flags for development: `serve --reload` restarts when the code changes, and
`serve --host 0.0.0.0` lets other machines on your network open the page.
`python -m mediarenamer ...` works the same as `media-renamer ...`. Run the tests with `pytest`.

## TMDB matching

Get a free key at <https://www.themoviedb.org/settings/api> (either the "API Key" or the longer
"API Read Access Token" works) and add it to `.env` as `TMDB_API_KEY=...`.

With a key, each file is looked up on TMDB:

* Names, years and episode titles come from TMDB, and folders and files get a `[tmdbid-…]` tag.
* A match is accepted automatically only when it is clearly the best (score of 85% or more, and
  10 points ahead of the next one). Otherwise the row says **needs review**. Pick one of the
  suggestions, or paste a TMDB ID or link, under **Pick a match**.
* Your choice is remembered for that title, so every episode of a show follows it. You can undo
  it with **Forget my choice**.
* Responses are cached in `data/media-renamer.db`, so only the first scan of a big folder is
  slow. A bad key or no network shows a warning and falls back to the file names.

## Try it on your real file names without risk

```
find /mnt/media/inbox -type f > names.txt                       # macOS / Linux
python tools/make_corpus.py names.txt corpus/ --strip /mnt/media/inbox
media-renamer serve --inbox corpus --movies out/Movies --tv out/TV
```

This creates empty files with the same names, so you can preview (and later apply and undo) safely.
On Windows, `dir /s /b M:\inbox > names.txt` produces the list.

## Docker (later)

`Dockerfile` and `compose.yaml` are kept for when the app is ready to live on the server.
Mount the share's root as one volume so moves are instant renames, set `MEDIA_SHARE`, `PUID`
and `PGID` in `.env`, then `docker compose up -d --build`.

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `MR_MEDIA_ROOT` | `/media` | Base for the three folders below |
| `MR_INBOX` | `$MR_MEDIA_ROOT/inbox` | Folder to scan |
| `MR_MOVIES_DIR` | `$MR_MEDIA_ROOT/Movies` | Movie library |
| `MR_TV_DIR` | `$MR_MEDIA_ROOT/TV` | TV library |
| `MR_MIN_VIDEO_SIZE_MB` | `0` | Skip videos smaller than this |
| `TMDB_API_KEY` | none | Turns on TMDB matching |
| `MR_TMDB_LANGUAGE` | `en-US` | Language for titles and episode names |
| `MR_DATA_DIR` | `./data` | Where the database (cache, choices) is kept |

This product uses the TMDB API but is not endorsed or certified by TMDB.
