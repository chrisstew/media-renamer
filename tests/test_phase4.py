"""Duplicates, cleanup, trash, missing episodes and Jellyfin."""

from datetime import date
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

import test_tmdb_matching as fake_tmdb
from mediarenamer.config import Settings
from mediarenamer.executor import apply_cleanup, apply_plan, empty_trash, trash_size, undo_run
from mediarenamer.jellyfin import refresh_library
from mediarenamer.missing import missing_report
from mediarenamer.planner import DUPLICATE, READY, build_plan, cleanup_moves
from mediarenamer.store import Store
from mediarenamer.tmdb import TMDBClient
from mediarenamer.web import create_app


def write(root: Path, rel: str, text: str = "x") -> Path:
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    return f


def settings(tmp_path: Path) -> Settings:
    return Settings(inbox=tmp_path / "inbox", movies_dir=tmp_path / "Movies", tv_dir=tmp_path / "TV",
                    data_dir=tmp_path / "data")


def tree(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}


def roots(s: Settings) -> list[Path]:
    return [s.movies_dir, s.tv_dir, *s.trash_dirs]


# --- duplicates ---------------------------------------------------------------
def test_duplicate_is_flagged_not_picked(tmp_path):
    s = settings(tmp_path)
    write(tmp_path, "Movies/Arrival (2016)/Arrival (2016).mkv", "old 720p")
    write(s.inbox, "Arrival.2016.1080p.BluRay.mkv", "new 1080p copy")
    plan = build_plan(s, store=Store(s.data_dir / "t.db"))
    item = plan.items[0]
    assert item.status == DUPLICATE
    assert [d.path.name for d in item.duplicates] == ["Arrival (2016).mkv"]
    assert item.new_quality.resolution == "1080p"
    # Not applied without a decision.
    assert apply_plan(plan, Store(s.data_dir / "t.db"), s.inbox).run_id is None
    assert (s.inbox / "Arrival.2016.1080p.BluRay.mkv").exists()


def test_replace_moves_old_copy_to_trash_and_undo_restores(tmp_path):
    s = settings(tmp_path)
    store = Store(s.data_dir / "t.db")
    old = write(tmp_path, "Movies/Arrival (2016)/Arrival (2016).mkv", "old")
    write(s.inbox, "Arrival.2016.1080p.mkv", "new copy")
    item = build_plan(s, store=store).items[0]
    store.set_decision(item.id, "replace")

    plan = build_plan(s, store=store)
    assert plan.items[0].status == READY
    result = apply_plan(plan, store, s.inbox)
    assert not result.failed
    assert old.read_text() == "new copy"
    trashed = [p for p in s.trash_for(old).rglob("*.mkv")]
    assert [p.read_text() for p in trashed] == ["old"]  # in the Movies folder's own trash

    undo_run(result.run_id, store, roots(s))
    assert old.read_text() == "old"
    assert (s.inbox / "Arrival.2016.1080p.mkv").read_text() == "new copy"
    assert trash_size(s.trash_dirs)[0] == 0


def test_keep_sends_new_copy_and_sidecars_to_trash(tmp_path):
    s = settings(tmp_path)
    store = Store(s.data_dir / "t.db")
    old = write(tmp_path, "Movies/Arrival (2016)/Arrival (2016).mkv", "old")
    write(s.inbox, "Arrival 2016/Arrival.2016.mkv", "new")
    write(s.inbox, "Arrival 2016/Arrival.2016.en.srt", "subs")
    store.set_decision(build_plan(s, store=store).items[0].id, "keep")
    result = apply_plan(build_plan(s, store=store), store, s.inbox)
    assert result.moved == 2
    assert old.read_text() == "old"
    assert tree(s.inbox) == {str(Path(s.trash_dir.name) / p) for p in tree(s.trash_dir)}
    assert not (s.inbox / "Arrival 2016").exists()


def test_episode_duplicate_matches_by_number(tmp_path):
    s = settings(tmp_path)
    write(tmp_path, "TV/The Expanse/Season 01/The Expanse S01E01 - Dulcinea.mkv")
    write(tmp_path, "TV/The Expanse/Season 01/The Expanse S01E02 - The Big Empty.mkv")
    write(s.inbox, "The.Expanse.S01E01.2160p.mkv")
    write(s.inbox, "The.Expanse.S01E03.mkv")
    by_src = {i.source.name: i for i in build_plan(s).items}
    assert by_src["The.Expanse.S01E01.2160p.mkv"].status == DUPLICATE
    assert [d.path.name for d in by_src["The.Expanse.S01E01.2160p.mkv"].duplicates] == [
        "The Expanse S01E01 - Dulcinea.mkv"
    ]
    assert by_src["The.Expanse.S01E03.mkv"].status == READY


# --- cleanup and trash ---------------------------------------------------------
def test_cleanup_preview_apply_undo_and_empty_trash(tmp_path):
    s = settings(tmp_path)
    store = Store(s.data_dir / "t.db")
    write(s.inbox, "Old.Movie.2001/RARBG.txt", "junk")
    write(s.inbox, "Old.Movie.2001/Sample/old.movie.sample.mkv", "sample")
    write(s.inbox, "Dune.2021/Dune.2021.mkv", "dune")
    write(s.inbox, "Dune.2021/info.txt", "junk 2")
    write(s.inbox, "Orphan/lonely.srt", "kept: might matter")
    (s.inbox / "Empty Folder").mkdir()

    plan = build_plan(s)
    moves, empty = cleanup_moves(plan, s)
    assert sorted(m.source.name for m in moves) == ["RARBG.txt", "info.txt", "old.movie.sample.mkv"]
    assert sorted(d.name for d in empty) == ["Empty Folder", "Old.Movie.2001"]

    result = apply_cleanup(moves, empty, store, s.inbox)
    assert result.moved == 3
    assert not (s.inbox / "Old.Movie.2001").exists()
    assert not (s.inbox / "Empty Folder").exists()
    assert (s.inbox / "Dune.2021/Dune.2021.mkv").exists()
    assert (s.inbox / "Orphan/lonely.srt").exists()
    # The trash is hidden from the next scan.
    assert not any(".media-renamer-trash" in str(p) for p, _ in build_plan(s).skipped)

    undo_run(result.run_id, store, roots(s))
    assert (s.inbox / "Old.Movie.2001/RARBG.txt").read_text() == "junk"

    apply_cleanup(*cleanup_moves(build_plan(s), s), store, s.inbox)
    assert trash_size(s.trash_dir)[0] == 3
    assert empty_trash(s.trash_dir) == 3
    assert not s.trash_dir.exists()


# --- missing episodes -----------------------------------------------------------
def test_missing_episodes(tmp_path, monkeypatch):
    monkeypatch.setitem(fake_tmdb.DETAILS, "/tv/63639", {
        "id": 63639, "name": "The Expanse", "poster_path": "/p.jpg",
        "seasons": [
            {"season_number": 0, "air_date": "2015-01-01"},
            {"season_number": 1, "air_date": "2015-12-14"},
            {"season_number": 2, "air_date": "2017-02-01"},
            {"season_number": 9, "air_date": "2030-01-01"},
        ],
    })
    monkeypatch.setitem(fake_tmdb.SEASONS, (63639, 1), [
        {"episode_number": 1, "name": "Dulcinea", "air_date": "2015-12-14"},
        {"episode_number": 2, "name": "The Big Empty", "air_date": "2015-12-15"},
        {"episode_number": 3, "name": "Remember the Cant", "air_date": "2015-12-22"},
        {"episode_number": 4, "name": "Future", "air_date": "2099-01-01"},
    ])
    tv = tmp_path / "TV"
    write(tv, "The Expanse (2015) [tmdbid-63639]/Season 01/The Expanse S01E01 - Dulcinea.mkv")
    write(tv, "The Expanse (2015) [tmdbid-63639]/Season 01/The Expanse S01E03 - Remember the Cant.mkv")
    write(tv, "Some Old Show/Season 1/ep1.mkv")
    store = Store(tmp_path / "t.db")
    http = httpx.Client(base_url="https://api.themoviedb.org/3", transport=httpx.MockTransport(fake_tmdb.FakeTMDB()))
    client = TMDBClient("k", store, http=http, max_per_second=1000)

    reports, untagged = missing_report(tv, client, today=date(2026, 12, 16))
    assert untagged == ["Some Old Show"]
    r = reports[0]
    assert r.name == "The Expanse" and r.missing_count == 1
    s1 = r.seasons[0]
    assert (s1.season, s1.have, s1.aired, s1.missing) == (1, 2, 3, [(2, "The Big Empty")])
    assert r.seasons_not_owned == [2]


# --- jellyfin --------------------------------------------------------------------
def test_jellyfin_refresh():
    seen = {}

    def ok(request):
        seen["auth"] = request.headers.get("Authorization")
        seen["path"] = request.url.path
        return httpx.Response(204)

    good = refresh_library("http://jf:8096/", "abc", http=httpx.Client(transport=httpx.MockTransport(ok)))
    assert good == (True, "Jellyfin library scan started.")
    assert seen == {"auth": 'MediaBrowser Token="abc"', "path": "/Library/Refresh"}

    bad = refresh_library("http://jf:8096", "x", http=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(401))))
    assert bad[0] is False and "API key" in bad[1]


# --- web -------------------------------------------------------------------------
def test_web_duplicate_decision_and_cleanup(tmp_path):
    s = settings(tmp_path)
    write(tmp_path, "Movies/Arrival (2016)/Arrival (2016).mkv", "old")
    write(s.inbox, "Arrival.2016.1080p.mkv", "new")
    write(s.inbox, "readme.txt", "junk")
    app = create_app(s)
    web = TestClient(app)
    page = web.get("/").text
    assert "Which copy do you want to keep?" in page
    assert "Leftovers" in page and "readme.txt" in page

    item = build_plan(s, store=app.state.store).items[0]
    r = web.post("/decide", data={"item": item.id, "choice": "replace"})
    assert "Will <b>replace</b>" in r.text

    r = web.post("/cleanup")
    assert "Cleanup #1" in r.text
    assert not (s.inbox / "readme.txt").exists()
    assert "Empty trash" in r.text

    assert "Missing episodes" in web.get("/episodes").text


def test_duplicate_found_in_folder_without_tag(tmp_path):
    s = settings(tmp_path)
    write(tmp_path, "Movies/Dune (2021)/Dune.mkv", "old")
    write(tmp_path, "Movies/Dune (1984)/Dune (1984).mkv", "the other Dune")
    write(tmp_path, "TV/The Expanse/Season 1/The Expanse S01E01.mkv")
    write(s.inbox, "Dune.2021.2160p.mkv")
    write(s.inbox, "The.Expanse.S01E01.mkv")
    # Pretend TMDB tagged them: names with an ID tag still find the untagged folders.
    from mediarenamer.library import existing_copies
    movie = tmp_path / "Movies/Dune (2021) [tmdbid-438631]/Dune (2021) [tmdbid-438631].mkv"
    assert [p.name for p in existing_copies(movie, False, set())] == ["Dune.mkv"]
    ep = tmp_path / "TV/The Expanse (2015) [tmdbid-63639]/Season 01/The Expanse S01E01 - Dulcinea.mkv"
    assert [p.name for p in existing_copies(ep, True, set())] == ["The Expanse S01E01.mkv"]
    statuses = {i.source.name: i.status for i in build_plan(s).items}
    assert statuses == {"Dune.2021.2160p.mkv": DUPLICATE, "The.Expanse.S01E01.mkv": DUPLICATE}
