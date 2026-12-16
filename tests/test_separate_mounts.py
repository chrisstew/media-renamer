"""Inbox, Movies and TV mounted separately (the Docker setup): moves across them are copies."""

import errno
import os
import shutil
from pathlib import Path

from mediarenamer import executor
from mediarenamer.config import TRASH_NAME, Settings
from mediarenamer.executor import apply_plan, empty_trash, trash_size, undo_run
from mediarenamer.planner import DUPLICATE, build_plan
from mediarenamer.store import Store

MOUNTS = ("inbox", "Movies", "TV")


def mount_of(tmp_path: Path, p) -> str:
    return Path(p).relative_to(tmp_path).parts[0]


def separate_mounts(tmp_path, monkeypatch) -> list[tuple[str, str]]:
    """Make os.rename fail across the three folders, like separate Docker volumes; log copies."""
    real_rename, real_copy = os.rename, shutil.copy2
    copies: list[tuple[str, str]] = []

    def rename(src, dst):
        if mount_of(tmp_path, src) != mount_of(tmp_path, dst):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_rename(src, dst)

    def copy2(src, dst):
        copies.append((mount_of(tmp_path, src), mount_of(tmp_path, dst)))
        return real_copy(src, dst)

    monkeypatch.setattr(executor.os, "rename", rename)
    monkeypatch.setattr(executor.shutil, "copy2", copy2)
    return copies


def write(root: Path, rel: str, text: str) -> None:
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)


def tree(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob("*"))
            if p.is_file() and p.parts[len(root.parts)] in MOUNTS}


def test_apply_and_undo_across_mounts_with_duplicate(tmp_path, monkeypatch):
    for m in MOUNTS:
        (tmp_path / m).mkdir()
    write(tmp_path, "inbox/Dune.2021.2160p/Dune.2021.2160p.mkv", "new dune")
    write(tmp_path, "inbox/Dune.2021.2160p/Dune.2021.2160p.en.srt", "subs")
    write(tmp_path, "inbox/The.Expanse.S01E01.mkv", "expanse")
    write(tmp_path, "Movies/Dune (2021)/Dune (2021).mkv", "old dune")
    s = Settings(inbox=tmp_path / "inbox", movies_dir=tmp_path / "Movies", tv_dir=tmp_path / "TV",
                 data_dir=tmp_path / "data")
    store = Store(s.data_dir / "t.db")
    before = tree(tmp_path)
    copies = separate_mounts(tmp_path, monkeypatch)

    dup = next(i for i in build_plan(s, store=store).items if i.status == DUPLICATE)
    store.set_decision(dup.id, "replace")
    result = apply_plan(build_plan(s, store=store), store, s.inbox)
    assert not result.failed and result.moved == 4

    assert (tmp_path / "Movies/Dune (2021)/Dune (2021).mkv").read_text() == "new dune"
    old = [p for p in (s.movies_dir / TRASH_NAME).rglob("*.mkv")]
    assert [p.read_text() for p in old] == ["old dune"]          # trashed on its own mount
    assert (s.movies_dir / TRASH_NAME / ".ignore").exists()     # Jellyfin skips it
    assert not (s.inbox / TRASH_NAME).exists()
    assert ("Movies", "inbox") not in copies                     # trashing never copied
    assert set(copies) == {("inbox", "Movies"), ("inbox", "TV")}
    assert not list(tmp_path.rglob("*.partial"))
    assert trash_size(s.trash_dirs) == (1, len("old dune"))

    copies.clear()
    undo = undo_run(result.run_id, store, [s.movies_dir, s.tv_dir, *s.trash_dirs])
    assert not undo.failed
    assert tree(tmp_path) == before | {f"Movies/{TRASH_NAME}/.ignore": ""}
    assert set(copies) == {("Movies", "inbox"), ("TV", "inbox")}
    assert store.runs()[0]["undone_at"] is not None


def test_empty_trash_clears_every_folder(tmp_path):
    s = Settings(inbox=tmp_path / "inbox", movies_dir=tmp_path / "Movies", tv_dir=tmp_path / "TV")
    for t in s.trash_dirs:
        write(t, "x/a.mkv", "12345")
        (t / ".ignore").touch()
    assert trash_size(s.trash_dirs) == (3, 15)
    assert empty_trash(s.trash_dirs) == 3
    assert not any(t.exists() for t in s.trash_dirs)
