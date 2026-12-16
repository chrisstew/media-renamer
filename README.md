# Media Renamer

Renames and organises movie and TV files into the layout Jellyfin expects. You drop files into an
inbox folder, review the new names in a web page, and apply them: files move into your `Movies`
and `TV` folders, and every run can be undone.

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
| 3 | Apply and undo with a journal | done |
| 4 | Duplicates, leftovers cleanup, missing episodes, Jellyfin rescan, Docker | done |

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
media-renamer apply              # apply from the terminal (asks first)
```

Useful flags for development: `serve --reload` restarts when the code changes, and
`serve --host 0.0.0.0` lets other machines on your network open the page.
`python -m mediarenamer ...` works the same as `media-renamer ...`. Run the tests with `pytest`.

## Applying and undoing

Tick the rows you want (all **ready** rows are ticked by default) and press **Apply**. Only ready
rows can be applied; rows that need review or have a conflict are left in the inbox.

* A file is never overwritten. If something already sits at the new name, that file is skipped
  and reported.
* Every move is written to the journal before it happens, so a crash or a dropped network share
  can still be undone.
* Moves on the same drive or share are instant renames. Across drives, the file is copied,
  checked, and only then removed from the inbox.
* Empty folders left behind in the inbox are removed.
* **History** lists every run. **Undo** moves that run's files back and removes the folders it
  created. A file that changed size since it was moved (for example re-encoded) is left alone and
  reported.

The same from the terminal: `media-renamer apply`, `media-renamer cleanup`, `media-renamer history`,
`media-renamer undo 3`.

**First time on real files:** try it on the demo or a copy first, then on a small part of your
inbox, and check the result in Jellyfin before doing the rest.

## Library: tidy what you already have

The **Library** tab scans your existing Movies and TV folders instead of the inbox and renames or
re-folders files in place. Nothing is moved out of the library, and it uses the same preview,
review, duplicate choice and undo as the inbox.

- Files that are already named right are hidden; the count is shown at the top.
- Loose artwork (posters, fanart) in a folder moves with the video to its new folder.
- Renames that only change upper/lower case work on Windows shares too.
- Folders left empty after a move are removed (and put back by Undo).
- Two copies of the same movie or episode are flagged as **duplicate** and you pick which one to
  keep; the other goes to the trash only when you Apply.

From the terminal: `media-renamer plan --library` and `media-renamer apply --library`.

## More than one Movies or TV folder

If your library is spread over several shares, list every folder in `MR_MOVIES_DIR` or
`MR_TV_DIR`, separated by `;`, for example
`MR_MOVIES_DIR=\\server\media1\Movies;\\server\media2\Movies`. Then:

- **Inbox:** each item has a **Save to** menu to pick its folder. An episode of a show you
  already have goes where that show is; anything new goes to the first folder in the list.
- **Library:** every folder is scanned, and files stay on the share they are on.
- **Duplicates** are found across all folders, so a copy on media1 and one on media2 are flagged.
- **Missing episodes** treats a show split over two shares as one show.

## Duplicates

If a movie or episode is already in your library (even in a folder named without the year or
TMDB tag), the item is marked **duplicate** and nothing happens until you choose. Both copies are
shown with their resolution and size. **Use the new one** moves the library copy to the trash
when you Apply; **Keep the library one** moves the new file to the trash instead. **Change**
clears your choice.

## Leftovers and the trash

Samples, `.txt` files and other junk in the inbox are listed under **Leftovers**, together with
the folders that will be empty afterwards. **Move to trash** moves them as a run you can undo.
Orphaned subtitles and extras are never cleaned up automatically; they are listed as "left alone".

The trash is a hidden `.media-renamer-trash` folder at the top of the inbox, Movies and TV;
a file goes to the one in its own folder, so moving it there is instant. Scans skip it, and an
empty `.ignore` file inside tells Jellyfin to skip it too. **Empty trash** on the History page deletes it for good; runs that used the
trash can then no longer be fully undone. From the terminal: `media-renamer cleanup`.

## Missing episodes

**Missing episodes** lists, for every show in your TV folder with a `[tmdbid-…]` tag, the aired
episodes you don't have in the seasons you do have, plus seasons you have none of. Shows without a
tag are listed separately; renaming them through the inbox adds the tag.

## Jellyfin

Set `JELLYFIN_URL` (for example `http://192.168.1.10:8096`) and `JELLYFIN_API_KEY` (Jellyfin
Dashboard, API Keys) in `.env`. After each Apply the app asks Jellyfin to scan its libraries, and
History has a **Scan library now** button.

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

## Docker

When you are happy with it locally, run it on the server:

1. Make the inbox, Movies and TV folders available on the Docker host (for example the network
   share mounted at `/mnt/media`). `compose.yaml` mounts each of the three on its own.
2. `cp .env.example .env` and set `INBOX_DIR`, `MOVIES_DIR`, `TV_DIR` (the folders on the host),
   `PUID`, `PGID` (the user that owns the files),
   `TMDB_API_KEY` and, optionally, the Jellyfin settings. The folder settings come from
   `compose.yaml`, so leave `MR_INBOX` and friends empty.
3. `docker compose up -d --build`, then open `http://<server>:8080`.

**Separate mounts and moves.** Inside the container the three folders are separate mounts, so a
file going from the inbox into Movies or TV can't be renamed across; it is copied to
`<name>.partial`, the size is checked, it is renamed into place, and only then is the original
deleted. Nothing is overwritten, and Undo copies it back the same way. The cost is time: a 20 GB
movie takes as long as the share needs to copy 20 GB (the page waits until it is done), and the
inbox needs to be on a disk with room for a second copy while it runs. Renames inside the Library
tab stay instant, because the file stays in the same folder.

Each folder has its own hidden `.media-renamer-trash`, so trashing a file is always instant too.
Every trash folder holds an empty `.ignore` file, which tells Jellyfin to skip it. **Empty trash**
empties all of them.

The database lives in `./data` next to `compose.yaml`. Copy your local `data/media-renamer.db`
there to keep your TMDB choices and History.

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `MR_MEDIA_ROOT` | `/media` | Base for the three folders below |
| `MR_INBOX` | `$MR_MEDIA_ROOT/inbox` | Folder to scan |
| `MR_MOVIES_DIR` | `$MR_MEDIA_ROOT/Movies` | Movie library; several separated by `;` |
| `MR_TV_DIR` | `$MR_MEDIA_ROOT/TV` | TV library; several separated by `;` |
| `MR_MIN_VIDEO_SIZE_MB` | `0` | Skip videos smaller than this |
| `TMDB_API_KEY` | none | Turns on TMDB matching |
| `MR_TMDB_LANGUAGE` | `en-US` | Language for titles and episode names |
| `MR_DATA_DIR` | `./data` | Where the database (cache, choices, journal) is kept |
| `JELLYFIN_URL` | none | Jellyfin address, for the scan after Apply |
| `JELLYFIN_API_KEY` | none | Jellyfin API key |

This product uses the TMDB API but is not endorsed or certified by TMDB.
