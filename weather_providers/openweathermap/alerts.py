"""OpenWeatherMap - alerts (requires OneCall 3.0 API)."""
from __future__ import annotations
from datetime import datetime, timezone
from .._http import get_json
from ..base import AlertsResult, AlertEntry
_B = "https://api.openweathermap.org/data/3.0"

# OWM doesn't expose a structured severity on the OneCall alert payload -
# the only signal is the ``tags`` array (e.g. ["Extreme temperature value"])
# and the event name itself. Map common keywords to our severity vocab.
_SEVERITY_KEYWORDS = (
    ("extreme",   ("extreme",)),
    ("severe",    ("severe", "warning", "tornado", "hurricane", "tsunami",
                   "blizzard", "ice storm")),
    ("moderate",  ("moderate", "watch", "storm", "thunderstorm", "flood",
                   "high wind")),
    ("minor",     ("minor", "advisory", "statement", "outlook")),
)


def _classify(event: str, tags) -> str:
    # fix: previously hard-coded "moderate" for every OWM alert,
    # ignoring the real semantics on the payload. Best-effort: classify
    # via the tags array plus the event-name keywords.
    haystack = (event or "").lower()
    # "Severe Thunderstorm Watch" is a watch: the last word is the official level.
    level = {"watch": "moderate", "advisory": "minor", "statement": "minor",
             "outlook": "minor"}.get(haystack.split()[-1] if haystack.split() else "")
    if level:
        return level
    if isinstance(tags, list):
        haystack = " ".join([haystack] + [str(t).lower() for t in tags])
    for sev, kws in _SEVERITY_KEYWORDS:
        if any(kw in haystack for kw in kws):
            return sev
    return "unknown"


def _iso(epoch) -> str:
    """OWM sends Unix seconds; every other provider sends ISO 8601."""
    try:
        return datetime.fromtimestamp(float(epoch), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


async def fetch(key, lat, lon, location):
    data = await get_json(f"{_B}/onecall", params={"lat": lat, "lon": lon, "appid": key, "exclude": "minutely,hourly,daily"})
    alerts = []
    for a in data.get("alerts",[]):
        alerts.append(AlertEntry(
            event=a.get("event","Unknown"),
            severity=_classify(a.get("event", ""), a.get("tags")),
            headline=a.get("sender_name",""),
            start=_iso(a.get("start")),
            end=_iso(a.get("end")),
            description=(a.get("description") or "")[:300],
        ))
    return AlertsResult(source="OpenWeatherMap", location=location, alerts=alerts)
