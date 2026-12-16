"""Build a rename plan. Read-only: nothing here touches the disk except to look."""

from __future__ import annotations

import hashlib
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path

from . import naming
from .library import Quality, existing_copies, quality, show_roots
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
    dest_root: Path | None = None  # the Movies or TV folder it goes to
    dest_options: list[Path] = field(default_factory=list)  # folders you can pick from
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
    mode: str = "inbox"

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


def _target(parsed: ParsedMedia, m: Match | None, ext: str, s: Settings, root: Path | None = None) -> Path:
    """Where the video goes, in ``root`` (default: the first Movies or TV folder)."""
    movies = root if root is not None and parsed.kind != "episode" else s.movies_dir
    tv = root if root is not None and parsed.kind == "episode" else s.tv_dir
    if m is None or m.chosen is None:
        return naming.video_target(parsed, ext, movies, tv)
    c = m.chosen
    if parsed.kind == "episode":
        named = replace(parsed, title=c.title)
        return naming.video_target(
            named, ext, movies, tv,
            tmdb_id=c.tmdb_id, show_year=c.year,
            episode_title=_episode_title(m.episode_titles) or parsed.episode_title,
        )
    named = replace(parsed, title=c.title, year=c.year or parsed.year)
    return naming.video_target(named, ext, movies, tv, tmdb_id=c.tmdb_id)


def _pick_root(parsed: ParsedMedia, m: Match | None, ext: str, s: Settings, store: Store | None,
               source: Path) -> tuple[Path, list[Path]]:
    """Which Movies or TV folder an inbox item goes to, and the ones you could pick instead.

    Your pick wins. Otherwise an episode goes where its show already is, and anything new
    goes to the first folder.
    """
    options = s.tv_dirs if parsed.kind == "episode" else s.movies_dirs
    if len(options) == 1:
        return options[0], options
    picked = store.get_destination(item_id_for(source)) if store is not None else None
    for r in options:
        if picked and str(r) == picked:
            return r, options
    if parsed.kind == "episode":
        show_folder = _target(parsed, m, ext, s).parent.parent.name
        have = show_roots(show_folder, options)
        if have:
            return have[0], options
    return options[0], options


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _scan_sources(settings: Settings, mode: str):
    """(group, parsed, forced kind) for every video, plus skipped files and the scan roots."""
    if mode == "library":
        roots = [(r, "movie") for r in settings.movies_dirs] + [(r, "episode") for r in settings.tv_dirs]
    else:
        roots = [(settings.inbox, None)]
    found, skipped = [], []
    for root, kind in roots:
        if not root.is_dir():
            continue
        result = scan(root, settings.min_video_size_mb)
        skipped += result.skipped
        for g in result.groups:
            found.append((g, _parse_for(g.relative_hint, kind), root))
    return found, skipped, [r for r, _ in roots]


def _parse_for(rel: str, kind: str | None) -> ParsedMedia:
    """In the library, a file in Movies is a movie and a file in TV is an episode,
    whatever the file name suggests."""
    p = parse(rel)
    if kind == "movie" and p.kind == "episode":
        p = replace(p, kind="movie", season=None, episodes=[], episode_title=None, country=None)
    elif kind == "episode" and p.kind == "movie":
        p = replace(p, kind="episode")
    return p


def build_plan(
    settings: Settings,
    client: TMDBClient | None = None,
    store: Store | None = None,
    workers: int = 8,
    mode: str = "inbox",
) -> Plan:
    """``mode="inbox"`` plans moves from the inbox into the library.
    ``mode="library"`` plans renames inside the Movies and TV folders themselves."""
    # Absolute paths throughout, so "already named right" can be spotted by comparing names.
    settings = settings.resolved()
    found, skipped, roots = _scan_sources(settings, mode)
    parsed_all = [(g, p) for g, p, _ in found]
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
    libs = tuple(settings.library_roots)
    # Library files stay in the folder (share) they are in; inbox items go to the folder
    # you picked, or a sensible default.
    places = [
        (root, [root]) if mode == "library" else _pick_root(p, m, g.video.suffix, settings, store, g.video)
        for (g, p, root), m in zip(found, matches)
    ]
    targets = [_target(p, m, g.video.suffix, settings, root)
               for (g, p), m, (root, _) in zip(parsed_all, matches, places)]
    # Where each scanned video is headed. A library file that is moving somewhere else
    # (say part 2 of a split movie) is not a duplicate of this one.
    heading = {g.video.resolve(): t for (g, _), t in zip(parsed_all, targets)}
    items: list[PlanItem] = []
    for (group, parsed), m, target, (root, options) in zip(parsed_all, matches, targets, places):
        moves = [Move(group.video, target, "video")] + _sidecar_moves(group, target)
        _dedupe_sidecar_targets(moves)
        # Files already at their right name don't move (this is most of a tidy library).
        moves = [mv for mv in moves if str(mv.source) != str(mv.target)]
        problems = list(parsed.problems)
        if m is not None:
            if m.chosen is not None:
                # A TMDB match supplies the year the file name lacked.
                problems = [p for p in problems if p != "no year found"]
            problems += [p for p in m.problems if p not in problems]
        item = PlanItem(parsed, moves, REVIEW if problems else READY, problems, m,
                        source=group.video, target=target, dest_root=root, dest_options=options)
        if not moves:
            item.status, item.reasons = UNCHANGED, []
            items.append(item)
            continue

        dupes = [
            d for d in existing_copies(target, parsed.kind == "episode", exclude={group.video.resolve()},
                               roots=settings.tv_dirs if parsed.kind == "episode" else settings.movies_dirs)
            if d.resolve() not in heading or heading[d.resolve()] == target or str(d) == str(heading[d.resolve()])
        ]
        if dupes:
            item.new_quality = quality(group.video, group.relative_hint)
            item.duplicates = [Duplicate(d, quality(d)) for d in dupes]
            item.decision = store.get_decision(item.id) if store is not None else None
            if item.decision == "replace":
                item.moves = [
                    Move(d, settings.trash_for(d) / stamp / "replaced" / _under(d, *libs), "replaced") for d in dupes
                ] + item.moves
            elif item.decision == "keep":
                item.moves = [
                    Move(mv.source, settings.trash_for(mv.source) / stamp / "discarded" / _under(mv.source, *roots),
                         "discarded")
                    for mv in [Move(group.video, target, "video")] + _sidecar_moves(group, target)
                ]
            elif item.status == READY:
                item.status = DUPLICATE
                item.reasons.append("already in your library")
        items.append(item)

    # A library file that another item is replacing goes to the trash with that item,
    # so it has nothing left to do itself.
    replaced = {mv.source for i in items for mv in i.moves if mv.kind == "replaced"}
    for i in items:
        if i.source in replaced and i.status != UNCHANGED:
            i.status, i.reasons, i.moves = UNCHANGED, ["replaced by another copy"], []

    if mode == "library":
        skipped = _carry_folder_files(items, skipped)
    _mark_conflicts(items)
    # Things that need you first, then the rest by name.
    rank = {REVIEW: 0, DUPLICATE: 1, CONFLICT: 2, READY: 3, UNCHANGED: 4}
    items.sort(key=lambda i: (rank[i.status], i.parsed.kind, str(i.target or i.video.target).lower()))
    return Plan(items, skipped, warnings, matching=client is not None, mode=mode)


def _carry_folder_files(items: list[PlanItem], skipped: list[tuple[Path, str]]) -> list[tuple[Path, str]]:
    """When a library folder is renamed, its artwork and metadata (poster.jpg, theme.mp3...)
    go with it, so nothing is left behind in the old folder."""
    loose: dict[Path, list[Path]] = {}
    for path, reason in skipped:
        if reason == "not a video or sidecar":
            loose.setdefault(path.parent, []).append(path)
    if not loose:
        return skipped

    # Where do the videos of each folder go? Season folders: their own target folder.
    # Show folders: the show folder their episodes go to.
    dests: dict[Path, set[Path]] = {}
    owner: dict[Path, PlanItem] = {}
    for item in items:
        src, dst = item.source.parent, item.target.parent
        dests.setdefault(src, set()).add(dst)
        owner.setdefault(src, item)
        if item.parsed.kind == "episode":
            dests.setdefault(src.parent, set()).add(dst.parent)
            owner.setdefault(src.parent, item)

    carried: set[Path] = set()
    for folder, files in loose.items():
        targets = dests.get(folder)
        if not targets or len(targets) != 1:
            continue
        dest = next(iter(targets))
        if dest == folder:
            continue
        item = owner[folder]
        if item.status not in (READY, REVIEW):
            continue
        for f in files:
            t = dest / f.name
            if not t.exists():
                item.moves.append(Move(f, t, "artwork"))
                carried.add(f)
    return [(p, r) for p, r in skipped if p not in carried]


def _mark_conflicts(items: list[PlanItem]) -> None:
    owners: dict[Path, list[PlanItem]] = {}
    for item in items:
        if item.status == DUPLICATE:
            continue  # waits for your choice, so it isn't competing yet
        for m in item.moves:
            owners.setdefault(m.target, []).append(item)

    for item in items:
        if item.status in (DUPLICATE, UNCHANGED):
            continue
        leaving = {m.source for m in item.moves if m.kind == "replaced"}
        for m in item.moves:
            reason = None
            if len(owners.get(m.target, [])) > 1:
                reason = f"another file also wants {m.target.name}"
            elif m.target.exists() and m.target not in leaving and not _same_file(m.source, m.target):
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
