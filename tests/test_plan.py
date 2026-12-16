from pathlib import Path

from fastapi.testclient import TestClient

from mediarenamer.config import Settings
from mediarenamer.planner import CONFLICT, DUPLICATE, READY, REVIEW, build_plan
from mediarenamer.web import create_app


def make(root: Path, *paths: str) -> None:
    for p in paths:
        f = root / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.touch()


def settings(tmp_path: Path) -> Settings:
    return Settings(
        inbox=tmp_path / "inbox", movies_dir=tmp_path / "Movies", tv_dir=tmp_path / "TV", data_dir=tmp_path / "data"
    )


def test_movie_with_sidecars_and_extras(tmp_path):
    make(
        tmp_path / "inbox",
        "Dune.2021.1080p.WEB/Dune.2021.1080p.WEB.mkv",
        "Dune.2021.1080p.WEB/Dune.2021.1080p.WEB.eng.srt",
        "Dune.2021.1080p.WEB/Subs/English.Forced.srt",
        "Dune.2021.1080p.WEB/Dune.2021.1080p.WEB.nfo",
        "Dune.2021.1080p.WEB/Featurettes/Making of Dune.mkv",
        "Dune.2021.1080p.WEB/Sample/dune-sample.mkv",
        "Dune.2021.1080p.WEB/RARBG.txt",
    )
    plan = build_plan(settings(tmp_path))
    assert len(plan.items) == 1
    item = plan.items[0]
    assert item.status == READY
    folder = tmp_path / "Movies" / "Dune (2021)"
    targets = {m.kind: [] for m in item.moves}
    for m in item.moves:
        targets[m.kind].append(m.target)
    assert targets["video"] == [folder / "Dune (2021).mkv"]
    assert sorted(targets["subtitle"]) == [folder / "Dune (2021).en.forced.srt", folder / "Dune (2021).en.srt"]
    assert targets["nfo"] == [folder / "Dune (2021).nfo"]
    assert targets["extra"] == [folder / "featurettes" / "Making of Dune.mkv"]
    reasons = {r for _, r in plan.skipped}
    assert reasons == {"sample", "not a video or sidecar"}


def test_episodes_and_review(tmp_path):
    make(
        tmp_path / "inbox",
        "The.Expanse.S01E01.mkv",
        "The.Expanse.S01E02.mkv",
        "Random Home Video.mp4",
    )
    plan = build_plan(settings(tmp_path))
    statuses = sorted(i.status for i in plan.items)
    assert statuses == sorted([READY, READY, REVIEW])


def test_conflicts(tmp_path):
    make(tmp_path / "inbox", "Dune.2021.720p.mkv", "Dune.2021.1080p.mkv", "Arrival.2016.mkv")
    make(tmp_path, "Movies/Arrival (2016)/Arrival (2016).mkv")
    plan = build_plan(settings(tmp_path))
    by_src = {i.video.source.name: i for i in plan.items}
    assert by_src["Dune.2021.720p.mkv"].status == CONFLICT
    assert by_src["Dune.2021.1080p.mkv"].status == CONFLICT
    assert by_src["Arrival.2016.mkv"].status == DUPLICATE
    assert "already in your library" in by_src["Arrival.2016.mkv"].reasons[0]


def test_plan_touches_nothing(tmp_path):
    make(tmp_path / "inbox", "Dune.2021.mkv")
    before = sorted(p for p in tmp_path.rglob("*"))  # no TMDB, so no database either
    build_plan(settings(tmp_path))
    assert sorted(p for p in tmp_path.rglob("*")) == before


def test_web_page_and_api(tmp_path):
    make(tmp_path / "inbox", "Dune.2021.mkv", "The.Expanse.S01E01.mkv")
    client = TestClient(create_app(settings(tmp_path)))
    page = client.get("/")
    assert page.status_code == 200
    assert "Dune (2021).mkv" in page.text
    assert "The Expanse S01E01.mkv" in page.text
    api = client.get("/api/plan").json()
    assert api["counts"]["ready"] == 2


def test_web_missing_inbox(tmp_path):
    client = TestClient(create_app(settings(tmp_path)))
    assert "Inbox folder not found" in client.get("/").text
