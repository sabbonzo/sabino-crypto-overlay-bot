# © Sabino Gervasio — Top 50 monete: market cap, volume, correlazione (multiprocessing)
import json, time, statistics
import urllib.request
from multiprocessing import Pool
from pathlib import Path
DATA_DIR = Path(__file__).resolve().parent

FAPI = "https://fapi.binance.com/fapi/v1"
OUT_FILE = DATA_DIR / "top50_graph_data.json"
STABLES = {"USDT", "USDC", "DAI", "FDUSD", "TUSD", "USDE", "USDS", "BUSD", "PYUSD"}
SKIP_SUBSTR = ["WBTC", "WETH", "STETH", "WSTETH", "WEETH"]  # wrapped, ridondanti col sottostante


def fetch_coingecko_top(n=70):
    req = urllib.request.Request(
        f"https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc&per_page={n}&page=1",
        headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read())
    out = []
    for c in data:
        sym = c["symbol"].upper()
        if sym in STABLES or any(s in sym for s in SKIP_SUBSTR):
            continue
        out.append({"symbol": sym, "market_cap": c["market_cap"] or 0, "name": c["name"]})
    return out[:50]


def get_binance_symbols():
    req = urllib.request.Request(f"{FAPI}/exchangeInfo", headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        info = json.loads(r.read())
    return {s["symbol"] for s in info["symbols"]}


def get_volumes(retries=3):
    for attempt in range(retries):
        try:
            req = urllib.request.Request(f"{FAPI}/ticker/24hr", headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.loads(r.read())
            if isinstance(data, list):
                return {x["symbol"]: float(x["quoteVolume"]) for x in data if "quoteVolume" in x}
        except Exception:
            pass
        time.sleep(1)
    return {}


def fetch_klines(symbol, interval="15m", limit=672):  # 672*15m = 7 giorni
    try:
        req = urllib.request.Request(
            f"{FAPI}/klines?symbol={symbol}&interval={interval}&limit={limit}",
            headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            kl = json.loads(r.read())
        closes = [float(k[4]) for k in kl]
        rets = [(closes[i]-closes[i-1])/closes[i-1] for i in range(1, len(closes))]
        return symbol, rets
    except Exception:
        return symbol, None


def main():
    print("Fetch CoinGecko top 50 (ex-stable)...")
    coins = fetch_coingecko_top()
    binance_syms = get_binance_symbols()
    volumes = get_volumes()

    mapped = []
    for c in coins:
        fut = c["symbol"] + "USDT"
        if fut in binance_syms:
            mapped.append({**c, "futures_symbol": fut, "volume24h": volumes.get(fut, 0.0)})
        else:
            mapped.append({**c, "futures_symbol": None, "volume24h": 0.0})

    have_data = [m for m in mapped if m["futures_symbol"]]
    print(f"{len(mapped)} monete totali, {len(have_data)} con future Binance disponibile")
    print("Scarico klines 15m/7gg in parallelo (multiprocessing)...")

    t0 = time.time()
    with Pool(processes=12) as pool:
        results = pool.map(fetch_klines, [m["futures_symbol"] for m in have_data])
    print(f"  fatto in {time.time()-t0:.1f}s")

    returns = {sym: r for sym, r in results if r is not None}
    syms_ok = list(returns.keys())
    minlen = min((len(r) for r in returns.values()), default=0)
    for s in syms_ok:
        returns[s] = returns[s][-minlen:] if minlen else []

    print(f"Calcolo {len(syms_ok)*(len(syms_ok)-1)//2} correlazioni...")
    edges = []
    for i, a in enumerate(syms_ok):
        for b in syms_ok[i+1:]:
            try:
                corr = statistics.correlation(returns[a], returns[b])
            except Exception:
                corr = 0.0
            if abs(corr) >= 0.6:  # soglia alta: il mercato crypto e' geneticamente molto correlato
                                   # (beta comune al ciclo), mostriamo solo i legami fuori dal comune
                edges.append({"from": a, "to": b, "corr": round(corr, 3)})

    out = {"coins": mapped, "edges": edges, "generated_at": time.time(), "window": "15m x 7d"}
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    print(f"Salvato: {OUT_FILE} ({len(mapped)} nodi, {len(edges)} archi sopra soglia 0.6)")


if __name__ == "__main__":
    main()
