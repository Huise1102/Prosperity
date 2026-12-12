"""FastAPI 装配：API + 前端静态托管（单进程交付）。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import chat, health, models, sessions
from .core.config import REPO_ROOT, load_settings
from .providers import aclose_all
from .store.db import init_store


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    init_store(settings.db_path)
    yield
    await aclose_all()


app = FastAPI(title="Prosperity Harness", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router, prefix="/api", tags=["health"])
app.include_router(models.router, prefix="/api", tags=["models"])
app.include_router(sessions.router, prefix="/api", tags=["sessions"])
app.include_router(chat.router, prefix="/api", tags=["chat"])

DIST: Path = REPO_ROOT / "frontend" / "dist"

if DIST.is_dir():
    app.mount("/", StaticFiles(directory=str(DIST), html=True), name="ui")
else:
    @app.get("/")
    async def dev_hint() -> JSONResponse:
        return JSONResponse(
            {
                "message": "前端产物不存在，请先 cd frontend && pnpm install && pnpm build",
                "dev": "开发时用 pnpm dev（5173）配合 uvicorn --port 8000",
                "api": ["/api/health", "/api/models", "/api/sessions", "/api/chat"],
            }
        )
