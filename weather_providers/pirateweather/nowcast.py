"""Pirate Weather - minutely precipitation nowcast (next 60 min)."""
from __future__ import annotations
from ..base import NowcastResult, NowcastEntry, clock_label
# fix: key embedded in URL path leaks into HTTPError messages - use
# safe_get_json wrapper which redacts the key before re-raising.
from ._codes import safe_get_json

_BASE = "https://api.pirateweather.net/forecast"

def _intensity(mm: float | None) -> str:
    if mm is None or mm < 0.1: return "none"
    if mm < 2.5: return "light"
    if mm < 7.6: return "moderate"
    return "heavy"

async def fetch(key: str, lat: float, lon: float, location: str) -> NowcastResult:
    data = await safe_get_json(f"{_BASE}/{key}/{lat},{lon}", key,
                          params={"units": "si", "exclude": "hourly,daily,alerts"})
    minutely = data.get("minutely", {})
    summary = minutely.get("summary", "")
    # Hours east of UTC at the queried place.
    off = data.get("offset")
    offset = off * 3600 if isinstance(off, (int, float)) else None
    entries = []
    for m in minutely.get("data", []):
        try: tm = clock_label(m.get("time", 0), offset, "%I:%M %p")
        except Exception: tm = "?"
        mm = m.get("precipIntensity")
        entries.append(NowcastEntry(
            time=tm, precip_mm=mm,
            precip_type=m.get("precipType", "none") if mm and mm > 0 else "none",
            intensity=_intensity(mm),
        ))
    return NowcastResult(
        source="Pirate Weather", location=location,
        summary=summary, entries=entries,
    )
