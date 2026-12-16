"""Settings, read from environment variables and an optional ``.env`` file.

Locally, put a ``.env`` file in the folder you run from (see ``.env.example``).
In Docker, the same variables come from the compose file.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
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
    # More library folders, e.g. on a second share. movies_dir and tv_dir are the defaults.
    extra_movies_dirs: tuple[Path, ...] = ()
    extra_tv_dirs: tuple[Path, ...] = ()

    @property
    def movies_dirs(self) -> list[Path]:
        return [self.movies_dir, *self.extra_movies_dirs]

    @property
    def tv_dirs(self) -> list[Path]:
        return [self.tv_dir, *self.extra_tv_dirs]

    @property
    def library_roots(self) -> list[Path]:
        return [*self.movies_dirs, *self.tv_dirs]

    def resolved(self) -> "Settings":
        """The same settings with every folder made absolute."""
        return replace(
            self, inbox=self.inbox.resolve(), movies_dir=self.movies_dir.resolve(),
            tv_dir=self.tv_dir.resolve(),
            extra_movies_dirs=tuple(p.resolve() for p in self.extra_movies_dirs),
            extra_tv_dirs=tuple(p.resolve() for p in self.extra_tv_dirs),
        )

    @property
    def trash_dir(self) -> Path:
        """The inbox's trash: cleaned-up leftovers and discarded inbox copies go here."""
        return self.inbox / TRASH_NAME

    @property
    def trash_dirs(self) -> list[Path]:
        """Every trash folder: one hidden folder at the top of the inbox, Movies and TV.

        Replaced, discarded and cleaned-up files go to the trash of the folder they are in, so
        trashing a file is always an instant rename, even when the three folders are separate
        mounts. Each one holds an empty ``.ignore`` file so Jellyfin skips it.
        """
        out: list[Path] = []
        for root in (self.inbox, *self.library_roots):
            t = root / TRASH_NAME
            if t not in out:
                out.append(t)
        return out

    def trash_for(self, path: Path) -> Path:
        """The trash folder on the same mount as ``path``."""
        for root in (*self.library_roots, self.inbox):
            for r in (root, root.resolve()):
                if path.is_relative_to(r):
                    return root / TRASH_NAME
        return self.trash_dir

    def in_trash(self, path: Path) -> Path | None:
        """The trash folder ``path`` is in, if any."""
        for t in self.trash_dirs:
            for r in (t, t.resolve()):
                if path.is_relative_to(r):
                    return r
        return None

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        root = Path(os.environ.get("MR_MEDIA_ROOT") or "media").expanduser()

        def path(var: str, default: Path) -> Path:
            value = os.environ.get(var)
            return Path(value).expanduser() if value else default

        def paths(var: str, default: Path) -> list[Path]:
            """Several folders separated by ";", the first one is the default."""
            value = os.environ.get(var) or ""
            found = [Path(v.strip()).expanduser() for v in value.split(";") if v.strip()]
            return found or [default]

        movies = paths("MR_MOVIES_DIR", root / "Movies")
        tv = paths("MR_TV_DIR", root / "TV")
        return cls(
            inbox=path("MR_INBOX", root / "inbox"),
            movies_dir=movies[0],
            tv_dir=tv[0],
            extra_movies_dirs=tuple(movies[1:]),
            extra_tv_dirs=tuple(tv[1:]),
            min_video_size_mb=int(os.environ.get("MR_MIN_VIDEO_SIZE_MB") or "0"),
            tmdb_api_key=os.environ.get("TMDB_API_KEY") or None,
            data_dir=path("MR_DATA_DIR", Path("data")),
            tmdb_language=os.environ.get("MR_TMDB_LANGUAGE") or "en-US",
            jellyfin_url=(os.environ.get("JELLYFIN_URL") or "").rstrip("/") or None,
            jellyfin_api_key=os.environ.get("JELLYFIN_API_KEY") or None,
        )
