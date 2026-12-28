"""Tomorrow.io - weather events/alerts.

NOTE: the ``/v4/events`` endpoint is paid-tier only.  Free-tier keys
get 401/403 back.  That becomes ``None`` (no data), never an empty
``AlertsResult``: empty means "no active alerts", which would hide real
alerts from the providers further down the chain.  Other errors propagate
so dispatcher health tracking sees them.
"""
from __future__ import annotations
import logging
from .._http import get_json, HTTPError
from ..base import AlertsResult, AlertEntry

log = logging.getLogger("internets.weather.tomorrowio")
_B = "https://api.tomorrow.io/v4"

async def fetch(key, lat, lon, location):
    try:
        data = await get_json(f"{_B}/events", params={"apikey": key, "location": f"{lat},{lon}"})
    except HTTPError as e:
        if e.status in (401, 403):
            log.debug("Tomorrow.io alerts unavailable on this plan (%s)", e.status)
            return None
        raise
    alerts = []
    for ev in data.get("data",{}).get("events",[]):
        alerts.append(AlertEntry(event=ev.get("eventType",ev.get("title","Unknown")), severity=(ev.get("severity") or "unknown").lower(), headline=ev.get("title",""), start=ev.get("startTime",""), end=ev.get("endTime",""), description=(ev.get("description") or "")[:300]))
    return AlertsResult(source="Tomorrow.io", location=location, alerts=alerts)
