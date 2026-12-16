"""Several Movies and TV folders, e.g. media1/Movies and media2/Movies."""

from pathlib import Path

from fastapi.testclient import TestClient

from mediarenamer.config import Settings
from mediarenamer.executor import apply_plan, undo_run
from mediarenamer.missing import missing_report
from mediarenamer.planner import DUPLICATE, READY, build_plan
from mediarenamer.store import Store
from mediarenamer.web import create_app


def write(root: Path, rel: str, text: str = "x") -> Path:
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    return f


def settings(tmp_path: Path) -> Settings:
    return Settings(
        inbox=tmp_path / "inbox", data_dir=tmp_path / "data",
        movies_dir=tmp_path / "media1/Movies", tv_dir=tmp_path / "media1/TV",
        extra_movies_dirs=(tmp_path / "media2/Movies",), extra_tv_dirs=(tmp_path / "media2/TV",),
    )


def test_env_accepts_several_folders(tmp_path, monkeypatch):
    monkeypatch.setenv("MR_MOVIES_DIR", f"{tmp_path}/a/Movies; {tmp_path}/b/Movies")
    monkeypatch.setenv("MR_TV_DIR", f"{tmp_path}/a/TV")
    s = Settings.from_env()
    assert s.movies_dirs == [tmp_path / "a/Movies", tmp_path / "b/Movies"]
    assert s.tv_dirs == [tmp_path / "a/TV"]


def test_inbox_defaults_and_your_pick(tmp_path):
    s = settings(tmp_path)
    store = Store(s.data_dir / "t.db")
    write(tmp_path, "inbox/Arrival.2016.1080p.mkv")
    write(tmp_path, "inbox/The.Expanse.S01E03.mkv")
    write(tmp_path, "media2/TV/The Expanse/Season 01/The Expanse S01E01.mkv")

    items = {i.source.name: i for i in build_plan(s, store=store).items}
    movie, ep = items["Arrival.2016.1080p.mkv"], items["The.Expanse.S01E03.mkv"]
    assert movie.target.is_relative_to((tmp_path / "media1/Movies").resolve())  # new: first folder
    assert ep.target.is_relative_to((tmp_path / "media2/TV").resolve())         # where the show lives
    assert len(movie.dest_options) == 2

    store.set_destination(movie.id, str((tmp_path / "media2/Movies").resolve()))
    plan = build_plan(s, store=store)
    movie = next(i for i in plan.items if i.source.name == "Arrival.2016.1080p.mkv")
    assert movie.target == (tmp_path / "media2/Movies/Arrival (2016)/Arrival (2016).mkv").resolve()
    result = apply_plan(plan, store, s.inbox)
    assert (tmp_path / "media2/Movies/Arrival (2016)/Arrival (2016).mkv").exists()
    undo_run(result.run_id, store, [*s.library_roots, *s.trash_dirs])
    assert (tmp_path / "inbox/Arrival.2016.1080p.mkv").exists()


def test_duplicates_across_shares(tmp_path):
    s = settings(tmp_path)
    store = Store(s.data_dir / "t.db")
    old = write(tmp_path, "media2/Movies/Dune (2021)/Dune (2021).mkv", "old")
    write(tmp_path, "inbox/Dune.2021.2160p.mkv", "new")
    item = build_plan(s, store=store).items[0]
    assert item.status == DUPLICATE and item.duplicates[0].path.name == old.name

    store.set_decision(item.id, "replace")
    plan = build_plan(s, store=store)
    assert plan.items[0].status == READY
    apply_plan(plan, store, s.inbox)
    # the old copy goes to the trash on its own share
    assert [p.read_text() for p in (tmp_path / "media2/Movies/.media-renamer-trash").rglob("*.mkv")] == ["old"]


def test_library_tab_scans_every_folder_and_keeps_files_on_their_share(tmp_path):
    s = settings(tmp_path)
    write(tmp_path, "media1/Movies/arrival.2016/arrival.2016.mkv")
    write(tmp_path, "media2/Movies/dune.2021/dune.2021.mkv")
    write(tmp_path, "media2/TV/The Expanse/Season 1/The.Expanse.S01E01.mkv")
    targets = {i.source.name: i.target for i in build_plan(s, mode="library").items}
    assert targets["arrival.2016.mkv"].is_relative_to((tmp_path / "media1/Movies").resolve())
    assert targets["dune.2021.mkv"].is_relative_to((tmp_path / "media2/Movies").resolve())
    assert targets["The.Expanse.S01E01.mkv"].is_relative_to((tmp_path / "media2/TV").resolve())


def test_library_duplicate_on_two_shares(tmp_path):
    s = settings(tmp_path)
    write(tmp_path, "media1/Movies/Dune (2021)/Dune (2021).mkv")
    write(tmp_path, "media2/Movies/Dune (2021)/Dune (2021).mkv")
    write(tmp_path, "media2/Movies/dune.2021.2160p/dune.2021.2160p.mkv")
    plan = build_plan(s, mode="library")
    item = next(i for i in plan.items if i.source.name == "dune.2021.2160p.mkv")
    assert item.status == DUPLICATE and len(item.duplicates) == 2


def test_missing_episodes_merges_a_show_split_across_shares(tmp_path):
    s = settings(tmp_path)
    write(tmp_path, "media1/TV/Show (2020) [tmdbid-5]/Season 01/Show S01E01.mkv")
    write(tmp_path, "media2/TV/Show (2020) [tmdbid-5]/Season 01/Show S01E02.mkv")

    class Client:
        def tv(self, _):
            return {"name": "Show", "seasons": [{"season_number": 1, "air_date": "2020-01-01"}]}

        def season(self, *_):
            return {"episodes": [{"episode_number": n, "name": f"E{n}", "air_date": "2020-01-01"} for n in (1, 2, 3)]}

    reports, _ = missing_report(s.tv_dirs, Client())
    assert len(reports) == 1
    assert reports[0].missing_count == 1  # only E03; E01 and E02 are on different shares


def test_web_destination_picker(tmp_path):
    s = settings(tmp_path)
    write(tmp_path, "inbox/Arrival.2016.1080p.mkv")
    web = TestClient(create_app(s))
    page = web.get("/").text
    assert "Save to" in page and "media2/Movies" in page and "media1/Movies" in page
    item = build_plan(s).items[0]
    target = str((tmp_path / "media2/Movies").resolve())
    web.post("/destination", data={"item": item.id, "root": target}, headers={"referer": "/"})
    assert "media2/Movies/Arrival (2016)" in web.get("/").text
    # anything that is not one of your folders is ignored
    web.post("/destination", data={"item": item.id, "root": "/etc"}, headers={"referer": "/"})
    assert "media1/Movies/Arrival (2016)" in web.get("/").text
