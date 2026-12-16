"""Build a rename plan. Read-only: nothing here touches the disk except to look."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import naming
from .config import Settings
from .parser import ParsedMedia, parse
from .scanner import MediaGroup, scan

READY = "ready"
REVIEW = "needs review"
CONFLICT = "conflict"
UNCHANGED = "unchanged"


@dataclass
class Move:
    source: Path
    target: Path
    kind: str  # "video" | "subtitle" | "nfo" | "extra"


@dataclass
class PlanItem:
    parsed: ParsedMedia
    moves: list[Move]
    status: str
    reasons: list[str] = field(default_factory=list)

    @property
    def video(self) -> Move:
        return self.moves[0]

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "reasons": self.reasons,
            "parsed": asdict(self.parsed),
            "moves": [
                {"source": str(m.source), "target": str(m.target), "kind": m.kind} for m in self.moves
            ],
        }


@dataclass
class Plan:
    items: list[PlanItem]
    skipped: list[tuple[Path, str]]

    def counts(self) -> dict[str, int]:
        c = Counter(i.status for i in self.items)
        return {s: c.get(s, 0) for s in (READY, REVIEW, CONFLICT, UNCHANGED)}

    def to_dict(self) -> dict:
        return {
            "counts": self.counts(),
            "items": [i.to_dict() for i in self.items],
            "skipped": [{"path": str(p), "reason": r} for p, r in self.skipped],
        }


def _sidecar_moves(group: MediaGroup, video_target: Path) -> list[Move]:
    moves = []
    stem = video_target.stem
    folder = video_target.parent
    for sc in group.sidecars:
        ext = sc.path.suffix.lower()
        if sc.kind == "subtitle":
            target = folder / f"{stem}{naming.subtitle_suffix(sc.tags)}{ext}"
        elif sc.kind == "nfo":
            target = folder / f"{stem}{ext}"
        else:  # extra: keep its own name, inside the extras folder next to the video
            target = folder / sc.tags[0] / (naming.sanitize(sc.path.stem) + ext)
        moves.append(Move(sc.path, target, sc.kind))
    return moves


def _dedupe_sidecar_targets(moves: list[Move]) -> None:
    """Two English subtitles would both become ``.en.srt``; number the later ones."""
    seen: Counter[Path] = Counter()
    for m in moves:
        seen[m.target] += 1
        if seen[m.target] > 1 and m.kind != "video":
            n = seen[m.target]
            m.target = m.target.with_name(f"{m.target.stem}.{n}{m.target.suffix}")


def build_plan(settings: Settings) -> Plan:
    result = scan(settings.inbox, settings.min_video_size_mb)
    items: list[PlanItem] = []
    for group in result.groups:
        parsed = parse(group.relative_hint)
        target = naming.video_target(
            parsed, group.video.suffix, settings.movies_dir, settings.tv_dir
        )
        moves = [Move(group.video, target, "video")] + _sidecar_moves(group, target)
        _dedupe_sidecar_targets(moves)
        problems = parsed.problems
        items.append(PlanItem(parsed, moves, REVIEW if problems else READY, problems))

    _mark_conflicts(items)
    items.sort(key=lambda i: (i.parsed.kind, str(i.video.target).lower()))
    return Plan(items, result.skipped)


def _mark_conflicts(items: list[PlanItem]) -> None:
    owners: dict[Path, list[PlanItem]] = {}
    for item in items:
        for m in item.moves:
            owners.setdefault(m.target, []).append(item)

    for item in items:
        if all(m.source.resolve() == m.target.resolve() for m in item.moves if m.target.exists()) and all(
            m.target.exists() for m in item.moves
        ):
            item.status = UNCHANGED
            item.reasons = []
            continue
        for m in item.moves:
            reason = None
            if len(owners[m.target]) > 1:
                reason = f"another file also wants {m.target.name}"
            elif m.target.exists() and m.target.resolve() != m.source.resolve():
                reason = f"{m.target.name} already exists in the library"
            if reason:
                item.status = CONFLICT
                if reason not in item.reasons:
                    item.reasons.append(reason)
