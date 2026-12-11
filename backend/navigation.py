"""Amap Web Service operations for the local walking directions screen."""
import json
from http.client import HTTPException as HTTPClientError
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import build_opener

from pydantic import BaseModel, Field

from .deepseek import NoRedirect, ProviderError


AMAP = "https://restapi.amap.com"
BAD_REPLY = "高德返回的数据不完整，请稍后重试。"
NO_ROUTE = "高德未找到可步行到达的路线，请调整起点或终点。"
UNAVAILABLE = "导航服务暂时不可用，请稍后再试。"


class Location(BaseModel):
    lng: float = Field(ge=-180, le=180, strict=True)
    lat: float = Field(ge=-90, le=90, strict=True)

    def as_param(self):
        return f"{self.lng:.6f},{self.lat:.6f}"


class PlaceSearch(BaseModel):
    query: str = Field(default="", max_length=80)
    city: str = Field(default="", max_length=40)
    origin: Location | None = None


class WalkingRoute(BaseModel):
    origin: Location
    destination: Location


def upstream_error(code):
    if code in {"10001", "10002", "10005", "10006", "10007", "10008", "10009", "10012", "10013",
                "10026", "10041", "40002"}:
        return ProviderError(403, UNAVAILABLE)
    if code in {"10003", "10010", "10044", "40000"}:
        return ProviderError(429, UNAVAILABLE)
    if code in {"10004", "10014", "10015", "10019", "10020", "10021", "10029"}:
        return ProviderError(429, "高德请求过于频繁，请稍后再试。")
    if code == "20011":
        return ProviderError(422, "暂不支持该地点所在区域，请换一个地点。")
    if code in {"20800", "20801", "20802", "20803"}:
        return ProviderError(422, NO_ROUTE)
    if code == "20012":
        return ProviderError(422, "高德无法检索此关键词，请更换地点名称。")
    return ProviderError(502, "高德服务暂时不可用，请稍后重试。")


def request_amap(key, path, params):
    if not key:
        raise ProviderError(503, UNAVAILABLE)
    url = f"{AMAP}{path}?{urlencode({**params, 'key': key, 'output': 'json'})}"
    try:
        with build_opener(NoRedirect()).open(url, timeout=12) as response:
            raw = response.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError
        result = json.loads(raw)
    except HTTPError as exc:
        exc.close()
        if exc.code == 429:
            raise upstream_error("10004") from None
        if exc.code in (401, 403):
            raise upstream_error("10002") from None
        raise ProviderError(502, "高德服务暂时不可用，请稍后重试。") from None
    except (TimeoutError, URLError, OSError, HTTPClientError):
        raise ProviderError(503, "连接高德失败或超时，请检查网络后重试。") from None
    except (ValueError, RecursionError):
        raise ProviderError(502, BAD_REPLY) from None
    if not isinstance(result, dict) or str(result.get("status")) not in {"0", "1"}:
        raise ProviderError(502, BAD_REPLY)
    if str(result["status"]) == "0":
        raise upstream_error(str(result.get("infocode", "")))
    return result


def read_location(raw):
    if not isinstance(raw, str):
        return None
    try:
        lng, lat = raw.split(",")
        return Location(lng=float(lng), lat=float(lat)).model_dump()
    except ValueError:
        return None


def convert_location(key, gps):
    result = request_amap(key, "/v3/assistant/coordinate/convert",
                          {"coordsys": "gps", "locations": gps.as_param()})
    location = read_location(result.get("locations"))
    if location is None:
        raise ProviderError(502, BAD_REPLY)
    return {"location": location}


def metric(value):
    # Optional numeric values may be absent or empty arrays in Amap responses.
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) < 12:
        return int(value)
    return None


def search_places(key, search):
    params = {"page_size": 10}
    if query := search.query.strip():
        params["keywords"] = query
    if city := search.city.strip():
        params.update(region=city, city_limit="true")
    if search.origin:
        path = "/v5/place/around"
        params.update(location=search.origin.as_param(), radius=5000)
    elif query:
        path = "/v5/place/text"
    else:
        raise ProviderError(422, "请输入地点名称，或先选择搜索周边的起点。")
    pois = request_amap(key, path, params).get("pois")
    if not isinstance(pois, list):
        raise ProviderError(502, BAD_REPLY)
    places = []
    for item in pois[:10]:
        if not isinstance(item, dict):
            continue
        location = read_location(item.get("location"))
        name, poi_id = item.get("name"), item.get("id")
        if not location or not isinstance(name, str) or not name.strip() or not isinstance(poi_id, str) or not poi_id:
            continue
        parts = [item.get(field) for field in ("cityname", "adname", "address")]
        address = " ".join(dict.fromkeys(part.strip() for part in parts if isinstance(part, str) and part.strip()))
        places.append({"id": poi_id, "name": name.strip(), "address": address, "location": location,
                       "distanceMeters": metric(item.get("distance")) if search.origin else None})
    return {"places": places}


def plan_walk(key, trip):
    result = request_amap(key, "/v5/direction/walking", {"origin": trip.origin.as_param(),
                          "destination": trip.destination.as_param(), "show_fields": "cost"})
    route = result.get("route")
    paths = route.get("paths") if isinstance(route, dict) else None
    if paths == [] or (str(result.get("count")) == "0" and not paths):
        raise ProviderError(404, NO_ROUTE)
    if not isinstance(paths, list) or not isinstance(paths[0], dict):
        raise ProviderError(502, BAD_REPLY)
    path = paths[0]
    distance = metric(path.get("distance"))
    cost = path.get("cost")
    duration = metric(cost.get("duration")) if isinstance(cost, dict) else None
    if distance is None or duration is None or not isinstance(path.get("steps"), list):
        raise ProviderError(502, BAD_REPLY)
    steps = []
    for step in path["steps"]:
        instruction = step.get("instruction") if isinstance(step, dict) else None
        if not isinstance(instruction, str) or not instruction.strip():
            raise ProviderError(502, BAD_REPLY)
        steps.append({"instruction": instruction.strip(), "distanceMeters": metric(step.get("step_distance"))})
    if distance > 0 and not steps:
        raise ProviderError(502, BAD_REPLY)
    return {"distanceMeters": distance, "durationSeconds": duration, "steps": steps}
