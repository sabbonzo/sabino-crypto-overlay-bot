# © Sabino Gervasio — Risk Overlay: volatilità+ciclo, news gate, sizing adattivo con profit-lock 50/25
# Applicabile SOLO a simboli con edge netto positivo confermato dopo commissioni
# (backtest 1m 21gg: SOXLUSDT, HYPEUSDT, SKHYNIXUSDT, ZECUSDT, WLDUSDT, SYNUSDT).
import sys
import json
import math
import statistics
import urllib.request
import urllib.parse
from pathlib import Path
from defusedxml import ElementTree as ET
from datetime import datetime, timezone
DATA_DIR = Path(__file__).resolve().parent

try:
    from llm_client import chat as _llm_chat
except Exception:
    _llm_chat = None

SCOUT_PRED_FILE = (DATA_DIR / "news_scout_predictions.json")
SCOUT_DECAY_TAU_DAYS = {"breve": 1.5, "media": 4.0, "lunga": 12.0}


# ── 1) Volatilità giorno precedente proiettata sul trend, scontata dal ciclo ──────

def volatility_cycle_score(klines_24h, day_of_week_history=None, now=None):
    """Stima la volatilità del giorno precedente (ATR sulle barre fornite) e la
    proietta sul trend in corso, ma la pesa contro uno score stagionale per
    giorno-della-settimana: un trend può sembrare forte oggi ma se storicamente
    QUESTO giorno della settimana tende a invertire/calare indipendentemente dal
    trend recente, la confidenza va abbassata, non ignorata.

    klines_24h: lista di kline Binance (almeno ~24h di barre, qualsiasi timeframe)
    day_of_week_history: dict opzionale {0..6 (Mon=0): avg_return_quel_giorno}
                          calcolato su storico più lungo. Se None, nessuno sconto
                          stagionale (multiplier resta solo trend/vol-based).
    Ritorna: multiplier (0.4 - 1.6) da applicare alla confidenza/size del segnale.
    """
    if not klines_24h or len(klines_24h) < 5:
        return 1.0

    closes = [float(k[4]) for k in klines_24h]
    highs  = [float(k[2]) for k in klines_24h]
    lows   = [float(k[3]) for k in klines_24h]

    # ATR grezzo come proxy di volatilità del periodo fornito ("ieri")
    trs = [max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1]))
           for i in range(1, len(closes))]
    vol_prev = statistics.mean(trs) if trs else 0.0
    avg_price = statistics.mean(closes)
    vol_pct = (vol_prev / avg_price) if avg_price else 0.0

    # Trend: pendenza relativa primo->ultimo sulla finestra fornita
    trend_pct = (closes[-1] - closes[0]) / closes[0] if closes[0] else 0.0
    trend_aligned_strength = min(abs(trend_pct) / max(vol_pct, 1e-9), 3.0)  # capped

    # Base multiplier: trend forte rispetto alla propria volatilità -> piu' fiducia
    base = 1.0 + 0.15 * trend_aligned_strength  # 1.0 .. 1.45

    # Sconto stagionale (ciclo): se lo storico per questo giorno-settimana e'
    # sistematicamente debole/negativo, scontiamo la confidenza anche se il
    # trend attuale sembra buono (es. "settimo giorno il mercato cade comunque").
    seasonal_mult = 1.0
    if day_of_week_history:
        ref_dt = now or datetime.now(timezone.utc)
        wd = ref_dt.weekday()
        day_avg = day_of_week_history.get(wd)
        if day_avg is not None:
            # giorno storicamente negativo/debole -> sconto fino a 0.6x
            # giorno storicamente forte -> bonus fino a 1.15x
            seasonal_mult = max(0.6, min(1.15, 1.0 + day_avg * 5))

    return round(max(0.4, min(1.6, base * seasonal_mult)), 3)


# ── 2) News sentiment gate — Cointelegraph come fonte ufficiale/valida ────────────
# Accettabile il delay di qualche minuto: l'influenza di mercato ha lo stesso ritardo.

SENTIMENT_CACHE_FILE = (DATA_DIR / "news_sentiment_cache.json")

# Tag Cointelegraph noti per i simboli tradati (base senza USDT/USDC).
# Dove non esiste un tag dedicato (xStock/Hyperliquid/Syn) si cade sul fallback Google News.
COINTELEGRAPH_TAGS = {
    "BTC": "bitcoin", "ETH": "ethereum", "SOL": "solana", "ZEC": "zcash",
    "WLD": "worldcoin", "XRP": "xrp", "DOGE": "dogecoin", "BNB": "bnb",
}


def _fetch_cointelegraph(base, max_items=6, timeout=8):
    """Fonte ufficiale/valida indicata dall'utente. Usa il tag dedicato se esiste."""
    tag = COINTELEGRAPH_TAGS.get(base.upper())
    if not tag:
        return []
    url = f"https://cointelegraph.com/rss/tag/{tag}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
        root = ET.fromstring(data)
        titles = [item.findtext("title") for item in root.iter("item")]
        return [t for t in titles if t][:max_items]
    except Exception:
        return []


def _fetch_headlines(query, max_items=6, timeout=8):
    """Fallback Google News RSS, usato solo se Cointelegraph non ha un tag per il simbolo."""
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(query)}&hl=en-US&gl=US&ceid=US:en"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
        root = ET.fromstring(data)
        titles = [item.findtext("title") for item in root.iter("item")]
        return [t for t in titles if t][:max_items]
    except Exception:
        return []


def _save_sentiment_cache(symbol, sentiment, source, headlines):
    try:
        cache = {}
        if SENTIMENT_CACHE_FILE.exists():
            cache = json.loads(SENTIMENT_CACHE_FILE.read_text(encoding="utf-8"))
        cache[symbol] = {
            "sentiment": sentiment,
            "direction": "up" if sentiment > 0.1 else "down" if sentiment < -0.1 else "flat",
            "source": source,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "headlines": headlines[:3],
        }
        SENTIMENT_CACHE_FILE.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    except Exception:
        pass  # la cache e' solo per la UI, non deve mai bloccare il trading


def news_sentiment_gate(symbol):
    """Ritorna (sentiment, headlines). sentiment in [-1, +1]. Priorita' a Cointelegraph
    (fonte ufficiale indicata) quando esiste un tag dedicato al simbolo, altrimenti
    fallback su Google News. In caso di qualsiasi errore (rete, LLM assente) ritorna
    sentiment neutro e NON blocca mai il trading per un guasto esterno."""
    base = symbol.replace("USDT", "").replace("USDC", "")
    headlines = _fetch_cointelegraph(base)
    source = "cointelegraph"
    if not headlines:
        headlines = _fetch_headlines(f"{base} crypto")
        source = "google_news"

    if not headlines or _llm_chat is None:
        _save_sentiment_cache(symbol, 0.0, source, headlines)
        return 0.0, headlines

    joined = "\n".join(f"- {h}" for h in headlines)
    prompt = (
        f"Notizie recenti su {base} (criptovaluta), fonte {source}:\n{joined}\n\n"
        "Rispondi SOLO con un numero decimale tra -1.00 (notizie molto negative "
        "per il prezzo) e +1.00 (molto positive). Nessun testo, solo il numero."
    )
    try:
        out, _prov = _llm_chat(
            "Sei un analista di sentiment di mercato crypto. Rispondi solo col numero richiesto.",
            prompt, temperature=0.2, max_tokens=10, collapse=True,
        )
        val = float("".join(c for c in out.strip().split()[0] if c.isdigit() or c in ".-"))
        val = max(-1.0, min(1.0, val))
        _save_sentiment_cache(symbol, val, source, headlines)
        return val, headlines
    except Exception:
        _save_sentiment_cache(symbol, 0.0, source, headlines)
        return 0.0, headlines


def news_allows_trade(symbol, side, veto_threshold=0.5):
    """side: 'LONG' o 'SHORT'. Veta solo se il sentiment e' fortemente CONTRARIO
    alla direzione del segnale — non richiede conferma, solo assenza di forte
    contraria (regola: il gate filtra il peggio, non certifica il meglio)."""
    sentiment, headlines = news_sentiment_gate(symbol)
    if side == "LONG" and sentiment <= -veto_threshold:
        return False, sentiment, headlines
    if side == "SHORT" and sentiment >= veto_threshold:
        return False, sentiment, headlines
    return True, sentiment, headlines


# ── 3) Sizing adattivo (Kelly frazionario light) + profit-lock ratchet 50/25 ──────

def init_overlay_state(state):
    """Inizializza i campi overlay nello state persistito, se assenti."""
    state.setdefault("equity_high_water_mark", 1000.0)
    state.setdefault("locked_reserve", 0.0)
    state.setdefault("loss_buffer", 0.0)
    return state


def update_profit_lock(state, current_balance):
    """Ratchet 50/25: ad ogni NUOVO massimo di equity, blocca il 50% del guadagno
    incrementale (intoccabile per il sizing). Di quel 50% bloccato, un quarto
    (=12.5% dell'incremento totale) resta liquido in loss_buffer, utilizzabile
    per assorbire/ammortizzare stop loss futuri; il resto (37.5% dell'incremento)
    e' bloccato in modo permanente. Il capitale tradeable e' balance - locked_reserve."""
    init_overlay_state(state)
    hwm = state["equity_high_water_mark"]
    if current_balance > hwm:
        increment = current_balance - hwm
        to_lock = increment * 0.5
        to_buffer = to_lock * 0.25       # = 12.5% dell'incremento, liquido
        to_permanent = to_lock * 0.75    # = 37.5% dell'incremento, intoccabile
        state["locked_reserve"] += to_permanent + to_buffer
        state["loss_buffer"] += to_buffer
        state["equity_high_water_mark"] = current_balance
    return state


def tradeable_balance(state, current_balance):
    init_overlay_state(state)
    return max(0.0, current_balance - state["locked_reserve"])


def adaptive_position_size(state, current_balance, base_risk_pct, recent_trades, min_sample=10):
    """Aumenta risk_pct quando: (a) il win rate recente (ultimi N trade) supera
    la baseline storica attesa (~28% per questa famiglia di strategie), E
    (b) l'equity e' a un nuovo massimo (il "lo senti, il mercato lo conferma").
    Il sizing si applica SEMPRE sul tradeable_balance, non sul balance totale,
    cosi' il profit-lock e' davvero al riparo dal rischio di trade futuri."""
    update_profit_lock(state, current_balance)
    tb = tradeable_balance(state, current_balance)

    risk_pct = base_risk_pct
    if len(recent_trades) >= min_sample:
        sample = recent_trades[-min_sample:]
        wins = sum(1 for t in sample if t.get("result") == "TP")
        wr = wins / len(sample)
        at_new_high = current_balance >= state["equity_high_water_mark"]
        if wr > 0.32 and at_new_high:
            # scala fino a 1.6x il rischio base, mai oltre, mai senza entrambe le condizioni
            risk_pct = min(base_risk_pct * 1.6, base_risk_pct * (1 + (wr - 0.28) * 3))

    risk_usdt = tb * risk_pct
    return risk_usdt, risk_pct, tb


# ── 4) Scout modifier — collega news_scout.py al sizing, influenza CAPPATA ────────
# ATTENZIONE: lo scout (correlazioni indirette notizia->moneta) non e' ancora
# validato su dati reali (0 predizioni verificate al momento della scrittura).
# Per questo l'influenza qui e' deliberatamente limitata (0.6x - 1.3x), mai un
# override totale: un segnale speculativo non deve mai dominare il sizing.

def _decay_weight(pred, now=None):
    """Peso 0..1 della predizione al tempo 'now': rampa lineare start->peak,
    poi decadimento esponenziale dopo il picco (stesso modello di news_scout.py)."""
    now = now or datetime.now(timezone.utc)
    try:
        start = datetime.fromisoformat(pred["impact_start"])
        peak  = datetime.fromisoformat(pred["impact_peak"])
        end   = datetime.fromisoformat(pred["impact_end"])
    except Exception:
        return 0.0
    if now < start or now > end:
        return 0.0
    if now <= peak:
        span = (peak - start).total_seconds()
        return (now - start).total_seconds() / span if span > 0 else 1.0
    tau_days = SCOUT_DECAY_TAU_DAYS.get(pred.get("horizon", "media"), SCOUT_DECAY_TAU_DAYS["media"])
    tau_sec = tau_days * 86400
    elapsed = (now - peak).total_seconds()
    return math.exp(-elapsed / tau_sec)


def scout_modifier(symbol, side, max_boost=1.3, min_cut=0.6):
    """Legge news_scout_predictions.json, trova predizioni attive per 'symbol'
    nella loro finestra temporale, e calcola un moltiplicatore di size pesato da
    confidence x decadimento. side='LONG'/'SHORT' -> 'up'/'down' coerenti = boost,
    opposti = riduzione. Nessuna predizione attiva o file assente -> 1.0 (neutro,
    non blocca mai per assenza di dati, fail-safe come gli altri gate)."""
    base = symbol.replace("USDT", "").replace("USDC", "")
    want_dir = "up" if side == "LONG" else "down"
    opp_dir = "down" if side == "LONG" else "up"

    if not SCOUT_PRED_FILE.exists():
        return 1.0, []

    try:
        preds = json.loads(SCOUT_PRED_FILE.read_text(encoding="utf-8"))
    except Exception:
        return 1.0, []

    now = datetime.now(timezone.utc)
    matched = []
    net_score = 0.0
    for p in preds:
        if p.get("symbol") != base:
            continue
        w = _decay_weight(p, now)
        if w <= 0:
            continue
        conf = float(p.get("confidence", 0.0))
        signed = conf * w * (1 if p.get("direction") == want_dir else -1 if p.get("direction") == opp_dir else 0)
        if signed != 0:
            net_score += signed
            matched.append({**p, "weight_now": round(w, 3)})

    if not matched:
        return 1.0, []

    # net_score in teoria [-1,+1] (clip per sicurezza) -> multiplier in [min_cut, max_boost]
    net_score = max(-1.0, min(1.0, net_score))
    if net_score >= 0:
        mult = 1.0 + net_score * (max_boost - 1.0)
    else:
        mult = 1.0 + net_score * (1.0 - min_cut)
    return round(mult, 3), matched
