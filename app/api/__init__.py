from contextlib import asynccontextmanager

from fastapi import APIRouter

from app.api import (
    admin,
    auth,
    eateries,
    health,
    itineraries,
    places,
    risk,
    sharing,
    stream,
    user_lists,
)


@asynccontextmanager
async def _api_lifespan(_app):
    from app.planner.replanner import start_default_replanner, stop_default_replanner

    await start_default_replanner()
    try:
        yield
    finally:
        await stop_default_replanner()


api_router = APIRouter(lifespan=_api_lifespan)
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(places.router)
api_router.include_router(eateries.router)
api_router.include_router(user_lists.router)
api_router.include_router(risk.router)
api_router.include_router(admin.router)
api_router.include_router(itineraries.router)
api_router.include_router(stream.router)
api_router.include_router(sharing.router)
