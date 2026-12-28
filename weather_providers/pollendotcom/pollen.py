"""Pollen.com (IQVIA) - US allergy forecast (unofficial public API).

lat/lon is reverse-geocoded to a US ZIP via Nominatim, then the current
allergy index (0-12) + dominant allergens are read for that ZIP.  Returns
``None`` for non-US locations (so the dispatcher falls through to another
pollen provider) rather than raising - a coverage gap is not an error.
"""
from __future__ import annotations

from collections import OrderedDict

from .._http import get_json
from ..base import PollenResult, pollen_cat_12

_REV = "https://nominatim.openstreetmap.org/reverse"
_API = "https://www.pollen.com/api/forecast/current/pollen/"


# Nominatim's usage policy requires caching.  A point's ZIP does not change, so
# entries do not expire; None records "not a US ZIP".
_zips: "OrderedDict[tuple[float, float], str | None]" = OrderedDict()
_ZIPS_MAX = 1000


async def _us_zip(ua, lat, lon) -> str | None:
    key = (round(float(lat), 3), round(float(lon), 3))
    if key in _zips:
        _zips.move_to_end(key)
        return _zips[key]
    zip5 = await _reverse_zip(ua, lat, lon)
    _zips[key] = zip5
    while len(_zips) > _ZIPS_MAX:
        _zips.popitem(last=False)
    return zip5


async def _reverse_zip(ua, lat, lon) -> str | None:
    # 1. lat/lon → US ZIP (Pollen.com is keyed on ZIP and US-only).
    # zoom=18 (Nominatim's reverse default) - a postcode is only present at
    # street/building granularity.  zoom=10 (city) omitted it for most US
    # locations, so Pollen.com silently returned None and the command fell
    # through to the Europe-only CAMS provider; only a place whose OSM node
    # carries a ZIP at city zoom (e.g. San Dimas) worked.
    rev = await get_json(_REV, params={
        "format": "jsonv2", "lat": lat, "lon": lon,
        "zoom": "18", "addressdetails": "1",
    }, headers={"User-Agent": ua})
    addr = rev.get("address", {}) if isinstance(rev, dict) else {}
    if (addr.get("country_code") or "").lower() != "us":
        return None  # US-only - let the dispatcher try the next provider
    zip5 = (addr.get("postcode") or "").split("-")[0].strip()
    return zip5 if len(zip5) == 5 and zip5.isdigit() else None


async def fetch(user_agent, lat, lon, location):
    ua = user_agent
    zip5 = await _us_zip(ua, lat, lon)
    if zip5 is None:
        return None

    # 2. Current allergy index for that ZIP.
    data = await get_json(_API + zip5, headers={
        "User-Agent": ua,
        "Referer": f"https://www.pollen.com/forecast/current/pollen/{zip5}",
        "Accept": "application/json, text/plain, */*",
    })
    loc = data.get("Location", {}) if isinstance(data, dict) else {}
    periods = loc.get("periods") or []
    today = None
    for p in periods:
        if isinstance(p, dict) and (p.get("Type") or "").lower() == "today":
            today = p
            break
    if today is None:
        return None

    idx = today.get("Index")
    try:
        idx = float(idx) if idx is not None else None
    except (TypeError, ValueError):
        idx = None
    triggers = tuple(
        (t.get("Name") or "").strip()
        for t in (today.get("Triggers") or [])
        if isinstance(t, dict) and (t.get("Name") or "").strip()
    )[:4]

    return PollenResult(
        source="Pollen.com",
        location=location,
        overall_index=idx,
        category=pollen_cat_12(idx),
        triggers=triggers,
    )
