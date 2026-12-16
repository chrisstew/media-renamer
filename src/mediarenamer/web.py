"""Web UI: preview the rename plan and fix TMDB matches. Nothing is moved yet."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .config import Settings
from .executor import apply_cleanup, apply_plan, empty_trash, item_id, trash_size, undo_run
from .jellyfin import refresh_library
from .missing import missing_report
from .planner import CLEANABLE_REASONS, build_plan, cleanup_moves
from .store import Store
from .tmdb import TMDBClient

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _human_size(n: int | None) -> str:
    if not n:
        return "0 B"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit in ("B", "KB") else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


TEMPLATES.env.filters["size"] = _human_size


def _rel(path: Path, *roots: Path) -> str:
    for root in roots:
        try:
            return str(path.relative_to(root))
        except ValueError:
            continue
    return str(path)


def _summary(moves) -> str:
    counts: dict[str, int] = {}
    for mv in moves:
        counts[mv.kind] = counts.get(mv.kind, 0) + 1
    words = {"subtitle": "subtitle", "nfo": "NFO file", "extra": "extra"}
    return " · ".join(f"{n} {words.get(k, k)}{'s' if n > 1 else ''}" for k, n in counts.items())


def create_app(settings: Settings | None = None, client: TMDBClient | None = None) -> FastAPI:
    app = FastAPI(title="Media Renamer")
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
    s = settings or Settings.from_env()
    app.state.settings = s
    app.state.store = Store(s.data_dir / "media-renamer.db")
    if client is None and s.tmdb_api_key:
        client = TMDBClient(s.tmdb_api_key, app.state.store, language=s.tmdb_language)
    app.state.client = client
    app.state.notice = None  # last Jellyfin result, shown once on History

    def plan():
        return build_plan(app.state.settings, app.state.client, app.state.store)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    @app.get("/api/plan")
    def api_plan() -> dict:
        return plan().to_dict()

    @app.post("/choose")
    def choose(key: str = Form(...), kind: str = Form(...), tmdb_id: str = Form(""), manual: str = Form("")):
        # The box accepts a TMDB ID or a pasted TMDB link such as
        # https://www.themoviedb.org/movie/438631-dune
        raw = manual.strip() or tmdb_id.strip()
        found = re.search(r"(?:/(?:movie|tv)/)?(\d+)", raw)
        if found and kind in ("movie", "tv"):
            app.state.store.set_choice(key, kind, int(found.group(1)))
        return RedirectResponse("/", status_code=303)

    @app.post("/forget")
    def forget(key: str = Form(...)):
        app.state.store.forget_choice(key)
        return RedirectResponse("/", status_code=303)

    @app.post("/apply")
    def apply(ids: Annotated[list[str], Form()] = []):  # noqa: B006 (FastAPI form default)
        s: Settings = app.state.settings
        if not ids:
            return RedirectResponse("/", status_code=303)
        result = apply_plan(plan(), app.state.store, s.inbox, only=set(ids))
        if result.run_id is None:
            return RedirectResponse("/", status_code=303)
        jf = ""
        if result.moved and s.jellyfin_url and s.jellyfin_api_key:
            ok, msg = refresh_library(s.jellyfin_url, s.jellyfin_api_key)
            app.state.notice = (ok, msg)
            jf = "&jf=1"
        return RedirectResponse(f"/history?run={result.run_id}{jf}", status_code=303)

    @app.post("/decide")
    def decide(item: str = Form(...), choice: str = Form(...)):
        app.state.store.set_decision(item, choice if choice in ("replace", "keep") else None)
        return RedirectResponse("/", status_code=303)

    @app.post("/cleanup")
    def cleanup():
        s: Settings = app.state.settings
        moves, empty = cleanup_moves(plan(), s)
        result = apply_cleanup(moves, empty, app.state.store, s.inbox)
        if result.run_id is None:
            return RedirectResponse("/", status_code=303)
        return RedirectResponse(f"/history?run={result.run_id}", status_code=303)

    @app.post("/empty-trash")
    def do_empty_trash():
        empty_trash(app.state.settings.trash_dir)
        return RedirectResponse("/history", status_code=303)

    @app.post("/jellyfin-refresh")
    def jellyfin_refresh():
        s: Settings = app.state.settings
        if s.jellyfin_url and s.jellyfin_api_key:
            app.state.notice = refresh_library(s.jellyfin_url, s.jellyfin_api_key)
        return RedirectResponse("/history?jf=1", status_code=303)

    @app.get("/episodes", response_class=HTMLResponse)
    def episodes(request: Request):
        s: Settings = app.state.settings
        ctx = {"settings": s, "matching": app.state.client is not None, "page": "episodes",
               "reports": [], "untagged": []}
        if app.state.client is not None:
            ctx["reports"], ctx["untagged"] = missing_report(s.tv_dir, app.state.client)
        return TEMPLATES.TemplateResponse(request, "episodes.html", ctx)

    @app.post("/undo")
    def undo(run_id: int = Form(...)):
        s: Settings = app.state.settings
        undo_run(run_id, app.state.store, [s.movies_dir, s.tv_dir, s.trash_dir])
        return RedirectResponse(f"/history?run={run_id}", status_code=303)

    @app.get("/history", response_class=HTMLResponse)
    def history(request: Request, run: int | None = None, jf: int = 0):
        store: Store = app.state.store
        runs = store.runs()
        for r in runs:
            r["when"] = datetime.fromtimestamp(r["started_at"]).strftime("%d %b %Y %H:%M")
        selected = run or (runs[0]["id"] if runs else None)
        moves = store.run_moves(selected) if selected else []
        s: Settings = app.state.settings
        for mv in moves:
            mv["source_short"] = _rel(Path(mv["source"]), s.inbox.resolve(), s.inbox)
            target = Path(mv["target"])
            if target.is_relative_to(s.trash_dir) or target.is_relative_to(s.trash_dir.resolve()):
                inner = _rel(target, s.trash_dir.resolve(), s.trash_dir)
                mv["target_short"] = "Trash/" + inner.split("/", 2)[-1].split("\\", 2)[-1]
            else:
                mv["target_short"] = _rel(target, s.movies_dir.parent, s.tv_dir.parent)
        sel = next((r for r in runs if r["id"] == selected), None)
        tcount, tbytes = trash_size(s.trash_dir)
        notice = app.state.notice if jf else None
        return TEMPLATES.TemplateResponse(
            request, "history.html",
            {"runs": runs, "selected": selected, "sel": sel, "moves": moves, "page": "history",
             "settings": s, "matching": app.state.client is not None,
             "trash_count": tcount, "trash_bytes": tbytes, "notice": notice,
             "jellyfin": bool(s.jellyfin_url and s.jellyfin_api_key)},
        )

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        s: Settings = app.state.settings
        ctx = {"settings": s, "matching": app.state.client is not None, "error": None, "page": "inbox"}
        if not s.inbox.is_dir():
            ctx["error"] = f"Inbox folder not found: {s.inbox}"
            return TEMPLATES.TemplateResponse(request, "index.html", ctx)
        p = plan()
        inbox = s.inbox.resolve()
        rows = []
        for item in p.items:
            m = item.match
            rows.append(
                {
                    "id": item_id(item),
                    "status": item.status,
                    "kind": item.parsed.kind,
                    "reasons": item.reasons,
                    "search": item.parsed.title or "",
                    "match": None if m is None else {
                        "key": m.key,
                        "kind": m.kind,
                        "how": m.how,
                        "chosen": m.chosen,
                        "candidates": m.candidates,
                    },
                    "moves": [
                        {
                            "kind": mv.kind,
                            "source": _rel(mv.source, inbox, s.inbox),
                            "target": _rel(mv.target, s.movies_dir.parent, s.tv_dir.parent),
                        }
                        for mv in item.moves
                    ],
                    "new_name": item.target.name,
                    "new_folder": _rel(item.target.parent, s.movies_dir.parent, s.tv_dir.parent),
                    "decision": item.decision,
                    "dupes": [
                        {"name": d.path.name, "res": d.quality.resolution, "size": d.quality.size}
                        for d in item.duplicates
                    ],
                    "new_q": None if item.new_quality is None else {
                        "res": item.new_quality.resolution, "size": item.new_quality.size
                    },
                    "old_name": _rel(item.video.source, inbox, s.inbox),
                    "extras": _summary([mv for mv in item.moves if mv.kind in ("subtitle", "nfo", "extra")]),
                }
            )
        cmoves, cempty = cleanup_moves(p, s)
        ctx.update(
            cleanup={
                "files": [_rel(m.source, inbox, s.inbox) for m in cmoves],
                "folders": [_rel(d, inbox, s.inbox) for d in cempty],
            },
            rows=rows,
            counts=p.counts(),
            warnings=p.warnings,
            # Leftovers are listed separately; these are kept because they might matter.
            skipped=[
                {"path": _rel(x, inbox, s.inbox), "reason": r}
                for x, r in p.skipped
                if not r.startswith(CLEANABLE_REASONS)
            ],
        )
        return TEMPLATES.TemplateResponse(request, "index.html", ctx)

    return app


def __getattr__(name: str):
    # ``uvicorn mediarenamer.web:app`` builds the app on first use, so importing
    # this module (for tests) does not open a database in the current folder.
    if name == "app":
        global app
        app = create_app()
        return app
    raise AttributeError(name)
