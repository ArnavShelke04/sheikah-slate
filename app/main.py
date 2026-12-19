"""FastAPI entry point. The lifespan starts storage and APScheduler polling jobs."""

import logging
from contextlib import asynccontextmanager

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import api_router
from app.auth_db import init_auth_db
from app.config import BASE_DIR, DATA_DIR, get_settings
from app.db import get_session_factory, init_db
from app.events import bus
from app.jobs import RiskPoller
from app.models import Place
from app.providers import build_providers
from app.providers.dining_overpass import OverpassDiningProvider
from app.providers.routing_estimated import build_routing_provider
from app.risk.districts import get_district_index, store_districts
from app.risk.rules import load_rules
from app.risk.store import Hysteresis, RiskEngine
from app.state import state

log = logging.getLogger(__name__)
WEB_DIR = BASE_DIR / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    init_db()
    init_auth_db()
    session_factory = get_session_factory()
    index = get_district_index()
    with session_factory() as session:
        store_districts(session, index)
        seed_path = DATA_DIR / "seed" / "places_2026-12-18.json"
        if seed_path.exists() and session.query(Place).count() == 0:
            from app.api.places import seed_places_from_file

            added = seed_places_from_file(session, seed_path)
            log.info("Loaded %d seed places from %s", added, seed_path)
        hysteresis = Hysteresis.load_from_session(session)

    providers = build_providers(settings)
    routing = build_routing_provider(settings)
    dining = OverpassDiningProvider(
        http=getattr(providers, "http", None),
        mock_mode=settings.mock_mode,
        settings=settings,
    )
    if getattr(routing, "estimated", False):
        log.warning(
            "Routing provider %s is using the estimated fallback instead of Valhalla",
            routing.__class__.__name__,
        )
    else:
        log.info("Routing provider: %s", routing.__class__.__name__)
    risk_engine = RiskEngine(
        index, load_rules(), event_bus=bus, hysteresis=hysteresis
    )
    poller = RiskPoller(session_factory, providers, risk_engine, runtime_state=state)
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        poller.poll_alerts,
        "interval",
        seconds=settings.alert_poll_seconds,
        id="poll_alerts",
        replace_existing=True,
    )
    scheduler.add_job(
        poller.poll_weather,
        "interval",
        seconds=settings.weather_poll_seconds,
        id="poll_weather",
        replace_existing=True,
    )
    scheduler.start()

    app.state.providers = providers
    app.state.routing = routing
    app.state.dining = dining
    app.state.risk_engine = risk_engine
    app.state.poller = poller
    app.state.scheduler = scheduler
    from app.planner.replanner import get_default_replanner

    default_replanner = get_default_replanner()
    prev_dining = default_replanner.dining_provider
    default_replanner.dining_provider = dining
    mode = "mock" if settings.mock_mode else "live"
    state.provider_status = {
        name: mode for name in ("alerts", "weather", "pois", "geocoder")
    }
    if settings.poll_on_startup:
        try:
            await poller.poll_all()
        except Exception:
            log.exception("Initial startup poll failed")
    log.info(
        "Started %s %s (mock_mode=%s)",
        settings.app_name,
        settings.app_version,
        settings.mock_mode,
    )
    try:
        yield
    finally:
        default_replanner.dining_provider = prev_dining
        scheduler.shutdown(wait=False)
        aclose_routing = getattr(routing, "aclose", None)
        if callable(aclose_routing):
            await aclose_routing()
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
