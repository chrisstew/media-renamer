"""Command line: ``media-renamer serve | plan | apply | cleanup | history | undo | demo``.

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
            os.environ[var] = ";".join(
                str(Path(v.strip()).expanduser().resolve()) for v in value.split(";") if v.strip()
            )


def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn

    _apply_overrides(args)
    s = Settings.from_env()
    url = f"http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{args.port}"
    print(f"Inbox:  {s.inbox.resolve()}")
    print("Movies: " + ", ".join(str(p.resolve()) for p in s.movies_dirs))
    print("TV:     " + ", ".join(str(p.resolve()) for p in s.tv_dirs))
    print(f"Open {url}  (Ctrl+C to stop)")
    if args.open:
        webbrowser.open(url)
    uvicorn.run("mediarenamer.web:app", host=args.host, port=args.port, reload=args.reload)


def _setup(args: argparse.Namespace, need_inbox: bool = True):
    from .store import Store
    from .tmdb import TMDBClient

    _apply_overrides(args)
    s = Settings.from_env()
    if need_inbox and not s.inbox.is_dir():
        sys.exit(f"Inbox folder not found: {s.inbox}")
    store = Store(s.data_dir / "media-renamer.db")
    client = None
    if s.tmdb_api_key:
        client = TMDBClient(s.tmdb_api_key, store, language=s.tmdb_language)
    elif need_inbox:
        print("TMDB matching is off (no TMDB_API_KEY).\n")
    return s, store, client


def _print_plan(plan, s: Settings) -> None:
    for w in plan.warnings:
        print(f"WARNING: {w}")
    for item in plan.items:
        reasons = f"  ({'; '.join(item.reasons)})" if item.reasons else ""
        print(f"[{item.status}]{reasons}")
        for m in item.moves:
            print(f"    {m.source}\n      -> {m.target}")
    for path, reason in plan.skipped:
        print(f"[skipped: {reason}] {path}")
    print("\n" + ", ".join(f"{k}: {v}" for k, v in plan.counts().items()))


def cmd_plan(args: argparse.Namespace) -> None:
    from .planner import build_plan

    s, store, client = _setup(args, need_inbox=not args.library)
    _print_plan(build_plan(s, client, store, mode="library" if args.library else "inbox"), s)


def cmd_apply(args: argparse.Namespace) -> None:
    from .executor import apply_plan
    from .planner import build_plan

    s, store, client = _setup(args, need_inbox=not args.library)
    mode = "library" if args.library else "inbox"
    plan = build_plan(s, client, store, mode=mode)
    _print_plan(plan, s)
    ready = plan.counts()["ready"]
    if not ready:
        print("Nothing is ready to apply.")
        return
    if not args.yes and input(f"\nMove {ready} ready item(s) into the library? [y/N] ").strip().lower() != "y":
        print("Cancelled, nothing moved.")
        return
    roots = s.library_roots if mode == "library" else [s.inbox]
    result = apply_plan(plan, store, roots)
    print(f"Run #{result.run_id}: moved {result.moved} file(s).")
    for path, err in result.failed:
        print(f"  FAILED {path}: {err}")
    print(f"Undo with:  media-renamer undo {result.run_id}")
    if result.moved and s.jellyfin_url and s.jellyfin_api_key:
        from .jellyfin import refresh_library

        print(refresh_library(s.jellyfin_url, s.jellyfin_api_key)[1])


def cmd_cleanup(args: argparse.Namespace) -> None:
    from .executor import apply_cleanup
    from .planner import build_plan, cleanup_moves

    s, store, client = _setup(args)
    moves, empty = cleanup_moves(build_plan(s, client, store), s)
    if not moves and not empty:
        print("No leftovers to clean up.")
        return
    for m in moves:
        print(f"  file    {m.source.relative_to(s.inbox.resolve())}")
    for d in empty:
        print(f"  folder  {d.relative_to(s.inbox.resolve())}")
    if not args.yes and input(f"\nMove {len(moves)} file(s) to the trash and remove empty folders? [y/N] ").strip().lower() != "y":
        print("Cancelled, nothing moved.")
        return
    result = apply_cleanup(moves, empty, store, s.inbox)
    print(f"Cleanup #{result.run_id}: moved {result.moved} file(s) to the trash. Undo with: media-renamer undo {result.run_id}")


def cmd_history(args: argparse.Namespace) -> None:
    from datetime import datetime

    _, store, _ = _setup(args, need_inbox=False)
    runs = store.runs()
    if not runs:
        print("Nothing has been applied yet.")
    for r in runs:
        when = datetime.fromtimestamp(r["started_at"]).strftime("%Y-%m-%d %H:%M")
        state = "undone" if r["undone_at"] else f"{r['done']} file(s) in place"
        print(f"#{r['id']}  {when}  {r['videos']} item(s), {state}, {r['failed']} problem(s)")


def cmd_undo(args: argparse.Namespace) -> None:
    from .executor import undo_run

    s, store, _ = _setup(args, need_inbox=False)
    try:
        result = undo_run(args.run, store, [*s.library_roots, *s.trash_dirs])
    except ValueError as e:
        sys.exit(str(e))
    print(f"Moved {result.moved} file(s) back.")
    for path, err in result.failed:
        print(f"  FAILED {path}: {err}")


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
        p.add_argument("--movies", help="movie library folder(s), several separated by ; (default: MR_MOVIES_DIR)")
        p.add_argument("--tv", help="TV library folder(s), several separated by ; (default: MR_TV_DIR)")

    p = sub.add_parser("serve", help="start the web UI")
    folders(p)
    p.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to allow other machines")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--reload", action="store_true", help="restart when code changes (for development)")
    p.add_argument("--open", action="store_true", help="open the page in your browser")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("plan", help="print the rename plan in the terminal")
    folders(p)
    p.add_argument("--library", action="store_true", help="tidy the Movies and TV folders instead of the inbox")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("apply", help="move ready items into the library (asks first)")
    folders(p)
    p.add_argument("--library", action="store_true", help="tidy the Movies and TV folders instead of the inbox")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("cleanup", help="move leftovers (samples, .txt, junk) to the trash")
    folders(p)
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    p.set_defaults(func=cmd_cleanup)

    p = sub.add_parser("history", help="list applied runs")
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("undo", help="move the files of a run back")
    p.add_argument("run", type=int, help="run number from 'history'")
    folders(p)
    p.set_defaults(func=cmd_undo)

    p = sub.add_parser("demo", help="create a folder of empty sample files to try the app on")
    p.add_argument("folder", nargs="?", default="demo")
    p.set_defaults(func=cmd_demo)

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
