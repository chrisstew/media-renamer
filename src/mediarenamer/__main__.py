"""Command line: ``media-renamer serve | plan | demo``.

Run ``media-renamer --help`` (or ``python -m mediarenamer --help``) for details.
"""

from __future__ import annotations

import argparse
import os
import sys
import webbrowser
from pathlib import Path

from .config import Settings, load_dotenv

DEMO_FILES = [
    "Dune.2021.1080p.WEB-DL.DDP5.1/Dune.2021.1080p.WEB-DL.DDP5.1.mkv",
    "Dune.2021.1080p.WEB-DL.DDP5.1/Dune.2021.1080p.WEB-DL.DDP5.1.eng.srt",
    "Dune.2021.1080p.WEB-DL.DDP5.1/Subs/English.Forced.srt",
    "Dune.2021.1080p.WEB-DL.DDP5.1/Featurettes/Making of Dune.mkv",
    "Dune.2021.1080p.WEB-DL.DDP5.1/Sample/dune.sample.mkv",
    "Blade.Runner.1982.Directors.Cut.1080p.BluRay.x264.mkv",
    "1917.2019.2160p.UHD.mkv",
    "The.Expanse.S01E01.1080p.BluRay.x264-GRP.mkv",
    "The.Expanse.S01E02.1080p.BluRay.x264-GRP.mkv",
    "The Office (US)/Season 2/03 - Office Olympics.mkv",
    "The Office (US)/Season 2/03 - Office Olympics.en.srt",
    "Show.Name.S01E01E02.720p.mkv",
    "Arrival.2016.720p.mkv",
    "Arrival.2016.1080p.mkv",
    "Holiday home video.mp4",
    "readme.txt",
]


def _apply_overrides(args: argparse.Namespace) -> None:
    """Command-line folders win over .env and the environment."""
    load_dotenv()
    for flag, var in (("inbox", "MR_INBOX"), ("movies", "MR_MOVIES_DIR"), ("tv", "MR_TV_DIR")):
        value = getattr(args, flag, None)
        if value:
            os.environ[var] = str(Path(value).expanduser().resolve())


def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn

    _apply_overrides(args)
    s = Settings.from_env()
    url = f"http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{args.port}"
    print(f"Inbox:  {s.inbox.resolve()}\nMovies: {s.movies_dir.resolve()}\nTV:     {s.tv_dir.resolve()}")
    print(f"Open {url}  (Ctrl+C to stop)")
    if args.open:
        webbrowser.open(url)
    uvicorn.run("mediarenamer.web:app", host=args.host, port=args.port, reload=args.reload)


def cmd_plan(args: argparse.Namespace) -> None:
    from .planner import build_plan
    from .store import Store
    from .tmdb import TMDBClient

    _apply_overrides(args)
    s = Settings.from_env()
    if not s.inbox.is_dir():
        sys.exit(f"Inbox folder not found: {s.inbox}")
    store = client = None
    if s.tmdb_api_key:
        store = Store(s.data_dir / "media-renamer.db")
        client = TMDBClient(s.tmdb_api_key, store, language=s.tmdb_language)
    else:
        print("TMDB matching is off (no TMDB_API_KEY).\n")
    plan = build_plan(s, client, store)
    for w in plan.warnings:
        print(f"WARNING: {w}")
    for item in plan.items:
        reasons = f"  ({'; '.join(item.reasons)})" if item.reasons else ""
        print(f"[{item.status}]{reasons}")
        for m in item.moves:
            print(f"    {m.source.relative_to(s.inbox.resolve())}\n      -> {m.target}")
    for path, reason in plan.skipped:
        print(f"[skipped: {reason}] {path}")
    print("\n" + ", ".join(f"{k}: {v}" for k, v in plan.counts().items()))


def cmd_demo(args: argparse.Namespace) -> None:
    root = Path(args.folder).expanduser().resolve()
    inbox = root / "inbox"
    for rel in DEMO_FILES:
        f = inbox / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.touch()
    # One movie already in the library, so the preview shows a conflict.
    existing = root / "Movies" / "Arrival (2016)" / "Arrival (2016).mkv"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.touch()
    (root / "TV").mkdir(exist_ok=True)
    print(f"Created {len(DEMO_FILES)} empty demo files in {inbox}")
    print(f"Try:  media-renamer serve --inbox {inbox} --movies {root / 'Movies'} --tv {root / 'TV'}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="media-renamer", description="Rename movie and TV files for Jellyfin.")
    sub = ap.add_subparsers(dest="command", required=True)

    def folders(p: argparse.ArgumentParser) -> None:
        p.add_argument("--inbox", help="folder to scan (default: MR_INBOX or ./media/inbox)")
        p.add_argument("--movies", help="movie library folder (default: MR_MOVIES_DIR)")
        p.add_argument("--tv", help="TV library folder (default: MR_TV_DIR)")

    p = sub.add_parser("serve", help="start the web UI")
    folders(p)
    p.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to allow other machines")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--reload", action="store_true", help="restart when code changes (for development)")
    p.add_argument("--open", action="store_true", help="open the page in your browser")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("plan", help="print the rename plan in the terminal")
    folders(p)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("demo", help="create a folder of empty sample files to try the app on")
    p.add_argument("folder", nargs="?", default="demo")
    p.set_defaults(func=cmd_demo)

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
