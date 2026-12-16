"""Walk a folder and group each video with its sidecar files (subtitles, NFO, artwork, extras)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

VIDEO_EXTS = {".mkv", ".mp4", ".avi", ".m4v", ".ts", ".mov", ".wmv", ".mpg", ".mpeg", ".webm"}
SUBTITLE_EXTS = {".srt", ".ass", ".ssa", ".sub", ".idx", ".sup", ".vtt"}
OTHER_SIDECAR_EXTS = {".nfo"}

# Folder names Jellyfin treats as extras. Keys are matched case-insensitively,
# values are the folder name we write.
EXTRA_DIRS = {
    "trailers": "trailers",
    "trailer": "trailers",
    "featurettes": "featurettes",
    "featurette": "featurettes",
    "behind the scenes": "behind the scenes",
    "deleted scenes": "deleted scenes",
    "interviews": "interviews",
    "scenes": "scenes",
    "shorts": "shorts",
    "extras": "extras",
    "other": "other",
}
SUBTITLE_DIRS = {"subs", "subtitles", "sub"}

_SAMPLE_RE = re.compile(r"(^|[ ._\-\[\(])sample([ ._\-\]\)]|$)", re.IGNORECASE)


@dataclass
class Sidecar:
    path: Path
    kind: str  # "subtitle" | "nfo" | "extra"
    # Subtitle: the tokens after the video name, e.g. ["en", "forced"].
    # Extra: the extras folder name to write it under.
    tags: list[str] = field(default_factory=list)


@dataclass
class MediaGroup:
    video: Path
    sidecars: list[Sidecar] = field(default_factory=list)

    @property
    def relative_hint(self) -> str:
        """Set by scan(): the path relative to the scan root, used for parsing."""
        return getattr(self, "_rel", self.video.name)


@dataclass
class ScanResult:
    groups: list[MediaGroup]
    skipped: list[tuple[Path, str]]


def _extra_dir(path: Path, root: Path) -> str | None:
    for part in path.relative_to(root).parts[:-1]:
        name = EXTRA_DIRS.get(part.lower())
        if name:
            return name
    return None


def _is_sample(path: Path) -> bool:
    return bool(_SAMPLE_RE.search(path.stem)) or any(p.lower() == "sample" for p in path.parts[:-1])


def scan(root: Path, min_video_size_mb: int = 0) -> ScanResult:
    """Find videos under ``root`` and attach sidecars to them.

    Rules:
    * A subtitle or NFO whose name starts with a video's stem belongs to that video.
    * A subtitle in a ``Subs`` folder, or loose in a folder with exactly one main
      video, belongs to that video.
    * A video under an extras folder (``Trailers``, ``Featurettes``...) is an extra of
      the single main video in the nearest folder above it.
    """
    root = root.resolve()
    skipped: list[tuple[Path, str]] = []
    mains: list[Path] = []
    extras: list[tuple[Path, str]] = []
    others: list[Path] = []

    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        if any(part.startswith(".") for part in path.relative_to(root).parts):
            continue
        ext = path.suffix.lower()
        if ext in VIDEO_EXTS:
            if _is_sample(path):
                skipped.append((path, "sample"))
                continue
            if min_video_size_mb and path.stat().st_size < min_video_size_mb * 1024 * 1024:
                skipped.append((path, f"smaller than {min_video_size_mb} MB"))
                continue
            extra = _extra_dir(path, root)
            if extra:
                extras.append((path, extra))
            else:
                mains.append(path)
        elif ext in SUBTITLE_EXTS or ext in OTHER_SIDECAR_EXTS:
            others.append(path)
        else:
            skipped.append((path, "not a video or sidecar"))

    groups = {m: MediaGroup(video=m) for m in mains}
    for m, g in groups.items():
        g._rel = str(m.relative_to(root))  # type: ignore[attr-defined]

    by_dir: dict[Path, list[Path]] = {}
    for m in mains:
        by_dir.setdefault(m.parent, []).append(m)

    def single_main_above(path: Path) -> Path | None:
        d = path.parent
        while True:
            vids = by_dir.get(d, [])
            if len(vids) == 1:
                return vids[0]
            if len(vids) > 1 or d == root:
                return None
            d = d.parent

    for path, extra_name in extras:
        owner = single_main_above(path)
        if owner:
            groups[owner].sidecars.append(Sidecar(path, "extra", [extra_name]))
        else:
            skipped.append((path, "extra with no single main video"))

    for path in others:
        kind = "subtitle" if path.suffix.lower() in SUBTITLE_EXTS else "nfo"
        owner = _owner_by_name(path, by_dir.get(path.parent, []))
        if owner is None:
            parent = path.parent
            if parent.name.lower() in SUBTITLE_DIRS:
                parent = parent.parent
            vids = by_dir.get(parent, [])
            owner = vids[0] if len(vids) == 1 else None
        if owner is None:
            skipped.append((path, f"{kind} with no matching video"))
            continue
        tags = _sidecar_tags(path, owner)
        groups[owner].sidecars.append(Sidecar(path, kind, tags))

    return ScanResult(groups=list(groups.values()), skipped=skipped)


def _owner_by_name(path: Path, videos: list[Path]) -> Path | None:
    best: Path | None = None
    for v in videos:
        if path.name.lower().startswith(v.stem.lower()):
            if best is None or len(v.stem) > len(best.stem):
                best = v
    return best


def _sidecar_tags(path: Path, video: Path) -> list[str]:
    """Tokens between the video name and the extension, e.g. ``.en.forced`` -> ["en", "forced"]."""
    stem = path.stem
    if stem.lower().startswith(video.stem.lower()):
        rest = stem[len(video.stem):]
    else:
        rest = stem
    return [t for t in re.split(r"[ ._\-]+", rest) if t]
