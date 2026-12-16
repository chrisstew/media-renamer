"""Web UI: preview the rename plan in a browser. Phase 1 is read-only."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from .config import Settings
from .planner import build_plan

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _rel(path: Path, *roots: Path) -> str:
    for root in roots:
        try:
            return str(path.relative_to(root))
        except ValueError:
            continue
    return str(path)


def create_app(settings: Settings | None = None) -> FastAPI:
    app = FastAPI(title="Media Renamer")
    app.state.settings = settings or Settings.from_env()

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    @app.get("/api/plan")
    def api_plan() -> dict:
        return build_plan(app.state.settings).to_dict()

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        s: Settings = app.state.settings
        if not s.inbox.is_dir():
            return TEMPLATES.TemplateResponse(
                request, "index.html", {"settings": s, "error": f"Inbox folder not found: {s.inbox}"}
            )
        plan = build_plan(s)
        rows = []
        for item in plan.items:
            rows.append(
                {
                    "status": item.status,
                    "kind": item.parsed.kind,
                    "reasons": item.reasons,
                    "moves": [
                        {
                            "kind": m.kind,
                            "source": _rel(m.source, s.inbox.resolve(), s.inbox),
                            "target": _rel(m.target, s.movies_dir.parent, s.tv_dir.parent),
                        }
                        for m in item.moves
                    ],
                }
            )
        skipped = [{"path": _rel(p, s.inbox.resolve(), s.inbox), "reason": r} for p, r in plan.skipped]
        return TEMPLATES.TemplateResponse(
            request,
            "index.html",
            {"settings": s, "rows": rows, "counts": plan.counts(), "skipped": skipped, "error": None},
        )

    return app


app = create_app()
