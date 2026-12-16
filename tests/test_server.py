import json

import httpx
import pytest
from mcp import Client

from kalshieye_mcp import server

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def api(monkeypatch):
    """Answer API calls from a dict of path -> JSON, and record the requests.

    Like the real API: every call needs a valid key (401 otherwise), and an unknown path is a 404.
    """
    routes: dict[str, object] = {}
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path.removeprefix("/api/v1")
        if request.headers.get("Authorization") != "Bearer clab_good":
            return httpx.Response(401, json={"detail": "invalid api key"})
        if path not in routes:
            return httpx.Response(404, json={"detail": "not found"})
        return httpx.Response(200, json=routes[path])

    monkeypatch.setattr(server, "TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setenv("KALSHIEYE_API_KEY", "clab_good")
    return routes, seen


def _result(res):
    return json.loads(res.content[0].text)


async def test_lists_every_tool():
    async with Client(server.server) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert names == {
        "search", "get_series", "list_markets", "list_events", "get_market", "market_price_history",
        "list_datasets", "dataset_series", "recording_status", "list_files", "download_links",
        "estimate", "my_plan", "csv_link", "event_bundle", "market_replay", "coverage_days", "get_event",
        "series_results",
    }


async def test_instructions_name_every_source():
    for name in ("Kalshi", "Polymarket", "Limitless", "Coinbase", "Kraken", "CF Benchmarks", "Chainlink"):
        assert name in server.INSTRUCTIONS


async def test_search_trims_fields_and_converts_times(api):
    routes, seen = api
    routes["/search"] = {
        "categories": [{"id": "Crypto"}],
        "series": [{"id": "KXBTC15M", "label": "Bitcoin price up down", "next_close_ts": 1791850500.0, "extra": "x"}],
        "events": [],
        "markets": [{"ticker": "KXBTC15M-26OCT121545-45", "status": "finalized", "result": "yes", "close_ts": 1791850500.0}],
    }
    async with Client(server.server) as client:
        out = _result(await client.call_tool("search", {"query": "bitcoin", "venue": "kalshi", "limit": -1}))
    assert out["series"] == [{"id": "KXBTC15M", "label": "Bitcoin price up down", "next_close_utc": "2026-10-13T00:15:00Z"}]
    assert out["markets"][0]["close_utc"] == "2026-10-13T00:15:00Z"
    assert seen[0].url.params["q"] == "bitcoin" and seen[0].url.params["venue"] == "kalshi"
    assert seen[0].url.params["limit"] == "1" and seen[0].url.params["offset"] == "0"
    assert "category" not in seen[0].url.params


VENUES = {"kalshi", "polymarket", "limitless", "chainlink", "coinbase", "kraken", "cfbenchmarks"}


async def test_every_venue_filter_takes_every_venue(api):
    routes, seen = api
    routes["/search"] = {"series": [], "events": [], "markets": []}
    routes["/markets"] = {"markets": []}
    routes["/events"] = {"events": []}
    calls = {"search": ("/search", {"query": "BTC"}), "list_markets": ("/markets", {"q": "BTC"}),
             "list_events": ("/events", {"query": "BTC"})}
    async with Client(server.server) as client:
        tools = (await client.list_tools()).tools
        with_venue = {t.name for t in tools if "venue" in t.input_schema["properties"]}
        assert with_venue == set(calls)
        for tool in tools:
            if tool.name in with_venue:
                offered = {v for s in tool.input_schema["properties"]["venue"]["anyOf"] for v in s.get("enum", [])}
                assert offered == VENUES, tool.name
        for name, (path, args) in calls.items():
            seen.clear()
            for venue in sorted(VENUES):
                res = await client.call_tool(name, {**args, "venue": venue})
                assert not res.is_error, (name, venue)
            assert [(r.url.path, r.url.params["venue"]) for r in seen] == [(f"/api/v1{path}", v) for v in sorted(VENUES)]


async def test_search_pages_series_and_says_how_many_events_and_markets_matched(api):
    routes, seen = api
    routes["/search"] = {
        "series": [{"id": "KXFEDDECISION"}, {"id": "KXFED"}],
        "events": [{"id": f"E{i}"} for i in range(10)],
        "markets": [{"ticker": f"M{i}"} for i in range(10)],
        "series_total": 7,
        "has_more": True,
        "events_found": 37,
        "events_found_exact": True,
        "more_events": "GET /api/v1/events?q=fed",
        "markets_found": 10000,
        "markets_found_exact": False,
        "more_markets": "GET /api/v1/markets?q=fed",
    }
    async with Client(server.server) as client:
        out = _result(await client.call_tool("search", {"query": "fed", "limit": 2, "offset": 4}))
    assert seen[0].url.params["limit"] == "2" and seen[0].url.params["offset"] == "4"
    assert (out["series_total"], out["has_more"]) == (7, True)
    # limit counts series; events and markets are the API's best 10, not cut to limit
    assert len(out["series"]) == 2 and len(out["events"]) == 10 and len(out["markets"]) == 10
    assert (out["events_found"], out["events_found_exact"], out["more_events"]) == (37, True, "GET /api/v1/events?q=fed")
    # past 10,000 the count is a labeled lower bound
    assert (out["markets_found"], out["markets_found_exact"], out["more_markets"]) == (10000, False, "GET /api/v1/markets?q=fed")


async def test_list_markets_pages_one_series(api):
    routes, seen = api
    routes["/markets"] = {
        "count": 2,
        "total": 258,
        "offset": 40,
        "next_offset": 42,
        "source": "archive",
        "markets": [{"ticker": "KXFED-26DEC-T4.00", "close_ts": 1791850500.0}, {"ticker": "KXFED-26DEC-T4.25"}],
    }
    async with Client(server.server) as client:
        out = _result(await client.call_tool("list_markets", {"series": "KXFED", "limit": 2, "offset": 40}))
    assert dict(seen[0].url.params) == {"series": "KXFED", "limit": "2", "offset": "40"}
    assert (out["total"], out["offset"], out["returned"], out["next_offset"]) == (258, 40, 2, 42)
    assert "count" not in out
    assert out["markets"][0] == {"ticker": "KXFED-26DEC-T4.00", "close_utc": "2026-10-13T00:15:00Z"}


async def test_list_markets_searches_every_kalshi_market(api):
    routes, seen = api
    routes["/markets"] = {"count": 1, "total": None, "offset": 0, "next_offset": None, "markets": [{"ticker": "KXNBA-26-OKC"}]}
    async with Client(server.server) as client:
        out = _result(await client.call_tool("list_markets", {"q": "championship"}))
    assert dict(seen[0].url.params) == {"q": "championship", "limit": "20", "offset": "0"}
    assert out["total"] is None and out["next_offset"] is None and out["returned"] == 1


async def test_list_markets_pages_a_word_search_by_cursor(api):
    routes, seen = api
    routes["/markets"] = {"count": 1, "total": 10000, "total_exact": False, "offset": 0, "next_offset": None,
                          "next_cursor": "c2", "markets": [{"ticker": "KXBTCD-26OCT28-T1"}]}
    async with Client(server.server) as client:
        out = _result(await client.call_tool("list_markets", {"q": "bitcoin", "cursor": "c1", "limit": 1}))
    assert dict(seen[0].url.params) == {"q": "bitcoin", "limit": "1", "offset": "0", "cursor": "c1"}
    assert (out["total"], out["total_exact"], out["next_cursor"]) == (10000, False, "c2")


async def test_list_events_pages_every_event_holding_the_words(api):
    routes, seen = api
    routes["/events"] = {"count": 2, "total": 180, "total_exact": True, "next_cursor": "e2",
                         "events": [{"id": "KXNBAGAME-26OCT28LALBOS", "venue": "kalshi", "extra": 1}, {"id": "pm:lakers-celtics"}]}
    async with Client(server.server) as client:
        out = _result(await client.call_tool("list_events", {"query": "lakers", "venue": "kalshi", "limit": 2}))
    assert dict(seen[0].url.params) == {"q": "lakers", "venue": "kalshi", "limit": "2"}
    assert (out["total"], out["total_exact"], out["returned"], out["next_cursor"]) == (180, True, 2, "e2")
    assert out["events"][0] == {"id": "KXNBAGAME-26OCT28LALBOS", "venue": "kalshi"}


async def test_dataset_series_pages(api):
    routes, seen = api
    routes["/datasets/trades/series"] = {"dataset": "trades", "total": 1203, "series": [{"series": f"S{i}"} for i in range(500)]}
    async with Client(server.server) as client:
        out = _result(await client.call_tool("dataset_series", {"dataset_id": "trades", "limit": 900, "offset": 500}))
        assert seen[0].url.params["limit"] == "500" and seen[0].url.params["offset"] == "500"
        assert (out["total"], out["offset"], out["next_offset"]) == (1203, 500, 1000)
        assert len(out["series"]) == 500
        # the last page has no next page
        routes["/datasets/trades/series"] = {"dataset": "trades", "total": 1203, "series": [{"series": f"S{i}"} for i in range(203)]}
        out = _result(await client.call_tool("dataset_series", {"dataset_id": "trades", "limit": 500, "offset": 1000}))
    assert out["next_offset"] is None


async def test_get_series_reports_file_days(api):
    routes, _ = api
    routes["/series/KXFED"] = {"series": {"id": "KXFED", "label": "Fed funds rate"}, "markets_total": 258, "events_total": 9, "days_total": 30}
    routes["/coverage/series"] = {"series": {"KXFED": {"days": 12, "first_date": "2026-10-12", "last_date": "2026-10-23", "datasets": ["trades"]}}}
    async with Client(server.server) as client:
        out = _result(await client.call_tool("get_series", {"series_id": "KXFED"}))
    assert out["files"] == {"days": 12, "first_date": "2026-10-12", "last_date": "2026-10-23", "datasets": ["trades"]}
    assert out["markets_in_catalog"] == 258


async def test_price_history(api):
    routes, _ = api
    routes["/markets/T"] = {"market": {"ticker": "T"}}
    routes["/markets/T/preview"] = {
        "ticker": "T",
        "series": "S",
        "start_ts": 1791850000.0,
        "end_ts": 1791850500.0,
        "coverage": {"has_l2": True},
        "path_source": "busiest",
        "path": [
            {"ts": 1791850100.0, "yes_best_bid": 0.4, "yes_best_ask": 0.42},
            {"ts": 1791850400.0, "yes_best_bid": 0.45, "yes_best_ask": 0.47},
        ],
    }
    async with Client(server.server) as client:
        out = _result(await client.call_tool("market_price_history", {"ticker": "T"}))
    assert out["path"][0] == {"time_utc": "2026-10-13T00:08:20Z", "yes_bid": 0.4, "yes_ask": 0.42}
    # the window is the span the points cover, not the preview's start_ts / end_ts
    assert (out["window_start_utc"], out["window_end_utc"]) == ("2026-10-13T00:08:20Z", "2026-10-13T00:13:20Z")
    assert out["path_source"] == "busiest" and out["has_full_order_book"] is True
    assert "note" not in out


async def test_price_history_rejects_unknown_ticker_without_building_a_preview(api):
    _, seen = api
    async with Client(server.server) as client:
        res = await client.call_tool("market_price_history", {"ticker": "NOPE-XYZ"})
    assert res.is_error and "404" in res.content[0].text
    assert [r.url.path for r in seen] == ["/api/v1/markets/NOPE-XYZ"]


async def test_rejects_ids_that_are_not_ids(api):
    _, seen = api
    async with Client(server.server) as client:
        res = await client.call_tool("get_market", {"ticker": "../series/KXNFLGAME"})
    assert res.is_error and "not a valid market ticker" in res.content[0].text
    assert seen == []


async def test_every_tool_needs_a_key(api, monkeypatch):
    _, seen = api
    for value in (None, "optional: clab_..."):  # unset, or a placeholder left in a config
        if value is None:
            monkeypatch.delenv("KALSHIEYE_API_KEY", raising=False)
        else:
            monkeypatch.setenv("KALSHIEYE_API_KEY", value)
        async with Client(server.server) as client:
            res = await client.call_tool("search", {"query": "fed"})
        assert res.is_error and "needs an API key" in res.content[0].text
    assert seen == []


async def test_sends_the_key(api):
    routes, seen = api
    routes["/files"] = {"files": [], "next_cursor": None}
    async with Client(server.server) as client:
        await client.call_tool("list_files", {"dataset": "trades", "start_date": "2026-10-13", "end_date": "2026-10-13", "cursor": "abc"})
    assert seen[0].headers["Authorization"] == "Bearer clab_good"
    assert seen[0].url.params["cursor"] == "abc"


async def test_a_rejected_key_says_so(api, monkeypatch):
    monkeypatch.setenv("KALSHIEYE_API_KEY", "clab_revoked")
    async with Client(server.server) as client:
        res = await client.call_tool("search", {"query": "fed"})
    assert res.is_error and "rejected the key" in res.content[0].text


async def test_download_links_limits(api):
    async with Client(server.server) as client:
        res = await client.call_tool("download_links", {"keys": [f"k{i}" for i in range(101)]})
    assert res.is_error and "At most 100 keys" in res.content[0].text


async def test_list_datasets_leaves_out_columns_not_in_the_files_yet(api):
    routes, _ = api
    routes["/datasets"] = {"datasets": [{"id": "polymarket_l2", "columns": [
        {"name": "price", "type": "float64"}, {"name": "new_col", "type": "string", "in_files": False}]}]}
    async with Client(server.server) as client:
        out = _result(await client.call_tool("list_datasets", {}))
    assert out["datasets"][0]["columns"] == ["price (float64)"]


async def test_list_files_takes_tickers_category_and_a_coin_or_venue_series(api):
    routes, seen = api
    routes["/files"] = {"files": [], "next_cursor": None}
    async with Client(server.server) as client:
        await client.call_tool("list_files", {"dataset": "trades", "start_date": "2026-10-25", "end_date": "2026-10-25",
                                              "tickers": ["KXBTC15M-26OCT251200-00", "KXBTC15M-26OCT251215-15"],
                                              "category": "Crypto"})
        await client.call_tool("list_files", {"dataset": "coinbase_book", "start_date": "2026-12-14",
                                              "end_date": "2026-12-14", "series": "BTC"})
        await client.call_tool("list_files", {"dataset": "polymarket_trades", "start_date": "2026-12-14",
                                              "end_date": "2026-12-14", "series": "pm:btc-up-or-down-daily"})
    assert seen[0].url.params.get_list("ticker") == ["KXBTC15M-26OCT251200-00", "KXBTC15M-26OCT251215-15"]
    assert seen[0].url.params["category"] == "Crypto" and "series" not in seen[0].url.params
    assert seen[1].url.params["series"] == "BTC" and "ticker" not in seen[1].url.params
    assert seen[2].url.params["series"] == "pm:btc-up-or-down-daily"


async def test_estimate_posts_the_selection(api):
    routes, seen = api
    routes["/requests/estimate"] = {"files": 3, "rows": 10, "bytes": 2048}
    async with Client(server.server) as client:
        out = _result(await client.call_tool("estimate", {"datasets": ["bbo_1m", "trades"], "start_date": "2026-10-25",
                                                          "end_date": "2026-10-25", "series": ["KXBTC15M"]}))
        empty = await client.call_tool("estimate", {"datasets": [], "start_date": "2026-10-25", "end_date": "2026-10-25"})
    assert out == {"files": 3, "rows": 10, "bytes": 2048}
    assert seen[0].method == "POST" and json.loads(seen[0].content) == {
        "datasets": ["bbo_1m", "trades"], "start_date": "2026-10-25", "end_date": "2026-10-25",
        "series": ["KXBTC15M"], "tickers": [], "categories": []}
    assert empty.is_error and len(seen) == 1


async def test_my_plan_keeps_the_plan_and_leaves_out_the_cart(api):
    routes, _ = api
    routes["/plan"] = {"tier": {"id": "pro", "name": "Research"}, "entitlements": {"datasets": ["trades"]},
                       "downloads": {"month": "2026-12", "bytes": 5}, "cart": {"items": []}, "alacarte": {}}
    async with Client(server.server) as client:
        out = _result(await client.call_tool("my_plan", {}))
    assert out == {"tier": {"id": "pro", "name": "Research"}, "entitlements": {"datasets": ["trades"]},
                   "downloads": {"month": "2026-12", "bytes": 5}}


async def test_csv_link_building_and_event_bundle_ready(api):
    routes, seen = api
    key = "flat/v1/trades/date=2026-10-25/series=KXBTC15M/trades-KXBTC15M-2026-10-25.parquet"
    routes["/files/csv"] = {"status": "building", "key": key}
    routes["/events/KXBTC15M-26OCT251200/bundle"] = {"status": "ready", "days": ["2026-10-25"], "next_start_date": None,
                                                     "file": {"url": "https://example.test/z"}}
    async with Client(server.server) as client:
        csv = _result(await client.call_tool("csv_link", {"key": key, "tickers": ["KXBTC15M-26OCT251200-00"]}))
        zip_ = _result(await client.call_tool("event_bundle", {"event_id": "KXBTC15M-26OCT251200",
                                                               "start_date": "2026-10-25"}))
        bad = await client.call_tool("event_bundle", {"event_id": "../keys"})
    assert csv["status"] == "building"
    assert seen[0].method == "POST" and json.loads(seen[0].content) == {"key": key, "tickers": ["KXBTC15M-26OCT251200-00"]}
    assert zip_["status"] == "ready" and zip_["file"]["url"] == "https://example.test/z"
    assert seen[1].method == "POST" and seen[1].url.params["start_date"] == "2026-10-25"
    assert bad.is_error and len(seen) == 2


def _refuse(monkeypatch, status: int, detail):
    """Every API call answers ``status`` with ``detail``."""
    monkeypatch.setattr(server, "TRANSPORT", httpx.MockTransport(lambda request: httpx.Response(status, json={"detail": detail})))


QUOTA = {
    "code": "download_quota",
    "message": "This download would take you past your monthly allowance (49.9 of 50 GB used). Download fewer files, or upgrade for more.",
    "required_tier": "full_book", "required_plan": "Full book", "price_usd_month": 74.5, "list_price_usd_month": 149,
    "upgrade_url": "https://kalshieye.com/app/checkout/?plan=full_book", "pricing_url": "https://kalshieye.com/pricing/",
    "hint": "Full book unlocks this ($74.50/mo founding price, $149 list): https://kalshieye.com/app/checkout/?plan=full_book.",
}


@pytest.mark.parametrize("tool,args", [
    ("csv_link", {"key": "flat/v1/trades/date=2026-10-25/series=KXBTC15M/trades-KXBTC15M-2026-10-25.parquet"}),
    ("event_bundle", {"event_id": "KXBTC15M-26OCT251200"}),
])
async def test_an_allowance_refusal_gives_the_apis_numbers_and_no_price(api, monkeypatch, tool, args):
    _refuse(monkeypatch, 402, QUOTA)
    async with Client(server.server) as client:
        res = await client.call_tool(tool, args)
    text = res.content[0].text
    assert res.is_error
    assert "This download would take you past your monthly allowance (49.9 of 50 GB used). Download fewer files." in text
    assert "https://kalshieye.com/pricing/" in text
    assert "upgrade" not in text and "$" not in text and "74.5" not in text and "checkout" not in text


async def test_the_trial_cap_refusal_says_so(api, monkeypatch):
    trial = "Your free trial includes up to 5 GB of downloads. The full allowance starts when your subscription begins; start it any time from Manage billing."
    _refuse(monkeypatch, 402, {"code": "download_quota", "message": trial, "pricing_url": "https://kalshieye.com/pricing/",
                               "hint": "See the plans: https://kalshieye.com/pricing/."})
    async with Client(server.server) as client:
        res = await client.call_tool("csv_link", {"key": "flat/v1/trades/date=2026-10-25/series=KXBTC15M/trades-KXBTC15M-2026-10-25.parquet"})
    assert res.is_error and trial in res.content[0].text


async def test_an_allowance_refusal_without_a_message_still_says_why(api, monkeypatch):
    _refuse(monkeypatch, 402, {"code": "download_quota"})
    async with Client(server.server) as client:
        res = await client.call_tool("event_bundle", {"event_id": "KXBTC15M-26OCT251200"})
    assert res.is_error and "This download would take you past your plan's monthly download allowance." in res.content[0].text


async def test_the_trial_cap_refusal_has_no_plans_link_without_a_plan(api, monkeypatch):
    _refuse(monkeypatch, 402, {"code": "download_quota", "message": "Your free trial includes up to 5 GB of downloads."})
    async with Client(server.server) as client:
        res = await client.call_tool("event_bundle", {"event_id": "KXBTC15M-26OCT251200"})
    assert res.is_error and "Your free trial includes up to 5 GB of downloads." in res.content[0].text
    assert "pricing" not in res.content[0].text


async def test_a_validation_error_reads_as_one_line_per_field(api, monkeypatch):
    _refuse(monkeypatch, 422, [{"loc": ["body", "datasets"], "msg": "Field required"}, {"loc": ["query"], "msg": "bad"}])
    async with Client(server.server) as client:
        res = await client.call_tool("estimate", {"datasets": ["trades"], "start_date": "x", "end_date": "y"})
    assert res.is_error and "422: datasets: Field required; request: bad" in res.content[0].text


async def test_a_plan_refusal_names_the_plan_and_no_price(api, monkeypatch):
    _refuse(monkeypatch, 402, {**QUOTA, "code": "plan_required", "required_plan": "Research"})
    async with Client(server.server) as client:
        res = await client.call_tool("market_replay", {"ticker": "KXBTC15M-26OCT251200-00"})
    assert res.is_error and "That needs the Research plan" in res.content[0].text and "$" not in res.content[0].text


async def test_a_csv_over_2_gb_is_refused_with_the_reason(api, monkeypatch):
    _refuse(monkeypatch, 413, "That file is too large to convert here. Download the Parquet file, or pass --csv to the download script.")
    async with Client(server.server) as client:
        res = await client.call_tool("csv_link", {"key": "flat/v1/book_l2/date=2026-10-25/series=KXBTC15M/book_l2-KXBTC15M-2026-10-25.parquet"})
    assert res.is_error and "413: That file is too large to convert here." in res.content[0].text


async def test_a_rate_limit_says_when_it_resets_and_does_not_upsell(api, monkeypatch):
    _refuse(monkeypatch, 429, "Daily request limit reached (100/day on Explorer). It resets at 00:00 UTC. "
                              "Research allows 10,000/day: https://kalshieye.com/pricing/")
    async with Client(server.server) as client:
        res = await client.call_tool("search", {"query": "fed"})
    text = res.content[0].text
    assert res.is_error and text.endswith("429: Daily request limit reached (100/day on Explorer). It resets at 00:00 UTC.")
    assert "allows" not in text and "pricing" not in text


async def test_an_error_body_that_is_not_a_dict_is_passed_as_text(api, monkeypatch):
    monkeypatch.setattr(server, "TRANSPORT", httpx.MockTransport(lambda request: httpx.Response(500, json=["boom"])))
    async with Client(server.server) as client:
        res = await client.call_tool("search", {"query": "fed"})
    assert res.is_error and "500: " in res.content[0].text


async def test_market_replay_pages_small_and_gives_utc_times(api):
    routes, seen = api
    routes["/markets/KXBTC15M-26OCT251200-00/replay"] = {
        "ticker": "KXBTC15M-26OCT251200-00", "date": "2026-10-25", "status": "ready", "days": ["2026-10-25"],
        "market": {"ticker": "KXBTC15M-26OCT251200-00", "close_ts": 1792929600.0, "rules_primary": "long text"},
        "frames_total": 900, "trades_total": 2, "offset": 0, "limit": 50, "next_offset": 50, "complete": False,
        "from_ms": 1792886400000, "to_ms": 1792929000000, "seconds": 900, "step_s": 1,
        "frames": [{"t": 1792928700000, "b": [[0.41, 120.0]], "a": [[0.43, 80.0]]}],
        "trades": [{"t": 1792928700123, "p": 0.42, "s": 5.0, "side": "yes"}],
    }
    async with Client(server.server) as client:
        out = _result(await client.call_tool("market_replay", {"ticker": "KXBTC15M-26OCT251200-00", "date": "2026-10-25"}))
        await client.call_tool("market_replay", {"ticker": "KXBTC15M-26OCT251200-00", "limit": 99999})
    assert seen[0].url.params["limit"] == "50" and seen[1].url.params["limit"] == "200"
    assert out["market"] == {"ticker": "KXBTC15M-26OCT251200-00", "close_utc": "2026-10-25T12:00:00Z"}
    assert out["frames"] == [{"time_utc": "2026-10-25T11:45:00.000Z", "bids": [[0.41, 120.0]], "asks": [[0.43, 80.0]]}]
    assert out["trades"] == [{"time_utc": "2026-10-25T11:45:00.123Z", "yes_price": 0.42, "size": 5.0, "taker_side": "yes"}]
    assert out["window_start_utc"] == "2026-10-25T00:00:00.000Z" and out["next_offset"] == 50
    assert "seconds" not in out and "step_s" not in out


async def test_market_replay_says_when_it_is_still_building(api):
    routes, _ = api
    routes["/markets/KXBTC15M-26OCT251200-00/replay"] = {"ticker": "KXBTC15M-26OCT251200-00", "date": "2026-10-25",
                                                          "status": "building", "days": ["2026-10-25"], "market": None}
    async with Client(server.server) as client:
        out = _result(await client.call_tool("market_replay", {"ticker": "KXBTC15M-26OCT251200-00"}))
    assert out == {"ticker": "KXBTC15M-26OCT251200-00", "date": "2026-10-25", "status": "building", "days": ["2026-10-25"]}


async def test_coverage_days_keeps_each_venue_short(api):
    routes, seen = api
    routes["/coverage/days"] = {
        "today": "2026-12-16", "published_through": "2026-12-14", "publishing": ["2026-12-15"], "now": {"recording": "ok"},
        "venues": [], "rules": {}, "start_date": None, "end_date": None,
        "days": [{"date": "2026-12-14", "published": True, "today": False, "hours_elapsed": 24, "files": 9, "bytes": 99,
                  "venues": {"kraken": {"status": "complete", "pct": 99.96, "lost_s": 30, "hours": [100.0] * 24,
                                        "windows": [], "filled": "", "from_data": [], "late_for_s": 0}}}],
    }
    async with Client(server.server) as client:
        out = _result(await client.call_tool("coverage_days", {"days": 0}))
    assert seen[0].url.params["days"] == "1" and "start_date" not in seen[0].url.params
    assert out["days"] == [{"date": "2026-12-14", "published": True, "files": 9, "bytes": 99,
                            "venues": {"kraken": {"status": "complete", "pct": 99.96, "lost_s": 30}}}]
    assert out["published_through"] == "2026-12-14" and out["now"] == {"recording": "ok"}


async def test_get_event_and_series_results_trim_markets_and_give_utc_times(api):
    routes, seen = api
    routes["/events/pm:btc-updown-1d-1797354000"] = {
        "event": {"id": "pm:btc-updown-1d-1797354000", "venue": "polymarket", "close_ts": 1797354000.0, "extra": 1},
        "series": {"id": "pm:btc-up-or-down-daily", "venue": "polymarket"},
        "markets": [{"ticker": "pm:0xabc", "status": "active", "close_ts": 1797354000.0, "rules_primary": "long"}],
        "has_more": False, "offset": 0, "next_offset": None, "redirect_ticker": "pm:0xabc", "coverage": None,
    }
    routes["/series/KXBTC15M/results"] = {
        "series": "KXBTC15M", "total": 1, "total_exact": True, "has_more": False, "next_cursor": None,
        "events": [{"id": "KXBTC15M-26OCT251200", "markets_n": 1, "yes_n": 0, "close_ts": 1792929600.0,
                    "head": {"ticker": "KXBTC15M-26OCT251200-00", "result": "no", "expiration_value": "80532.45",
                             "close_ts": 1792929600.0, "rules_primary": "long"}}],
    }
    async with Client(server.server) as client:
        event = _result(await client.call_tool("get_event", {"event_id": "pm:btc-updown-1d-1797354000", "limit": 1000}))
        results = _result(await client.call_tool("series_results", {"series_id": "KXBTC15M", "limit": 99, "cursor": "abc"}))
    assert seen[0].url.path == "/api/v1/events/pm:btc-updown-1d-1797354000" and seen[0].url.params["limit"] == "400"
    assert event == {
        "event": {"id": "pm:btc-updown-1d-1797354000", "venue": "polymarket", "close_utc": "2026-12-15T17:00:00Z"},
        "series": {"id": "pm:btc-up-or-down-daily", "venue": "polymarket"},
        "markets": [{"ticker": "pm:0xabc", "status": "active", "close_utc": "2026-12-15T17:00:00Z"}],
        "next_offset": None,
    }
    assert seen[1].url.params["limit"] == "50" and seen[1].url.params["cursor"] == "abc"
    assert results["events"] == [{"id": "KXBTC15M-26OCT251200", "markets_n": 1, "yes_n": 0, "close_utc": "2026-10-25T12:00:00Z",
                                  "head": {"ticker": "KXBTC15M-26OCT251200-00", "result": "no", "expiration_value": "80532.45",
                                           "close_utc": "2026-10-25T12:00:00Z"}}]
    assert (results["total"], results["total_exact"], results["next_cursor"]) == (1, True, None)
