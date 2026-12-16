"""Kalshi Eye MCP server: search and inspect the Kalshi Eye archive of prediction market data.

Every tool reads the Kalshi Eye API (https://kalshieye.com/docs/api/), which needs an API key:
set KALSHIEYE_API_KEY (create one at https://kalshieye.com/app/api/). Listing files and download
links cover the datasets your plan includes.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import quote

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from kalshieye_mcp import __version__

BASE_URL = os.environ.get("KALSHIEYE_BASE_URL", "https://kalshieye.com").rstrip("/")
KEYS_URL = "https://kalshieye.com/app/api/"

INSTRUCTIONS = """\
Kalshi Eye records order books and trades from Kalshi, Polymarket and Limitless, plus Coinbase
and Kraken order books and trades, and CF Benchmarks and Chainlink prices, around the clock and
publishes each UTC day as Parquet files: Kalshi since October 12, 2026; Polymarket, Limitless and
Chainlink since October 15, 2026; Coinbase, Kraken and CF Benchmarks since November 11, 2026.
Use search to find series, events and markets (a keyword also finds the Coinbase, Kraken,
CF Benchmarks and Chainlink price series); get_series and get_market for details and how much of
a market was recorded; market_price_history for its recorded YES bid/ask path; recording_status
for what is recording now, by venue; list_datasets for file schemas and plans; dataset_series for
which series a dataset covers (coins, for the Coinbase, Kraken, CF Benchmarks and Chainlink
datasets; pm: and lm: series for the Polymarket and Limitless ones); list_files for a dataset's
daily files, then download_links for their keys. estimate sizes a selection first and my_plan says
what the plan includes and how much of the monthly download allowance is left. csv_link gives a
CSV copy of one file, event_bundle one zip of a Kalshi event, market_replay a Kalshi market-day of
the book second by second, coverage_days what was recorded on each day by venue, get_event one
event's markets and series_results a Kalshi series' settled events. search shows the 10 best
events and markets; list_events and list_markets (with q) list every match. To get every row of a
paged list, follow next_cursor or next_offset until it is null. When a count says it is not
exact, report it as "10,000+". Prediction market prices are dollars between 0 and 1 (the
market's probability). Times are UTC. A YES ask on Kalshi is 1 minus the best NO bid.
"""

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
# The venues search, list_markets and list_events filter by: the same values the hosted server takes.
Venue = Literal["kalshi", "polymarket", "limitless", "chainlink", "coinbase", "kraken", "cfbenchmarks"]

# Tests swap in an httpx.MockTransport here.
TRANSPORT: httpx.AsyncBaseTransport | None = None

log = logging.getLogger("kalshieye_mcp")

server = MCPServer(
    name="kalshieye",
    title="Kalshi Eye",
    instructions=INSTRUCTIONS,
    website_url="https://kalshieye.com",
    version=__version__,
)


class KalshiEyeError(ToolError):
    """The API refused a request or could not be reached; the message, which the assistant sees, says why."""


_warned: set[str] = set()


def _warn_once(message: str) -> None:
    if message not in _warned:
        _warned.add(message)
        log.warning(message)


def _api_key() -> str:
    """The key from KALSHIEYE_API_KEY, or "" when unset or not a key (e.g. a placeholder left in a config)."""
    key = os.environ.get("KALSHIEYE_API_KEY", "").strip()
    if key and not re.fullmatch(r"clab_\S+", key):
        _warn_once("KALSHIEYE_API_KEY is not a Kalshi Eye key (they start with clab_); ignoring it")
        return ""
    return key


_ID = re.compile(r"[A-Za-z0-9._:\-]{1,200}")


def _segment(value: str, what: str) -> str:
    """A ticker or id, checked and escaped for use in a URL path."""
    if not _ID.fullmatch(value or ""):
        raise KalshiEyeError(f"{value!r} is not a valid {what}. Use search to find one.")
    return quote(value, safe=":")


async def _request(method: str, path: str, params: dict[str, Any], body: Any, key: str) -> httpx.Response:
    headers = {"User-Agent": f"kalshieye-mcp/{__version__}"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        async with httpx.AsyncClient(base_url=f"{BASE_URL}/api/v1", timeout=30, follow_redirects=True, transport=TRANSPORT) as client:
            return await client.request(method, path, params=params, json=body, headers=headers)
    except httpx.HTTPError as exc:
        raise KalshiEyeError(f"Could not reach {BASE_URL}: {exc}") from exc


def _detail(r: httpx.Response) -> Any:
    """The API's ``detail`` (a string, or a dict for plan refusals), or the body's text: a body that is not a JSON
    object (a list, a proxy's page) is passed as text, never read as one."""
    try:
        body = r.json()
    except ValueError:
        return r.text
    return body.get("detail", r.text) if isinstance(body, dict) else r.text


# The rate-limit messages end with the next plan's limit and the pricing page; a connector doesn't upsell.
_NEXT_PLAN = re.compile(r"(?<=\.)\s+[^.]*? allows [^:]*: https?://\S+\s*$")


def _refusal(r: httpx.Response) -> str:
    """What the assistant is told when the API refuses: the reason in a sentence, and for something the
    plan leaves out, which plan has it and the plans page. No prices or upgrade links (both directories
    forbid upselling inside a connector): a refusal's message, never its hint (which carries the price and
    the checkout link), and a rate limit keeps when it resets but not the next plan's limit."""
    detail = _detail(r)
    if r.status_code == 402 and isinstance(detail, dict):
        plan = detail.get("required_plan")
        code = str(detail.get("code"))
        if code == "download_quota":
            # The API's own sentence: past the monthly allowance (used and cap) or the trial's cap. No price.
            what = (str(detail.get("message") or "").replace(", or upgrade for more", "")
                    or "This download would take you past your plan's monthly download allowance.")
        elif code == "history_limited":
            what = "Your plan doesn't reach that far back."
        else:
            what = f"That needs the {plan} plan; your plan doesn't include it." if plan else "Your plan doesn't include that."
        return f"{what} Plans: {BASE_URL}/pricing/" if plan or code != "download_quota" else what
    if isinstance(detail, (dict, list)):
        if isinstance(detail, dict):
            detail = detail.get("message") or detail.get("code") or json.dumps(detail)[:300]
        else:  # FastAPI's 422: one line per field that failed, readable
            detail = "; ".join(
                f"{'.'.join(str(p) for p in (e.get('loc') or [])[1:]) or 'request'}: {e.get('msg')}" if isinstance(e, dict) else str(e)
                for e in detail
            )[:500]
    if r.status_code == 429:
        detail = _NEXT_PLAN.sub("", str(detail))
    return f"{r.status_code}: {detail}"


async def _call(method: str, path: str, *, params: dict[str, Any] | None = None, body: Any = None) -> Any:
    params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    key = _api_key()
    if not key:
        raise KalshiEyeError(f"Kalshi Eye needs an API key: set KALSHIEYE_API_KEY (create one at {KEYS_URL}).")
    r = await _request(method, path, params, body, key)
    if r.status_code == 401:
        raise KalshiEyeError(f"Kalshi Eye rejected the key in KALSHIEYE_API_KEY ({_detail(r)}). Check it at {KEYS_URL}.")
    if r.status_code >= 400:
        raise KalshiEyeError(_refusal(r))
    return r.json()


def _iso(ts: Any) -> str | None:
    """Epoch seconds to an ISO 8601 UTC string."""
    if ts is None:
        return None
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _pick(row: dict[str, Any], keys: list[str]) -> dict[str, Any]:
    out = {}
    for k in keys:
        v = row.get(k)
        if v is None:
            continue
        out[k.removesuffix("_ts") + "_utc" if k.endswith("_ts") else k] = _iso(v) if k.endswith("_ts") else v
    return out


def _utc_ms(ms: Any) -> str | None:
    """Epoch milliseconds to an ISO 8601 UTC string with milliseconds."""
    if ms is None:
        return None
    return datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(int(value), high))


SERIES_KEYS = ["venue", "id", "label", "category", "frequency", "status", "data_status", "markets_n", "live_n", "settled_n", "next_close_ts", "last_close_ts"]
EVENT_KEYS = ["venue", "id", "title", "series", "category", "status", "markets_n", "open_ts", "close_ts"]
MARKET_KEYS = [
    "venue", "ticker", "event_ticker", "series", "title", "yes_sub_title", "occasion", "category", "status", "result",
    "data_status", "capture", "open_ts", "close_ts", "floor_strike", "cap_strike", "strike_type",
]


@server.tool(annotations=READ)
async def search(
    query: str,
    venue: Venue | None = None,
    category: str | None = None,
    status: Literal["live", "closed"] | None = None,
    limit: int = 10,
    offset: int = 0,
) -> dict[str, Any]:
    """Search Kalshi, Polymarket and Limitless series, events and markets, and the Coinbase, Kraken,
    CF Benchmarks and Chainlink price series, by keyword.

    Examples: "bitcoin 15 minute", "fed rate", "NFL", "New York temperature".
    category is an archive category such as Crypto, Economics, Sports or Politics.
    status "live" keeps markets still trading.

    series is one page: limit is 1 to 50 series, series_total counts every matching series, and when
    has_more is true, call again with offset + limit for the next page.

    Series lead: a query naming a series finds it first. events and markets are the 10 best whose own
    words (title, ticker, event, category, series name) hold every query word: still trading and
    closing soonest first, then the latest closed. They are not all of them: list_events and
    list_markets with q (and venue when given) list every match, as more_events / more_markets say.
    events_found and markets_found count those lists exactly up to 10,000; past that the count is
    10,000 and events_found_exact / markets_found_exact is false (say "10,000+"). All are null when
    the query has no word to match (only dates or single letters).
    """
    d = await _call(
        "GET",
        "/search",
        params={
            "q": query,
            "venue": venue,
            "category": category,
            "status": status,
            "limit": _clamp(limit, 1, 50),
            "offset": _clamp(offset, 0, 10_000_000),
        },
    )
    return {
        "series_total": d.get("series_total"),
        "has_more": d.get("has_more"),
        "series": [_pick(s, SERIES_KEYS) for s in d.get("series", [])],
        "events_found": d.get("events_found"),
        "events_found_exact": d.get("events_found_exact"),
        "more_events": d.get("more_events"),
        "events": [_pick(e, EVENT_KEYS) for e in d.get("events", [])],
        "markets_found": d.get("markets_found"),
        "markets_found_exact": d.get("markets_found_exact"),
        "more_markets": d.get("more_markets"),
        "markets": [_pick(m, MARKET_KEYS) for m in d.get("markets", [])],
    }


@server.tool(annotations=READ)
async def get_series(series_id: str) -> dict[str, Any]:
    """One series (for example KXBTC15M, KXFEDDECISION, or a pm:, lm:, cb:, kr:, cf: or cl: id from search): what it is, how often it
    runs, how many markets the catalog lists, and how many days of data files the archive has for it."""
    seg = _segment(series_id, "series id")
    d = await _call("GET", f"/series/{seg}", params={"limit": 1})
    cov = await _call("GET", "/coverage/series", params={"ids": series_id})
    files = next(iter((cov.get("series") or {}).values()), None)
    return {
        "series": _pick(d.get("series") or {}, SERIES_KEYS + ["series_title", "shape", "min_open_ts"]),
        "markets_in_catalog": d.get("markets_total"),
        "events_in_catalog": d.get("events_total"),
        "files": (
            {
                "days": files.get("days"),
                "first_date": files.get("first_date"),
                "last_date": files.get("last_date"),
                "datasets": files.get("datasets"),
            }
            if files
            else None
        ),
    }


@server.tool(annotations=READ)
async def list_markets(
    series: str | None = None,
    q: str | None = None,
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
    venue: Venue | None = None,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Markets a page at a time, newest first, with status, result and times.

    With series, one series' markets (q then narrows them by text in the ticker, title or event). With q
    and no series, markets on every venue holding each of its whole words in the ticker, series and its
    name, title, event or category (venue narrows it to one venue). With neither, every Kalshi market by
    close. status is a market status such as active, closed or finalized.

    limit is 1 to 200 a page. total counts every match (null only on the plain all-markets list); with q
    it is exact up to 10,000, and past that it is 10,000 with total_exact false (say "10,000+"). To get
    every market: with q, pass next_cursor back as cursor until it is null; otherwise pass next_offset
    back as offset until it is null.
    """
    offset = _clamp(offset, 0, 10_000_000)
    params = {"series": series, "q": q, "venue": venue, "status": status, "limit": _clamp(limit, 1, 200), "offset": offset,
              "cursor": cursor}
    d = await _call("GET", "/markets", params=params)
    markets = [_pick(m, MARKET_KEYS) for m in d.get("markets", [])]
    return {
        "total": d.get("total"),
        "total_exact": d.get("total_exact"),
        "offset": offset,
        "returned": len(markets),
        "next_offset": d.get("next_offset"),
        "next_cursor": d.get("next_cursor"),
        "markets": markets,
    }


@server.tool(annotations=READ)
async def list_events(
    query: str,
    venue: Venue | None = None,
    category: str | None = None,
    status: str | None = None,
    limit: int = 20,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Every event on every venue whose words (id, title, subtitle, series id and name, category) hold
    each word of query, newest close first, a page at a time: what search's more_events lists.

    status is live, closed or settled. limit is 1 to 200 a page. total is exact up to 10,000, and past
    that it is 10,000 with total_exact false (say "10,000+"). Pass next_cursor back as cursor until it
    is null to get every event; get_series or list_markets(series=...) open one.
    """
    params = {"q": query, "venue": venue, "category": category, "status": status, "limit": _clamp(limit, 1, 200),
              "cursor": cursor}
    d = await _call("GET", "/events", params=params)
    events = [_pick(e, EVENT_KEYS) for e in d.get("events", [])]
    return {
        "total": d.get("total"),
        "total_exact": d.get("total_exact"),
        "returned": len(events),
        "next_cursor": d.get("next_cursor"),
        "events": events,
    }


@server.tool(annotations=READ)
async def get_market(ticker: str) -> dict[str, Any]:
    """One market: terms, status, result, and how much of it the archive recorded.

    ticker is a Kalshi market ticker (KXBTC15M-26OCT121545-45) or another venue's market id as
    search returns it (pm:0x..., lm:..., cb:BTC:2026-12-14, kr:..., cf:..., cl:...).
    """
    seg = _segment(ticker, "market ticker")
    d = await _call("GET", f"/markets/{seg}")
    out: dict[str, Any] = {"market": _pick(d.get("market") or {}, MARKET_KEYS + ["settlement_ts", "expiration_value"])}
    try:
        cov = await _call("GET", f"/markets/{seg}/coverage")
    except KalshiEyeError:
        return out
    if cov.get("measured"):
        # Measured from when recording began (October 12, 2026 for Kalshi), not from the market's open.
        out["recorded_pct"] = cov.get("pct")
        out["recorded_window_utc"] = [_iso(cov.get("start")), _iso(cov.get("end"))]
    return out


@server.tool(annotations=READ)
async def market_price_history(ticker: str) -> dict[str, Any]:
    """The recorded YES best bid and ask path for one market: up to about 240 points over the market's
    busiest stretch (its whole life when that is short). path_source says which: "life" or "busiest",
    or "window" when the 1-minute bars give no path and the points come from the recorded order book in
    the preview's window. The window is the span the points cover.

    For every order book change, use the daily Parquet files (list_datasets, list_files). Previews are built
    for Kalshi markets; markets on other venues may return no points.
    """
    seg = _segment(ticker, "market ticker")
    await _call("GET", f"/markets/{seg}")  # an unknown ticker is an error here, not an empty preview
    d = await _call("GET", f"/markets/{seg}/preview")
    path = [
        {"time_utc": _iso(p.get("ts")), "yes_bid": p.get("yes_best_bid"), "yes_ask": p.get("yes_best_ask")}
        for p in d.get("path") or []
    ]
    out: dict[str, Any] = {
        "ticker": d.get("ticker") or ticker,
        "series": d.get("series"),
        # The span the points cover, not the preview's whole window (the 24 hours before close).
        "window_start_utc": path[0]["time_utc"] if path else _iso(d.get("start_ts")),
        "window_end_utc": path[-1]["time_utc"] if path else _iso(d.get("end_ts")),
        "path_source": d.get("path_source"),
        "has_full_order_book": (d.get("coverage") or {}).get("has_l2"),
        "path": path,
    }
    if d.get("pending"):
        out["note"] = "The preview is still being built; try again in a few seconds."
    elif not path:
        out["note"] = "No recorded price path in the preview for this market."
    return out


@server.tool(annotations=READ)
async def list_datasets() -> dict[str, Any]:
    """Every dataset in the archive: Kalshi, Polymarket and Limitless order books, trades and markets, plus
    Coinbase and Kraken order books and trades, and CF Benchmarks and Chainlink prices. For each: what it
    holds, the plan it needs, its dates, and its columns."""
    d = await _call("GET", "/datasets")
    out = []
    for x in d.get("datasets", []):
        cov = x.get("coverage") or {}
        out.append(
            {
                "id": x.get("id"),
                "title": x.get("title"),
                "summary": x.get("summary"),
                "plan": x.get("required_plan"),
                "first_date": cov.get("first_date"),
                "last_date": cov.get("last_date"),
                "days": cov.get("days"),
                "path_template": x.get("path_template"),
                # a column recorded but not in the files yet ("in_files": false) is left out of this short list
                "columns": [f"{c.get('name')} ({c.get('type')})" for c in x.get("columns") or [] if c.get("in_files", True)],
                "sample_parquet": f"{BASE_URL}{(x.get('samples') or {}).get('parquet', '')}" if x.get("samples") else None,
            }
        )
    return {"datasets": out, "dictionary": f"{BASE_URL}/docs/datasets/"}


@server.tool(annotations=READ)
async def dataset_series(dataset_id: str, query: str | None = None, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """Which series have files in one dataset (for example book_l2 or trades), with days, rows and size.
    For spot, chainlink, cf_index and the Coinbase and Kraken datasets the series are coins (BTC, ETH...).
    Polymarket and Limitless files are one per market (one per outcome token for polymarket_fills), so
    polymarket_l2, polymarket_trades, polymarket_fills, limitless_l2 and limitless_trades list pm: and lm:
    series instead: each with its files, rows and bytes in the dataset, and as days, first_date and
    last_date the days the series was recorded (as get_series gives them). query matches part of the
    series id (btc-up-or-down). Pass a series to get_series or list_files for its days and files.

    limit is 1 to 500 series a page and total counts them all. next_offset is the offset of the next
    page, null on the last page.
    """
    seg = _segment(dataset_id, "dataset id")
    offset = _clamp(offset, 0, 100_000)
    d = await _call("GET", f"/datasets/{seg}/series", params={"q": query, "limit": _clamp(limit, 1, 500), "offset": offset})
    rows = d.get("series", [])
    total = d.get("total")
    more = bool(rows) and total is not None and offset + len(rows) < total
    return {
        "dataset": d.get("dataset"),
        "total": total,
        "offset": offset,
        "next_offset": offset + len(rows) if more else None,
        "series": rows,
    }


@server.tool(annotations=READ)
async def recording_status() -> dict[str, Any]:
    """Whether the recorder is running now, the last published day, and the recorded share of recent days,
    overall and by venue."""
    d = await _call("GET", "/status")
    return {
        "recording": d.get("recording"),
        "checked_at": d.get("checked_at"),
        "first_date": d.get("first_date"),
        "last_published": d.get("last_published"),
        "uptime_7d_pct": (d.get("uptime_7d") or {}).get("recorded_pct"),
        "uptime_30d_pct": (d.get("uptime_30d") or {}).get("recorded_pct"),
        "uptime_by_venue": d.get("uptime_by_venue"),
        "streams": d.get("streams"),
        "days": d.get("days"),
        "coverage_page": f"{BASE_URL}/app/coverage/",
    }


@server.tool(annotations=READ)
async def list_files(
    dataset: str,
    start_date: str,
    end_date: str,
    series: str | None = None,
    cursor: str | None = None,
    limit: int = 100,
    tickers: list[str] | None = None,
    category: str | None = None,
) -> dict[str, Any]:
    """Daily Parquet files for a dataset and date range (YYYY-MM-DD, UTC), with each file's key, size and
    rows. series narrows it: a Kalshi series (KXBTC15M, wildcards like KXBTC* allowed), a Polymarket or
    Limitless series id from search (pm:..., lm:..., whose files are one per market, or per outcome token
    for polymarket_fills), or a coin (BTC) for spot, chainlink, cf_index and the Coinbase and Kraken
    datasets. tickers picks the files holding those
    markets, and category the Kalshi series in an archive category. Daily tables (markets, settlements,
    series, incidents, polymarket_markets, polymarket_resolved, limitless_markets) have one file a day and
    take none of these. When next_cursor is set, call again with it for the next page."""
    params = {
        "dataset": dataset,
        "start_date": start_date,
        "end_date": end_date,
        "series": series,
        "ticker": tickers or None,
        "category": category,
        "cursor": cursor,
        "limit": _clamp(limit, 1, 500),
    }
    return await _call("GET", "/files", params=params)


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True))
async def download_links(keys: list[str]) -> dict[str, Any]:
    """Signed download URLs for up to 100 file keys from list_files.

    The first download of a file in a month counts toward the plan's monthly allowance.
    """
    if not keys:
        raise KalshiEyeError("Pass at least one file key from list_files.")
    if len(keys) > 100:
        raise KalshiEyeError(f"At most 100 keys per call ({len(keys)} given); call again for the rest.")
    return await _call("POST", "/files/links", body={"keys": keys})


@server.tool(annotations=READ)
async def estimate(
    datasets: list[str],
    start_date: str,
    end_date: str,
    series: list[str] | None = None,
    tickers: list[str] | None = None,
    categories: list[str] | None = None,
) -> dict[str, Any]:
    """Size a selection before downloading it: its files, rows and bytes for the datasets and UTC days
    (YYYY-MM-DD), and what the plan covers of it. series, tickers and categories narrow it as in
    list_files. It counts nothing toward the download allowance."""
    if not datasets:
        raise KalshiEyeError("Pass at least one dataset id from list_datasets.")
    body = {"datasets": datasets, "start_date": start_date, "end_date": end_date, "series": series or [],
            "tickers": tickers or [], "categories": categories or []}
    return await _call("POST", "/requests/estimate", body=body)


@server.tool(annotations=READ)
async def my_plan() -> dict[str, Any]:
    """The plan of the account behind the key: its name and API limits, the datasets and days of history it
    includes, its monthly download allowance and how much of it this month has used."""
    d = await _call("GET", "/plan")
    return {k: d.get(k) for k in ("tier", "entitlements", "downloads")}


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True))
async def csv_link(key: str, tickers: list[str] | None = None) -> dict[str, Any]:
    """A gzipped CSV copy of one data file (a key from list_files), optionally cut to some market tickers.
    The first call starts the conversion and answers status "building": call again until status is
    "ready", which carries a signed link valid for an hour. A CSV counts toward the monthly download
    allowance as its Parquet file does. Files over 2 GB are refused: use download_links for those."""
    return await _call("POST", "/files/csv", body={"key": key, "tickers": tickers or []})


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True))
async def event_bundle(event_id: str, start_date: str | None = None) -> dict[str, Any]:
    """One zip with every market of a Kalshi event (for example KXBTC15M-26OCT251200): order book,
    snapshots, top of book, trades and crypto spot as the plan allows, the markets table, the settlement
    and a metadata.json. A zip holds up to 31 of the event's published days from start_date (its first
    day by default); days_total counts them all and next_start_date starts the next zip, null on the last.
    The first call starts the build and answers status "building": call again until status is "ready",
    which carries a signed link. A ready zip's own size counts toward the monthly download allowance once,
    even when the same Parquet files were already downloaded this month, and every call, each poll
    included, is a metered API request."""
    seg = _segment(event_id, "event id")
    return await _call("POST", f"/events/{seg}/bundle", params={"start_date": start_date})


@server.tool(annotations=READ)
async def market_replay(ticker: str, date: str | None = None, offset: int = 0, limit: int = 50) -> dict[str, Any]:
    """One Kalshi market-day of the order book, a page at a time: every second the book changed (top 10
    levels a side as [price, size], from book_snap_1s) and every trade in those seconds. date is the UTC
    day (YYYY-MM-DD), the market's last published day by default. limit is 1 to 200 frames a page, 50 by
    default (a frame is about 100 tokens); frames_total and trades_total count the day, and next_offset is
    the next page, null on the last. For a whole day, download book_snap_1s and trades with list_files
    instead. While the market's rows are cut from the day files it answers status "building": call again.
    Needs the Research plan."""
    seg = _segment(ticker, "market ticker")
    params = {"date": date, "offset": _clamp(offset, 0, 10_000_000), "limit": _clamp(limit, 1, 200)}
    d = await _call("GET", f"/markets/{seg}/replay", params=params)
    out: dict[str, Any] = {k: d.get(k) for k in ("ticker", "date", "status", "days") if d.get(k) is not None}
    if d.get("market"):
        out["market"] = _pick(d["market"], MARKET_KEYS)
    if d.get("status") != "ready":
        if d.get("error"):
            out["error"] = d["error"]
        return out
    out.update(
        frames_total=d.get("frames_total"),
        trades_total=d.get("trades_total"),
        offset=d.get("offset"),
        next_offset=d.get("next_offset"),
        window_start_utc=_utc_ms(d.get("from_ms")),
        window_end_utc=_utc_ms(d.get("to_ms")),
        frames=[{"time_utc": _utc_ms(f.get("t")), "bids": f.get("b"), "asks": f.get("a")} for f in d.get("frames") or []],
        trades=[{"time_utc": _utc_ms(t.get("t")), "yes_price": t.get("p"), "size": t.get("s"), "taker_side": t.get("side")}
                for t in d.get("trades") or []],
    )
    return out


@server.tool(annotations=READ)
async def coverage_days(start_date: str | None = None, end_date: str | None = None, days: int = 7) -> dict[str, Any]:
    """For each published UTC day and venue (Kalshi, Polymarket, Limitless, Chainlink, Coinbase, Kraken,
    CF Benchmarks): complete, partial, not measured or not recorded, the share recorded, the seconds lost
    and the windows that lost them. Newest day first: the days before end_date (default today), or
    start_date to end_date (YYYY-MM-DD, at most 400 days)."""
    params = {"start_date": start_date, "end_date": end_date, "days": _clamp(days, 1, 400)}
    d = await _call("GET", "/coverage/days", params=params)
    keep = ("status", "pct", "trades_pct", "lost_s", "windows", "reason", "note", "filled")
    days_out = []
    for day in d.get("days") or []:
        row = {k: day.get(k) for k in ("date", "published", "files", "bytes") if day.get(k) is not None}
        row["venues"] = {vid: {k: v[k] for k in keep if v.get(k) not in (None, "", [])}
                         for vid, v in (day.get("venues") or {}).items() if isinstance(v, dict)}
        days_out.append(row)
    return {
        "published_through": d.get("published_through"),
        "publishing": d.get("publishing"),
        "now": d.get("now"),
        "days": days_out,
        "coverage_page": f"{BASE_URL}/app/coverage/",
    }


@server.tool(annotations=READ)
async def get_event(event_id: str, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """One event on any venue (an id from search or list_events): its terms and a page of its markets in
    strike order. limit is 1 to 400 markets a page; markets_n counts them all and next_offset is the next
    page, null on the last."""
    seg = _segment(event_id, "event id")
    d = await _call("GET", f"/events/{seg}", params={"limit": _clamp(limit, 1, 400), "offset": _clamp(offset, 0, 100_000)})
    return {
        "event": _pick(d.get("event") or {}, EVENT_KEYS + ["sub_title", "live_n", "closed_n", "settled_n"]),
        "series": _pick(d.get("series") or {}, SERIES_KEYS) or None,
        "markets": [_pick(m, MARKET_KEYS + ["settlement_ts", "expiration_value"]) for m in d.get("markets") or []],
        "next_offset": d.get("next_offset"),
    }


@server.tool(annotations=READ)
async def series_results(series_id: str, limit: int = 10, cursor: str | None = None) -> dict[str, Any]:
    """A Kalshi series' settled events, newest first: how many markets each had, how many settled YES, and
    the market that shows the event's final value. limit is 1 to 50 events a page; pass next_cursor back
    as cursor until it is null. total is exact up to 10,000, then total_exact is false (say "10,000+")."""
    seg = _segment(series_id, "series id")
    d = await _call("GET", f"/series/{seg}/results", params={"limit": _clamp(limit, 1, 50), "cursor": cursor})
    return {
        "series": d.get("series"),
        "total": d.get("total"),
        "total_exact": d.get("total_exact"),
        "next_cursor": d.get("next_cursor"),
        "events": [
            {
                **_pick(e, ["id", "markets_n", "yes_n", "close_ts"]),
                "head": _pick(e.get("head") or {}, MARKET_KEYS + ["settlement_ts", "expiration_value"]),
            }
            for e in d.get("events") or []
        ],
    }


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request is noise in a client's log
    server.run()


if __name__ == "__main__":
    main()
