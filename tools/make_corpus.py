"""Build a safe test corpus: empty files with the same paths as your real library.

Usage, on the server (reads names only, never opens or changes the real files):

    find /media/inbox -type f > names.txt
    python tools/make_corpus.py names.txt corpus/ --strip /media/inbox

Then point the app at ``corpus/`` (MR_INBOX=corpus) to try the plan risk-free.
"""

from __future__ import annotations

import argparse
from pathlib import Path, PureWindowsPath

KEEP_EXTS = {
    ".mkv", ".mp4", ".avi", ".m4v", ".ts", ".mov", ".wmv", ".mpg", ".mpeg", ".webm",
    ".srt", ".ass", ".ssa", ".sub", ".idx", ".sup", ".vtt", ".nfo",
}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", type=Path, help="text file with one path per line")
    ap.add_argument("out", type=Path, help="folder to create the empty files in")
    ap.add_argument("--strip", default="", help="prefix to remove from each path")
    args = ap.parse_args()

    out = args.out.resolve()
    count = 0
    for line in args.names.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        if args.strip and line.startswith(args.strip):
            line = line[len(args.strip):]
        # Accept Windows lists too (dir /s /b): backslashes become folder separators.
        rel = Path(*PureWindowsPath(line.lstrip("/\\")).parts) if "\\" in line else Path(line.lstrip("/"))
        if rel.suffix.lower() not in KEEP_EXTS:
            continue  # folders and junk files are not needed
        if ".." in rel.parts:
            continue
        target = (out / rel).resolve()
        if not target.is_relative_to(out):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
        count += 1
    print(f"created {count} empty files under {out}")


if __name__ == "__main__":
    main()
