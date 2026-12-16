"""Build a rename plan. Read-only: nothing here touches the disk except to look."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from . import naming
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
    match: Match | None = None

    @property
    def video(self) -> Move:
        return self.moves[0]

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
        return {s: c.get(s, 0) for s in (READY, REVIEW, CONFLICT, UNCHANGED)}

    def to_dict(self) -> dict:
        return {
            "counts": self.counts(),
            "matching": self.matching,
            "warnings": self.warnings,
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
        items.append(PlanItem(parsed, moves, REVIEW if problems else READY, problems, m))

    _mark_conflicts(items)
    # Things that need you first, then the rest by name.
    rank = {REVIEW: 0, CONFLICT: 1, READY: 2, UNCHANGED: 3}
    items.sort(key=lambda i: (rank[i.status], i.parsed.kind, str(i.video.target).lower()))
    return Plan(items, result.skipped, warnings, matching=client is not None)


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
