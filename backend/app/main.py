"""FastAPI 装配：API + 前端静态托管（单进程交付）。"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import approvals, asr, changes, chat, fs, health, localsvc, models, modelcfg, ollama, preferences, sessions, shell, skills, tunnel
from .api import tools as tools_api
from .core.config import REPO_ROOT, load_settings
from .providers import aclose_all
from .store.db import init_store


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 上次切过的工作区要先恢复，否则启动后又退回仓库根
    from .core import workspace as workspace_mod
    workspace_mod.load_state()
    settings = load_settings()
    init_store(settings.db_path)
    # 接入 MCP server 的工具（可失败，不阻塞启动）
    from .agent import mcp as mcp_mod
    try:
        await mcp_mod.register_all()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("harness").warning("MCP 接入失败（已忽略）：%s", exc)
    yield
    from .core.tunnel import get_tunnel
    from .core.ollama import get_ollama
    from .core import localsvc
    from .agent import mcp as _mcp
    get_tunnel().stop()
    get_ollama().stop()
    localsvc.stop_all()
    await aclose_all()
    await _mcp.aclose_all()


app = FastAPI(title="Prosperity Harness", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    # 显式列出的开发来源
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        # Capacitor WebView 的来源（Android 用 http，iOS 用 capacitor）
        "http://localhost",
        "capacitor://localhost",
        "https://localhost",
    ]
    + [o for o in os.environ.get("HARNESS_CORS_ORIGINS", "").split(",") if o],
    # 局域网访问（手机连 PC）：放行私网地址与任意端口
    allow_origin_regex=(
        r"^(capacitor|ionic|https?)://("
        r"localhost|127\.0\.0\.1|"
        r"10(\.\d{1,3}){3}|"
        r"192\.168(\.\d{1,3}){2}|"
        r"172\.(1[6-9]|2\d|3[01])(\.\d{1,3}){2}"
        r")(:\d{1,5})?$"
    ),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Session-Id", "X-Run-Id", "X-Preference-Files"],
)

app.include_router(health.router, prefix="/api", tags=["health"])
app.include_router(models.router, prefix="/api", tags=["models"])
app.include_router(modelcfg.router, prefix="/api", tags=["modelcfg"])
app.include_router(sessions.router, prefix="/api", tags=["sessions"])
app.include_router(chat.router, prefix="/api", tags=["chat"])
app.include_router(tools_api.router, prefix="/api", tags=["tools"])
app.include_router(skills.router, prefix="/api", tags=["skills"])
app.include_router(preferences.router, prefix="/api", tags=["preferences"])
app.include_router(fs.router, prefix="/api", tags=["fs"])
app.include_router(changes.router, prefix="/api", tags=["changes"])
app.include_router(approvals.router, prefix="/api", tags=["approvals"])
app.include_router(tunnel.router, prefix="/api", tags=["tunnel"])
app.include_router(localsvc.router, prefix="/api", tags=["localsvc"])
app.include_router(ollama.router, prefix="/api", tags=["ollama"])
app.include_router(shell.router, prefix="/api", tags=["shell"])
app.include_router(asr.router, prefix="/api", tags=["asr"])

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
