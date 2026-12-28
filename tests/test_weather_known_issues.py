"""Regressions for weather defects that docs/known-issues.md used to list. No network."""

import asyncio
import time
from datetime import datetime, timedelta, timezone

import pytest

from weather_providers import _DEFAULT_QUOTA_LIMITS, base
from weather_providers._dispatch import CAPABILITY_METHODS, DEFAULT_RELIABILITY, Dispatcher
from weather_providers._http import HTTPError, NoData

UTC = timezone.utc


def run(coro):
    return asyncio.run(coro)


def stub(monkeypatch, module, payload):
    async def get(url, **kw):
        get.calls.append((url, kw))
        out = payload(url, kw) if callable(payload) else payload
        if isinstance(out, Exception):
            raise out
        return out
    get.calls = []
    monkeypatch.setattr(module, "get_json", get)
    return get


class P:
    """One provider whose every method returns or raises *out*."""

    def __init__(self, cap, out):
        async def call(*a, **k):
            if isinstance(out, Exception):
                raise out
            return out
        setattr(self, CAPABILITY_METHODS[cap], call)


def chain(cap, *outs):
    ids = sorted(DEFAULT_RELIABILITY[cap], key=DEFAULT_RELIABILITY[cap].get)
    d = Dispatcher()
    for pid, out in zip(ids, outs):
        rp = P(cap, out)
        d.register(rp, pid)
        d._providers[pid].health = type(d._providers[pid].health)(pid)   # isolate
    return d, run(d.dispatch(cap, 1.0, 2.0, "x")), ids


FULL = {
    "air_quality": (base.AirQualityResult, {"aqi": 40}),
    "astronomy": (base.AstronomyResult, {"sunrise": "6", "moon_phase": "Full"}),
    "historical": (base.HistoricalResult, {"high_c": 0.0}),
    "marine": (base.MarineResult, {"wave_height_m": 0.0}),
    "nowcast": (base.NowcastResult, {"summary": "dry"}),
    "uv": (base.UVResult, {"uv_index": 0.0}),
    "pollen": (base.PollenResult, {"overall_index": 0.0}),
    "tides": (base.TideResult, {"next_low_time": "3"}),
}


@pytest.mark.parametrize("cap", FULL)
def test_an_empty_answer_falls_through_and_zero_is_not_empty(cap):
    cls, data = FULL[cap]
    good = cls("good", "x", **data)
    _, got, _ = chain(cap, cls("empty", "x"), good)
    assert got is good


def test_every_result_type_is_covered():
    # A new result type must decide what "empty" means for it.
    exempt = {"AlertsResult", "WildfireResult"}   # an empty one is an answer
    for name in dir(base):
        if name.endswith("Result") and name not in exempt:
            assert hasattr(getattr(base, name), "is_empty"), name


def test_partial_answers_are_a_last_resort():
    no_index = base.AirQualityResult("a", "x", pm10=5.0)
    full = base.AirQualityResult("b", "x", aqi=9)
    assert chain("air_quality", no_index, full)[1] is full
    assert chain("air_quality", no_index, None)[1] is no_index
    none_near = base.WildfireResult("a", "x")
    assert chain("wildfire", none_near, base.WildfireResult("b", "x", fire_count=2))[1].fire_count == 2
    assert chain("wildfire", none_near, HTTPError("down"))[1] is none_near


def test_no_active_alerts_is_an_answer():
    quiet = base.AlertsResult("a", "x")
    assert chain("alerts", quiet, base.AlertsResult("b", "x"))[1] is quiet


def test_no_data_is_not_a_failure():
    good = base.UVResult("b", "x", uv_index=1.0)
    d, got, ids = chain("uv", NoData("not here"), good)
    assert got is good and d._providers[ids[0]].health.total_failures == 0


def test_ranked_providers_implement_the_capability():
    import importlib
    for cap, ranks in DEFAULT_RELIABILITY.items():
        for pid in ranks:
            pkg = importlib.import_module(f"weather_providers.{pid}")
            classes = [c for n, c in vars(pkg).items()
                       if n.lower().endswith("provider") and isinstance(c, type)
                       and c.__module__ == pkg.__name__]
            assert any(hasattr(c, CAPABILITY_METHODS[cap]) for c in classes), (cap, pid)


def test_free_tier_quotas_are_per_day():
    for pid in ("weatherapi", "pirateweather", "weatherstack"):   # published per month
        assert _DEFAULT_QUOTA_LIMITS[pid] <= 1_000_000 / 30


def test_paid_only_tomorrowio_alerts_do_not_hide_others(monkeypatch):
    from weather_providers.tomorrowio import alerts
    stub(monkeypatch, alerts, HTTPError("no", status=403))
    assert run(alerts.fetch("k", 1, 2, "x")) is None


# ── local time ─────────────────────────────────────────────────────────

def test_clock_label_uses_the_place_or_says_utc():
    noon = datetime(2026, 6, 1, 12, tzinfo=UTC)
    assert base.clock_label(noon, -7 * 3600) == "5 AM"
    assert base.clock_label("2026-06-01T12:00:00Z") == "12 PM UTC"
    assert base.clock_label(noon.timestamp(), 0) == "12 PM"


def test_bot_host_timezone_does_not_leak_into_labels(monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("needs tzset")
    from weather_providers.pirateweather import hourly
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        async def get(url, key, **kw):
            return {"offset": -7, "hourly": {"data": [{"time": 1780315200}]}}
        monkeypatch.setattr(hourly, "safe_get_json", get)
        assert run(hourly.fetch("k", 1, 2, "x")).hours[0].time == "5 AM"
    finally:
        monkeypatch.undo()
        time.tzset()


def test_openweathermap_days_break_at_local_midnight(monkeypatch):
    from weather_providers.openweathermap import forecast
    stub(monkeypatch, forecast, {"city": {"timezone": -25200}, "list": [
        {"dt_txt": "2026-06-02 03:00:00", "main": {"temp": 30}},    # still June 1 there
        {"dt_txt": "2026-06-02 09:00:00", "main": {"temp": 10}}]})
    fc = run(forecast.fetch("k", 34, -118, "x")).forecast
    assert [d.high_c for d in fc] == [30, 10]


def test_uv_peak_uses_the_local_day(monkeypatch):
    from weather_providers.currentuvindex import uv
    stub(monkeypatch, uv, {"ok": True, "now": {"time": "2026-06-22T18:00:00Z", "uvi": 9},
                           "forecast": [{"time": "2026-06-23T01:00:00Z", "uvi": 11},
                                        {"time": "2026-06-23T20:00:00Z", "uvi": 13}]})
    # 01:00Z on the 23rd is still the afternoon of the 22nd in California.
    assert run(uv.fetch(34, -118, "x")).uv_max == 11


# ── tides ──────────────────────────────────────────────────────────────

def test_noaa_tides_are_the_next_ones_in_station_time(monkeypatch):
    from weather_providers.noaa_coops import tides
    now = datetime.now(UTC)

    def t(h):
        return (now + timedelta(hours=h)).strftime("%Y-%m-%d %H:%M")

    def payload(url, kw):
        if "stations" in url:
            return {"stations": [{"id": "1", "name": "Pier", "lat": 21.3, "lng": -157.8,
                                  "state": "HI", "timezonecorr": -10}]}
        if kw["params"]["product"] == "water_temperature":
            return {}
        return {"predictions": [
            {"t": t(-3), "type": "H", "v": "9"}, {"t": t(2), "type": "L", "v": "0.1"},
            {"t": t(8), "type": "H", "v": "0.7"}]}
    stub(monkeypatch, tides, payload)
    r = run(tides.fetch(21.3, -157.8, "Honolulu"))
    assert (r.next_high_m, r.next_low_m) == (0.7, 0.1)
    assert r.next_low_time == t(2 - 10)


@pytest.mark.parametrize("when,dst", [
    ((2026, 3, 7), False), ((2026, 3, 9), True), ((2026, 10, 31), True), ((2026, 11, 2), False)])
def test_us_daylight_time(when, dst):
    from weather_providers.noaa_coops.tides import _us_dst
    assert _us_dst(datetime(*when, 12, tzinfo=UTC)) is dst


# ── air quality ────────────────────────────────────────────────────────

def test_purpleair_uses_the_reading_the_correction_is_for(monkeypatch):
    from weather_providers.purpleair import air_quality as aq
    cols = ["latitude", "longitude", "pm2.5_cf_1", "humidity", "confidence"]
    get = stub(monkeypatch, aq, {"fields": cols, "data": [
        [34.0, -118.0, 500.0, 50, 10],     # nearest, but its channels disagree
        [34.05, -118.0, 8.0, 50, 100]]})
    r = run(aq.fetch("k", 34.0, -118.0, "x"))
    assert r.pm25 == pytest.approx(5.6, abs=0.05)
    assert "pm2.5_cf_1" in get.calls[0][1]["params"]["fields"].split(",")


@pytest.mark.parametrize("field,value,unit,want", [
    ("o3", 0.05, "ppm", 98.2), ("no2", 20, "ppb", 37.6), ("co", 1.2, "mg/m³", 1200),
    ("pm25", 7.0, "µg/m³", 7.0), ("pm25", 7.0, "", 7.0), ("o3", 1, "furlongs", None)])
def test_openaq_units(field, value, unit, want):
    from weather_providers.openaq.air_quality import _to_ugm3
    got = _to_ugm3(field, value, unit)
    assert got is None if want is None else got == pytest.approx(want, abs=0.1)


# ── the rest ───────────────────────────────────────────────────────────

def test_nifc_says_nothing_about_other_countries(monkeypatch):
    from weather_providers.nifc import wildfire
    stub(monkeypatch, wildfire, {"features": []})
    with pytest.raises(NoData):
        run(wildfire.fetch(38.4, -0.9, "Spain"))
    assert run(wildfire.fetch(34.1, -117.8, "San Dimas")).fire_count == 0


def test_pollen_zip_lookup_is_cached(monkeypatch):
    from weather_providers.pollendotcom import pollen
    pollen._zips.clear()

    def payload(url, kw):
        if "nominatim" in url:
            return {"address": {"country_code": "us", "postcode": "91773"}}
        return {"Location": {"periods": [{"Type": "Today", "Index": 3}]}}
    get = stub(monkeypatch, pollen, payload)
    for _ in range(3):
        assert run(pollen.fetch("ua a@b.org", 34.1, -117.8, "x")).overall_index == 3
    assert sum("nominatim" in u for u, _ in get.calls) == 1


def test_provider_calls_are_counted_by_outcome():
    from metrics import registry
    chain("uv", NoData("x"), base.UVResult("b", "x", uv_index=1.0))
    text = registry.render()
    assert 'internets_provider_calls_total{outcome="empty",provider="openmeteo"}' in text
    assert 'internets_provider_calls_total{outcome="ok",provider="currentuvindex"}' in text
