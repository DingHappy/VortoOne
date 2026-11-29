"""Public forecast for direct personal-Codex weather requests."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp

_GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
_FORECAST = "https://api.open-meteo.com/v1/forecast"
_SOURCE = "[Open-Meteo](https://open-meteo.com/en/docs)"
_MET_FORECAST = "https://api.met.no/weatherapi/locationforecast/2.0/compact"
_MET_SOURCE = ("[挪威气象局 MET Norway](https://api.met.no/weatherapi/locationforecast/2.0/documentation)"
               " · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) · 按当地日期汇总")
_MET_HEADERS = {"User-Agent": "VortoOne (https://vortoone.com/)"}
_TIMEOUT = 8
_PRIMARY_REQUEST_TIMEOUT = 2.5
_MAX_RESPONSE = 128 * 1024
_MET_CACHE_SECONDS = 3 * 3600
_MET_CACHE_SIZE = 32
_MET_CACHE: OrderedDict[tuple[str, str], tuple[float, str, list]] = OrderedDict()
_CITY_NEEDED = "你想查哪个城市的天气？可以告诉我城市名，例如「宁波」或「宁波明天天气」。"
_NO_WEATHER = "暂时查不到这个城市的天气，请稍后重试。"

_ZH_TIMES = {
    "现在": "now", "当前": "now", "此刻": "now", "实时": "now", "今天": "today", "今日": "today",
    "明天": "tomorrow", "明日": "tomorrow", "后天": "day_after", "这几天": "forecast", "未来几天": "forecast",
    "未来3天": "forecast", "未来三天": "forecast", "未来一周": "week", "未来7天": "week",
    "未来七天": "week", "一周": "week", "本周": "week", "周末": "weekend", "今天晚上": "today",
    "昨天": "past", "前天": "past", "昨日": "past", "上周": "past", "去年": "past",
}
_EN_TIMES = {
    "now": "now", "current": "now", "today": "today", "tonight": "today", "tomorrow": "tomorrow",
    "the day after tomorrow": "day_after", "this week": "week", "next seven days": "week",
    "this weekend": "weekend", "yesterday": "past", "last week": "past",
}
_ZH_TIME = "|".join(map(re.escape, sorted(_ZH_TIMES, key=len, reverse=True)))
_EN_TIME = "|".join(map(re.escape, sorted(_EN_TIMES, key=len, reverse=True)))
_ZH_PREFIX = r"(?:请问|请)?(?:帮我)?(?:查(?:看|询)?(?:一下|下)?|查查|看(?:看|一下|下)?|告诉我)?\s*"
_ZH_CITY = r"[\u3400-\u9fff]{2,12}?"
_ZH_METRIC = r"(?:天气(?:预报)?|气温|温度|几度|(?:还|是否)?(?:会|有|要)?(?:下雨|下雪|雨|雪))"
_ZH_END = r"(?:怎么样|怎么了|怎样|如何|是什么|是多少|有多少|多少度?|了吗|吗|不|呢)?"
_ZH_REQUEST = re.compile(
    rf"{_ZH_PREFIX}(?:(?P<before>{_ZH_TIME})\s*)?(?P<city>{_ZH_CITY})(?:,\s*(?P<region>{_ZH_CITY}))?"
    rf"(?:(?P<after>{_ZH_TIME})\s*)?(?:的)?{_ZH_METRIC}{_ZH_END}"
)
_ZH_NO_CITY = re.compile(rf"{_ZH_PREFIX}(?P<when>{_ZH_TIME})?(?:的)?{_ZH_METRIC}{_ZH_END}")
_EN_CITY = r"[a-zA-Z]{2,20}(?:[ -][a-zA-Z]{2,20}){0,3}?"
_EN_METRIC = r"(?:weather(?: forecast)?|forecast|temperature)"
_EN_REQUEST = re.compile(
    rf"(?:what(?:'s| is) (?:the )?|show me (?:the )?|check (?:the )?)?"
    rf"{_EN_METRIC} (?:in|for) (?P<city>{_EN_CITY})(?:,\s*(?P<region>{_EN_CITY}))?"
    rf"(?: (?P<after>{_EN_TIME}))?", re.I,
)
_EN_CITY_FIRST = re.compile(rf"(?P<city>{_EN_CITY}) {_EN_METRIC}(?: (?P<after>{_EN_TIME}))?", re.I)
_EN_NO_CITY = re.compile(rf"(?:what(?:'s| is) (?:the )?)?{_EN_METRIC}(?: (?P<after>{_EN_TIME}))?", re.I)
_LOCAL = {"这里", "当地", "附近", "我家", "本地", "所在城市", "当前位置", "我们这里", "我们这边",
          "这边", "今天", "明天", "后天", "看看", "查查", "here", "me", "near me", "my location"}
_PRIVATE_PLACE = re.compile(
    r"我家|这里|附近|这边|门牌|小区|宿舍|大厦|公司|单位|楼栋|地址|路口|[路街巷弄号座楼幢栋]|"
    r"密钥|密码|令牌|订单|文件|项目|学号|电话|邮箱|身份|"
    r"\b(?:my|our|near|home|address|office|room|street|road|suite|school|secret|password|token)\b", re.I,
)

_WMO = {
    0: "晴", 1: "大部晴朗", 2: "局部多云", 3: "阴", 45: "雾", 48: "冻雾",
    51: "小毛毛雨", 53: "毛毛雨", 55: "较强毛毛雨", 56: "小冻毛毛雨", 57: "冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "小冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "米雪",
    80: "小阵雨", 81: "阵雨", 82: "强阵雨", 85: "阵雪", 86: "强阵雪",
    95: "雷暴", 96: "雷暴伴小冰雹", 99: "雷暴伴冰雹",
}
_MET_SYMBOLS = {"clearsky": "晴", "fair": "大部晴朗", "partlycloudy": "局部多云", "cloudy": "阴",
                "fog": "雾", "lightrain": "小雨", "rain": "雨", "heavyrain": "大雨",
                "lightrainshowers": "小阵雨", "rainshowers": "阵雨", "heavyrainshowers": "大阵雨",
                "sleet": "雨夹雪", "snow": "雪", "lightsnow": "小雪", "heavysnow": "大雪"}


@dataclass(frozen=True)
class _Request:
    city: str
    when: str = "forecast"
    region: str = ""


@dataclass(frozen=True)
class _Place:
    name: str
    region: str
    latitude: float
    longitude: float
    zone: ZoneInfo | None = field(default=None, compare=False)


class _Unavailable(ValueError):
    pass


def _request(prompt: str) -> _Request | None:
    if not isinstance(prompt, str) or len(prompt) > 100 or any(ord(ch) < 32 for ch in prompt):
        return None
    text = unicodedata.normalize("NFKC", prompt).strip().rstrip("?!。！. ")
    if text.startswith(("不要", "别查", "不用", "不查", "不想查")):
        return None
    if match := _ZH_NO_CITY.fullmatch(text):
        return _Request("", _ZH_TIMES.get(match["when"] or "", "forecast"))
    if match := _ZH_REQUEST.fullmatch(text):
        when = _ZH_TIMES.get(match["after"] or match["before"] or "", "forecast")
        city = match["city"].removesuffix("市")
        region = match["region"] or ""
        if city in _LOCAL or _PRIVATE_PLACE.search(city + region) or re.search(_ZH_TIME, city):
            return _Request("", when)
        return _Request(city, when, region)
    if match := (_EN_REQUEST.fullmatch(text) or _EN_CITY_FIRST.fullmatch(text)):
        city = match["city"].lower()
        when = _EN_TIMES.get((match["after"] or "").lower(), "forecast")
        region = match.groupdict().get("region") or ""
        if city in _LOCAL or _PRIVATE_PLACE.search(f"{city} {region}"):
            return _Request("", when)
        return _Request(city, when, region)
    if match := _EN_NO_CITY.fullmatch(text):
        return _Request("", _EN_TIMES.get((match["after"] or "").lower(), "forecast"))
    return None


async def _response_json(response: aiohttp.ClientResponse) -> dict:
    if response.status != 200:
        raise _Unavailable
    data = bytearray()
    async for chunk in response.content.iter_chunked(8192):
        data.extend(chunk)
        if len(data) > _MAX_RESPONSE:
            raise _Unavailable
    payload = json.loads(data)
    if not isinstance(payload, dict) or payload.get("error"):
        raise _Unavailable
    return payload


async def _get(session: aiohttp.ClientSession, url: str, query: dict[str, Any]) -> dict:
    async with session.get(url, params=query, allow_redirects=False,
                           timeout=aiohttp.ClientTimeout(total=_PRIMARY_REQUEST_TIMEOUT)) as response:
        return await _response_json(response)


def _label(value: object) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= 50:
        return ""
    return value if all(ch.isalpha() or ch in " -'" for ch in value) else ""


def _name(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().strip().removesuffix("市")
    return " ".join(value.replace("-", " ").split())


def _number(value: object, lower: float, upper: float) -> float | None:
    if type(value) in (int, float) and lower <= value <= upper and math.isfinite(value):
        return float(value)
    return None


def _zone(value: object) -> ZoneInfo | None:
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_+\-/]{1,80}", value):
        try:
            return ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            pass
    return None


async def _geocode(session: aiohttp.ClientSession, request: _Request) -> _Place | None:
    city = request.city
    region = request.region
    query = {"count": 8, "language": "zh" if not city.isascii() else "en", "name": city}
    names = {_name(city)}
    if (_name(city) in {"宁波", "浙江宁波", "浙江省宁波", "ningbo"}
            and _name(region) in {"", "浙江", "浙江省", "zhejiang", "中国", "china"}):
        query.update(name="Ningbo, Zhejiang", language="zh", countryCode="CN")
        names.update({"宁波", "ningbo"})
    elif region:
        query["name"] = f"{city}, {region}"
    rows = (await _get(session, _GEOCODE, query)).get("results")
    if not isinstance(rows, list):
        return None
    places = set()
    for row in rows[:8]:
        if not isinstance(row, dict) or not str(row.get("feature_code") or "").startswith("PPL"):
            continue
        name, admin = _label(row.get("name")), _label(row.get("admin1"))
        if not name or _name(name) not in names:
            continue
        lat = _number(row.get("latitude"), -90, 90)
        lon = _number(row.get("longitude"), -180, 180)
        if lat is not None and lon is not None:
            places.add(_Place(name, admin, lat, lon, _zone(row.get("timezone"))))
    if len(places) > 1:
        raise _Unavailable("查到多个同名地点。请附上省份或国家，例如「宁波，浙江」或「Paris, France」。")
    return next(iter(places), None)


def _date_window(when: str, today: date) -> tuple[date, date]:
    limit = 7 if when in {"week", "weekend"} else 3 if when == "forecast" else 1
    day_offset = {"tomorrow": 1, "day_after": 2}.get(when, 0)
    first = today + timedelta(days=day_offset if when != "weekend" else max(0, 5 - today.weekday()))
    return first, first + timedelta(days=2 if when == "weekend" else limit)


def _daily_weather(data: object, when: str, today: date) -> list[str]:
    if not isinstance(data, dict) or not isinstance(dates := data.get("time"), list):
        return []
    first, end = _date_window(when, today)

    def field(key: str, index: int) -> object:
        value = data.get(key)
        return value[index] if isinstance(value, list) and index < len(value) else None

    rows = []
    for index, value in enumerate(dates[:7]):
        try:
            day = date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
        except ValueError:
            continue
        if day is None or not first <= day < end:
            continue
        if when == "weekend" and day.weekday() < 5:
            continue
        low = _number(field("temperature_2m_min", index), -100, 70)
        high = _number(field("temperature_2m_max", index), -100, 70)
        rain = _number(field("precipitation_probability_max", index), 0, 100)
        code = _number(field("weather_code", index), 0, 99)
        facts = [_WMO[code]] if code in _WMO else []
        if low is not None and high is not None and low <= high:
            facts.append(f"{low:g}–{high:g} °C")
        if rain is not None:
            facts.append(f"最高降水概率 {rain:g}%")
        if facts:
            rows.append(f"- {day.isoformat()} · " + " · ".join(facts))
    return rows


def _forecast_text(payload: dict, place: _Place, when: str) -> str:
    offset = payload.get("utc_offset_seconds")
    if type(offset) is not int or not -64800 <= offset <= 64800:
        raise _Unavailable
    local_now = datetime.now(timezone(timedelta(seconds=offset)))
    selected = _daily_weather(payload.get("daily"), when, local_now.date())
    current = payload.get("current")
    lines = []
    if when in {"now", "today", "forecast"} and isinstance(current, dict):
        at = current.get("time")
        try:
            observed = datetime.strptime(at, "%Y-%m-%dT%H:%M").replace(tzinfo=local_now.tzinfo)
        except (TypeError, ValueError):
            observed = None
        if observed is not None and abs(local_now - observed) <= timedelta(hours=2):
            code = _number(current.get("weather_code"), 0, 99)
            facts = [_WMO[code]] if code in _WMO else []
            for key, lower, upper, label, unit in (
                ("temperature_2m", -100, 70, "", " °C"),
                ("apparent_temperature", -120, 90, "体感 ", " °C"),
                ("relative_humidity_2m", 0, 100, "湿度 ", "%"),
            ):
                if (value := _number(current.get(key), lower, upper)) is not None:
                    facts.append(f"{label}{value:g}{unit}")
            if facts:
                clock = observed.strftime("%Y-%m-%d %H:%M")
                lines.append(f"**当前天气**（当地时间 {clock}，模型估算）\n\n" + " · ".join(facts))
    if selected:
        lines.append("**天气预报**（当地日期）\n\n" + "\n".join(selected))
    if not lines:
        return _NO_WEATHER
    location = " · ".join(dict.fromkeys(filter(None, (place.name, place.region))))
    return f"**{location}天气**\n\n" + "\n\n".join(lines) + f"\n\n数据来源 {_SOURCE}"


def _met_series(payload: dict) -> list:
    properties = payload.get("properties")
    if not isinstance(properties, dict):
        raise _Unavailable
    meta, series = properties.get("meta"), properties.get("timeseries")
    units = meta.get("units") if isinstance(meta, dict) else None
    if not isinstance(units, dict) or units.get("air_temperature") != "celsius" or not isinstance(series, list):
        raise _Unavailable
    return series


def _met_cache_duration(expires: str) -> float:
    if expires:
        try:
            deadline = parsedate_to_datetime(expires)
            if deadline.tzinfo is not None:
                return max(0, (deadline - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            pass
    return _MET_CACHE_SECONDS


async def _get_met(session: aiohttp.ClientSession, place: _Place) -> list:
    location = (f"{place.latitude:.4f}", f"{place.longitude:.4f}")
    cached = _MET_CACHE.pop(location, None)
    if cached is not None and cached[0] > time.monotonic():
        _MET_CACHE[location] = cached
        return cached[2]
    headers = {**_MET_HEADERS, "If-Modified-Since": cached[1]} if cached and cached[1] else _MET_HEADERS
    async with session.get(_MET_FORECAST, params=dict(zip(("lat", "lon"), location)), headers=headers,
                           allow_redirects=False) as response:
        if response.status == 304 and cached is not None:
            modified, series = cached[1:]
        else:
            modified = response.headers.get("Last-Modified", "")
            series = _met_series(await _response_json(response))
        lifetime = _met_cache_duration(response.headers.get("Expires", ""))
    if lifetime > 0:
        _MET_CACHE[location] = (time.monotonic() + lifetime, modified, series)
        if len(_MET_CACHE) > _MET_CACHE_SIZE:
            _MET_CACHE.popitem(last=False)
    return series


def _met_entries(series: list, zone: ZoneInfo, now: datetime):
    for row in series:
        if not isinstance(row, dict) or not isinstance(row.get("time"), str):
            continue
        try:
            at = datetime.fromisoformat(row["time"].replace("Z", "+00:00"))
        except ValueError:
            continue
        if at.tzinfo is None or at < now - timedelta(hours=1):
            continue
        data = row.get("data")
        if not isinstance(data, dict):
            continue
        instant = data.get("instant")
        details = instant.get("details") if isinstance(instant, dict) else None
        temperature = _number(details.get("air_temperature"), -100, 70) if isinstance(details, dict) else None
        if temperature is None:
            continue
        interval = data.get("next_1_hours") or data.get("next_6_hours")
        summary = interval.get("summary") if isinstance(interval, dict) else None
        symbol = summary.get("symbol_code") if isinstance(summary, dict) else None
        condition = _MET_SYMBOLS.get(symbol.split("_", 1)[0], "") if isinstance(symbol, str) else ""
        yield at.astimezone(zone), temperature, condition


def _met_forecast_text(series: list, place: _Place, when: str) -> str:
    zone = place.zone
    if zone is None:
        return _NO_WEATHER
    now = datetime.now(zone)
    first, end = _date_window(when, now.date())
    groups: dict[date, list[tuple[float, str]]] = {}
    for at, temperature, condition in _met_entries(series, zone, now):
        if first <= at.date() < end and (when != "now" or abs(at - now) <= timedelta(hours=1)):
            groups.setdefault(at.date(), []).append((temperature, condition))
    if not groups:
        return _NO_WEATHER
    rows = []
    for day, samples in sorted(groups.items()):
        conditions = list(dict.fromkeys(condition for _, condition in samples if condition))
        low, high = min(temperature for temperature, _ in samples), max(temperature for temperature, _ in samples)
        facts = ["、".join(conditions)] if conditions else []
        facts.append(f"{low:g}–{high:g} °C" if low != high else f"{low:g} °C")
        rows.append(f"- {day.isoformat()} · " + " · ".join(facts))
    location = " · ".join(dict.fromkeys(filter(None, (place.name, place.region))))
    return (f"**{location}天气预报**（当地日期，气温范围按预报时点汇总）\n\n"
            + "\n".join(rows) + f"\n\n数据来源 {_MET_SOURCE}")


async def _lookup(request: _Request) -> str:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=_TIMEOUT), trust_env=False) as session:
        place = await _geocode(session, request)
        if place is None:
            return "没能确认这个城市。请试试城市全名，或附上省份、国家。"
        try:
            payload = await _get(session, _FORECAST, {
                "latitude": place.latitude, "longitude": place.longitude, "timezone": "auto", "forecast_days": 7,
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code",
                "daily": "temperature_2m_min,temperature_2m_max,precipitation_probability_max,weather_code",
                "temperature_unit": "celsius",
            })
            forecast = _forecast_text(payload, place, request.when)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError):
            forecast = _NO_WEATHER
        if forecast != _NO_WEATHER or place.zone is None:
            return forecast
        return _met_forecast_text(await _get_met(session, place), place, request.when)


async def personal_codex_weather(prompt: str) -> str | None:
    """Return a direct, sourced reply for a weather request, or None for other turns."""
    request = _request(prompt)
    if request is None:
        return None
    if request.when == "past":
        return "目前可以查当前天气和接下来几天的预报。"
    if not request.city:
        return _CITY_NEEDED
    try:
        return await asyncio.wait_for(_lookup(request), _TIMEOUT)
    except _Unavailable as error:
        return str(error) or _NO_WEATHER
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError):
        return _NO_WEATHER
