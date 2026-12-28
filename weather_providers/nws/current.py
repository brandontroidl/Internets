"""NWS Weather.gov - current conditions from nearest observation station.

https://api.weather.gov/
Free, no API key.  US locations only.  Requires User-Agent header.
"""
from __future__ import annotations
from ._scope import HEADERS as _HEADERS, OutOfCoverage, nws_json as get_json
from ..base import WeatherResult, ms_to_kph
from ._codes import deg_to_card


async def _get_station(lat: float, lon: float) -> str:
    """Get the nearest observation station URL from the NWS points API."""
    data = await get_json(f"https://api.weather.gov/points/{lat:.4f},{lon:.4f}", headers=_HEADERS)
    obs_url = data.get("properties", {}).get("observationStations")
    if not obs_url:
        raise OutOfCoverage("NWS: no observation stations for this location")
    stations = await get_json(obs_url, headers=_HEADERS)
    features = stations.get("features", [])
    if not features:
        raise OutOfCoverage("NWS: empty station list")
    return features[0].get("id", "")

async def fetch(lat: float, lon: float, location: str) -> WeatherResult:
    station_url = await _get_station(lat, lon)
    data = await get_json(f"{station_url}/observations/latest", headers=_HEADERS)
    p = data.get("properties", {})
    def _val(key):
        v = p.get(key, {})
        return v.get("value") if isinstance(v, dict) else v
    temp = _val("temperature")
    wind_speed = _val("windSpeed")
    unit = str((p.get("windSpeed") or {}).get("unitCode") or "") if isinstance(p.get("windSpeed"), dict) else ""
    if unit.endswith("m_s-1"):   # normally km_h-1
        wind_speed = ms_to_kph(wind_speed)
    pressure = _val("barometricPressure")
    # Apparent temperature from THIS observation, never borrowed from another
    # provider - feels-like is derived from the temperature beside it, so a
    # value computed against a different reading contradicts the line it sits
    # on.  NWS populates exactly one of these at a time and nulls both in mild
    # conditions, which is precisely when the formatter hides feels-like
    # anyway (it needs a 2-degree difference to show).
    feels_like = _val("heatIndex")
    if feels_like is None:
        feels_like = _val("windChill")
    return WeatherResult(
        source="NWS", temperature=temp,
        description=(p.get("textDescription") or ""),
        location=location,
        feels_like_c=feels_like,
        humidity=_val("relativeHumidity"),
        wind_kph=wind_speed,
        wind_dir=deg_to_card(_val("windDirection")),
        pressure_mb=pressure / 100 if pressure is not None else None,
        visibility_m=_val("visibility"),
        dewpoint_c=_val("dewpoint"),
    )
