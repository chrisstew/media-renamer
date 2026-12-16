"""Build a rename plan. Read-only: nothing here touches the disk except to look."""

from __future__ import annotations

import hashlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path

from . import naming
from .library import Quality, existing_copies, quality
from .config import Settings
from .matcher import Match, match
from .parser import ParsedMedia, parse
from .scanner import MediaGroup, scan
from .store import Store
from .tmdb import TMDBClient, TMDBError

READY = "ready"
REVIEW = "needs review"
CONFLICT = "conflict"
UNCHANGED = "unchanged"
DUPLICATE = "duplicate"

# Leftovers the cleanup may move to the trash.
CLEANABLE_REASONS = ("sample", "not a video or sidecar", "smaller than")


@dataclass
class Move:
    source: Path
    target: Path
    kind: str  # "video" | "subtitle" | "nfo" | "extra" | "replaced" | "discarded" | "cleanup"


@dataclass
class Duplicate:
    path: Path
    quality: Quality


@dataclass
class PlanItem:
    parsed: ParsedMedia
    moves: list[Move]
    status: str
    reasons: list[str] = field(default_factory=list)
    match: Match | None = None
    duplicates: list[Duplicate] = field(default_factory=list)
    new_quality: Quality | None = None
    decision: str | None = None  # "replace" | "keep", once you chose
    source: Path | None = None
    target: Path | None = None

    @property
    def id(self) -> str:
        return item_id_for(self.source or self.moves[0].source)

    @property
    def video(self) -> Move:
        """The main video move (what the item is about), whatever else moves with it."""
        for m in self.moves:
            if m.kind in ("video", "discarded") and m.source == self.source:
                return m
        return Move(self.source, self.target, "video") if self.source else self.moves[0]

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "reasons": self.reasons,
            "parsed": asdict(self.parsed),
            "match": asdict(self.match) if self.match else None,
            "moves": [
                {"source": str(m.source), "target": str(m.target), "kind": m.kind} for m in self.moves
            ],
        }


@dataclass
class Plan:
    items: list[PlanItem]
    skipped: list[tuple[Path, str]]
    warnings: list[str] = field(default_factory=list)
    matching: bool = False

    def counts(self) -> dict[str, int]:
        c = Counter(i.status for i in self.items)
        return {s: c.get(s, 0) for s in (READY, REVIEW, DUPLICATE, CONFLICT, UNCHANGED)}

    def to_dict(self) -> dict:
        return {
            "counts": self.counts(),
            "matching": self.matching,
            "warnings": self.warnings,
            "items": [i.to_dict() for i in self.items],
            "skipped": [{"path": str(p), "reason": r} for p, r in self.skipped],
        }


def item_id_for(source: Path) -> str:
    return hashlib.sha1(str(source).encode()).hexdigest()[:12]


def trash_stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H%M%S")


def _under(path: Path, *roots: Path) -> Path:
    """``path`` relative to the first root that contains it, else just its name."""
    for r in roots:
        try:
            return path.resolve().relative_to(r.resolve())
        except ValueError:
            continue
    return Path(path.name)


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


def _episode_title(titles: list[str]) -> str | None:
    titles = [t for t in titles if t]
    if not titles:
        return None
    unique = list(dict.fromkeys(titles))
    return unique[0] if len(unique) == 1 else " + ".join(unique)


def _target(parsed: ParsedMedia, m: Match | None, ext: str, s: Settings) -> Path:
    if m is None or m.chosen is None:
        return naming.video_target(parsed, ext, s.movies_dir, s.tv_dir)
    c = m.chosen
    if parsed.kind == "episode":
        named = replace(parsed, title=c.title)
        return naming.video_target(
            named, ext, s.movies_dir, s.tv_dir,
            tmdb_id=c.tmdb_id, show_year=c.year,
            episode_title=_episode_title(m.episode_titles) or parsed.episode_title,
        )
    named = replace(parsed, title=c.title, year=c.year or parsed.year)
    return naming.video_target(named, ext, s.movies_dir, s.tv_dir, tmdb_id=c.tmdb_id)


def build_plan(
    settings: Settings,
    client: TMDBClient | None = None,
    store: Store | None = None,
    workers: int = 8,
) -> Plan:
    result = scan(settings.inbox, settings.min_video_size_mb)
    parsed_all = [(g, parse(g.relative_hint)) for g in result.groups]
    warnings: list[str] = []

    matches: list[Match | None] = [None] * len(parsed_all)
    if client is not None and store is not None:
        def run(p: ParsedMedia) -> Match | str:
            try:
                return match(p, client, store)
            except TMDBError as e:
                return str(e)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for i, res in enumerate(pool.map(run, [p for _, p in parsed_all])):
                if isinstance(res, str):
                    if res not in warnings:
                        warnings.append(res)
                else:
                    matches[i] = res

    stamp = trash_stamp()
    trash = settings.trash_dir / stamp
    sources = {g.video.resolve() for g in result.groups}
    items: list[PlanItem] = []
    for (group, parsed), m in zip(parsed_all, matches):
        target = _target(parsed, m, group.video.suffix, settings)
        moves = [Move(group.video, target, "video")] + _sidecar_moves(group, target)
        _dedupe_sidecar_targets(moves)
        problems = list(parsed.problems)
        if m is not None:
            if m.chosen is not None:
                # A TMDB match supplies the year the file name lacked.
                problems = [p for p in problems if p != "no year found"]
            problems += [p for p in m.problems if p not in problems]
        item = PlanItem(parsed, moves, REVIEW if problems else READY, problems, m,
                        source=group.video, target=target)

        dupes = existing_copies(target, parsed.kind == "episode", exclude=sources)
        if dupes and not (len(dupes) == 1 and dupes[0].resolve() == group.video.resolve()):
            item.new_quality = quality(group.video, group.relative_hint)
            item.duplicates = [Duplicate(d, quality(d)) for d in dupes]
            item.decision = store.get_decision(item.id) if store is not None else None
            libs = (settings.movies_dir, settings.tv_dir)
            if item.decision == "replace":
                item.moves = [
                    Move(d, trash / "replaced" / _under(d, *libs), "replaced") for d in dupes
                ] + item.moves
            elif item.decision == "keep":
                item.moves = [
                    Move(mv.source, trash / "discarded" / _under(mv.source, settings.inbox), "discarded")
                    for mv in item.moves
                ]
            elif item.status == READY:
                item.status = DUPLICATE
                item.reasons.append("already in your library")
        items.append(item)

    _mark_conflicts(items)
    # Things that need you first, then the rest by name.
    rank = {REVIEW: 0, DUPLICATE: 1, CONFLICT: 2, READY: 3, UNCHANGED: 4}
    items.sort(key=lambda i: (rank[i.status], i.parsed.kind, str(i.video.target).lower()))
    return Plan(items, result.skipped, warnings, matching=client is not None)


def _mark_conflicts(items: list[PlanItem]) -> None:
    owners: dict[Path, list[PlanItem]] = {}
    for item in items:
        for m in item.moves:
            owners.setdefault(m.target, []).append(item)

    for item in items:
        if item.status == DUPLICATE:
            continue
        leaving = {m.source.resolve() for m in item.moves if m.kind == "replaced"}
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
            elif m.target.exists() and m.target.resolve() not in (m.source.resolve(), *leaving):
                reason = f"{m.target.name} already exists in the library"
            if reason:
                item.status = CONFLICT
                if reason not in item.reasons:
                    item.reasons.append(reason)


def cleanup_moves(plan: Plan, settings: Settings) -> tuple[list[Move], list[Path]]:
    """Leftovers to move to the trash, and the inbox folders that will then be empty."""
    trash = settings.trash_dir / trash_stamp() / "cleanup"
    moves = [
        Move(p, trash / _under(p, settings.inbox), "cleanup")
        for p, reason in plan.skipped
        if reason.startswith(CLEANABLE_REASONS)
    ]
    going = {m.source.resolve() for m in moves}
    staying = {i.video.source.resolve() for i in plan.items}
    for i in plan.items:
        staying.update(m.source.resolve() for m in i.moves)
    staying.update(p.resolve() for p, _ in plan.skipped if p.resolve() not in going)

    empty: list[Path] = []
    inbox = settings.inbox.resolve()
    if inbox.is_dir():
        for d in sorted((p for p in inbox.rglob("*") if p.is_dir()), key=lambda p: len(p.parts)):
            rel = d.relative_to(inbox)
            if rel.parts[0] == settings.trash_dir.name or any(d.is_relative_to(e) for e in empty):
                continue
            files = [f.resolve() for f in d.rglob("*") if f.is_file()]
            if all(f in going for f in files) and not any(f in staying for f in files):
                empty.append(d)
    return moves, empty
