# © Sabino Gervasio — Dashboard live crypto sim (reversion + momentum), aggiornamento real-time
import json
import re
import time
import urllib.request
from pathlib import Path
from flask import Flask, jsonify, Response

BASE = Path(__file__).resolve().parent
REV_STATE  = BASE / "sim_crypto_state.json"
MOM_STATE  = BASE / "sim_momentum_state.json"
REV_LOG    = BASE / "sim_crypto_log.txt"
MOM_LOG    = BASE / "sim_momentum_log.txt"
SCOUT_PRED = BASE / "news_scout_predictions.json"
SENTIMENT_CACHE = BASE / "news_sentiment_cache.json"
CORRELATIONS = BASE / "correlations.json"
TOP50_DATA = BASE / "top50_graph_data.json"

app = Flask(__name__)

CLOSE_RE = re.compile(r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\].*(?:TP|SL).*bal=([\d.]+)")


def parse_equity_tail(log_path, max_points=300):
    """Ultime N chiusure (timestamp, balance) dal log — letto dalla coda per velocità."""
    if not log_path.exists():
        return []
    points = []
    # lettura efficiente: ultime ~5000 righe bastano per max_points chiusure recenti
    with open(log_path, encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()[-8000:]
    for line in lines:
        if "bal=" not in line or ("TP" not in line and "SL" not in line):
            continue
        m = CLOSE_RE.search(line)
        if m:
            points.append({"t": m.group(1), "bal": float(m.group(2))})
    return points[-max_points:]


def load_json(p):
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


@app.route("/api/state")
def api_state():
    rev = load_json(REV_STATE)
    mom = load_json(MOM_STATE)

    sentiment_cache = load_json(SENTIMENT_CACHE)

    def per_symbol(state):
        out = []
        for sym, d in state.items():
            if not isinstance(d, dict) or "trades" not in d:
                continue
            sent = sentiment_cache.get(sym, {})
            out.append({
                "symbol": sym, "pnl": round(d.get("pnl", 0.0), 2),
                "wins": d.get("wins", 0), "losses": d.get("losses", 0),
                "open_position": d.get("position") is not None,
                "sentiment_dir": sent.get("direction", "none"),
                "sentiment_val": sent.get("sentiment", 0.0),
                "sentiment_source": sent.get("source", ""),
            })
        return sorted(out, key=lambda x: x["pnl"], reverse=True)

    def equity_stats(equity_points, balance0=1000.0):
        bals = [p["bal"] for p in equity_points] or [balance0]
        max_eq, min_eq = max(bals + [balance0]), min(bals + [balance0])
        last = bals[-1] if bals else balance0
        pnl_pct = (last / balance0 - 1) * 100
        peak = balance0; max_dd = 0.0
        for b in bals:
            peak = max(peak, b)
            if peak > 0:
                max_dd = max(max_dd, (peak - b) / peak)
        return {
            "max_equity": round(max_eq, 2), "min_equity": round(min_eq, 2),
            "pnl_pct": round(pnl_pct, 2), "max_drawdown_pct": round(max_dd * 100, 2),
        }

    rev_eq = parse_equity_tail(REV_LOG)
    mom_eq = parse_equity_tail(MOM_LOG)

    return jsonify({
        "reversion": {
            "balance": rev.get("balance", 1000.0),
            "symbols": per_symbol(rev),
            "equity": rev_eq,
            "stats": equity_stats(rev_eq),
        },
        "momentum": {
            "balance": mom.get("balance", 1000.0),
            "symbols": per_symbol(mom),
            "equity": mom_eq,
            "stats": equity_stats(mom_eq),
            "locked_reserve": mom.get("locked_reserve", 0.0),
            "loss_buffer": mom.get("loss_buffer", 0.0),
            "equity_high_water_mark": mom.get("equity_high_water_mark", 1000.0),
        },
        "scout_predictions_count": len(load_json(SCOUT_PRED)) if SCOUT_PRED.exists() else 0,
    })


GRAPH_SYMBOLS = ["SOXLUSDT", "HYPEUSDT", "SKHYNIXUSDT", "ZECUSDT", "WLDUSDT", "SYNUSDT"]
_volume_cache = {"data": {}, "ts": 0}


def get_live_volumes():
    """Cache 60s per non martellare l'API a ogni refresh dashboard (5s)."""
    if time.time() - _volume_cache["ts"] < 60 and _volume_cache["data"]:
        return _volume_cache["data"]
    try:
        req = urllib.request.Request("https://fapi.binance.com/fapi/v1/ticker/24hr",
                                      headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read())
        vols = {x["symbol"]: float(x["quoteVolume"]) for x in data if x["symbol"] in GRAPH_SYMBOLS}
        _volume_cache["data"] = vols
        _volume_cache["ts"] = time.time()
        return vols
    except Exception:
        return _volume_cache["data"]


@app.route("/api/graph")
def api_graph():
    rev = load_json(REV_STATE)
    mom = load_json(MOM_STATE)
    sentiment_cache = load_json(SENTIMENT_CACHE)
    scout_preds = load_json(SCOUT_PRED) if SCOUT_PRED.exists() else []
    correlations = load_json(CORRELATIONS) if CORRELATIONS.exists() else []
    volumes = get_live_volumes()

    def sym_pnl(sym):
        d = mom.get(sym) or rev.get(sym) or {}
        return d.get("pnl", 0.0) if isinstance(d, dict) else 0.0

    nodes = []
    for sym in GRAPH_SYMBOLS:
        sent = sentiment_cache.get(sym, {})
        nodes.append({
            "id": sym,
            "pnl": round(sym_pnl(sym), 2),
            "volume24h": volumes.get(sym, 0.0),
            "sentiment_dir": sent.get("direction", "none"),
            "sentiment_val": sent.get("sentiment", 0.0),
            "sentiment_source": sent.get("source", ""),
        })

    edges = [e for e in correlations if abs(e.get("corr", 0)) >= 0.05]

    # Predizioni scout attive (entro la finestra temporale) come nodi satellite
    now_iso = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
    scout_nodes = []
    for i, p in enumerate(scout_preds[-40:]):  # solo le piu' recenti, altrimenti diventa illeggibile
        if p.get("symbol") and any(p["symbol"] in s for s in GRAPH_SYMBOLS):
            target = next((s for s in GRAPH_SYMBOLS if p["symbol"] in s), None)
            if target:
                scout_nodes.append({
                    "id": f"scout_{i}", "target": target,
                    "direction": p.get("direction"), "confidence": p.get("confidence", 0),
                    "headline": p.get("headline", "")[:60],
                    "impact_start": p.get("impact_start"), "impact_end": p.get("impact_end"),
                })

    return jsonify({"nodes": nodes, "edges": edges, "scout_nodes": scout_nodes,
                     "correlation_matrix": correlations, "symbols": GRAPH_SYMBOLS})


@app.route("/api/graph50")
def api_graph50():
    """Dati 'god mode': top 50 monete, market cap, volume, correlazione reale.
    File generato da fetch_top50_correlations.py — non ricalcolato ad ogni request
    (troppo costoso farlo ogni 8s), va rilanciato a parte per refresh."""
    data = load_json(TOP50_DATA)
    if not data:
        return jsonify({"coins": [], "edges": [], "generated_at": 0, "error": "dati non ancora generati"})
    sentiment_cache = load_json(SENTIMENT_CACHE)
    scout_preds = load_json(SCOUT_PRED) if SCOUT_PRED.exists() else []
    for c in data.get("coins", []):
        fut = c.get("futures_symbol")
        sent = sentiment_cache.get(fut, {}) if fut else {}
        c["sentiment_dir"] = sent.get("direction", "none")
        c["sentiment_val"] = sent.get("sentiment", 0.0)
        c["has_news_kick"] = sent.get("direction") in ("up", "down")
    data["scout_active"] = [p for p in scout_preds[-100:] if any(
        p.get("symbol") == c["symbol"] for c in data.get("coins", []))]
    return jsonify(data)


PAGE = """<!DOCTYPE html>
<html lang="it">
<head>
<meta charset="utf-8">
<title>SabinoOracle — Crypto Live Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js"
        integrity="sha384-vsrfeLOOY6KuIYKDlmVH5UiBmgIdB1oEf7p01YgWHuqmOHfZr374+odEv96n9tNC"
        crossorigin="anonymous"></script>
<style>
  body { background:#0e0e12; color:#e8e8e8; font-family: 'Segoe UI', Arial, sans-serif; margin:0; padding:20px; }
  h1 { font-size:20px; color:#fff; margin-bottom:4px; }
  .sub { color:#888; font-size:12px; margin-bottom:18px; }
  .grid { display:grid; grid-template-columns: 1fr 1fr; gap:18px; }
  .card { background:#1a1a22; border-radius:10px; padding:14px 16px; box-shadow:0 0 0 1px #2a2a35; }
  .card h2 { font-size:14px; color:#9fd; margin:0 0 8px 0; }
  .bal { font-size:26px; font-weight:600; }
  .bal.up { color:#4fdc7d; } .bal.down { color:#ff6b6b; }
  .stats-row { display:flex; gap:14px; font-size:11px; color:#aaa; margin:4px 0 10px 0; flex-wrap:wrap; }
  .stats-row b { color:#ddd; }
  .stats-row .dd { color:#ff9a6b; }
  table { width:100%; font-size:12px; border-collapse:collapse; margin-top:8px; }
  th, td { text-align:left; padding:3px 6px; border-bottom:1px solid #2a2a35; }
  th { color:#888; }
  .pos { color:#4fdc7d; } .neg { color:#ff6b6b; }
  .pulse { display:inline-block; width:8px; height:8px; border-radius:50%; background:#4fdc7d;
           animation: pulse 1.5s infinite; margin-right:6px; }
  @keyframes pulse { 0%{opacity:1} 50%{opacity:.3} 100%{opacity:1} }
  canvas { max-height:220px; }
  .ts { color:#666; font-size:11px; }
</style>
</head>
<body>
  <h1><span class="pulse"></span>SabinoOracle SmartVol — Crypto Live Dashboard
    <a href="/graph" style="font-size:13px; color:#9fd; margin-left:14px;">&#8599; Vista grafo multi-dimensionale</a> <a href="/graph50" style="font-size:13px; color:#fb9; margin-left:10px;">&#8599; God Mode Top 50</a></h1>
  <div class="sub">Aggiornamento automatico ogni 5s &middot; <span id="lastupdate" class="ts"></span></div>

  <div class="grid">
    <div class="card">
      <h2>REVERSION — sim_crypto_vol.py</h2>
      <div class="bal" id="rev-bal">--</div>
      <div class="stats-row" id="rev-stats"></div>
      <canvas id="rev-chart"></canvas>
      <table id="rev-table"><thead><tr><th>Simbolo</th><th>PnL</th><th>W/L</th><th>Pos</th><th>News</th></tr></thead><tbody></tbody></table>
    </div>
    <div class="card">
      <h2>MOMENTUM — sim_crypto_momentum.py (overlay attivo)</h2>
      <div class="bal" id="mom-bal">--</div>
      <div class="stats-row" id="mom-stats"></div>
      <canvas id="mom-chart"></canvas>
      <table id="mom-table"><thead><tr><th>Simbolo</th><th>PnL</th><th>W/L</th><th>Pos</th><th>News</th></tr></thead><tbody></tbody></table>
      <div class="ts" id="mom-overlay"></div>
    </div>
  </div>

  <script>
    const revCtx = document.getElementById('rev-chart');
    const momCtx = document.getElementById('mom-chart');
    function mkChart(ctx, color) {
      return new Chart(ctx, {
        type: 'line',
        data: { labels: [], datasets: [{ data: [], borderColor: color, backgroundColor: color+'22',
                tension: 0.15, pointRadius: 0, fill: true, borderWidth: 1.5 }] },
        options: { responsive:true, animation:false,
          plugins:{ legend:{display:false} },
          scales: { x:{ ticks:{ color:'#666', maxTicksLimit:6, font:{size:9} }, grid:{color:'#222'} },
                    y:{ ticks:{ color:'#666', font:{size:9} }, grid:{color:'#222'} } } }
      });
    }
    const revChart = mkChart(revCtx, '#4fdc7d');
    const momChart = mkChart(momCtx, '#ffa94f');

    function newsArrow(r) {
      if (r.sentiment_dir === 'up') return `<span style="color:#4fdc7d" title="${r.sentiment_source}: ${r.sentiment_val}">&#9650;</span>`;
      if (r.sentiment_dir === 'down') return `<span style="color:#ff6b6b" title="${r.sentiment_source}: ${r.sentiment_val}">&#9660;</span>`;
      if (r.sentiment_dir === 'flat') return `<span style="color:#888" title="${r.sentiment_source}: ${r.sentiment_val}">&#9472;</span>`;
      return '<span style="color:#444">·</span>';
    }
    function fillTable(id, rows) {
      const tb = document.querySelector('#'+id+' tbody');
      tb.innerHTML = rows.map(r => `<tr>
        <td>${r.symbol}</td>
        <td class="${r.pnl>=0?'pos':'neg'}">${r.pnl>=0?'+':''}${r.pnl.toFixed(2)}$</td>
        <td>${r.wins}/${r.losses}</td>
        <td>${r.open_position ? '🟢 aperta' : '-'}</td>
        <td>${newsArrow(r)}</td>
      </tr>`).join('');
    }

    async function refresh() {
      try {
        const r = await fetch('/api/state');
        const d = await r.json();

        const revBal = d.reversion.balance;
        document.getElementById('rev-bal').textContent = revBal.toFixed(2) + ' USDT';
        document.getElementById('rev-bal').className = 'bal ' + (revBal>=1000?'up':'down');
        const momBal = d.momentum.balance;
        document.getElementById('mom-bal').textContent = momBal.toFixed(2) + ' USDT';
        document.getElementById('mom-bal').className = 'bal ' + (momBal>=1000?'up':'down');

        function statsHtml(s) {
          const pnlClass = s.pnl_pct >= 0 ? 'pos' : 'neg';
          return `<span>Min: <b>${s.min_equity.toFixed(2)}$</b></span>
                  <span>Max: <b>${s.max_equity.toFixed(2)}$</b></span>
                  <span>P&amp;L: <b class="${pnlClass}">${s.pnl_pct>=0?'+':''}${s.pnl_pct.toFixed(2)}%</b></span>
                  <span class="dd">Max DD: -${s.max_drawdown_pct.toFixed(2)}%</span>`;
        }
        document.getElementById('rev-stats').innerHTML = statsHtml(d.reversion.stats);
        document.getElementById('mom-stats').innerHTML = statsHtml(d.momentum.stats);

        revChart.data.labels = d.reversion.equity.map(p => p.t.slice(5,16));
        revChart.data.datasets[0].data = d.reversion.equity.map(p => p.bal);
        revChart.update();

        momChart.data.labels = d.momentum.equity.map(p => p.t.slice(5,16));
        momChart.data.datasets[0].data = d.momentum.equity.map(p => p.bal);
        momChart.update();

        fillTable('rev-table', d.reversion.symbols);
        fillTable('mom-table', d.momentum.symbols);

        document.getElementById('mom-overlay').textContent =
          `Locked: ${d.momentum.locked_reserve.toFixed(2)}$ | Loss-buffer: ${d.momentum.loss_buffer.toFixed(2)}$ | ` +
          `HWM: ${d.momentum.equity_high_water_mark.toFixed(2)}$ | Scout: ${d.scout_predictions_count} predizioni`;

        document.getElementById('lastupdate').textContent = 'ultimo aggiornamento: ' + new Date().toLocaleTimeString('it-IT');
      } catch (e) {
        document.getElementById('lastupdate').textContent = 'errore aggiornamento: ' + e;
      }
    }
    refresh();
    setInterval(refresh, 5000);
  </script>
</body>
</html>"""


@app.route("/")
def index():
    return Response(PAGE, mimetype="text/html")


GRAPH_PAGE = """<!DOCTYPE html>
<html lang="it">
<head>
<meta charset="utf-8">
<title>SabinoOracle — Vista Grafo Multi-dimensionale</title>
<script src="https://cdn.jsdelivr.net/npm/vis-network@9.1.9/standalone/umd/vis-network.min.js"
        integrity="sha384-yxKDWWf0wwdUj/gPeuL11czrnKFQROnLgY8ll7En9NYoXibgg3C6NK/UDHNtUgWJ"
        crossorigin="anonymous"></script>
<style>
  body { background:#0a0a0e; color:#e8e8e8; font-family:'Segoe UI', Arial, sans-serif; margin:0; padding:18px; }
  h1 { font-size:18px; margin:0 0 4px 0; }
  a { color:#9fd; text-decoration:none; }
  .sub { color:#888; font-size:12px; margin-bottom:14px; }
  .layout { display:grid; grid-template-columns: 2fr 1fr; gap:16px; }
  .panel { background:#15151c; border-radius:10px; padding:12px; box-shadow:0 0 0 1px #2a2a35; }
  #network { height:560px; }
  .legend { font-size:11px; color:#999; margin-top:8px; display:flex; gap:16px; flex-wrap:wrap; }
  .legend span { display:inline-flex; align-items:center; gap:4px; }
  .dot { width:9px; height:9px; border-radius:50%; display:inline-block; }
  h2 { font-size:13px; color:#9fd; margin:0 0 8px 0; }
  table { width:100%; border-collapse:collapse; font-size:11px; }
  td, th { text-align:center; padding:4px; }
  th { color:#888; font-weight:normal; }
  .heat-label { text-align:left !important; color:#ccc; }
  .scout-list { font-size:11px; color:#aaa; max-height:180px; overflow-y:auto; margin-top:8px; }
  .scout-item { border-bottom:1px solid #2a2a35; padding:4px 0; }
</style>
</head>
<body>
  <h1><a href="/">&#8598; Dashboard</a> &nbsp;|&nbsp; <a href="/graph50">God Mode Top 50</a> &nbsp;|&nbsp; Vista Grafo Multi-dimensionale</h1>
  <div class="sub">Nodi = simboli (size=volume 24h, colore=sentiment notizie, bordo=PnL) &middot;
    archi = correlazione prezzo reale (spessore=forza) &middot; nodi piccoli satellite = predizioni scout &middot;
    aggiornamento ogni 8s</div>

  <div class="layout">
    <div class="panel">
      <h2>Grafo (stile Obsidian — trascinabile, zoomabile)</h2>
      <div id="network"></div>
      <div class="legend">
        <span><span class="dot" style="background:#4fdc7d"></span> sentiment positivo</span>
        <span><span class="dot" style="background:#ff6b6b"></span> sentiment negativo</span>
        <span><span class="dot" style="background:#888"></span> neutro/nessun dato</span>
        <span>&#9644; arco blu = correlazione positiva, spessore = forza</span>
        <span>&#9675; dimensione nodo = volume 24h</span>
        <span>bordo verde/rosso nodo = PnL corrente</span>
      </div>
    </div>
    <div class="panel">
      <h2>Heatmap correlazione</h2>
      <table id="heatmap"></table>
      <h2 style="margin-top:16px;">Scout — predizioni attive</h2>
      <div class="scout-list" id="scout-list"></div>
    </div>
  </div>

  <script>
    const container = document.getElementById('network');
    let network = null;

    function sentimentColor(dir, val) {
      const mag = Math.min(1, Math.abs(val || 0.3));
      if (dir === 'up') return `rgba(79, 220, 125, ${0.35 + mag*0.65})`;
      if (dir === 'down') return `rgba(255, 107, 107, ${0.35 + mag*0.65})`;
      return 'rgba(140,140,140,0.5)';
    }
    function pnlBorder(pnl) {
      if (pnl > 0) return '#4fdc7d';
      if (pnl < 0) return '#ff6b6b';
      return '#555';
    }
    function corrColor(c) {
      const a = Math.min(1, Math.abs(c) * 2);
      return c >= 0 ? `rgba(80,140,255,${a})` : `rgba(255,150,60,${a})`;
    }
    function heatBg(c) {
      const a = Math.min(1, Math.abs(c) * 1.8);
      const col = c >= 0 ? [80,140,255] : [255,120,60];
      return `rgba(${col[0]},${col[1]},${col[2]},${a.toFixed(2)})`;
    }

    async function refresh() {
      const r = await fetch('/api/graph');
      const d = await r.json();

      const maxVol = Math.max(...d.nodes.map(n => n.volume24h), 1);
      const nodes = d.nodes.map(n => ({
        id: n.id,
        label: n.id.replace('USDT','').replace('USDC',''),
        shape: 'dot',
        size: 14 + (n.volume24h / maxVol) * 26,
        color: { background: sentimentColor(n.sentiment_dir, n.sentiment_val), border: pnlBorder(n.pnl), highlight:{background:sentimentColor(n.sentiment_dir,n.sentiment_val), border:pnlBorder(n.pnl)} },
        borderWidth: 3,
        font: { color: '#eee', size: 13 },
        title: `${n.id}\\nPnL: ${n.pnl.toFixed(2)}$\\nVol24h: ${(n.volume24h/1e6).toFixed(1)}M\\nSentiment: ${n.sentiment_dir} (${n.sentiment_val}) via ${n.sentiment_source||'n/a'}`
      }));

      for (const sn of d.scout_nodes) {
        nodes.push({
          id: sn.id, label: '', shape: 'dot', size: 6 + sn.confidence*10,
          color: { background: sn.direction==='up' ? 'rgba(79,220,125,0.6)' : 'rgba(255,107,107,0.6)', border:'#444' },
          title: `Scout: ${sn.headline}\\n${sn.direction} conf=${sn.confidence}`
        });
      }

      const edges = d.edges.map(e => ({
        from: e.from, to: e.to,
        width: 1 + Math.abs(e.corr) * 10,
        color: { color: corrColor(e.corr) },
        title: `corr=${e.corr}`
      }));
      for (const sn of d.scout_nodes) {
        edges.push({ from: sn.id, to: sn.target, dashes: true, width: 1, color: { color: 'rgba(200,200,200,0.3)' } });
      }

      if (!network) {
        network = new vis.Network(container, { nodes: new vis.DataSet(nodes), edges: new vis.DataSet(edges) }, {
          physics: { solver: 'forceAtlas2Based', forceAtlas2Based: { gravitationalConstant: -60, springLength: 140 } },
          interaction: { hover: true },
        });
      } else {
        network.setData({ nodes: new vis.DataSet(nodes), edges: new vis.DataSet(edges) });
      }

      // Heatmap
      const syms = d.symbols.map(s => s.replace('USDT','').replace('USDC',''));
      const cmap = {};
      d.correlation_matrix.forEach(e => { cmap[e.from+'|'+e.to] = e.corr; cmap[e.to+'|'+e.from] = e.corr; });
      let html = '<tr><th></th>' + d.symbols.map((s,i) => `<th>${syms[i]}</th>`).join('') + '</tr>';
      d.symbols.forEach((s1, i) => {
        html += `<tr><td class="heat-label">${syms[i]}</td>`;
        d.symbols.forEach((s2, j) => {
          if (s1 === s2) { html += '<td style="background:#333">1.0</td>'; return; }
          const c = cmap[s1+'|'+s2] ?? 0;
          html += `<td style="background:${heatBg(c)}">${c.toFixed(2)}</td>`;
        });
        html += '</tr>';
      });
      document.getElementById('heatmap').innerHTML = html;

      // Scout list
      const sl = document.getElementById('scout-list');
      if (d.scout_nodes.length === 0) {
        sl.innerHTML = '<div style="color:#666">Nessuna predizione attiva sui simboli tracciati ora.</div>';
      } else {
        sl.innerHTML = d.scout_nodes.map(sn => `<div class="scout-item">
          <b style="color:${sn.direction==='up'?'#4fdc7d':'#ff6b6b'}">${sn.target} ${sn.direction.toUpperCase()}</b>
          conf=${sn.confidence} <br><span style="color:#888">${sn.headline}</span></div>`).join('');
      }
    }
    refresh();
    setInterval(refresh, 8000);
  </script>
</body>
</html>"""


@app.route("/graph")
def graph_page():
    return Response(GRAPH_PAGE, mimetype="text/html")


GRAPH50_PAGE = """<!DOCTYPE html>
<html lang="it">
<head>
<meta charset="utf-8">
<title>SabinoOracle — God Mode: Top 50</title>
<script src="https://cdn.jsdelivr.net/npm/vis-network@9.1.9/standalone/umd/vis-network.min.js"
        integrity="sha384-yxKDWWf0wwdUj/gPeuL11czrnKFQROnLgY8ll7En9NYoXibgg3C6NK/UDHNtUgWJ"
        crossorigin="anonymous"></script>
<style>
  body { background:#06060a; color:#e8e8e8; font-family:'Segoe UI', Arial, sans-serif; margin:0; padding:18px; }
  h1 { font-size:18px; margin:0 0 4px 0; } a { color:#9fd; text-decoration:none; }
  .sub { color:#888; font-size:12px; margin-bottom:14px; }
  #network { height:680px; background:radial-gradient(ellipse at center, #0d0d14 0%, #06060a 100%); border-radius:10px; }
  .legend { font-size:11px; color:#999; margin-top:8px; display:flex; gap:16px; flex-wrap:wrap; }
  .warn { color:#ffb347; font-size:12px; margin-bottom:10px; }
  .stale { color:#666; font-size:11px; }
</style>
</head>
<body>
  <h1><a href="/">&#8598; Dashboard</a> &nbsp;|&nbsp; <a href="/graph">Grafo 6 simboli</a> &nbsp;|&nbsp;
    God Mode — Top 50 per market cap</h1>
  <div class="sub">Dimensione nodo = market cap (scala log) &middot; bagliore/pulsazione = intensita' di
    scambio (volume24h / market cap, "turnover") &middot; colore = sentiment notizie &middot;
    nodo che pulsa piu' forte = notizia attiva che lo sta "muovendo" &middot; archi = correlazione
    di prezzo reale (|corr| &ge; 0.6, soglia alta perche' il mercato crypto e' nativamente molto correlato)</div>
  <div class="warn" id="warn"></div>
  <div id="network"></div>
  <div class="legend">
    <span>&#9899; verde = sentiment positivo</span>
    <span>&#9899; rosso = sentiment negativo</span>
    <span>&#9899; grigio = nessun dato/non su Binance Futures</span>
    <span>dimensione = market cap (log)</span>
    <span>pulsazione = turnover (volume/mcap)</span>
  </div>
  <div class="stale" id="stale"></div>

  <script>
    const container = document.getElementById('network');
    let network = null;
    let baseSizes = {};
    let pulsePhase = 0;

    function sentimentColor(dir, val) {
      const mag = Math.min(1, Math.abs(val || 0.3));
      if (dir === 'up') return `rgba(79, 220, 125, ${0.4 + mag*0.6})`;
      if (dir === 'down') return `rgba(255, 107, 107, ${0.4 + mag*0.6})`;
      return 'rgba(120,120,130,0.45)';
    }

    async function load() {
      const r = await fetch('/api/graph50');
      const d = await r.json();
      if (d.error) { document.getElementById('warn').textContent =
        'Dati non ancora generati — lancia fetch_top50_correlations.py'; return; }

      const ageMin = (Date.now()/1000 - d.generated_at) / 60;
      document.getElementById('stale').textContent =
        `Dati di mercato aggiornati ${ageMin.toFixed(0)} min fa (rilancia fetch_top50_correlations.py per aggiornare) — ` +
        `colore/news invece sono live`;

      const coins = d.coins.filter(c => c.market_cap > 0);
      const maxLogMcap = Math.log10(Math.max(...coins.map(c => c.market_cap)));
      const minLogMcap = Math.log10(Math.max(1, Math.min(...coins.map(c => c.market_cap))));

      const nodes = coins.map(c => {
        const logM = Math.log10(Math.max(1, c.market_cap));
        const size = 8 + ((logM - minLogMcap) / (maxLogMcap - minLogMcap || 1)) * 38;
        const turnover = c.market_cap > 0 ? (c.volume24h / c.market_cap) : 0;
        baseSizes[c.symbol] = size;
        return {
          id: c.symbol, label: c.symbol,
          shape: 'dot', size: size,
          color: { background: c.futures_symbol ? sentimentColor(c.sentiment_dir, c.sentiment_val) : 'rgba(80,80,90,0.35)',
                    border: c.has_news_kick ? '#fff' : '#333' },
          borderWidth: c.has_news_kick ? 3 : 1,
          font: { color: '#ddd', size: 11 },
          _turnover: turnover, _kick: !!c.has_news_kick,
          title: `${c.name} (${c.symbol})\\nMarket cap: $${(c.market_cap/1e9).toFixed(2)}B\\n` +
                 `Volume24h: $${(c.volume24h/1e6).toFixed(1)}M\\nTurnover: ${(turnover*100).toFixed(2)}%\\n` +
                 (c.futures_symbol ? `Sentiment: ${c.sentiment_dir} (${c.sentiment_val})` : 'Non su Binance Futures')
        };
      });

      const edges = d.edges.map(e => ({
        from: e.from.replace('USDT',''), to: e.to.replace('USDT',''),
        width: 1 + Math.abs(e.corr) * 6,
        color: { color: e.corr >= 0 ? `rgba(80,140,255,${Math.min(1,Math.abs(e.corr))})` : `rgba(255,140,60,${Math.min(1,Math.abs(e.corr))})` },
        title: `corr=${e.corr}`
      }));

      if (!network) {
        network = new vis.Network(container, { nodes: new vis.DataSet(nodes), edges: new vis.DataSet(edges) }, {
          physics: { solver: 'forceAtlas2Based', forceAtlas2Based: { gravitationalConstant: -90, springLength: 110, avoidOverlap: 0.6 },
                     stabilization: { iterations: 200 } },
          interaction: { hover: true },
        });
      } else {
        network.setData({ nodes: new vis.DataSet(nodes), edges: new vis.DataSet(edges) });
      }
    }

    // Pulsazione: nodi con turnover alto o news-kick "respirano" — la sfera si muove/cambia
    function animatePulse() {
      if (network) {
        pulsePhase += 0.12;
        const ds = network.body.data.nodes;
        if (ds) {
          ds.forEach(n => {
            const base = baseSizes[n.id] || n.size;
            const turnoverBoost = (n._turnover || 0) * 400;
            const kickBoost = n._kick ? Math.sin(pulsePhase * 2) * 6 : 0;
            const newSize = base + Math.sin(pulsePhase + (n.id.length)) * Math.min(8, turnoverBoost) + kickBoost;
            ds.update({ id: n.id, size: Math.max(6, newSize) });
          });
        }
      }
      requestAnimationFrame(animatePulse);
    }

    load();
    setInterval(load, 15000);  // dati live (sentiment) ogni 15s, mercato/correlazione e' precalcolato
    requestAnimationFrame(animatePulse);
  </script>
</body>
</html>"""


@app.route("/graph50")
def graph50_page():
    return Response(GRAPH50_PAGE, mimetype="text/html")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8778, debug=False)
