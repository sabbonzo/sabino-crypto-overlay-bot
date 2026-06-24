from pathlib import Path
DATA_DIR = Path(__file__).resolve().parent
# © Sabino Gervasio — SmartMomentum Paper Trader — Binance Futures, 15m
"""
Anti-caso di sim_crypto_vol.py (mean reversion). Segnale invertito:

  SEGNALE LONG (continuazione breakout):
    prezzo > BB_upper  AND  RSI > 65  AND  vol_ratio > 1.2
  SEGNALE SHORT (continuazione breakdown):
    prezzo < BB_lower  AND  RSI < 35  AND  vol_ratio > 1.2

  SL          : entry ± 1.5 × ATR
  TP          : entry ± 2.5 × ATR   (R:R = 1.67 : 1)
  TRAIL       : quando PnL > 1×ATR → SL a breakeven
  RISK        : base 0.5% del balance, scalato da risk_overlay.py (vedi sotto)
  MIN R:R     : 1.5
  Uscite SL/TP cappate al livello esatto.

  Universo RISTRETTO a VALIDATED_SYMBOLS: simboli con edge netto positivo
  confermato dopo commissioni taker reali Binance Futures (backtest 1m, 21gg,
  vedi backtest_momentum_1m_fees_result.json). I major liquidi (BTC/ETH/SOL/
  XRP/DOGE) hanno edge lordo enorme ma lo perdono TUTTO in commissioni —
  esclusi di proposito, non per dimenticanza.

  risk_overlay.py applica 3 livelli prima di ogni entrata:
   1) news_allows_trade — veta se il sentiment recente e' fortemente contrario
   2) volatility_cycle_score — scala la size sul rapporto trend/volatilita'
      (lo sconto stagionale per giorno-settimana richiede ancora uno storico
      lungo non collegato qui: resta neutro finche' non lo alimentiamo)
   3) adaptive_position_size — Kelly frazionario leggero su win-rate recente +
      profit-lock ratchet 50/25 sull'equity totale (state["balance"])
"""
import requests, time, json, os, sys
import statistics
from datetime import datetime

sys.path.insert(0, os.path.dirname(__file__))
import risk_overlay as ro

# Simboli con edge NETTO positivo confermato dopo commissioni reali Binance Futures
# (backtest 1m, 21 giorni, taker fee 0.04%/lato — vedi backtest_momentum_1m_fees_result.json).
# I major liquidi (BTC/ETH/SOL/XRP/DOGE) e gli xStock piu' "efficienti" (SPCX/MU/SNDK/CL)
# perdono dopo commissioni nonostante l'edge lordo enorme: l'attrito li mangia tutti.
VALIDATED_SYMBOLS = {"SOXLUSDT", "HYPEUSDT", "SKHYNIXUSDT", "ZECUSDT", "WLDUSDT", "SYNUSDT"}
# ZECUSDC/WLDUSDC: backtest positivo (+1259$/+1754$) ma volume 24h reale troppo sottile
# (41.7M / 22.6M, vs soglia minima 150M) — il backtest non modella lo spread bid-ask,
# su un book così magro l'edge "di carta" probabilmente non sopravvive allo spread reale.
# Escluse di proposito dal live finche' non ho un modo di stimare lo spread vero.

BASE          = "https://fapi.binance.com/fapi/v1"
BALANCE0      = 1_000.0
RISK_PCT      = 0.005
BB_PERIOD     = 20
BB_STD        = 2.0
RSI_PERIOD    = 14
ATR_PERIOD    = 14
SL_ATR        = 1.5
TP_ATR        = 2.5
MIN_RR        = 1.5
VOL_RATIO     = 1.2
MIN_VOL_24H   = 1.5e8  # abbassato: SYNUSDT/WLDUSDT (i migliori netti) girano sui 0.40B
TOP_N         = 12
REFRESH_SYMS  = 240
INTERVAL      = "15m"
TF_SLEEP      = 60

SKIP_TOKENS   = ["USDC","BUSD","TUSD","FDUSD","WBTC"]
SKIP_EXACT    = {"XAUUSDT","XAGUSDT","BTCDOMUSDT"}

LOG_FILE   = DATA_DIR / "sim_momentum_log.txt"
STATE_FILE = DATA_DIR / "sim_momentum_state.json"

def fetch_top_symbols():
    """Universo fisso = VALIDATED_SYMBOLS (edge netto positivo confermato dopo
    commissioni). Non si segue piu' il ranking volume 24h per la SELEZIONE —
    serve solo a scartare un simbolo se diventa troppo illiquido (rischio reale,
    non backtest) e per il logging volumi."""
    r = requests.get(f"{BASE}/ticker/24hr", timeout=10).json()
    by_sym = {x["symbol"]: x for x in r}
    syms, vols = [], {}
    for sym in VALIDATED_SYMBOLS:
        x = by_sym.get(sym)
        if not x:
            continue
        v = float(x["quoteVolume"])
        if v < MIN_VOL_24H:
            log(f"[SKIP] {sym} sotto soglia liquidita' (vol24h={v/1e9:.2f}B)")
            continue
        syms.append(sym)
        vols[sym] = v / 1e9
    return syms, vols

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

def load_state():
    if os.path.exists(STATE_FILE):
        return json.load(open(STATE_FILE))
    return {s: {"position": None, "trades": [], "wins": 0, "losses": 0, "pnl": 0.0}
            for s in SYMBOLS} | {"balance": BALANCE0}

def save_state(s):
    json.dump(s, open(STATE_FILE, "w"), indent=2)

log("=" * 68)
log("SmartMomentum SIM Crypto — ANTI-CASO breakout/continuazione (top per volume 24h)")
log(f"BB({BB_PERIOD},{BB_STD}) | RSI({RSI_PERIOD}) | ATR({ATR_PERIOD}) | SL={SL_ATR}xATR | TP={TP_ATR}xATR")
log(f"Risk: {RISK_PCT*100:.1f}%/trade | Min R:R: {MIN_RR}")
log("=" * 68)

SYMBOLS, vol_map = fetch_top_symbols()
log(f"Simboli attivi ({len(SYMBOLS)}): {' | '.join(SYMBOLS)}")

state = load_state()
for s in SYMBOLS:
    if s not in state:
        state[s] = {"position": None, "trades": [], "wins": 0, "losses": 0, "pnl": 0.0}
log(f"Balance: {state['balance']:.2f} USDT")

cycle = 0
try:
    while True:
        cycle += 1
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

        log(f"-- scan {datetime.now().strftime('%H:%M')} -- ciclo {cycle} -- bal={state['balance']:.2f}$")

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

                if pos:
                    side = pos["side"]
                    pnl  = (price - pos["entry"]) * pos["qty"] if side == "LONG" \
                           else (pos["entry"] - price) * pos["qty"]

                    be_trigger = cur_atr
                    if not pos.get("trail") and abs(pnl / pos["qty"]) > be_trigger:
                        pos["sl"] = pos["entry"]
                        pos["trail"] = True
                        log(f"TRAIL -> SL breakeven {pos['entry']:.4f}", sym)
                        save_state(state)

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
                        log(f"OK TP +{real_pnl:.2f}$ | bal={state['balance']:.2f} | W{st['wins']}L{st['losses']}", sym)
                    elif sl_hit:
                        exit_price = pos["sl"]
                        real_pnl = (exit_price - pos["entry"]) * pos["qty"] if side == "LONG" \
                                   else (pos["entry"] - exit_price) * pos["qty"]
                        st["pnl"] += real_pnl; state["balance"] += real_pnl
                        st["losses"] += 1; st["position"] = None
                        st["trades"].append({"side": side, "entry": pos["entry"],
                            "exit": exit_price, "pnl": round(real_pnl,2), "result": "SL"})
                        log(f"X SL {real_pnl:.2f}$ | bal={state['balance']:.2f} | W{st['wins']}L{st['losses']}", sym)

                else:
                    signal = None

                    # ANTI-CASO: breakout sopra BB_hi con RSI alto = continuazione (non fade)
                    if price > bb_hi and cur_rsi > 65 and vr >= VOL_RATIO:
                        signal = "LONG"
                        sl  = price - sl_dist
                        tp  = price + tp_dist
                    elif price < bb_lo and cur_rsi < 35 and vr >= VOL_RATIO:
                        signal = "SHORT"
                        sl  = price + sl_dist
                        tp  = price - tp_dist

                    if signal:
                        rr = tp_dist / sl_dist if sl_dist > 0 else 0
                        if rr < MIN_RR:
                            log(f"SKIP {signal} R:R={rr:.2f}<{MIN_RR}", sym)
                        else:
                            # News gate: veta solo se sentiment fortemente CONTRARIO al segnale
                            allow, sentiment, _heads = ro.news_allows_trade(sym, signal)
                            if not allow:
                                log(f"VETO news {signal} sentiment={sentiment:+.2f} — segnale scartato", sym)
                            else:
                                # Volatilita'+ciclo: multiplier sulla confidenza/size (no seasonal
                                # storico ancora collegato — richiede serie lunga per giorno-settimana)
                                vol_mult = ro.volatility_cycle_score(klines)
                                # Profit-lock/HWM sul capitale TOTALE condiviso (state), non per
                                # singolo simbolo — il blocco 50/25 ha senso solo sull'equity vera.
                                # Il win-rate recente usato per lo scaling resta per-simbolo
                                # (e' la conferma specifica che "questo setup sta funzionando ora").
                                risk_usdt, risk_pct, tradeable = ro.adaptive_position_size(
                                    state, state["balance"], RISK_PCT, st["trades"]
                                )
                                # Scout (news_scout.py): influenza CAPPATA 0.6x-1.3x, mai dominante —
                                # segnale speculativo non ancora validato su dati reali.
                                scout_mult, scout_matches = ro.scout_modifier(sym, signal)
                                risk_usdt *= vol_mult * scout_mult
                                qty = risk_usdt / sl_dist
                                log(f"GO {signal} entry={price:.4f} SL={sl:.4f} TP={tp:.4f} "
                                    f"R:R={rr:.2f} qty={qty:.4f} rischio={risk_usdt:.2f}$ "
                                    f"(risk_pct={risk_pct:.4f} vol_mult={vol_mult:.2f} "
                                    f"scout_mult={scout_mult:.2f} sentiment={sentiment:+.2f} "
                                    f"tradeable={tradeable:.2f})", sym)
                                if scout_matches:
                                    log(f"  scout match: {len(scout_matches)} predizioni attive "
                                        f"-> mult={scout_mult:.2f}", sym)
                                st["position"] = {
                                    "side": signal, "entry": price,
                                    "sl": sl, "tp": tp, "qty": qty,
                                    "rr": round(rr, 2), "trail": False
                                }
                    else:
                        log(f"price={price:.4f} BB[{bb_lo:.4f}|{bb_mid:.4f}|{bb_hi:.4f}] "
                            f"RSI={cur_rsi:.1f} ATR={cur_atr:.4f} vol x{vr:.2f}", sym)

            except Exception as e:
                log(f"ERRORE: {e}", sym)

        save_state(state)
        time.sleep(TF_SLEEP)

except KeyboardInterrupt:
    log("=" * 68)
    log("SmartMomentum SIM fermato.")
    log(f"Balance finale: {state['balance']:.2f} USDT")
    for s in SYMBOLS:
        st = state[s]
        log(f"  {s}: pnl={st['pnl']:+.2f} | W:{st['wins']} L:{st['losses']} | trades:{len(st['trades'])}")
    save_state(state)
