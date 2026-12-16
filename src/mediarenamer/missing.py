"""Which aired episodes are missing from the seasons you have."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .library import owned_episodes
from .tmdb import TMDBClient, TMDBError


@dataclass
class SeasonGap:
    season: int
    have: int
    aired: int
    missing: list[tuple[int, str]]  # (episode number, title)


@dataclass
class ShowReport:
    tmdb_id: int
    name: str
    folder: str
    poster: str | None
    seasons: list[SeasonGap] = field(default_factory=list)
    seasons_not_owned: list[int] = field(default_factory=list)
    error: str | None = None

    @property
    def missing_count(self) -> int:
        return sum(len(s.missing) for s in self.seasons)


def missing_report(tv_dirs, client: TMDBClient, today: date | None = None) -> tuple[list[ShowReport], list[str]]:
    today = today or date.today()
    shows, untagged = owned_episodes(tv_dirs)
    reports: list[ShowReport] = []
    for tmdb_id, owned in shows.items():
        try:
            info = client.tv(tmdb_id)
        except TMDBError as e:
            reports.append(ShowReport(tmdb_id, owned.folder.name, owned.folder.name, None, error=str(e)))
            continue
        rep = ShowReport(tmdb_id, info.get("name") or owned.folder.name, owned.folder.name, info.get("poster_path"))
        aired_seasons = []
        for s in info.get("seasons") or []:
            n = s.get("season_number")
            air = s.get("air_date")
            if n is None or n == 0 or not air or air > today.isoformat():
                continue
            aired_seasons.append(n)
        for n in sorted(set(owned.seasons) | set(aired_seasons)):
            if n not in owned.seasons:
                rep.seasons_not_owned.append(n)
                continue
            try:
                season = client.season(tmdb_id, n)
            except TMDBError as e:
                rep.error = str(e)
                continue
            aired = [
                (e["episode_number"], e.get("name") or "")
                for e in season.get("episodes", [])
                if e.get("air_date") and e["air_date"] <= today.isoformat()
            ]
            have = owned.seasons[n]
            rep.seasons.append(
                SeasonGap(n, len(have & {e for e, _ in aired}), len(aired), [(e, t) for e, t in aired if e not in have])
            )
        reports.append(rep)
    reports.sort(key=lambda r: (-r.missing_count, r.name.lower()))
    return reports, untagged
