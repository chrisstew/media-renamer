"""Small TMDB v3 client with caching and polite throttling.

Uses: search/movie, search/tv, movie/{id}, tv/{id}, tv/{id}/season/{n}.
Docs: https://developer.themoviedb.org/reference/intro/getting-started
This product uses the TMDB API but is not endorsed or certified by TMDB.
"""

from __future__ import annotations

import threading
import time
from urllib.parse import urlencode

import httpx

from .store import Store

BASE_URL = "https://api.themoviedb.org/3"
DAY = 24 * 3600


class TMDBError(RuntimeError):
    pass


class TMDBClient:
    def __init__(
        self,
        api_key: str,
        store: Store,
        http: httpx.Client | None = None,
        language: str = "en-US",
        max_per_second: float = 20.0,
    ):
        self.store = store
        self.language = language
        headers = {"Accept": "application/json"}
        self._params: dict[str, str] = {}
        # A v4 "API Read Access Token" is a long JWT and goes in a header;
        # a v3 "API Key" is a short hex string and goes in the query.
        if api_key.startswith("eyJ"):
            headers["Authorization"] = f"Bearer {api_key}"
        else:
            self._params["api_key"] = api_key
        self._http = http or httpx.Client(base_url=BASE_URL, headers=headers, timeout=15)
        if http is not None:
            self._http.headers.update(headers)
        self._min_gap = 1.0 / max_per_second
        self._last = 0.0
        self._throttle_lock = threading.Lock()

    # --- low level ---------------------------------------------------------
    def _get(self, path: str, params: dict | None = None, max_age_s: float = 30 * DAY) -> dict:
        params = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        params["language"] = self.language
        cache_key = f"{path}?{urlencode(sorted(params.items()))}"
        cached = self.store.cache_get(cache_key, max_age_s)
        if cached is not None:
            return cached  # type: ignore[return-value]

        for attempt in range(4):
            with self._throttle_lock:
                wait = self._last + self._min_gap - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                self._last = time.monotonic()
            try:
                resp = self._http.get(path, params={**params, **self._params})
            except httpx.HTTPError as e:
                if attempt == 3:
                    raise TMDBError(f"TMDB request failed: {e}") from e
                time.sleep(1 + attempt)
                continue
            if resp.status_code == 429:
                time.sleep(float(resp.headers.get("Retry-After", "2")))
                continue
            if resp.status_code == 404:
                data: dict = {}
                break
            if resp.status_code == 401:
                raise TMDBError("TMDB rejected the API key (401). Check TMDB_API_KEY.")
            if resp.status_code >= 400:
                raise TMDBError(f"TMDB returned {resp.status_code} for {path}")
            data = resp.json()
            break
        else:
            raise TMDBError(f"TMDB kept rate-limiting {path}")

        self.store.cache_put(cache_key, data)
        return data

    # --- endpoints ---------------------------------------------------------
    def search_movie(self, title: str, year: int | None = None) -> list[dict]:
        data = self._get("/search/movie", {"query": title, "year": year}, max_age_s=7 * DAY)
        results = data.get("results", [])
        if not results and year:
            # Release years differ between countries; retry without the year.
            results = self._get("/search/movie", {"query": title}, max_age_s=7 * DAY).get("results", [])
        return results

    def search_tv(self, title: str, year: int | None = None) -> list[dict]:
        data = self._get("/search/tv", {"query": title, "first_air_date_year": year}, max_age_s=7 * DAY)
        results = data.get("results", [])
        if not results and year:
            results = self._get("/search/tv", {"query": title}, max_age_s=7 * DAY).get("results", [])
        return results

    def movie(self, tmdb_id: int) -> dict:
        return self._get(f"/movie/{tmdb_id}")

    def tv(self, tmdb_id: int) -> dict:
        return self._get(f"/tv/{tmdb_id}", max_age_s=7 * DAY)

    def season(self, tmdb_id: int, season: int) -> dict:
        # Seasons of running shows gain episodes, so refresh these more often.
        return self._get(f"/tv/{tmdb_id}/season/{season}", max_age_s=2 * DAY)
