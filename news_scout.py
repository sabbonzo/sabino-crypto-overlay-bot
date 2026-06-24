# © Sabino Gervasio — News Scout: correlazioni indirette notizia->moneta, SOLO osservativo
"""
Legge notizie "innocenti" (NON crypto-specifiche: persone, aziende, eventi macro)
e chiede all'LLM se c'e' una correlazione INDIRETTA plausibile con una delle monete
tracciate — es. "Musk userà Binance per le sue operazioni" -> BNB.

Per ogni correlazione trovata stima, come una ricerca-obiettivo Excel:
  - data di INIZIO effetto (ora, o una data futura se la notizia descrive un evento futuro)
  - data di FINE effetto, via decadimento: l'impatto e' modellato come un impulso che
    sale, picca, poi decade esponenzialmente. "Fine" = quando l'effetto residuo scende
    al 25% del picco (cioe' e' decaduto per il 75% — la "terza coda" descritta).
    t_fine = t_picco + tau * ln(4),  tau = emivita di decadimento (default per tipo notizia)

NON tocca il sizing o le entry dei robot live (sim_crypto_*.py). Scrive solo
predizioni in news_scout_log.json — fase di osservazione/calibrazione, non operativa.
Si collegherà ai robot live solo dopo aver verificato che le previsioni si avverano.
"""
import sys, json, time, math
import urllib.request, urllib.parse
from pathlib import Path
from datetime import datetime, timedelta, timezone
from defusedxml import ElementTree as ET
DATA_DIR = Path(__file__).resolve().parent

try:
    from llm_client import chat as _llm_chat
except Exception:
    _llm_chat = None

LOG_FILE   = DATA_DIR / "news_scout_log.txt"
PRED_FILE  = DATA_DIR / "news_scout_predictions.json"
SCAN_EVERY = 1800  # 30 minuti: notizie "innocenti" non servono polling al secondo

# Entità/temi ad ampio raggio la cui copertura mediatica spesso precede mosse
# indirette su crypto specifiche. Lista di partenza, ampliabile.
WATCH_ENTITIES = [
    "Elon Musk", "Donald Trump", "Federal Reserve interest rate",
    "Tesla", "SpaceX", "BlackRock", "MicroStrategy", "Coinbase listing",
    "China regulation technology", "SEC crypto",
]

# Monete tracciate per cui cerchiamo correlazioni indirette (coerente coi robot live
# + alcuni major che restano interessanti per questo tipo di segnale anche se esclusi
# dal momentum 1m per le commissioni — qui il ragionamento è su scala diversa, non 1m).
TRACKED_SYMBOLS = ["BTC", "ETH", "BNB", "SOL", "DOGE", "SOXL", "HYPE", "SKHYNIX", "ZEC", "WLD", "SYN"]

# Emivita di decadimento di default per categoria di impatto stimato (giorni)
DECAY_TAU_DAYS = {"breve": 1.5, "media": 4.0, "lunga": 12.0}


def log(msg):
    ts = datetime.now().strftime("[%Y-%m-%d %H:%M:%S]")
    line = f"{ts} {msg}"
    print(line)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def fetch_headlines(query, max_items=8, timeout=10):
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(query)}&hl=en-US&gl=US&ceid=US:en"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
        root = ET.fromstring(data)
        items = []
        for item in root.iter("item"):
            title = item.findtext("title")
            pub = item.findtext("pubDate")
            if title:
                items.append({"title": title, "pubDate": pub})
        return items[:max_items]
    except Exception as e:
        log(f"  ERRORE fetch '{query}': {e}")
        return []


def correlate_headline(headline_title, entity):
    """Chiede all'LLM se questa notizia ha una correlazione INDIRETTA plausibile
    con una delle TRACKED_SYMBOLS. Ritorna lista di dict predizione, o []."""
    if _llm_chat is None:
        return []

    symbols_str = ", ".join(TRACKED_SYMBOLS)
    prompt = (
        f"Notizia: \"{headline_title}\"\n"
        f"Entità/tema monitorato: {entity}\n\n"
        f"Monete tracciate: {symbols_str}\n\n"
        "Questa notizia NON è direttamente di crypto. Esiste una correlazione INDIRETTA "
        "plausibile (anche speculativa, 2+ passi logici) con una di queste monete? "
        "Esempio di ragionamento valido: 'persona X adotterà piattaforma Y per le sue "
        "operazioni' -> il token nativo di Y ne beneficia.\n\n"
        "Se SI, rispondi in JSON con UNA RIGA per ogni moneta coinvolta, formato esatto:\n"
        '{"symbol": "BNB", "direction": "up", "confidence": 0.0-1.0, '
        '"impact_horizon": "breve|media|lunga", "reasoning": "una frase breve"}\n'
        "Se NO o la correlazione è troppo debole/inventata, rispondi esattamente: NONE\n"
        "Rispondi SOLO con JSON valido (uno o più oggetti, uno per riga) oppure NONE, nessun altro testo."
    )
    try:
        out, _prov = _llm_chat(
            "Sei un analista che valuta correlazioni indirette notizia->mercato crypto. "
            "Sei scettico di default: la maggior parte delle notizie NON ha correlazione reale. "
            "Rispondi SOLO nel formato richiesto.",
            prompt, temperature=0.3, max_tokens=300, collapse=False,
        )
    except Exception as e:
        log(f"  LLM errore: {e}")
        return []

    if not out or out.strip().upper() == "NONE":
        return []

    preds = []
    for line in out.strip().splitlines():
        line = line.strip()
        if not line or line.upper() == "NONE":
            continue
        try:
            d = json.loads(line)
            if d.get("symbol") in TRACKED_SYMBOLS and d.get("direction") in ("up", "down"):
                preds.append(d)
        except Exception:
            continue
    return preds


def compute_impact_window(horizon, start=None):
    """Ricerca-obiettivo: dato l'orizzonte stimato (breve/media/lunga), calcola
    inizio e fine effetto. Fine = picco + tau*ln(4) (decaduto al 75%, 25% residuo)."""
    start = start or datetime.now(timezone.utc)
    tau = DECAY_TAU_DAYS.get(horizon, DECAY_TAU_DAYS["media"])
    peak = start + timedelta(hours=2)  # il picco non e' istantaneo: assorbimento mercato
    end = peak + timedelta(days=tau * math.log(4))
    return start, peak, end


def load_predictions():
    p = Path(PRED_FILE)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return []


def save_predictions(preds):
    Path(PRED_FILE).write_text(json.dumps(preds, indent=2, default=str), encoding="utf-8")


def main():
    log("=" * 70)
    log("News Scout — correlazioni indirette (SOLO OSSERVATIVO, non collegato ai robot live)")
    log(f"Entità monitorate ({len(WATCH_ENTITIES)}): {', '.join(WATCH_ENTITIES)}")
    log(f"Monete tracciate: {', '.join(TRACKED_SYMBOLS)}")
    log("=" * 70)

    predictions = load_predictions()
    seen_titles = {p["headline"] for p in predictions}

    try:
        while True:
            for entity in WATCH_ENTITIES:
                heads = fetch_headlines(entity)
                for h in heads:
                    if h["title"] in seen_titles:
                        continue
                    seen_titles.add(h["title"])
                    preds = correlate_headline(h["title"], entity)
                    for p in preds:
                        start, peak, end = compute_impact_window(p.get("impact_horizon", "media"))
                        record = {
                            "found_at": datetime.now(timezone.utc).isoformat(),
                            "entity": entity,
                            "headline": h["title"],
                            "symbol": p["symbol"],
                            "direction": p["direction"],
                            "confidence": p.get("confidence", 0.0),
                            "horizon": p.get("impact_horizon", "media"),
                            "reasoning": p.get("reasoning", ""),
                            "impact_start": start.isoformat(),
                            "impact_peak": peak.isoformat(),
                            "impact_end": end.isoformat(),
                            "verified": None,  # da riempire in retrospettiva confrontando col prezzo
                        }
                        predictions.append(record)
                        log(f"[PREDIZIONE] {p['symbol']} {p['direction'].upper()} "
                            f"conf={p.get('confidence',0):.2f} | \"{h['title'][:70]}\" "
                            f"| finestra {start:%d/%m %H:%M} -> {end:%d/%m %H:%M}")
                save_predictions(predictions)
                time.sleep(2)  # cortesia tra entità
            log(f"-- ciclo completo, {len(predictions)} predizioni totali in archivio. "
                f"Prossimo giro in {SCAN_EVERY//60} min --")
            time.sleep(SCAN_EVERY)
    except KeyboardInterrupt:
        log("News Scout fermato.")
        save_predictions(predictions)


if __name__ == "__main__":
    main()
