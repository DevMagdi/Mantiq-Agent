"""Serve the built SPA and the API from one process (hosted demo deployment)."""
from __future__ import annotations

from pathlib import Path

from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.main import app

DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"

if (DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(DIST / "assets")), name="spa-assets")


@app.get("/{full_path:path}", include_in_schema=False)
async def spa(full_path: str):
    """Return the file if it exists, otherwise index.html so client routes deep-link."""
    # An API path that does not exist is not a page. Answering it with the app's HTML and a 200
    # meant a mistyped monitoring URL - /api/v1/health, say - read as healthy.
    if full_path == "api" or full_path.startswith("api/"):
        return JSONResponse(
            {"type": "https://mantiq.tech/smart-procurement/errors/not_found", "title": "Not Found",
             "status": 404, "detail": "No such API endpoint.", "code": "not_found",
             "instance": "/" + full_path},
            status_code=404, media_type="application/problem+json",
        )
    if full_path:
        candidate = (DIST / full_path).resolve()
        if candidate.is_file() and DIST.resolve() in candidate.parents:
            return FileResponse(candidate)
    return FileResponse(DIST / "index.html")
