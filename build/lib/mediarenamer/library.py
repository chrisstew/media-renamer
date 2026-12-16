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


def existing_copies(target: Path, is_episode: bool, exclude: set[Path]) -> list[Path]:
    """Videos already in the library that this file would duplicate.

    Movies: any video directly in the target movie folder.
    Episodes: a video in the target season folder covering the same episode number.
    """
    folder = target.parent
    if not folder.is_dir():
        return []
    want = episode_span(target.name) if is_episode else None
    found = []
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


def owned_episodes(tv_dir: Path) -> tuple[dict[int, OwnedShow], list[str]]:
    """Episodes in the TV folder, by TMDB ID. Shows without a ``[tmdbid-N]`` tag are listed
    separately, since they can't be checked against TMDB."""
    shows: dict[int, OwnedShow] = {}
    untagged: list[str] = []
    if not tv_dir.is_dir():
        return shows, untagged
    for show_dir in sorted(p for p in tv_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
        tag = TMDB_TAG.search(show_dir.name)
        if not tag:
            untagged.append(show_dir.name)
            continue
        show = shows.setdefault(int(tag.group(1)), OwnedShow(int(tag.group(1)), show_dir))
        for f in show_dir.rglob("*"):
            if f.is_file() and f.suffix.lower() in VIDEO_EXTS:
                span = episode_span(f.name)
                if span:
                    show.seasons.setdefault(span[0], set()).update(span[1])
    return shows, untagged
