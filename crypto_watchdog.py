# © Sabino Gervasio — Watchdog stack crypto: auto-riavvia ciò che cade, senza bisogno di supervisione
"""
Controlla ogni 5 minuti che siano vivi (processo attivo + log recente, non solo
processo zombie):
  - sim_crypto_vol.py        (reversion, log entro 10 min)
  - sim_crypto_momentum.py   (momentum+overlay, log entro 10 min)
  - news_scout.py            (scan ogni 30 min, log entro 40 min)
  - crypto_dashboard_server.py (HTTP check porta 8778)

Se uno e' morto/muto, lo riavvia nella stessa finestra cmd con lo stesso titolo.
Uso:
    python crypto_watchdog.py            # loop continuo (ogni 5 min)
    python crypto_watchdog.py --once     # un solo controllo, poi esce
"""
import sys, subprocess, time, json, os
import urllib.request
import psutil
from pathlib import Path
from datetime import datetime, timedelta

sys.stdout.reconfigure(encoding="utf-8")

BASE   = Path(__file__).resolve().parent
PYTHON = Path(sys.executable)
LOG_FILE = BASE / "crypto_watchdog.log"
CHECK_EVERY = 300  # 5 minuti

SERVICES = [
    {"name": "REVERSION",  "script": "sim_crypto_vol.py",       "log": "sim_crypto_log.txt",   "max_silence_min": 10, "title": "SIM_CRYPTO_REVERSION"},
    {"name": "MOMENTUM",   "script": "sim_crypto_momentum.py",  "log": "sim_momentum_log.txt", "max_silence_min": 10, "title": "SIM_CRYPTO_MOMENTUM_OVERLAY"},
    {"name": "NEWS_SCOUT", "script": "news_scout.py",           "log": "news_scout_log.txt",   "max_silence_min": 40, "title": "NEWS_SCOUT"},
]


def log(msg):
    ts = datetime.now().strftime("[%Y-%m-%d %H:%M:%S]")
    line = f"{ts} {msg}"
    print(line)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def log_is_fresh(log_path: Path, max_silence_min: int) -> bool:
    if not log_path.exists():
        return False
    age_min = (time.time() - log_path.stat().st_mtime) / 60
    return age_min <= max_silence_min


def is_process_running(script_name: str) -> bool:
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            cmdline = p.info["cmdline"] or []
            if any(script_name in part for part in cmdline):
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


def restart_service(svc):
    subprocess.Popen(
        ["cmd", "/k", f"title {svc['title']} && {PYTHON} {svc['script']}"],
        cwd=str(BASE), creationflags=subprocess.CREATE_NEW_CONSOLE
    )
    log(f"  -> RIAVVIATO {svc['name']} ({svc['script']})")


def check_dashboard():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8778/api/state", timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


def restart_dashboard():
    subprocess.Popen(
        ["cmd", "/k", "title CRYPTO_DASHBOARD && " + str(PYTHON) + " crypto_dashboard_server.py"],
        cwd=str(BASE), creationflags=subprocess.CREATE_NEW_CONSOLE
    )
    log("  -> RIAVVIATA dashboard (porta 8778)")


def run_check():
    log("--- check ---")
    for svc in SERVICES:
        running = is_process_running(svc["script"])
        fresh = log_is_fresh(BASE / svc["log"], svc["max_silence_min"])
        ok = running and fresh
        status = "OK" if ok else ("PROCESSO MORTO" if not running else "MUTO (log vecchio, possibile hang)")
        log(f"  {svc['name']:<12} {status}")
        if not ok:
            restart_service(svc)

    dash_ok = check_dashboard()
    log(f"  {'DASHBOARD':<12} {'OK' if dash_ok else 'NON RISPONDE'}")
    if not dash_ok:
        restart_dashboard()


if __name__ == "__main__":
    once = "--once" in sys.argv
    log("=" * 60)
    log("Crypto Watchdog avviato" + (" (single check)" if once else f" (loop ogni {CHECK_EVERY}s)"))
    log("=" * 60)
    if once:
        run_check()
    else:
        while True:
            run_check()
            time.sleep(CHECK_EVERY)
