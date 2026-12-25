"""Main FastAPI application for WorkFlow Voice."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.config.settings import settings
from backend.database.connection import init_db
from backend.database.seed import seed_demo_data
from backend.routes import (
    auth_routes,
    business_routes,
    dashboard_routes,
    record_routes,
    voice_routes,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    if settings.seed_demo_data:
        seed_demo_data()
    yield


app = FastAPI(
    title=settings.app_name,
    description="WorkFlow Voice — Your Business. Just Speak.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


@app.get("/api/health")
def health():
    return {"status": "ok", "app": settings.app_name, "tagline": settings.tagline}


app.include_router(auth_routes.router)
app.include_router(business_routes.router)
app.include_router(dashboard_routes.router)
app.include_router(record_routes.router)
app.include_router(voice_routes.router)

# Static frontend assets
if settings.frontend_dir.exists():
    app.mount("/css", StaticFiles(directory=str(settings.frontend_dir / "css")), name="css")
    app.mount("/js", StaticFiles(directory=str(settings.frontend_dir / "js")), name="js")


@app.get("/")
def serve_index():
    index_file = settings.frontend_dir / "index.html"
    if not index_file.exists():
        return JSONResponse({"error": "Frontend assets not found."}, status_code=404)
    return FileResponse(str(index_file))
