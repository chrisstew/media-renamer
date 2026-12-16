"""Look at what is already in the Movies and TV folders."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from guessit import guessit

from .scanner import VIDEO_EXTS

EP_CODE = re.compile(r"S(\d{1,3})E(\d{1,4})(?:-?E(\d{1,4}))?", re.IGNORECASE)
TMDB_TAG = re.compile(r"\[tmdbid-(\d+)\]")
RES_RANK = {"480p": 1, "576p": 2, "720p": 3, "1080i": 4, "1080p": 5, "1440p": 6, "2160p": 7, "4320p": 8}


def episode_span(name: str) -> tuple[int, set[int]] | None:
    """``Show S01E02-E03 - Title.mkv`` -> (1, {2, 3})."""
    m = EP_CODE.search(name)
    if not m:
        return None
    first = int(m.group(2))
    last = int(m.group(3)) if m.group(3) else first
    return int(m.group(1)), set(range(first, max(first, last) + 1))


def _bare(name: str) -> str:
    """Folder name without ID tags or year, lower case: "Dune (2021) [tmdbid-1]" -> "dune"."""
    name = re.sub(r"\[[a-z]+id-[^\]]+\]|\{[a-z]+-[^}]+\}", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\(\d{4}\)", "", name)
    return re.sub(r"\s+", " ", name).strip().lower()


def _year(name: str) -> str | None:
    m = re.search(r"\((\d{4})\)", name)
    return m.group(1) if m else None


def _same_title_dirs(parent: Path, wanted: str) -> list[Path]:
    """Folders in ``parent`` for the same title, whatever their tags. If both have a year,
    the years must agree (so Dune (1984) is not a copy of Dune (2021))."""
    if not parent.is_dir():
        return []
    want_bare, want_year = _bare(wanted), _year(wanted)
    out = []
    for d in parent.iterdir():
        if not d.is_dir() or d.name.startswith("."):
            continue
        if _bare(d.name) != want_bare:
            continue
        year = _year(d.name)
        if want_year and year and year != want_year:
            continue
        out.append(d)
    return out


def show_roots(show_folder: str, roots: list[Path]) -> list[Path]:
    """The TV folders that already have a folder for this show."""
    return [r for r in roots if _same_title_dirs(r, show_folder)]


def existing_copies(target: Path, is_episode: bool, exclude: set[Path],
                    roots: list[Path] | None = None) -> list[Path]:
    """Videos already in the library that this file would duplicate.

    Movies: any video directly in a folder for the same movie, even one named without
    the year or TMDB tag. Episodes: a video covering the same episode number in the same
    season of a folder for the same show. ``roots`` are all the Movies (or TV) folders to
    look in; by default only the one the target is in.
    """
    if is_episode:
        show_dir = target.parent.parent
        season_no = episode_span(target.name)
        folders = []
        libs = list(dict.fromkeys([show_dir.parent, *(roots or [])]))
        shows = [s for lib in libs for s in _same_title_dirs(lib, show_dir.name)]
        for show in shows:
            for season in show.iterdir() if show.is_dir() else []:
                m = re.fullmatch(r"(?:season|series|s)\s*0*(\d+)", season.name, re.IGNORECASE)
                if season.is_dir() and m and season_no and int(m.group(1)) == season_no[0]:
                    folders.append(season)
    else:
        libs = list(dict.fromkeys([target.parent.parent, *(roots or [])]))
        folders = [f for lib in libs for f in _same_title_dirs(lib, target.parent.name)]

    want = episode_span(target.name) if is_episode else None
    found = []
    for folder in folders:
        for f in sorted(folder.iterdir()):
            if not f.is_file() or f.suffix.lower() not in VIDEO_EXTS or f.resolve() in exclude:
                continue
            if is_episode:
                have = episode_span(f.name)
                if not (want and have and have[0] == want[0] and have[1] & want[1]):
                    continue
            found.append(f)
    return found


@dataclass
class Quality:
    resolution: str | None
    size: int

    @property
    def rank(self) -> int:
        return RES_RANK.get(self.resolution or "", 0)


def quality(path: Path, name_hint: str | None = None) -> Quality:
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    res = guessit(name_hint or path.name).get("screen_size")
    return Quality(str(res) if res else None, size)


@dataclass
class OwnedShow:
    tmdb_id: int
    folder: Path
    seasons: dict[int, set[int]] = field(default_factory=dict)


def owned_episodes(tv_dirs: Path | list[Path]) -> tuple[dict[int, OwnedShow], list[str]]:
    """Episodes in the TV folder(s), by TMDB ID. A show split across two folders counts as one.
    Shows without a ``[tmdbid-N]`` tag are listed separately, since they can't be checked
    against TMDB."""
    shows: dict[int, OwnedShow] = {}
    untagged: list[str] = []
    dirs = [tv_dirs] if isinstance(tv_dirs, Path) else list(tv_dirs)
    show_dirs = [
        p for d in dirs if d.is_dir()
        for p in sorted(d.iterdir()) if p.is_dir() and not p.name.startswith(".")
    ]
    for show_dir in show_dirs:
        tag = TMDB_TAG.search(show_dir.name)
        if not tag:
            if show_dir.name not in untagged:
                untagged.append(show_dir.name)
            continue
        show = shows.setdefault(int(tag.group(1)), OwnedShow(int(tag.group(1)), show_dir))
        for f in show_dir.rglob("*"):
            if f.is_file() and f.suffix.lower() in VIDEO_EXTS:
                span = episode_span(f.name)
                if span:
                    show.seasons.setdefault(span[0], set()).update(span[1])
    return shows, untagged
