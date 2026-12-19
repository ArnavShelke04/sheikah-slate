"""Environment-driven settings. Every key comes from the environment or .env."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_name: str = "tourism-router"
    app_version: str = "0.1.0"
    # Sent as User-Agent to every OSM service; must carry a contact address.
    app_user_agent: str = "tourism-router/0.1 (set APP_USER_AGENT with a contact email)"

    db_path: Path = DATA_DIR / "tourism.db"
    auth_db_path: Path | None = None
    require_auth: bool = False
    session_ttl_hours: int = 168
    alert_poll_seconds: int = 300
    weather_poll_seconds: int = 3600
    poll_on_startup: bool = False

    mock_mode: bool = False
    allowed_origins: str = "*"
    admin_token: str | None = None

    valhalla_url: str = "http://valhalla:8002"
    routing_provider: str = "estimated"
    replan_debounce_seconds: int = 30
    replan_min_interval_seconds: int = 300
    solver_time_limit_seconds: float = 5.0
    opentripmap_key: str | None = None
    openweather_key: str | None = None
    # Public Overpass mirrors are volatile; keep the instance configurable.
    overpass_url: str = "https://overpass-api.de/api/interpreter"
    open_meteo_forecast_days: int = 7

    lunch_restaurant_radius_m: float = 2000.0
    lunch_restaurant_limit: int = 5
    lunch_restaurant_timeout_seconds: float = 12.0

    freeze_minutes: int = 45
    log_level: str = "INFO"

    @property
    def origins(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def resolved_auth_db_path(self) -> Path:
        if self.auth_db_path is not None:
            return self.auth_db_path
        return self.db_path.with_name("auth.db")


@lru_cache
def get_settings() -> Settings:
    return Settings()
