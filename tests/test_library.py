"""Library tab: tidy the existing Movies and TV folders in place."""

import os
from pathlib import Path

from fastapi.testclient import TestClient

from mediarenamer.__main__ import main
from mediarenamer.config import Settings
from mediarenamer.executor import _move_file, apply_plan, undo_run
from mediarenamer.planner import DUPLICATE, READY, UNCHANGED, build_plan
from mediarenamer.store import Store
from mediarenamer.web import create_app


def write(root: Path, rel: str, text: str | None = None) -> Path:
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text if text is not None else rel)
    return f


def settings(tmp_path: Path) -> Settings:
    return Settings(inbox=tmp_path / "inbox", movies_dir=tmp_path / "Movies", tv_dir=tmp_path / "TV",
                    data_dir=tmp_path / "data")


def snapshot(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in root.rglob("*") if p.is_file() and "data" not in p.parts}


MESSY = [
    "Movies/dune.2021.1080p.web/dune.2021.1080p.web.mkv",
    "Movies/dune.2021.1080p.web/dune.2021.1080p.web.en.srt",
    "Movies/dune.2021.1080p.web/poster.jpg",
    "Movies/Arrival (2016)/Arrival (2016).mkv",
    "Movies/Arrival (2016)/poster.jpg",
    "TV/The Office (US)/poster.jpg",
    "TV/The Office (US)/Season 2/03 - Office Olympics.mkv",
    "TV/The Office (US)/Season 2/04 - The Fire.mkv",
    "TV/The Office (US)/Season 2/season02-poster.jpg",
]


def test_library_plan_apply_undo(tmp_path):
    s = settings(tmp_path)
    for rel in MESSY:
        write(tmp_path, rel)
    (tmp_path / "inbox").mkdir()
    before = snapshot(tmp_path)

    plan = build_plan(s, mode="library")
    by_src = {i.source.name: i for i in plan.items}
    assert by_src["Arrival (2016).mkv"].status == UNCHANGED
    dune = by_src["dune.2021.1080p.web.mkv"]
    assert dune.status == READY
    assert {(m.kind, m.target.name) for m in dune.moves} == {
        ("video", "Dune (2021).mkv"), ("subtitle", "Dune (2021).en.srt"), ("artwork", "poster.jpg"),
    }

    store = Store(s.data_dir / "t.db")
    result = apply_plan(plan, store, [s.movies_dir, s.tv_dir])
    assert not result.failed
    after = snapshot(tmp_path)
    assert after == {
        "Movies/Dune (2021)/Dune (2021).mkv": MESSY[0],
        "Movies/Dune (2021)/Dune (2021).en.srt": MESSY[1],
        "Movies/Dune (2021)/poster.jpg": MESSY[2],
        "Movies/Arrival (2016)/Arrival (2016).mkv": MESSY[3],
        "Movies/Arrival (2016)/poster.jpg": MESSY[4],
        "TV/The Office (US)/poster.jpg": MESSY[5],
        "TV/The Office (US)/Season 02/The Office (US) S02E03 - Office Olympics.mkv": MESSY[6],
        "TV/The Office (US)/Season 02/The Office (US) S02E04 - The Fire.mkv": MESSY[7],
        "TV/The Office (US)/Season 02/season02-poster.jpg": MESSY[8],
    }
    assert not (tmp_path / "Movies/dune.2021.1080p.web").exists()
    assert not (tmp_path / "TV/The Office (US)/Season 2").exists()
    assert build_plan(s, mode="library").counts()["ready"] == 0  # tidy now

    undo_run(result.run_id, store, [s.movies_dir, s.tv_dir])
    assert snapshot(tmp_path) == before


def test_movies_folder_means_movie(tmp_path):
    s = settings(tmp_path)
    write(tmp_path, "Movies/Blade.Runner.1982.Final.Cut.mkv")
    item = build_plan(s, mode="library").items[0]
    assert item.parsed.kind == "movie"
    assert item.target.parent.name == "Blade Runner (1982)"


def test_library_duplicates_flagged_and_parts_not(tmp_path):
    s = settings(tmp_path)
    write(tmp_path, "Movies/Dune (2021)/Dune (2021).mkv")
    write(tmp_path, "Movies/Dune.2021.720p.mkv")
    write(tmp_path, "Movies/Some Movie (2005)/Some.Movie.2005.CD1.avi")
    write(tmp_path, "Movies/Some Movie (2005)/Some.Movie.2005.CD2.avi")
    by_src = {i.source.name: i for i in build_plan(s, mode="library").items}
    assert by_src["Dune.2021.720p.mkv"].status == DUPLICATE
    assert [d.path.name for d in by_src["Dune.2021.720p.mkv"].duplicates] == ["Dune (2021).mkv"]
    assert by_src["Some.Movie.2005.CD1.avi"].status == READY
    assert by_src["Some.Movie.2005.CD2.avi"].status == READY


def test_same_file_different_spelling(tmp_path):
    a = write(tmp_path, "a.mkv", "data")
    b = tmp_path / "A-link.mkv"
    os.link(a, b)  # same file under two names, like a case-only rename on Windows
    _move_file(a, b)
    assert b.read_text() == "data" and not a.exists()


def test_web_library_tab_and_cli(tmp_path, monkeypatch, capsys):
    s = settings(tmp_path)
    for rel in MESSY:
        write(tmp_path, rel)
    web = TestClient(create_app(s))
    page = web.get("/library").text
    assert "<h1>Library</h1>" in page and "1 already named right" in page
    assert "Dune (2021).mkv" in page and 'name="mode" value="library"' in page
    assert "Arrival (2016).mkv</div>" not in page  # tidy items aren't listed

    monkeypatch.chdir(tmp_path)
    flags = ["--movies", str(s.movies_dir), "--tv", str(s.tv_dir), "--inbox", str(tmp_path / "inbox")]
    main(["apply", "--library", "--yes", *flags])
    assert "Run #" in capsys.readouterr().out
    assert (tmp_path / "Movies/Dune (2021)/Dune (2021).mkv").exists()


def test_library_duplicate_choice_resolves_both(tmp_path):
    s = settings(tmp_path)
    write(tmp_path, "Movies/Dune (2021)/Dune (2021).mkv", "old")
    write(tmp_path, "Movies/dune.2021.2160p/dune.2021.2160p.mkv", "new")
    store = Store(s.data_dir / "t.db")
    plan = build_plan(s, store=store, mode="library")
    statuses = {i.source.name: i.status for i in plan.items}
    assert statuses == {"Dune (2021).mkv": UNCHANGED, "dune.2021.2160p.mkv": DUPLICATE}

    dup = next(i for i in plan.items if i.status == DUPLICATE)
    store.set_decision(dup.id, "replace")
    plan = build_plan(s, store=store, mode="library")
    assert [i.status for i in plan.items if i.status != UNCHANGED] == [READY]
    apply_plan(plan, store, [s.movies_dir, s.tv_dir])
    assert (tmp_path / "Movies/Dune (2021)/Dune (2021).mkv").read_text() == "new"
