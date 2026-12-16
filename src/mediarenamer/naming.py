"""Jellyfin-style target names.

Movies:  Movies/Title (Year) [tmdbid-N]/Title (Year) [tmdbid-N] - Edition-part1.mkv
TV:      TV/Show (Year) [tmdbid-N]/Season 01/Show S01E01-E02 - Episode Title.mkv
See https://jellyfin.org/docs/general/server/media/movies and .../shows
"""

from __future__ import annotations

import re
from pathlib import Path

from babelfish import Language

from .parser import ParsedMedia

_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
SUBTITLE_FLAGS = {"forced", "sdh", "cc", "hi", "default"}


def sanitize(name: str) -> str:
    """Make a name safe on Windows, SMB shares and Linux."""
    name = name.replace(":", " -")
    name = _ILLEGAL.sub("", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name.rstrip(". ")  # Windows dislikes trailing dots and spaces


def _id_tag(tmdb_id: int | None) -> str:
    return f" [tmdbid-{tmdb_id}]" if tmdb_id else ""


def _with_year(title: str, year: int | None) -> str:
    return f"{title} ({year})" if year else title


def movie_folder(m: ParsedMedia, tmdb_id: int | None = None) -> str:
    return sanitize(_with_year(m.title or "Unknown", m.year)) + _id_tag(tmdb_id)


def movie_stem(m: ParsedMedia, tmdb_id: int | None = None) -> str:
    stem = movie_folder(m, tmdb_id)
    if m.edition:
        stem += f" - {sanitize(m.edition)}"
    if m.part:
        stem += f"-part{m.part}"
    return stem


def _show_title(m: ParsedMedia, tmdb_id: int | None) -> str:
    title = m.title or "Unknown"
    # Without a TMDB ID, keep "(US)" so remakes don't share a folder.
    if m.country and not tmdb_id:
        title += f" ({m.country})"
    return title


def show_folder(m: ParsedMedia, show_year: int | None = None, tmdb_id: int | None = None) -> str:
    return sanitize(_with_year(_show_title(m, tmdb_id), show_year or m.year)) + _id_tag(tmdb_id)


def season_folder(season: int) -> str:
    return f"Season {season:02d}"


def episode_stem(m: ParsedMedia, episode_title: str | None = None, tmdb_id: int | None = None) -> str:
    season = m.season or 0
    eps = sorted(m.episodes)
    code = f"S{season:02d}E{eps[0]:02d}"
    if len(eps) > 1:
        code += f"-E{eps[-1]:02d}"
    stem = f"{sanitize(_show_title(m, tmdb_id))} {code}"
    title = episode_title or m.episode_title
    if title:
        stem += f" - {sanitize(title)}"
    if m.part:
        stem += f"-part{m.part}"
    return stem


def video_target(
    m: ParsedMedia,
    ext: str,
    movies_dir: Path,
    tv_dir: Path,
    tmdb_id: int | None = None,
    show_year: int | None = None,
    episode_title: str | None = None,
) -> Path:
    ext = ext.lower()
    if m.kind == "episode":
        return (
            tv_dir
            / show_folder(m, show_year, tmdb_id)
            / season_folder(m.season or 0)
            / (episode_stem(m, episode_title, tmdb_id) + ext)
        )
    return movies_dir / movie_folder(m, tmdb_id) / (movie_stem(m, tmdb_id) + ext)


def _language_code(token: str) -> str | None:
    t = token.strip().lower()
    for conv in (Language.fromietf, Language.fromalpha3b, Language.fromname):
        try:
            lang = conv(t if conv is not Language.fromname else t.capitalize())
            return lang.alpha2
        except Exception:  # babelfish raises several error types
            continue
    return None


def subtitle_suffix(tags: list[str]) -> str:
    """``["English", "Forced"]`` -> ``.en.forced``. Unknown tokens are dropped."""
    lang = None
    flags: list[str] = []
    for tag in tags:
        low = tag.lower()
        if low in SUBTITLE_FLAGS:
            flag = "sdh" if low in {"hi", "cc"} else low
            if flag not in flags:
                flags.append(flag)
        elif lang is None and len(low) >= 2 and not low.isdigit():
            lang = _language_code(low)
    parts = ([lang] if lang else []) + flags
    return "".join(f".{p}" for p in parts)
