"""Ask Jellyfin to rescan its libraries after files were moved.

Create an API key in Jellyfin: Dashboard > API Keys. Set JELLYFIN_URL (for example
http://192.168.1.10:8096) and JELLYFIN_API_KEY in .env.
"""

from __future__ import annotations

import httpx


def refresh_library(url: str, api_key: str, http: httpx.Client | None = None) -> tuple[bool, str]:
    """Start a library scan. Returns (ok, message for the UI)."""
    client = http or httpx.Client(timeout=10)
    try:
        resp = client.post(
            f"{url.rstrip('/')}/Library/Refresh",
            headers={"Authorization": f'MediaBrowser Token="{api_key}"'},
        )
    except httpx.HTTPError as e:
        return False, f"Could not reach Jellyfin at {url}: {e}"
    if resp.status_code in (200, 204):
        return True, "Jellyfin library scan started."
    if resp.status_code in (401, 403):
        return False, "Jellyfin rejected the API key. Check JELLYFIN_API_KEY."
    return False, f"Jellyfin returned {resp.status_code} for the library scan."
