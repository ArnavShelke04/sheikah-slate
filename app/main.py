"""FastAPI entry point. The lifespan starts storage (and later the scheduler)."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import api_router
from app.config import BASE_DIR, get_settings
from app.db import init_db
from app.providers import build_providers
from app.state import state

log = logging.getLogger(__name__)
WEB_DIR = BASE_DIR / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    init_db()
    providers = build_providers(settings)
    app.state.providers = providers
    mode = "mock" if settings.mock_mode else "live"
    state.provider_status = {
        name: mode for name in ("alerts", "weather", "pois", "geocoder")
    }
    log.info(
        "Started %s %s (mock_mode=%s)",
        settings.app_name,
        settings.app_version,
        settings.mock_mode,
    )
    try:
        yield
    finally:
        await providers.aclose()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Tourism Routing System",
        version=settings.app_version,
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(api_router)
    if WEB_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(WEB_DIR / "index.html")

    return app


app = create_app()
