"""Apply a plan (move files) and undo it, journalling every step first.

Safety rules:
* Only items with status "ready" are applied.
* A file is never overwritten: if the target exists, that move fails and is reported.
* Each move is written to the journal *before* it happens and marked done after,
  so a crash or a dropped network share leaves a record that undo can follow.
* On the same filesystem a move is an instant rename. Across filesystems the file is
  copied to ``<target>.partial``, the size is checked, then it is renamed into place
  and only then is the source deleted.
"""

from __future__ import annotations

import errno
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .planner import READY, Move, Plan, PlanItem
from .config import TRASH_NAME
from .store import Store

IGNORE_FILE = ".ignore"  # an empty one makes Jellyfin skip the folder
TRASH_KINDS = ("replaced", "discarded", "cleanup")


def item_id(item: PlanItem) -> str:
    return item.id


@dataclass
class RunResult:
    run_id: int | None
    moved: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)  # (path, error)
    skipped_items: int = 0


def _move_file(source: Path, target: Path) -> None:
    if target.exists():
        if str(source) != str(target) and _same_file(source, target):
            # Case-only rename on a case-insensitive drive (Windows, most SMB shares):
            # go through a temporary name so the new spelling sticks.
            tmp = source.with_name(source.name + ".renaming")
            os.rename(source, tmp)
            os.rename(tmp, target)
            return
        raise FileExistsError(f"{target} already exists")
    try:
        os.rename(source, target)
        return
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
    # Different filesystem: copy, verify, swap in, then remove the original.
    partial = target.with_name(target.name + ".partial")
    shutil.copy2(source, partial)
    if partial.stat().st_size != source.stat().st_size:
        partial.unlink(missing_ok=True)
        raise OSError(f"copy of {source.name} is incomplete")
    if target.exists():
        partial.unlink(missing_ok=True)
        raise FileExistsError(f"{target} already exists")
    os.rename(partial, target)
    source.unlink()


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _make_parents(path: Path, run_id: int, store: Store) -> None:
    missing = []
    d = path.parent
    while not d.exists():
        missing.append(d)
        d = d.parent
    for d in reversed(missing):
        d.mkdir()
        store.add_created_dir(run_id, str(d))


def _remove_empty_dirs(start: Path, stop_at: Path) -> None:
    """Remove ``start`` and its parents while they are empty, never ``stop_at`` itself."""
    try:
        start = start.resolve()
        stop_at = stop_at.resolve()
    except OSError:
        return
    d = start
    while d != stop_at and d.is_relative_to(stop_at):
        try:
            d.rmdir()  # only succeeds when empty
        except OSError:
            return
        d = d.parent


def apply_plan(plan: Plan, store: Store, inbox: Path | list[Path], only: set[str] | None = None) -> RunResult:
    """Move every ready item (or only those whose ``item_id`` is in ``only``)."""
    chosen = [i for i in plan.items if i.status == READY and (only is None or item_id(i) in only)]
    result = _run([m for i in chosen for m in i.moves], store, inbox, "apply")
    result.skipped_items = len(plan.items) - len(chosen)
    return result


def apply_cleanup(moves: list[Move], empty_dirs: list[Path], store: Store, inbox: Path) -> RunResult:
    """Move leftovers to the trash (undoable), then remove the inbox folders left empty."""
    result = _run(moves, store, inbox, "cleanup")
    for d in sorted(empty_dirs, key=lambda p: len(p.parts), reverse=True):
        for sub in sorted((p for p in d.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
            _try_rmdir(sub)
        _try_rmdir(d)
    return result


def _try_rmdir(d: Path) -> None:
    try:
        d.rmdir()
    except OSError:
        pass


def _run(moves: list[Move], store: Store, inbox: Path | list[Path], kind: str) -> RunResult:
    roots = [inbox] if isinstance(inbox, Path) else list(inbox)
    result = RunResult(run_id=None)
    if not moves:
        return result
    run_id = store.start_run(kind)
    result.run_id = run_id
    for seq, mv in enumerate(moves, start=1):
        try:
            size = mv.source.stat().st_size
        except OSError as e:
            result.failed.append((str(mv.source), f"cannot read source: {e.strerror}"))
            continue
        store.add_move(run_id, seq, str(mv.source), str(mv.target), mv.kind, size)
        try:
            _make_parents(mv.target, run_id, store)
            if mv.kind in TRASH_KINDS:
                _mark_trash(mv.target)
            _move_file(mv.source, mv.target)
        except OSError as e:
            msg = str(e) if isinstance(e, FileExistsError) else (e.strerror or str(e))
            store.set_move_state(run_id, seq, "failed", msg)
            result.failed.append((str(mv.source), msg))
            continue
        store.set_move_state(run_id, seq, "done")
        result.moved += 1
        for root in roots:
            if mv.source.parent.resolve().is_relative_to(root.resolve()):
                _remove_empty_dirs(mv.source.parent, root)
                break
        if mv.kind == "replaced":
            _try_rmdir(mv.source.parent)  # the old copy's library folder, if now empty
    store.finish_run(run_id)
    return result


def _trash_list(trash: Path | list[Path]) -> list[Path]:
    return [trash] if isinstance(trash, Path) else list(trash)


def trash_size(trash: Path | list[Path]) -> tuple[int, int]:
    """(file count, bytes) in the trash folder(s)."""
    files = [
        f for t in _trash_list(trash) if t.is_dir()
        for f in t.rglob("*") if f.is_file() and f != t / IGNORE_FILE
    ]
    return len(files), sum(f.stat().st_size for f in files)


def empty_trash(trash: Path | list[Path]) -> int:
    """Delete the trash for good. Runs that used it can then no longer be fully undone."""
    count, _ = trash_size(trash)
    for t in _trash_list(trash):
        if t.is_dir():
            shutil.rmtree(t)
    return count


def _mark_trash(target: Path) -> None:
    """Put an empty ``.ignore`` in the trash folder a move goes to, so Jellyfin skips it."""
    for d in target.parents:
        if d.name == TRASH_NAME:
            marker = d / IGNORE_FILE
            if not marker.exists():
                try:
                    marker.touch()
                except OSError:
                    pass
            return


def undo_run(run_id: int, store: Store, library_roots: list[Path]) -> RunResult:
    """Move every file of a run back to where it was, newest move first."""
    result = RunResult(run_id=run_id)
    moves = store.run_moves(run_id)
    if not moves:
        raise ValueError(f"run {run_id} not found or has no moves")
    for mv in reversed(moves):
        source, target = Path(mv["source"]), Path(mv["target"])
        state = mv["state"]
        if state == "pending":
            # Crashed mid-move: work out where the file actually is.
            if source.exists() and not target.exists():
                store.set_move_state(run_id, mv["seq"], "undone")
                continue
            state = "done" if target.exists() and not source.exists() else state
        if state != "done":
            continue
        try:
            if not target.exists():
                raise FileNotFoundError(f"{target.name} is no longer where it was moved to")
            if target.stat().st_size != mv["size"]:
                raise OSError(f"{target.name} has changed size since it was moved; left in place")
            source.parent.mkdir(parents=True, exist_ok=True)
            _move_file(target, source)
        except OSError as e:
            msg = str(e) if isinstance(e, (FileExistsError, FileNotFoundError)) else (e.strerror or str(e))
            store.set_move_state(run_id, mv["seq"], "undo_failed", msg)
            result.failed.append((str(target), msg))
            continue
        store.set_move_state(run_id, mv["seq"], "undone")
        result.moved += 1
        for root in library_roots:
            if target.parent.resolve().is_relative_to(root.resolve()):
                _remove_empty_dirs(target.parent, root)

    # Folders this run created and that are now empty.
    for d in sorted(store.created_dirs(run_id), key=len, reverse=True):
        try:
            Path(d).rmdir()
        except OSError:
            pass
    if not result.failed:
        store.mark_run_undone(run_id)
    return result
