"""Settings, read from environment variables and an optional ``.env`` file.

Locally, put a ``.env`` file in the folder you run from (see ``.env.example``).
In Docker, the same variables come from the compose file.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(path: Path = Path(".env")) -> None:
    """Load ``KEY=value`` lines into the environment. Real environment variables win."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.split(" #", 1)[0].strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


TRASH_NAME = ".media-renamer-trash"


@dataclass(frozen=True)
class Settings:
    inbox: Path
    movies_dir: Path
    tv_dir: Path
    min_video_size_mb: int = 0
    tmdb_api_key: str | None = None
    data_dir: Path = Path("data")  # SQLite database: TMDB cache, your choices, undo journal
    tmdb_language: str = "en-US"
    jellyfin_url: str | None = None
    jellyfin_api_key: str | None = None

    @property
    def trash_dir(self) -> Path:
        """Replaced, discarded and cleaned-up files go here, so every change can be undone.

        It sits inside the inbox (hidden from the scan) so moves stay on the same share.
        """
        return self.inbox / TRASH_NAME

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        root = Path(os.environ.get("MR_MEDIA_ROOT") or "media").expanduser()

        def path(var: str, default: Path) -> Path:
            value = os.environ.get(var)
            return Path(value).expanduser() if value else default

        return cls(
            inbox=path("MR_INBOX", root / "inbox"),
            movies_dir=path("MR_MOVIES_DIR", root / "Movies"),
            tv_dir=path("MR_TV_DIR", root / "TV"),
            min_video_size_mb=int(os.environ.get("MR_MIN_VIDEO_SIZE_MB") or "0"),
            tmdb_api_key=os.environ.get("TMDB_API_KEY") or None,
            data_dir=path("MR_DATA_DIR", Path("data")),
            tmdb_language=os.environ.get("MR_TMDB_LANGUAGE") or "en-US",
            jellyfin_url=(os.environ.get("JELLYFIN_URL") or "").rstrip("/") or None,
            jellyfin_api_key=os.environ.get("JELLYFIN_API_KEY") or None,
        )
