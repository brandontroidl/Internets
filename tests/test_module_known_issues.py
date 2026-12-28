"""Regressions for the per-module findings that docs/internals used to list. No network."""

import asyncio
import configparser
import json
import os
import logging
import time
from types import SimpleNamespace

import pytest

import secret_store
from modules import calc, dnd, encode, geocode, lastfm, physcalc, probe, scinews, twitch, youtube
from modules.weather import WeatherModule
from store import Store
from weather_providers import base
from weather_providers._http import HTTPError, NoData


@pytest.mark.parametrize("expr,want", [
    ("1e10", "10000000000"), ("2.5e-3*2", "0.005"), ("6.02E23", "6.02e+23"),
    ("2e", "5.4365637"), ("2pi", "6.2831853"), ("log10(100)", "2"), ("3e*2", "16.309691")])
def test_calc_scientific_notation(expr, want):
    assert calc._calc(expr) == want


def test_physcalc_year_and_zero_resistance():
    assert "4.2 yr" in physcalc._ly("4.2 ly")
    assert physcalc._ohm("R=0 P=36") == "resistance cannot be 0"


def test_b32_never_answers_with_nothing():
    assert "no printable" in encode._b32("AAAAAAAA")


@pytest.mark.parametrize("arg,host,port", [
    ("example.com", "example.com", 443), ("example.com:8443", "example.com", 8443),
    ("2001:db8::1", "2001:db8::1", 443), ("[2001:db8::1]:8443", "2001:db8::1", 8443)])
def test_ssl_target_parsing(monkeypatch, arg, host, port):
    seen = []

    def resolve(h, p):
        seen.append((h, p))
        raise ValueError("stop")
    monkeypatch.setattr(probe, "resolve_public", resolve)
    probe._ssl_cert(arg)
    assert seen == [(host, port)]


def test_dnd_outage_is_not_no_match(monkeypatch):
    def down(*a, **k):
        raise dnd.requests.ConnectionError("x")
    monkeypatch.setattr(dnd.requests, "get", down)
    assert dnd._fetch_sync("fireball", "ua") == "D&D 5e API unavailable"


def test_lastfm_shows_the_profile_without_recent_tracks(monkeypatch):
    def fetch(url, params, **k):
        if params["method"] == "user.getrecenttracks":
            raise OSError
        return {"user": {"name": "al", "playcount": "5", "url": "u"}}
    monkeypatch.setattr(lastfm, "fetch_json", fetch)
    assert "al" in lastfm._lookup_sync("al", "k", "ua")


def test_atom_article_link_wins_over_enclosure():
    raw = (b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title>'
           b'<link rel="enclosure" href="https://e.x/a.mp3"/>'
           b'<link rel="alternate" href="https://e.x/post"/>'
           b'<link rel="self" href="https://e.x/self"/></entry></feed>')
    assert scinews._parse_feed(raw)[0][1] == "https://e.x/post"


def test_twitch_secret_never_reaches_the_url_or_the_log(monkeypatch, caplog):
    api = twitch._TwitchAPI("cid", "TOPSECRET", "ua")
    seen = {}

    def post(url, **kw):
        seen.update(kw)
        raise twitch.requests.HTTPError("400 for url: https://id.twitch.tv/?client_secret=TOPSECRET")
    monkeypatch.setattr(twitch.requests, "post", post)
    with caplog.at_level(logging.DEBUG):
        assert twitch._dispatch_sync(api, "c", "chan") == "lookup failed"
    assert "TOPSECRET" not in caplog.text
    assert "params" not in seen and seen["data"]["client_secret"] == "TOPSECRET"


def test_youtube_hidden_likes(monkeypatch):
    def fetch(url, **k):
        if "search" in url:
            return {"items": [{"id": {"videoId": "x"}, "snippet": {"title": "t"}}]}
        return {"items": [{"id": "x", "snippet": {"title": "t"}, "statistics": {"viewCount": "3"}}]}
    monkeypatch.setattr(youtube, "fetch_json", fetch)
    assert "? likes" in youtube._search_sync("q", "k", "ua")


@pytest.mark.parametrize("arg", ["-n", "-n bob Tokyo"])
def test_weather_rejects_malformed_n(arg):
    mod = object.__new__(WeatherModule)
    mod.bot = SimpleNamespace(cfg={"bot": {"command_prefix": "."}}, loc_get=lambda n: None)
    assert "-n takes one nick" in mod._resolve("al", arg)[1]


# ── geocoding ──────────────────────────────────────────────────────────

@pytest.fixture
def geo():
    geocode._geocode_cache.clear()
    yield lambda q: asyncio.run(geocode.geocode(q, "bot a@b.org"))
    geocode._geocode_cache.clear()


def _ttl_left():
    (ts, _), = geocode._geocode_cache.values()
    return geocode._GEOCODE_CACHE_TTL - (time.time() - ts)


@pytest.mark.parametrize("query", ["Smallville", "90210", "34.1, -117.8"])
def test_an_outage_is_retried_soon_but_no_match_is_kept(monkeypatch, geo, query):
    def down(*a, **k):
        raise OSError("down")
    monkeypatch.setattr(geocode, "_get", down)
    monkeypatch.setattr("modules.base.fetch_json", down)
    geo(query)
    assert _ttl_left() < 61


def test_a_real_miss_is_cached_for_the_day(monkeypatch, geo):
    monkeypatch.setattr(geocode, "_fetch", lambda *a, **k: [])
    assert geo("Nowhereville") is None and _ttl_left() > 80000


def test_geocode_body_is_read_off_the_event_loop(monkeypatch, geo):
    import threading
    where = []

    def fetch(*a, **k):
        where.append(threading.current_thread() is threading.main_thread())
        return []
    monkeypatch.setattr(geocode, "_fetch", fetch)
    geo("Nowhereville")
    assert where and not any(where)


# ── store and secrets ──────────────────────────────────────────────────

def test_renaming_onto_an_opted_out_nick_keeps_the_opt_out(tmp_path):
    s = Store(*(str(tmp_path / f) for f in "abc"))
    try:
        s.user_join("#c", "quiet", "h")
        s.set_opt_out("quiet", True)
        s.user_join("#c", "loud", "h")
        s.user_rename("loud", "quiet", "h")
        assert s.is_opted_out("quiet")
    finally:
        s.stop()


def test_migrate_only_blanks_the_section_it_moved(tmp_path):
    p = tmp_path / "c.ini"
    p.write_text("[apod]\napi_key = a\n[claude]\napi_key = b\n")
    secret_store._scrub_config_ini(p, ["nasa_api_key"])
    cfg = configparser.ConfigParser()
    cfg.read(p)
    assert cfg["apod"]["api_key"] == "" and cfg["claude"]["api_key"] == "b"


def test_migrate_keeps_the_config_when_the_disk_is_full(tmp_path, monkeypatch):
    p = tmp_path / "config.ini"
    before = "[apod]\napi_key = a\n[admin]\npassword_hash = h\n"
    p.write_text(before)
    real = os.fdopen

    class Full:
        def __init__(self, f): self.f = f
        def __enter__(self): return self
        def __exit__(self, *a): self.f.close()
        def write(self, text): raise OSError(28, "No space left on device")

    monkeypatch.setattr(secret_store.os, "fdopen", lambda *a, **k: Full(real(*a, **k)))
    monkeypatch.setattr("pathlib.Path.write_text", lambda self, *a, **k: self.open("w").close())
    with pytest.raises(OSError):
        secret_store._scrub_config_ini(p, ["nasa_api_key"])
    assert p.read_text() == before
    assert [f.name for f in tmp_path.iterdir()] == ["config.ini"]


def test_secret_name_and_section_edge_cases(monkeypatch):
    with pytest.raises(ValueError):
        secret_store.set_value("x]\n[bot", "v")
    assert secret_store._find_secrets_section(["[secrets] ; mine\n", "a = 1\n"])[0] == 1
    monkeypatch.setenv(secret_store.ENV_PREFIX + "OMDB_KEY", "changeme")
    assert secret_store.list_stored().get("omdb_key") != "env"


# ── weather details ────────────────────────────────────────────────────

def _run(monkeypatch, module, payload, *args):
    async def get(url, **kw):
        return payload
    monkeypatch.setattr(module, "get_json", get)
    return asyncio.run(module.fetch(*args))


def test_zero_humidity_does_not_lose_the_reading():
    r = base.WeatherResult("a", 40.0, "", "x", humidity=0).derive_missing()
    assert r.dewpoint_c is not None


@pytest.mark.parametrize("name,payload,status,limited", [
    ("waqi", {"status": "error", "data": "Invalid key"}, 401, False),
    ("waqi", {"status": "error", "data": "Over quota"}, None, True),
    ("iqair", {"status": "fail", "data": {"message": "incorrect_api_key"}}, 401, False),
    ("iqair", {"status": "fail", "data": {"message": "call_limit_reached"}}, None, True)])
def test_a_bad_key_is_a_failure_not_a_gap(monkeypatch, name, payload, status, limited):
    import importlib
    mod = importlib.import_module(f"weather_providers.{name}.air_quality")
    with pytest.raises(HTTPError) as e:
        _run(monkeypatch, mod, payload, "k", 1, 2, "x")
    assert not isinstance(e.value, NoData)
    assert (e.value.status, e.value.is_rate_limit) == (status, limited)


def test_freezing_highs_and_zero_visibility_are_values(monkeypatch):
    from weather_providers.weatherbit import forecast
    from weather_providers.worldweatheronline import current
    r = _run(monkeypatch, forecast, {"data": [{"high_temp": 0.0, "max_temp": 9}]}, "k", 1, 2, "x")
    assert r.forecast[0].high_c == 0.0
    r = _run(monkeypatch, current, {"data": {"current_condition": [{"visibility": "0"}]}}, "k", 1, 2, "x")
    assert r.visibility_m == 0


def test_owm_alert_times_and_watch_level(monkeypatch):
    from weather_providers.openweathermap import alerts
    a, = _run(monkeypatch, alerts, {"alerts": [
        {"event": "Severe Thunderstorm Watch", "start": 0, "end": 60}]}, "k", 1, 2, "x").alerts
    assert (a.start, a.severity) == ("1970-01-01T00:00:00Z", "moderate")


def test_apple_token_only_goes_to_apple(monkeypatch):
    from weather_providers.weatherkit import alerts
    urls = []

    async def get(url, **kw):
        urls.append(url)
        return {"text": "body"}
    monkeypatch.setattr(alerts, "get_json", get)
    for u in ("https://evil.example/x", "http://weatherkit.apple.com/x",
              "https://weatherkit.apple.com.evil.example/", "https://weatherkit.apple.com/ok"):
        asyncio.run(alerts._fetch_detail(u, {"Authorization": "t"}))
    assert urls == ["https://weatherkit.apple.com/ok"]


def test_github_names_cannot_climb_the_path(monkeypatch):
    from modules import ghinfo
    monkeypatch.setattr(ghinfo, "fetch_json", lambda *a, **k: pytest.fail("fetched"))
    for bad in ("../x", "x/..", "a b/c", "a/b?c"):
        assert ghinfo._fetch_sync(bad, "ua").startswith("usage")


def test_kp_uses_the_newest_row_and_aurora_wraps_the_grid():
    from weather_providers.swpc.space_weather import _aurora_pct, _latest_kp
    rows = [{"time_tag": "2026-12-27T02:00:00", "kp_index": 6},
            {"time_tag": "2026-12-27T01:00:00", "kp_index": 1}]
    assert _latest_kp(rows) == 6.0
    assert _latest_kp([{"kp_index": 1}, {"kp_index": 2}]) == 2.0
    # 359.6 E rounds to 0; the nearest cell in this sparse grid is 358.
    assert _aurora_pct({"coordinates": [[5, 60, 1], [358, 60, 9]]}, 60, 0) == 9.0


def test_wwo_hours_start_from_now(monkeypatch):
    from weather_providers.worldweatheronline import hourly
    day = {"date": "2026-12-27", "hourly": [{"time": str(h * 100), "tempC": str(h)} for h in range(24)]}

    async def fake(*a, **k):
        return {"data": {"time_zone": [{"localtime": "2026-12-27 14:05"}], "weather": [day]}}
    monkeypatch.setattr(hourly, "get_json", fake)
    r = asyncio.run(hourly.fetch("k", 0, 0, "x", hours=3))
    assert [h.time for h in r.hours] == ["2 PM", "3 PM", "4 PM"]


def test_gdacs_colours_rank_with_other_alerts(monkeypatch):
    from weather_providers.gdacs import alerts

    async def fake(*a, **k):
        return {"features": [{"geometry": {"coordinates": [0, 0]}, "properties": {
            "eventtype": "TC", "alertlevel": "Red", "description": "plain",
            "htmldescription": "<b>x</b>"}}]}
    monkeypatch.setattr(alerts, "get_json", fake)
    a = asyncio.run(alerts.fetch(0, 0, "x")).alerts[0]
    assert (a.severity, a.description) == ("extreme", "plain")


def test_a_silent_client_does_not_block_metrics():
    import socket
    import urllib.request
    from metrics import MetricsRegistry
    r = MetricsRegistry()
    r.enable()
    r.expose("127.0.0.1", 0)
    try:
        port = r._server.server_address[1]
        with socket.create_connection(("127.0.0.1", port)):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=3) as f:
                assert f.status == 200
    finally:
        r.shutdown()


@pytest.mark.parametrize("given,sent", [
    ("", geocode.DEFAULT_UA), ("  ", geocode.DEFAULT_UA), ("mybot", "mybot")])
def test_geocode_needs_no_contact(monkeypatch, given, sent):
    seen = []

    def get(url, **kw):
        seen.append(kw["headers"]["User-Agent"])
        raise geocode.requests.ConnectionError("offline")
    monkeypatch.setattr(geocode.requests, "get", get)
    geocode._geocode_cache.clear()
    asyncio.run(geocode.geocode("nowhere at all", given))
    geocode._geocode_cache.clear()
    assert set(seen) == {sent}


def test_default_name_is_the_same_everywhere():
    from weather_providers.nws._scope import HEADERS
    assert HEADERS["User-Agent"] == geocode.DEFAULT_UA


@pytest.fixture
def user_store(tmp_path):
    made = []

    def make():
        s = Store(str(tmp_path / "l.json"), str(tmp_path / "c.json"), str(tmp_path / "u.json"))
        made.append(s)
        return s
    yield make
    for s in made:
        s.stop()


def test_a_nick_change_keeps_the_opt_out_on_both_names(user_store):
    s = user_store()
    s.user_join("#a", "alice", "a@h")
    s.user_join("#b", "alice", "a@h")
    s.set_opt_out("alice", True)
    s.user_rename("alice", "alice_away", "a@h")
    assert s.is_opted_out("alice") and s.is_opted_out("alice_away")
    s.user_rename("alice_away", "alice", "a@h")          # and back again
    assert s.is_opted_out("alice") and s.is_opted_out("alice_away")
    s.flush()
    again = user_store()                                  # after a restart
    assert again.is_opted_out("alice") and again.is_opted_out("alice_away")
    # The old name keeps the choice and nothing else about the person.
    assert all("alice_away" not in members for members in again._users.values())


def test_opt_out_survives_a_rename_when_the_bot_never_saw_the_nick(user_store):
    s = user_store()
    s.set_opt_out("ghost", True)
    s.user_rename("ghost", "ghost2", "g@h")
    assert s.is_opted_out("ghost") and s.is_opted_out("ghost2")


def test_a_rename_without_an_opt_out_leaves_nothing_behind(user_store):
    s = user_store()
    s.user_join("#a", "bob", "b@h")
    s.user_rename("bob", "bob2", "b@h")
    s.user_rename("bob2", "bob2", "b@h")                  # an account event
    assert "*" not in s._users and set(s._users["#a"]) == {"bob2"}
    assert not s.is_opted_out("bob") and not s.is_opted_out("bob2")


def test_optin_after_a_rename_applies_to_the_name_it_is_used_on(user_store):
    s = user_store()
    s.set_opt_out("alice", True)
    s.user_rename("alice", "al", "a@h")
    s.set_opt_out("al", False)
    assert not s.is_opted_out("al") and s.is_opted_out("alice")


def _with_rows(tmp_path, rows):
    (tmp_path / "u.json").write_text(json.dumps(rows))


def test_opt_outs_saved_by_older_versions_are_kept(tmp_path, user_store):
    row = {"nick": "x", "hostmask": "h", "first_seen": "2026-01-01T00:00:00+00:00",
           "last_seen": "2026-12-01T00:00:00+00:00"}
    _with_rows(tmp_path, {"#a": {"alice": {**row, "opted_out": True},
                                 "bob": {**row, "opted_out": False}},
                          "*": {"ghost": {**row, "opted_out": True}}})
    s = user_store()
    s.flush()
    for s in (s, user_store()):
        assert [n for n in ("alice", "bob", "ghost") if s.is_opted_out(n)] == ["alice", "ghost"]
        assert set(s._users) == {"#a"}
    assert "opted_out" not in (tmp_path / "u.json").read_text()


def test_a_flood_of_nicks_cannot_lose_the_file(user_store, monkeypatch):
    s = user_store()
    monkeypatch.setattr(Store, "_MAX_USER_ROWS", 50)
    s.set_opt_out("alice", True)
    for i in range(500):
        s.user_join("#a", f"n{i:03}", "u" * 60 + "@h")
        s._users["#a"][f"n{i:03}"]["last_seen"] = f"2099-01-01T00:00:{i / 10:06.3f}+00:00"
    assert s.flush()
    again = user_store()
    assert sorted(again._users["#a"]) == [f"n{i}" for i in range(450, 500)]
    assert again.is_opted_out("alice")


def test_the_largest_allowed_files_can_be_read_back(user_store):
    s = user_store()
    worst = {"nick": "n" * 64, "hostmask": "h" * 128, "first_seen": "x" * 32, "last_seen": "x" * 32}
    s._users = {"#" + "c" * 63: {f"{i:064}": worst for i in range(Store._MAX_USER_ROWS)}}
    s._owners = {f"{i:030}": {"account": "a" * 30, "host": "h" * 75}
                 for i in range(Store._MAX_IDENTITIES)}
    s._opted = {f"{i:030}" for i in range(Store._MAX_IDENTITIES)}
    for path, data in ((s._uf, s._users), (s._if, {"owners": s._owners, "opted_out": sorted(s._opted)})):
        assert s._write(path, data)
        assert Store._read(path, {}) == data


def test_a_file_too_big_to_read_back_is_not_written(tmp_path, monkeypatch):
    path = str(tmp_path / "x.json")
    assert Store._write(path, {"a": 1})
    monkeypatch.setattr(Store, "_MAX_FILE_SIZE", 500)
    assert not Store._write(path, {"a": "x" * 500})
    assert Store._read(path, {}) == {"a": 1}


def test_location_stays_hidden_after_a_nick_change(user_store):
    s = user_store()
    s.user_join("#a", "alice", "a@h")
    s.set_opt_out("alice", True)
    s.user_rename("alice", "alice_away", "a@h")
    mod = WeatherModule.__new__(WeatherModule)
    mod.bot = SimpleNamespace(_store=s, loc_get=lambda n: "90210", cfg={"bot": {"command_prefix": "."}})
    assert mod._resolve("mallory", "-n alice") == (None, "alice has opted out of location sharing.")
