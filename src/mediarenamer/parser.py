"""Turn a file path into structured media info using guessit plus folder context."""

from __future__ import annotations

from dataclasses import dataclass, field

from guessit import guessit


@dataclass
class ParsedMedia:
    kind: str  # "movie" | "episode"
    title: str | None
    year: int | None = None
    season: int | None = None
    episodes: list[int] = field(default_factory=list)
    episode_title: str | None = None
    edition: str | None = None
    part: int | None = None
    country: str | None = None  # "US" in "The Office (US)"; separates remakes

    @property
    def problems(self) -> list[str]:
        out = []
        if not self.title:
            out.append("no title found")
        if self.kind == "movie" and not self.year:
            out.append("no year found")
        if self.kind == "episode":
            if self.season is None:
                out.append("no season found")
            if not self.episodes:
                out.append("no episode number found")
        return out


def _as_list(value) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def parse(relative_path: str) -> ParsedMedia:
    """Parse a path relative to the scan root, e.g. ``The Office/Season 2/03 - Olympics.mkv``.

    guessit reads the folder names too, which fills in the show name and season
    when the file name alone only says ``03``.
    """
    g = guessit(relative_path)
    episodes = [int(e) for e in _as_list(g.get("episode"))]
    seasons = [int(s) for s in _as_list(g.get("season"))]
    title = g.get("title")
    if isinstance(title, list):
        title = title[0]
    year = g.get("year")
    if isinstance(year, list):
        year = year[0]

    edition = g.get("edition")
    if isinstance(edition, list):
        edition = " ".join(edition)

    part = g.get("cd") or g.get("part") or g.get("disc")
    if isinstance(part, list):
        part = part[0]

    kind = g.get("type", "movie")
    episode_title = g.get("episode_title")
    if kind == "episode" and not episodes and g.get("date") is None:
        # guessit sometimes calls "Blade Runner 1982 Final Cut" an episode because of
        # the trailing words. With no episode number it is really a movie.
        kind = "movie"
        if episode_title and not edition:
            edition = str(episode_title)
        episode_title = None

    country = g.get("country")
    country = country.alpha2 if country is not None and kind == "episode" else None

    title = str(title) if title else None
    if title and title.islower():
        # "dune" from "dune.2021.mkv" reads better as "Dune" (TMDB, when on, has the real title).
        title = " ".join(w[:1].upper() + w[1:] for w in title.split(" "))

    return ParsedMedia(
        kind=kind,
        title=title,
        year=int(year) if year else None,
        season=seasons[0] if seasons else None,
        episodes=episodes,
        episode_title=str(episode_title) if episode_title else None,
        edition=str(edition) if edition else None,
        part=int(part) if part else None,
        country=country,
    )
