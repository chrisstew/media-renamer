import errno
import os
from pathlib import Path

from fastapi.testclient import TestClient

from mediarenamer import executor
from mediarenamer.__main__ import main
from mediarenamer.config import Settings
from mediarenamer.executor import apply_plan, item_id, undo_run
from mediarenamer.planner import build_plan
from mediarenamer.store import Store
from mediarenamer.web import create_app

FILES = {
    "Dune.2021.1080p/Dune.2021.1080p.mkv": "dune video",
    "Dune.2021.1080p/Dune.2021.1080p.en.srt": "dune subs",
    "Dune.2021.1080p/Featurettes/Making Of.mkv": "extra",
    "Dune.2021.1080p/RARBG.txt": "junk",
    "The.Expanse.S01E01.mkv": "expanse 1",
    "The.Expanse.S01E02.mkv": "expanse 2",
    "Home video.mp4": "needs review",
}


def setup(tmp_path: Path) -> tuple[Settings, Store]:
    inbox = tmp_path / "inbox"
    for rel, text in FILES.items():
        f = inbox / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    s = Settings(inbox=inbox, movies_dir=tmp_path / "Movies", tv_dir=tmp_path / "TV", data_dir=tmp_path / "data")
    return s, Store(s.data_dir / "test.db")


def tree(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()}


def test_apply_then_undo_restores_everything(tmp_path):
    s, store = setup(tmp_path)
    before = tree(tmp_path / "inbox")

    result = apply_plan(build_plan(s), store, s.inbox)
    assert not result.failed
    assert result.moved == 5  # Dune video, subs, extra + 2 episodes

    movies = tree(tmp_path / "Movies")
    assert movies == {
        "Dune (2021)/Dune (2021).mkv": "dune video",
        "Dune (2021)/Dune (2021).en.srt": "dune subs",
        "Dune (2021)/featurettes/Making Of.mkv": "extra",
    }
    assert set(tree(tmp_path / "TV")) == {
        "The Expanse/Season 01/The Expanse S01E01.mkv",
        "The Expanse/Season 01/The Expanse S01E02.mkv",
    }
    # Only the review item and the junk file are left in the inbox.
    assert tree(s.inbox) == {"Dune.2021.1080p/RARBG.txt": "junk", "Home video.mp4": "needs review"}

    undo = undo_run(result.run_id, store, [s.movies_dir, s.tv_dir])
    assert not undo.failed and undo.moved == 5
    assert tree(s.inbox) == before
    assert not any(p.is_file() for p in (tmp_path / "Movies").rglob("*"))
    assert not (tmp_path / "Movies" / "Dune (2021)").exists()  # created folders removed
    assert store.runs()[0]["undone_at"] is not None


def test_only_selected_items(tmp_path):
    s, store = setup(tmp_path)
    plan = build_plan(s)
    pick = next(i for i in plan.items if i.video.source.name == "The.Expanse.S01E01.mkv")
    result = apply_plan(plan, store, s.inbox, only={item_id(pick)})
    assert result.moved == 1
    assert (s.inbox / "The.Expanse.S01E02.mkv").exists()


def test_never_overwrites(tmp_path):
    s, store = setup(tmp_path)
    plan = build_plan(s)
    # Something appears at the target after the plan was made.
    clash = tmp_path / "TV" / "The Expanse" / "Season 01" / "The Expanse S01E01.mkv"
    clash.parent.mkdir(parents=True)
    clash.write_text("already here")
    result = apply_plan(plan, store, s.inbox)
    assert len(result.failed) == 1 and "already exists" in result.failed[0][1]
    assert clash.read_text() == "already here"
    assert (s.inbox / "The.Expanse.S01E01.mkv").read_text() == "expanse 1"


def test_cross_filesystem_copy(tmp_path, monkeypatch):
    s, store = setup(tmp_path)
    real_rename = os.rename

    def rename(src, dst):
        if not str(src).endswith(".partial") and "inbox" in str(src):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_rename(src, dst)

    monkeypatch.setattr(executor.os, "rename", rename)
    result = apply_plan(build_plan(s), store, s.inbox)
    assert not result.failed
    assert (tmp_path / "Movies/Dune (2021)/Dune (2021).mkv").read_text() == "dune video"
    assert not list(tmp_path.rglob("*.partial"))


def test_undo_after_crash_mid_run(tmp_path):
    s, store = setup(tmp_path)
    src = s.inbox / "The.Expanse.S01E01.mkv"
    dst = tmp_path / "TV" / "moved.mkv"
    run = store.start_run()
    store.add_move(run, 1, str(src), str(dst), "video", src.stat().st_size)
    dst.parent.mkdir()
    os.rename(src, dst)  # the move happened, but the crash came before "done" was written
    result = undo_run(run, store, [s.movies_dir, s.tv_dir])
    assert result.moved == 1 and src.read_text() == "expanse 1"


def test_undo_leaves_changed_files_alone(tmp_path):
    s, store = setup(tmp_path)
    result = apply_plan(build_plan(s), store, s.inbox)
    moved = tmp_path / "TV/The Expanse/Season 01/The Expanse S01E01.mkv"
    moved.write_text("re-encoded, different size")
    undo = undo_run(result.run_id, store, [s.movies_dir, s.tv_dir])
    assert len(undo.failed) == 1 and "changed size" in undo.failed[0][1]
    assert moved.exists()
    assert store.runs()[0]["undone_at"] is None  # stays undoable after you fix it


def test_web_apply_history_undo(tmp_path):
    s, _ = setup(tmp_path)
    web = TestClient(create_app(s))
    page = web.get("/").text
    assert "Apply <span id=\"apply-n2\">3</span> ready" in page
    plan = build_plan(s)
    ids = [item_id(i) for i in plan.items if i.status == "ready"]

    r = web.post("/apply", data={"ids": ids})
    assert "Run #1" in r.text and "done" in r.text
    assert (tmp_path / "Movies/Dune (2021)/Dune (2021).mkv").exists()

    r = web.post("/undo", data={"run_id": 1})
    assert "undone" in r.text
    assert (s.inbox / "Dune.2021.1080p/Dune.2021.1080p.mkv").exists()


def test_cli_apply_and_undo(tmp_path, monkeypatch, capsys):
    s, _ = setup(tmp_path)
    monkeypatch.chdir(tmp_path)
    for var in ("TMDB_API_KEY",):
        monkeypatch.delenv(var, raising=False)
    flags = ["--inbox", str(s.inbox), "--movies", str(s.movies_dir), "--tv", str(s.tv_dir)]
    main(["apply", "--yes", *flags])
    out = capsys.readouterr().out
    assert "Run #1: moved 5 file(s)." in out
    main(["undo", "1", *flags])
    assert "Moved 5 file(s) back." in capsys.readouterr().out
    assert (s.inbox / "The.Expanse.S01E02.mkv").exists()
