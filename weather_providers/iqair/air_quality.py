"""IQAir (AirVisual) - air quality (US AQI from nearest city station)."""
from __future__ import annotations
from .._http import get_json, HTTPError, NoData
from ..base import AirQualityResult, aqi_category, to_int

_BASE = "https://api.airvisual.com/v2/nearest_city"


async def fetch(key, lat, lon, location):
    data = await get_json(_BASE, params={
        "lat": lat,
        "lon": lon,
        "key": key,
    })
    # Envelope: {"status": "success", "data": {...}}; on failure data.message
    # says why, and a bad key must not look like a place without a station.
    if isinstance(data, dict) and data.get("status") != "success":
        why = str((data.get("data") or {}).get("message") or "").lower() \
            if isinstance(data.get("data"), dict) else ""
        if "key" in why:
            raise HTTPError("IQAir: API key rejected", status=401, provider_hint="iqair")
        if "limit" in why:
            raise HTTPError("IQAir: call limit reached", provider_hint="iqair",
                            is_rate_limit=True)
    if not isinstance(data, dict) or data.get("status") != "success":
        raise NoData("IQAir: no AQI coverage for this location",
                        status=None, provider_hint="iqair")
    payload = data.get("data") or {}
    pollution = ((payload.get("current") or {}).get("pollution")) or {}
    aqi = to_int(pollution.get("aqius"))
    if aqi is None:
        raise NoData("IQAir: no AQI value in response",
                        status=None, provider_hint="iqair")
    # The free nearest_city payload reports only the US AQI and the dominant
    # pollutant code (mainus, e.g. "p2"); no raw concentrations are included,
    # so pm25/pm10/etc. stay None.
    return AirQualityResult(source="IQAir", location=location,
                            aqi=aqi, category=aqi_category(aqi))
