from fastapi import APIRouter

from app.api import admin, health, itineraries, places, risk, stream, user_lists

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(places.router)
api_router.include_router(user_lists.router)
api_router.include_router(risk.router)
api_router.include_router(admin.router)
api_router.include_router(itineraries.router)
api_router.include_router(stream.router)


@api_router.on_event("startup")
async def _start_replanner_worker() -> None:
    from app.planner.replanner import start_default_replanner

    await start_default_replanner()


@api_router.on_event("shutdown")
async def _stop_replanner_worker() -> None:
    from app.planner.replanner import stop_default_replanner

    await stop_default_replanner()
