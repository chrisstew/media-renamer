"""Pick the right TMDB entry for a parsed file, with a confidence score.

A match is accepted automatically only when it is clearly better than the rest.
Anything else is left for you to choose in the web UI, and that choice is remembered.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .parser import ParsedMedia
from .store import Store
from .tmdb import TMDBClient

AUTO_ACCEPT = 0.85  # minimum score to accept without asking
MIN_MARGIN = 0.10  # ...and at least this far ahead of the runner-up


@dataclass
class Candidate:
    tmdb_id: int
    title: str
    year: int | None
    score: float
    original_title: str | None = None
    poster: str | None = None  # TMDB poster_path, e.g. "/d5NXSklXo0qyIYkgV94XAgMIckC.jpg"
    overview: str | None = None


@dataclass
class Match:
    kind: str  # "movie" | "tv"
    key: str  # what a remembered choice is stored under
    chosen: Candidate | None
    how: str  # "auto" | "chosen" | "none"
    candidates: list[Candidate] = field(default_factory=list)
    # TV only, filled once a show is chosen
    episode_titles: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def normalize(title: str) -> str:
    t = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    t = t.lower().replace("&", " and ")
    t = re.sub(r"\([a-z]{2}\)$", "", t.strip())  # "the office (us)" -> "the office"
    t = re.sub(r"[^a-z0-9]+", " ", t)
    t = re.sub(r"^(the|a|an) ", "", t.strip())
    return t.strip()


def _year(date: str | None) -> int | None:
    return int(date[:4]) if date and len(date) >= 4 and date[:4].isdigit() else None


def choice_key(p: ParsedMedia) -> str:
    kind = "tv" if p.kind == "episode" else "movie"
    extra = p.year if kind == "movie" else p.country
    return f"{kind}|{normalize(p.title or '')}|{extra or ''}"


def score(parsed_title: str, parsed_year: int | None, title: str, original: str | None, year: int | None) -> float:
    want = normalize(parsed_title)
    sim = max(
        SequenceMatcher(None, want, normalize(title)).ratio(),
        SequenceMatcher(None, want, normalize(original or "")).ratio() if original else 0.0,
    )
    if parsed_year is None or year is None:
        year_part = 0.15  # neutral: nothing to confirm or contradict
    elif parsed_year == year:
        year_part = 0.30
    elif abs(parsed_year - year) == 1:
        year_part = 0.20
    else:
        year_part = 0.0
    return round(0.70 * sim + year_part, 3)


def _candidates(results: list[dict], parsed: ParsedMedia, tv: bool) -> list[Candidate]:
    out = []
    for r in results[:10]:
        title = r.get("name" if tv else "title") or ""
        original = r.get("original_name" if tv else "original_title")
        year = _year(r.get("first_air_date" if tv else "release_date"))
        s = score(parsed.title or "", parsed.year, title, original, year)
        # Popularity only breaks near-ties (remakes with the same name).
        s += min(float(r.get("popularity") or 0), 100) / 10000
        if tv and parsed.country and parsed.country in (r.get("origin_country") or []):
            s += 0.10  # "The Office (US)" prefers the US show
        out.append(Candidate(int(r["id"]), title, year, round(s, 3), original, r.get("poster_path"), r.get("overview")))
    out.sort(key=lambda c: c.score, reverse=True)
    return out


def _confident(cands: list[Candidate]) -> bool:
    if not cands or cands[0].score < AUTO_ACCEPT:
        return False
    return len(cands) == 1 or cands[0].score - cands[1].score >= MIN_MARGIN


def match(parsed: ParsedMedia, client: TMDBClient, store: Store) -> Match:
    tv = parsed.kind == "episode"
    kind = "tv" if tv else "movie"
    key = choice_key(parsed)
    if not parsed.title:
        return Match(kind, key, None, "none", problems=["no title to search for"])

    results = client.search_tv(parsed.title, parsed.year) if tv else client.search_movie(parsed.title, parsed.year)
    cands = _candidates(results, parsed, tv)

    chosen: Candidate | None = None
    how = "none"
    remembered = store.get_choice(key)
    if remembered is not None:
        chosen = next((c for c in cands if c.tmdb_id == remembered), None)
        if chosen is None:  # chosen by ID or search, not among the hits
            chosen = lookup_candidate(client, kind, remembered)
        how = "chosen" if chosen else "none"
    elif _confident(cands):
        chosen, how = cands[0], "auto"

    m = Match(kind, key, chosen, how, cands[:5])
    if chosen is None:
        m.problems.append("no TMDB match found" if not cands else "TMDB match not certain, please pick one")
    elif tv:
        _fill_episodes(m, parsed, client)
    return m


def lookup_candidate(client: TMDBClient, kind: str, tmdb_id: int) -> Candidate | None:
    data = client.tv(tmdb_id) if kind == "tv" else client.movie(tmdb_id)
    if not data.get("id"):
        return None
    title = data.get("name" if kind == "tv" else "title") or ""
    year = _year(data.get("first_air_date" if kind == "tv" else "release_date"))
    return Candidate(
        int(data["id"]), title, year, 1.0,
        data.get("original_name" if kind == "tv" else "original_title"),
        data.get("poster_path"), data.get("overview"),
    )


def _fill_episodes(m: Match, parsed: ParsedMedia, client: TMDBClient) -> None:
    assert m.chosen is not None
    if parsed.season is None or not parsed.episodes:
        return
    season = client.season(m.chosen.tmdb_id, parsed.season)
    by_number = {e.get("episode_number"): e.get("name") for e in season.get("episodes", [])}
    if not by_number:
        m.problems.append(f"{m.chosen.title} has no season {parsed.season} on TMDB")
        return
    for ep in parsed.episodes:
        if ep not in by_number:
            m.problems.append(f"episode {ep} not found in season {parsed.season} on TMDB")
        else:
            m.episode_titles.append(by_number[ep] or "")
