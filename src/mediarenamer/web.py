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
TEMPLATES.env.globals["root_label"] = lambda root, roots: root_label(root, roots)


def _rel(path: Path, *roots: Path) -> str:
    for root in roots:
        try:
            return str(path.relative_to(root))
        except ValueError:
            continue
    return str(path)


def root_label(root: Path, roots: list[Path]) -> str:
    """A short name for a library folder: "Movies", or "media2/Movies" when two are called Movies."""
    same = [r for r in roots if r.name == root.name]
    return f"{root.parent.name}/{root.name}" if len(same) > 1 else root.name


def lib_rel(path: Path, roots: list[Path]) -> str:
    """``path`` shown from its library folder, e.g. "media2/Movies/Dune (2021)"."""
    for root in roots:
        for r in (root, root.resolve()):
            try:
                rest = path.relative_to(r)
            except ValueError:
                continue
            label = root_label(root, roots)
            return label if str(rest) == "." else f"{label}/{rest.as_posix()}"
    return str(path)


def _summary(moves) -> str:
    counts: dict[str, int] = {}
    for mv in moves:
        counts[mv.kind] = counts.get(mv.kind, 0) + 1
    words = {"subtitle": "subtitle", "nfo": "NFO file", "extra": "extra", "artwork": "artwork file"}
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

    def plan(mode: str = "inbox"):
        return build_plan(app.state.settings, app.state.client, app.state.store, mode=mode)

    def back(request: Request) -> RedirectResponse:
        """Return to the page the form was on (Inbox or Library)."""
        ref = request.headers.get("referer", "")
        return RedirectResponse("/library" if "/library" in ref else "/", status_code=303)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    @app.get("/api/plan")
    def api_plan(mode: str = "inbox") -> dict:
        return plan("library" if mode == "library" else "inbox").to_dict()

    @app.post("/choose")
    def choose(request: Request, key: str = Form(...), kind: str = Form(...), tmdb_id: str = Form(""), manual: str = Form("")):
        # The box accepts a TMDB ID or a pasted TMDB link such as
        # https://www.themoviedb.org/movie/438631-dune
        raw = manual.strip() or tmdb_id.strip()
        found = re.search(r"(?:/(?:movie|tv)/)?(\d+)", raw)
        if found and kind in ("movie", "tv"):
            app.state.store.set_choice(key, kind, int(found.group(1)))
        return back(request)

    @app.post("/forget")
    def forget(request: Request, key: str = Form(...)):
        app.state.store.forget_choice(key)
        return back(request)

    @app.post("/apply")
    def apply(ids: Annotated[list[str], Form()] = [], mode: str = Form("inbox")):  # noqa: B006
        s: Settings = app.state.settings
        mode = "library" if mode == "library" else "inbox"
        home = RedirectResponse("/library" if mode == "library" else "/", status_code=303)
        if not ids:
            return home
        roots = s.library_roots if mode == "library" else [s.inbox]
        result = apply_plan(plan(mode), app.state.store, roots, only=set(ids))
        if result.run_id is None:
            return home
        jf = ""
        if result.moved and s.jellyfin_url and s.jellyfin_api_key:
            ok, msg = refresh_library(s.jellyfin_url, s.jellyfin_api_key)
            app.state.notice = (ok, msg)
            jf = "&jf=1"
        return RedirectResponse(f"/history?run={result.run_id}{jf}", status_code=303)

    @app.post("/decide")
    def decide(request: Request, item: str = Form(...), choice: str = Form(...)):
        app.state.store.set_decision(item, choice if choice in ("replace", "keep") else None)
        return back(request)

    @app.post("/destination")
    def destination(request: Request, item: str = Form(...), root: str = Form("")):
        s: Settings = app.state.settings
        allowed = {str(r.resolve()) for r in s.library_roots}
        app.state.store.set_destination(item, root if root in allowed else None)
        return back(request)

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
        empty_trash(app.state.settings.trash_dirs)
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
            ctx["reports"], ctx["untagged"] = missing_report(s.tv_dirs, app.state.client)
        return TEMPLATES.TemplateResponse(request, "episodes.html", ctx)

    @app.post("/undo")
    def undo(run_id: int = Form(...)):
        s: Settings = app.state.settings
        undo_run(run_id, app.state.store, [*s.library_roots, *s.trash_dirs])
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
            trash = s.in_trash(target)
            if trash is not None:
                inner = _rel(target, trash)
                mv["target_short"] = "Trash/" + inner.split("/", 2)[-1].split("\\", 2)[-1]
            else:
                mv["target_short"] = lib_rel(target, s.library_roots)
        sel = next((r for r in runs if r["id"] == selected), None)
        tcount, tbytes = trash_size(s.trash_dirs)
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
        return render(request, "inbox")

    @app.get("/library", response_class=HTMLResponse)
    def library(request: Request):
        return render(request, "library")

    def render(request: Request, mode: str):
        s: Settings = app.state.settings
        ctx = {"settings": s, "matching": app.state.client is not None, "error": None, "page": mode,
               "mode": mode}
        if mode == "inbox" and not s.inbox.is_dir():
            ctx["error"] = f"Inbox folder not found: {s.inbox}"
            return TEMPLATES.TemplateResponse(request, "index.html", ctx)
        if mode == "library" and not any(r.is_dir() for r in s.library_roots):
            ctx["error"] = "None of your Movies or TV folders exists yet: " + ", ".join(map(str, s.library_roots))
            return TEMPLATES.TemplateResponse(request, "index.html", ctx)
        p = plan(mode)
        inbox = s.inbox.resolve()
        libs = s.library_roots

        def src(path: Path) -> str:
            return _rel(path, inbox, s.inbox) if mode == "inbox" else lib_rel(path, libs)

        def dst(path: Path) -> str:
            trash = s.in_trash(path)
            if trash is not None:
                return "Trash/" + _rel(path, trash).split("/", 2)[-1]
            return lib_rel(path, libs)

        rows = []
        for item in p.items:
            if mode == "library" and item.status == "unchanged":
                continue  # already tidy: counted in the tile, not listed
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
                        {"kind": mv.kind, "source": src(mv.source), "target": dst(mv.target)}
                        for mv in item.moves
                    ],
                    "new_name": item.target.name,
                    "new_folder": dst(item.target.parent),
                    "decision": item.decision,
                    "dupes": [
                        {"name": d.path.name, "res": d.quality.resolution, "size": d.quality.size}
                        for d in item.duplicates
                    ],
                    "new_q": None if item.new_quality is None else {
                        "res": item.new_quality.resolution, "size": item.new_quality.size
                    },
                    "old_name": src(item.source),
                    "dest": None if len(item.dest_options) < 2 else {
                        "current": str(item.dest_root),
                        "options": [{"value": str(r), "label": root_label(r, libs)} for r in item.dest_options],
                    },
                    "extras": _summary(
                        [mv for mv in item.moves if mv.kind in ("subtitle", "nfo", "extra", "artwork")]
                    ),
                }
            )
        cleanup = {"files": [], "folders": []}
        if mode == "inbox":
            cmoves, cempty = cleanup_moves(p, s)
            cleanup = {"files": [src(m.source) for m in cmoves], "folders": [src(d) for d in cempty]}
        ctx.update(
            cleanup=cleanup,
            rows=rows,
            counts=p.counts(),
            warnings=p.warnings,
            # Leftovers are listed separately; these are kept because they might matter.
            # In the library, artwork and metadata are normal, so nothing is listed.
            skipped=[] if mode == "library" else [
                {"path": src(x), "reason": r}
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
