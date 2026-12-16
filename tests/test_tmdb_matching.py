"""Matching tests against a fake TMDB (no network, no API key needed)."""

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from mediarenamer.config import Settings
from mediarenamer.matcher import choice_key, match, normalize, score
from mediarenamer.parser import parse
from mediarenamer.planner import READY, REVIEW, build_plan
from mediarenamer.store import Store
from mediarenamer.tmdb import TMDBClient
from mediarenamer.web import create_app

MOVIES = {
    "dune": [
        {"id": 438631, "title": "Dune", "original_title": "Dune", "release_date": "2021-09-15", "popularity": 90},
        {"id": 841, "title": "Dune", "original_title": "Dune", "release_date": "1984-12-14", "popularity": 30},
    ],
    "arrival": [
        {"id": 329865, "title": "Arrival", "original_title": "Arrival", "release_date": "2016-11-10", "popularity": 40}
    ],
    "the thing": [
        {"id": 1091, "title": "The Thing", "release_date": "1982-06-25", "popularity": 30},
        {"id": 60935, "title": "The Thing", "release_date": "2011-10-12", "popularity": 20},
    ],
    "amelie": [
        {"id": 194, "title": "Amélie", "original_title": "Le Fabuleux Destin d'Amélie Poulain",
         "release_date": "2001-04-25", "popularity": 30}
    ],
}
SHOWS = {
    "the expanse": [{"id": 63639, "name": "The Expanse", "first_air_date": "2015-12-14", "origin_country": ["US"]}],
    "the office": [
        {"id": 2996, "name": "The Office", "first_air_date": "2001-07-09", "origin_country": ["GB"], "popularity": 30},
        {"id": 2316, "name": "The Office", "first_air_date": "2005-03-24", "origin_country": ["US"], "popularity": 60},
    ],
}
SEASONS = {
    (63639, 1): [{"episode_number": 1, "name": "Dulcinea"}, {"episode_number": 2, "name": "The Big Empty"}],
    (2316, 2): [{"episode_number": 3, "name": "Office Olympics"}],
}
DETAILS = {"/movie/1091": {"id": 1091, "title": "The Thing", "release_date": "1982-06-25"}}


class FakeTMDB:
    def __init__(self):
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/3")
        self.calls.append(str(request.url))
        q = request.url.params.get("query", "").lower()
        if path == "/search/movie":
            return httpx.Response(200, json={"results": MOVIES.get(q, [])})
        if path == "/search/tv":
            return httpx.Response(200, json={"results": SHOWS.get(q, [])})
        if path.startswith("/tv/") and "/season/" in path:
            parts = path.split("/")
            eps = SEASONS.get((int(parts[2]), int(parts[4])))
            return httpx.Response(200, json={"episodes": eps}) if eps else httpx.Response(404, json={})
        if path in DETAILS:
            return httpx.Response(200, json=DETAILS[path])
        return httpx.Response(404, json={})


@pytest.fixture
def fake():
    return FakeTMDB()


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "data" / "test.db")


@pytest.fixture
def client(fake, store):
    http = httpx.Client(base_url="https://api.themoviedb.org/3", transport=httpx.MockTransport(fake))
    return TMDBClient("testkey", store, http=http, max_per_second=1000)


def make(root: Path, *paths: str) -> None:
    for p in paths:
        f = root / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.touch()


def settings(tmp_path: Path) -> Settings:
    return Settings(
        inbox=tmp_path / "inbox", movies_dir=tmp_path / "Movies", tv_dir=tmp_path / "TV",
        data_dir=tmp_path / "data", tmdb_api_key="testkey",
    )


def test_normalize():
    assert normalize("The Office (US)") == "office"
    assert normalize("Amélie") == "amelie"
    assert normalize("Fast & Furious") == "fast and furious"


def test_score_prefers_matching_year():
    assert score("Dune", 2021, "Dune", None, 2021) > score("Dune", 2021, "Dune", None, 1984)


def test_movie_auto_match_picks_right_year(client, store):
    m = match(parse("Dune.2021.1080p.mkv"), client, store)
    assert m.how == "auto" and m.chosen.tmdb_id == 438631


def test_ambiguous_movie_needs_review(client, store):
    m = match(parse("The Thing.mkv"), client, store)  # 1982 or 2011?
    assert m.chosen is None and m.how == "none"
    assert len(m.candidates) == 2
    assert "please pick" in m.problems[0]


def test_remembered_choice_wins(client, store):
    p = parse("The Thing.mkv")
    store.set_choice(choice_key(p), "movie", 1091)
    m = match(p, client, store)
    assert m.how == "chosen" and m.chosen.title == "The Thing" and m.chosen.year == 1982


def test_tv_country_picks_us_office_and_episode_title(client, store):
    m = match(parse("The Office (US)/Season 2/03 - Office Olympics.mkv"), client, store)
    assert m.chosen.tmdb_id == 2316
    assert m.episode_titles == ["Office Olympics"]


def test_missing_episode_flagged(client, store):
    m = match(parse("The.Expanse.S01E09.mkv"), client, store)
    assert m.chosen.tmdb_id == 63639
    assert "episode 9 not found" in m.problems[0]


def test_cache_avoids_repeat_requests(client, store, fake):
    match(parse("Dune.2021.mkv"), client, store)
    n = len(fake.calls)
    match(parse("Dune.2021.720p.mkv"), client, store)
    assert len(fake.calls) == n


def test_bearer_token_goes_in_header(store, fake):
    http = httpx.Client(base_url="https://api.themoviedb.org/3", transport=httpx.MockTransport(fake))
    TMDBClient("eyJhbGciOi.test", store, http=http, max_per_second=1000).search_movie("Arrival")
    assert "api_key" not in fake.calls[-1]


def test_plan_uses_tmdb_names(tmp_path, client, store):
    make(
        tmp_path / "inbox",
        "Dune.2021.2160p/Dune.2021.2160p.mkv",
        "Dune.2021.2160p/Dune.2021.2160p.en.srt",
        "The.Expanse.S01E01.1080p.mkv",
        "The.Expanse.S01E02E03.mkv",  # E03 missing on fake TMDB
        "The Thing.mkv",
    )
    plan = build_plan(settings(tmp_path), client, store)
    by_src = {i.video.source.name: i for i in plan.items}

    dune = by_src["Dune.2021.2160p.mkv"]
    folder = tmp_path / "Movies" / "Dune (2021) [tmdbid-438631]"
    assert dune.status == READY
    assert [m.target for m in dune.moves] == [
        folder / "Dune (2021) [tmdbid-438631].mkv",
        folder / "Dune (2021) [tmdbid-438631].en.srt",
    ]

    ep = by_src["The.Expanse.S01E01.1080p.mkv"]
    assert ep.video.target == (
        tmp_path / "TV" / "The Expanse (2015) [tmdbid-63639]" / "Season 01" / "The Expanse S01E01 - Dulcinea.mkv"
    )
    assert by_src["The.Expanse.S01E02E03.mkv"].status == REVIEW
    assert by_src["The Thing.mkv"].status == REVIEW


def test_web_choose_and_forget(tmp_path, client):
    make(tmp_path / "inbox", "The Thing.mkv")
    app = create_app(settings(tmp_path), client=client)
    web = TestClient(app)
    page = web.get("/").text
    assert "Pick a match" in page and "The Thing (2011)" in page

    key = choice_key(parse("The Thing.mkv"))
    r = web.post("/choose", data={"key": key, "kind": "movie", "manual": "https://www.themoviedb.org/movie/1091-the-thing"})
    assert r.status_code == 200  # followed the redirect back to the page
    assert "The Thing (1982) [tmdbid-1091].mkv" in r.text
    assert "your choice" in r.text

    r = web.post("/forget", data={"key": key})
    assert "Pick a match" in r.text


def test_bad_key_falls_back_with_warning(tmp_path, store):
    def deny(request):
        return httpx.Response(401, json={"status_message": "Invalid API key"})

    http = httpx.Client(base_url="https://api.themoviedb.org/3", transport=httpx.MockTransport(deny))
    bad = TMDBClient("nope", store, http=http, max_per_second=1000)
    make(tmp_path / "inbox", "Dune.2021.mkv")
    plan = build_plan(settings(tmp_path), bad, store)
    assert plan.warnings and "API key" in plan.warnings[0]
    assert plan.items[0].video.target.name == "Dune (2021).mkv"
