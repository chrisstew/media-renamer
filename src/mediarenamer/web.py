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
from .executor import apply_plan, item_id, undo_run
from .planner import build_plan
from .store import Store
from .tmdb import TMDBClient

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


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
        return RedirectResponse(f"/history?run={result.run_id}", status_code=303)

    @app.post("/undo")
    def undo(run_id: int = Form(...)):
        s: Settings = app.state.settings
        undo_run(run_id, app.state.store, [s.movies_dir, s.tv_dir])
        return RedirectResponse(f"/history?run={run_id}", status_code=303)

    @app.get("/history", response_class=HTMLResponse)
    def history(request: Request, run: int | None = None):
        store: Store = app.state.store
        runs = store.runs()
        for r in runs:
            r["when"] = datetime.fromtimestamp(r["started_at"]).strftime("%d %b %Y %H:%M")
        selected = run or (runs[0]["id"] if runs else None)
        moves = store.run_moves(selected) if selected else []
        s: Settings = app.state.settings
        for mv in moves:
            mv["source_short"] = _rel(Path(mv["source"]), s.inbox.resolve(), s.inbox)
            mv["target_short"] = _rel(Path(mv["target"]), s.movies_dir.parent, s.tv_dir.parent)
        sel = next((r for r in runs if r["id"] == selected), None)
        return TEMPLATES.TemplateResponse(
            request, "history.html",
            {"runs": runs, "selected": selected, "sel": sel, "moves": moves, "page": "history",
             "settings": s, "matching": app.state.client is not None},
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
                    "new_name": item.video.target.name,
                    "new_folder": _rel(item.video.target.parent, s.movies_dir.parent, s.tv_dir.parent),
                    "old_name": _rel(item.video.source, inbox, s.inbox),
                    "extras": _summary(item.moves[1:]),
                }
            )
        ctx.update(
            rows=rows,
            counts=p.counts(),
            warnings=p.warnings,
            skipped=[{"path": _rel(x, inbox, s.inbox), "reason": r} for x, r in p.skipped],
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
