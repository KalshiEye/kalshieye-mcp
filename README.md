# Kalshi Eye MCP server

[![KalshiEye/kalshieye-mcp MCP server](https://glama.ai/mcp/servers/KalshiEye/kalshieye-mcp/badges/score.svg)](https://glama.ai/mcp/servers/KalshiEye/kalshieye-mcp)

<!-- mcp-name: io.github.KalshiEye/kalshieye-mcp -->

[Kalshi Eye](https://kalshieye.com/?utm_source=github&utm_medium=readme&utm_campaign=kalshieye-mcp)'s [MCP](https://modelcontextprotocol.io) server lets Claude, ChatGPT, Codex and Cursor search 340B+ rows of order books and trades from Kalshi, Polymarket and Limitless, plus Coinbase and Kraken books and CF Benchmarks and Chainlink prices. It finds markets, shows how a price moved, checks what was recorded, and lists the files you can download.

## Hosted server: no install, no key

Kalshi Eye also runs this server at `https://kalshieye.com/mcp`. Add that URL as a custom connector in Claude or ChatGPT, or as a Streamable HTTP server in Claude Code, Codex, Cursor or VS Code, then log in to Kalshi Eye and press Allow. It has the tools from `search` to `download_links` below; the ones after them are in this package only for now. Steps for each app are in the [MCP server docs](https://kalshieye.com/docs/mcp/?utm_source=github&utm_medium=readme&utm_campaign=kalshieye-mcp).

```bash
claude mcp add --transport http -s user kalshieye https://kalshieye.com/mcp
```

## Run it locally

The local server needs a Kalshi Eye API key: create one at [API keys](https://kalshieye.com/app/api/?utm_source=github&utm_medium=readme&utm_campaign=kalshieye-mcp) (a free account works) and set it as `KALSHIEYE_API_KEY`.

Claude Code:

```bash
claude mcp add kalshieye -e KALSHIEYE_API_KEY=clab_your_key -- uvx kalshieye-mcp
```

Claude Desktop, Cursor and other clients (`claude_desktop_config.json`, `.cursor/mcp.json`, ...):

```json
{
  "mcpServers": {
    "kalshieye": {
      "command": "uvx",
      "args": ["kalshieye-mcp"],
      "env": { "KALSHIEYE_API_KEY": "clab_your_key" }
    }
  }
}
```

Without a key, or with a placeholder, every tool answers with how to get one. Listing files and download links cover the datasets your plan includes.

`uvx` comes with [uv](https://docs.astral.sh/uv/). With pip instead: `pip install kalshieye-mcp`, then use `kalshieye-mcp` as the command.

## Tools

| Tool | What it does |
|---|---|
| `search` | Find series, events and markets by keyword, venue, category or status. Series lead and come a page at a time (`series_total`, `has_more`, `offset`); events and markets are the 10 best whose words hold the query, with `events_found` / `markets_found` (exact up to 10,000, then `*_found_exact: false`) and `more_events` / `more_markets`, the paged calls that list every match |
| `get_series` | One series: what it is, how often it runs, markets in the catalog, and days of data files |
| `list_markets` | A series' markets, or the markets on every venue holding each word of `q` (`venue` narrows it), newest first, with status and result. A page at a time: `total` (with `q`, exact up to 10,000, then `total_exact: false`), and `next_cursor` (with `q`) or `next_offset`, passed back until it is null |
| `list_events` | Every event on every venue whose title, series name or category holds each word of the query, newest first, a page at a time (`next_cursor`), with `total` and `total_exact` |
| `get_market` | One market's terms, status, result, and how much of it was recorded |
| `market_price_history` | The recorded YES bid/ask path, up to about 240 points over the market's busiest stretch; `path_source` is `life`, `busiest` or `window` |
| `list_datasets` | Every dataset: what it holds, columns, plan, days available |
| `dataset_series` | Which series have files in a dataset, with days, rows and size: coins for the crypto datasets, `pm:`/`lm:` series for Polymarket and Limitless. Up to 500 a page with `total` and `next_offset` |
| `recording_status` | Whether recording is running, and the recorded share of recent days by venue |
| `list_files` | Daily Parquet files for a dataset and date range, narrowed by series, coin, market tickers or category, page by page |
| `download_links` | Signed download URLs for up to 100 of those files (counts toward the monthly allowance) |
| `estimate` | Files, rows and size of a selection, and what your plan covers of it |
| `my_plan` | Your plan: datasets, days of history, API limits, and the download allowance used this month |
| `csv_link` | A gzipped CSV copy of one file, optionally cut to some markets (counts toward the allowance) |
| `event_bundle` | One zip of a Kalshi event: every market's files on your plan, the settlement and metadata (the zip counts toward the allowance even if you downloaded its files already) |
| `market_replay` | One Kalshi market-day of the book, every second it changed (top 10 a side) and every trade: 50 frames a page by default, at most 200. Needs Research |
| `coverage_days` | What was recorded on each day, by venue, and the windows that lost time |
| `get_event` | One event and its markets |
| `series_results` | A Kalshi series' settled events, newest first |

Things to ask:

- "Which bitcoin markets does Kalshi Eye record, and since when?"
- "What were the last few hours of the Bills vs Rams market on October 12 like?"
- "How much of the Fed decision series is in the order book files?"
- "Is the recorder running, and how complete was last week?"
- "Which coins have Kraken order book files, and how big is a BTC day?"
- "How big is a month of BTC 15 min trades, and does my plan cover it?"

## Try it on Glama

The server's [Glama listing](https://glama.ai/mcp/servers/KalshiEye/kalshieye-mcp) lets you browse its tools and check its quality score, and test it online with the [MCP Inspector](https://glama.ai/mcp/inspector) before installing anything.

## Notes

- Kalshi is recorded since October 12, 2026; Polymarket, Limitless and Chainlink prices since October 15, 2026; Coinbase, Kraken and CF Benchmarks since November 11, 2026. Each UTC day is published the next morning.
- Prices are dollars between 0 and 1. A Kalshi YES ask is 1 minus the best NO bid. Times are UTC.
- Free data without any key: a [one-day sample on Hugging Face](https://huggingface.co/datasets/KalshiEye/kalshi-order-book-sample) and [runnable examples](https://github.com/KalshiEye/kalshieye-examples). The Python client for downloading files is [`kalshieye`](https://pypi.org/project/kalshieye/).
- `KALSHIEYE_BASE_URL` points the server at another deployment (default `https://kalshieye.com`).

Kalshi Eye is independent and is not affiliated with Kalshi, Polymarket, Limitless, Chainlink, Coinbase, Kraken or CF Benchmarks. MIT licensed.
