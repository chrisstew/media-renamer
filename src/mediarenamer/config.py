"""Settings, read from environment variables so the Docker container is easy to configure."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    inbox: Path
    movies_dir: Path
    tv_dir: Path
    min_video_size_mb: int = 0
    tmdb_api_key: str | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        root = Path(os.environ.get("MR_MEDIA_ROOT", "/media"))
        return cls(
            inbox=Path(os.environ.get("MR_INBOX", root / "inbox")),
            movies_dir=Path(os.environ.get("MR_MOVIES_DIR", root / "Movies")),
            tv_dir=Path(os.environ.get("MR_TV_DIR", root / "TV")),
            min_video_size_mb=int(os.environ.get("MR_MIN_VIDEO_SIZE_MB", "0")),
            tmdb_api_key=os.environ.get("TMDB_API_KEY") or None,
        )
