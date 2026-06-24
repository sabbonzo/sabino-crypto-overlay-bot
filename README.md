# Crypto Overlay Bot — Paper Trading Research Framework

A research framework for paper-trading mean-reversion and momentum strategies on Binance
Futures, with a risk-sizing overlay and exploratory news/correlation tooling.

**This is research code from a single evening of development, not a finished trading
product.** Read the "What is actually validated" section before trusting any number here.

## ⚠️ Disclaimer

- **Not financial advice.** Nothing here is a recommendation to trade any asset.
- **Paper trading only.** No component in this repo has executed a real trade with real
  money. All "balance" and "PnL" numbers come from simulation against historical or live
  market data, with fees modeled but **without bid/ask spread or slippage**.
- **No live track record.** The live forward-test has run for hours, not weeks or months.
- Two components (`news_scout.py` sentiment correlation, and the news-sentiment gate in
  `risk_overlay.py`) are explicitly **unvalidated and speculative** — see below.

## What is actually validated

A 21-day, 1-minute-resolution backtest with realistic Binance Futures taker fees
(0.04%/side) was run across 15 candidate symbols. Findings:

- **High-frequency (1-minute) momentum trading loses money after fees on liquid majors**
  (BTC, ETH, SOL, XRP, DOGE) despite a large *gross* edge before fees — fee drag ate
  95%+ of the gross edge in aggregate across all 15 symbols tested.
- The edge survives fees only on **less liquid / higher-volatility instruments**:
  in this test, `SOXLUSDT`, `HYPEUSDT`, `SKHYNIXUSDT`, `ZECUSDT`, `WLDUSDT`, `SYNUSDT`.
- A backtested risk overlay (volatility/trend scoring + adaptive position sizing with a
  profit-lock ratchet) improved PnL% on all 6 surviving symbols by 20-40 relative points,
  without materially increasing max drawdown — see `risk_overlay.py`.
- These results used `multiprocessing` to parallelize backtests across CPU cores
  (12 symbols x 2 strategies in ~21 seconds instead of ~10 minutes sequential).

**None of this proves the strategy is profitable going forward.** Markets change regime;
21 days is a small sample; spread/slippage is not modeled; past backtest performance is
not predictive of future results.

## What is explicitly experimental / not validated

- `news_scout.py`: scans broad, non-crypto-specific news (e.g. public figures, companies,
  macro events) and asks an LLM to find *indirect* correlations to tracked coins (e.g.
  "person X will use platform Y" → Y's token). This is a high-hallucination-risk task with
  no ground-truth dataset to backtest against. It runs in **observation mode only** —
  predictions are logged with a decay-modeled impact window but do not drive any sizing
  decision by default.
- The news-sentiment gate in `risk_overlay.py` (`news_allows_trade`) uses live headlines
  (Cointelegraph where a topic tag exists, Google News as fallback) + an LLM sentiment
  score to veto trades against strongly opposing sentiment. It is wired in, but its
  real-world value has not been measured against a control group.

## Architecture

```
sim_crypto_vol.py          mean-reversion strategy (Bollinger+RSI fade), paper trading
sim_crypto_momentum.py     momentum/breakout strategy (anti-case of the above)
risk_overlay.py            position-sizing overlay: volatility/cycle score,
                            news sentiment gate, adaptive sizing + profit-lock ratchet,
                            "scout" prediction modifier
news_scout.py               indirect news correlation scanner (observation-only)
llm_client.py               generic free-tier LLM cascade (Groq -> OpenRouter -> Ollama),
                            reads API keys from environment variables only
crypto_dashboard_server.py  Flask live dashboard (equity curves, correlation graph,
                            "god mode" top-50-by-market-cap network view)
crypto_watchdog.py          process health-check / auto-restart for the above
fetch_top50_correlations.py fetches top-50-by-market-cap coins (CoinGecko) + Binance
                            Futures volume + price correlation matrix, multiprocessed
```

## Setup

```bash
pip install -r requirements.txt

# Optional, for news sentiment / scout features (works without — falls back to neutral):
export GROQ_API_KEY=...        # free tier: https://console.groq.com
export OPENROUTER_API_KEY=...  # free tier: https://openrouter.ai
# or run a local Ollama instance (no key needed)
```

Run any component standalone, e.g.:

```bash
python sim_crypto_vol.py            # mean-reversion paper trader
python sim_crypto_momentum.py       # momentum paper trader (uses risk_overlay.py)
python news_scout.py                # news correlation scanner (observation only)
python crypto_dashboard_server.py   # dashboard at http://127.0.0.1:8778
python fetch_top50_correlations.py  # generates data for the dashboard's "god mode" view
python crypto_watchdog.py --once    # single health check (omit --once for a loop)
```

All state/log files are written next to the scripts (`*.json`, `*.txt`, `*.log`) and are
gitignored — they are runtime artifacts, not part of the source.

## License

MIT — see [LICENSE](LICENSE). Use at your own risk; see disclaimer above.
