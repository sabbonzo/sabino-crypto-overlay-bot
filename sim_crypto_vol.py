# © Sabino Gervasio — SmartVol Paper Trader — Binance Futures (BTC/ETH/BNB) 15m
"""
Strategia: Adaptive Mean Reversion + Bollinger Bands + RSI
  Timeframe  : 15m (reattivo alla volatilità crypto)
  Symbols    : BTCUSDT, ETHUSDT, BNBUSDT (monitorati in parallelo)

  SEGNALE LONG:
    prezzo < BB_lower  AND  RSI < 35  AND  vol_ratio > 1.2
  SEGNALE SHORT:
    prezzo > BB_upper  AND  RSI > 65  AND  vol_ratio > 1.2

  SL          : entry ± 1.5 × ATR   (si adatta alla volatilità)
  TP          : entry ± 2.5 × ATR   (R:R = 1.67 : 1)
  TRAIL       : quando PnL > 1×ATR → SL si sposta a breakeven
  RISK        : 0.5% del balance per trade per simbolo
  MIN R:R     : 1.5 — altrimenti skip
  VOL FILTER  : volume candela attuale > 1.2× media volume (conferma rottura)
"""
import requests, time, json, os
import statistics
from datetime import datetime
from pathlib import Path
DATA_DIR = Path(__file__).resolve().parent

BASE          = "https://fapi.binance.com/fapi/v1"
BALANCE0      = 1_000.0
RISK_PCT      = 0.005     # 0.5% per simbolo
BB_PERIOD     = 20
BB_STD        = 2.0
RSI_PERIOD    = 14
ATR_PERIOD    = 14
SL_ATR        = 1.5
TP_ATR        = 2.5
MIN_RR        = 1.5
VOL_RATIO     = 1.2       # volume candela corrente vs media
MIN_VOL_24H   = 5e8       # 500M USDT volume minimo 24h
TOP_N         = 12        # quanti simboli monitorare
REFRESH_SYMS  = 240       # ricalcola lista simboli ogni N cicli
INTERVAL      = "15m"
TF_SLEEP      = 60        # check ogni 60s

SKIP_TOKENS   = ["USDC","BUSD","TUSD","FDUSD","WBTC"]  # stable/wrapped
SKIP_EXACT    = {"XAUUSDT","XAGUSDT","BTCDOMUSDT"}     # metalli/indici, non crypto

def fetch_top_symbols():
    """Recupera dinamicamente i top N Binance Futures per volume 24h."""
    r = requests.get(f"{BASE}/ticker/24hr", timeout=10).json()
    candidates = [
        x for x in r
        if x["symbol"].endswith("USDT")
        and float(x["quoteVolume"]) >= MIN_VOL_24H
        and x["symbol"] not in SKIP_EXACT
        and not any(s in x["symbol"] for s in SKIP_TOKENS)
    ]
    top = sorted(candidates, key=lambda x: float(x["quoteVolume"]), reverse=True)[:TOP_N]
    syms = [x["symbol"] for x in top]
    vols = {x["symbol"]: float(x["quoteVolume"])/1e9 for x in top}
    return syms, vols
LOG_FILE   = DATA_DIR / "sim_crypto_log.txt"
STATE_FILE = DATA_DIR / "sim_crypto_state.json"

# ── indicatori ────────────────────────────────────────────────────────────────

def rsi(closes, p=14):
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i-1]
        gains.append(max(d, 0)); losses.append(max(-d, 0))
    if not gains: return 50.0
    ag = statistics.mean(gains[-p:]); al = statistics.mean(losses[-p:])
    if al == 0: return 100.0
    return 100 - 100 / (1 + ag / al)

def bollinger(closes, p=20, k=2.0):
    if len(closes) < p: return closes[-1], closes[-1], closes[-1]
    window = closes[-p:]
    mid = statistics.mean(window)
    std = statistics.stdev(window)
    return mid - k*std, mid, mid + k*std

def atr(klines, p=14):
    trs = []
    for i in range(1, len(klines)):
        h, l, pc = float(klines[i][2]), float(klines[i][3]), float(klines[i-1][4])
        trs.append(max(h-l, abs(h-pc), abs(l-pc)))
    return statistics.mean(trs[-p:]) if trs else 0.0

def vol_ratio(klines, p=20):
    vols = [float(k[5]) for k in klines]
    if len(vols) < p+1: return 1.0
    avg = statistics.mean(vols[-p-1:-1])
    return vols[-1] / avg if avg > 0 else 1.0

# ── helpers ───────────────────────────────────────────────────────────────────

def log(msg, sym=""):
    prefix = f"[{sym}]" if sym else "   "
    ts = datetime.now().strftime("[%Y-%m-%d %H:%M:%S]")
    line = f"{ts} {prefix} {msg}"
    print(line)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def fetch(url, **params):
    r = requests.get(url, params=params, timeout=10)
    r.raise_for_status()
    return r.json()

def get_klines(sym, interval=INTERVAL, limit=60):
    return fetch(f"{BASE}/klines", symbol=sym, interval=interval, limit=limit)

def get_price(sym):
    return float(fetch(f"{BASE}/ticker/price", symbol=sym)["price"])

def load_state():
    if os.path.exists(STATE_FILE):
        return json.load(open(STATE_FILE))
    return {s: {"position": None, "trades": [], "wins": 0, "losses": 0, "pnl": 0.0}
            for s in SYMBOLS} | {"balance": BALANCE0}

def save_state(s):
    json.dump(s, open(STATE_FILE, "w"), indent=2)

# ── ciclo principale ──────────────────────────────────────────────────────────

log("=" * 68)
log(f"SmartVol SIM Crypto — DINAMICO (top {TOP_N} per volume 24h)")
log(f"BB({BB_PERIOD},{BB_STD}) | RSI({RSI_PERIOD}) | ATR({ATR_PERIOD}) | SL={SL_ATR}×ATR | TP={TP_ATR}×ATR")
log(f"Risk: {RISK_PCT*100:.1f}%/trade | Min R:R: {MIN_RR} | Vol min: {MIN_VOL_24H/1e9:.1f}B USDT/24h")
log("=" * 68)

SYMBOLS, vol_map = fetch_top_symbols()
log(f"Simboli attivi ({len(SYMBOLS)}): {' | '.join(SYMBOLS)}")
for s, v in vol_map.items():
    log(f"  {s:<15} vol24h={v:.1f}B")

state = load_state()
# Aggiunge nuovi simboli allo state se non presenti
for s in SYMBOLS:
    if s not in state:
        state[s] = {"position": None, "trades": [], "wins": 0, "losses": 0, "pnl": 0.0}
log(f"Balance: {state['balance']:.2f} USDT")

cycle = 0
try:
    while True:
        cycle += 1
        # Refresh lista simboli ogni REFRESH_SYMS cicli
        if cycle % REFRESH_SYMS == 0:
            new_syms, vol_map = fetch_top_symbols()
            added   = [s for s in new_syms if s not in SYMBOLS]
            removed = [s for s in SYMBOLS if s not in new_syms]
            SYMBOLS[:] = new_syms
            for s in added:
                if s not in state:
                    state[s] = {"position": None, "trades": [], "wins": 0, "losses": 0, "pnl": 0.0}
            if added or removed:
                log(f"[REFRESH] +{added} -{removed}")

        log(f"── scan {datetime.now().strftime('%H:%M')} ── ciclo {cycle} ── bal={state['balance']:.2f}$")

        for sym in SYMBOLS:
            try:
                klines  = get_klines(sym, limit=80)
                closes  = [float(k[4]) for k in klines]
                price   = closes[-1]
                cur_atr = atr(klines)
                vr      = vol_ratio(klines)
                cur_rsi = rsi(closes)
                bb_lo, bb_mid, bb_hi = bollinger(closes)

                sl_dist = SL_ATR * cur_atr
                tp_dist = TP_ATR * cur_atr
                st      = state[sym]
                pos     = st["position"]

                # ── gestione posizione aperta ────────────────────────────────
                if pos:
                    side = pos["side"]
                    pnl  = (price - pos["entry"]) * pos["qty"] if side == "LONG" \
                           else (pos["entry"] - price) * pos["qty"]

                    # trailing: sposta SL a breakeven quando PnL > 1×ATR
                    be_trigger = cur_atr
                    if not pos.get("trail") and abs(pnl / pos["qty"]) > be_trigger:
                        pos["sl"] = pos["entry"]
                        pos["trail"] = True
                        log(f"TRAIL → SL breakeven {pos['entry']:.4f}", sym)
                        save_state(state)

                    # check TP
                    tp_hit = (side == "LONG" and price >= pos["tp"]) or \
                             (side == "SHORT" and price <= pos["tp"])
                    sl_hit = (side == "LONG" and price <= pos["sl"]) or \
                             (side == "SHORT" and price >= pos["sl"])

                    log(f"[{side}] entry={pos['entry']:.4f} now={price:.4f} "
                        f"SL={pos['sl']:.4f} TP={pos['tp']:.4f} PnL={pnl:+.2f}$", sym)

                    if tp_hit:
                        exit_price = pos["tp"]
                        real_pnl = (exit_price - pos["entry"]) * pos["qty"] if side == "LONG" \
                                   else (pos["entry"] - exit_price) * pos["qty"]
                        st["pnl"] += real_pnl; state["balance"] += real_pnl
                        st["wins"] += 1; st["position"] = None
                        st["trades"].append({"side": side, "entry": pos["entry"],
                            "exit": exit_price, "pnl": round(real_pnl,2), "result": "TP"})
                        log(f"✅ TP +{real_pnl:.2f}$ | bal={state['balance']:.2f} | W{st['wins']}L{st['losses']}", sym)
                    elif sl_hit:
                        # capped allo stop esatto: evita di contabilizzare l'overshoot
                        # del prezzo accumulato tra un check (60s) e l'altro come se fosse
                        # tutto perdita — un vero ordine stop sull'EA esegue vicino al livello SL.
                        exit_price = pos["sl"]
                        real_pnl = (exit_price - pos["entry"]) * pos["qty"] if side == "LONG" \
                                   else (pos["entry"] - exit_price) * pos["qty"]
                        st["pnl"] += real_pnl; state["balance"] += real_pnl
                        st["losses"] += 1; st["position"] = None
                        st["trades"].append({"side": side, "entry": pos["entry"],
                            "exit": exit_price, "pnl": round(real_pnl,2), "result": "SL"})
                        log(f"❌ SL {real_pnl:.2f}$ | bal={state['balance']:.2f} | W{st['wins']}L{st['losses']}", sym)

                # ── cerca segnale ────────────────────────────────────────────
                else:
                    risk_usdt = state["balance"] * RISK_PCT
                    signal = None

                    if price < bb_lo and cur_rsi < 35 and vr >= VOL_RATIO:
                        signal = "LONG"
                        sl  = price - sl_dist
                        tp  = price + tp_dist
                    elif price > bb_hi and cur_rsi > 65 and vr >= VOL_RATIO:
                        signal = "SHORT"
                        sl  = price + sl_dist
                        tp  = price - tp_dist

                    if signal:
                        rr = tp_dist / sl_dist if sl_dist > 0 else 0
                        if rr < MIN_RR:
                            log(f"SKIP {signal} R:R={rr:.2f}<{MIN_RR}", sym)
                        else:
                            qty = risk_usdt / sl_dist
                            log(f"🟢 {signal} entry={price:.4f} SL={sl:.4f} TP={tp:.4f} "
                                f"R:R={rr:.2f} qty={qty:.4f} rischio={risk_usdt:.2f}$", sym)
                            st["position"] = {
                                "side": signal, "entry": price,
                                "sl": sl, "tp": tp, "qty": qty,
                                "rr": round(rr, 2), "trail": False
                            }
                    else:
                        log(f"price={price:.4f} BB[{bb_lo:.4f}|{bb_mid:.4f}|{bb_hi:.4f}] "
                            f"RSI={cur_rsi:.1f} ATR={cur_atr:.4f} vol×{vr:.2f}", sym)

            except Exception as e:
                log(f"ERRORE: {e}", sym)

        save_state(state)
        time.sleep(TF_SLEEP)

except KeyboardInterrupt:
    log("=" * 68)
    log("SmartVol SIM fermato.")
    log(f"Balance finale: {state['balance']:.2f} USDT")
    for s in SYMBOLS:
        st = state[s]
        log(f"  {s}: pnl={st['pnl']:+.2f} | W:{st['wins']} L:{st['losses']} | trades:{len(st['trades'])}")
    save_state(state)
