"""Open-Meteo hourly forecast and elevation client with coarse grid batching."""

from app.config import Settings, get_settings
from app.providers.base import ForecastPoint
from app.providers.fixtures import load_fixture
from app.providers.http import HttpClient, ProviderError
from app.timeutil import parse_ts

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ELEVATION_URL = "https://api.open-meteo.com/v1/elevation"
GRID_DEG = 0.25
BATCH_SIZE = 50
HOURLY_PARAMS = [
    "precipitation",
    "snowfall",
    "wind_gusts_10m",
    "temperature_2m",
    "weather_code",
]


def grid_point(lat: float, lon: float) -> tuple[float, float]:
    """Snap a coordinate to the shared 0.25 degree forecast cell."""
    return (
        round(round(lat / GRID_DEG) * GRID_DEG, 4),
        round(round(lon / GRID_DEG) * GRID_DEG, 4),
    )


class OpenMeteoWeatherProvider:
    def __init__(
        self,
        http: HttpClient | None = None,
        *,
        mock_mode: bool = False,
        settings: Settings | None = None,
    ) -> None:
        if not mock_mode and http is None:
            raise ValueError("live weather provider needs an HttpClient")
        self.http = http
        self.mock_mode = mock_mode
        self.settings = settings or get_settings()

    async def fetch_hourly(self, points: list[tuple[float, float]]) -> list[ForecastPoint]:
        if not points:
            return []
        cells = list(dict.fromkeys(grid_point(lat, lon) for lat, lon in points))
        if self.mock_mode:
            block = load_fixture("openmeteo_forecast.json")
            return [parse_forecast_block(block, lat, lon) for lat, lon in cells]

        assert self.http is not None
        points_out: list[ForecastPoint] = []
        for offset in range(0, len(cells), BATCH_SIZE):
            batch = cells[offset : offset + BATCH_SIZE]
            params = {
                "latitude": ",".join(f"{lat}" for lat, _ in batch),
                "longitude": ",".join(f"{lon}" for _, lon in batch),
                "hourly": ",".join(HOURLY_PARAMS),
                "forecast_days": self.settings.open_meteo_forecast_days,
                "timezone": "GMT",
            }
            payload = await self.http.get_json(FORECAST_URL, params=params, cache_ttl=600)
            blocks = payload if isinstance(payload, list) else [payload]
            if len(blocks) != len(batch):
                raise ProviderError(
                    f"open-meteo returned {len(blocks)} blocks for {len(batch)} grid cells"
                )
            points_out.extend(
                parse_forecast_block(block, lat, lon)
                for (lat, lon), block in zip(batch, blocks, strict=True)
            )
        return points_out

    async def fetch_elevation(self, points: list[tuple[float, float]]) -> list[float]:
        if not points:
            return []
        keys = [(round(lat, 4), round(lon, 4)) for lat, lon in points]
        unique = list(dict.fromkeys(keys))
        if self.mock_mode:
            elevation = load_fixture("openmeteo_elevation.json")["elevation"][0]
            values = [float(elevation)] * len(unique)
        else:
            assert self.http is not None
            values = []
            for offset in range(0, len(unique), BATCH_SIZE):
                batch = unique[offset : offset + BATCH_SIZE]
                params = {
                    "latitude": ",".join(f"{lat}" for lat, _ in batch),
                    "longitude": ",".join(f"{lon}" for _, lon in batch),
                }
                payload = await self.http.get_json(
                    ELEVATION_URL, params=params, cache_ttl=86400
                )
                batch_values = [float(v) for v in payload.get("elevation") or []]
                if len(batch_values) != len(batch):
                    raise ProviderError(
                        f"open-meteo elevation returned {len(batch_values)} values "
                        f"for {len(batch)} points"
                    )
                values.extend(batch_values)
        lookup = dict(zip(unique, values, strict=True))
        return [lookup[key] for key in keys]


def parse_forecast_block(block: dict, lat: float, lon: float) -> ForecastPoint:
    hourly = block.get("hourly") or {}
    times = hourly.get("time") or []
    if not times:
        raise ProviderError("open-meteo forecast block has no hourly timestamps")

    def series(key: str) -> list[float]:
        values = hourly.get(key) or []
        if len(values) != len(times):
            raise ProviderError(f"open-meteo hourly '{key}' length mismatch")
        return [float(v if v is not None else 0.0) for v in values]

    codes = hourly.get("weather_code") or [0] * len(times)
    if len(codes) != len(times):
        raise ProviderError("open-meteo hourly 'weather_code' length mismatch")

    return ForecastPoint(
        lat=lat,
        lon=lon,
        hourly_ts=[parse_ts(t) for t in times],
        precipitation_mm=series("precipitation"),
        snowfall_cm=series("snowfall"),
        wind_gusts_kmh=series("wind_gusts_10m"),
        temperature_c=series("temperature_2m"),
        weather_code=[int(c if c is not None else 0) for c in codes],
    )
