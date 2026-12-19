"""Overpass API client for tourist POIs by bounding box."""

from app.config import Settings, get_settings
from app.providers.base import Poi
from app.providers.fixtures import load_fixture
from app.providers.http import HttpClient, ProviderError

QUERY_TEMPLATE = """[out:json][timeout:60];
(
  nwr["tourism"~"^(attraction|viewpoint|museum|zoo|theme_park|gallery)$"]["name"]({{bbox}});
  nwr["historic"~"^(fort|castle|monument|ruins|archaeological_site|memorial)$"]["name"]({{bbox}});
  nwr["natural"~"^(peak|waterfall|hot_spring|beach|cave_entrance)$"]["name"]({{bbox}});
  nwr["leisure"~"^(park|nature_reserve)$"]["name"]({{bbox}});
  nwr["amenity"="place_of_worship"]["name"]["wikidata"]({{bbox}});
);
out center tags;"""


def build_query(south: float, west: float, north: float, east: float) -> str:
    bbox = f"{south},{west},{north},{east}"
    return QUERY_TEMPLATE.replace("{{bbox}}", bbox)


FALLBACK_OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)


class OverpassPoiProvider:
    def __init__(
        self,
        http: HttpClient | None = None,
        *,
        mock_mode: bool = False,
        settings: Settings | None = None,
    ) -> None:
        if not mock_mode and http is None:
            raise ValueError("live Overpass provider needs an HttpClient")
        self.http = http
        self.mock_mode = mock_mode
        self.settings = settings or get_settings()

    async def fetch_bbox(
        self, south: float, west: float, north: float, east: float
    ) -> list[Poi]:
        if self.mock_mode:
            payload = load_fixture("overpass_pois.json")
        else:
            assert self.http is not None
            query = build_query(south, west, north, east)
            urls = list(dict.fromkeys([self.settings.overpass_url, *FALLBACK_OVERPASS_URLS]))
            last_exc: ProviderError | None = None
            payload = None
            for url in urls:
                try:
                    payload = await self.http.post_json(
                        url,
                        data={"data": query},
                        cache_ttl=86400,
                    )
                    break
                except ProviderError as exc:
                    last_exc = exc
            if payload is None:
                assert last_exc is not None
                raise last_exc
        return parse_overpass(payload)


def parse_overpass(payload: dict) -> list[Poi]:
    if not isinstance(payload, dict):
        raise ProviderError("unexpected Overpass payload")
    if "elements" not in payload:
        raise ProviderError("Overpass payload has no elements (server error page?)")

    pois: list[Poi] = []
    for element in payload.get("elements") or []:
        tags = element.get("tags") or {}
        name = (tags.get("name") or "").strip()
        lat = element.get("lat")
        lon = element.get("lon")
        if lat is None or lon is None:
            center = element.get("center") or {}
            lat = center.get("lat")
            lon = center.get("lon")
        if not name or lat is None or lon is None:
            continue
        pois.append(
            Poi(
                osm_id=f"{element.get('type')}/{element.get('id')}",
                name=name,
                category=category_for(tags),
                lat=float(lat),
                lon=float(lon),
                tags=tags,
            )
        )
    return pois


def category_for(tags: dict) -> str:
    for key in ("tourism", "historic", "natural", "leisure"):
        value = tags.get(key)
        if value:
            return str(value)
    if tags.get("amenity") == "place_of_worship":
        return "temple"
    return "attraction"
