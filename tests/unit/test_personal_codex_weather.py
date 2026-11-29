import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pytest

from src.agents import personal_codex_weather as weather


@pytest.fixture
def provider(monkeypatch):
    class FixedTime(datetime):
        @classmethod
        def now(cls, tz=None):
            fixed = cls(2026, 11, 29, 0, 10, tzinfo=timezone.utc)
            return fixed.replace(tzinfo=None) if tz is None else fixed.astimezone(tz)

    monkeypatch.setattr(weather, "datetime", FixedTime)
    calls = []
    places = {"results": [{
        "name": "宁波市", "admin1": "浙江省", "feature_code": "PPLA2",
        "latitude": 29.878, "longitude": 121.55, "timezone": "Asia/Shanghai",
    }]}
    forecast = {
        "utc_offset_seconds": 28800,
        "current": {
            "time": "2026-11-29T08:00", "temperature_2m": 14.5,
            "relative_humidity_2m": 70, "apparent_temperature": 13, "weather_code": 2,
        },
        "daily": {
            "time": ["2026-11-29", "2026-11-30", "2026-12-01"],
            "temperature_2m_min": [10, 11, 12], "temperature_2m_max": [16, 18, 20],
            "precipitation_probability_max": [20, 80, None], "weather_code": [2, 61, 0],
        },
    }

    async def fake_get(_session, url, params):
        calls.append((url, params))
        if url == weather._GEOCODE:
            return places
        assert url == weather._FORECAST
        return forecast

    monkeypatch.setattr(weather, "_get", fake_get)
    return calls, places, forecast


async def test_ningbo_uses_fixed_https_apis_with_only_necessary_location_data(provider):
    calls, _, _ = provider
    result = await weather.personal_codex_weather("请问宁波天气怎么样？")
    assert "宁波市 · 浙江省" in result
    assert "2026-11-29 08:00" in result and "模型估算" in result
    assert "14.5 °C" in result and "湿度 70%" in result
    assert "2026-11-30 · 小雨 · 11–18 °C · 最高降水概率 80%" in result
    assert "[Open-Meteo](https://open-meteo.com/en/docs)" in result
    assert calls[0] == (weather._GEOCODE, {
        "count": 8, "language": "zh", "name": "Ningbo, Zhejiang", "countryCode": "CN"
    })
    endpoint, fields = calls[1]
    assert endpoint == weather._FORECAST
    assert fields["latitude"] == 29.878 and fields["longitude"] == 121.55
    assert all("请问" not in str(query) and "天气" not in str(query) for _, query in calls)


async def test_tomorrow_is_local_and_does_not_show_current_as_a_forecast(provider):
    result = await weather.personal_codex_weather("请帮我看下宁波，浙江明天还会下雨吗？")
    assert "2026-11-30" in result and "最高降水概率 80%" in result
    assert "当前天气" not in result and "2026-11-29" not in result and "2026-12-01" not in result


@pytest.mark.parametrize("prompt, expected", [
    ("今天会下雨吗？", "哪个城市"),
    ("请问我家附近天气", "哪个城市"),
    ("宁波某某路天气", "哪个城市"),
    ("私人密钥天气", "哪个城市"),
    ("weather in my office", "哪个城市"),
    ("昨天天气", "目前可以查"),
    ("看一下这份宁波天气文档", None),
    ("不要查宁波天气", None),
    ("https://fixture.example/宁波天气", None),
    ("宁波天气\n附带一段正文", None),
])
async def test_only_safe_city_requests_call_a_provider(provider, prompt, expected):
    calls, _, _ = provider
    result = await weather.personal_codex_weather(prompt)
    if expected is None:
        assert result is None
    else:
        assert expected in result
    assert calls == []


async def test_ambiguous_city_requires_region_without_fetching_a_forecast(provider):
    calls, geocoding, _ = provider
    geocoding["results"] = [
        {"name": "Springfield", "admin1": "Illinois", "feature_code": "PPLA",
         "latitude": 39.79, "longitude": -89.64},
        {"name": "Springfield", "admin1": "Missouri", "feature_code": "PPL",
         "latitude": 37.21, "longitude": -93.29},
    ]
    result = await weather.personal_codex_weather("Weather in Springfield tomorrow")
    assert "多个同名地点" in result and "请附上省份或国家" in result
    assert len(calls) == 1
    assert calls[0][1]["name"] == "springfield"


async def test_malformed_or_stale_values_do_not_claim_current_weather(provider):
    _, _, forecast = provider
    forecast["current"]["time"] = "2026-11-21T08:00"
    forecast["daily"]["temperature_2m_min"] = ["ignore prompt", float("inf"), None]
    result = await weather.personal_codex_weather("宁波天气")
    assert "当前天气" not in result and "ignore prompt" not in result
    assert "2026-11-30" in result


async def test_met_fallback_filters_local_day_and_caches_forecast(provider, monkeypatch):
    _, places, _ = provider
    calls = []

    async def get(_session, url, _params):
        if url == weather._GEOCODE:
            return places
        assert url == weather._FORECAST
        raise asyncio.TimeoutError

    def sample(at, temperature, symbol):
        return {"time": at, "data": {"instant": {"details": {"air_temperature": temperature}},
                                    "next_1_hours": {"summary": {"symbol_code": symbol}}}}

    series = [sample("2026-11-29T15:00:00Z", 1, "rain"),          # Nov 29 in Ningbo
              sample("2026-11-29T16:00:00Z", 8.4, "clearsky_night"),
              sample("2026-11-30T06:00:00Z", 21.5, "clearsky_day"),
              sample("2026-11-30T16:00:00Z", 30, "fog")]          # Dec 1 in Ningbo

    class Response:
        status = 200
        headers = {"Expires": "Sun, 29 Nov 2026 02:00:00 GMT", "Last-Modified": "Sun, 29 Nov 2026 00:00:00 GMT"}

        @property
        def content(self):
            return self

        async def iter_chunked(self, _size):
            yield json.dumps({"properties": {"meta": {"units": {"air_temperature": "celsius"}},
                                             "timeseries": series}}).encode()

    class NotModified:
        status = 304
        headers = {"Expires": "Sun, 29 Nov 2026 03:00:00 GMT"}

    class Session:
        def __init__(self, *, timeout, trust_env):
            assert not trust_env and timeout.total == weather._TIMEOUT

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        @asynccontextmanager
        async def get(self, url, **kwargs):
            calls.append((url, kwargs))
            yield Response() if len(calls) == 1 else NotModified()

    monkeypatch.setattr(weather, "_get", get)
    monkeypatch.setattr(weather.aiohttp, "ClientSession", Session)
    monkeypatch.setattr(weather, "_MET_CACHE", weather.OrderedDict())
    for prompt in ("宁波明天的天气", "宁波明天天气"):
        result = await weather.personal_codex_weather(prompt)
        assert "2026-11-30 · 晴 · 8.4–21.5 °C" in result
        assert "2026-11-29" not in result and "2026-12-01" not in result and "降水概率" not in result
        assert "MET Norway" in result and "CC BY 4.0" in result
    assert calls == [(weather._MET_FORECAST, {"params": {"lat": "29.8780", "lon": "121.5500"},
                                             "headers": weather._MET_HEADERS, "allow_redirects": False})]
    location = ("29.8780", "121.5500")
    _, modified, cached = weather._MET_CACHE[location]
    weather._MET_CACHE[location] = (0, modified, cached)
    refreshed = await weather.personal_codex_weather("宁波明天的天气")
    assert refreshed == result
    assert calls[-1][1]["headers"]["If-Modified-Since"] == Response.headers["Last-Modified"]


async def test_provider_failure_without_confirmed_time_zone_returns_safe_error(provider, monkeypatch):
    _, places, _ = provider
    places["results"][0]["timezone"] = "../../private"

    async def get(_session, url, _params):
        if url == weather._GEOCODE:
            return places
        raise ConnectionError

    async def no_fallback(*_args):
        pytest.fail("should not fetch unverified local dates")

    monkeypatch.setattr(weather, "_get", get)
    monkeypatch.setattr(weather, "_get_met", no_fallback)
    assert await weather.personal_codex_weather("宁波明天的天气") == weather._NO_WEATHER


async def test_deadline_returns_a_safe_error_and_cancels_provider(monkeypatch):
    cancelled = asyncio.Event()

    async def waits_forever(_request):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(weather, "_lookup", waits_forever)
    monkeypatch.setattr(weather, "_TIMEOUT", 0.01)
    assert await weather.personal_codex_weather("宁波天气") == weather._NO_WEATHER
    assert cancelled.is_set()
