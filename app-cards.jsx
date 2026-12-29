// All card and panel components — split out of the app.jsx monolith (v1.40).
// Loads before app.js; every binding is published to window so later
// files resolve bare references exactly as they did in one file.

// Shared in-card state block — one consistent look for loading / empty / error
// across every card, with an optional retry. Replaces ad-hoc inline strings.
function CardNote({ kind = "empty", onRetry, retryLabel = "Try again", children }) {
  return (
    <div className={`card-note card-note-${kind}`} role={kind === "error" ? "alert" : undefined}>
      {kind === "loading" && <span className="card-note-spin" aria-hidden="true" />}
      <div className="card-note-msg">{children}</div>
      {onRetry && (
        <button type="button" className="card-note-retry" onClick={onRetry}>{retryLabel}</button>
      )}
    </div>
  );
}

// Tiny inline sparkline (SVG). Stroke + faint area fill, colored by direction.
function Spark({ data, up }) {
  if (!data || data.length < 2) return null;
  const w = 100, h = 30;
  let min = Infinity, max = -Infinity;
  for (const v of data) { if (v < min) min = v; if (v > max) max = v; }
  const rng = (max - min) || 1;
  const pts = data.map((v, i) =>
    `${((i / (data.length - 1)) * w).toFixed(1)},${(h - ((v - min) / rng) * (h - 2) - 1).toFixed(1)}`);
  const line = pts.join(" ");
  const color = up ? "var(--up)" : "var(--down)";
  return (
    <svg className="mko-spark" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" aria-hidden="true">
      <polygon points={`0,${h} ${line} ${w},${h}`} fill={color} opacity="0.10" />
      <polyline points={line} fill="none" stroke={color} strokeWidth="1.5"
                vectorEffect="non-scaling-stroke" strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  );
}

// Tradable proxy for each macro instrument — clicking a tile loads it on the
// chart (the dashboard can't chart futures/indices directly, but these ETFs
// track them closely).
const MKO_PROXY = {
  "ES=F": ["SPY", "S&P 500 ETF"], "NQ=F": ["QQQ", "Nasdaq-100 ETF"],
  "YM=F": ["DIA", "Dow ETF"], "^VIX": ["VIXY", "VIX short-term futures ETF"],
  "BTC=F": ["IBIT", "spot-Bitcoin ETF"], "GC=F": ["GLD", "gold ETF"],
  "^TNX": ["IEF", "7-10yr Treasury ETF"], "CL=F": ["USO", "crude-oil ETF"],
  "DX-Y.NYB": ["UUP", "US Dollar Index ETF"], "HYG": ["HYG", "high-yield bond ETF"],
};

// One-line read of the macro tape: risk-on / risk-off / mixed. Built from a
// small vote model because the inputs move on wildly different scales (VIX
// swings whole percent, HYG barely ticks) so a raw average can't blend them:
//   · equity futures (ES/NQ/YM avg) — DIRECT, the anchor, double-weighted
//   · VIX  — INVERSE (fear bid = risk-off)
//   · DXY  — INVERSE (dollar bid = risk-off / tighter liquidity)
//   · HYG  — DIRECT  (high-yield credit firm = risk-on; credit leads equities)
//   · gold — descriptive tell only, never voted
// Each indicator votes +1 (risk-on) / −1 (risk-off) / 0 on its own threshold;
// net score ≥ +2 = Risk-on, ≤ −2 = Risk-off, else Mixed. So the credit/dollar
// tells can confirm a move or knock it down to Mixed when they diverge from
// equities.
function mkoRegime(items) {
  const by = {};
  for (const i of items) if (i.change_pct != null) by[i.key] = i.change_pct;
  const eq = ["ES=F", "NQ=F", "YM=F"].map(k => by[k]).filter(v => v != null);
  if (!eq.length) return null;
  const eqAvg = eq.reduce((a, b) => a + b, 0) / eq.length;
  const vix = by["^VIX"], dxy = by["DX-Y.NYB"], hyg = by["HYG"], gold = by["GC=F"];

  let score = 0;
  // Equities (anchor) — GRADED so a mild drag (e.g. one index red pulling the
  // average to −0.18%) isn't treated the same as a real −0.5% rout. Needs
  // genuine weakness for the full −2.
  score += eqAvg >= 0.25 ? 2 : eqAvg >= 0.10 ? 1 : eqAvg <= -0.25 ? -2 : eqAvg <= -0.10 ? -1 : 0;
  // VIX (inverse) — easing = risk-on, spiking = risk-off. Thresholds match the
  // "easing/bid" wording below so the score agrees with the words (a −0.67% VIX
  // reads "easing" AND now votes risk-on).
  if (vix != null) score += vix <= -1.5 ? 2 : vix <= -0.5 ? 1 : vix >= 1.5 ? -2 : vix >= 0.5 ? -1 : 0;
  if (dxy != null) score += dxy <= -0.3 ? 1 : dxy >= 0.3 ? -1 : 0;   // dollar (inverse)
  if (hyg != null) score += hyg >= 0.10 ? 1 : hyg <= -0.10 ? -1 : 0; // credit (direct)

  let tone, label;
  if (score >= 2) { tone = "on"; label = "Risk-on"; }
  else if (score <= -2) { tone = "off"; label = "Risk-off"; }
  else { tone = "mixed"; label = "Mixed"; }

  const bits = [`futures ${eqAvg >= 0.05 ? "bid" : eqAvg <= -0.05 ? "soft" : "flat"}`];
  if (vix != null) bits.push(`VIX ${vix >= 0.5 ? "bid" : vix <= -0.5 ? "easing" : "flat"}`);
  if (dxy != null && Math.abs(dxy) >= 0.2) bits.push(`dollar ${dxy > 0 ? "bid" : "soft"}`);
  if (hyg != null && Math.abs(hyg) >= 0.1) bits.push(`credit ${hyg > 0 ? "firm" : "soft"}`);
  if (gold != null && Math.abs(gold) >= 0.4) bits.push(`gold ${gold > 0 ? "bid" : "soft"}`);
  return { tone, label, text: bits.join(" · ") };
}

// Top-of-page macro command strip: futures, VIX, 10Y, gold, oil, bitcoin.
function MarketOverview({ apiFetch, onSwitchTicker }) {
  const [items, setItems] = useState([]);
  // "loading" until the first answer, then "ok" or "down". This used to be
  // absent, and `if (!items.length) return null` meant a strip that failed to
  // load looked EXACTLY like a strip that had been removed — the whole frame
  // silently lost its ten charts and jumped 200px. A source that does not
  // answer has to say so.
  const [state, setState] = useState("loading");
  useEffect(() => {
    let stop = false, t = null;
    const load = async () => {
      try {
        const d = await sharedJson(apiFetch, "/api/market_overview", 12000);
        if (!stop && d && Array.isArray(d.instruments)) {
          setItems(d.instruments);
          setState("ok");
        } else if (!stop) {
          setState(s => (s === "ok" ? "ok" : "down"));
        }
      } catch (_) {
        // Keep the last good strip on screen rather than blanking it; only a
        // failure with nothing to show becomes "not answering".
        if (!stop) setState(s => (s === "ok" ? "ok" : "down"));
      }
      if (!stop) t = setTimeout(load, document.hidden ? 60000 : 20000);
    };
    load();
    const onVis = () => { if (!document.hidden) load(); };
    document.addEventListener("visibilitychange", onVis);
    return () => { stop = true; if (t) clearTimeout(t); document.removeEventListener("visibilitychange", onVis); };
  }, []);
  const regime = useMemo(() => mkoRegime(items), [items]);
  if (!items.length) {
    // Ten placeholders, so the frame keeps its exact height and the charts
    // never appear to have been taken away.
    const down = state === "down";
    return (
      <div className={`mko-grid mko-grid-skel${down ? " mko-down" : ""}`}
           aria-label="Market overview"
           aria-busy={down ? undefined : "true"}
           title={down
             ? "The market strip did not answer. That is a fault on our side, not a quiet market — the ten instruments are still configured; their prices could not be fetched."
             : "Loading the ten market instruments…"}>
        {Array.from({ length: 10 }).map((_, i) => (
          <div className="mko-tile mko-empty" key={i} aria-hidden="true">
            <div className="mko-head"><span className="mko-label">
              {down ? "Not answering" : "Loading…"}</span></div>
            <div className="mko-row2"><span className="mko-price">—</span></div>
            <div className="skel skel-line mko-spark" />
          </div>
        ))}
      </div>
    );
  }
  const fmt = (v, suffix) => v == null ? "—"
    : Number(v).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + (suffix || "");
  return (
    <React.Fragment>
      {regime && (
        <div className={`mko-regime regime-${regime.tone}`}
             title="A quick read of the tape. Indicators vote risk-on/off: equity futures (the anchor), VIX and the US dollar inversely (a bid in either = risk-off), and high-yield credit (HYG) directly (firm credit = risk-on). Gold is shown as a defensive tell. Net of the votes = Risk-on / Mixed / Risk-off.">
          <span className="mko-regime-dot" aria-hidden="true" />
          <b>{regime.label}</b><span className="mko-regime-why"> — {regime.text}</span>
        </div>
      )}
      <div className="mko-grid" aria-label="Market overview">
        {items.map((it) => {
          const up = (it.change_pct || 0) >= 0;
          const has = it.last != null;
          const proxy = MKO_PROXY[it.key];
          const click = (proxy && onSwitchTicker) ? () => onSwitchTicker(proxy[0]) : null;
          const live = it.source === "schwab" || it.source === "yahoo";
          const srcNote = it.source === "schwab" ? "real-time (Schwab)"
            : it.source === "yahoo" ? "live (Yahoo)"
            : it.source === "yfinance" ? "delayed (yfinance)" : "";
          const title = `${it.label} — last ${fmt(it.last, it.suffix)}, ${up ? "up" : "down"} ${Math.abs(it.change_pct || 0).toFixed(2)}% on the day`
            + (srcNote ? ` · ${srcNote}` : "")
            + (click ? ` · click to open ${proxy[0]} (${proxy[1]}) on the chart` : "");
          return (
            <div key={it.key}
                 className={`mko-tile${has ? "" : " mko-empty"}${click ? " mko-click" : ""}`}
                 title={title}
                 role={click ? "button" : undefined} tabIndex={click ? 0 : undefined}
                 onClick={click || undefined}
                 onKeyDown={click ? (e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); click(); } }) : undefined}>
              <div className="mko-head">
                <span className="mko-label">
                  {has && <span className={`mko-dot ${live ? "live" : "delayed"}`} aria-hidden="true" />}
                  {it.label}
                </span>
                {has && (
                  <span className={`mko-chg ${up ? "up" : "down"}`}>
                    {up ? "▲" : "▼"} {Math.abs(it.change_pct).toFixed(2)}%
                  </span>
                )}
              </div>
              <div className="mko-row2">
                <span className="mko-price">{fmt(it.last, it.suffix)}</span>
                {has && (
                  <span className={`mko-pts ${up ? "up" : "down"}`}>
                    {up ? "+" : ""}{Number(it.change_pts).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                  </span>
                )}
              </div>
              <Spark data={it.spark} up={up} />
              {click && <span className="mko-proxy">{proxy[0]}</span>}
            </div>
          );
        })}
      </div>
    </React.Fragment>
  );
}

// ── Market posture card ────────────────────────────────────────────────────
// Fills the empty top-left block. Answers "what do I do today?" BEFORE drilling
// into a name: a premium-selling favorability verdict + 0-100 opportunity score,
// three real stats, and the top live click-to-load candidates. Everything reuses
// data the app already computes and caches — the IV-rank board (premium
// richness), the watchlist EDGE board (via computeWatchlistEdges → the same
// numbers the Watchlist tab shows), and the macro regime (VIX / risk tone). No
// mocked numbers: a signal that isn't available shows "—", never a fake value.
function MarketPosture({ apiFetch, onSwitchTicker }) {
  const [board, setBoard] = useState(null);   // watchlist EDGE board
  const [iv, setIv] = useState(null);         // IV-rank board
  const [mkt, setMkt] = useState(null);       // macro strip (for regime + VIX)
  const [loading, setLoading] = useState(true);
  const [logged, setLogged] = useState(() => new Set());   // journaled this session
  const [logErr, setLogErr] = useState(null);              // why the last one was not
  const [chainTk, setChainTk] = useState({}); // sym -> chain-validated contract

  useEffect(() => {
    let stop = false, t = null;
    const load = async () => {
      const grab = (u, ttl) => sharedJson(apiFetch, u, ttl).catch(() => null);
      const [b, v, m] = await Promise.all([
        grab("/api/watchlist_table", 20000), grab("/api/ivrank", 60000), grab("/api/market_overview", 12000),
      ]);
      if (!stop) { setBoard(b); setIv(v); setMkt(m); setLoading(false); }
      // If the IV-rank board is empty, kick a background scan so it populates
      // for next time (best-effort; the card works without it).
      if (!stop && v && (!v.rows || !v.rows.length) && !(v.status && v.status.scanning)) {
        apiFetch("/api/ivrank/scan").catch(() => {});
      }
      if (!stop) t = setTimeout(load, document.hidden ? 120000 : 45000);
    };
    load();
    const onVis = () => { if (!document.hidden) load(); };
    document.addEventListener("visibilitychange", onVis);
    return () => { stop = true; if (t) clearTimeout(t); document.removeEventListener("visibilitychange", onVis); };
  }, []);

  const view = useMemo(() => {
    const clip = (x, a, b) => Math.max(a, Math.min(b, x));
    // ── IV rank (premium richness) ─────────────────────────────────────────
    const ivRows = (iv && iv.rows) || [];
    let ivMedian = null, ripe = 0, ivTotal = ivRows.length;
    const ivBySym = {};
    if (ivRows.length) {
      ivRows.forEach(r => { if (r.ticker) ivBySym[String(r.ticker).toUpperCase()] = r.rank; });
      const ranks = ivRows.map(r => r.rank).filter(v => v != null).sort((a, b) => a - b);
      if (ranks.length) ivMedian = Math.round(ranks[Math.floor(ranks.length / 2)]);
      ripe = ivRows.filter(r => (r.rank || 0) >= 50).length;
    }
    // ── Options ticket per candidate ───────────────────────────────────────
    // Turns "which name" into "which exact trade": BUY the directional option
    // when premium is still cheap (early move + low/mid IV rank → capture delta
    // AND the IV pop as the move accelerates), or SELL premium when IV is
    // already rich. Strike = near-money in the move's direction (buys) or at the
    // swing origin / a resistance cushion (sells). Expiration is sized to how
    // long the move NORMALLY takes: buys get ~2.5× the days left so theta isn't
    // the enemy; sells get a shorter tenor to harvest it. So a 3-day mover shows
    // a few days out, a multi-week mover shows weeks out.
    const roundStrike = (px) => {
      if (!(px > 0)) return null;
      const inc = px < 25 ? 0.5 : px < 200 ? 1 : 5;
      return Math.round(px / inc) * inc;
    };
    const fmtK = (s) => s == null ? "?" : (s % 1 ? s.toFixed(1) : String(s));
    const dteLabel = (d) => d < 10 ? `${Math.round(d)}d` : `${Math.round(d / 7)}wk`;
    const buildTicket = (p) => {
      const px = p.last;
      if (!(px > 0)) return null;
      const bull = p.swing_dir === "long";
      // typical move duration: historical median days, else extrapolate from the
      // current pace (we're swing_pct% in after swing_days days).
      let medDays = p.swing_med_days;
      if (!(medDays > 0) && p.swing_pct > 0 && p.swing_days > 0 && p.swing_med_pct > 0)
        medDays = p.swing_days * (p.swing_med_pct / p.swing_pct);
      if (!(medDays > 0)) medDays = 10;
      const remainDays = Math.max(1, medDays - (p.swing_days || 0));
      const ivr = ivBySym[String(p.symbol).toUpperCase()];
      const rich = ivr != null && ivr >= 60;          // premium already expensive → sell it
      const buy = !rich;                               // else buy it cheap for the vega pop
      let strike, right, dte;
      if (buy) {
        right = bull ? "C" : "P";
        strike = roundStrike(bull ? px * 1.02 : px * 0.98);   // just OTM: cheap + convex
        dte = clip(Math.round(remainDays * 2.5), 5, 90);      // room + theta cushion
      } else {
        right = bull ? "P" : "C";
        // sell OTM: puts down at the swing origin (support), calls up at a cushion
        const base = bull ? Math.max(p.swing_from || px * 0.9, px * 0.90)
                          : Math.min(p.swing_from || px * 1.1, px * 1.10);
        strike = roundStrike(base);
        dte = clip(Math.round(remainDays * 1.2), 3, 45);      // shorter → harvest theta
      }
      const tgt = roundStrike((p.swing_from || px) * (1 + (bull ? 1 : -1) * (p.swing_med_pct || 0) / 100));
      return {
        buy, right, strike, dte, tgt, ivr,
        text: `${buy ? "Buy" : "Sell"} $${fmtK(strike)}${right} · ${dteLabel(dte)}`,
        why: `${p.symbol}: ${bull ? "long" : "short"} setup, ${Math.round(p.swing_pct || 0)}% into a typical `
           + `${Math.round(p.swing_med_pct || 0)}% / ${Math.round(medDays)}d move (~${Math.round(remainDays)}d left). `
           + (buy ? `IV ${ivr != null ? "rank " + ivr + " " : ""}still cheap — buy the ${bull ? "call" : "put"} `
                  + `near the money and let vega + delta expand as it accelerates. ${Math.round(dte)}d out (~2.5× the days left) so theta isn't the enemy.`
                : `IV rank ${ivr} is rich — sell the ${bull ? "put" : "call"} at ${fmtK(strike)} to harvest it, ${Math.round(dte)}d out. `)
           + ` Target ~$${fmtK(tgt)}.`,
      };
    };
    // ── EDGE board (direction + tilt), via the shared formula ──────────────
    const scored = board && board.rows ? edgesFor(board.rows) : [];
    const actionable = scored.filter(r => r.edge != null && Math.abs(r.edge) >= 25);
    const strongLong = actionable.filter(r => r.edge >= 50).length;
    const strongShort = actionable.filter(r => r.edge <= -50).length;
    // ── EARLY-move candidates (the whole point) ────────────────────────────
    // Only names whose swing is just STARTING — swing_stage "early", not
    // extended/exhausted — so premium is still cheap and there's room to run.
    // A name already +70% into its move (BIOA) is "late" and never shows here.
    // Rank by conviction × flow/price confluence + how much of the typical move
    // is still AHEAD (room). That's "get in before it explodes", not "chase".
    const earlyScore = (r) => {
      const conf = (r.swing_dir === "long" && r.edge_dir === "long")
                || (r.swing_dir === "short" && r.edge_dir === "short");
      const room = r.swing_med_pct ? Math.max(0, 1 - (r.swing_pct || 0) / r.swing_med_pct) : 0.4;
      return Math.abs(r.edge) * (conf ? 1.4 : 0.85) + room * 35;
    };
    const earlyPool = scored.filter(r =>
      r.swing_stage === "early" && r.edge != null && Math.abs(r.edge) >= 15);
    const earlyCount = earlyPool.length;
    const picks = earlyPool.map(r => ({ ...r, _es: earlyScore(r) }))
      .sort((a, b) => b._es - a._es).slice(0, 3)
      .map(r => ({ ...r, ticket: buildTicket(r) }));
    // ── Sector rotation (from the board, no extra fetch) ───────────────────
    // Net strong-long minus strong-short EDGE per sector → which sector the
    // flow is rotating INTO (leader) and OUT OF (laggard). A compact read so
    // you catch rotation without opening the Breadth tab.
    const secAgg = {};
    scored.forEach(r => {
      if (r.edge == null || !r.sector) return;
      const s = secAgg[r.sector] || (secAgg[r.sector] = { sector: r.sector, net: 0, n: 0 });
      s.n++;
      if (r.edge >= 25) s.net++; else if (r.edge <= -25) s.net--;
    });
    const secList = Object.values(secAgg).filter(s => s.n >= 3).sort((a, b) => b.net - a.net);
    const rotUp = secList.length && secList[0].net > 0 ? secList[0].sector : null;
    const rotDown = secList.length && secList[secList.length - 1].net < 0 ? secList[secList.length - 1].sector : null;
    // ── Regime / VIX (macro tape) ──────────────────────────────────────────
    const items = (mkt && mkt.instruments) || [];
    const regime = mkoRegime(items);
    const vixIt = items.find(i => i.key === "^VIX");
    const vixLast = vixIt && vixIt.last != null ? vixIt.last : null;
    const vixChg = vixIt ? (vixIt.change_pct || 0) : null;
    const vixBit = vixChg == null ? "—" : vixChg >= 0.5 ? "spiking" : vixChg <= -0.5 ? "easing" : "flat";
    // ── Opportunity score for selling premium (0-100) ──────────────────────
    // Anchor on IV-rank richness when we have it; nudge by VIX direction (a
    // spiking VIX punishes short-vol, easing rewards it) and by how much of the
    // book is throwing off actionable premium-sell setups.
    const haveIv = ivMedian != null;
    let score = haveIv ? ivMedian : 50;
    if (vixChg != null) score += vixChg <= -0.5 ? 8 : vixChg >= 1.5 ? -18 : vixChg >= 0.5 ? -10 : 0;
    score += clip((strongLong + strongShort) - 6, -6, 10) * 0.8;   // breadth of clean setups
    score = Math.round(clip(score, 0, 100));
    // ── Verdict ────────────────────────────────────────────────────────────
    const vixSpiking = vixChg != null && vixChg >= 1.5;
    let level, label, why;
    if (vixSpiking) { level = "off"; label = "Defensive"; why = "VIX spiking — premium is a trap, size down"; }
    else if (score >= 60 && (!haveIv || ivMedian >= 50)) {
      level = "on"; label = "Favorable"; why = haveIv ? `IV rank elevated · ${ripe} names ripe` : "vol easing · setups clean"; }
    else if (score <= 35 || (haveIv && ivMedian <= 30)) {
      level = "off"; label = "Thin premium"; why = haveIv ? "IV rank low — little to sell" : "quiet tape"; }
    else { level = "mixed"; label = "Neutral"; why = haveIv ? `IV rank middling · ${ripe} ripe` : "mixed conditions"; }
    // Directional tilt one-liner from the board.
    const tilt = strongLong > strongShort * 1.5 ? "favors longs"
      : strongShort > strongLong * 1.5 ? "favors shorts" : "balanced";
    const tiltTone = tilt === "favors longs" ? "up" : tilt === "favors shorts" ? "down" : "muted";
    return { level, label, why, score, ivMedian, ripe, ivTotal, haveIv, strongLong,
             strongShort, tilt, tiltTone, vixLast, vixBit, vixChg, picks, earlyCount,
             rotUp, rotDown, regime };
  }, [board, iv, mkt]);

  // Validate each pick's computed ticket against the LIVE option chain: the
  // real listed expiration (buys round up for theta cushion, sells round
  // down), the nearest listed strike, and the live bid/ask — so the ticket is
  // literally the order to place. Keyed on the pick symbols so it re-runs
  // only when the picks actually change; sharedJson caches per-contract 2min.
  const _picksKey = view && view.picks ? view.picks.map(p => p.symbol).join(",") : "";
  useEffect(() => {
    if (!_picksKey) return undefined;
    let stop = false;
    (async () => {
      const out = {};
      await Promise.all(view.picks.map(async (p) => {
        const tk = p.ticket;
        if (!tk || tk.strike == null) return;
        try {
          const d = await sharedJson(apiFetch,
            `/api/pick_ticket?symbol=${encodeURIComponent(p.symbol)}&right=${tk.right}&buy=${tk.buy ? 1 : 0}&strike=${tk.strike}&dte=${tk.dte}`, 120000);
          if (d && d.ticket) out[p.symbol] = d.ticket;
        } catch (_) { /* ticket falls back to the computed values */ }
      }));
      if (!stop) setChainTk(out);
    })();
    return () => { stop = true; };
  }, [_picksKey]);

  if (loading) return <div className="posture-card"><CardNote kind="loading">Reading the tape…</CardNote></div>;

  const v = view;
  const sellSide = (p) => p.prem_sell && p.prem_sell !== "—" ? p.prem_sell : p.setup;
  const fmtStrike = (s) => s == null ? "?" : (s % 1 ? s.toFixed(1) : String(s));
  const fmtExp = (e) => e ? `${parseInt(e.slice(5, 7))}/${parseInt(e.slice(8, 10))}` : "";
  // Snapshot a pick to the journal — captures everything on screen (price,
  // ticket, the move context, the reasoning, the posture at that moment) plus a
  // server timestamp, so accuracy can be reviewed later on the Journal tab.
  const journalPick = async (p) => {
    const tk = p.ticket || {};
    const ct = chainTk[p.symbol];   // chain-validated contract, when resolved
    const snap = {
      symbol: p.symbol, company: p.company || p.name || "", sector: p.sector || "",
      price: p.last, dir: p.swing_dir, swing_pct: p.swing_pct, swing_med_pct: p.swing_med_pct,
      swing_days: p.swing_days, swing_med_days: p.swing_med_days, edge: p.edge, stage: p.swing_stage,
      ticket: ct
        ? `${tk.buy ? "Buy" : "Sell"} $${ct.strike}${ct.right} ${ct.expiration}${ct.mid != null ? ` ~$${ct.mid}` : ""}`
        : (tk.text || sellSide(p)),
      action: tk.buy === undefined ? null : (tk.buy ? "buy" : "sell"),
      right: (ct && ct.right) || tk.right, strike: (ct && ct.strike) != null ? ct.strike : tk.strike,
      dte: (ct && ct.dte) != null ? ct.dte : tk.dte, target: tk.tgt,
      expiration: ct ? ct.expiration : null, entry_mid: ct ? ct.mid : null,
      why: tk.why || p.edge_tip || "",
      posture: v.label, score: v.score, regime: v.regime ? v.regime.label : null,
    };
    setLogErr(null);
    try {
      await okJson(await apiFetch("/api/pick_journal", { method: "POST", body: JSON.stringify(snap) }));
      setLogged(s => { const n = new Set(s); n.add(p.symbol); return n; });
    } catch (e) { setLogErr(`${p.symbol} not saved: ${e.message}`); }
  };
  return (
    <div className="posture-card">
      <div className="pc-head">
        <span className="pc-kicker" title="A market-wide read before you dig into names — reuses your Patterns favorability engine, IV-rank board, EDGE board and the macro tape.">Market posture</span>
        <span className="pc-src" title="Live — built from your own scans (watchlist EDGE, IV rank) and the macro strip.">live</span>
      </div>
      <div className={`pc-verdict pc-${v.level}`}>
        <span className="pc-badge">{v.label}</span>
        <span className="pc-why">{v.why}</span>
      </div>
      <div className="pc-scorewrap" title="0-100 favorability for selling premium right now: IV-rank richness, adjusted for VIX direction and how many clean setups your book is showing.">
        <div className="pc-score-row"><span>Opportunity</span><b className={`pc-${v.level}`}>{v.score}<small>/100</small></b></div>
        <div className="pc-bar"><div className={`pc-bar-fill pc-fill-${v.level}`} style={{ width: `${v.score}%` }} /></div>
      </div>
      <div className="pc-stats">
        <div title="Median volatility rank across your scanned universe (premium richness), and how many names are ripe (rank ≥ 50).">
          <span>IV rank</span>
          <b>{v.haveIv ? v.ivMedian : "—"}</b>
          <small>{v.haveIv ? `${v.ripe}/${v.ivTotal} ripe` : "scan pending"}</small>
        </div>
        <div title="Net directional lean of your EDGE board — count of strong long vs short setups.">
          <span>Flow tilt</span>
          <b className={`pc-${v.tiltTone === "up" ? "on" : v.tiltTone === "down" ? "off" : "mixed"}`}>{v.tilt.replace("favors ", "")}</b>
          <small>{v.strongLong}L · {v.strongShort}S</small>
        </div>
        <div title="Names whose move is just STARTING (early stage) with flow confirming — fresh entries with room to run and cheap premium. This is the pool your top picks come from.">
          <span>Early setups</span>
          <b className={v.earlyCount > 0 ? "pc-on" : ""}>{v.earlyCount}</b>
          <small>fresh entries</small>
        </div>
      </div>
      {(v.rotUp || v.rotDown) && (
        <div className="pc-rot" title="Where the options flow is rotating: the sector with the most net-bullish EDGE (into) vs the most net-bearish (out of). Full picture on the Breadth tab.">
          <span className="pc-rot-lbl">Rotation</span>
          {v.rotUp && <span className="pc-rot-in">▲ {v.rotUp}</span>}
          {v.rotDown && <span className="pc-rot-out">▼ {v.rotDown}</span>}
        </div>
      )}
      <div className="pc-picks">
        <div className="pc-picks-h" title="Names whose move is just starting — ranked by conviction and room left to run, NOT names already extended. Click to load one on the chart.">Early movers — get in cheap</div>
        {v.picks.length ? v.picks.map((p, i) => {
          const long = p.swing_dir === "long";
          const tk = p.ticket;
          const isLogged = logged.has(p.symbol);
          const ct = chainTk[p.symbol];
          const tktText = ct
            ? `${tk && tk.buy ? "Buy" : "Sell"} $${fmtStrike(ct.strike)}${ct.right} ${fmtExp(ct.expiration)}${ct.mid != null ? ` ~$${ct.mid.toFixed(2)}` : ""}`
            : (tk ? tk.text : sellSide(p));
          const tktWhy = (tk ? tk.why : "")
            + (ct ? ` — LISTED CONTRACT (validated against the live chain): $${fmtStrike(ct.strike)}${ct.right} exp ${ct.expiration} (${ct.dte}d)`
              + (ct.bid != null && ct.ask != null ? `, bid $${ct.bid} / ask $${ct.ask}` : "")
              + (ct.oi ? `, open interest ${ct.oi}` : "") + ". This is the exact order to place." : "");
          return (
          <div key={i} className="pc-pick" role="button" tabIndex={0} title={tktWhy}
               onClick={() => onSwitchTicker && onSwitchTicker(p.symbol)}
               onKeyDown={e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onSwitchTicker && onSwitchTicker(p.symbol); } }}>
            <div className="pc-pick-l1">
              <span className="pc-pick-sym">{p.symbol}</span>
              <span className={`pc-pick-stage ${long ? "up" : "down"}`}>{long ? "▲" : "▼"} {p.swing_pct != null ? Math.round(p.swing_pct) : "?"}% in</span>
            </div>
            <div className="pc-pick-l2">
              <span className={`pc-tkt ${tk && tk.buy ? "buy" : "sell"}`}>{tktText}</span>
              {tk && <span className="pc-tkt-tgt">{long ? "→" : "↓"} ${tk.tgt != null ? (tk.tgt % 1 ? tk.tgt.toFixed(1) : tk.tgt) : "?"}</span>}
            </div>
            <button className={`pc-pick-log${isLogged ? " done" : ""}`}
                    title={isLogged ? "Logged to your Picks Journal — snapshotted price, time & thesis. Click to log again." : "Log this pick to your Picks Journal (captures price, time, the ticket and the full reasoning so you can score it later)"}
                    onClick={e => { e.stopPropagation(); journalPick(p); }}>{isLogged ? "✓" : "＋"}</button>
          </div>
          );
        }) : <div className="pc-empty">No fresh setups — tape's extended, sit tight.</div>}
        {logErr && <div className="pc-empty down" role="alert">{logErr}</div>}
      </div>
    </div>
  );
}

function TickerLogo({ ticker }) {
  // Fallback chain — try several free logo CDNs in order, fall back to
  // text if all fail. We track loaded/error state explicitly because
  // mobile Safari sometimes renders the broken-image placeholder briefly
  // before firing onError, which produces an ugly "ticker?" box flash.
  // Until the image confirms it loaded, we render the text fallback so
  // users never see the broken-image glyph.
  const sources = React.useMemo(() => [
    `https://logo.synthfinance.com/ticker/${ticker}`,
    `https://financialmodelingprep.com/image-stock/${ticker}.png`,
    `https://assets.parqet.com/logos/symbol/${ticker}`,
  ], [ticker]);
  const [idx, setIdx] = React.useState(0);
  const [loaded, setLoaded] = React.useState(false);
  // Reset on ticker change
  React.useEffect(() => {
    setIdx(0);
    setLoaded(false);
  }, [ticker]);
  // Hard timeout per source — if the image hasn't loaded in 4s, advance
  // to the next source. Mobile Safari sometimes never fires onError on
  // slow/blocked images, leaving the broken-image placeholder visible.
  React.useEffect(() => {
    if (loaded) return undefined;
    if (idx >= sources.length) return undefined;
    const timer = setTimeout(() => {
      setIdx(i => i + 1);
    }, 4000);
    return () => clearTimeout(timer);
  }, [idx, loaded, sources.length]);
  // All sources exhausted: show text fallback
  if (idx >= sources.length) {
    return <div className="sb-ticker-symbol-fallback">{ticker}</div>;
  }
  // While loading: show text underneath, but render an invisible img to
  // probe the URL. Once it loads, swap to the image. This prevents the
  // broken-image glyph from ever flashing.
  return (
    <>
      {!loaded && <div className="sb-ticker-symbol-fallback">{ticker}</div>}
      <img
        key={`${ticker}-${idx}`}
        src={sources[idx]}
        alt=""
        aria-hidden="true"
        className="sb-ticker-logo"
        loading="eager"
        decoding="async"
        referrerPolicy="no-referrer"
        style={loaded ? undefined : { display: "none" }}
        onLoad={() => setLoaded(true)}
        onError={() => { setLoaded(false); setIdx(i => i + 1); }}
      />
    </>
  );
}

function VolSkewCard({ calls, puts, currentPrice, ticker, sugCall, sugPut, activeExpDate, chartColors }) {
  const svgRef = useRef(null);
  const [hover, setHover] = useState(null);  // {strike, callIv, putIv, x, y}

  // Reset hover whenever the underlying data changes so a stale hover
  // never points to a strike no longer in scope. This MUST run before any
  // of the early `return null` guards below — otherwise the hook count
  // changes between renders (sparse data returns early and skips it),
  // which throws React error #300 and trips the card's error boundary
  // until the user clicks Retry.
  useEffect(() => { setHover(null); }, [ticker, calls.length, puts.length]);

  // Filter to plausible IVs. Anything > 500% is almost certainly a stale
  // quote on a deep-ITM/OTM strike with no real bid; exclude it.
  const callsWithIv = calls.filter(c => c.iv && c.iv > 0 && c.iv < 5);
  const putsWithIv = puts.filter(p => p.iv && p.iv > 0 && p.iv < 5);
  if (callsWithIv.length < 4 && putsWithIv.length < 4) return null;

  const allStrikesK = Array.from(new Set([
    ...callsWithIv.map(c => c.strike),
    ...putsWithIv.map(p => p.strike),
  ])).sort((a, b) => a - b);
  const lo = currentPrice * 0.75, hi = currentPrice * 1.25;
  const ks = allStrikesK.filter(k => k >= lo && k <= hi);
  if (ks.length < 4) return null;

  const W = 1200, H = 240, pL = 56, pR = 16, pT = 24, pB = 32;
  const innerW = W - pL - pR, innerH = H - pT - pB;
  const xMin = ks[0], xMax = ks[ks.length - 1];
  const xScale = v => pL + ((v - xMin) / (xMax - xMin)) * innerW;

  // Y-scale ONLY uses IVs from the visible (±25% of spot) strike range,
  // and trims the top 2% percentile so a single freak quote doesn't
  // dictate the whole y-axis. This was the bug Jerry hit — y-axis went
  // to 450% even though no visible point came near that.
  const visCallIvs = callsWithIv.filter(c => c.strike >= lo && c.strike <= hi).map(c => c.iv);
  const visPutIvs  = putsWithIv .filter(p => p.strike >= lo && p.strike <= hi).map(p => p.iv);
  const visIvs = [...visCallIvs, ...visPutIvs].sort((a, b) => a - b);
  if (!visIvs.length) return null;
  const trimIdx = Math.max(0, Math.floor(visIvs.length * 0.98) - 1);
  const ivCeiling = visIvs[trimIdx];
  const iMin = Math.max(0, visIvs[0] * 0.92);
  const iMax = ivCeiling * 1.06;
  // Clamp values at iMax so any clipped freak quote sits on the top
  // edge instead of disappearing.
  const yScale = v => pT + (1 - (Math.min(v, iMax) - iMin) / (iMax - iMin)) * innerH;

  const buildPath = (rows) => {
    const sorted = [...rows].sort((a, b) => a.strike - b.strike).filter(r => r.strike >= lo && r.strike <= hi);
    if (!sorted.length) return "";
    return sorted.map((r, i) =>
      `${i === 0 ? "M" : "L"} ${xScale(r.strike)} ${yScale(r.iv)}`
    ).join(" ");
  };
  const callPath = buildPath(callsWithIv);
  const putPath = buildPath(putsWithIv);

  const nearestK = ks.reduce((a, b) => Math.abs(a - currentPrice) < Math.abs(b - currentPrice) ? a : b);
  const nearestCall = callsWithIv.find(c => c.strike === nearestK);
  const nearestPut = putsWithIv.find(p => p.strike === nearestK);
  const atmIv = (nearestCall && nearestPut)
    ? (nearestCall.iv + nearestPut.iv) / 2
    : (nearestCall ? nearestCall.iv : nearestPut ? nearestPut.iv : 0);

  const lookupIv = (rows, target) => {
    if (!rows.length) return null;
    const r = rows.reduce((a, b) => Math.abs(a.strike - target) < Math.abs(b.strike - target) ? a : b);
    return r.iv;
  };
  const otmPutIv = lookupIv(putsWithIv, currentPrice * 0.95);
  const otmCallIv = lookupIv(callsWithIv, currentPrice * 1.05);
  const skew25 = (otmPutIv && otmCallIv) ? (otmPutIv - otmCallIv) * 100 : null;

  // Persist daily snapshot for the trend sparkline (unchanged from v17).
  const SKEW_KEY = "weeklyOptionsTimer.skewHistory.v1";
  let skewHistory = [];
  try {
    const raw = localStorage.getItem(SKEW_KEY);
    const all = raw ? JSON.parse(raw) : {};
    const todayStr = new Date().toISOString().slice(0, 10);
    const list = all[ticker] || [];
    const last = list[list.length - 1];
    const sample = { d: todayStr, atm: atmIv, sk: skew25 };
    let updated;
    if (last && last.d === todayStr) {
      updated = [...list.slice(0, -1), sample];
    } else {
      updated = [...list, sample];
    }
    updated = updated.slice(-90);
    all[ticker] = updated;
    localStorage.setItem(SKEW_KEY, JSON.stringify(all));
    skewHistory = updated;
  } catch {}

  const xTicks = (() => {
    const ticks = [];
    const stepBase = Math.max(1, Math.round((xMax - xMin) / 8));
    const step = stepBase >= 50 ? 50 : stepBase >= 20 ? 20 : stepBase >= 10 ? 10 : 5;
    for (let v = Math.ceil(xMin / step) * step; v <= xMax; v += step) ticks.push(v);
    return ticks;
  })();
  const yTicks = [];
  {
    const range = iMax - iMin;
    const step = range > 1 ? 0.25 : range > 0.5 ? 0.1 : range > 0.2 ? 0.05 : 0.02;
    for (let v = Math.ceil(iMin / step) * step; v <= iMax; v += step) yTicks.push(v);
  }

  // Hover handler — converts mouse X back to a strike, then finds the
  // nearest call+put rows. Uses native pixel→viewBox math because the
  // SVG uses preserveAspectRatio and its pixel size != its viewBox.
  const onMove = (e) => {
    if (!svgRef.current) return;
    const rect = svgRef.current.getBoundingClientRect();
    const vbX = ((e.clientX - rect.left) / rect.width) * W;
    if (vbX < pL || vbX > W - pR) { setHover(null); return; }
    const targetK = xMin + ((vbX - pL) / innerW) * (xMax - xMin);
    const nearestVisK = ks.reduce((a, b) =>
      Math.abs(a - targetK) < Math.abs(b - targetK) ? a : b);
    const c = callsWithIv.find(x => x.strike === nearestVisK);
    const p = putsWithIv.find(x => x.strike === nearestVisK);
    if (!c && !p) { setHover(null); return; }
    setHover({ strike: nearestVisK, callRow: c, putRow: p });
  };

  return (
    <div className="card" style={{marginBottom: "var(--row-gap)"}}>
      <div className="card-head">
        <div>
          <div className="kicker">IV by strike · {activeExpDate.toLocaleDateString("en-US", {weekday: "short", month: "short", day: "numeric"})}</div>
          <div className="card-title">Volatility skew</div>
        </div>
        <div className="vs-stats">
          <div className="vs-stat">
            <div className="vs-stat-lbl">ATM IV</div>
            <div className="vs-stat-val">{(atmIv * 100).toFixed(1)}%</div>
          </div>
          {skew25 != null && (
            <div className="vs-stat">
              <div className="vs-stat-lbl">Skew (95% put · 105% call)</div>
              <div className={`vs-stat-val ${skew25 >= 0 ? "down" : "up"}`}>
                {skew25 >= 0 ? "+" : ""}{skew25.toFixed(1)} pts
              </div>
            </div>
          )}
          {skewHistory.length >= 2 && (() => {
            const sw = 110, sh = 36, sp = 3;
            const vals = skewHistory.map(h => h.sk).filter(v => v != null);
            if (vals.length < 2) return null;
            const vMin = Math.min(...vals), vMax = Math.max(...vals);
            const range = vMax - vMin || 1;
            const xS = i => sp + (i / Math.max(1, skewHistory.length - 1)) * (sw - 2 * sp);
            const yS = v => sp + (1 - (v - vMin) / range) * (sh - 2 * sp);
            const path = skewHistory.map((h, i) =>
              h.sk == null ? null : `${i === 0 ? "M" : "L"} ${xS(i)} ${yS(h.sk)}`
            ).filter(Boolean).join(" ");
            const last = skewHistory[skewHistory.length - 1];
            const first = skewHistory[0];
            const change = (last && first && last.sk != null && first.sk != null) ? (last.sk - first.sk) : 0;
            return (
              <div className="vs-stat">
                <div className="vs-stat-lbl">Skew · {skewHistory.length}d trend</div>
                <svg width={sw} height={sh} style={{display: "block"}}>
                  <line x1={sp} x2={sw - sp} y1={yS(0)} y2={yS(0)}
                        stroke={chartColors.fg3} strokeWidth="1" strokeDasharray="2 3" opacity="0.4" />
                  <path d={path} fill="none" stroke={chartColors.accent} strokeWidth="1.6" />
                  {skewHistory.length > 0 && (
                    <circle cx={xS(skewHistory.length - 1)} cy={yS(last.sk || 0)} r="2.5" fill={chartColors.accent} />
                  )}
                </svg>
                <div style={{fontSize: 10, color: change >= 0 ? "var(--down)" : "var(--up)", fontFamily: "var(--font-mono)"}}>
                  {change >= 0 ? "▲" : "▼"} {Math.abs(change).toFixed(1)} pts since first sample
                </div>
              </div>
            );
          })()}
        </div>
      </div>
      <div className="vs-svg-wrap" style={{position: "relative"}}>
        <svg ref={svgRef} viewBox={`0 0 ${W} ${H}`} className="vs-svg"
             onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
          <rect x="0" y="0" width={W} height={H} fill="transparent" />
          {yTicks.map(t => (
            <g key={`yg${t}`}>
              <line x1={pL} x2={W - pR} y1={yScale(t)} y2={yScale(t)} stroke="currentColor" opacity="0.06" />
              <text x={pL - 8} y={yScale(t) + 3} fontSize="10" textAnchor="end" fill={chartColors.fg3} fontFamily="ui-monospace, monospace">
                {(t * 100).toFixed(0)}%
              </text>
            </g>
          ))}
          {xTicks.map(t => (
            <g key={`xg${t}`}>
              <line x1={xScale(t)} x2={xScale(t)} y1={pT} y2={H - pB} stroke="currentColor" opacity="0.04" />
              <text x={xScale(t)} y={H - pB + 14} fontSize="10" textAnchor="middle" fill={chartColors.fg3} fontFamily="ui-monospace, monospace">
                ${t}
              </text>
            </g>
          ))}
          <line x1={xScale(currentPrice)} x2={xScale(currentPrice)} y1={pT} y2={H - pB}
                stroke={chartColors.fg2} strokeWidth="1" strokeDasharray="2 3" opacity="0.6" />
          <text x={xScale(currentPrice)} y={pT - 6} fontSize="10" textAnchor="middle"
                fill={chartColors.fg2} fontFamily="ui-monospace, monospace">spot</text>
          {sugCall > 0 && sugCall >= xMin && sugCall <= xMax && (
            <line x1={xScale(sugCall)} x2={xScale(sugCall)} y1={pT} y2={H - pB}
                  stroke={chartColors.up} strokeWidth="1" strokeDasharray="3 3" opacity="0.7" />
          )}
          {sugPut > 0 && sugPut >= xMin && sugPut <= xMax && (
            <line x1={xScale(sugPut)} x2={xScale(sugPut)} y1={pT} y2={H - pB}
                  stroke={chartColors.down} strokeWidth="1" strokeDasharray="3 3" opacity="0.7" />
          )}
          {callPath && <path d={callPath} fill="none" stroke={chartColors.up} strokeWidth="1.8" />}
          {putPath  && <path d={putPath}  fill="none" stroke={chartColors.down} strokeWidth="1.8" />}
          {callsWithIv.filter(c => c.strike >= lo && c.strike <= hi).map(c => (
            <circle key={`vc${c.strike}`} cx={xScale(c.strike)} cy={yScale(c.iv)} r="2.5"
                    fill={chartColors.up} opacity="0.85" />
          ))}
          {putsWithIv.filter(p => p.strike >= lo && p.strike <= hi).map(p => (
            <circle key={`vp${p.strike}`} cx={xScale(p.strike)} cy={yScale(p.iv)} r="2.5"
                    fill={chartColors.down} opacity="0.85" />
          ))}
          {/* Hover crosshair + emphasized markers on the closest strike */}
          {hover && (
            <g pointerEvents="none">
              <line x1={xScale(hover.strike)} x2={xScale(hover.strike)} y1={pT} y2={H - pB}
                    stroke={chartColors.fg2} strokeWidth="1" opacity="0.55" />
              {hover.callRow && (
                <circle cx={xScale(hover.strike)} cy={yScale(hover.callRow.iv)} r="5"
                        fill={chartColors.up} stroke="white" strokeWidth="1.5" />
              )}
              {hover.putRow && (
                <circle cx={xScale(hover.strike)} cy={yScale(hover.putRow.iv)} r="5"
                        fill={chartColors.down} stroke="white" strokeWidth="1.5" />
              )}
            </g>
          )}
        </svg>
        {hover && (
          <div className="vs-tooltip"
               style={{
                 left: `${(xScale(hover.strike) / W) * 100}%`,
                 top: 8,
               }}>
            <div className="vs-tt-head">${hover.strike.toFixed(2)}</div>
            {hover.callRow && (
              <div className="vs-tt-row">
                <span className="vs-tt-lbl up">Call IV</span>
                <span className="vs-tt-val">{(hover.callRow.iv * 100).toFixed(1)}%</span>
              </div>
            )}
            {hover.putRow && (
              <div className="vs-tt-row">
                <span className="vs-tt-lbl down">Put IV</span>
                <span className="vs-tt-val">{(hover.putRow.iv * 100).toFixed(1)}%</span>
              </div>
            )}
            {hover.callRow && hover.putRow && (
              <div className="vs-tt-row vs-tt-spread">
                <span className="vs-tt-lbl">P − C</span>
                <span className={`vs-tt-val ${(hover.putRow.iv - hover.callRow.iv) >= 0 ? "down" : "up"}`}>
                  {((hover.putRow.iv - hover.callRow.iv) * 100).toFixed(1)} pts
                </span>
              </div>
            )}
          </div>
        )}
      </div>
      <div className="legend" style={{marginTop: 8}}>
        <span className="item"><span className="swatch" style={{background: chartColors.up, height: 2}}></span>Call IV</span>
        <span className="item"><span className="swatch" style={{background: chartColors.down, height: 2}}></span>Put IV</span>
        <span className="item"><span className="swatch dashed" style={{borderColor: chartColors.fg2}}></span>Spot</span>
        {skew25 != null && skew25 > 0.5 && (
          <span className="item" style={{color: "var(--down)"}}>
            Put skew — downside is more expensive than upside
          </span>
        )}
        {skew25 != null && skew25 < -0.5 && (
          <span className="item" style={{color: "var(--up)"}}>
            Call skew — upside is more expensive than downside
          </span>
        )}
      </div>
    </div>
  );
}

function AnalystBoardCard({ apiFetch, onSwitchTicker }) {
  const [board, setBoard] = useState(null);
  const [err, setErr] = useState(null);
  const [days, setDays] = useState(2);
  const [fType, setFType] = useState("all");
  const [fDir, setFDir] = useState("all");
  const [fSector, setFSector] = useState("all");
  const [fCap, setFCap] = useState("all");
  const [fHigh, setFHigh] = useState(false);
  const [fToday, setFToday] = useState(false);
  const [q, setQ] = useState("");
  const pollRef = useRef(null);

  const load = async () => {
    try {
      const r = await apiFetch("/api/analyst_board");
      const d = await r.json();
      setBoard(d);
      return d;
    } catch (e) { setErr(String(e)); return null; }
  };

  useEffect(() => {
    // v3.98: resume polling when a scan is already in flight (Scan-all).
    load().then(d => {
      if (d && d.status && d.status.scanning && !pollRef.current) {
        pollRef.current = setInterval(async () => {
          const dd = await load();
          if (!dd || !dd.status || !dd.status.scanning) { clearInterval(pollRef.current); pollRef.current = null; }
        }, 4000);
      }
    });
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, []);

  const startScan = async () => {
    setErr(null);
    try { await apiFetch(`/api/analyst_board/scan?days=${days}&force=1`); }
    catch (e) { setErr(String(e)); return; }
    await load();
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = setInterval(async () => {
      const d = await load();
      if (!d || !d.status || !d.status.scanning) {
        clearInterval(pollRef.current); pollRef.current = null;
      }
    }, 4000);
  };

  const status = (board && board.status) || {};
  const actions = (board && board.actions) || [];
  const summary = (board && board.summary) || {};
  const scanning = !!status.scanning;

  const sectors = useMemo(
    () => Array.from(new Set(actions.map(a => a.sector).filter(Boolean))).sort(),
    [actions]
  );
  const capBucket = (mc) => {
    if (!mc) return "unknown";
    const b = mc / 1e9;
    if (b >= 200) return "mega"; if (b >= 50) return "large";
    if (b >= 10) return "mid"; return "small";
  };
  const filtered = useMemo(() => actions.filter(a => {
    if (fType !== "all" && a.action_class !== fType) return false;
    if (fDir !== "all" && a.direction !== fDir) return false;
    if (fSector !== "all" && a.sector !== fSector) return false;
    if (fCap !== "all" && capBucket(a.market_cap) !== fCap) return false;
    if (fHigh && a.importance !== "high") return false;
    if (fToday) {
      const dt = new Date(String(a.date || "").slice(0, 10) + "T00:00:00");
      const today = new Date(); today.setHours(0, 0, 0, 0);
      if (isNaN(dt) || Math.round((today - dt) / 86400000) !== 0) return false;
    }
    if (q) {
      const s = q.toLowerCase();
      if (!String(a.ticker || "").toLowerCase().includes(s) &&
          !String(a.firm || "").toLowerCase().includes(s)) return false;
    }
    return true;
  }), [actions, fType, fDir, fSector, fCap, fHigh, fToday, q]);
  const [visRows, moreCtl] = useBoundedList(filtered);

  const fmtPct = (v) => v == null ? "—" : (v >= 0 ? "+" : "") + Number(v).toFixed(2) + "%";
  const fmtCap = fmtMktCap;
  const fmt$ = (v) => fmtUsd(v);
  const fmtDate = (d) => {
    if (!d) return "";
    const s = String(d).slice(0, 10);
    const dt = new Date(s + "T00:00:00");
    if (isNaN(dt)) return s;
    const today = new Date(); today.setHours(0, 0, 0, 0);
    const days = Math.round((today - dt) / 86400000);
    const rel = days <= 0 ? "today" : days === 1 ? "yesterday" : `${days}d ago`;
    const md = dt.toLocaleDateString(undefined, { month: "short", day: "numeric" });
    return `${md} · ${rel}`;
  };
  const actLabel = { upgrade: "Upgrade", downgrade: "Downgrade", initiate: "Initiation", reiterate: "Reiterate", target_change: "PT change" };

  const Chips = ({ rows, withScore }) => (
    <div className="ab-chips">
      {(rows || []).length === 0 && <span className="muted" style={{ fontSize: 12 }}>—</span>}
      {(rows || []).map((a, i) => (
        <button key={a.ticker + i} className={`ab-chip ab-${a.direction || "neutral"}`}
                onClick={() => onSwitchTicker(a.ticker)} title={(a.reasons || []).join(" · ")}>
          {a.ticker}{a.multi_count > 1 ? ` ·${a.multi_count}` : ""}
          {withScore && <b>{Math.round(a.score)}</b>}
        </button>
      ))}
    </div>
  );

  const SummaryBox = ({ title, children, tone }) => (
    <div className={`ab-sumbox ${tone || ""}`}>
      <div className="ab-sumbox-title">{title}</div>
      {children}
    </div>
  );

  return (
    <div className="card ab-card">
      <div className="card-head">
        <div>
          <div className="kicker">Pre-market game plan</div>
          <div className="card-title">Analyst actions that matter</div>
        </div>
        <div className="ab-controls">
          <select className="sb-select ab-days" value={days} onChange={e => setDays(+e.target.value)} title="How far back to look for fresh actions">
            <option value={1}>Today</option>
            <option value={2}>2 days</option>
            <option value={3}>3 days</option>
            <option value={7}>1 week</option>
          </select>
          <button className="scan-run-btn" onClick={startScan} disabled={scanning}>
            {scanning ? "Scanning…" : "Scan now"}
          </button>
        </div>
      </div>

      <div className="ab-status">
        {status.last_scan
          ? <span>Last scan {new Date(status.last_scan).toLocaleString()} · {status.universe_size || 0} names · {actions.length} actions</span>
          : <span className="muted">No scan yet — click <b>Scan now</b> (a full ~600-name scan takes a few minutes).</span>}
        <span className="muted"> · Auto-scans weekdays 8:00 AM ET</span>
        {err && <span className="ab-err"> · {err}</span>}
      </div>
      {scanning && (
        <div className="ab-progress">
          <div className="ab-progress-bar" style={{ width: `${status.total ? (status.scanned / status.total * 100) : 0}%` }}></div>
          <span className="ab-progress-txt">{status.scanned || 0} / {status.total || 0}</span>
        </div>
      )}

      {actions.length > 0 && (
        <div className="ab-summary">
          <SummaryBox title="Top bullish" tone="up"><Chips rows={summary.top_bullish} withScore /></SummaryBox>
          <SummaryBox title="Top bearish" tone="down"><Chips rows={summary.top_bearish} withScore /></SummaryBox>
          <SummaryBox title="Multiple firms"><Chips rows={summary.multi_action} /></SummaryBox>
          <SummaryBox title="Biggest pre-market"><Chips rows={summary.biggest_premarket} /></SummaryBox>
          <SummaryBox title="Looks meaningful" tone="up"><Chips rows={summary.meaningful} withScore /></SummaryBox>
          <SummaryBox title="Weak / suspicious" tone="warn"><Chips rows={summary.suspicious} /></SummaryBox>
          <SummaryBox title="Sectors — bullish">
            <div className="ab-sectors">{(summary.sectors_positive || []).map(s => <span key={s.sector} className="ab-sectchip up">{s.sector}<b>{s.count}</b></span>)}</div>
          </SummaryBox>
          <SummaryBox title="Sectors — bearish">
            <div className="ab-sectors">{(summary.sectors_negative || []).map(s => <span key={s.sector} className="ab-sectchip down">{s.sector}<b>{s.count}</b></span>)}</div>
          </SummaryBox>
          <SummaryBox title="Watch after open"><Chips rows={summary.watch_after_open} withScore /></SummaryBox>
        </div>
      )}

      {actions.length > 0 && (
        <div className="ab-filters">
          <input className="sb-select ab-search" placeholder="Ticker or firm…" value={q} onChange={e => setQ(e.target.value)} />
          <select className="sb-select" value={fType} onChange={e => setFType(e.target.value)}>
            <option value="all">All actions</option>
            <option value="upgrade">Upgrades</option>
            <option value="downgrade">Downgrades</option>
            <option value="initiate">Initiations</option>
            <option value="target_change">PT changes</option>
            <option value="reiterate">Reiterations</option>
          </select>
          <select className="sb-select" value={fDir} onChange={e => setFDir(e.target.value)}>
            <option value="all">Bull & bear</option>
            <option value="bull">Bullish</option>
            <option value="bear">Bearish</option>
          </select>
          <select className="sb-select" value={fCap} onChange={e => setFCap(e.target.value)}>
            <option value="all">Any cap</option>
            <option value="mega">Mega (≥$200B)</option>
            <option value="large">Large ($50–200B)</option>
            <option value="mid">Mid ($10–50B)</option>
            <option value="small">Small (&lt;$10B)</option>
          </select>
          <select className="sb-select" value={fSector} onChange={e => setFSector(e.target.value)}>
            <option value="all">All sectors</option>
            {sectors.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
          <label className="ab-toggle"><input type="checkbox" checked={fToday} onChange={e => setFToday(e.target.checked)} /> Today only</label>
          <label className="ab-toggle"><input type="checkbox" checked={fHigh} onChange={e => setFHigh(e.target.checked)} /> High impact only</label>
        </div>
      )}

      <div className="ab-board">
        {actions.length === 0 && !scanning && (
          <div className="ab-empty">No analyst actions yet. Run a scan to build this morning's board.</div>
        )}
        {visRows.map((a, i) => (
          <div key={a.ticker + a.firm + i} className="ab-row" onClick={() => onSwitchTicker(a.ticker)} title="Open this ticker on the Trade tab">
            <div className={`ab-scorebadge imp-${a.importance}`}>{Math.round(a.score)}</div>
            <div className="ab-rowmain">
              <div className="ab-rowtop">
                <span className="ab-tk">{a.ticker}</span>
                <span className={`ab-pill ab-${a.direction}`}>{actLabel[a.action_class] || a.action_class}</span>
                {a.multi_count > 1 && <span className="ab-pill ab-multi">{a.multi_count} firms</span>}
                {a.suspicious && <span className="ab-pill ab-warn">weak move</span>}
                {a.date && <span className="ab-datepill" title={`Analyst action dated ${a.date}`}>{fmtDate(a.date)}</span>}
                {a.company && <span className="ab-company">{a.company}</span>}
                <span className="ab-sector">{a.sector}</span>
              </div>
              <div className="ab-rowsub">
                <span className="ab-firm">{a.firm || "—"}</span>
                {(a.prior_grade || a.new_grade) && <span>{a.prior_grade || "—"} → <b>{a.new_grade || "—"}</b></span>}
                {(a.prior_target || a.new_target) && <span>PT {fmt$(a.prior_target)} → <b>{fmt$(a.new_target)}</b>{a.target_change_pct != null ? ` (${fmtPct(a.target_change_pct)})` : ""}</span>}
                <span className={`ab-pm ${(a.premarket_pct || 0) >= 0 ? "up" : "down"}`}>{fmtPct(a.premarket_pct)} pre</span>
                <span className="ab-cap">{fmtCap(a.market_cap)}</span>
              </div>
              {a.reasons && a.reasons.length > 0 && <div className="ab-reasons">{a.reasons.join(" · ")}</div>}
            </div>
          </div>
        ))}
        {moreCtl}
      </div>
    </div>
  );
}

// Shared money formatters for the Discover boards. Comma thousands
// separators everywhere; market caps roll up to T / B / M.
function fmtUsd(v, dp) {
  if (v == null || isNaN(v)) return "—";
  const d = dp == null ? 2 : dp;
  return "$" + Number(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
}
// Debt and cash flow in the filer's own currency (v5.39): dollars as $, any
// other currency named, so kroner never read as dollars.
function wlDebt$(v, ccy) {
  if (v == null || !isFinite(v)) return "—";
  const a = Math.abs(v), c = !ccy || ccy === "USD" ? "$" : `${ccy} `;
  const s = a >= 1e12 ? `${(a / 1e12).toFixed(1)}T` : a >= 1e9 ? `${(a / 1e9).toFixed(1)}B`
    : a >= 1e6 ? `${Math.round(a / 1e6)}M` : `${Math.round(a)}`;
  return `${v < 0 ? "-" : ""}${c}${s}`;
}

function fmtMktCap(v) {
  if (!v) return "—";
  if (v >= 1e12) return "$" + (v / 1e12).toLocaleString(undefined, { maximumFractionDigits: 2 }) + "T";
  if (v >= 1e9)  return "$" + (v / 1e9).toLocaleString(undefined, { maximumFractionDigits: 1 }) + "B";
  if (v >= 1e6)  return "$" + (v / 1e6).toLocaleString(undefined, { maximumFractionDigits: 0 }) + "M";
  return "$" + Number(v).toLocaleString();
}

// Finviz-style market-cap buckets for the watchlist screener. Each is
// [value, label, predicate(marketCapInDollars)].
const MCAP_BUCKETS = [
  ["all",    "All caps",            () => true],
  ["mega",   "Mega ($200B+)",       mc => mc >= 200e9],
  ["large",  "Large ($10–200B)",    mc => mc >= 10e9 && mc < 200e9],
  ["mid",    "Mid ($2–10B)",        mc => mc >= 2e9 && mc < 10e9],
  ["small",  "Small ($300M–2B)",    mc => mc >= 300e6 && mc < 2e9],
  ["micro",  "Micro ($50–300M)",    mc => mc >= 50e6 && mc < 300e6],
  ["nano",   "Nano (<$50M)",        mc => mc > 0 && mc < 50e6],
  ["plarge", "+Large (>$10B)",      mc => mc >= 10e9],
  ["pmid",   "+Mid (>$2B)",         mc => mc >= 2e9],
  ["psmall", "+Small (>$300M)",     mc => mc >= 300e6],
  ["pmicro", "+Micro (>$50M)",      mc => mc >= 50e6],
  ["nlarge", "-Large (<$200B)",     mc => mc > 0 && mc < 200e9],
  ["nmid",   "-Mid (<$10B)",        mc => mc > 0 && mc < 10e9],
  ["nsmall", "-Small (<$2B)",       mc => mc > 0 && mc < 2e9],
  ["nmicro", "-Micro (<$300M)",     mc => mc > 0 && mc < 300e6],
];
const MCAP_PRED = Object.fromEntries(MCAP_BUCKETS.map(([v, , fn]) => [v, fn]));

// Watchlist Edge model. Collapses the per-stock options-flow fields into a
// single signed conviction score in [-100, +100]: positive = long candidate,
// negative = short. All from data already loaded — no extra UW cost.
//
// Quant principles applied:
//  - Normalize before comparing: premium is judged size-free (lean ratios)
//    and by cross-sectional rank of net premium / market cap, so a small-cap
//    whale bet outranks mega-cap background noise.
//  - Confluence: direction blends flow $ lean, ask-side aggression, sweeps,
//    UW flow score, the stock's SECTOR tilt, and price-trend structure.
//  - Direction x conviction: a clean stacked setup scores high; a muddy one
//    scores low even if it leans the same way (quality, premium rank, rel-vol,
//    alert count, and price agreement drive conviction).
//  - Risk gate: earnings within 7 days halves the score and flags the row.
// How fresh is a row's options-flow? Names in the per-scan live-flow budget are
// fetched fresh; the rest carry their last fetch time. Returns a tone + label
// for the little dot next to EDGE so live vs cached is glanceable.
function flowFreshness(ts) {
  if (!ts) return null;
  let ms;
  try { ms = Date.now() - new Date(ts).getTime(); } catch (_) { return null; }
  if (!(ms >= 0)) return null;
  const min = ms / 60000;
  if (min < 20) return { tone: "fresh", label: "is live" };
  if (min < 60) return { tone: "ok", label: `${Math.round(min)}m old` };
  const hr = min / 60;
  if (hr < 24) return { tone: hr >= 6 ? "stale" : "ok", label: `${Math.round(hr)}h old` };
  return { tone: "stale", label: `${Math.round(hr / 24)}d old` };
}

// Memoized front for computeWatchlistEdges. Since sharedJson gives every
// component the SAME board object, keying by the rows array reference means
// the 1,285-row EDGE pass runs ONCE per board version instead of once per
// component (posture card, context bar, watchlist table all use it).
const _EDGE_MEMO = new WeakMap();
function edgesFor(rows) {
  if (!rows || !rows.length) return [];
  let v = _EDGE_MEMO.get(rows);
  if (!v) { v = computeWatchlistEdges(rows); _EDGE_MEMO.set(rows, v); }
  return v;
}

function computeWatchlistEdges(rows) {
  if (!rows || !rows.length) return rows || [];
  const clip = (x, a, b) => Math.max(a, Math.min(b, x));

  // Sector tilt: net-premium lean per sector, size-free, in [-1, +1].
  const secAgg = new Map();
  rows.forEach(r => {
    if (!r.flow_available) return;
    const k = r.sector || "—";
    const s = secAgg.get(k) || { bull: 0, bear: 0 };
    s.bull += r.call_prem || 0; s.bear += r.put_prem || 0;
    secAgg.set(k, s);
  });
  const sectorTilt = new Map();
  secAgg.forEach((v, k) => {
    const tot = v.bull + v.bear;
    sectorTilt.set(k, tot > 0 ? (v.bull - v.bear) / tot : 0);
  });

  // Cross-sectional rank of premium intensity (|net prem| / market cap).
  const intens = rows.filter(r => r.flow_available)
    .map(r => (r.market_cap > 0 ? Math.abs(r.net_prem || 0) / r.market_cap : 0))
    .sort((a, b) => a - b);
  const pctRank = (x) => {
    if (!intens.length) return 0;
    let lo = 0, hi = intens.length;
    while (lo < hi) { const m = (lo + hi) >> 1; if (intens[m] <= x) lo = m + 1; else hi = m; }
    return lo / intens.length;
  };

  return rows.map(r => {
    if (!r.flow_available) return { ...r, edge: null, setup: null, prem_sell: null, edge_er: false, edge_tip: "No flow data — run a scan" };
    const cp = r.call_prem || 0, pp = r.put_prem || 0;
    const ac = r.ask_call_prem || 0, ap = r.ask_put_prem || 0;
    const cs = r.call_sweeps || 0, ps = r.put_sweeps || 0;

    // Direction: size-free leans, positive = bullish.
    const premTilt  = (cp - pp) / (cp + pp + 1);
    const askTilt   = (ac - ap) / (ac + ap + 1);
    const sweepTilt = (cs - ps) / (cs + ps + 1);
    const flowTilt  = clip((r.flow_net || 0) / 60, -1, 1);
    const secTilt   = sectorTilt.get(r.sector || "—") || 0;
    const trendTilt = clip((r.from_ma50 != null ? r.from_ma50 : 0) / 15, -1, 1);
    const D = 0.28 * premTilt + 0.20 * askTilt + 0.16 * flowTilt
            + 0.08 * sweepTilt + 0.16 * secTilt + 0.12 * trendTilt;

    // Price-trend confirmation shrinks (never flips) conviction on divergence.
    const agreeMult = r.flow_agree === "agrees" ? 1.0 : r.flow_agree === "disagrees" ? 0.55 : 0.8;

    // Conviction (cleanliness of the signal), ~0.15..1.0.
    const intensityPct = pctRank(r.market_cap > 0 ? Math.abs(r.net_prem || 0) / r.market_cap : 0);
    const quality = clip((r.flow_quality || 0) / 100, 0, 1);
    const relvol  = clip((r.rel_vol || 0) / 2, 0, 1);
    const alerts  = clip((r.flow_alerts || 0) / 15, 0, 1);
    const K = 0.15 + 0.25 * quality + 0.25 * intensityPct + 0.20 * relvol + 0.15 * alerts;

    let edge = 100 * D * agreeMult * (0.4 + 0.6 * K);
    const er = r.days_to_earnings != null && r.days_to_earnings >= 0 && r.days_to_earnings <= 7;
    if (er) edge *= 0.5;                       // earnings: flag + dampen
    edge = Math.round(clip(edge, -100, 100));

    const dir = edge >= 15 ? "long" : edge <= -15 ? "short" : "mixed";
    const strength = Math.abs(edge) >= 50 ? "strong" : Math.abs(edge) >= 25 ? "building" : "weak";
    let setup = dir === "long" ? "Long" : dir === "short" ? "Short" : "Mixed";
    if (dir !== "mixed") setup += " · " + strength;

    // Premium-selling lens (both lenses): sell puts under bullish flow, sell
    // calls under bearish — flag squeeze risk when CC-Risk is high.
    let prem_sell = "—";
    if (dir === "long") prem_sell = "Sell puts";
    else if (dir === "short") prem_sell = (r.flow_cc_risk != null && r.flow_cc_risk >= 60) ? "Sell calls ⚠" : "Sell calls";

    // Driver breakdown for the hover tooltip.
    const parts = [];
    const tag = (label, v) => { if (Math.abs(v) >= 0.08) parts.push((v > 0 ? "+" : "−") + label); };
    tag("flow$", premTilt); tag("ask-side", askTilt); tag("sweeps", sweepTilt);
    tag("flow-score", flowTilt); tag("sector", secTilt); tag("trend", trendTilt);
    let tip = `Edge ${edge > 0 ? "+" : ""}${edge} (${setup}). Drivers: ${parts.join(", ") || "balanced"}.`;
    tip += ` Conviction: quality ${Math.round(quality * 100)}, premium-rank ${Math.round(intensityPct * 100)}, ${r.rel_vol || 0}× vol`;
    tip += r.flow_agree === "agrees" ? ", price confirms" : r.flow_agree === "disagrees" ? ", price diverges" : "";
    if (er) tip += `. ⚠ Earnings in ${r.days_to_earnings}d — score halved`;
    return { ...r, edge, setup, prem_sell, edge_er: er, edge_dir: dir, edge_tip: tip };
  });
}


// MM-DD-YYYY (e.g. 6-19-2026) from an ISO YYYY-MM-DD string.
function fmtSwingDate(s) {
  if (!s) return "—";
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(s));
  if (!m) return String(s);
  return `${+m[2]}-${+m[3]}-${m[1]}`;
}

function NewsCard({ apiFetch, ticker, companyName }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState(null);
  const [src, setSrc] = useState("all");
  const still = useStillOn(ticker);

  const load = async (sym) => {
    if (!sym) return;
    setLoading(true); setErr(null);
    try {
      const nm = companyName ? `&name=${encodeURIComponent(companyName)}` : "";
      const r = await apiFetch(`/api/news?symbol=${encodeURIComponent(sym)}${nm}`);
      const d = await r.json();
      if (!still()) return;
      if (d.error && !(d.items || []).length) setErr(d.error); else setData(d);
    } catch (e) { if (still()) setErr(String(e)); }
    if (still()) setLoading(false);
  };
  useEffect(() => { setData(null); }, [ticker]);
  useEffect(() => { setSrc("all"); load(ticker); /* eslint-disable-next-line */ }, [ticker, companyName]);

  const items = (data && data.items) || [];
  const sources = (data && data.sources) || [];
  const shown = items.filter(i => src === "all" || i.source === src);

  return (
    <div className="card ab-card">
      <div className="card-head">
        <div>
          <div className="kicker">News · {ticker}</div>
          <div className="card-title">Latest headlines</div>
        </div>
        <div className="ab-controls">
          <button className="scan-run-btn" onClick={() => load(ticker)} disabled={loading}>
            {loading ? "Loading…" : "Refresh"}
          </button>
        </div>
      </div>

      {err && <div className="ab-status"><span className="ab-err">{err}</span></div>}
      {loading && !data && (
        <div className="skel-list">
          {[0, 1, 2, 3, 4].map(i => (
            <div key={i} className="skel-row">
              <span className="skel skel-when" /><span className="skel skel-line" /><span className="skel skel-tag" />
            </div>
          ))}
        </div>
      )}
      {data && (
        <div className="ab-status">
          {items.length} headlines from {sources.length} source{sources.length === 1 ? "" : "s"}
          {" "}· aggregated from Yahoo Finance &amp; Finnhub (free)
        </div>
      )}

      {sources.length > 1 && (
        <div className="news-srcnav">
          <button type="button" className={src === "all" ? "active" : ""} onClick={() => setSrc("all")}>All ({items.length})</button>
          {sources.map(s => (
            <button key={s} type="button" className={src === s ? "active" : ""} onClick={() => setSrc(s)}>
              {s} ({items.filter(i => i.source === s).length})
            </button>
          ))}
        </div>
      )}

      {shown.length > 0 ? (
        <div className="news-list">
          {shown.map((it, i) => (
            <a key={i} className="news-row" href={it.url || "#"} target="_blank" rel="noopener noreferrer"
               title={it.summary || it.title}>
              <span className="news-when">
                <span className="news-abs">{it.date_label || "—"}</span>
                <span className="news-age">{it.time_label || it.age || ""}</span>
              </span>
              <span className="news-body">
                <span className="news-title">
                  {it.title}
                  {it.day_change != null && (
                    <span className={`news-chg ${it.day_change >= 0 ? "up" : "down"}`}>
                      {it.day_change >= 0 ? "+" : ""}{it.day_change}%
                    </span>
                  )}
                </span>
                {it.summary && <span className="news-summary">{it.summary}</span>}
              </span>
              <span className="news-src">{it.source}</span>
            </a>
          ))}
        </div>
      ) : (!err && !loading && <div className="ab-empty">No recent headlines for {ticker}.</div>)}
    </div>
  );
}

// ── TradingView Charting Library integration ────────────────────────────
// Activates ONLY when the licensed library files are present at
// /charting_library/charting_library.standalone.js (committed by the owner
// after TradingView grants access). Until then, callers fall back to the
// open-source Lightweight Charts SwingChart below. Untested until the real
// library files are in the repo — will be tuned once they are.
const _dms = (d) => Date.parse(String(d) + "T00:00:00Z");

function makeSwingDatafeed(apiFetch) {
  return {
    onReady: (cb) => setTimeout(() => cb({
      supported_resolutions: ["1D"], supports_time: true,
      supports_marks: false, supports_timescale_marks: false,
    }), 0),
    searchSymbols: (_u, _e, _t, onResult) => onResult([]),
    resolveSymbol: (name, onResolve) => setTimeout(() => onResolve({
      name, ticker: name, description: name, type: "stock",
      session: "0930-1600", timezone: "America/New_York", exchange: "",
      minmov: 1, pricescale: 100, has_intraday: false,
      supported_resolutions: ["1D"], volume_precision: 0, data_status: "streaming",
    }), 0),
    getBars: (symbolInfo, _res, periodParams, onResult, onError) => {
      apiFetch(`/api/swings?symbol=${encodeURIComponent(symbolInfo.name)}&period=2y`)
        .then(r => r.json())
        .then(d => {
          const bars = (d.bars || [])
            .map(b => ({ time: _dms(b.t), open: b.o, high: b.h, low: b.l, close: b.c, volume: b.v }))
            .filter(x => x.time / 1000 >= periodParams.from && x.time / 1000 <= periodParams.to)
            .sort((a, b) => a.time - b.time);
          onResult(bars, { noData: bars.length === 0 });
        })
        .catch(e => onError(String(e)));
    },
    subscribeBars: () => {}, unsubscribeBars: () => {},
  };
}

function TVAdvancedChart({ apiFetch, ticker, data, fallback }) {
  const ref = useRef(null);
  const widgetRef = useRef(null);
  const [mode, setMode] = useState("loading");   // loading | tv | fallback
  const [collapsed, setCollapsed] = useState(() => (typeof window !== "undefined" && window.innerWidth <= 900));

  // Detect whether the licensed library is available (load the script once).
  useEffect(() => {
    let cancelled = false;
    const done = (ok) => { if (!cancelled) setMode(ok ? "tv" : "fallback"); };
    if (window.TradingView && window.TradingView.widget) { done(true); return; }
    // Only attempt to load the licensed Charting Library when explicitly
    // enabled (set window.__CHARTING_LIBRARY = true in config.js once the
    // files are committed). Otherwise go straight to the Lightweight chart —
    // no wasted 404 request or loading flash for everyone else.
    const enabled = window.__CHARTING_LIBRARY === true ||
                    (window.__APP_CONFIG && window.__APP_CONFIG.chartingLibrary === true);
    if (!enabled) { done(false); return; }
    const timer = setTimeout(() => done(false), 5000);
    const finish = (ok) => { clearTimeout(timer); done(ok); };
    const existing = document.getElementById("tv-charting-lib");
    if (existing) {
      if (existing.dataset.loaded === "1") { finish(true); return () => { cancelled = true; clearTimeout(timer); }; }
      existing.addEventListener("load", () => finish(true));
      existing.addEventListener("error", () => finish(false));
      return () => { cancelled = true; clearTimeout(timer); };
    }
    const s = document.createElement("script");
    s.id = "tv-charting-lib";
    s.src = "/charting_library/charting_library.standalone.js";
    s.onload = () => { s.dataset.loaded = "1"; finish(true); };
    s.onerror = () => finish(false);
    document.head.appendChild(s);
    return () => { cancelled = true; clearTimeout(timer); };
  }, []);

  // Create the TradingView widget + draw the swing overlays.
  useEffect(() => {
    if (mode !== "tv" || collapsed || !ref.current || !window.TradingView) return;
    let widget;
    try {
      widget = new window.TradingView.widget({
        container: ref.current, library_path: "/charting_library/",
        datafeed: makeSwingDatafeed(apiFetch), symbol: ticker, interval: "1D",
        theme: "dark", autosize: true, timezone: "America/New_York",
        disabled_features: ["use_localstorage_for_settings", "header_symbol_search", "header_compare"],
      });
      widgetRef.current = widget;
      widget.onChartReady(() => {
        try {
          const chart = widget.activeChart();
          const lastT = data && data.bars && data.bars.length ? _dms(data.bars[data.bars.length - 1].t) / 1000 : null;
          const drawSwing = (s, color) => chart.createMultipointShape(
            [{ time: _dms(s.low_date) / 1000, price: s.low_price },
             { time: _dms(s.high_date) / 1000, price: s.high_price }],
            { shape: "trend_line", lock: true, disableSave: true, disableSelection: true,
              overrides: { linecolor: color, linewidth: 2, linestyle: 0 } });
          (data.swings || []).forEach(s => drawSwing(s, "#22c55e"));
          (data.down_swings || []).forEach(s => drawSwing(s, "#ef4444"));
          const a = data && data.analysis;
          if (a && a.status === "ok" && lastT) {
            const hline = (price, color, txt) => { if (price == null) return; chart.createShape(
              { time: lastT, price }, { shape: "horizontal_line", lock: true, disableSelection: true,
                overrides: { linecolor: color, linestyle: 2, showLabel: true, text: txt } }); };
            if (a.targets) { hline(a.targets[1] && a.targets[1].price, "#22c55e", "median"); hline(a.targets[2] && a.targets[2].price, "#15803d", "aggr"); }
            if (a.trade_plan) hline(a.trade_plan.invalidation, "#ef4444", "invalidation");
            hline(a.current_price, "rgba(255,255,255,0.6)", "now");
          }
        } catch (e) { console.warn("[swing-tv] overlay draw failed:", e); }
      });
    } catch (e) {
      console.warn("[swing-tv] widget init failed, falling back:", e);
      setMode("fallback");
    }
    return () => { try { if (widgetRef.current) widgetRef.current.remove(); } catch (e) {} widgetRef.current = null; };
    /* eslint-disable-next-line */
  }, [mode, ticker, collapsed]);

  if (mode === "fallback") return fallback;
  return (
    <div className="swing-chart-block">
      <div className="swing-chart-head">
        <button className="swing-chart-toggle" onClick={() => setCollapsed(c => !c)}>
          {collapsed ? "▸" : "▾"} Swing chart <span className="swing-tv-badge">TradingView</span>
        </button>
      </div>
      {!collapsed && mode === "loading" && <div className="ab-status muted">Loading TradingView charting library…</div>}
      {!collapsed && mode === "tv" && <div className="swing-chart swing-chart-tv" ref={ref} />}
    </div>
  );
}

// Market cap (v5.47): the Trade chart's Price | Mkt cap setting applies
// here too. The candles are each day's price times that day's filed count
// (capState, with the same price check); a swing's ends are at their own
// days' counts, the level lines (now, targets, zones) at today's; the axis
// reads $T/$B, the legend gives both, and the shares strip runs under the
// candles.
function SwingChart({ data, focusKey, onPickSwing, onClearFocus, capMode = "price", onCapMode = null, shareHist = null }) {
  const LC = window.LightweightCharts;
  const MC = window.MarketCap;
  const wrapRef = useRef(null);
  const chartRef = useRef(null);
  const candleRef = useRef(null);
  const volRef = useRef(null);
  const overlayRef = useRef({ lines: [], priceLines: [] });
  // Down defaults ON (v3.96 — Jerry wants both directions visible on open).
  // Labels default OFF on phones: the % tags collide at phone width once
  // both directions draw; the Labels toggle re-enables them.
  const [show, setShow] = useState(() => {
    const phone = typeof window !== "undefined" && window.innerWidth <= 760;
    return { markers: true, lines: true, up: true, down: true, current: true, targets: true, zones: true, labels: !phone };
  });
  const [ohlc, setOhlc] = useState(null);  // crosshair hover readout (O/H/L/C/Chg/Vol)
  const [collapsed, setCollapsed] = useState(() => (typeof window !== "undefined" && window.innerWidth <= 900));

  const bars = (data && data.bars) || [];
  const upSw = (data && data.swings) || [];
  const downSw = (data && data.down_swings) || [];
  const a = data && data.analysis;
  const rv = data && data.reversal;

  const UPC = "#22c55e", DNC = "#ef4444";

  const capView = useMemo(() => {
    if (capMode !== "cap" || !MC || !bars.length) return null;
    return MC.capState(shareHist, bars.map(b => ({ date: b.t, open: b.o, high: b.h, low: b.l, close: b.c, volume: b.v })),
                       (data && data.symbol) || undefined);
    /* eslint-disable-next-line */
  }, [capMode, shareHist, data]);
  const capOn = !!(capView && capView.draw && LC);
  const capByDay = useMemo(() => {
    const m = {};
    if (capOn) capView.bars.forEach(b => { if (b) m[b.date] = b; });
    return m;
  }, [capOn, capView]);
  // A level (now, targets, zones) at today's count; a swing's end at its own day's.
  const atLevel = (price) => price == null ? null : !capOn ? price : capView.levelShares ? price * capView.levelShares : null;
  const atDay = (day, price) => !capOn ? price : MC.capAt(capView.hist, day, price);

  // Default "home" view = last ~6 months (126 trading days), not the full year.
  const applyHome = () => {
    const n = bars.length;
    if (!n || !chartRef.current) return;
    try { chartRef.current.timeScale().setVisibleRange({ from: bars[Math.max(0, n - 126)].t, to: bars[n - 1].t }); }
    catch (e) { try { chartRef.current.timeScale().fitContent(); } catch (e2) {} }
  };
  // Live refs for the touch-zoom handler (created once with the chart, but
  // bars/home change with every symbol).
  const barsRef = useRef(bars); barsRef.current = bars;
  const homeRef = useRef(applyHome); homeRef.current = applyHome;

  // Create the chart once (re-create when uncollapsed so the container exists).
  useEffect(() => {
    if (!LC || !wrapRef.current || collapsed) return;
    const el = wrapRef.current;
    const chart = LC.createChart(el, {
      width: el.clientWidth, height: el.clientHeight || 420,
      layout: { background: { type: "solid", color: "transparent" }, textColor: "#9aa4b2", fontFamily: "JetBrains Mono, ui-monospace, monospace" },
      grid: { vertLines: { color: "rgba(255,255,255,0.04)" }, horzLines: { color: "rgba(255,255,255,0.06)" } },
      rightPriceScale: { borderColor: "rgba(255,255,255,0.1)" },
      timeScale: { borderColor: "rgba(255,255,255,0.1)", rightOffset: 14, fixLeftEdge: true },
      crosshair: { mode: LC.CrosshairMode.Normal },
      // Mobile touch (v3.97): built-in pinch OFF — attachTouchZoom (from
      // charts.jsx) drives a smooth, anchored pinch instead. Horizontal drag
      // pans the chart; vertical swipes stay with the PAGE so the tab never
      // feels stuck on a phone.
      handleScale: { mouseWheel: true, pinch: false, axisPressedMouseMove: true },
      handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
    });
    const candle = chart.addCandlestickSeries({
      upColor: UPC, downColor: DNC, borderUpColor: UPC, borderDownColor: DNC,
      wickUpColor: UPC, wickDownColor: DNC,
      // We draw our own "now" price line, so hide the candle's built-in
      // last-value label + price line (they duplicated/overlapped the
      // now/median/aggr/inval labels and made the right edge unreadable).
      lastValueVisible: false, priceLineVisible: false,
    });
    const vol = chart.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "vol", lastValueVisible: false, priceLineVisible: false });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
    chartRef.current = chart; candleRef.current = candle; volRef.current = vol;
    el.__chart = chart;                    // the render tests read the series (v5.47)
    el.__parts = () => ({ main: candleRef.current, vol: volRef.current, lines: overlayRef.current.priceLines, series: overlayRef.current.lines });
    if (onPickSwing) chart.subscribeClick(p => { if (p && p.time) onPickSwing(p.time); });
    // Crosshair readout: surface the hovered bar's OHLC / change% / volume.
    chart.subscribeCrosshairMove(p => {
      if (!p || !p.time || !p.seriesData) { setOhlc(null); return; }
      const c = p.seriesData.get(candle);
      if (!c) { setOhlc(null); return; }
      const vd = p.seriesData.get(vol);
      setOhlc({ time: p.time, o: c.open, h: c.high, l: c.low, c: c.close, v: vd ? vd.value : null });
    });
    const detachTouch = attachTouchZoom(el, chart, {
      getBarCount: () => (barsRef.current || []).length,
      onDoubleTap: () => { if (onClearFocus) onClearFocus(); if (homeRef.current) homeRef.current(); },
    });
    const ro = new window.ResizeObserver(() => { if (wrapRef.current) chart.applyOptions({ width: wrapRef.current.clientWidth }); });
    ro.observe(el);
    return () => { ro.disconnect(); detachTouch(); el.__chart = null; el.__parts = null; try { chart.remove(); } catch (e) {} chartRef.current = null; candleRef.current = null; volRef.current = null; };
    /* eslint-disable-next-line */
  }, [LC, collapsed]);

  // Candles + volume whenever bars change. Home view only for new bars or a
  // new chart: switching to market cap keeps the zoom (v5.47).
  const homedRef = useRef(null);
  useEffect(() => {
    if (!candleRef.current || !bars.length) return;
    // This one filtered nothing at all: one null price anywhere in the series
    // and the whole chart threw. See isCompleteBar in charts.jsx.
    const drawable = bars.filter(b => b && isCompleteBar(b.o, b.h, b.l, b.c));
    candleRef.current.applyOptions({ priceFormat: capOn ? capPriceFormat() : { type: "price", precision: 2, minMove: 0.01 } });
    chartRef.current.priceScale("right").applyOptions({ scaleMargins: capOn ? CAP_MARGINS : PRICE_MARGINS });
    if (capOn) {
      // A day with no count keeps its place, empty (as on the Trade chart).
      candleRef.current.setData(ascendingByTime(capView.bars.filter(Boolean).map(b => isCompleteBar(b.open, b.high, b.low, b.close)
        ? { time: b.date, open: b.open, high: b.high, low: b.low, close: b.close } : { time: b.date })));
    } else {
      candleRef.current.setData(ascendingByTime(drawable.map(b => ({ time: b.t, open: b.o, high: b.h, low: b.l, close: b.c }))));
    }
    volRef.current.setData(ascendingByTime(drawable.map(b => ({ time: b.t, value: b.v, color: b.c >= b.o ? "rgba(34,197,94,0.30)" : "rgba(239,68,68,0.30)" }))));
    if (homedRef.current === null || homedRef.current.data !== data || homedRef.current.chart !== chartRef.current) {
      homedRef.current = { data, chart: chartRef.current };
      applyHome();
    }
    /* eslint-disable-next-line */
  }, [data, collapsed, capOn, capView]);

  // Swing overlay: markers + connector lines + current-swing price lines.
  useEffect(() => {
    const chart = chartRef.current, candle = candleRef.current;
    if (!chart || !candle || !bars.length) return;
    overlayRef.current.lines.forEach(ls => { try { chart.removeSeries(ls); } catch (e) {} });
    overlayRef.current.priceLines.forEach(pl => { try { candle.removePriceLine(pl); } catch (e) {} });
    overlayRef.current = { lines: [], priceLines: [] };

    const fStart = focusKey && focusKey.start, fEnd = focusKey && focusKey.end;
    const legs = (data && data.zigzag_legs) || [];
    const DIMUP = "rgba(34,197,94,0.22)", DIMDN = "rgba(239,68,68,0.22)";
    const markers = [];
    const addSwing = (s, dir) => {
      const lo = s.low_date < s.high_date ? s.low_date : s.high_date;
      const hi = s.low_date < s.high_date ? s.high_date : s.low_date;
      const focused = fStart && lo === fStart && hi === fEnd;
      const dim = fStart && !focused;            // something selected, not this
      const c = dir === "up" ? UPC : DNC;
      if (show.markers && !dim) {
        const lbl = show.labels ? `${s.pct_change > 0 ? "+" : ""}${Math.round(s.pct_change)}%` : "";
        markers.push({ time: s.low_date, position: "belowBar", color: c, shape: "arrowUp", text: dir === "down" ? lbl : "" });
        markers.push({ time: s.high_date, position: "aboveBar", color: c, shape: "arrowDown", text: dir === "up" ? lbl : "" });
      }
      if (show.lines && !legs.length) {
        // Legacy path: no unbroken zigzag in the payload, so connectors come
        // from the filtered swing lists as they always did.
        const lineColor = dim ? (dir === "up" ? DIMUP : DIMDN) : c;
        const ls = chart.addLineSeries({ color: lineColor, lineWidth: focused ? 3 : 1.5, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
        const pts = [{ time: s.low_date, value: atDay(s.low_date, s.low_price) }, { time: s.high_date, value: atDay(s.high_date, s.high_price) }]
          .filter(p => p.time && isDrawable(p.value))
          .sort((x, y) => x.time < y.time ? -1 : 1);
        if (pts.length < 2) { try { chart.removeSeries(ls); } catch (e) {} return; }
        ls.setData(pts);
        overlayRef.current.lines.push(ls);
      }
    };
    if (show.up) upSw.forEach(s => addSwing(s, "up"));
    if (show.down) downSw.forEach(s => addSwing(s, "down"));

    // The unbroken zigzag (v4.55). The connectors are drawn from EVERY leg
    // the zigzag found, so the line always alternates up, down, up instead
    // of breaking wherever a run of small legs sat under the table filter.
    // Legs too small for the tables are drawn faint and carry no label, so
    // the shape is continuous without the chart becoming noisy. Markers and
    // labels above still come from the tables, which is what keeps a
    // table-row click able to highlight its own leg.
    if (show.lines && legs.length) {
      legs.forEach(L => {
        if (L.dir === "up" && !show.up) return;
        if (L.dir === "down" && !show.down) return;
        const lo = L.start_date < L.end_date ? L.start_date : L.end_date;
        const hi = L.start_date < L.end_date ? L.end_date : L.start_date;
        const focused = fStart && lo === fStart && hi === fEnd;
        const dim = fStart && !focused;
        const base = L.dir === "up" ? UPC : DNC;
        // Three weights, not two: the legs big enough for the tables are
        // solid, the smaller ones that keep the zigzag continuous are muted
        // but plainly visible, and anything dimmed by a table-row selection
        // recedes further than both.
        const minor = L.dir === "up" ? "rgba(34,197,94,0.55)" : "rgba(239,68,68,0.55)";
        const faint = L.dir === "up" ? DIMUP : DIMDN;
        const color = dim ? faint : (L.major ? base : minor);
        const ls = chart.addLineSeries({
          color, lineWidth: focused ? 3 : 1.5,
          // The unfinished leg is dashed; a leg too small for the tables is
          // dotted, so the shape stays unbroken while still saying which
          // legs the numbers below are counting.
          lineStyle: L.active ? 2 : (L.major ? 0 : 1),
          priceLineVisible: false, lastValueVisible: false,
          crosshairMarkerVisible: false,
        });
        const lp = [{ time: L.start_date, value: atDay(L.start_date, L.start_price) },
                    { time: L.end_date, value: atDay(L.end_date, L.end_price) }]
          .filter(p => p.time && isDrawable(p.value));
        if (lp.length < 2) { try { chart.removeSeries(ls); } catch (e) {} return; }
        ls.setData(lp);
        overlayRef.current.lines.push(ls);
      });
    }
    markers.sort((x, y) => x.time < y.time ? -1 : x.time > y.time ? 1 : 0);
    candle.setMarkers(markers);

    if (a && a.status === "ok") {
      // Draw the level lines only — no on-chart/axis labels (they piled up
      // on the right edge over the candles). The values live in the HTML
      // legend rendered over the top-left of the chart instead.
      const mk = (price, color, style) => {
        const at = atLevel(price);
        if (at == null) return;
        overlayRef.current.priceLines.push(candle.createPriceLine({ price: at, color, lineWidth: 1, lineStyle: style, axisLabelVisible: false }));
      };
      if (show.current) mk(a.current_price, "rgba(255,255,255,0.55)", LC.LineStyle.Solid);
      if (show.targets && a.targets) {
        mk(a.targets[1] && a.targets[1].price, UPC, LC.LineStyle.Dashed);
        mk(a.targets[2] && a.targets[2].price, "#15803d", LC.LineStyle.Dotted);
      }
      if (show.current && a.trade_plan) mk(a.trade_plan.invalidation, DNC, LC.LineStyle.Dashed);
    }
    // Reversal zone (v4.50): where same-direction swings that got this far
    // historically ended — band edges dotted, median dashed — plus the
    // median follow-on target. Values live in the HTML legend, not on the
    // axis, same as every other level line here.
    if (show.zones && rv && rv.ok && rv.zone) {
      const zc = rv.direction === "down" ? "#f59e0b" : "#f59e0b";
      const mk2 = (price, color, style) => {
        const at = atLevel(price);
        if (at == null) return;
        overlayRef.current.priceLines.push(candle.createPriceLine({ price: at, color, lineWidth: 1, lineStyle: style, axisLabelVisible: false }));
      };
      mk2(rv.zone.band_low_price, "rgba(245,158,11,0.55)", LC.LineStyle.Dotted);
      mk2(rv.zone.band_high_price, "rgba(245,158,11,0.55)", LC.LineStyle.Dotted);
      mk2(rv.zone.median_price, zc, LC.LineStyle.Dashed);
      // The running extreme (v4.51). When it has already entered the zone
      // and price has moved away from it, these two lines are the picture:
      // the marker sits inside the band, the current price does not.
      if (rv.current && rv.current.extreme_price != null)
        mk2(rv.current.extreme_price, "rgba(148,163,184,0.75)", LC.LineStyle.Dashed);
      // The band the STATUS refers to: where this stock's swings usually
      // end, unconditionally. Fainter than the projection, because it is
      // the reference the extreme travels into rather than the forecast.
      if (rv.typical_zone) {
        mk2(rv.typical_zone.band_low_price, "rgba(245,158,11,0.28)", LC.LineStyle.Dotted);
        mk2(rv.typical_zone.band_high_price, "rgba(245,158,11,0.28)", LC.LineStyle.Dotted);
      }
      if (rv.next && rv.next.target_median_price != null)
        mk2(rv.next.target_median_price, rv.direction === "down" ? UPC : DNC, LC.LineStyle.Dotted);
    }
    // The shares outstanding, in a strip under the candles (charts.jsx).
    if (capOn) overlayRef.current.lines.push(addShareStrip(chart, capView.bars, b => b.date || null));
    /* eslint-disable-next-line */
  }, [data, show, collapsed, focusKey, capOn, capView]);

  // Focus the chart on a selected swing (from a table-row click), or zoom
  // back out to the home view when the selection is cleared.
  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    if (focusKey && focusKey.start && focusKey.end) {
      try { chart.timeScale().setVisibleRange({ from: focusKey.start, to: focusKey.end }); } catch (e) {}
    } else {
      applyHome();
    }
    /* eslint-disable-next-line */
  }, [focusKey, collapsed]);

  const TOGGLES = [["markers", "Markers"], ["labels", "Labels"], ["lines", "Lines"], ["up", "Up"], ["down", "Down"], ["current", "Current"], ["targets", "Targets"], ["zones", "Zones"]];

  // Crosshair OHLC readout — hovered bar, falling back to the latest bar
  // (in market cap, the latest with a count).
  const lastBar = capOn
    ? (() => { const b = capView.bars.slice().reverse().find(x => x && x.cap && isDrawable(x.close)); return b ? { t: b.date, o: b.open, h: b.high, l: b.low, c: b.close, v: b.volume } : null; })()
    : (bars.length ? bars[bars.length - 1] : null);
  const ro = ohlc || (lastBar ? { time: lastBar.t, o: lastBar.o, h: lastBar.h, l: lastBar.l, c: lastBar.c, v: lastBar.v } : null);
  const fmtV = (v) => capOn ? MC.fmtCap(v) : v.toFixed(2);
  const roDay = ro ? (typeof ro.time === "string" ? ro.time : ro.time && ro.time.year
    ? `${ro.time.year}-${String(ro.time.month).padStart(2, "0")}-${String(ro.time.day).padStart(2, "0")}` : null) : null;
  // A level's price, and in market cap what the company is worth there.
  const lvlText = (p) => fmtUsd(p, 2) + (capOn && capView.levelShares && p != null ? ` · ${MC.fmtCap(p * capView.levelShares)}` : "");
  const lvlRange = (p1, p2) => `${fmtUsd(p1, 2)}–${fmtUsd(p2, 2)}`
    + (capOn && capView.levelShares ? ` · ${MC.fmtCap(p1 * capView.levelShares)}–${MC.fmtCap(p2 * capView.levelShares)}` : "");
  const fmtVol = (v) => v == null ? "—" : v >= 1e9 ? (v / 1e9).toFixed(2) + "B" : v >= 1e6 ? (v / 1e6).toFixed(1) + "M" : v >= 1e3 ? (v / 1e3).toFixed(0) + "K" : String(Math.round(v));
  const fmtBarDate = (t) => typeof t === "string" ? fmtSwingDate(t) : (t && t.year ? `${t.month}-${t.day}-${t.year}` : String(t));
  const roChg = ro && ro.o ? (ro.c - ro.o) / ro.o * 100 : null;

  // Level legend (rendered as HTML over the chart so the now/median/aggr/
  // inval prices don't overlap the candles on the right axis).
  const legend = [];
  if (a && a.status === "ok") {
    if (show.current && a.current_price != null) legend.push({ name: "now", price: a.current_price, color: "#cbd5e1" });
    if (show.targets && a.targets) {
      if (a.targets[1] && a.targets[1].price != null) legend.push({ name: "median", price: a.targets[1].price, color: UPC });
      if (a.targets[2] && a.targets[2].price != null) legend.push({ name: "aggr", price: a.targets[2].price, color: "#15803d" });
    }
    if (show.current && a.trade_plan && a.trade_plan.invalidation != null) legend.push({ name: "inval", price: a.trade_plan.invalidation, color: DNC });
  }
  if (show.zones && rv && rv.ok && rv.zone) {
    const revName = rv.direction === "down" ? "bottom" : "top";
    const st = rv.status || {}, rc = rv.current || {};
    // The unfinished swing, captioned once: where it is now, how deep it
    // has been, and how long it has been running.
    if (rc.pct != null)
      legend.push({
        name: "swing",
        text: `CURRENT ${rv.direction === "down" ? "↓" : "↑"}${Math.abs(rc.pct).toFixed(1)}% · EXTREME ${rv.direction === "down" ? "↓" : "↑"}${Number(rc.extreme_abs_pct).toFixed(1)}% · ${rc.days}d`,
        tip: REV_TIP.extreme,
      });
    legend.push({ name: `${revName} zone`, price: rv.zone.band_low_price, price2: rv.zone.band_high_price, color: "rgba(245,158,11,0.85)" });
    legend.push({ name: `med ${revName}`, price: rv.zone.median_price, color: "#f59e0b" });
    if (rc.extreme_price != null) {
      // Label carries the state so the chart says the same thing as the
      // panel: how far price has come back off the extreme, and whether
      // that extreme ever reached the zone.
      const off = rc.off_extreme_pct ? ` ${rv.direction === "down" ? "+" : "−"}${rc.off_extreme_pct}% off` : "";
      legend.push({
        name: `${rv.direction === "down" ? "running low" : "running high"}${st.zone_touched ? " ✓zone" : ""}${off}`,
        price: rc.extreme_price, color: "rgba(148,163,184,0.95)",
      });
    }
    if (rv.typical_zone)
      legend.push({ name: `usual ${revName}s`, price: rv.typical_zone.band_low_price, price2: rv.typical_zone.band_high_price, color: "rgba(245,158,11,0.5)" });
    if (rv.next && rv.next.target_median_price != null)
      legend.push({ name: rv.direction === "down" ? "bounce tgt" : "pullback tgt", price: rv.next.target_median_price, color: rv.direction === "down" ? UPC : DNC });
  }

  // In market cap with no current count the level lines are hidden, and so
  // are their entries here; a caption (the unfinished swing) stays (Codex, #432).
  const shownLegend = capOn && !capView.levelShares ? legend.filter(l => l.text) : legend;

  return (
    <div className="swing-chart-block">
      <div className="swing-chart-head">
        <button className="swing-chart-toggle" onClick={() => setCollapsed(c => !c)}>
          {collapsed ? "▸" : "▾"} Swing chart
        </button>
        {!collapsed && LC && onCapMode && (
          <div className="swing-chart-toggles swing-chart-mode" title="Price per share, or market cap: what the whole company was worth each day. The same setting as the Trade chart's.">
            {[["price", "Price"], ["cap", "Mkt cap"]].map(([v, l]) => (
              <button key={v} className={capMode === v ? "on" : ""} aria-pressed={capMode === v} onClick={() => onCapMode(v)}>{l}</button>
            ))}
          </div>
        )}
        {!collapsed && LC && (
          <div className="swing-chart-toggles">
            {TOGGLES.map(([k, lbl]) => (
              <button key={k} className={show[k] ? "on" : ""} onClick={() => setShow(s => ({ ...s, [k]: !s[k] }))}>{lbl}</button>
            ))}
            <button onClick={() => { applyHome(); if (onClearFocus) onClearFocus(); }}>Reset</button>
          </div>
        )}
      </div>
      {!collapsed && !LC && <div className="ab-status muted">Chart library didn't load (offline?). The swing table above has the full data.</div>}
      {!collapsed && capMode === "cap" && <CapNotes view={capView} />}
      {!collapsed && capOn && <div className="cap-readout">{MC.readout(capByDay[roDay] || null, capView.hist)}</div>}
      {/* The level legend sits ABOVE the canvas, not floating over it
          (v4.53). It grew to eleven entries and two lines, which put an
          opaque band across the top of the price action — and, being inside
          the pointer-events:none crosshair overlay, its tooltips could
          never be reached either. The crosshair OHLC readout stays floating:
          it is one line and belongs next to the cursor. */}
      {!collapsed && LC && shownLegend.length > 0 && (
        <div className="swing-chart-legend">
          {shownLegend.map(l => (
            <span key={l.name} className="swing-legend-item" title={l.tip || ""}>
              {/* A text-only entry (the unfinished swing's own label)
                  carries no swatch and no price — it is a caption for the
                  candles at the right edge, not a level. */}
              {l.text ? <b>{l.text}</b> : (
                <><i style={{ background: l.color }} />{l.name} <b>{l.price2 != null ? lvlRange(l.price, l.price2) : lvlText(l.price)}</b></>
              )}
            </span>
          ))}
        </div>
      )}
      {!collapsed && LC && (
        <div className="swing-chart-wrap">
          <div className="swing-chart-overlay">
            {ro && (
              <div className="swing-chart-ohlc">
                <span className="muted">{fmtBarDate(ro.time)}</span>
                <span>O <b>{fmtV(ro.o)}</b></span>
                <span>H <b>{fmtV(ro.h)}</b></span>
                <span>L <b>{fmtV(ro.l)}</b></span>
                <span>C <b className={ro.c >= ro.o ? "up" : "down"}>{fmtV(ro.c)}</b></span>
                {roChg != null && <span className={roChg >= 0 ? "up" : "down"}>{roChg >= 0 ? "+" : ""}{roChg.toFixed(2)}%</span>}
                <span className="muted">Vol {fmtVol(ro.v)}</span>
              </div>
            )}
          </div>
          <div className="swing-chart" ref={wrapRef} />
        </div>
      )}
      {!collapsed && LC && <div className="swing-chart-hint">Tap a candle near a swing to open its row · tap a table row to highlight + zoom to that move · Reset = 6-month view</div>}
    </div>
  );
}

// ── Swing reversal projection (v4.50) ───────────────────────────────────────
// The conditional layer: given the active swing has ALREADY travelled X%,
// where did swings that reached at least X% historically end, how much longer
// did they take from this depth, and what did the opposite swing that
// followed look like. Everything here renders numbers the backend computed
// from the stock's own completed swings — nothing is scored or weighted.

function fmtLongDate(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(s || ""));
  if (!m) return String(s || "—");
  const MON = ["January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December"];
  return `${MON[+m[2] - 1]} ${+m[3]}, ${m[1]}`;
}

// Why the threshold is not one number for every stock.
const SENS_TIP = "How big a reversal counts as a new swing — scaled to THIS stock, not a fixed percentage. A single 12% setting cut the watchlist into anything from 2.6 swings a year (Coca-Cola) to 38 (Coinbase), left quiet names with single 'swings' spanning more than a year, and starved their comparison sets: Coca-Cola's projection stood on ONE comparable episode. The threshold is now 2.5x the stock's own median 20-day move, clamped, which is the ratio that gives every chart a comparable number of swings (correlation 0.987 across 22 symbols). Honest caveat: this does NOT make the projection more accurate — band coverage and error relative to the swing are unchanged — it makes the segmentation match the chart and gives the cohort something to stand on. Sensitive and Major are multipliers on that, so they mean the same thing about a stock everywhere.";

const REV_TIP = {
  block: "Where this stock's own history says the current swing tends to reverse, whether it may already be reacting from that area, and what the opposite swing that follows usually looks like. The comparison set is every completed swing in the same direction that travelled AT LEAST as far as this one already has — deliberately not 'swings of similar size', because that would exclude the ones that kept going and understate the remaining risk exactly when it matters. It is also NOT filtered by the 15% setting that hides small swings from the tables below: that is a reading convenience, and using it as a population deleted one completed swing in five at Standard sensitivity (one in two at Sensitive) — all of them shallow reversals, which pushed every projected zone deeper than the record.",
  current: "The swing in progress: its size from the swing pivot to the current price, the deepest it has been (the extreme — which is what the comparison set is conditioned on), its age in trading days, and today's context. Completion percentages compare against the MEDIAN completed swing in this direction — 100% means the move has matched a typical one, not that it must stop: the zone numbers to the right say what swings that got this far actually did.",
  extreme: "The running extreme: the lowest low (or highest high) this swing has printed so far, and how far the current price has already travelled back from it. This is the distinction that matters at the right edge — a stock that touched its historical bottom zone and has since risen 6% is in a different situation from one still falling into that zone, and everything below is conditioned on the EXTREME while every distance is measured from today's PRICE.",
  status: "Where the running extreme stands against the historical reversal zone, decided by three yes/no questions in a fixed order and no invented confirmation threshold — the zone itself is the yardstick. APPROACHING: the extreme has not reached the near edge yet. IN ZONE: the extreme is inside the band. BOUNCING / FADING OFF ZONE: the extreme reached the band and price has since traded back out of it. BEYOND TYPICAL ZONE: the extreme is past the far edge and price is still out there. BEYOND HISTORY: no completed swing ever reached this magnitude, so there is no band at all.",
  maturity: "How far into a NORMAL move this one is, as a share of the median completed swing in this direction — and, from walk-forward testing rather than taste, how much the conditional projection is worth at that stage. Below 100% the comparison set is nearly the whole history and conditioning measurably adds nothing over the plain rhythm. At 100% it starts to pay (about a fifth less error). Past 125% it matters most: there the unconditional rhythm keeps projecting a turn the move has already passed, and its band covered only a quarter of outcomes. A label, never a multiplier — no number on this panel is scaled by it.",
  completion: "Current size as a share of the median completed same-direction swing (move), and current age as a share of the median duration (time). DESCRIPTIVE ONLY — 105% of median does not mean 105% chance of reversing. A stock can complete 105% of its median decline and keep falling; the cohort statistics beside this are what say how often that happened.",
  rangepos: "Where the current price sits inside the trailing 20-day high-low range: 0 = at the 20-day low, 100 = at the 20-day high. Context only — tested as a way to narrow the comparison set and REJECTED: it did not improve out-of-sample projections.",
  regime: "Above or below the stock's own 200-day average — a deliberately crude, auditable trend read. Context only: tested as a comparison-set filter and REJECTED (no out-of-sample improvement, worse band coverage). Deep declines cluster in downtrends, so the comparison set already carries most of this information.",
  cohort: "How many completed swings the projection rests on: swings in the same direction whose extreme reached at least the current one's. Every number in this section comes from these same swings — one population, one n, so no two numbers can quietly disagree about what 'comparable' means.",
  typical: "The band where EVERY completed swing in this direction has ended — the 25th to 75th percentile of all of them, projected from this swing's own starting pivot. This is the band the reversal status is measured against, and deliberately not the conditional zone below it: every swing in that conditional set ended at or beyond the current depth, so its shallow edge sits at or past the running extreme BY CONSTRUCTION and 'in the zone' could never fire. Two different questions — where do this stock's swings usually end, and where does THIS one end given it has already come this far.",
  zone: "Where those comparable swings actually ENDED, converted to prices from this swing's own starting pivot. The band is the middle half of them (25th to 75th percentile) — one quarter of comparable swings reversed before the band, one quarter went beyond it. The median is the middle outcome, not a floor and not a promise.",
  remaining: "From the CURRENT price to the median historical reversal level, in percent and dollars, with the typical remaining time. Time comes from each comparable swing's own count of days between the moment it was this deep and its actual end — measured point-in-time on each historical swing, never as a difference between two medians.",
  reversedWithin: "Of the comparable swings, the share that reversed within another X percentage points beyond the current depth — measured from the level where each historical swing matched today's depth. This is the honest exhaustion read: it can be small even when the move has 'completed 100% of median', because it is conditioned on having gotten exactly this far. The bracketed number is the conservative (Wilson lower-bound) end of that rate.",
  next: "What the opposite swing after the reversal historically looked like, across the same comparable swings. Sizes are measured from each actual reversal pivot. The reversal has to happen first — none of these is a probability of reversing.",
  paired: "The follow-on target, built from PAIRS rather than from a product. Each comparable episode contributes its own final depth AND the size of the move that actually followed it; both are applied to today's swing origin, giving one projected target per episode, and the band is the 25th-to-75th percentile of those projections. The older 'median depth × median rebound' number is kept only as a diagnostic: multiplying two medians produces a target no single historical episode ever traced, and its band mixes a fixed depth with a variable move. Honest caveat — across 16 symbols the rank correlation between reversal depth and the size of the next move is about zero (−0.02), so pairing moves the median target by only about 1%; what it fixes is the BAND, which is now a distribution of real outcomes.",
  horizon: "Fixed-horizon excursions: how often the stock moved X% within exactly N trading days of a historical reversal, measured from that day's CLOSE — beside the identical question asked of every ordinary day in the record. Same target, same horizon, or the two numbers cannot be subtracted. The bracketed figure is the conservative (Wilson lower-bound) end of the conditional rate; the baseline is a point estimate only, because its windows overlap. READ THESE AS WHAT FOLLOWED A TURN, NOT AS THE CHANCE OF A TURN: they start at bottoms that were only known to be bottoms afterwards. The what-if below is the version that starts where you would actually have had to buy.",
  reclaim: "How often the follow-on swing got back to the 20-day extreme as it stood at each historical reversal — a level-based read that does not depend on the swing-size definition at all.",
  whatif: "A first-touch race from RIGHT HERE, not from the projected reversal: entry is simulated on the day each comparable historical swing FIRST reached the current depth, at the price actually available that day — the session open whenever the market gapped straight through the level overnight, because that level never existed as a live price. So the extra adverse move before the actual reversal is inside the trade, which is the real risk of entering before the turn. Both levels inside one daily bar counts as ambiguous (the intraday order is unknowable from daily bars) and is never counted in the trade's favor. Episodes whose follow-on leg contains a split or an incredible print are dropped rather than raced through bad prices.",
  gap: "How many of these historical entries had to be filled at the session open because the stock gapped through the theoretical level overnight. Typically a third of them — pretending you got the exact level would flatter every one of these numbers.",
  beyond: "The current swing has already gone further than most completed swings in its own history, so the comparison set ahead of it is thin by nature — the zone rests on the few swings that went further still. Rarity is not a countdown: the reversed-within numbers say how those deep swings actually resolved.",
  earnA: "Earnings are tagged in three places, not one: between the moment a historical swing was this deep and its final turn (which is what turns an ordinary decline into a gap-driven one, and would otherwise teach the zone that the extra drop was normal), at the reversal itself, and inside the follow-on swing. Contaminated episodes are excluded when enough clean ones remain, and included but counted when they do not — never silently mixed. Report dates come from the earnings calendar for roughly the last four years and from SEC 10-Q/10-K filing dates before that; a filing date is a window, not a report date, and is treated as one.",
  flags: "Conditions that change how much weight the projection deserves — where the extreme stands against the zone, thin samples, earnings ahead, a swing already beyond most of its history.",
  scan: "Every scanned watchlist name with an active swing, placed against ITS OWN historical reversal zone — down-swings as bounce (long) candidates, up-swings as pullback (short) candidates. Ranked by REVERSAL STATUS first (already reacting, then in the zone, then approaching), with adequate samples before thin ones and distance to the zone breaking the tie; click any column to re-sort. Numbers here come from the 5-year scan frame and are not earnings-filtered; open a symbol on this tab for the full 10-year read.",
  penetration: "How far INTO the typical band the running extreme actually travelled: 0% = it only just reached the near edge, 100% = it went all the way to the far edge, above 100% = out the other side. A position, like the 20-day range position — not a score, and not part of the ordering. It is here because the reaction states are structurally biased toward the shallow edge: leaving the band takes a small move for an extreme that grazed it and a large one for an extreme sitting deep inside, so across 1,197 scanned names the median reacting row had penetrated 14% of its band against 46% for a row still IN ZONE. Sorting the scan by this was TESTED AND REJECTED — deepest-first put names that simply kept falling on page one and left the what-if edge flat to worse. Click it to sort when you want it; the default order does not use it.",
  scanRun: "Refills the shared watchlist board — the SAME scan the Watchlist tab runs, not a reversal-only one, because this section has no data of its own: it reads the board and so do the streaks, posture, opportunity and context cards. That means a few minutes for a full watchlist (every tracked symbol gets price, fundamentals and earnings), and it refreshes those other cards too. You rarely need it: the board fills itself at 9 AM and 6 PM ET on weekdays. Press it when you want numbers fresher than the last slot, or right after adding symbols.",
  scanStage: "Which swings the walk-forward run says are worth reading. Below 100% of a normal move the comparison set is nearly the stock's whole history and conditioning measurably adds nothing, so those rows are labelled early. Hiding them is the honest way to stop shallow qualifiers crowding the list — it uses the SAME validated boundary as the stage label on the card, not a new threshold, and it filters rather than reorders, so nothing is silently promoted. Off by default: the scan never hides a row unless you ask it to.",
  scanStatus: "Where each name's running EXTREME stands against its own historical reversal zone — not where today's close is. A stock whose low entered the zone and has since traded up off it is a reaction candidate; one still falling toward the zone is an approach candidate. Ranking on distance from the current price alone cannot tell those apart, which is why this column leads the table.",
};

function RevStat({ label, tip, tone, children }) {
  return (
    <div className="rev-stat" title={tip}>
      <span>{label}</span>
      <b className={tone || ""}>{children}</b>
    </div>
  );
}

function SwingWhatIf({ apiFetch, ticker, sens, reversal, onResult }) {
  const wi = reversal && reversal.what_if;
  const nxt = reversal && reversal.next;
  const rem = reversal && reversal.remaining;
  const cur = (reversal && reversal.current) || {};
  // Data-driven prefills, labeled as such: target = the median follow-on
  // swing, stop = the typical additional adverse move past this depth.
  // Nothing is hardcoded; the user can type anything.
  const [tgt, setTgt] = useState("");
  const [stp, setStp] = useState("");
  const [busy, setBusy] = useState(false);
  const still = useStillOn(ticker, sens);
  // The SETUP identity (v4.51). Prefills used to be filled only when the
  // field was empty, so a target computed for one ticker survived into the
  // next one and silently raced the wrong number. Anything that changes what
  // "here" means — the symbol, the sensitivity, the swing's origin or
  // direction, or the depth the cohort is conditioned on — resets them.
  // Nothing else does, so typed values survive while the setup does not move.
  const setupKey = [ticker, sens, reversal && reversal.direction,
    cur.from_date, cur.extreme_abs_pct].join("|");
  useEffect(() => {
    setTgt(nxt && nxt.pct_median != null ? String(Math.round(nxt.pct_median)) : "");
    setStp(rem && rem.more_move_p75_pct != null
      ? String(Math.max(1, Math.round(rem.more_move_p75_pct))) : "");
    /* eslint-disable-next-line */
  }, [setupKey]);
  const run = async () => {
    const t = parseFloat(tgt), s = parseFloat(stp);
    if (!(t > 0) || !(s > 0)) return;
    setBusy(true);
    try {
      const r = await apiFetch(`/api/swings?symbol=${encodeURIComponent(ticker)}&sens=${sens}&period=10y&wt=${t}&ws=${s}`);
      const d = await r.json();
      // Only publish if the setup is still the one that was raced.
      if (still() && !d.error && d.symbol === ticker) onResult(d);
    } catch (e) { /* leave the previous payload */ }
    setBusy(false);
  };
  const long = reversal && reversal.direction === "down";
  return (
    <div className="rev-whatif" title={REV_TIP.whatif}>
      <span className="rev-whatif-lbl">What if — {long ? "buy here" : "short here"}:</span>
      <label>target <input value={tgt} onChange={e => setTgt(e.target.value)} inputMode="decimal" />%</label>
      <label>stop <input value={stp} onChange={e => setStp(e.target.value)} inputMode="decimal" />%</label>
      <button className="rr-btn" disabled={busy} onClick={run}
        title="Race the target against the stop across every comparable historical swing, entered the day each one first reached the current depth.">
        {busy ? "racing…" : "Run the race"}</button>
      {wi && wi.ok && (
        <span className="rev-whatif-res"
          title={wi.note + " Prefills come from this stock's own history: target = median follow-on swing, stop = typical additional adverse move past this depth."}>
          target first <b className="up">{wi.p_target_first_pct}%</b> · stop first <b className="down">{wi.p_stop_first_pct}%</b>
          {wi.p_ambiguous_pct > 0 && <> · ambiguous {wi.p_ambiguous_pct}%</>}
          {wi.p_neither_pct > 0 && <> · neither {wi.p_neither_pct}%</>}
          <small className="muted"> · n={wi.n}{wi.median_days_to_target != null ? ` · ~${wi.median_days_to_target}d to target` : ""}</small>
          {wi.gapped_entries > 0 && (
            <small className="muted" title={REV_TIP.gap}> · {wi.gapped_entries} filled at the open after a gap</small>
          )}
          {wi.excluded_contaminated > 0 && (
            <small className="muted" title="Episodes whose follow-on leg contains a split or an incredible single-day print are dropped rather than raced through prices the engine does not trust.">
              {" "}· {wi.excluded_contaminated} dropped
            </small>
          )}
        </span>
      )}
      {wi && !wi.ok && wi.reason && <span className="rev-whatif-res muted">{wi.reason}</span>}
    </div>
  );
}

// The five reversal states, in the order the scan ranks them. Tone is the
// only styling input — no state implies a recommendation.
const REV_STATUS_TONE = {
  "BOUNCING OFF ZONE": "up", "FADING OFF ZONE": "down",
  "IN ZONE": "warn", "APPROACHING": "muted",
  "BEYOND TYPICAL ZONE": "warn", "BEYOND HISTORY": "warn",
};

function SwingReversalBlock({ data }) {
  const rv = data && data.reversal;
  if (!rv) return null;
  if (!rv.ok) {
    return (
      <div className="rev-block" title={REV_TIP.block}>
        <div className="rev-summary muted">Reversal projection unavailable: {rv.reason || "not enough history"}.</div>
      </div>
    );
  }
  const down = rv.direction === "down";
  const c = rv.current, z = rv.zone, rm = rv.remaining, nx = rv.next, co = rv.cohort;
  const st = rv.status || {}, mat = rv.maturity || {}, tz = rv.typical_zone;
  const dirWord = down ? "decline" : "rally";
  const revWord = down ? "bottom" : "top";
  const oppWord = down ? "rebound" : "pullback";
  const sgnp = (v, nd = 1) => v == null ? "—" : `${v >= 0 ? "+" : ""}${Number(v).toFixed(nd)}%`;
  const pctf = (v, nd = 1) => v == null ? "—" : `${Number(v).toFixed(nd)}%`;
  const usd = (v) => v == null ? "—" : "$" + Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return (
    <div className="rev-block" title={REV_TIP.block}>
      {st.code && (
        <div className={`rev-status tone-${REV_STATUS_TONE[st.code] || "muted"}`}
          title={REV_TIP.status + (st.meaning ? " — " + st.meaning : "")}>
          <span className="rev-status-code">{st.code}</span>
          <span className="rev-status-why">{st.meaning}</span>
        </div>
      )}
      <div className="rev-summary">{rv.summary}</div>
      {(rv.flags || []).length > 0 && (
        <div className="rev-flags" title={REV_TIP.flags}>
          {rv.flags.map((f, i) => <span key={i} className="rev-flag">⚑ {f}</span>)}
        </div>
      )}
      <div className="rev-grid">
        <div className="rev-box" title={REV_TIP.current}>
          <div className="rev-box-title">Current {dirWord}</div>
          <RevStat label={down ? "Down from the swing high" : "Up from the swing low"} tone={down ? "down" : "up"}
            tip={`From the ${fmtLongDate(c.from_date)} swing ${down ? "high" : "low"} at ${usd(c.from_price)} to the current price of ${usd(c.price)}. The deepest point so far was ${pctf(c.extreme_abs_pct)} on ${fmtLongDate(c.extreme_date)} — that extreme is what the comparison set is conditioned on.`}>
            {pctf(Math.abs(c.pct))} <small className="muted">· {c.days} day{c.days === 1 ? "" : "s"} · {usd(c.price)}</small>
          </RevStat>
          <RevStat label={down ? "Deepest so far (running low)" : "Highest so far (running high)"}
            tip={REV_TIP.extreme} tone={down ? "down" : "up"}>
            {pctf(c.extreme_abs_pct)}
            <small className="muted"> · {usd(c.extreme_price)} on {fmtLongDate(c.extreme_date)}</small>
          </RevStat>
          <RevStat label={down ? "Back off that low" : "Back off that high"} tip={REV_TIP.extreme}
            tone={c.off_extreme_pct ? (down ? "up" : "down") : ""}>
            {c.off_extreme_pct == null ? "—" : (c.off_extreme_pct === 0 ? "at the extreme" : `${down ? "+" : "−"}${c.off_extreme_pct}%`)}
            {c.off_extreme_dollars ? <small className="muted"> · {usd(c.off_extreme_dollars)}</small> : null}
          </RevStat>
          {mat.code && (
            <RevStat label="Stage of the move" tip={REV_TIP.maturity + (mat.note ? " — " + mat.note : "")}
              tone={mat.code === "EARLY IN THE MOVE" ? "muted" : ""}>
              {mat.code === "EARLY IN THE MOVE" ? "Early" : mat.code === "AT ITS NORMAL SIZE" ? "Normal size" : mat.code === "BEYOND ITS NORMAL SIZE" ? "Beyond normal" : "—"}
              <small className="muted"> · {mat.ratio_pct == null ? "—" : `${mat.ratio_pct}% of a typical ${dirWord}`}</small>
            </RevStat>
          )}
          <RevStat label="Completion vs median" tip={REV_TIP.completion}>
            {c.move_completion_pct == null ? "—" : `${c.move_completion_pct}% move`}
            <small className="muted"> · {c.time_completion_pct == null ? "—" : `${c.time_completion_pct}% time`}</small>
          </RevStat>
          <RevStat label="Comparable swings" tip={REV_TIP.cohort + (co.floor_note ? " — " + co.floor_note : "")}
            tone={co.insufficient ? "warn" : ""}>
            n = {co.n}
            <small className="muted"> · of {co.n_direction} {dirWord}s · deeper than {co.share_of_history_already_exceeded_pct}% of them</small>
          </RevStat>
        </div>

        <div className="rev-box" title={REV_TIP.zone}>
          <div className="rev-box-title">Historical {revWord}{co.insufficient ? " · thin sample" : ""}</div>
          {tz && (
            <RevStat label={`Where its ${dirWord}s usually end`} tip={REV_TIP.typical}>
              {usd(tz.band_low_price)} – {usd(tz.band_high_price)}
              <small className="muted"> · {pctf(tz.p25_abs_pct)}–{pctf(tz.p75_abs_pct)} · all {tz.n} of them</small>
            </RevStat>
          )}
          {!z ? (
            <div className="rev-empty">{(co && co.note) || "No comparable swing has gone this far — the stock is beyond its own history."}</div>
          ) : (
            <>
              <RevStat label={`Given it got this far, typical ${dirWord}`} tip={REV_TIP.zone}>
                {pctf(z.p25_abs_pct)}–{pctf(z.p75_abs_pct)}
                <small className="muted"> · median {pctf(z.median_abs_pct)}</small>
              </RevStat>
              <RevStat label={`Median ${revWord} price`} tip={REV_TIP.zone} tone={down ? "down" : "up"}>
                {usd(z.median_price)}
              </RevStat>
              <RevStat label={`Typical ${revWord} zone`} tip={REV_TIP.zone}>
                {usd(z.band_low_price)} – {usd(z.band_high_price)}
              </RevStat>
              {rm && (
                <RevStat label={`Remaining to median ${revWord}`} tip={REV_TIP.remaining}
                  tone={down ? "down" : "up"}>
                  {sgnp(rm.to_median_pct)} <small className="muted">({usd(Math.abs(rm.to_median_dollars))}{rm.days_median != null ? ` · ~${rm.days_median} day${rm.days_median === 1 ? "" : "s"}` : ""})</small>
                </RevStat>
              )}
              {co.share_of_history_already_exceeded_pct >= 75 && (
                <div className="rev-note warn" title={REV_TIP.beyond}>
                  Deeper than {co.share_of_history_already_exceeded_pct}% of its own history — the zone ahead rests on the few swings that went further.
                </div>
              )}
              {rm && (rm.reversed_within || []).length > 0 && (
                <div className="rev-ladder" title={REV_TIP.reversedWithin}>
                  <span>{down ? "Bottomed" : "Topped"} within another…</span>
                  {rm.reversed_within.map(l => (
                    <em key={l.within_more_pct}>{l.within_more_pct}%: <b>{l.rate_pct}%</b><small> ({l.wilson_lo_pct})</small></em>
                  ))}
                </div>
              )}
              {co.earnings_note && (
                <div className="rev-note" title={REV_TIP.earnA}>{co.earnings_note}</div>
              )}
            </>
          )}
        </div>

        <div className="rev-box" title={REV_TIP.next}>
          <div className="rev-box-title">After the {revWord}</div>
          {!nx ? (
            <div className="rev-empty">Not enough completed follow-on swings to describe.</div>
          ) : (
            <>
              <RevStat label={`Median ${oppWord}`} tip={REV_TIP.next} tone={down ? "up" : "down"}>
                {sgnp(down ? nx.pct_median : -nx.pct_median)}
                <small className="muted"> · typically {pctf(nx.pct_p25)}–{pctf(nx.pct_p75)}</small>
              </RevStat>
              <RevStat label={`${oppWord[0].toUpperCase()}${oppWord.slice(1)} target`}
                tip={nx.target_basis + " " + REV_TIP.paired}
                tone={down ? "up" : "down"}>
                {usd(nx.target_median_price)}
                <small className="muted"> · zone {usd(Math.min(nx.target_p25_price, nx.target_p75_price))}–{usd(Math.max(nx.target_p25_price, nx.target_p75_price))}{nx.target_is_paired ? ` · ${(nx.paired || {}).n} paired episodes` : ""}</small>
              </RevStat>
              <RevStat label="Typical duration" tip={REV_TIP.next}>
                {nx.days_median == null ? "—" : `${nx.days_median} days`}
                <small className="muted"> · {nx.days_p25}–{nx.days_p75}</small>
              </RevStat>
              {(nx.horizon_touch || []).length > 0 && (
                <div className="rev-ladder rev-ladder-wide" title={REV_TIP.horizon + " " + (nx.horizon_note || "")}>
                  <span>After the turn, {down ? "rose" : "fell"}…</span>
                  {nx.horizon_touch.map(t => (
                    <em key={`${t.pct}-${t.days}`}>
                      {down ? "+" : "−"}{t.pct}% in {t.days}d: <b>{t.rate_pct}%</b>
                      <small> ({t.wilson_lo_pct}){t.baseline_pct != null ? ` vs ${t.baseline_pct}% any day · ${t.edge_pp >= 0 ? "+" : ""}${t.edge_pp}pp` : ""}</small>
                    </em>
                  ))}
                </div>
              )}
              {nx.reclaim_20d && nx.reclaim_20d.rate_pct != null && (
                <RevStat label={down ? "Reclaimed the 20-day high" : "Revisited the 20-day low"} tip={REV_TIP.reclaim}>
                  {nx.reclaim_20d.rate_pct}%
                  <small className="muted"> ({nx.reclaim_20d.wilson_lo_pct}) · n={nx.reclaim_20d.n}</small>
                </RevStat>
              )}
              {(nx.earnings_note || nx.earnings_included_note) && (
                <div className="rev-note" title={REV_TIP.earnA}>
                  {nx.earnings_note || nx.earnings_included_note}
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}

// The reversal scan: the whole watchlist against each name's own zone.
function SwingReversalScan({ apiFetch }) {
  const [rows, setRows] = useState(null);
  const [status, setStatus] = useState(null);
  const [busy, setBusy] = useState(false);
  const pollRef = useRef(null);
  const [mode, setMode] = useState("bounce");
  const [sortK, setSortK] = useState("status");
  const [sortD, setSortD] = useState(1);
  const [open, setOpen] = useState(false);
  // Stage filter (v4.52). "Normal size or beyond" hides swings the
  // walk-forward run says the conditional projection cannot yet read — it
  // is the reason a deep, well-sampled name reaches page one at all. Off by
  // default: the scan never hides a row unless asked.
  const [stageF, setStageF] = useState("all");
  // The board this reads is the shared server-side watchlist scan — the same
  // one the Watchlist tab fills and six other cards consume. Reading it is
  // free; refilling it is a multi-minute pass over every tracked symbol, so
  // the button says so rather than looking like a per-tab refresh.
  const load = async () => {
    try {
      const d = await (await apiFetch("/api/watchlist_table")).json();
      setRows((d && d.rows) || []);
      setStatus((d && d.status) || null);
      return d;
    } catch (e) { setRows([]); return null; }
  };
  useEffect(() => {
    if (!open || rows) return;
    load();
    /* eslint-disable-next-line */
  }, [open]);
  useEffect(() => () => { if (pollRef.current) clearInterval(pollRef.current); }, []);
  const startScan = async () => {
    setBusy(true);
    try { await apiFetch("/api/watchlist_table/scan?force=1"); } catch (e) { /* keep the old board */ }
    await load();
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = setInterval(async () => {
      const d = await load();
      if (!d || !d.status || !d.status.scanning) {
        clearInterval(pollRef.current); pollRef.current = null; setBusy(false);
      }
    }, 4000);
  };
  const scanning = busy || !!(status && status.scanning);
  const lastScan = status && status.last_scan
    ? new Date(status.last_scan).toLocaleString(undefined,
        { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })
    : null;
  const inMode = (r) => r.rz_median_price != null &&
    (mode === "bounce" ? r.swing_dir === "short" : r.swing_dir === "long");
  const pick = (rows || []).filter(r => inMode(r) &&
    (stageF === "all" || r.rz_stage !== "EARLY IN THE MOVE"));
  // The default order is a fixed sequence of named fields, not a score:
  // already reacting off the zone, then inside it, then approaching it, then
  // past it; adequate samples ahead of thin ones; distance to the zone
  // breaks the tie. Nothing is weighted or summed.
  const STATUS_RANK = {
    "BOUNCING OFF ZONE": 0, "FADING OFF ZONE": 0, "IN ZONE": 1,
    "APPROACHING": 2, "BEYOND TYPICAL ZONE": 3, "BEYOND HISTORY": 4,
  };
  const val = (r, k) => ({
    sym: r.symbol,
    px: r.price == null ? -1 : r.price,
    ext: r.rz_extreme_price == null ? -1 : r.rz_extreme_price,
    cur: Math.abs(r.rz_cur_pct != null ? r.rz_cur_pct : (r.swing_pct || 0)),
    extpct: r.rz_extreme_pct == null ? 0 : r.rz_extreme_pct,
    days: r.swing_days || 0,
    off: r.rz_off_extreme_pct == null ? -1 : r.rz_off_extreme_pct,
    pen: r.rz_penetration == null ? -9999 : r.rz_penetration,
    dist: r.rz_dist_median_pct == null ? 999 : Math.abs(r.rz_dist_median_pct),
    med: r.rz_median_price == null ? -1 : r.rz_median_price,
    more: r.rz_more_move_pct == null ? 999 : r.rz_more_move_pct,
    left: r.rz_days_median == null ? 999 : r.rz_days_median,
    next: r.rz_next_pct == null ? -999 : r.rz_next_pct,
    tgt: r.rz_next_target == null ? -999 : r.rz_next_target,
    n: r.rz_n || 0, earn: r.days_to_earnings == null ? 999 : r.days_to_earnings,
  })[k];
  // Default ordering is a comparator chain over three named fields, in
  // order of precedence — never a weighted blend of them, which would let
  // a big distance quietly outvote the status the row is grouped by.
  const byStatus = (a, b) => {
    const ra = STATUS_RANK[a.rz_status] == null ? 5 : STATUS_RANK[a.rz_status];
    const rb = STATUS_RANK[b.rz_status] == null ? 5 : STATUS_RANK[b.rz_status];
    if (ra !== rb) return ra - rb;
    const ta = (a.rz_n || 0) >= 6 ? 0 : 1, tb = (b.rz_n || 0) >= 6 ? 0 : 1;
    if (ta !== tb) return ta - tb;
    return val(a, "dist") - val(b, "dist");
  };
  const sorted = pick.slice().sort((a, b) => {
    if (sortK === "status") return byStatus(a, b) * sortD;
    const x = val(a, sortK), y = val(b, sortK);
    return (x < y ? -1 : x > y ? 1 : 0) * sortD;
  });
  const TH = ({ k, children, tip }) => (
    <th className="scan-th-num" title={tip + " Click to sort."}
      onClick={() => { if (sortK === k) setSortD(-sortD); else { setSortK(k); setSortD(1); } }}
      style={{ cursor: "pointer" }}>
      {children}{sortK === k ? (sortD === 1 ? " ▲" : " ▼") : ""}
    </th>
  );
  return (
    <div className="rev-scan">
      <button className="swing-chart-toggle" onClick={() => setOpen(o => !o)}
        title={REV_TIP.scan}>
        {open ? "▾" : "▸"} Reversal scan — watchlist names near their historical zones
      </button>
      {open && (
        <>
          <div className="rev-scan-modes">
            <button className={`rr-btn ${mode === "bounce" ? "pd-f-on" : ""}`} onClick={() => setMode("bounce")}
              title="Stocks in active DOWN swings, placed against their own historical bottoms — long candidates.">
              Bounce candidates ({(rows || []).filter(r => r.rz_median_price != null && r.swing_dir === "short").length})</button>
            <button className={`rr-btn ${mode === "pullback" ? "pd-f-on" : ""}`} onClick={() => setMode("pullback")}
              title="Stocks in active UP swings, placed against their own historical tops — short candidates.">
              Pullback candidates ({(rows || []).filter(r => r.rz_median_price != null && r.swing_dir === "long").length})</button>
            <span className="rev-scan-sep" />
            <button className={`rr-btn ${stageF === "all" ? "pd-f-on" : ""}`}
              onClick={() => setStageF("all")} title={REV_TIP.scanStage}>
              All stages</button>
            <button className={`rr-btn ${stageF === "developed" ? "pd-f-on" : ""}`}
              onClick={() => setStageF("developed")} title={REV_TIP.scanStage}>
              Normal size or beyond ({(rows || []).filter(r => inMode(r) && r.rz_stage && r.rz_stage !== "EARLY IN THE MOVE").length})</button>
            <button className="scan-run-btn rev-scan-run" onClick={startScan}
              disabled={scanning} title={REV_TIP.scanRun}>
              {scanning ? (status && status.total
                ? `Scanning… ${status.scanned || 0}/${status.total}` : "Scanning…")
                : "Scan now"}</button>
          </div>
          <div className="rev-scan-meta" title={REV_TIP.scanRun}>
            {lastScan
              ? <>Board last scanned <b>{lastScan}</b> · {(rows || []).length} names · auto-refreshes 9 AM &amp; 6 PM ET</>
              : <>No scan on file yet — the board this reads is filled by the watchlist scan.</>}
            {status && status.error ? <span className="ab-err"> · {status.error}</span> : null}
          </div>
          {rows === null && <div className="rev-empty">Loading the scanned board…</div>}
          {rows !== null && sorted.length === 0 && (
            <div className="rev-empty">No scanned watchlist name is in an active {mode === "bounce" ? "down" : "up"} swing with a computable zone. Run a watchlist scan first — the board this reads is the one the Watchlist tab fills.</div>
          )}
          {sorted.length > 0 && (
            <div className="scan-table-wrap">
              <table className="scan-table rev-scan-table">
                <thead><tr>
                  <TH k="sym" tip="Ticker.">Symbol</TH>
                  <TH k="status" tip={REV_TIP.scanStatus}>Reversal status</TH>
                  <TH k="px" tip="Last scanned price.">Price</TH>
                  <TH k="ext" tip={`The running ${mode === "bounce" ? "low" : "high"} of the active swing — the deepest point it has reached, which is what the comparison set is conditioned on.`}>{mode === "bounce" ? "Running low" : "Running high"}</TH>
                  <TH k="cur" tip={`Current ${mode === "bounce" ? "decline" : "rally"} measured to the CURRENT price.`}>Now</TH>
                  <TH k="extpct" tip={`The same ${mode === "bounce" ? "decline" : "rally"} measured to its deepest point.`}>Deepest</TH>
                  <TH k="days" tip="Trading days the swing has been running.">Days</TH>
                  <TH k="off" tip={`How far price has already travelled back ${mode === "bounce" ? "up off the running low" : "down off the running high"}. The literal number — no confirmation threshold is applied.`}>Off extreme</TH>
                  <TH k="pen" tip={REV_TIP.penetration}>Into zone</TH>
                  <TH k="dist" tip="Distance from the current price to the MEDIAN historical reversal level, as a percent of price. Small = at the zone.">To median</TH>
                  <TH k="med" tip={`Median historical ${mode === "bounce" ? "bottom" : "top"} price, and the 25th-75th percentile zone around it.`}>Zone</TH>
                  <TH k="more" tip="Median ADDITIONAL move comparable swings still had from this depth before they turned — measured from the price actually available at each historical crossing.">More to go</TH>
                  <TH k="left" tip="Median remaining trading days, from where comparable historical swings stood at this depth.">Days left</TH>
                  <TH k="next" tip={`Median ${mode === "bounce" ? "rebound" : "pullback"} after comparable reversals.`}>{mode === "bounce" ? "Rebound" : "Pullback"}</TH>
                  <TH k="tgt" tip="The follow-on target: the median of one projection per comparable episode, each pairing that episode's own depth with its own follow-on move.">Target</TH>
                  <TH k="n" tip="Comparable historical swings behind the numbers (5-year scan frame — the card reads 10 years).">n</TH>
                  <TH k="earn" tip="Calendar days to the next known earnings report. Blank = none on file. The scan does not earnings-filter its history; the card does.">Earn</TH>
                </tr></thead>
                <tbody>
                  {sorted.slice(0, 20).map(r => (
                    <tr key={r.symbol} className={r.rz_extreme_in_zone ? "rev-inzone" : ""}
                      title={(r.rz_status ? r.rz_status + ". " : "") + (r.rz_share_exceeded >= 75 ? "Deeper than most of its own history — the zone rests on the few swings that went further." : "")}>
                      <td><b>{r.symbol}</b>{r.rz_zone_touched ? " ●" : r.rz_share_exceeded >= 75 ? " ⚠" : ""}</td>
                      <td className={`rev-scan-st tone-${REV_STATUS_TONE[r.rz_status] || "muted"}`}>{r.rz_status || "—"}</td>
                      <td className="scan-num">{r.price == null ? "—" : `$${Number(r.price).toFixed(2)}`}</td>
                      <td className="scan-num">{r.rz_extreme_price == null ? "—" : `$${Number(r.rz_extreme_price).toFixed(2)}`}</td>
                      <td className="scan-num">{Math.abs(r.rz_cur_pct != null ? r.rz_cur_pct : (r.swing_pct || 0)).toFixed(1)}%</td>
                      <td className="scan-num">{r.rz_extreme_pct == null ? "—" : `${Number(r.rz_extreme_pct).toFixed(1)}%`}</td>
                      <td className="scan-num">{r.swing_days}</td>
                      <td className="scan-num">{r.rz_off_extreme_pct == null ? "—" : (r.rz_off_extreme_pct === 0 ? "—" : `${mode === "bounce" ? "+" : "−"}${r.rz_off_extreme_pct}%`)}</td>
                      <td className="scan-num" title={r.rz_stage ? `${r.rz_stage} — ${r.rz_stage_ratio}% of a typical move.` : ""}>
                        {r.rz_penetration == null ? "—" : `${r.rz_penetration}%`}
                        {r.rz_stage === "EARLY IN THE MOVE" ? <small className="muted"> early</small> : null}
                      </td>
                      <td className="scan-num">{r.rz_dist_median_pct == null ? "—" : `${r.rz_dist_median_pct > 0 ? "+" : ""}${r.rz_dist_median_pct}%`}</td>
                      <td className="scan-num">{r.rz_median_price == null ? "—" : `$${Number(r.rz_median_price).toFixed(2)}`}
                        <small className="muted">{r.rz_band_low == null ? "" : ` (${Number(r.rz_band_low).toFixed(2)}–${Number(r.rz_band_high).toFixed(2)})`}</small></td>
                      <td className="scan-num">{r.rz_more_move_pct == null ? "—" : `${Number(r.rz_more_move_pct).toFixed(1)}%`}</td>
                      <td className="scan-num">{r.rz_days_median == null ? "—" : `~${r.rz_days_median}`}</td>
                      <td className="scan-num">{r.rz_next_pct == null ? "—" : `${mode === "bounce" ? "+" : "−"}${r.rz_next_pct}%`}</td>
                      <td className="scan-num">{r.rz_next_target == null ? "—" : `$${Number(r.rz_next_target).toFixed(2)}`}</td>
                      <td className="scan-num muted">{r.rz_n || "—"}</td>
                      <td className="scan-num">{r.days_to_earnings != null && r.days_to_earnings >= 0 && r.days_to_earnings <= 14 ? `⚠ ${r.days_to_earnings}d` : ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function SwingPatternCard({ apiFetch, ticker, capMode = "price", onCapMode = null, shareHist = null }) {
  const Term = window.Term || (({ children }) => <span>{children}</span>);
  const cardRef = useRef(null);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState(null);
  const [sens, setSens] = useState("standard"); // scaled to the stock (v4.54)
  const [tab, setTab] = useState("up");        // history table: up | down
  const [fMove, setFMove] = useState("all");   // size filter
  const [fDur, setFDur] = useState("all");     // duration filter
  const [fVol, setFVol] = useState("all");     // volume filter
  const [fCat, setFCat] = useState("all");     // catalyst filter
  const [fStruct, setFStruct] = useState("all"); // structure filter
  const [openRow, setOpenRow] = useState(null);  // expanded history row key
  const [focusKey, setFocusKey] = useState(null); // chart focus range {start,end}
  const [more, setMore] = useState(false);        // legacy analytics, collapsed

  // Change the ticker and the sensitivity within a moment of each other and
  // two requests are in flight at once; without a sequence guard the SLOWER,
  // older one can land last and paint the wrong symbol or the wrong
  // threshold over the newer answer. Only the most recent request may write.
  const reqRef = useRef(0);
  const load = async (sym, pct) => {
    if (!sym) return;
    const seq = ++reqRef.current;
    setLoading(true); setErr(null);
    try {
      // 10 years (v4.50): the reversal projection conditions on swings that
      // reached at least the current depth, and two years of history holds
      // too few completed swings for that cohort to mean anything. The
      // chart still opens on the last six months.
      const r = await apiFetch(`/api/swings?symbol=${encodeURIComponent(sym)}&sens=${pct}&period=10y`);
      const d = await r.json();
      if (seq !== reqRef.current) return;          // superseded
      if (d.error) setErr(d.error); else setData(d);
    } catch (e) { if (seq === reqRef.current) setErr(String(e)); }
    if (seq === reqRef.current) setLoading(false);
  };
  // Clear the previous symbol's swings the instant the ticker changes so the
  // card shows its loading skeleton instead of stale data from another symbol
  // (which could be misread). Not cleared on a sensitivity tweak.
  useEffect(() => { setData(null); setErr(null); }, [ticker]);
  useEffect(() => { load(ticker, sens); /* eslint-disable-next-line */ }, [ticker, sens]);

  // Resizable columns (desktop only). Adds a drag handle to each header cell
  // of the swing tables. Idempotent + re-runs when the tables change.
  useEffect(() => {
    if (typeof window === "undefined" || window.innerWidth <= 900) return;
    const root = cardRef.current; if (!root) return;
    const cleanups = [];
    root.querySelectorAll("table.swing-table thead").forEach(thead => {
      const ths = Array.from(thead.querySelectorAll("th"));
      ths.forEach((th, i) => {
        if (i === ths.length - 1 || th.querySelector(".col-resize-handle")) return;
        th.style.position = "relative";
        const h = document.createElement("span");
        h.className = "col-resize-handle";
        const onDown = (e) => {
          e.preventDefault(); e.stopPropagation();
          const startX = e.clientX, startW = th.offsetWidth;
          document.body.style.userSelect = "none";
          const move = (ev) => { th.style.width = Math.max(44, startW + ev.clientX - startX) + "px"; };
          const up = () => {
            window.removeEventListener("mousemove", move);
            window.removeEventListener("mouseup", up);
            document.body.style.userSelect = "";
          };
          window.addEventListener("mousemove", move);
          window.addEventListener("mouseup", up);
        };
        h.addEventListener("mousedown", onDown);
        th.appendChild(h);
        cleanups.push(() => { h.removeEventListener("mousedown", onDown); h.remove(); });
      });
    });
    return () => cleanups.forEach(fn => fn());
  }, [data, tab, sens]);

  const fmtUsd2 = (v) => v == null ? "—" : "$" + Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const sgn = (v) => (v == null ? "" : (v >= 0 ? "+" : ""));

  const a = data && data.analysis;
  const zz = data && data.params && data.params.zigzag;
  const ind = data && data.indicators;
  const upRhythm = data && data.rhythm;
  const downRhythm = data && data.down_rhythm;
  const upSwings = (data && data.swings) || [];
  const downSwings = (data && data.down_swings) || [];
  const isUp = a && a.direction === "up";
  const dirTone = a ? (isUp ? "up" : "down") : "";

  const matTone = (m) => ({ early: "up", developing: "up", mature: "", extended: "warn", exhausted: "down" }[m] || "");
  const confTone = (c) => ({ high: "up", medium: "", low: "warn" }[c] || "");
  const DECISION_TONE = {
    "Add on breakout": "go", "Add on pullback": "go", "Hold": "go",
    "Short trigger active": "short", "Short watch": "watch",
    "Take partial": "warn", "Cover partial": "warn", "Trail only": "warn",
    "Cover fully": "down", "No new trade": "muted",
  };
  // How each ladder target is derived (shown as a tooltip on the label).
  const TARGET_BASIS = {
    conservative: "25th percentile of this stock's past moves from a swing — most moves clear this.",
    median: "The typical (median) past move projected off the swing price.",
    aggressive: "75th percentile — only the stronger past moves reached this far.",
    extreme: "The single LARGEST prior move in the lookback, projected off the swing. An outlier ceiling — rarely repeated, hence the low confidence and 0 matches. Not a base case.",
  };

  const ScoreBar = ({ label, k, score, tone, factors }) => (
    <div className="swing-score">
      <div className="swing-score-row">
        <span><Term k={k}>{label}</Term></span>
        <b className={tone}>{score == null ? "—" : Math.round(score)}<small> / 100</small></b>
      </div>
      <div className="swing-bar"><div className={`swing-bar-fill ${tone}`} style={{ width: `${Math.max(0, Math.min(100, score || 0))}%` }} /></div>
      {factors && factors.length > 0 && <div className="swing-factors">{factors.slice(0, 3).join(" · ")}</div>}
    </div>
  );

  const histRhythm = tab === "up" ? upRhythm : downRhythm;
  const allHistSwings = tab === "up" ? upSwings : downSwings;
  const histSwings = useMemo(() => allHistSwings.filter(s => {
    const mag = Math.abs(s.pct_change || 0);
    if (fMove === "10" && mag < 10) return false;
    if (fMove === "20" && mag < 20) return false;
    const d = s.trading_days || 0;
    if (fDur === "short" && !(d >= 1 && d <= 3)) return false;
    if (fDur === "mid" && !(d >= 4 && d <= 8)) return false;
    if (fDur === "long" && d < 9) return false;
    if (fVol === "high" && !s.above_avg_vol) return false;
    if (fCat === "earnings" && !s.after_earnings) return false;
    if (fStruct === "broke" && !s.broke_resistance) return false;
    if (fStruct === "failed" && !s.failed_breakout) return false;
    return true;
  }), [allHistSwings, fMove, fDur, fVol, fCat, fStruct]);
  const filtersOn = fMove !== "all" || fDur !== "all" || fVol !== "all" || fCat !== "all" || fStruct !== "all";

  // Zoom the chart to a swing (earliest→latest date, padded a touch).
  const focusSwingOnChart = (s) => {
    const lo = s.low_date, hi = s.high_date;
    const start = lo < hi ? lo : hi, end = lo < hi ? hi : lo;
    setFocusKey({ start, end, k: start + end + Date.now() });
  };
  // Chart click → find the swing whose span contains that date, open its row.
  const pickSwingByTime = (t) => {
    const inSpan = (s) => {
      const a0 = s.low_date < s.high_date ? s.low_date : s.high_date;
      const b0 = s.low_date < s.high_date ? s.high_date : s.low_date;
      return t >= a0 && t <= b0;
    };
    let hit = upSwings.findIndex(inSpan);
    if (hit >= 0) { setTab("up"); setOpenRow(`up-${upSwings.length - 1 - hit}`); focusSwingOnChart(upSwings[hit]); return; }
    hit = downSwings.findIndex(inSpan);
    if (hit >= 0) { setTab("down"); setOpenRow(`down-${downSwings.length - 1 - hit}`); focusSwingOnChart(downSwings[hit]); }
  };

  return (
    <div className="card ab-card" ref={cardRef}>
      <div className="card-head">
        <div>
          <div className="kicker">Pattern recognition · {ticker}</div>
          <div className="card-title">Swing decision — where am I in this move?</div>
        </div>
        <div className="ab-controls">
          <select className="sb-select ab-days" value={sens} onChange={e => setSens(e.target.value)}
                  title={SENS_TIP}>
            <option value="major">Major swings</option>
            <option value="standard">Standard</option>
            <option value="sensitive">Sensitive</option>
          </select>
          <button className="scan-run-btn" onClick={() => load(ticker, sens)} disabled={loading}>
            {loading ? "Loading…" : "Refresh"}
          </button>
        </div>
      </div>
      {zz && zz.pct != null && (
        <div className="swing-sens-note" title={SENS_TIP}>
          A swing here means a reversal of <b>{(zz.pct * 100).toFixed(1)}%</b>
          {zz.source === "adaptive" && zz.typical_move_pct != null
            ? <> — scaled to {ticker}'s own travel of {zz.typical_move_pct}% in a typical month{zz.clamped ? " (capped)" : ""}</>
            : zz.source === "explicit" ? <> — as asked for</>
            : <> — not enough history to measure this stock's own travel, so the legacy fixed setting is used</>}
          {zz.min_move_pct != null && <>. Tables and chart lines below hide swings under <b>{zz.min_move_pct}%</b>.</>}
        </div>
      )}

      {err && <div className="ab-status"><span className="ab-err">{err}</span></div>}

      {loading && !data && (
        <div className="skel-block">
          <div className="skel skel-banner" />
          <div className="skel-grid">{[0,1,2,3,4,5].map(i => <div key={i} className="skel skel-cell" />)}</div>
          <div className="skel skel-bar" /><div className="skel skel-bar" />
        </div>
      )}

      {/* ── Reversal projection (v4.50) — the empirical read leads ──────── */}
      {data && <SwingReversalBlock data={data} />}

      {/* ── The chart, immediately under the projection (v4.51) ──────────
          Jerry's workflow is: read the projection, look at the chart,
          inspect the historical swings. The chart used to sit below the
          decision banner, the odds table, the target ladder and the trade
          plan; all of that is now behind "More details" below. Nothing was
          deleted — it stopped leading.                                   */}
      {data && (data.bars || []).length > 0 && (
        <TVAdvancedChart apiFetch={apiFetch} ticker={ticker} data={data}
          fallback={<SwingChart data={data} focusKey={focusKey} onPickSwing={pickSwingByTime} onClearFocus={() => { setFocusKey(null); setOpenRow(null); }}
                                capMode={capMode} onCapMode={onCapMode} shareHist={shareHist} />} />
      )}

      {/* ── What if I took this trade right here ─────────────────────── */}
      {data && data.reversal && data.reversal.ok && (
        <SwingWhatIf apiFetch={apiFetch} ticker={ticker} sens={sens}
                     reversal={data.reversal} onResult={setData} />
      )}

      {/* ── Everything below is the older analytical layer, collapsed ──── */}
      {a && (
        <button type="button" className="swing-chart-toggle" onClick={() => setMore(m => !m)}
          title="The decision banner, continuation and exhaustion scores, odds, target ladder and trade plan. All still computed — they simply no longer sit between the projection and the chart.">
          {more ? "▾" : "▸"} More details — decision engine, scores, odds, target ladder, trade plan
        </button>
      )}
      {more && a && (rv0 => (
        <div className="rev-context" title="Two readings the reversal projection deliberately does NOT use: both were tested as ways to narrow the comparable-swing set and both were rejected for failing to improve out-of-sample accuracy. Shown as context because they describe where price sits, not because they predict anything.">
          <span title={REV_TIP.rangepos}>20-day range position: <b>{rv0 && rv0.current && rv0.current.range_pos_20 != null ? `${rv0.current.range_pos_20} / 100` : "—"}</b></span>
          <span title={REV_TIP.regime}>Trend regime: <b>{rv0 && rv0.current ? (rv0.current.regime === "uptrend" ? "Uptrend" : rv0.current.regime === "downtrend" ? "Downtrend" : "Unknown") : "—"}</b> <small className="muted">vs 200-day</small></span>
          <span title="Both were rejected by walk-forward testing as cohort filters — kept visible, kept out of the arithmetic.">Neither narrows the comparison set.</span>
        </div>
      ))(data && data.reversal)}

      {/* ── Decision banner ─────────────────────────────────────────────── */}
      {more && a && a.decision && (
        <div className={`swing-decision tone-${DECISION_TONE[a.decision.action] || "muted"}`}
             title="The decision engine's recommended action for this setup, with the drivers behind it">
          <span className="swing-decision-action">{a.decision.action}</span>
          {(a.decision.drivers || []).length > 0 && (
            <span className="swing-decision-because">because {a.decision.drivers.join(" · ")}</span>
          )}
        </div>
      )}

      {/* ── Avoid-this-trade veto: fires only when several negatives align ── */}
      {more && a && a.status === "ok" && (() => {
        const reasons = [];
        if (a.odds && a.odds.expectancy_r != null && a.odds.expectancy_r < 0)
          reasons.push(`negative expectancy (${a.odds.expectancy_r}R)`);
        if (a.flow && a.flow.agrees_with_price === "disagrees")
          reasons.push("options flow disagrees with the move");
        if (a.exhaustion_score != null && a.exhaustion_score >= 60)
          reasons.push(`high exhaustion risk (${a.exhaustion_score}/100)`);
        if (a.maturity && /late|extend|over/i.test(a.maturity))
          reasons.push(`move is ${a.maturity}`);
        if (reasons.length < 2) return null;
        return (
          <div className="swing-veto" role="alert"
               title="Shown only when several independent negatives line up — a one-glance 'don't chase this' signal. Wait for a cleaner setup or a better price.">
            <span className="swing-veto-tag">⚠ Avoid / wait</span>
            <span className="swing-veto-why">Low-quality entry — {reasons.slice(0, 3).join(" · ")}.</span>
          </div>
        );
      })()}

      {/* ── Live decision box ───────────────────────────────────────────── */}
      {more && a && (a.status === "ok" || a.status === "no_rhythm") && (
        <div className={`swing-live swing-${dirTone}`}>
          <div className="swing-live-head">
            <span className={`swing-badge ${dirTone}`}>{isUp ? "LONG setup ▲" : "SHORT setup ▼"}</span>
            {a.trend_state && (
              <span className="swing-state" title="Plain-English read of the move">
                <Term k="trend_state">{a.trend_state}</Term>
              </span>
            )}
            {a.maturity && (
              <span className={`swing-maturity ${matTone(a.maturity)}`} title="Where this move sits in the stock's history">
                <Term k="maturity">{a.maturity}</Term>
              </span>
            )}
            {a.status === "no_rhythm" && <span className="swing-maturity">live move</span>}
            {a.do_not_sell_yet && <span className="swing-flag up"><Term k="do_not_sell_yet">Don't sell yet</Term></span>}
            {a.cover_too_early_risk && <span className="swing-flag down"><Term k="cover_too_early">Don't cover yet</Term></span>}
          </div>

          <div className="swing-live-grid">
            <div><span><Term k={isUp ? "swing_low" : "swing_high"}>From {a.from_label}</Term></span>
              <b>{fmtUsd2(a.from_price)} <small>· {fmtSwingDate(a.from_date)}</small></b></div>
            <div><span title="The latest traded price">Current price</span><b>{fmtUsd2(a.current_price)}</b></div>
            <div><span><Term k="current_move">Move so far</Term></span>
              <b className={dirTone}>{sgn(a.current_move_pct)}{a.current_move_pct}% <small>· {a.days_active}{a.days_active === 1 ? "day" : "days"}</small></b></div>
            {a.vs_history && (
              <div><span title="How this move's size compares to the stock's median historical swing (100% = typical)">vs typical move</span>
                <b>{a.vs_history.pct_of_median_move}% of median</b>
                <small className="swing-sub">med {a.vs_history.median_pct}% / {a.vs_history.median_days}d</small></div>
            )}
            {a.targets && (
              <div><span title="Where past moves of this size typically ended — the middle (most likely) projection">Median target</span>
                <b className={dirTone}>{fmtUsd2(a.targets[1].price)} <small>{sgn(a.targets[1].from_here_pct)}{a.targets[1].from_here_pct}% away</small></b></div>
            )}
            <div><span>RSI · rel-vol</span>
              <b><Term k="rsi14">{ind && ind.rsi14 != null ? ind.rsi14 : "—"}</Term> · <Term k="rel_vol">{ind && ind.rel_vol != null ? ind.rel_vol + "x" : "—"}</Term></b></div>
            {a.relative_strength && (
              <div><span><Term k="relative_strength">vs market (SPY)</Term></span>
                <b className={a.relative_strength.leading ? "up" : a.relative_strength.lagging ? "down" : ""}>
                  {sgn(a.relative_strength.vs_spy)}{a.relative_strength.vs_spy}% <small>{a.relative_strength.leading ? "leading" : a.relative_strength.lagging ? "lagging" : "tracking"}</small>
                </b></div>
            )}
            {a.flow && a.flow.data_available && (
              <div><span><Term k="swing_flow">Options flow</Term></span>
                <b className={a.flow.label === "bullish" ? "up" : a.flow.label === "bearish" ? "down" : ""}>
                  {a.flow.label} <small>quality {a.flow.quality}</small>
                </b></div>
            )}
            {a.key_levels && a.key_levels.next && (
              <div><span><Term k="key_levels">Next {a.key_levels.next.kind}</Term></span>
                <b className="warn">{fmtUsd2(a.key_levels.next.price)} <small>{sgn(a.key_levels.next.pct_away)}{a.key_levels.next.pct_away}% · {fmtSwingDate(a.key_levels.next.date)}</small></b></div>
            )}
          </div>

          {a.key_levels && a.key_levels.note && (
            <div className="swing-levelnote"><Term k="key_levels">⊟ Level read:</Term> {a.key_levels.note}</div>
          )}

          {a.level_stats && (() => {
            const ls = a.level_stats;
            const held = ls.hold_rate >= 0.5;
            return (
              <div className="swing-levelstat"
                   title={`From this stock's own history: of ${ls.touches} times price reached the ${ls.kind} near $${ls.level}, it ${held ? "held (bounced)" : "broke through"} more often. 'Held' = reversed away from the level before closing decisively through it.`}>
                <span className="swing-levelstat-ico" aria-hidden="true">⟲</span>
                At ${ls.level}: held <b className={held ? "up" : "down"}>{Math.round(ls.hold_rate * 100)}%</b> of {ls.touches} past touch{ls.touches === 1 ? "" : "es"}
                {ls.median_bounce_pct != null && held && (
                  <span className="muted"> · typical bounce +{ls.median_bounce_pct}%{ls.median_bounce_days ? ` over ${ls.median_bounce_days}d` : ""}</span>
                )}
                {!held && <span className="muted"> · breaks through more than it holds</span>}
              </div>
            );
          })()}

          {(a.broke_resistance || a.after_earnings) && (
            <div className="swing-tags">
              {a.broke_resistance && <span className="swing-tag up"><Term k="broke_resistance">⤴ Broke {isUp ? "resistance" : "support"}</Term></span>}
              {a.after_earnings && <span className="swing-tag"><Term k="after_earnings">⚡ Post-earnings move</Term></span>}
            </div>
          )}

          {a.flow && a.flow.data_available && (
            <div className={`swing-flowagree agree-${a.flow.agrees_with_price}`}>
              <div className="swing-flowagree-head">
                <span><Term k="swing_flow">Options flow agreement</Term></span>
                <b className={a.flow.agrees_with_price === "agrees" ? (isUp ? "up" : "down") : a.flow.agrees_with_price === "disagrees" ? "warn" : ""}>
                  {a.flow.label} · flow {a.flow.agrees_with_price === "agrees" ? "agrees with price" : a.flow.agrees_with_price === "disagrees" ? "disagrees with price" : "neutral vs price"}
                </b>
              </div>
              <div className="swing-flowagree-grid">
                <div><span title="Total premium in bullish options flow today (calls bought / puts sold)">Bullish premium</span><b className="up">{fmtUsd(a.flow.bull_premium, 1)}</b></div>
                <div><span title="Total premium in bearish options flow today (puts bought / calls sold)">Bearish premium</span><b className="down">{fmtUsd(a.flow.bear_premium, 1)}</b></div>
                <div><span title="How aggressive call buying is — sweeps hit several exchanges at once (sweep count in parentheses)">Call sweep pressure</span><b>{a.flow.call_sweep_pressure} <small>({a.flow.call_sweeps})</small></b></div>
                <div><span title="How aggressive put buying / hedging is (sweep count in parentheses)">Put hedge pressure</span><b>{a.flow.put_hedge_pressure} <small>({a.flow.put_sweeps})</small></b></div>
              </div>
            </div>
          )}

          {a.signal_note && <div className="swing-signal">{a.signal_note}</div>}
          {a.status === "no_rhythm" && a.note && <div className="swing-signal">{a.note}</div>}

          {a.continuation_score != null && (
            <div className="swing-scores">
              <ScoreBar label="Continuation" k="continuation_score" score={a.continuation_score} tone={isUp ? "up" : "down"} factors={a.continuation_factors} />
              <ScoreBar label="Exhaustion" k="exhaustion_score" score={a.exhaustion_score} tone="warn" factors={a.exhaustion_factors} />
            </div>
          )}
        </div>
      )}

      {/* ── Odds & risk/reward — decision synthesis from this stock's history ─ */}
      {more && a && a.status === "ok" && a.odds && (() => {
        const o = a.odds;
        const vClass = ({ favorable: "up", unfavorable: "down", balanced: "warn" }[o.verdict]) || "muted";
        return (
          <div className={`swing-odds odds-${vClass}`}>
            <div className="swing-odds-head">
              <span className="swing-subtitle" title="A trade-decision read built only from this stock's OWN past swings of the same direction — how good the reward-to-risk is, how often a move this far went on to the next target, and the resulting expected value. Not generic; specific to this name's rhythm.">Odds &amp; risk / reward</span>
              <span className={`swing-odds-verdict ${vClass}`} title="Overall read combining reward:risk with the historical hit rate. Favorable = positive expected value and healthy R:R.">{o.verdict}</span>
            </div>
            <div className="swing-odds-grid">
              <div title="Reward-to-risk at the planned entry: distance from entry to the next target ÷ distance from entry to the invalidation (stop). 'from here' uses the current price instead of the planned entry.">
                <span>Reward : risk</span>
                <b className={o.reward_risk >= 1.5 ? "up" : o.reward_risk < 1 ? "down" : ""}>{o.reward_risk != null ? `${o.reward_risk} : 1` : "—"}</b>
                {o.reward_risk_now != null && <small className="swing-sub">{o.reward_risk_now} : 1 from here</small>}
              </div>
              <div title={`Of the ${o.sample} past ${o.target_label ? a.direction + "-" : ""}moves that ran at least this far, the share that went on to reach the ${o.target_label} target.`}>
                <span>Hit rate</span>
                <b className={o.win_pct >= 55 ? "up" : o.win_pct < 40 ? "down" : ""}>{o.win_pct != null ? `${o.win_pct}%` : "—"}</b>
                <small className="swing-sub">{o.sample} similar move{o.sample === 1 ? "" : "s"}</small>
              </div>
              <div title="Expected value per attempt in R (risk units): hit-rate × reward:risk − miss-rate. Above 0 means the setup pays out over many tries.">
                <span>Expected value</span>
                <b className={o.expectancy_r > 0 ? "up" : o.expectancy_r < 0 ? "down" : ""}>{o.expectancy_r != null ? `${o.expectancy_r > 0 ? "+" : ""}${o.expectancy_r}R` : "—"}</b>
              </div>
              <div title="The reward leg (next ladder rung beyond the current move) and the stop where the thesis is invalidated.">
                <span>Target / stop</span>
                <b className={isUp ? "up" : "down"}>{fmtUsd2(o.target_price)}</b>
                <small className="swing-sub">stop {fmtUsd2(o.risk_price)}</small>
              </div>
            </div>
            <div className="swing-odds-note">{o.note}</div>
          </div>
        );
      })()}


      {/* ── Target ladder ───────────────────────────────────────────────── */}
      {more && a && a.status === "ok" && (
        <div style={{ marginTop: 12 }}>
          <div className="swing-subtitle"><Term k="target_ladder">Projected target ladder</Term> — from {a.from_label} {fmtUsd2(a.from_price)}</div>
          {a.key_levels && ((a.key_levels.supports || []).length > 0 || (a.key_levels.resistances || []).length > 0) && (
            <div className="swing-levels">
              <span className="swing-levels-lbl"><Term k="key_levels">Key levels</Term></span>
              {(a.key_levels.resistances || []).slice().reverse().map((l, i) => (
                <span key={"r" + i} className="swing-lvl res" title={`Resistance · prior swing high ${fmtSwingDate(l.date)}`}>{fmtUsd2(l.price)} <small>+{l.pct_away}%</small></span>
              ))}
              <span className="swing-lvl now">{fmtUsd2(a.current_price)} now</span>
              {(a.key_levels.supports || []).map((l, i) => (
                <span key={"s" + i} className="swing-lvl sup" title={`Support · prior swing low ${fmtSwingDate(l.date)}`}>{fmtUsd2(l.price)} <small>{l.pct_away}%</small></span>
              ))}
            </div>
          )}
          <div className="scan-table-wrap">
          <table className="scan-table swing-table mtable">
            <thead>
              <tr>
                <th title="Projection tier — conservative, median, aggressive, or extreme">Target</th>
                <th className="scan-th-num" title={`Percent ${isUp ? "gain" : "drop"} from the swing origin to this target`}>{isUp ? "Upside" : "Downside"} %</th>
                <th className="scan-th-num" title="Projected price at this target">Price</th>
                <th className="scan-th-num" title="Percent move still needed from the current price ('reached' if already hit)">From here</th>
                <th className="scan-th-num" title="Estimated date this target is reached, based on similar past moves">By (est.)</th>
                <th className="scan-th-num"><Term k="confidence_rating">Confidence</Term></th>
              </tr>
            </thead>
            <tbody>
              {a.targets.map((t, i) => (
                <tr key={i} className="scan-row">
                  <td data-label="Target" style={{ textTransform: "capitalize" }} title={TARGET_BASIS[t.label] || ""}>{t.label}{t.reached ? " ✓" : ""}</td>
                  <td data-label={isUp ? "Upside %" : "Downside %"} className="scan-num">{sgn(isUp ? t.pct_move : -t.pct_move)}{isUp ? t.pct_move : -t.pct_move}%</td>
                  <td data-label="Price" className="scan-num">{fmtUsd2(t.price)}</td>
                  <td data-label="From here" className={`scan-num ${t.reached ? "muted" : dirTone}`}>{t.reached ? "reached" : `${sgn(t.from_here_pct)}${t.from_here_pct}%`}</td>
                  <td data-label="By (est.)" className="scan-num">{fmtSwingDate(t.eta_date)}</td>
                  <td data-label="Confidence" className={`scan-num ${confTone(t.confidence)}`} title={`Matched ${t.matched} past move${t.matched === 1 ? "" : "s"} of this size or bigger`}>{t.confidence}</td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
          {a.confidence && (
            <div className={`swing-confwhy conf-${a.confidence.level}`}>
              <b><Term k="confidence_rating">Confidence: {a.confidence.level}</Term></b>
              {" "}<span>because {(a.confidence.reasons || []).join(", ")}.</span>
            </div>
          )}
        </div>
      )}

      {/* ── Trade plan ──────────────────────────────────────────────────── */}
      {more && a && a.status === "ok" && a.trade_plan && (
        <div className="swing-plan">
          <div className="swing-subtitle" title="A concrete plan for this setup: where to enter, where it's wrong, targets, and how long to hold">{a.trade_plan.side === "long" ? "Long" : "Short"} trade plan</div>
          <div className="swing-plan-grid">
            <div><span><Term k="trade_entry_zone">Entry zone</Term></span><b>{fmtUsd2(a.trade_plan.entry_zone[0])} – {fmtUsd2(a.trade_plan.entry_zone[1])}</b></div>
            <div><span><Term k="trade_invalidation">Invalidation</Term></span><b className="down">{fmtUsd2(a.trade_plan.invalidation)}</b></div>
            <div><span><Term k="trade_t1">Target 1 (median)</Term></span><b className={dirTone}>{fmtUsd2(a.trade_plan.t1)}</b></div>
            <div><span><Term k="trade_t2">Target 2 (stretch)</Term></span><b className={dirTone}>{fmtUsd2(a.trade_plan.t2)}</b></div>
            <div><span><Term k="trade_extreme">Extreme</Term></span><b className={dirTone}>{fmtUsd2(a.trade_plan.stretch)}</b></div>
            <div><span><Term k="trade_holding">Holding window</Term></span>
              {(() => {
                const hw = a.trade_plan.holding_window || "";
                const m = /^(.*?)\s*\(through\s*(.+)\)\s*$/.exec(hw);
                return m
                  ? <b>{m[1]}<small className="swing-sub">through {m[2]}</small></b>
                  : <b>{hw}</b>;
              })()}</div>
          </div>
          <div className="swing-plan-note">{a.trade_plan.entry_note}</div>
          <div className="swing-plan-note muted">{a.trade_plan.invalidation_note}</div>
          <div className="swing-plan-cols">
            <div>
              <div className="swing-plan-h up" title="Factors that support staying in / adding to this trade">Reasons to stay</div>
              <ul>{a.trade_plan.reason_to_stay.map((r, i) => <li key={i}>{r}</li>)}</ul>
            </div>
            <div>
              <div className="swing-plan-h warn" title="Signs that argue for taking profits or exiting">Exit warnings</div>
              <ul>{a.trade_plan.exit_warnings.map((r, i) => <li key={i}>{r}</li>)}</ul>
            </div>
          </div>
          {a.similar_move && <div className="swing-plan-note"><b><Term k="similar_move">Similar past move:</Term></b> {a.similar_move.note}</div>}
        </div>
      )}

      {/* ── History table (up / down toggle + filters) ──────────────────── */}
      <div className="swing-histnav" style={{ marginTop: 14 }}>
        <button type="button" className={tab === "up" ? "active" : ""} onClick={() => setTab("up")} title="Past upward swings in this stock's history (count)">Up-swings ({upSwings.length})</button>
        <button type="button" className={tab === "down" ? "active" : ""} onClick={() => setTab("down")} title="Past downward swings in this stock's history (count)">Down-swings ({downSwings.length})</button>
      </div>

      {(upSwings.length > 0 || downSwings.length > 0) && (
        <div className="swing-filters" title="Narrow the history to setups like the one happening now">
          <span className="swing-filters-label"><Term k="swing_filters">Filter</Term></span>
          <select className="sb-select" value={fMove} onChange={e => setFMove(e.target.value)}>
            <option value="all">Any size</option>
            <option value="10">≥ 10%</option>
            <option value="20">≥ 20%</option>
          </select>
          <select className="sb-select" value={fDur} onChange={e => setFDur(e.target.value)}>
            <option value="all">Any length</option>
            <option value="short">1–3 days</option>
            <option value="mid">4–8 days</option>
            <option value="long">9+ days</option>
          </select>
          <select className="sb-select" value={fVol} onChange={e => setFVol(e.target.value)}>
            <option value="all">Any volume</option>
            <option value="high">Above-avg vol</option>
          </select>
          <select className="sb-select" value={fCat} onChange={e => setFCat(e.target.value)}>
            <option value="all">Any catalyst</option>
            <option value="earnings">After earnings</option>
          </select>
          <select className="sb-select" value={fStruct} onChange={e => setFStruct(e.target.value)}>
            <option value="all">Any structure</option>
            <option value="broke">Broke {tab === "up" ? "resistance" : "support"}</option>
            <option value="failed">Failed breakout</option>
          </select>
          {filtersOn && <button type="button" className="swing-filters-clear" onClick={() => { setFMove("all"); setFDur("all"); setFVol("all"); setFCat("all"); setFStruct("all"); }}>Clear</button>}
        </div>
      )}

      {histRhythm && (
        <div className="ab-status">
          <b>{histRhythm.count}</b> {tab === "up" ? "up" : "down"}-swings · usually <b>{histRhythm.days_p25}–{histRhythm.days_p75} trading days</b>
          {" "}· <b className={tab === "up" ? "up" : "down"}>{tab === "up" ? "+" : "−"}{histRhythm.pct_p25}% to {tab === "up" ? "+" : "−"}{histRhythm.pct_p75}%</b>
          {" "}(median <b>{tab === "up" ? "+" : "−"}{histRhythm.pct_median}%</b>, ~{histRhythm.days_median}d)
          {" "}· full range {histRhythm.days_min}–{histRhythm.days_max}d / {histRhythm.pct_min}–{histRhythm.pct_max}%
        </div>
      )}

      {histSwings.length > 0 ? (
        <div className="scan-table-wrap" style={{ marginTop: 8 }}>
          <table className="scan-table swing-table mtable mtable-hist">
            <thead>
              {tab === "up" ? (
                <tr>
                  <th><Term k="swing_low">Swing low</Term></th><th className="scan-th-num" title="Price at the swing low — where the move started.">Low $</th>
                  <th><Term k="swing_high">Swing high</Term></th><th className="scan-th-num" title="Price at the swing high — where the move ended.">High $</th>
                  <th className="scan-th-num" title="Calendar days from the swing low to the swing high.">Days</th><th className="scan-th-num" title="Dollar change from the low to the high.">$ chg</th>
                  <th className="scan-th-num" title="Percent gain from the swing low to the swing high.">% chg</th><th className="scan-th-num" title="Average percent gain per day across the swing — its pace.">Avg/day</th>
                  <th className="scan-th-num" title="How steadily the swing progressed instead of arriving in one burst — smoother moves tend to repeat more reliably.">Rhythm</th><th title="Notable conditions during the swing, such as an earnings report inside the window or unusual gaps.">Flags</th>
                </tr>
              ) : (
                <tr>
                  <th><Term k="swing_high">Swing high</Term></th><th className="scan-th-num" title="Price at the swing high — where the decline started.">High $</th>
                  <th><Term k="swing_low">Swing low</Term></th><th className="scan-th-num" title="Price at the swing low — where the decline ended.">Low $</th>
                  <th className="scan-th-num" title="Calendar days from the swing high to the swing low.">Days</th><th className="scan-th-num" title="Dollar change from the high to the low.">$ chg</th>
                  <th className="scan-th-num" title="Percent decline from the swing high to the swing low.">% drop</th><th className="scan-th-num" title="Average percent decline per day across the swing — its pace.">Avg/day</th>
                  <th className="scan-th-num" title="How steadily the swing progressed instead of arriving in one burst — smoother moves tend to repeat more reliably.">Rhythm</th><th title="Notable conditions during the swing, such as an earnings report inside the window or unusual gaps.">Flags</th>
                </tr>
              )}
            </thead>
            <tbody>
              {histSwings.slice().reverse().map((s, i) => {
                const rk = `${tab}-${i}`;
                const open = openRow === rk;
                const det = s.detail || {};
                return (
                  <React.Fragment key={rk}>
                    <tr className={`scan-row swing-exrow${open ? " open" : ""}`}
                        onClick={() => {
                          if (open) { setOpenRow(null); setFocusKey(null); }  // click again = collapse + zoom back out
                          else { setOpenRow(rk); focusSwingOnChart(s); }
                        }}
                        title="Click to expand & zoom to this move · click again to zoom back out">
                      {tab === "up" ? (
                        <React.Fragment>
                          <td data-label="Swing low"><span className="swing-caret">{open ? "▾" : "▸"}</span> {fmtSwingDate(s.low_date)}</td>
                          <td data-label="Low $" className="scan-num">{fmtUsd2(s.low_price)}</td>
                          <td data-label="Swing high">{fmtSwingDate(s.high_date)}</td>
                          <td data-label="High $" className="scan-num">{fmtUsd2(s.high_price)}</td>
                        </React.Fragment>
                      ) : (
                        <React.Fragment>
                          <td data-label="Swing high"><span className="swing-caret">{open ? "▾" : "▸"}</span> {fmtSwingDate(s.high_date)}</td>
                          <td data-label="High $" className="scan-num">{fmtUsd2(s.high_price)}</td>
                          <td data-label="Swing low">{fmtSwingDate(s.low_date)}</td>
                          <td data-label="Low $" className="scan-num">{fmtUsd2(s.low_price)}</td>
                        </React.Fragment>
                      )}
                      <td data-label="Days" className="scan-num">{s.trading_days}</td>
                      <td data-label="$ chg" className={`scan-num ${tab === "up" ? "" : "down"}`}>{fmtUsd2(s.dollar_change)}</td>
                      <td data-label={tab === "up" ? "% chg" : "% drop"} className={`scan-num ${tab === "up" ? "up" : "down"}`}>{s.pct_change}%</td>
                      <td data-label="Avg/day" className="scan-num">{s.avg_daily_pct}%</td>
                      <td data-label="Rhythm" className="scan-num">{s.matches_rhythm ? "✓" : "·"}</td>
                      <td data-label="Flags" className="swing-flagcell">
                        {s.above_avg_vol && <span title={`Above-average volume${s.vol_ratio ? ` (${s.vol_ratio}x)` : ""}`}>🔥</span>}
                        {s.broke_resistance && <span title={`Broke prior ${tab === "up" ? "resistance" : "support"}`}>⤴</span>}
                        {s.failed_breakout && <span title="Failed breakout — level didn't hold">⚠</span>}
                        {s.after_earnings && <span title="Launched after an earnings report">⚡</span>}
                      </td>
                    </tr>
                    {open && (
                      <tr className="swing-detailrow">
                        <td colSpan={10} className="mtable-full">
                          <div className="swing-detailgrid">
                            {det.before && <div><span>Before the move</span><b>{det.before}</b></div>}
                            {det.beyond_median && <div><span>Past the median target</span><b>{det.beyond_median}</b></div>}
                            {det.after && <div><span>After the {tab === "up" ? "high" : "low"}</span><b>{det.after}</b></div>}
                            {det.hold_vs_target && <div><span>Sell at target vs hold</span><b>{det.hold_vs_target}</b></div>}
                            {!det.before && !det.after && <div><span>Detail</span><b>Not enough surrounding history for this swing.</b></div>}
                          </div>
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (!err && !loading && (
        <div className="ab-empty">
          {filtersOn && allHistSwings.length > 0
            ? `No ${tab === "up" ? "up" : "down"}-swings match these filters — adjust or clear them.`
            : `No major ${tab === "up" ? "up" : "down"}-swings found for ${ticker} in this window.`}
        </div>
      ))}

      <SwingReversalScan apiFetch={apiFetch} />
    </div>
  );
}

// Trade ticket: turn a swing read into a sized, EV-ranked order. Stop = swing
// origin (where the thesis dies), target = origin + the stock's typical move,
// size = risk-budget / per-share risk. EV is the expected R-multiple. All from
// fields already on the row — no extra cost.
function computeTicket(r, acct, riskPct) {
  if (!r || !r.swing_dir || r.swing_from == null || r.swing_med_pct == null || r.last == null) return {};
  const r2 = (x) => Math.round(x * 100) / 100;
  const long = r.swing_dir === "long";
  const stop = r.swing_from;
  const target = long ? stop * (1 + r.swing_med_pct / 100) : stop * (1 - r.swing_med_pct / 100);
  const price = r.last;
  const risk = Math.abs(price - stop);
  const reward = long ? (target - price) : (price - target);
  const base = { tk_target: r2(target), tk_stop: r2(stop) };
  if (!(risk > 0) || !(reward > 0)) return { ...base, tk_rr: null, tk_ev: null, tk_size: null };  // exhausted / no edge
  const rr = reward / risk;
  const wr = r.swing_winrate != null ? r.swing_winrate : 0.5;
  const ev = wr * rr - (1 - wr);
  const size = Math.floor(((acct || 0) * (riskPct || 0) / 100) / risk);
  return { ...base, tk_rr: r2(rr), tk_ev: r2(ev), tk_size: size > 0 ? size : null,
           tk_riskUsd: size > 0 ? Math.round(size * risk) : null,
           tk_rewardUsd: size > 0 ? Math.round(size * reward) : null,
           tk_wr: Math.round(wr * 100) };
}

// Global cooldown so the watchlist board's auto-reconcile scan can't thrash
// across tab switches / remounts.
let _wlLastAutoScan = 0;

// ── Watchlist column presets (v4.92) ───────────────────────────────────────
//
// The stocks table has forty-six columns and measures about 3,500 CSS pixels
// wide — inside a 440-pixel phone that is eight screens of sideways scrolling
// to read one row. These presets are VIEWS OVER THE SAME COLUMNS: nothing is
// deleted, "All columns" is always one click away, sorting and filtering are
// untouched, and the chooser can put any column back. Symbol is in every
// preset and pinned, because a wide table you have scrolled sideways stops
// telling you which stock each row is.
const WL_PRESETS = [
  { id: "overview", label: "Overview",
    tip: "What the name is and what it did today: price, change, the flow edge and the suggested side.",
    cols: ["symbol", "company", "tag", "last", "change", "from_open", "edge",
           "setup", "prem_sell", "market_cap", "sector"] },
  { id: "flow", label: "Options flow",
    tip: "Everything the options tape says: premium by side, sweeps, alerts, conviction and the verdict.",
    cols: ["symbol", "last", "edge", "flow_net", "flow_agree", "flow_bull", "flow_bear",
           "call_prem", "put_prem", "net_prem", "pc_ratio", "ask_call_prem", "ask_put_prem",
           "call_sweeps", "put_sweeps", "flow_alerts", "flow_quality", "flow_cc_risk",
           "flow_verdict"] },
  { id: "technicals", label: "Technicals",
    tip: "Where price sits: momentum, relative volume, distance from the moving averages, and period returns.",
    cols: ["symbol", "last", "change", "from_open", "rsi", "rel_vol", "rvol_rank",
           "from_ma20", "from_ma50", "from_ma200", "wtd", "mtd", "qtd", "ytd",
           "swing_dir", "swing_stage"] },
  { id: "earnings", label: "Earnings & value",
    tip: "The calendar and the fundamentals: next report, multiples, size and classification.",
    cols: ["symbol", "company", "next_earnings", "pe", "forward_pe", "market_cap",
           "sector", "industry", "weekly", "tag"] },
  // v5.39: who owes the most, and how it is holding up as rates rise.
  { id: "debt", label: "Debt & rates",
    tip: "Debt, cash burn and short interest from each company's profile, a Debt risk rating with its reasons, and how the stock has moved when the 10-year yield rose. Sort Debt risk to see the most exposed first.",
    cols: ["symbol", "company", "last", "mtd", "market_cap", "debt_risk", "debt_total",
           "net_debt_ebitda", "debt_to_mcap", "fcf", "short_pct", "si_trend", "rate_move",
           "sector", "tag"] },
  { id: "all", label: "All columns",
    tip: "Every column, for a deliberate side-by-side comparison.",
    cols: null },
];
const WL_PRESET_KEY = "jerry_wl_preset_v1";
const WL_HIDDEN_KEY = "jerry_wl_hidden_v1";

function WatchlistTableCard({ apiFetch, onSwitchTicker, market, onRemoveSymbol, watchlistSymbols }) {
  const [board, setBoard] = useState(null);
  const [err, setErr] = useState(null);
  const [sort, setSort] = useState({ key: "edge", dir: "desc" });
  const [gsort, setGsort] = useState({ key: "net", dir: "desc" });
  const [view, setView] = useState("stocks"); // stocks | sectors | industries
  const [fSector, setFSector] = useState("all");
  const [fIndustry, setFIndustry] = useState("all");
  const [fTag, setFTag] = useState("all");
  const [q, setQ] = useState("");
  const [fMcap, setFMcap] = useState("all");
  const [primeOnly, setPrimeOnly] = useState(false);  // confluence shortlist
  const [acct, setAcct] = useState(() => { try { return Number(localStorage.getItem("jerry_acct")) || 100000; } catch { return 100000; } });
  const [riskPct, setRiskPct] = useState(() => { try { return Number(localStorage.getItem("jerry_riskpct")) || 1; } catch { return 1; } });
  useEffect(() => { try { localStorage.setItem("jerry_acct", String(acct)); } catch {} }, [acct]);
  useEffect(() => { try { localStorage.setItem("jerry_riskpct", String(riskPct)); } catch {} }, [riskPct]);
  const [removed, setRemoved] = useState(() => new Set()); // optimistic hide after delete
  const [ctx, setCtx] = useState(null); // right-click menu: { x, y, symbol }
  const [analystBy, setAnalystBy] = useState({}); // symbol -> fresh-action summary (badge)
  const pollRef = useRef(null);

  // Fresh-analyst-action map for the in-table badge (cheap, server-cached).
  useEffect(() => {
    let stop = false;
    const grab = async () => {
      try {
        const r = await apiFetch("/api/watchlist_analyst");
        const d = await r.json();
        if (!stop) setAnalystBy((d && d.by_symbol) || {});
      } catch (_) { /* badge is best-effort */ }
    };
    grab();
    const t = setInterval(grab, 5 * 60 * 1000);
    return () => { stop = true; clearInterval(t); };
  }, []);

  // `fresh` goes past the shared copy (v5.51): while a scan runs, that copy is
  // the board from before it, whose "not scanning" ended the wait at once.
  const load = async (fresh) => {
    try {
      const d = fresh ? await okJson(await apiFetch("/api/watchlist_table", { noCache: true }))
                      : await sharedJson(apiFetch, "/api/watchlist_table", 20000);
      setBoard(d); setErr(null); return d;
    }
    catch (e) { setErr(e.message || String(e)); return null; }
  };
  useEffect(() => { load(); return () => { if (pollRef.current) clearInterval(pollRef.current); }; }, []);
  const startScan = async () => {
    setErr(null);
    try { await okJson(await apiFetch("/api/watchlist_table/scan?force=1", { noCache: true })); }
    catch (e) { setErr(e.message || String(e)); return; }
    await load(true);
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = setInterval(async () => {
      const d = await load(true);
      if (!d || !d.status || !d.status.scanning) { clearInterval(pollRef.current); pollRef.current = null; }
    }, 4000);
  };

  const status = (board && board.status) || {};
  const allRows = useMemo(() => edgesFor((board && board.rows) || []), [board]);
  // Live watchlist set: the scan cache can lag behind the current watchlist
  // (a deleted symbol stays in the cache until the next scan). Filtering to
  // the live watchlist makes the table reflect reality immediately and keeps
  // right-click deletes from "coming back" on refresh.
  const wlSet = useMemo(() => (
    (watchlistSymbols && watchlistSymbols.length)
      ? new Set(watchlistSymbols.map(s => String(s).toUpperCase()))
      : null
  ), [watchlistSymbols]);
  const rows = useMemo(() => allRows
    .filter(r => !removed.has(r.symbol) && (!wlSet || wlSet.has(String(r.symbol).toUpperCase())))
    .map(r => ({ ...r, ...computeTicket(r, acct, riskPct) })),
    [allRows, removed, wlSet, acct, riskPct]);
  const mcapPass = (mc) => (MCAP_PRED[fMcap] || MCAP_PRED.all)(mc || 0);
  // Prime setup = the two independent lenses agree AND the move is early:
  // options-flow Edge direction == price-swing direction, swing just starting.
  // That's the highest-conviction "beginning of the move" trade.
  const isPrime = (r) => {
    if (r.swing_stage !== "early" || !r.swing_dir) return false;
    return (r.swing_dir === "long" && r.edge_dir === "long")
        || (r.swing_dir === "short" && r.edge_dir === "short");
  };
  const primeCount = useMemo(() => rows.filter(isPrime).length, [rows]);
  // Crowding check: if the Prime setups pile into one sector, that's really
  // one bet, not many — pros net correlated risk.
  const primeCrowd = useMemo(() => {
    const ps = rows.filter(isPrime);
    if (ps.length < 3) return null;
    const by = {};
    ps.forEach(r => { const s = r.sector || "—"; by[s] = (by[s] || 0) + 1; });
    let top = null, n = 0;
    Object.entries(by).forEach(([s, c]) => { if (c > n) { n = c; top = s; } });
    return (top && n >= 3 && n / ps.length >= 0.5) ? { sector: top, n, total: ps.length } : null;
  }, [rows]);
  const scanning = !!status.scanning;
  const sectors = (board && board.sectors) || [];
  const industries = (board && board.industries) || [];
  const tagOpts = (board && board.tags) || [];

  const COLS = [
    { k: "symbol", label: "Symbol" }, { k: "company", label: "Company" },
    { k: "tag", label: "Tag" }, { k: "weekly", label: "Weekly" },
    { k: "edge", label: "Edge", num: true }, { k: "setup", label: "Setup" },
    { k: "prem_sell", label: "Premium" },
    { k: "swing_dir", label: "Swing" }, { k: "swing_stage", label: "Timing" },
    { k: "tk_ev", label: "EV", num: true }, { k: "tk_size", label: "Size", num: true },
    { k: "rvol_rank", label: "Vol", num: true },
    { k: "last", label: "Price", num: true }, { k: "market_cap", label: "Mkt Cap", num: true },
    { k: "pe", label: "P/E", num: true }, { k: "forward_pe", label: "Fwd P/E", num: true },
    { k: "industry", label: "Industry" }, { k: "sector", label: "Sector" },
    { k: "rsi", label: "RSI", num: true }, { k: "rel_vol", label: "Rel Vol", num: true },
    { k: "flow_net", label: "Flow", num: true }, { k: "flow_agree", label: "Agree" },
    { k: "flow_bull", label: "Bull", num: true }, { k: "flow_bear", label: "Bear", num: true },
    { k: "call_prem", label: "Bull $", num: true }, { k: "put_prem", label: "Bear $", num: true },
    { k: "net_prem", label: "Net $", num: true }, { k: "pc_ratio", label: "P/C", num: true },
    { k: "ask_call_prem", label: "Ask C$", num: true }, { k: "ask_put_prem", label: "Ask P$", num: true },
    { k: "call_sweeps", label: "C Swp", num: true }, { k: "put_sweeps", label: "P Swp", num: true },
    { k: "flow_alerts", label: "Alerts", num: true }, { k: "flow_quality", label: "Conv", num: true },
    { k: "flow_cc_risk", label: "CC Risk", num: true }, { k: "flow_verdict", label: "Verdict" },
    { k: "next_earnings", label: "Earnings", num: true },
    { k: "change", label: "Chg%", num: true },
    { k: "from_open", label: "% From Open", num: true },
    { k: "wtd", label: "WTD%", num: true }, { k: "mtd", label: "MTD%", num: true },
    { k: "qtd", label: "QTD%", num: true }, { k: "ytd", label: "YTD%", num: true },
    { k: "from_ma20", label: "%20DMA", num: true }, { k: "from_ma50", label: "%50DMA", num: true },
    { k: "from_ma200", label: "%200DMA", num: true },
    // v5.39 — Debt & rates
    { k: "debt_risk", label: "Debt risk", num: true }, { k: "debt_total", label: "Debt", num: true },
    { k: "net_debt_ebitda", label: "Debt/EBITDA", num: true }, { k: "debt_to_mcap", label: "Debt/Cap", num: true },
    { k: "fcf", label: "FCF", num: true }, { k: "short_pct", label: "Short %", num: true },
    { k: "short_chg", label: "Short Δ", num: true }, { k: "rate_move", label: "Rate move", num: true },
    // v5.40 — FINRA's twice-monthly short interest
    { k: "si_trend", label: "Short trend", num: true },
  ];
  const STR = new Set(["symbol", "company", "tag", "weekly", "industry", "sector", "flow_agree", "flow_verdict", "setup", "prem_sell", "swing_dir", "swing_stage"]);
  const setSortKey = (k) => setSort(s => s.key === k ? { key: k, dir: s.dir === "asc" ? "desc" : "asc" } : { key: k, dir: STR.has(k) ? "asc" : "desc" });

  // Per-column header tooltips.
  const COL_TIPS = {
    symbol: "Ticker symbol (★ = Prime setup). Click a row to open it.",
    company: "Company name",
    tag: "Your category from the imported CSV — use the Tag filter to group your list.",
    weekly: "Whether the stock has weekly options (from your CSV). Yes / No / blank.",
    edge: "Edge — signed options-flow conviction (+long / −short), size-normalized. Sort to rank morning buys vs sells. The dot shows flow freshness: green = live this scan, grey = minutes old, amber = hours old (cached — outside this scan's live-flow budget).",
    setup: "Plain-English read of the edge drivers", prem_sell: "Suggested premium-selling side",
    swing_dir: "Active price-swing direction (long/short)", swing_stage: "Where in the swing the move is (early/mid/late)",
    tk_ev: "Expected value per trade in R (win-rate × reward:risk − loss odds)", tk_size: "Risk-based position size (account × risk% ÷ stop distance)",
    rvol_rank: "Realized-vol rank 0-100 vs the stock's own year (↑ rich → sell premium, ↓ cheap → buy)",
    last: "Last price (live during market hours)", market_cap: "Market capitalization",
    pe: "Trailing P/E", forward_pe: "Forward P/E", industry: "Industry", sector: "Sector",
    rsi: "RSI(14)", rel_vol: "Relative volume vs 20-day average",
    flow_net: "Net options-flow direction/score", flow_agree: "Does flow agree with the price move?",
    flow_bull: "Bullish flow sub-score", flow_bear: "Bearish flow sub-score",
    call_prem: "Total call premium today", put_prem: "Total put premium today", net_prem: "Net (call − put) premium",
    pc_ratio: "Put/Call premium ratio", ask_call_prem: "Ask-side (aggressive) call premium", ask_put_prem: "Ask-side (aggressive) put premium",
    call_sweeps: "Call sweep count", put_sweeps: "Put sweep count", flow_alerts: "Unusual-flow alert count",
    flow_quality: "Flow conviction 0-100 (0 noise, 100 high-conviction)", flow_cc_risk: "Covered-call risk 0-100 (high = avoid selling calls)",
    flow_verdict: "Decision-engine verdict", next_earnings: "Next earnings date (days away)",
    change: "Change % today (live)", from_open: "% from today's open — (live price − open) / open. Sort to rank intraday gainers from the open (live).",
    wtd: "Week-to-date % (live)", mtd: "Month-to-date % (live)",
    qtd: "Quarter-to-date % (live)", ytd: "Year-to-date % (live)",
    from_ma20: "% from the 20-day moving average (live)", from_ma50: "% from the 50-day MA (live)", from_ma200: "% from the 200-day MA (live)",
    debt_risk: "Debt risk: High, Elevated or Low, from how much the company owes against its yearly operating profit and its size, whether it burns cash while in debt, and (when there is debt) whether shorts are piling in. Hover a rating for the reasons. Sorts most exposed first.",
    debt_total: "Total debt (loans and bonds) from the company's profile",
    net_debt_ebitda: "Net debt (debt minus cash) divided by a year of operating profit before interest, taxes and depreciation (EBITDA). 4x or more is heavily borrowed. \"Net cash\" = more cash than debt.",
    debt_to_mcap: "Total debt as a share of the company's market value. 50% or more: the debt is half the company.",
    fcf: "Free cash flow over the last year: cash in from the business minus spending on equipment. Negative = burning cash.",
    short_pct: "Share of the tradable stock (the float) that is sold short",
    short_chg: "Change in shares sold short against a month earlier. Rising = shorts piling in.",
    rate_move: "How the stock has moved, on average, for each +0.10% rise in the 10-year Treasury yield, over the last six months of trading days. -2% means it fell about 2% per +0.10%.",
    si_trend: "Short interest in FINRA's latest twice-monthly report against the one before. ▲3 means it rose three reports in a row (about six weeks), with the total rise over that run. Sorts by the latest change.",
  };
  // Movable columns — drag a header to reorder; order persists per device.
  const COL_ORDER_KEY = "jerry_wl_colorder_v1";
  const _defaultOrder = COLS.map(c => c.k);
  const [colOrder, setColOrder] = useState(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(COL_ORDER_KEY) || "null");
      if (Array.isArray(saved)) {
        const known = new Set(_defaultOrder);
        const kept = saved.filter(k => known.has(k));
        const added = _defaultOrder.filter(k => !kept.includes(k));  // surface new columns
        return [...kept, ...added];
      }
    } catch (_) {}
    return _defaultOrder;
  });
  useEffect(() => { try { localStorage.setItem(COL_ORDER_KEY, JSON.stringify(colOrder)); } catch (_) {} }, [colOrder]);
  const _colByKey = {}; COLS.forEach(c => { _colByKey[c.k] = c; });
  const orderedCols = colOrder.map(k => _colByKey[k]).filter(Boolean);

  // Which of the forty-six are on screen. A preset picks a set; the chooser
  // edits it and the picker then reads "Custom". Symbol is never removable —
  // it is what tells you whose row you are looking at.
  const [wlPreset, setWlPreset] = useState(() => {
    try { return localStorage.getItem(WL_PRESET_KEY) || "overview"; }
    catch (e) { return "overview"; }
  });
  const [wlHidden, setWlHidden] = useState(() => {
    try { return new Set(JSON.parse(localStorage.getItem(WL_HIDDEN_KEY) || "[]")); }
    catch (e) { return new Set(); }
  });
  const [chooserOpen, setChooserOpen] = useState(false);
  const [wlDetail, setWlDetail] = useState(null);        // phone: expanded row
  const wlIsPhone = useIsPhone();
  // The phone's filter row is essential-out, advanced-folded (v4.95). The
  // count is the safety catch: a folded filter that is still narrowing the
  // list is a list that looks short for no visible reason, so the toggle
  // always says how many are on.
  const [wlMoreFilters, setWlMoreFilters] = useState(false);
  // The PRESET decides which columns are on screen; `wlHidden` only applies
  // once you have edited one, at which point the picker reads "Custom". The
  // first version derived the visible set from `wlHidden` alone, so a
  // remembered preset name showed all forty-six columns until you clicked
  // the preset again — the label said one thing and the table did another.
  const visibleCols = useMemo(() => {
    const p = WL_PRESETS.find(x => x.id === wlPreset);
    if (p && p.cols) {
      const keep = new Set(p.cols);
      return orderedCols.filter(c => c.k === "symbol" || keep.has(c.k));
    }
    if (wlPreset === "custom") {
      return orderedCols.filter(c => c.k === "symbol" || !wlHidden.has(c.k));
    }
    return orderedCols;                     // "All columns"
  }, [colOrder, wlPreset, wlHidden]);

  const pickPreset = (id) => {
    setWlPreset(id);
    try { localStorage.setItem(WL_PRESET_KEY, id); } catch (e) {}
  };
  const toggleCol = (k) => {
    if (k === "symbol") return;             // it is what names the row
    // Editing a preset starts Custom FROM what is currently on screen, not
    // from all forty-six — otherwise unticking one column would add the
    // thirty-five the preset was hiding.
    const base = wlPreset === "custom"
      ? new Set(wlHidden)
      : new Set(orderedCols.map(c => c.k).filter(x => !visibleCols.some(v => v.k === x)));
    if (base.has(k)) base.delete(k); else base.add(k);
    setWlHidden(base);
    setWlPreset("custom");
    try {
      localStorage.setItem(WL_HIDDEN_KEY, JSON.stringify([...base]));
      localStorage.setItem(WL_PRESET_KEY, "custom");
    } catch (e) {}
  };
  const presetLabel = (WL_PRESETS.find(p => p.id === wlPreset) || {}).label || "Custom";

  const dragColKey = useRef(null);
  const onColDrop = (targetK) => {
    const from = dragColKey.current; dragColKey.current = null;
    if (!from || from === targetK) return;
    setColOrder(prev => {
      const arr = prev.filter(k => k !== from);
      const idx = arr.indexOf(targetK);
      arr.splice(idx < 0 ? arr.length : idx, 0, from);
      return arr;
    });
  };

  // Industry dropdown is scoped to the selected sector so it only lists
  // industries that actually live in that sector.
  const industryOpts = useMemo(() => {
    if (fSector === "all") return industries;
    const set = new Set();
    rows.forEach(r => { if (r.sector === fSector && r.industry) set.add(r.industry); });
    return Array.from(set).sort();
  }, [rows, industries, fSector]);
  // If the chosen industry isn't in the (newly) selected sector, reset it.
  useEffect(() => {
    if (fIndustry !== "all" && !industryOpts.includes(fIndustry)) setFIndustry("all");
  }, [industryOpts, fIndustry]);

  // Live-price overlay state + helpers. The batch poll that fills liveQ is
  // further down (it needs `shown`); the state lives here so `filtered` can
  // sort by the live "% From Open".
  const [liveQ, setLiveQ] = useState({});          // symbol -> live last price
  const liveLast = (r) => { const q = liveQ[r.symbol]; return (q && q.last != null) ? q.last : r.last; };
  const reb = (r, oldPct) => {
    const q = liveQ[r.symbol];
    const live = q && q.last != null ? q.last : null;
    if (live == null || !r.last || oldPct == null) return oldPct;
    return ((live / r.last) * (1 + oldPct / 100) - 1) * 100;
  };
  // % from today's open. Prefer the live quote's open (always today's), fall
  // back to the scan's open; rebase against the live price (open is fixed
  // intraday). Works as soon as quotes arrive — no re-scan needed.
  const foVal = (r) => {
    const q = liveQ[r.symbol];
    const open = (q && q.open != null) ? q.open : r.open;
    const last = liveLast(r);
    return (open && last != null) ? ((last - open) / open) * 100 : null;
  };
  // Daily change %. Use the live quote's own change (always measured vs the
  // PRIOR SESSION's close — Friday on a Monday) rather than rebasing the scan's
  // `change`, whose base is the scan's previous daily bar — which is Thursday
  // when the scan ran pre-open Monday, making CHG% wrongly include Friday.
  const chgVal = (r) => {
    const q = liveQ[r.symbol];
    return (q && q.chg != null) ? q.chg : reb(r, r.change);
  };
  // Columns whose displayed value is the LIVE-rebased % (not the raw scan
  // field). Sorting must use the same live value or the order won't match what
  // Every column that DISPLAYS a live value must SORT on that same live value,
  // or the order won't match what's on screen:
  //   last       -> liveLast (live price)
  //   change     -> chgVal   (live quote's daily change)
  //   from_open  -> foVal    (live, vs today's open)
  //   wtd..%DMAs -> reb      (live, rebased to the live price)
  // Everything else sorts on the scanned field.
  const REB_KEYS = new Set(["wtd", "mtd", "qtd", "ytd", "from_ma20", "from_ma50", "from_ma200"]);
  const sortValOf = (r, key) => key === "debt_risk" ? r.debt_score
    : key === "si_trend" ? r.si_chg
    : key === "from_open" ? foVal(r)
    : key === "change" ? chgVal(r)
    : key === "last" ? liveLast(r)
    : (REB_KEYS.has(key) ? reb(r, r[key]) : r[key]);

  // How many of the folded filters are currently narrowing the list. Exactly
  // the predicates in `filtered` below, so the count can never claim a filter
  // is off while it is still removing rows.
  const wlNarrowing = (primeOnly ? 1 : 0) + (fSector !== "all" ? 1 : 0)
    + (fIndustry !== "all" ? 1 : 0) + (fTag !== "all" ? 1 : 0)
    + (fMcap !== "all" ? 1 : 0);

  const filtered = useMemo(() => {
    let out = rows.filter(r => {
      if (primeOnly && !isPrime(r)) return false;
      if (fSector !== "all" && r.sector !== fSector) return false;
      if (fIndustry !== "all" && r.industry !== fIndustry) return false;
      if (fTag !== "all" && (r.tag || "") !== fTag) return false;
      if (fMcap !== "all" && !mcapPass(r.market_cap)) return false;
      if (q && !`${r.symbol} ${r.company || ""}`.toLowerCase().includes(q.toLowerCase())) return false;
      return true;
    });
    const { key, dir } = sort, mul = dir === "asc" ? 1 : -1;
    out = out.slice().sort((a, b) => {
      // Live %-columns (Chg/WTD/MTD/QTD/YTD/%DMAs/% From Open) sort on the LIVE
      // value so the order matches the live numbers shown; others sort the field.
      let av = sortValOf(a, key);
      let bv = sortValOf(b, key);
      if (av == null && bv == null) return 0;
      if (av == null) return 1; if (bv == null) return -1;
      if (typeof av === "string") return av.localeCompare(bv) * mul;
      return (av - bv) * mul;
    });
    return out;
  }, [rows, fSector, fIndustry, fTag, fMcap, q, sort, primeOnly, liveQ]);

  // Progressive rendering: the stocks table can hold ~550 rows × 40+ columns.
  // Painting them all (and re-painting on every sort/filter) is the table's
  // biggest cost. Render a chunk and append more as you scroll — after a sort
  // you look at the top anyway, so this caps the expensive re-render at one
  // chunk while keeping auto column widths stable (the set only grows). True
  // row-windowing was avoided on purpose: this table is auto-layout with a
  // sticky first column, so windowing would make columns jitter horizontally.
  const WL_CHUNK = 120;
  const [visN, setVisN] = useState(WL_CHUNK);
  // Reset to the top when the result set genuinely changes (sort / filter /
  // search / new scan) — NOT on live-price re-sorts, which would otherwise
  // yank the scroll back to the top every poll.
  useEffect(() => { setVisN(WL_CHUNK); }, [sort, q, fSector, fIndustry, fTag, fMcap, primeOnly, rows]);
  const wlScrollRef = useRef(null);
  const onWlScroll = (e) => {
    if (visN >= filtered.length) return;
    const el = e.currentTarget;
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 600) {
      setVisN(n => Math.min(n + WL_CHUNK, filtered.length));
    }
  };
  const shown = view === "stocks" ? filtered.slice(0, visN) : filtered;

  // ── Live price overlay: batch-poll /api/quote for the on-screen rows ────
  // CHG%/WTD/MTD/QTD/YTD, the %DMAs and % From Open are all (price − base)/base
  // with a base that's fixed intraday, so we rebase against the live price —
  // no re-scan. 25 symbols/call, Schwab-cached; pauses when hidden.
  const shownSymsKey = view === "stocks" ? shown.map(r => r.symbol).join(",") : "";
  useEffect(() => {
    if (view !== "stocks" || !shownSymsKey) return;
    const syms = shownSymsKey.split(",");
    let stop = false;
    const poll = async () => {
      if (document.hidden) return;
      for (let i = 0; i < syms.length && !stop; i += 25) {
        const batch = syms.slice(i, i + 25);
        try {
          const r = await apiFetch(`/api/quote?tickers=${encodeURIComponent(batch.join(","))}`);
          if (!r.ok) continue;
          const j = await r.json();
          if (stop) return;
          const res = j.results || {};
          setLiveQ(prev => {
            const next = { ...prev };
            for (const s of batch) { const q = res[s]; if (q && q.last) next[s] = { last: q.last, open: q.open != null ? q.open : null, chg: q.change_pct != null ? q.change_pct : null }; }
            return next;
          });
        } catch (_) {}
      }
    };
    poll();
    const id = setInterval(poll, 20000);   // 20s; quote cache is 25s
    return () => { stop = true; clearInterval(id); };
  }, [shownSymsKey, view]);

  // How many of the user's tracked symbols aren't in the last scan's board —
  // either added since the scan, or skipped because the data source returned
  // no price for them. Surfaced so the count gap never looks like missing data.
  const notScanned = useMemo(() => {
    if (!watchlistSymbols || !watchlistSymbols.length) return 0;
    const boardSet = new Set(allRows.map(r => String(r.symbol).toUpperCase()));
    return watchlistSymbols.filter(s => !boardSet.has(String(s).toUpperCase())).length;
  }, [allRows, watchlistSymbols]);

  // Auto-reconcile: if the board is badly out of sync with the watchlist (lots
  // of tracked symbols missing — e.g. after a restore or bulk add), kick a
  // scan automatically so the table fills itself in, instead of making the
  // user find "Scan now". Bounded by a 10-minute global cooldown so it can't
  // thrash, and only fires once the board has actually loaded.
  useEffect(() => {
    if (scanning || !board) return;
    if (notScanned < 25) return;
    const now = Date.now();
    if (now - _wlLastAutoScan < 10 * 60 * 1000) return;
    _wlLastAutoScan = now;
    startScan();
  }, [notScanned, scanning, board]);

  // Sector / industry rollup. Sums the per-stock premium fields (all from
  // the flow_alerts call already made — no extra UW cost) so you can see
  // where money is flowing in and out at the group level. Respects the
  // sector/industry dropdowns so you can drill the industry rollup into a
  // single sector. Stocks with no flow data are counted but contribute $0.
  const groupKey = view === "sectors" ? "sector" : "industry";
  const groups = useMemo(() => {
    if (view === "stocks") return [];
    const base = rows.filter(r => {
      if (fSector !== "all" && r.sector !== fSector) return false;
      if (fIndustry !== "all" && r.industry !== fIndustry) return false;
      if (fTag !== "all" && (r.tag || "") !== fTag) return false;
      if (fMcap !== "all" && !mcapPass(r.market_cap)) return false;
      return true;
    });
    const map = new Map();
    base.forEach(r => {
      const name = r[groupKey] || "—";
      let g = map.get(name);
      if (!g) { g = { name, stocks: 0, withFlow: 0, mcap: 0, nBull: 0, nBear: 0, bull: 0,
                      bear: 0, net: 0, askC: 0, askP: 0, cSwp: 0, pSwp: 0, alerts: 0 };
                map.set(name, g); }
      g.stocks++;
      g.mcap += r.market_cap || 0;
      if (r.flow_available) {
        g.withFlow++;
        g.bull += r.call_prem || 0; g.bear += r.put_prem || 0;
        g.net += r.net_prem || 0;
        g.askC += r.ask_call_prem || 0; g.askP += r.ask_put_prem || 0;
        g.cSwp += r.call_sweeps || 0; g.pSwp += r.put_sweeps || 0;
        g.alerts += r.flow_alerts || 0;
        if (r.net_prem > 0) g.nBull++; else if (r.net_prem < 0) g.nBear++;
      }
    });
    let arr = Array.from(map.values());
    arr.forEach(g => { g.pc = g.bull > 0 ? Math.round(g.bear / g.bull * 100) / 100 : null; });
    const { key, dir } = gsort, mul = dir === "asc" ? 1 : -1;
    arr.sort((a, b) => {
      let av = a[key], bv = b[key];
      if (av == null && bv == null) return 0;
      if (av == null) return 1; if (bv == null) return -1;
      if (typeof av === "string") return av.localeCompare(bv) * mul;
      return (av - bv) * mul;
    });
    return arr;
  }, [rows, view, groupKey, fSector, fIndustry, fTag, fMcap, gsort]);
  const GCOLS = [
    { k: "name", label: view === "sectors" ? "Sector" : "Industry" },
    { k: "stocks", label: "Stocks", num: true },
    { k: "mcap", label: "Mkt Cap", num: true },
    { k: "nBull", label: "Bull #", num: true }, { k: "nBear", label: "Bear #", num: true },
    { k: "bull", label: "Bull $", num: true }, { k: "bear", label: "Bear $", num: true },
    { k: "net", label: "Net $", num: true }, { k: "pc", label: "P/C", num: true },
    { k: "askC", label: "Ask C$", num: true }, { k: "askP", label: "Ask P$", num: true },
    { k: "cSwp", label: "C Swp", num: true }, { k: "pSwp", label: "P Swp", num: true },
    { k: "alerts", label: "Alerts", num: true },
  ];
  const setGsortKey = (k) => setGsort(s => s.key === k ? { key: k, dir: s.dir === "asc" ? "desc" : "asc" } : { key: k, dir: k === "name" ? "asc" : "desc" });
  // Drill a group row down into the per-stock view, pre-filtered.
  const drillGroup = (name) => {
    if (view === "sectors") setFSector(name === "—" ? "all" : name);
    else setFIndustry(name === "—" ? "all" : name);
    setView("stocks");
  };
  // Right-click delete: hide the row immediately and remove it from the
  // (server-synced) watchlist via the parent handler.
  const doRemove = (sym) => {
    setRemoved(prev => { const n = new Set(prev); n.add(sym); return n; });
    if (onRemoveSymbol) onRemoveSymbol(sym);
    setCtx(null);
  };
  useEffect(() => {
    if (!ctx) return undefined;
    const close = () => setCtx(null);
    const onKey = (e) => { if (e.key === "Escape") setCtx(null); };
    document.addEventListener("click", close);
    document.addEventListener("scroll", close, true);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("click", close);
      document.removeEventListener("scroll", close, true);
      document.removeEventListener("keydown", onKey);
    };
  }, [ctx]);

  const pctCls = (v) => v == null ? "" : v >= 0 ? "up" : "down";
  const pct = (v) => v == null ? "—" : `${v >= 0 ? "+" : ""}${Math.round(v * 100) / 100}%`;
  const flowCell = (r) => {
    if (!r.flow_available || r.flow_net == null) return <span className="muted">—</span>;
    const d = r.flow_dir;
    const cls = d === "bull" ? "up" : d === "bear" ? "down" : "muted";
    const lbl = d === "bull" ? "Bull" : d === "bear" ? "Bear" : "Mixed";
    return <span className={cls} title="Net options-flow direction (bullish − bearish premium share)">{lbl} {r.flow_net >= 0 ? "+" : ""}{r.flow_net}</span>;
  };
  const agreeCell = (r) => {
    if (!r.flow_available || !r.flow_agree) return <span className="muted">—</span>;
    if (r.flow_agree === "agrees") return <span className="up" title="Options flow agrees with the recent price trend">✓ agrees</span>;
    if (r.flow_agree === "disagrees") return <span className="down" title="Options flow disagrees with the recent price trend">✗ against</span>;
    return <span className="muted" title="Mixed / neutral flow">~ neutral</span>;
  };
  // Compact signed $ for premium columns (e.g. $1.2M, -$540K). Blank/0 → —
  const prem$ = (v) => (v == null) ? "—" : (v === 0 ? "—" : window.fmt$M(v));
  const numOr = (v) => v == null ? "—" : v;
  const edgeCell = (r) => {
    if (r.edge == null) return <span className="muted">—</span>;
    const cls = r.edge >= 15 ? "up" : r.edge <= -15 ? "down" : "muted";
    const f = flowFreshness(r.flow_ts);
    return (
      <span className="wt-edge">
        <b className={cls}>{r.edge > 0 ? "+" : ""}{r.edge}</b>
        {f && <span className={`wt-flowdot ${f.tone}`} title={`Options flow ${f.label}${r.flow_cached ? " (cached — outside this scan's live-flow budget)" : " (live this scan)"}`} />}
      </span>
    );
  };
  const setupCell = (r) => {
    if (!r.setup) return <span className="muted">—</span>;
    const cls = r.edge_dir === "long" ? "up" : r.edge_dir === "short" ? "down" : "muted";
    return <span className={cls}>{r.edge_er ? "⚠ " : ""}{r.setup}</span>;
  };
  // Price-swing direction (long/short bias) + how far along the move is.
  const swingCell = (r) => {
    if (!r.swing_dir) return <span className="muted">—</span>;
    const long = r.swing_dir === "long";
    const tip = r.swing_pct != null ? `${long ? "Up" : "Down"} move ${r.swing_pct}% over ${r.swing_days}d` : "";
    return <span className={long ? "up" : "down"} title={tip}>{long ? "Long" : "Short"}</span>;
  };
  const timingCell = (r) => {
    if (!r.swing_stage) return <span className="muted">—</span>;
    const cls = r.swing_stage === "early" ? "up" : r.swing_stage === "late" ? "down" : "muted";
    const tip = r.swing_stage === "early" ? "Near the start of the move — best entry"
      : r.swing_stage === "late" ? "Extended — don't chase; wait for a pullback"
      : "Mid-move — enter on a pullback";
    return <span className={cls} title={tip}>{r.swing_stage}</span>;
  };
  // Expected R-multiple — the desk-style ranker. >0 = positive expectancy.
  const evCell = (r) => {
    if (r.tk_ev == null) return <span className="muted" title={r.tk_target ? "Target already reached — no edge left here" : "—"}>—</span>;
    const cls = r.tk_ev >= 0.2 ? "up" : r.tk_ev < 0 ? "down" : "muted";
    return <b className={cls} title={`Expected value per trade. R:R ${r.tk_rr}, win-rate ${r.tk_wr}% → ${r.tk_ev >= 0 ? "+" : ""}${r.tk_ev}R expected`}>{r.tk_ev >= 0 ? "+" : ""}{r.tk_ev}R</b>;
  };
  // Realized-volatility regime → buy-vs-sell-premium read.
  const volCell = (r) => {
    if (r.rvol_rank == null) return <span className="muted">—</span>;
    const hot = r.rvol_rank >= 70, cold = r.rvol_rank <= 30;
    const cls = hot ? "down" : cold ? "up" : "muted";
    const tip = `Realized-vol rank ${r.rvol_rank} (20d vol ${r.rvol}% vs its own year). `
      + (hot ? "Elevated — premium likely rich → favor SELLING premium (credit spreads / CSPs)."
        : cold ? "Calm/cheap — favor BUYING premium (long calls/puts) or directional shares."
        : "Mid — no strong premium edge either way.");
    return <span className={cls} title={tip}>{r.rvol_rank}{hot ? " ↑" : cold ? " ↓" : ""}</span>;
  };
  // Risk-based position size for the current account / risk-per-trade.
  const sizeCell = (r) => {
    if (r.tk_size == null) return <span className="muted">—</span>;
    const dir = r.swing_dir === "long" ? "Buy" : "Short";
    const tip = `${dir} ${r.tk_size} sh · risk $${r.tk_riskUsd?.toLocaleString()} → reward $${r.tk_rewardUsd?.toLocaleString()} · R:R ${r.tk_rr} · target $${r.tk_target} / stop $${r.tk_stop}`;
    return <span title={tip}>{r.tk_size.toLocaleString()}<small className="muted"> sh</small></span>;
  };

  // One <td> for a (column, row) pair — data-driven so columns can be reordered.
  const renderCell = (c, r) => {
    const k = c.k;
    switch (k) {
      case "symbol": {
        const an = analystBy[r.symbol];
        const fresh = an && an.fresh_today;
        // Streak badge when the current run is near the stock's own record.
        const sdir = r.streak_dir, scount = r.streak_count || 0;
        const srec = sdir === "up" ? (r.longest_up || 0) : sdir === "down" ? (r.longest_down || 0) : 0;
        const sNear = (sdir === "up" || sdir === "down") && srec >= 4 && scount >= srec - 1;
        const sBadge = sNear ? (
          <span className={`wl-streak-badge ${sdir === "up" ? "up" : "down"}`}
                title={`${scount}-day ${sdir} streak — near its 2y record of ${srec}${sdir === "down" ? " (possible exhaustion / mean-reversion watch)" : ""}`}>
            {sdir === "up" ? "▲" : "▼"}{scount}
          </span>) : null;
        return <td key={k} className="wl-sym">{isPrime(r) && <span className="wl-prime-star" title="Prime setup — flow + swing agree, move is early">★ </span>}{r.symbol}{fresh && <span className={`wl-analyst-badge wl-an-${an.direction || "neutral"}`} title={`Fresh analyst action today: ${an.action_type || "action"}${an.count > 1 ? ` (${an.count} firms)` : ""} · impact ${Math.round(an.score || 0)}`}>⚡</span>}{sBadge}</td>;
      }
      case "company": return <td key={k} className="wl-co">{r.company || "—"}</td>;
      case "tag": return <td key={k} className="wl-txt">{r.tag
        ? <span className="wl-tag-chip" title={"Your category: " + r.tag}>{r.tag}</span> : "—"}</td>;
      case "weekly": return <td key={k} className="wl-txt" title={r.weekly === true ? "Has weekly options" : r.weekly === false ? "No weekly options" : "Unknown"}>{r.weekly === true ? "Yes" : r.weekly === false ? "No" : "—"}</td>;
      case "edge": return <td key={k} className="scan-num" title={r.edge_tip || ""}>{edgeCell(r)}</td>;
      case "setup": return <td key={k} className="wl-txt" title={r.edge_tip || ""}>{setupCell(r)}</td>;
      case "prem_sell": return <td key={k} className="wl-txt">{r.prem_sell || "—"}</td>;
      case "swing_dir": return <td key={k} className="wl-txt">{swingCell(r)}</td>;
      case "swing_stage": return <td key={k} className="wl-txt">{timingCell(r)}</td>;
      case "tk_ev": return <td key={k} className="scan-num">{evCell(r)}</td>;
      case "tk_size": return <td key={k} className="scan-num">{sizeCell(r)}</td>;
      case "rvol_rank": return <td key={k} className="scan-num">{volCell(r)}</td>;
      case "last": return <td key={k} className="scan-num" title={liveQ[r.symbol] != null ? "Live" : "Last scan"}>{fmtUsd(liveLast(r), 2)}</td>;
      case "market_cap": return <td key={k} className="scan-num">{fmtMktCap(r.market_cap)}</td>;
      case "pe": return <td key={k} className="scan-num">{r.pe != null ? r.pe : "—"}</td>;
      case "forward_pe": return <td key={k} className="scan-num">{r.forward_pe != null ? r.forward_pe : "—"}</td>;
      case "industry": return <td key={k} className="wl-txt">{r.industry || "—"}</td>;
      case "sector": return <td key={k} className="wl-txt" title={sectorSourceTip(r)}>{r.sector || "—"}</td>;
      case "rsi": return <td key={k} className="scan-num">{r.rsi != null ? r.rsi : "—"}</td>;
      case "rel_vol": return <td key={k} className="scan-num">{r.rel_vol != null ? r.rel_vol + "x" : "—"}</td>;
      case "flow_net": return <td key={k} className="scan-num">{flowCell(r)}</td>;
      case "flow_agree": return <td key={k} className="wl-txt">{agreeCell(r)}</td>;
      case "flow_bull": return <td key={k} className="scan-num up">{numOr(r.flow_bull)}</td>;
      case "flow_bear": return <td key={k} className="scan-num down">{numOr(r.flow_bear)}</td>;
      case "call_prem": return <td key={k} className="scan-num up">{prem$(r.call_prem)}</td>;
      case "put_prem": return <td key={k} className="scan-num down">{prem$(r.put_prem)}</td>;
      case "net_prem": return <td key={k} className={`scan-num ${pctCls(r.net_prem)}`}>{prem$(r.net_prem)}</td>;
      case "pc_ratio": return <td key={k} className="scan-num">{r.pc_ratio != null ? r.pc_ratio : "—"}</td>;
      case "ask_call_prem": return <td key={k} className="scan-num">{prem$(r.ask_call_prem)}</td>;
      case "ask_put_prem": return <td key={k} className="scan-num">{prem$(r.ask_put_prem)}</td>;
      case "call_sweeps": return <td key={k} className="scan-num">{numOr(r.call_sweeps)}</td>;
      case "put_sweeps": return <td key={k} className="scan-num">{numOr(r.put_sweeps)}</td>;
      case "flow_alerts": return <td key={k} className="scan-num">{numOr(r.flow_alerts)}</td>;
      case "flow_quality": return <td key={k} className="scan-num">{numOr(r.flow_quality)}</td>;
      case "flow_cc_risk": return <td key={k} className={`scan-num ${r.flow_cc_risk != null && r.flow_cc_risk >= 60 ? "down" : ""}`}>{numOr(r.flow_cc_risk)}</td>;
      case "flow_verdict": return <td key={k} className="wl-txt" title={r.flow_verdict || ""}>{r.flow_verdict || "—"}</td>;
      case "next_earnings": return <td key={k} className="scan-num">{r.next_earnings ? fmtUSDate(r.next_earnings) : "—"}{r.days_to_earnings != null ? <span className="muted"> ({r.days_to_earnings}d)</span> : ""}</td>;
      case "from_open": {
        const v = foVal(r); return <td key={k} className={`scan-num ${pctCls(v)}`} title={r.open != null ? `Open ${fmtUsd(r.open, 2)}` : "Open n/a"}>{pct(v)}</td>;
      }
      case "change": {
        const v = chgVal(r); return <td key={k} className={`scan-num ${pctCls(v)}`}>{pct(v)}</td>;
      }
      case "wtd": case "mtd": case "qtd": case "ytd":
      case "from_ma20": case "from_ma50": case "from_ma200": {
        const v = reb(r, r[k]); return <td key={k} className={`scan-num ${pctCls(v)}`}>{pct(v)}</td>;
      }
      // v5.39 — Debt & rates
      case "debt_risk": return <td key={k} className="wl-txt" title={(r.debt_reasons || []).join(" ")}>
        {r.debt_risk ? <span className={`wl-debt wl-debt-${String(r.debt_risk).toLowerCase()}`}>{r.debt_risk}</span> : "—"}</td>;
      case "debt_total": return <td key={k} className="scan-num">{wlDebt$(r.debt_total, r.debt_ccy)}</td>;
      case "net_debt_ebitda": return <td key={k} className="scan-num">
        {r.net_debt != null && r.net_debt <= 0 ? <span className="up">net cash</span>
          : r.ebitda != null && r.ebitda <= 0 && r.debt_total ? <span className="down">no profit</span>
          : r.net_debt_ebitda != null ? <span className={r.net_debt_ebitda >= 4 ? "down" : ""}>{r.net_debt_ebitda.toFixed(1)}x</span> : "—"}</td>;
      case "debt_to_mcap": return <td key={k} className={`scan-num ${r.debt_to_mcap != null && r.debt_to_mcap >= 0.5 ? "down" : ""}`}>
        {r.debt_to_mcap != null ? `${Math.round(r.debt_to_mcap * 100)}%` : "—"}</td>;
      case "fcf": return <td key={k} className={`scan-num ${r.fcf != null && r.fcf < 0 ? "down" : ""}`}>{wlDebt$(r.fcf, r.debt_ccy)}</td>;
      case "short_pct": return <td key={k} className={`scan-num ${r.short_pct != null && r.short_pct >= 10 ? "down" : ""}`}>
        {r.short_pct != null ? `${r.short_pct.toFixed(1)}%` : "—"}</td>;
      case "short_chg": return <td key={k} className={`scan-num ${r.short_chg != null && r.short_chg >= 10 ? "down" : r.short_chg != null && r.short_chg <= -10 ? "up" : ""}`}>
        {r.short_chg != null ? `${r.short_chg > 0 ? "+" : ""}${Math.round(r.short_chg)}%` : "—"}</td>;
      case "rate_move": return <td key={k} className={`scan-num ${r.rate_move != null && r.rate_move <= -2 ? "down" : ""}`}
        title={r.rate_r != null ? `Over six months; how closely the stock tracked the yield: ${r.rate_r}` : ""}>
        {r.rate_move != null ? `${r.rate_move > 0 ? "+" : ""}${r.rate_move.toFixed(1)}%` : "—"}</td>;
      case "si_trend": {
        if (r.si_chg == null) return <td key={k} className="scan-num">—</td>;
        const up = r.si_chg > 0, run = (r.si_rises || 0) >= 2;
        const tip = `FINRA ${r.si_settlement || ""} report: ${r.si_chg > 0 ? "+" : ""}${r.si_chg}% vs the one before`
          + (run ? `; ${r.si_rises} rising reports in a row, ${r.si_run > 0 ? "+" : ""}${r.si_run}% over them` : "")
          + (r.si_dtc != null ? `; ${r.si_dtc} days to cover` : "");
        return <td key={k} className={`scan-num ${r.si_chg >= 10 || (run && r.si_run >= 15) ? "down" : !up && r.si_chg <= -10 ? "up" : ""}`} title={tip}>
          {run ? <span className="wl-si-run">▲{r.si_rises} {r.si_run > 0 ? "+" : ""}{Math.round(r.si_run)}%</span>
               : `${r.si_chg > 0 ? "+" : ""}${Math.round(r.si_chg)}%`}</td>;
      }
      default: return <td key={k} className="scan-num">—</td>;
    }
  };

  // v5.40: the newest FINRA report's alerts — shorts piling into High or
  // Elevated debt stocks — above the table in the Debt & rates view.
  const [siAlerts, setSiAlerts] = useState(null);
  useEffect(() => {
    if (wlPreset !== "debt" || !apiFetch) return undefined;
    let cancelled = false;
    (async () => {
      try {
        const r = await apiFetch("/api/short_trend");
        const j = await r.json();
        if (!cancelled && j && Array.isArray(j.alerts)) setSiAlerts(j);
      } catch (e) { /* the strip simply stays away */ }
    })();
    return () => { cancelled = true; };
  }, [wlPreset, board && board.status && board.status.last_scan]);

  return (
    <div className="card ab-card">
      <div className="card-head">
        <div>
          <div className="kicker">Watchlist</div>
          <div className="card-title">Tracked stocks — full metrics</div>
        </div>
        <div className="ab-controls">
          <button className="scan-run-btn" onClick={startScan} disabled={scanning}>{scanning ? "Scanning…" : "Scan now"}</button>
        </div>
      </div>
      {/* The scan's own note. On a phone the "Edge = signed flow conviction…"
          sentence alone wrapped to four lines, and it is an explanation of a
          column you have not reached yet — it belongs one tap away, not
          between you and your stocks. Errors are never folded. */}
      <div className={`ab-status${wlIsPhone ? " ab-status-slim" : ""}`}>
        {/* Measured live at 440x956: `toLocaleString()` plus the full hint
            wrapped this to three lines, 55px of a 415px workspace. Same two
            facts, phrased for the width. */}
        {status.last_scan
          ? <span>Last scan {wlIsPhone
              ? new Date(status.last_scan).toLocaleString(undefined,
                  { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })
              : new Date(status.last_scan).toLocaleString()} · {rows.length} stocks</span>
          : <span className="muted">No scan yet — Scan now pulls valuation, momentum, volume, earnings &amp; moving-average metrics for your tracked stocks (a few minutes for large lists).</span>}
        {notScanned > 0 && status.last_scan && !scanning && (
          <span className="wl-newhint" title="These are in your watchlist but not in the last scan — added since the scan, or the data source returned no price. Re-scan to include them.">
            {/* `.wl-rescan-link` is a 38px tap target, so inline in an
                11.5px sentence it makes the whole line box 38px tall and the
                status block 55px. The card head already carries a Scan now
                button two rows up, so on a phone this is the same action
                twice: the count stays, the duplicate button goes. */}
            {" "}· {notScanned} {wlIsPhone ? "unscanned" : "not in last scan"}
            {wlIsPhone ? "" : <> — <button type="button" className="wl-rescan-link" onClick={startScan}>Scan now</button> to include</>}
          </span>
        )}
        {!wlIsPhone && (
          <span className="muted"> · <b>Edge</b> = signed flow conviction (+long / −short), size-normalized; sort it to rank morning buys vs sells · hover a row for the driver breakdown · Auto-refreshes 9 AM &amp; 6 PM ET · cached server-side</span>
        )}
        {status.error && <span className="ab-err"> · {status.error}</span>}
        {err && <span className="ab-err"> · {err}</span>}
      </div>
      {wlIsPhone && (
        <details className="panel-method wl-fold">
          <summary>What the columns mean</summary>
          <div className="panel-method-body">
            <b>Edge</b> = signed flow conviction (+long / −short), size-normalized;
            sort it to rank morning buys against sells. Tap a row for the driver
            breakdown. The board auto-refreshes at 9 AM and 6 PM ET and is cached
            server-side, so it is a stored result until you scan again.
          </div>
        </details>
      )}
      {(() => {
        // Market-wide flow read (one UW call, whole market — not per row).
        const tide = market && market.tide;
        if (!tide) return null;
        const row = Array.isArray(tide) ? tide[tide.length - 1] : tide;
        if (!row) return null;
        const cp = row.net_call_premium ?? row.call_premium ?? null;
        const pp = row.net_put_premium ?? row.put_premium ?? null;
        if (cp == null && pp == null) return null;
        const net = (cp || 0) - (pp || 0);
        const tot = Math.abs(cp || 0) + Math.abs(pp || 0);
        const tilt = tot ? net / tot : 0;   // -1..+1 regime strength
        const regime = net > 0 ? "Bullish" : net < 0 ? "Bearish" : "Neutral";
        const cls = net > 0 ? "up" : net < 0 ? "down" : "muted";
        // Regime gate: don't fight the tape. Strong one-sided tape → favor that side.
        const gate = tilt > 0.15 ? { txt: "Risk-on — favor longs, go easy on shorts", cls: "up" }
          : tilt < -0.15 ? { txt: "Risk-off — favor shorts/cash, go easy on longs", cls: "down" }
          : { txt: "Mixed tape — be selective, trade only the cleanest setups", cls: "muted" };
        // Four facts and a sentence of advice. On a phone that is three
        // wrapped lines about the WHOLE market sitting above the list of your
        // own stocks, so it keeps the reading and folds the arithmetic.
        if (wlIsPhone) {
          return (
            <details className="wl-market wl-market-fold"
                     title="Whole-market options flow (net call − put premium today). One UW call, same for every row.">
              <summary>
                <span className="wl-market-tag">Market flow</span>
                <b className={cls}>{regime}</b>
                <b className={cls}>{window.fmt$M(net)}</b>
              </summary>
              <div className="wl-market-body">
                <span className="muted">net call − put, calls {window.fmt$M(cp)} / puts {window.fmt$M(pp)}</span>
                <span className={`wl-regime ${gate.cls}`}>{gate.txt}</span>
              </div>
            </details>
          );
        }
        return (
          <div className="wl-market" title="Whole-market options flow (net call − put premium today). One UW call, same for every row.">
            <span className="wl-market-tag">Market flow</span>
            <b className={cls}>{regime}</b>
            <span className="muted">net call − put</span>
            <b className={cls}>{window.fmt$M(net)}</b>
            <span className="muted">· calls {window.fmt$M(cp)} / puts {window.fmt$M(pp)}</span>
            <span className={`wl-regime ${gate.cls}`}>· {gate.txt}</span>
          </div>
        );
      })()}
      {scanning && (
        <div className="ab-progress">
          <div className="ab-progress-bar" style={{ width: `${status.total ? (status.scanned / status.total * 100) : 0}%` }}></div>
          <span className="ab-progress-txt">{status.scanned || 0} / {status.total || 0}</span>
        </div>
      )}
      {/* v4.95: on a phone this row was eight controls that wrapped to five
          lines — a hundred and sixty pixels of filter above a list you had not
          reached. The three you reach for every time stay out (which view,
          search, and how many are shown); the other five fold. Nothing is
          removed, and the toggle counts how many are currently narrowing the
          list so a filter can never be on without you knowing. */}
      {rows.length > 0 && (
        <div className={`ab-filters${wlIsPhone ? " ab-filters-phone" : ""}${wlIsPhone && !wlMoreFilters ? " ab-filters-lite" : ""}`}>
          <div className="wl-viewtabs" role="tablist" aria-label="Watchlist view">
            {[["stocks", "Stocks"], ["sectors", "Sectors"], ["industries", "Industries"]].map(([v, lbl]) => (
              <button key={v} type="button" role="tab" aria-selected={view === v}
                      className={view === v ? "active" : ""} onClick={() => setView(v)}
                      title={v === "stocks" ? "Per-stock metrics" : `Premiums aggregated by ${v === "sectors" ? "sector" : "industry"} — see where money flows in and out`}>
                {lbl}
              </button>
            ))}
          </div>
          {view === "stocks" && <input className="sb-select ab-search" placeholder="Symbol / company…" value={q} onChange={e => setQ(e.target.value)} />}
          {wlIsPhone && (
            <button type="button"
                    className={`wl-morefilters${wlNarrowing ? " on" : ""}`}
                    aria-expanded={wlMoreFilters}
                    onClick={() => setWlMoreFilters(v => !v)}
                    title="Sector, industry, tag, market cap, Prime setups, account size and risk per trade.">
              Filters{wlNarrowing ? ` (${wlNarrowing})` : ""} {wlMoreFilters ? "▲" : "▼"}
            </button>
          )}
          <select className="sb-select wl-adv" value={fSector} onChange={e => setFSector(e.target.value)}>
            <option value="all">All sectors</option>{sectors.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
          <select className="sb-select wl-adv" value={fIndustry} onChange={e => {
            const ind = e.target.value;
            setFIndustry(ind);
            // Auto-select the parent sector so the Sector filter reflects the
            // industry you picked (an industry lives in exactly one sector).
            if (ind !== "all") {
              const row = rows.find(r => r.industry === ind && r.sector);
              if (row) setFSector(row.sector);
            }
          }}>
            <option value="all">All industries</option>{industryOpts.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
          {tagOpts.length > 0 && (
            <select className="sb-select wl-adv" value={fTag} onChange={e => setFTag(e.target.value)} title="Filter by your Tag (category from CSV import)">
              <option value="all">All tags</option>{tagOpts.map(t => <option key={t} value={t}>{t}</option>)}
            </select>
          )}
          <select className="sb-select wl-adv" value={fMcap} onChange={e => setFMcap(e.target.value)} title="Filter by market cap (Finviz-style buckets)">
            {MCAP_BUCKETS.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
          </select>
          <button type="button" className={`wl-prime-btn wl-adv${primeOnly ? " on" : ""}`} onClick={() => setPrimeOnly(v => !v)}
                  title="Prime setups: options flow and price-swing agree on direction AND the move is just starting — your highest-conviction, beginning-of-move trades.">
            ★ Prime{primeCount ? ` (${primeCount})` : ""}
          </button>
          <label className="wl-acct-wrap wl-adv" title="Account size — used to size each trade by risk">$<input className="wl-acct" type="number" inputMode="numeric" enterKeyHint="done" min="0" step="1000" value={acct} onChange={e => setAcct(Number(e.target.value) || 0)} /></label>
          <label className="wl-acct-wrap wl-adv" title="Risk per trade (% of account). Position size = this ÷ stop distance.">risk<input className="wl-risk" type="number" inputMode="decimal" enterKeyHint="done" min="0" step="0.1" value={riskPct} onChange={e => setRiskPct(Number(e.target.value) || 0)} />%</label>
          <span className="muted" style={{ fontSize: 12 }}>{view === "stocks" ? `${filtered.length} shown` : `${groups.length} ${view}`}</span>
        </div>
      )}
      {primeCrowd && (
        <div className="wl-crowd" title="Correlated names move together — sizing 4 trades in one sector is really one position's worth of risk.">
          ⚠ Crowding: {primeCrowd.n} of {primeCrowd.total} Prime setups are <b>{primeCrowd.sector}</b> — that's really one bet. Spread risk across sectors or size each smaller.
        </div>
      )}
      {view !== "stocks" ? (
        groups.length > 0 ? (
          <div className="scan-table-wrap wl-scroll" style={{ marginTop: 10 }}>
            <table className="scan-table wl-table">
              <thead><tr>
                {GCOLS.map(c => (
                  <th key={c.k} className={`${c.num ? "scan-th-num" : ""} wl-th${gsort.key === c.k ? " active" : ""}`}
                      onClick={() => setGsortKey(c.k)} title="Click to sort">
                    {c.label}{gsort.key === c.k ? (gsort.dir === "asc" ? " ▲" : " ▼") : ""}
                  </th>
                ))}
              </tr></thead>
              <tbody>
                {groups.map(g => (
                  <tr key={g.name} className="scan-row wl-row" onClick={() => drillGroup(g.name)} title={`Show ${g.name} stocks`}>
                    <td className="wl-co">{g.name}</td>
                    <td className="scan-num">{g.stocks}{g.withFlow < g.stocks ? <span className="muted"> ({g.withFlow})</span> : ""}</td>
                    <td className="scan-num">{fmtMktCap(g.mcap)}</td>
                    <td className="scan-num up">{g.nBull || "—"}</td>
                    <td className="scan-num down">{g.nBear || "—"}</td>
                    <td className="scan-num up">{prem$(g.bull)}</td>
                    <td className="scan-num down">{prem$(g.bear)}</td>
                    <td className={`scan-num ${pctCls(g.net)}`}><b>{prem$(g.net)}</b></td>
                    <td className="scan-num">{g.pc != null ? g.pc : "—"}</td>
                    <td className="scan-num">{prem$(g.askC)}</td>
                    <td className="scan-num">{prem$(g.askP)}</td>
                    <td className="scan-num">{g.cSwp || "—"}</td>
                    <td className="scan-num">{g.pSwp || "—"}</td>
                    <td className="scan-num">{g.alerts || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (!scanning && status.last_scan && <div className="ab-empty">No flow data to aggregate yet — run a scan.</div>)
      ) : filtered.length > 0 ? (
        <React.Fragment>
        {/* Which columns are on screen. Nothing here removes data — every
            preset is a view over the same forty-six columns, "All columns"
            is one click away, and the chooser puts any of them back. */}
        <div className="wl-cols" style={{ marginTop: 10 }}>
          <span className="wl-cols-lbl" title="Named sets of columns for a particular question. Sorting, filtering and your column order are unaffected.">Columns</span>
          {WL_PRESETS.map(p => (
            <button key={p.id} type="button" title={p.tip}
                    className={`wl-preset${wlPreset === p.id ? " on" : ""}`}
                    onClick={() => pickPreset(p.id)}>{p.label}</button>
          ))}
          <button type="button"
                  className={`wl-preset wl-chooser-btn${wlPreset === "custom" ? " on" : ""}`}
                  title="Pick exactly which columns to show. Symbol always stays."
                  onClick={() => setChooserOpen(o => !o)}>
            Choose… <span className="wl-cols-n">{visibleCols.length}/{orderedCols.length}</span>
          </button>
          {wlPreset === "debt" && siAlerts && siAlerts.settlement ? (
            <div className="wl-si-strip" title="FINRA's twice-monthly short-interest report against each stock's Debt risk: short interest up 10% or more in one report, or up three reports in a row by 15% or more, on a High or Elevated debt stock with at least 2% of its float short. A push goes to your phone when a new report brings alerts.">
              <span className="wl-si-h">Shorts piling in · FINRA {drDate(siAlerts.settlement)} report</span>
              {siAlerts.alerts.length
                ? siAlerts.alerts.map(a => (
                    <button key={a.symbol} type="button" className={`wl-si-chip ${a.level === "High" ? "high" : "elev"}`}
                            title={a.text} onClick={() => onSwitchTicker && onSwitchTicker(a.symbol)}>
                      <b>{a.symbol}</b> {a.change_pct > 0 ? "+" : ""}{Math.round(a.change_pct)}%{a.rises >= 2 ? ` ▲${a.rises}` : ""}
                    </button>))
                : <span className="wl-si-none">No High or Elevated debt stock had shorts piling in.</span>}
            </div>
          ) : null}
          {chooserOpen && (
            <div className="wl-chooser" role="dialog" aria-label="Choose columns">
              <div className="wl-chooser-head">
                <span>Showing {visibleCols.length} of {orderedCols.length} columns</span>
                <button type="button" className="wl-chooser-x" aria-label="Close"
                        onClick={() => setChooserOpen(false)}>✕</button>
              </div>
              <div className="wl-chooser-grid">
                {orderedCols.map(c => (
                  <label key={c.k} className={`wl-chooser-item${c.k === "symbol" ? " locked" : ""}`}
                         title={c.k === "symbol"
                           ? "Symbol identifies the row, so it cannot be hidden."
                           : (COL_TIPS[c.k] || c.label)}>
                    <input type="checkbox" checked={c.k === "symbol" || !wlHidden.has(c.k)}
                           disabled={c.k === "symbol"}
                           onChange={() => toggleCol(c.k)} />
                    <span>{c.label}</span>
                  </label>
                ))}
              </div>
            </div>
          )}
        </div>
        {wlIsPhone ? (
          /* A 3,500-pixel-wide table inside a 440-pixel phone is eight
             screens of sideways scrolling to read one row. Same rows, same
             order, same sort — summarised, with EVERY field behind Details.
             Nothing is dropped; the wide table is still there on a desktop
             and through "All columns". */
          <div className="wl-cards" ref={wlScrollRef} onScroll={onWlScroll}>
            {shown.map(r => {
              const open = wlDetail === r.symbol;
              return (
                <div key={r.symbol} className="wl-card">
                  <button type="button" className="wl-card-head"
                          onClick={() => onSwitchTicker && onSwitchTicker(r.symbol)}
                          title={`Open ${r.symbol}`}>
                    <span className="wl-card-sym">
                      {isPrime(r) && <span className="wl-prime-star" title="Prime setup — flow + swing agree, move is early">★ </span>}
                      {r.symbol}
                    </span>
                    <span className="wl-card-co">{r.company || "—"}</span>
                    <span className="wl-card-px">{fmtUsd(liveLast(r), 2)}</span>
                    <span className={`wl-card-chg ${(chgVal(r) || 0) >= 0 ? "up" : "down"}`}>
                      {chgVal(r) == null ? "—" : `${chgVal(r) >= 0 ? "+" : ""}${Number(chgVal(r)).toFixed(2)}%`}
                    </span>
                  </button>
                  <div className="wl-card-meta">
                    <span title={COL_TIPS.edge}>Edge <b>{r.edge != null ? r.edge : "—"}</b></span>
                    <span title={COL_TIPS.setup}>{r.setup || "—"}</span>
                    <span title={COL_TIPS.tag}>{r.tag || "no tag"}</span>
                  </div>
                  <button type="button" className="wl-card-more"
                          aria-expanded={open}
                          title={`Every one of the ${orderedCols.length} columns for ${r.symbol}, including the ones this summary leaves out.`}
                          onClick={() => setWlDetail(open ? null : r.symbol)}>
                    {open ? "Hide details" : `All ${orderedCols.length} fields`}
                  </button>
                  {open && (
                    <table className="scan-table wl-detail-table">
                      <tbody>
                        {orderedCols.map(c => (
                          <tr key={c.k}>
                            <th title={COL_TIPS[c.k] || c.label}>{c.label}</th>
                            {renderCell(c, r)}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
              );
            })}
            {visN < filtered.length && (
              <div className="wl-more" onClick={() => setVisN(n => Math.min(n + WL_CHUNK, filtered.length))}>
                Showing {visN} of {filtered.length} — scroll or tap for more
              </div>
            )}
          </div>
        ) : (
        <div className="scan-table-wrap wl-scroll" style={{ marginTop: 10 }} ref={wlScrollRef} onScroll={onWlScroll}>
          <table className="scan-table wl-table">
            <thead><tr>
              {visibleCols.map(c => (
                <th key={c.k} draggable
                    onDragStart={(e) => { dragColKey.current = c.k; e.dataTransfer.effectAllowed = "move"; }}
                    onDragOver={(e) => { e.preventDefault(); e.dataTransfer.dropEffect = "move"; }}
                    onDrop={(e) => { e.preventDefault(); onColDrop(c.k); }}
                    className={`${c.num ? "scan-th-num" : ""} wl-th${sort.key === c.k ? " active" : ""}${c.k === "symbol" ? " wl-pin" : ""}`}
                    onClick={() => setSortKey(c.k)}
                    title={`${COL_TIPS[c.k] || c.label} · click to sort · drag to reorder`}>
                  {c.label}{sort.key === c.k ? (sort.dir === "asc" ? " ▲" : " ▼") : ""}
                </th>
              ))}
            </tr></thead>
            <tbody>
              {shown.map(r => (
                <tr key={r.symbol} className="scan-row wl-row" onClick={() => onSwitchTicker && onSwitchTicker(r.symbol)}
                    onContextMenu={(e) => { e.preventDefault(); setCtx({ x: e.clientX, y: e.clientY, symbol: r.symbol }); }}
                    title={`Open ${r.symbol} · right-click to remove`}>
                  {visibleCols.map(c => renderCell(c, r))}
                </tr>
              ))}
            </tbody>
          </table>
          {visN < filtered.length && (
            <div className="wl-more" onClick={() => setVisN(n => Math.min(n + WL_CHUNK, filtered.length))}>
              Showing {visN} of {filtered.length} — scroll or click for more
            </div>
          )}
        </div>
        )}
        </React.Fragment>
      ) : (!scanning && status.last_scan && <div className="ab-empty">No stocks match these filters.</div>)}
      {ctx && (
        <div className="wl-ctx" onClick={e => e.stopPropagation()}
             style={{ left: Math.min(ctx.x, (typeof window !== "undefined" ? window.innerWidth : 9999) - 240), top: ctx.y }}>
          <div className="wl-ctx-head">{ctx.symbol}</div>
          <button type="button" onClick={() => { if (onSwitchTicker) onSwitchTicker(ctx.symbol); setCtx(null); }}>Open {ctx.symbol}</button>
          <button type="button" className="wl-ctx-danger" onClick={() => doRemove(ctx.symbol)}>Remove from watchlist</button>
        </div>
      )}
    </div>
  );
}

// ── Options Playbook (v3.66) ───────────────────────────────────────────────
// Best/worst performers × premium richness → the right options structure per
// name. Encodes the whole decision rule in one board: strong + cheap premium
// → BUY CALLS · weak + cheap → BUY PUTS · strong + rich → SELL PUTS · weak +
// rich → SELL CALLS. Pure JOIN of three boards the app already scans (Trend
// gives direction/strength/returns, HV-Rank gives premium rich vs cheap,
// watchlist table gives sector + earnings dates) — reading it never starts a
// worker; "Scan both" is the explicit trigger. HV rank is the documented
// realized-vol PROXY for IV rank; real premiums show on the Trade tab.
const PB_QUADS = [
  { id: "sell_puts", title: "Strong + rich premium → SELL PUTS", tone: "up" },
  { id: "buy_calls", title: "Strong + cheap premium → BUY CALLS", tone: "up" },
  { id: "sell_calls", title: "Weak + rich premium → SELL CALLS", tone: "down" },
  { id: "buy_puts", title: "Weak + cheap premium → BUY PUTS", tone: "down" },
];
const PB_WINDOWS = [["r1w", "1 week"], ["r1m", "1 month"], ["r3m", "3 months"], ["r6m", "6 months"], ["r1y", "~1 year"]];

function PlaybookCard({ apiFetch, onSwitchTicker }) {
  const [board, setBoard] = useState(null);
  const [err, setErr] = useState(null);
  const [win, setWin] = useState(() => { try { return localStorage.getItem("jerry_pb_win_v1") || "r1m"; } catch { return "r1m"; } });
  const [fQuad, setFQuad] = useState("all");
  const [minConv, setMinConv] = useState(0);
  const [fEarn, setFEarn] = useState("all");
  const [q, setQ] = useState("");
  const pollRef = useRef(null);

  const pickWin = (w) => { setWin(w); try { localStorage.setItem("jerry_pb_win_v1", w); } catch {} };
  const load = async () => {
    try { const r = await apiFetch("/api/playbook"); const d = await r.json(); setBoard(d); return d; }
    catch (e) { setErr(String(e)); return null; }
  };
  const isScanning = (d) => {
    const s = (d && d.sources) || {};
    return !!((s.trend && s.trend.scanning) || (s.ivrank && s.ivrank.scanning));
  };
  const watchScan = () => {
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = setInterval(async () => {
      const d = await load();
      if (!d || !isScanning(d)) { clearInterval(pollRef.current); pollRef.current = null; }
    }, 4000);
  };
  useEffect(() => {
    load().then(d => { if (d && isScanning(d)) watchScan(); });
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, []);
  const startScan = async () => {
    setErr(null);
    try { await apiFetch("/api/playbook/scan?force=1"); } catch (e) { setErr(String(e)); return; }
    await load();
    watchScan();
  };

  const rows = (board && board.rows) || [];
  const summary = (board && board.summary) || {};
  const sources = (board && board.sources) || {};
  const missing = (board && board.missing) || [];
  const scanning = isScanning(board);
  const src = (k) => sources[k] || {};
  const prog = useMemo(() => {
    const parts = ["trend", "ivrank"].map(src).filter(s => s.scanning);
    const done = parts.reduce((a, s) => a + (s.scanned || 0), 0);
    const total = parts.reduce((a, s) => a + (s.total || 0), 0);
    return { done, total };
  }, [board]);

  const winLabel = (PB_WINDOWS.find(w => w[0] === win) || ["", "?"])[1];
  const perf = useMemo(() => {
    const withRet = rows.filter(r => r[win] != null);
    const sorted = withRet.slice().sort((a, b) => b[win] - a[win]);
    return { best: sorted.slice(0, 10), worst: sorted.slice(-10).reverse() };
  }, [rows, win]);

  const filtered = useMemo(() => rows.filter(r => {
    if (fQuad !== "all" && r.quadrant !== fQuad) return false;
    if (minConv && r.conviction < minConv) return false;
    if (fEarn === "hide" && r.earnings_soon) return false;
    if (fEarn === "only" && !r.earnings_soon) return false;
    if (q && !String(r.ticker || "").toLowerCase().includes(q.toLowerCase())) return false;
    return true;
  }), [rows, fQuad, minConv, fEarn, q]);
  const [visRows, moreCtl] = useBoundedList(filtered);

  const srcLine = (label, s) => s && s.last_scan
    ? `${label} ${new Date(s.last_scan).toLocaleString()}`
    : `${label} — no scan yet`;
  const Chips = ({ list, showRet }) => (
    <div className="ab-chips">
      {(list || []).length === 0 && <span className="muted" style={{ fontSize: 12 }}>—</span>}
      {(list || []).map((r, i) => (
        <button key={r.ticker + i} className={`ab-chip ab-${r.tone === "bull" ? "bull" : "bear"}`}
                onClick={() => onSwitchTicker(r.ticker)}
                title={`${r.play} · conviction ${Math.round(r.conviction)} — ${(r.reasons || []).join(" · ")}${(r.flags || []).length ? " · ⚠ " + r.flags.join(" · ") : ""}`}>
          {r.ticker} <b>{showRet ? `${r[win] > 0 ? "+" : ""}${r[win]}%` : Math.round(r.conviction)}</b>
        </button>
      ))}
    </div>
  );
  const SummaryBox = ({ title, tone, children }) => (
    <div className={`ab-sumbox ${tone || ""}`}><div className="ab-sumbox-title">{title}</div>{children}</div>
  );
  const fmtRet = (v) => v == null ? <span className="muted">—</span>
    : <span className={v >= 0 ? "cu" : "cd"}>{v > 0 ? "+" : ""}{v.toFixed(1)}%</span>;

  return (
    <div className="card ab-card">
      <div className="card-head">
        <div>
          <div className="kicker">Direction × premium — the whole decision in one board</div>
          <div className="card-title" title="Strong + cheap premium → buy calls · weak + cheap → buy puts · strong + rich → sell puts · weak + rich → sell calls. Joins the Trend scan (direction, strength, returns) with the HV-Rank scan (premium rich vs cheap, realized-vol proxy for IV rank) and the watchlist table (sector, earnings dates).">Options Playbook</div>
        </div>
        <div className="ab-controls">
          <select className="sb-select" value={win} onChange={e => pickWin(e.target.value)}
                  title="Performance window for the best/worst ranking and the Perf column.">
            {PB_WINDOWS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
          <button className="scan-run-btn" onClick={startScan} disabled={scanning}>
            {scanning ? "Scanning…" : "Scan both"}
          </button>
        </div>
      </div>
      <div className="ab-status">
        {rows.length
          ? <span>{srcLine("Trend", src("trend"))} · {srcLine("HV rank", src("ivrank"))} · {rows.length} names in both</span>
          : <span className="muted">Ranks every name by performance AND premium richness, then names the structure: buy calls, buy puts, sell puts or sell calls. Click <b>Scan both</b> to populate (a few minutes for ~600 names).</span>}
        {(src("trend").error || src("ivrank").error) && <span className="ab-err"> · {src("trend").error || src("ivrank").error}</span>}
        {err && <span className="ab-err"> · {err}</span>}
      </div>
      {missing.length > 0 && rows.length === 0 && !scanning && (
        <div className="ab-status muted" style={{ marginTop: -6 }}>{missing.join(" ")}</div>
      )}
      <div className="ab-status muted" style={{ marginTop: -6 }}>
        Premium side = HV rank, the free realized-vol proxy for IV rank — real option IV and live premiums are on the Trade tab per name. Structures are suggestions to research, never orders.
      </div>
      {scanning && (
        <div className="ab-progress">
          <div className="ab-progress-bar" style={{ width: `${prog.total ? (prog.done / prog.total * 100) : 0}%` }}></div>
          <span className="ab-progress-txt">{prog.done} / {prog.total}</span>
        </div>
      )}

      {rows.length > 0 && (
        <div className="ab-summary pb-perf">
          <SummaryBox title={`Best performers · ${winLabel}`} tone="up"><Chips list={perf.best} showRet /></SummaryBox>
          <SummaryBox title={`Worst performers · ${winLabel}`} tone="down"><Chips list={perf.worst} showRet /></SummaryBox>
        </div>
      )}
      {rows.length > 0 && (
        <div className="ab-summary pb-quads">
          {PB_QUADS.map(qd => (
            <SummaryBox key={qd.id} title={qd.title} tone={qd.tone}><Chips list={summary[qd.id]} /></SummaryBox>
          ))}
        </div>
      )}

      {rows.length > 0 && (
        <div className="ab-filters">
          <input className="sb-select ab-search" placeholder="Ticker…" value={q} onChange={e => setQ(e.target.value)} />
          <select className="sb-select" value={fQuad} onChange={e => setFQuad(e.target.value)}>
            <option value="all">All plays</option>
            <option value="buy_calls">Buy calls</option>
            <option value="buy_puts">Buy puts</option>
            <option value="sell_puts">Sell puts</option>
            <option value="sell_calls">Sell calls</option>
          </select>
          <select className="sb-select" value={minConv} onChange={e => setMinConv(+e.target.value)}
                  title="Conviction = 60% trend strength + 40% premium edge (distance of the HV rank from 50). Both inputs show on every row.">
            <option value={0}>Any conviction</option>
            <option value={40}>≥ 40</option>
            <option value={55}>≥ 55 (strong)</option>
            <option value={70}>≥ 70 (top shelf)</option>
          </select>
          <select className="sb-select" value={fEarn} onChange={e => setFEarn(e.target.value)}
                  title="Earnings inside 9 days mean event-inflated premium and a post-report vol crush — a different trade.">
            <option value="all">Earnings: any</option>
            <option value="hide">Hide earnings ≤9d</option>
            <option value="only">Only earnings ≤9d</option>
          </select>
          <span className="muted" style={{ fontSize: 12 }}>{filtered.length} of {rows.length}</span>
        </div>
      )}

      {filtered.length > 0 && (
        <div className="pb-wrap">
          <table className="pb-table">
            <thead><tr>
              <th title="The stock symbol. Click any row to open it on the Trade tab, where the real chain, IV and premiums live.">Ticker</th><th title="Most recent price for the stock.">Last</th>
              <th title={`Return over the selected window (${winLabel}).`}>Perf {winLabel}</th>
              <th title="Trend strength 0-100 from the Trend scan (MA stack, 52wk levels, RSI, streaks) with direction.">Trend</th>
              <th title="Relative Strength Index (14-day), 0-100. Above 70 is overbought — chase risk on fresh longs; below 30 is oversold — bounce risk on fresh shorts.">RSI</th>
              <th title="Where current realized vol sits in its own 1-year range (0-100). ≥50 → selling structures, <50 → buying structures.">HV rank</th>
              <th title="The options structure this name's direction-plus-premium combination points to: buy calls, buy puts, sell puts or sell call spreads.">Play</th>
              <th title="60% trend strength + 40% premium edge — transparent blend of the two columns to its left.">Conv</th>
              <th title="Context flags that change the trade: earnings within 9 days, expanding or contracting volatility, 52-week extremes, and overbought/oversold readings.">Notes</th>
            </tr></thead>
            <tbody>
              {visRows.map(r => (
                <tr key={r.ticker} className="pb-row" onClick={() => onSwitchTicker(r.ticker)}
                    title={`Open ${r.ticker} on the Trade tab — real chain, IV and premiums live there.\n${(r.reasons || []).join("\n")}`}>
                  <td className="pb-tk" data-label="">{r.ticker}{r.sector ? <span className="pb-sec">{r.sector}</span> : null}</td>
                  <td className="num" data-label="Last">{fmt$(r.last, r.last >= 1000 ? 0 : 2)}</td>
                  <td className="num" data-label={`Perf ${winLabel}`}>{fmtRet(r[win])}</td>
                  <td className="num" data-label="Trend">
                    <span className={r.direction === "up" ? "cu" : "cd"}>{r.direction === "up" ? "▲" : "▼"} {Math.round(r.trend_score || 0)}</span>
                  </td>
                  <td className="num" data-label="RSI">{r.rsi != null ? Math.round(r.rsi) : "—"}</td>
                  <td className="num" data-label="HV rank">{Math.round(r.hv_rank)} <span className={`pb-reg pb-reg-${r.premium_regime}`}>{r.premium_regime}</span></td>
                  <td className="pb-playcell" data-label="Play"><span className={`pb-play ${r.tone}`} title={`${r.structure}${r.alt ? ` — alt: ${r.alt}` : ""}`}>{r.play}</span></td>
                  <td className="num pb-conv" data-label="Conv">{Math.round(r.conviction)}</td>
                  <td className="pb-notes" data-label="Notes">
                    {r.earnings_soon && <span className="pb-flag warn" title={(r.flags || []).find(f => f.indexOf("earnings") === 0) || "earnings soon"}>E-{r.days_to_earnings}d</span>}
                    {r.expanding && <span className="pb-flag" title="Realized vol expanding vs a month ago">vol↑</span>}
                    {r.contracting && <span className="pb-flag" title="Realized vol contracting vs a month ago">vol↓</span>}
                    {r.new_high && <span className="pb-flag" title="At/near a 52-week high">52wH</span>}
                    {r.new_low && <span className="pb-flag" title="At/near a 52-week low">52wL</span>}
                    {(r.overbought || r.oversold) && <span className="pb-flag warn" title={r.overbought ? "RSI overbought" : "RSI oversold"}>{r.overbought ? "OB" : "OS"}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {moreCtl}
        </div>
      )}
      {rows.length > 0 && filtered.length === 0 && (
        <div className="research-empty">Nothing matches these filters — loosen conviction/earnings or clear the search.</div>
      )}
    </div>
  );
}

// Shared "Scan all" widget (v3.98): one button that drives the server-side
// sequential orchestrator (/api/scan_all). The server runs the board
// scanners ONE AT A TIME and skips any board whose last scan is still
// fresh — fewer provider calls than clicking each button, never a burst.
function ScanAllButton({ apiFetch, label = "Scan all" }) {
  const [st, setSt] = useState(null);
  const pollRef = useRef(null);
  const poll = async () => {
    try {
      const r = await apiFetch("/api/scan_all/status", { noCache: true });
      const d = await r.json();
      setSt(d);
      if (!d.running && pollRef.current) { clearInterval(pollRef.current); pollRef.current = null; }
      return d;
    } catch (e) { return null; }
  };
  useEffect(() => {
    poll().then(d => { if (d && d.running && !pollRef.current) pollRef.current = setInterval(poll, 4000); });
    return () => pollRef.current && clearInterval(pollRef.current);
  }, []);
  const start = async () => {
    try { await apiFetch("/api/scan_all", { noCache: true }); } catch (e) { return; }
    await poll();
    if (!pollRef.current) pollRef.current = setInterval(poll, 4000);
  };
  const running = !!(st && st.running);
  const q = (st && st.queue) || [];
  const cur = q.find(x => x.state === "running");
  const doneN = q.filter(x => x.state === "done" || x.state === "skipped").length;
  return (
    <span className="scanall">
      <button className="scan-run-btn" onClick={start} disabled={running}
              title="Runs every board scanner in sequence — one at a time so provider limits are never burst — and SKIPS any board scanned recently (movers 10 min, price scans 6 h, analyst sweep 20 h). Cheaper than clicking each button.">
        {running ? (cur ? `Scanning ${cur.label}… ${doneN}/${q.length}` : `Scanning… ${doneN}/${q.length}`) : label}
      </button>
      {st && !running && q.length > 0 && st.finished_at && (
        <span className="scanall-note" title={q.map(x => `${x.label}: ${x.state}${x.note ? ` (${x.note})` : ""}`).join(" · ")}>
          last run: {q.filter(x => x.state === "done").length} scanned · {q.filter(x => x.state === "skipped").length} still fresh
        </span>
      )}
    </span>
  );
}

function ScreenersHub({ apiFetch, onSwitchTicker }) {
  const KEY = "jerry_screener_sub_v1";
  const [sub, setSub] = useState(() => {
    try { return localStorage.getItem(KEY) || "playbook"; } catch { return "playbook"; }
  });
  const pick = (id) => { setSub(id); try { localStorage.setItem(KEY, id); } catch {} };
  const SUBS = [
    { id: "playbook", label: "Playbook" },
    { id: "analyst", label: "Analyst calls" },
    { id: "movers", label: "Movers" },
    { id: "trend", label: "Trend" },
    { id: "ivrank", label: "HV Rank" },
  ];
  return (
    <div>
      <div className="screener-subnav" role="tablist" aria-label="Discovery screeners">
        {SUBS.map(s => (
          <button key={s.id} type="button" role="tab" aria-selected={sub === s.id}
                  className={sub === s.id ? "active" : ""} onClick={() => pick(s.id)}>
            {s.label}
          </button>
        ))}
        <ScanAllButton apiFetch={apiFetch} />
      </div>
      {sub === "playbook" && <PlaybookCard apiFetch={apiFetch} onSwitchTicker={onSwitchTicker} />}
      {sub === "analyst" && <AnalystBoardCard apiFetch={apiFetch} onSwitchTicker={onSwitchTicker} />}
      {sub === "movers" && <MoversCard apiFetch={apiFetch} onSwitchTicker={onSwitchTicker} />}
      {sub === "trend" && <TrendCard apiFetch={apiFetch} onSwitchTicker={onSwitchTicker} />}
      {sub === "ivrank" && <IVRankCard apiFetch={apiFetch} onSwitchTicker={onSwitchTicker} />}
    </div>
  );
}
Object.assign(window, { ScanAllButton });

// ── Weekly range location scan (v3.55) ─────────────────────────────────────
// The Weekly Option Selling Setup panel's range math, run across the whole
// watchlist: which names sit near their N-week worst low (sell puts) or best
// high (sell calls) RIGHT NOW — instead of clicking one ticker at a time.
// Location measures only, from price history; premiums/greeks stay on the
// per-ticker panel.
function RangeEdgeScanCard({ apiFetch, onSwitchTicker, onOpenAnalyze }) {
  const [board, setBoard] = useState(null);
  const [err, setErr] = useState(null);
  const [weeks, setWeeks] = useState(16);
  const [fSide, setFSide] = useState("all");
  const [minEdge, setMinEdge] = useState(60);
  const [q, setQ] = useState("");
  const [showAll, setShowAll] = useState(false);
  const pollRef = useRef(null);
  const SHOW_CAP = 150;   // rows painted before "Show all" (1200+ names otherwise)

  const load = async () => {
    try { const r = await apiFetch("/api/range_scan"); const d = await r.json(); setBoard(d); return d; }
    catch (e) { setErr(String(e)); return null; }
  };
  const watchScan = () => {
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = setInterval(async () => {
      const d = await load();
      if (!d || !d.status || !d.status.scanning) { clearInterval(pollRef.current); pollRef.current = null; }
    }, 4000);
  };
  useEffect(() => {
    load().then(d => { if (d && d.status && d.status.scanning) watchScan(); });
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, []);
  const startScan = async () => {
    setErr(null);
    try { await apiFetch(`/api/range_scan/scan?force=1&weeks=${weeks}`); } catch (e) { setErr(String(e)); return; }
    await load();
    watchScan();
  };

  const status = (board && board.status) || {};
  const rows = (board && board.rows) || [];
  const summary = (board && board.summary) || {};
  const scanning = !!status.scanning;
  const open = (sym) => { if (onOpenAnalyze) onOpenAnalyze(sym); else if (onSwitchTicker) onSwitchTicker(sym); };

  const filtered = useMemo(() => rows.filter(r => {
    if (fSide === "lows" && r.side !== "put") return false;
    if (fSide === "highs" && r.side !== "call") return false;
    if ((r.edge || 0) < minEdge) return false;
    if (q && !String(r.ticker || "").toLowerCase().includes(q.toLowerCase())) return false;
    return true;
  }), [rows, fSide, minEdge, q]);

  const Chips = ({ rows, tone }) => (
    <div className="ab-chips">
      {(rows || []).length === 0 && <span className="muted" style={{ fontSize: 12 }}>—</span>}
      {(rows || []).map((r, i) => (
        <button key={r.ticker + i} className={`ab-chip ab-${tone}`} onClick={() => open(r.ticker)}
                title={`${r.ticker} — this week ${r.curr_return >= 0 ? "+" : ""}${r.curr_return}% · position ${r.pos}% of the ${r.weeks_used}w range · worst low ${r.worst_low}% / best high +${r.best_high}%`}>
          {r.ticker} <b>{Math.round(r.side === "put" ? r.bottom_prox : r.top_prox)}</b>
        </button>
      ))}
    </div>
  );
  const SummaryBox = ({ title, tone, children }) => (
    <div className={`ab-sumbox ${tone || ""}`}><div className="ab-sumbox-title">{title}</div>{children}</div>
  );

  return (
    <div className="card ab-card" style={{ marginBottom: "var(--row-gap)" }}>
      <div className="card-head">
        <div>
          <div className="kicker">Premium selling · your watchlist</div>
          <div className="card-title">Weekly range location scan</div>
        </div>
        <div className="ab-controls">
          <select className="sb-select" value={weeks} onChange={e => setWeeks(Number(e.target.value))}
                  title="Lookback: how many completed weeks define each name's worst low / best high.">
            {[8, 12, 16, 26, 52].map(w => <option key={w} value={w}>{w} weeks</option>)}
          </select>
          <button className="scan-run-btn" onClick={startScan} disabled={scanning}>
            {scanning ? "Scanning…" : "Scan now"}
          </button>
        </div>
      </div>
      <div className="ab-status">
        {status.last_scan
          ? <span>Last scan {new Date(status.last_scan).toLocaleString()} · {status.weeks}w lookback · {status.baseline} baseline · {rows.length} names</span>
          : <span className="muted">No scan yet — positions every watchlist name inside its own {weeks}-week range. Near the worst low → sell puts; near the best high → sell calls. Same math as the selling-setup panel.</span>}
        {status.error && <span className="ab-err"> · {status.error}</span>}
        {err && <span className="ab-err"> · {err}</span>}
      </div>
      <div className="ab-status muted" style={{ marginTop: -6 }}>
        Bottom/top proximity is a LOCATION measure from price history — not the probability an option expires worthless. Premiums and greeks live on the Analyze panel per name.
      </div>
      {scanning && (
        <div className="ab-progress">
          <div className="ab-progress-bar" style={{ width: `${status.total ? (status.scanned / status.total * 100) : 0}%` }}></div>
          <span className="ab-progress-txt">{status.scanned || 0} / {status.total || 0}</span>
        </div>
      )}

      {rows.length > 0 && (
        <div className="ab-summary">
          <SummaryBox title="Near range LOWS — sell puts" tone="up"><Chips rows={summary.near_lows} tone="bull" /></SummaryBox>
          <SummaryBox title="Near range HIGHS — sell calls" tone="down"><Chips rows={summary.near_highs} tone="bear" /></SummaryBox>
          <SummaryBox title="Late-week lows — your edge" tone="warn"><Chips rows={summary.late_week_lows} tone="bull" /></SummaryBox>
        </div>
      )}

      {rows.length > 0 && (
        <div className="ab-filters">
          <input className="sb-select ab-search" placeholder="Ticker…" value={q} onChange={e => setQ(e.target.value)} />
          <select className="sb-select" value={fSide} onChange={e => setFSide(e.target.value)}>
            <option value="all">Both sides</option>
            <option value="lows">Near lows (puts)</option>
            <option value="highs">Near highs (calls)</option>
          </select>
          <select className="sb-select" value={minEdge} onChange={e => setMinEdge(Number(e.target.value))}
                  title="Only show names at least this close to one of their range extremes (100 = sitting on the extreme).">
            {[0, 50, 60, 70, 80, 90].map(v => <option key={v} value={v}>edge ≥ {v}%</option>)}
          </select>
          <span className="muted" style={{ fontSize: 12 }}>{filtered.length} of {rows.length}</span>
        </div>
      )}

      {filtered.length > 0 && (
        <div className="rgs-wrap">
          <table className="rgs-table">
            <thead><tr>
              <th title="The stock symbol. Click a row to open it on the Analyze tab.">Ticker</th><th title="Most recent price.">Last</th><th title="This week's return so far, measured from the week's baseline.">This wk</th>
              <th title="This week's position inside the lookback range: worst weekly low on the left, best weekly high on the right.">Range location</th>
              <th title="How close to the LOW side of the range (100 = at the worst low). Location only — not P(OTM).">Bot&nbsp;prox</th>
              <th title="Worst weekly low of the lookback, and the price it maps to off this week's baseline.">Worst low</th>
              <th title="Best weekly high of the lookback, and the price it maps to.">Best high</th>
              <th title="% of lookback weeks whose weekly LOW had already printed by today's weekday. High + near the low = little room usually left below.">LOW in by</th>
              <th title="Which premium-selling side the location favours: near the range low means sell puts, near the range high means sell calls.">Side</th>
            </tr></thead>
            <tbody>
              {(showAll ? filtered : filtered.slice(0, SHOW_CAP)).map(r => (
                <tr key={r.ticker} className="rgs-row" onClick={() => open(r.ticker)}
                    title={`Open ${r.ticker} on the Analyze tab — the selling-setup panel shows live premiums, greeks and breach rates.`}>
                  <td className="rgs-tk" data-label="">{r.ticker}{r.outside && <span className="rgs-out">{r.outside === "below" ? "▼ out" : "▲ out"}</span>}</td>
                  <td className="num" data-label="Last">{fmt$(r.last, r.last >= 1000 ? 0 : 2)}</td>
                  <td className={`num ${r.curr_return >= 0 ? "cu" : "cd"}`} data-label="This wk">{r.curr_return >= 0 ? "+" : ""}{r.curr_return.toFixed(1)}%</td>
                  <td className="rgs-barcell" data-label=""><div className="rgs-bar"><i style={{ left: `${r.pos}%` }}></i></div></td>
                  <td className="num rgs-big" data-label="Bot prox">{r.bottom_prox.toFixed(0)}%</td>
                  <td className="num cd" data-label="Worst low">{r.worst_low.toFixed(1)}% <span className="rgs-px">{fmt$(r.p_low, r.p_low >= 1000 ? 0 : 2)}</span></td>
                  <td className="num cu" data-label="Best high">+{r.best_high.toFixed(1)}% <span className="rgs-px">{fmt$(r.p_high, r.p_high >= 1000 ? 0 : 2)}</span></td>
                  <td className="num" data-label="LOW in by">{Math.round(r.lows_in_by)}%</td>
                  <td className="rgs-sidecell" data-label="Side"><span className={`rgs-side ${r.side}`}>{r.side === "put" ? "SELL PUT" : "SELL CALL"}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
          {!showAll && filtered.length > SHOW_CAP && (
            <button type="button" className="rgs-more" onClick={() => setShowAll(true)}>
              Show all {filtered.length} (top {SHOW_CAP} shown)
            </button>
          )}
        </div>
      )}
      {rows.length > 0 && filtered.length === 0 && (
        <div className="research-empty">Nothing at edge ≥ {minEdge}% right now — loosen the filter or rescan.</div>
      )}
    </div>
  );
}

function IVRankCard({ apiFetch, onSwitchTicker }) {
  const [board, setBoard] = useState(null);
  const [err, setErr] = useState(null);
  const [fReg, setFReg] = useState("all");
  const [fVolTrend, setFVolTrend] = useState("all");
  const [q, setQ] = useState("");
  const pollRef = useRef(null);

  const load = async () => {
    try { const r = await apiFetch("/api/ivrank"); const d = await r.json(); setBoard(d); return d; }
    catch (e) { setErr(String(e)); return null; }
  };
  // v3.98: if a scan is already in flight (e.g. the Scan-all button started
  // it), resume polling so this board fills in live instead of sitting stale.
  useEffect(() => {
    load().then(d => {
      if (d && d.status && d.status.scanning && !pollRef.current) {
        pollRef.current = setInterval(async () => {
          const dd = await load();
          if (!dd || !dd.status || !dd.status.scanning) { clearInterval(pollRef.current); pollRef.current = null; }
        }, 4000);
      }
    });
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, []);
  const startScan = async () => {
    setErr(null);
    try { await apiFetch("/api/ivrank/scan?force=1"); } catch (e) { setErr(String(e)); return; }
    await load();
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = setInterval(async () => {
      const d = await load();
      if (!d || !d.status || !d.status.scanning) { clearInterval(pollRef.current); pollRef.current = null; }
    }, 4000);
  };

  const status = (board && board.status) || {};
  const rows = (board && board.rows) || [];
  const summary = (board && board.summary) || {};
  const scanning = !!status.scanning;

  const filtered = useMemo(() => rows.filter(r => {
    if (fReg !== "all" && r.regime !== fReg) return false;
    if (fVolTrend === "expanding" && !r.expanding) return false;
    if (fVolTrend === "contracting" && !r.contracting) return false;
    if (q && !String(r.ticker || "").toLowerCase().includes(q.toLowerCase())) return false;
    return true;
  }), [rows, fReg, fVolTrend, q]);
  const [visRows2, moreCtl2] = useBoundedList(filtered);

  const regimeTone = (rg) => rg === "rich" ? "bull" : rg === "cheap" ? "bear" : "neutral";
  const Chips = ({ rows }) => (
    <div className="ab-chips">
      {(rows || []).length === 0 && <span className="muted" style={{ fontSize: 12 }}>—</span>}
      {(rows || []).map((r, i) => (
        <button key={r.ticker + i} className={`ab-chip ab-${regimeTone(r.regime)}`}
                onClick={() => onSwitchTicker(r.ticker)} title={(r.reasons || []).join(" · ")}>
          {r.ticker} <b>{Math.round(r.rank)}</b>
        </button>
      ))}
    </div>
  );
  const SummaryBox = ({ title, tone, children }) => (
    <div className={`ab-sumbox ${tone || ""}`}><div className="ab-sumbox-title">{title}</div>{children}</div>
  );

  return (
    <div className="card ab-card">
      <div className="card-head">
        <div>
          <div className="kicker">Premium selling</div>
          <div className="card-title" title="Realized (historical) volatility rank — a free PROXY for IV rank. No free source provides a year of option-IV history for ~600 names, so this ranks each stock's current 20-day realized vol inside its own 1-year range. True option IV shows per-name on the Trade tab.">HV Rank <span className="muted" style={{ fontWeight: 400, fontSize: "0.72em" }}>(IV rank proxy)</span></div>
        </div>
        <div className="ab-controls">
          <button className="scan-run-btn" onClick={startScan} disabled={scanning}>
            {scanning ? "Scanning…" : "Scan now"}
          </button>
        </div>
      </div>
      <div className="ab-status">
        {status.last_scan
          ? <span>Last scan {new Date(status.last_scan).toLocaleString()} · {status.universe_size || 0} names · {rows.length} ranked</span>
          : <span className="muted">No scan yet — ranks ~600 names by where their volatility sits in its 1-year range (rich = good for selling premium).</span>}
        {status.error && <span className="ab-err"> · {status.error}</span>}
        {err && <span className="ab-err"> · {err}</span>}
      </div>
      <div className="ab-status muted" style={{ marginTop: -6 }}>
        Free realized-vol proxy for IV rank — exact option IV shows on the Trade tab per name.
      </div>
      {scanning && (
        <div className="ab-progress">
          <div className="ab-progress-bar" style={{ width: `${status.total ? (status.scanned / status.total * 100) : 0}%` }}></div>
          <span className="ab-progress-txt">{status.scanned || 0} / {status.total || 0}</span>
        </div>
      )}

      {rows.length > 0 && (
        <div className="ab-summary">
          <SummaryBox title="Richest premium (sell)" tone="up"><Chips rows={summary.richest} /></SummaryBox>
          <SummaryBox title="Cheapest vol (buy)" tone="down"><Chips rows={summary.cheapest} /></SummaryBox>
          <SummaryBox title="Vol expanding" tone="warn"><Chips rows={summary.expanding} /></SummaryBox>
          <SummaryBox title="Vol contracting"><Chips rows={summary.contracting} /></SummaryBox>
        </div>
      )}

      {rows.length > 0 && (
        <div className="ab-filters">
          <input className="sb-select ab-search" placeholder="Ticker…" value={q} onChange={e => setQ(e.target.value)} />
          <select className="sb-select" value={fReg} onChange={e => setFReg(e.target.value)}>
            <option value="all">Any regime</option>
            <option value="rich">Rich (rank ≥70)</option>
            <option value="elevated">Elevated</option>
            <option value="normal">Normal</option>
            <option value="cheap">Cheap (rank &lt;30)</option>
          </select>
          <select className="sb-select" value={fVolTrend} onChange={e => setFVolTrend(e.target.value)}>
            <option value="all">Any vol trend</option>
            <option value="expanding">Vol expanding</option>
            <option value="contracting">Vol contracting</option>
          </select>
        </div>
      )}

      <div className="ab-board">
        {rows.length === 0 && !scanning && (
          <div className="ab-empty">No vol data yet. Run a scan to rank the universe by volatility.</div>
        )}
        {visRows2.map((r, i) => (
          <div key={r.ticker + i} className="ab-row" onClick={() => onSwitchTicker(r.ticker)} title="Open this ticker on the Trade tab">
            <div className={`ab-scorebadge imp-${r.importance}`}>{Math.round(r.rank)}</div>
            <div className="ab-rowmain">
              <div className="ab-rowtop">
                <span className="ab-tk">{r.ticker}</span>
                <span className={`ab-pill ab-${regimeTone(r.regime)}`}>{r.regime}</span>
                {r.expanding && <span className="ab-pill ab-warn">vol ↑</span>}
                {r.contracting && <span className="ab-pill ab-multi">vol ↓</span>}
                <span className="ab-sector">{fmtUsd(r.last)}</span>
              </div>
              <div className="ab-rowsub">
                <span>HV <b>{r.hv}%</b></span>
                <span>1y range <b>{r.hv_low}–{r.hv_high}%</b></span>
                <span title={`Where current realized vol sits in its 1-year min–max range${r.rank_n ? ` (${r.rank_n} daily readings)` : ""}. HV-based proxy for IV rank.`}>HV rank <b>{Math.round(r.rank)}</b></span>
                <span>Pctile <b>{Math.round(r.percentile)}</b>{r.rank_n ? <span className="muted"> · n={r.rank_n}</span> : null}</span>
              </div>
              {r.reasons && r.reasons.length > 0 && <div className="ab-reasons">{r.reasons.join(" · ")}</div>}
            </div>
          </div>
        ))}
        {moreCtl2}
      </div>
    </div>
  );
}

function TrendCard({ apiFetch, onSwitchTicker }) {
  const [board, setBoard] = useState(null);
  const [err, setErr] = useState(null);
  const [fDir, setFDir] = useState("all");
  const [fRsi, setFRsi] = useState("all");   // overbought / oversold
  const [fExt, setFExt] = useState("all");   // new_high / new_low
  const [minStr, setMinStr] = useState(0);
  const [q, setQ] = useState("");
  const pollRef = useRef(null);

  const load = async () => {
    try { const r = await apiFetch("/api/trend"); const d = await r.json(); setBoard(d); return d; }
    catch (e) { setErr(String(e)); return null; }
  };
  // v3.98: if a scan is already in flight (e.g. the Scan-all button started
  // it), resume polling so this board fills in live instead of sitting stale.
  useEffect(() => {
    load().then(d => {
      if (d && d.status && d.status.scanning && !pollRef.current) {
        pollRef.current = setInterval(async () => {
          const dd = await load();
          if (!dd || !dd.status || !dd.status.scanning) { clearInterval(pollRef.current); pollRef.current = null; }
        }, 4000);
      }
    });
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, []);
  const startScan = async () => {
    setErr(null);
    try { await apiFetch("/api/trend/scan?force=1"); } catch (e) { setErr(String(e)); return; }
    await load();
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = setInterval(async () => {
      const d = await load();
      if (!d || !d.status || !d.status.scanning) { clearInterval(pollRef.current); pollRef.current = null; }
    }, 4000);
  };

  const status = (board && board.status) || {};
  const rows = (board && board.rows) || [];
  const summary = (board && board.summary) || {};
  const scanning = !!status.scanning;

  const filtered = useMemo(() => rows.filter(r => {
    if (fDir !== "all" && r.direction !== fDir) return false;
    if (fRsi === "overbought" && !r.overbought) return false;
    if (fRsi === "oversold" && !r.oversold) return false;
    if (fExt === "new_high" && !r.new_high) return false;
    if (fExt === "new_low" && !r.new_low) return false;
    if (minStr && r.score < minStr) return false;
    if (q && !String(r.ticker || "").toLowerCase().includes(q.toLowerCase())) return false;
    return true;
  }), [rows, fDir, fRsi, fExt, minStr, q]);
  const [visRows3, moreCtl3] = useBoundedList(filtered);

  const Chips = ({ rows }) => (
    <div className="ab-chips">
      {(rows || []).length === 0 && <span className="muted" style={{ fontSize: 12 }}>—</span>}
      {(rows || []).map((r, i) => (
        <button key={r.ticker + i} className={`ab-chip ab-${r.direction === "up" ? "bull" : "bear"}`}
                onClick={() => onSwitchTicker(r.ticker)} title={(r.reasons || []).join(" · ")}>
          {r.ticker} <b>{Math.round(r.score)}</b>
        </button>
      ))}
    </div>
  );
  const SummaryBox = ({ title, tone, children }) => (
    <div className={`ab-sumbox ${tone || ""}`}><div className="ab-sumbox-title">{title}</div>{children}</div>
  );

  return (
    <div className="card ab-card">
      <div className="card-head">
        <div>
          <div className="kicker">Trend &amp; momentum</div>
          <div className="card-title">What's still trending</div>
        </div>
        <div className="ab-controls">
          <button className="scan-run-btn" onClick={startScan} disabled={scanning}>
            {scanning ? "Scanning…" : "Scan now"}
          </button>
        </div>
      </div>
      <div className="ab-status">
        {status.last_scan
          ? <span>Last scan {new Date(status.last_scan).toLocaleString()} · {status.universe_size || 0} names · {rows.length} ranked</span>
          : <span className="muted">No scan yet — click <b>Scan now</b> (pulls ~1y of daily data for ~600 names; takes a few minutes).</span>}
        {status.error && <span className="ab-err"> · {status.error}</span>}
        {err && <span className="ab-err"> · {err}</span>}
      </div>
      {scanning && (
        <div className="ab-progress">
          <div className="ab-progress-bar" style={{ width: `${status.total ? (status.scanned / status.total * 100) : 0}%` }}></div>
          <span className="ab-progress-txt">{status.scanned || 0} / {status.total || 0}</span>
        </div>
      )}

      {rows.length > 0 && (
        <div className="ab-summary">
          <SummaryBox title="Strongest uptrends" tone="up"><Chips rows={summary.strongest_up} /></SummaryBox>
          <SummaryBox title="Strongest downtrends" tone="down"><Chips rows={summary.strongest_down} /></SummaryBox>
          <SummaryBox title="New 52wk highs" tone="up"><Chips rows={summary.new_highs} /></SummaryBox>
          <SummaryBox title="New 52wk lows" tone="down"><Chips rows={summary.new_lows} /></SummaryBox>
          <SummaryBox title="Overbought (RSI≥70)" tone="warn"><Chips rows={summary.overbought} /></SummaryBox>
          <SummaryBox title="Oversold (RSI≤30)" tone="warn"><Chips rows={summary.oversold} /></SummaryBox>
        </div>
      )}

      {rows.length > 0 && (
        <div className="ab-filters">
          <input className="sb-select ab-search" placeholder="Ticker…" value={q} onChange={e => setQ(e.target.value)} />
          <select className="sb-select" value={fDir} onChange={e => setFDir(e.target.value)}>
            <option value="all">Up &amp; down</option>
            <option value="up">Uptrends</option>
            <option value="down">Downtrends</option>
          </select>
          <select className="sb-select" value={fRsi} onChange={e => setFRsi(e.target.value)}>
            <option value="all">Any RSI</option>
            <option value="overbought">Overbought</option>
            <option value="oversold">Oversold</option>
          </select>
          <select className="sb-select" value={fExt} onChange={e => setFExt(e.target.value)}>
            <option value="all">Any level</option>
            <option value="new_high">Near 52wk high</option>
            <option value="new_low">Near 52wk low</option>
          </select>
          <select className="sb-select" value={minStr} onChange={e => setMinStr(+e.target.value)}>
            <option value={0}>Any strength</option>
            <option value={40}>≥ 40</option>
            <option value={55}>≥ 55 (strong)</option>
          </select>
        </div>
      )}

      <div className="ab-board">
        {rows.length === 0 && !scanning && (
          <div className="ab-empty">No trend data yet. Run a scan to rank the universe by trend strength.</div>
        )}
        {visRows3.map((r, i) => (
          <div key={r.ticker + i} className="ab-row" onClick={() => onSwitchTicker(r.ticker)} title="Open this ticker on the Trade tab">
            <div className={`ab-scorebadge imp-${r.importance}`}>{Math.round(r.score)}</div>
            <div className="ab-rowmain">
              <div className="ab-rowtop">
                <span className="ab-tk">{r.ticker}</span>
                <span className={`ab-pill ab-${r.direction === "up" ? "bull" : "bear"}`}>{r.direction === "up" ? "Uptrend" : "Downtrend"}</span>
                {r.new_high && <span className="ab-pill ab-multi">52wk high</span>}
                {r.new_low && <span className="ab-pill ab-warn">52wk low</span>}
                {r.overbought && <span className="ab-pill ab-warn">overbought</span>}
                {r.oversold && <span className="ab-pill ab-multi">oversold</span>}
                <span className="ab-sector">{fmtUsd(r.last)}</span>
              </div>
              <div className="ab-rowsub">
                {r.rsi != null && <span>RSI <b>{r.rsi}</b></span>}
                {r.from_high != null && <span>From 52wk hi <b>{r.from_high}%</b></span>}
                {r.streak ? <span>Streak <b>{r.streak > 0 ? `+${r.streak}` : r.streak}d</b></span> : null}
                <span>200-DMA <b>{r.above_ma200 ? "above" : "below"}</b></span>
              </div>
              {r.reasons && r.reasons.length > 0 && <div className="ab-reasons">{r.reasons.join(" · ")}</div>}
            </div>
          </div>
        ))}
        {moreCtl3}
      </div>
    </div>
  );
}

function MoversCard({ apiFetch, onSwitchTicker }) {
  const [board, setBoard] = useState(null);
  const [err, setErr] = useState(null);
  const [fDir, setFDir] = useState("all");
  const [fCap, setFCap] = useState("all");
  const [minGap, setMinGap] = useState(0);
  const [fCat, setFCat] = useState(false);
  const [q, setQ] = useState("");
  const pollRef = useRef(null);

  const load = async () => {
    try { const r = await apiFetch("/api/movers"); const d = await r.json(); setBoard(d); return d; }
    catch (e) { setErr(String(e)); return null; }
  };
  // v3.98: if a scan is already in flight (e.g. the Scan-all button started
  // it), resume polling so this board fills in live instead of sitting stale.
  useEffect(() => {
    load().then(d => {
      if (d && d.status && d.status.scanning && !pollRef.current) {
        pollRef.current = setInterval(async () => {
          const dd = await load();
          if (!dd || !dd.status || !dd.status.scanning) { clearInterval(pollRef.current); pollRef.current = null; }
        }, 4000);
      }
    });
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, []);

  const startScan = async () => {
    setErr(null);
    try { await apiFetch("/api/movers/scan?force=1"); } catch (e) { setErr(String(e)); return; }
    await load();
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = setInterval(async () => {
      const d = await load();
      if (!d || !d.status || !d.status.scanning) { clearInterval(pollRef.current); pollRef.current = null; }
    }, 4000);
  };

  const status = (board && board.status) || {};
  const movers = (board && board.movers) || [];
  const summary = (board && board.summary) || {};
  const scanning = !!status.scanning;

  const capBucket = (mc) => { if (!mc) return "unknown"; const b = mc / 1e9; if (b >= 200) return "mega"; if (b >= 50) return "large"; if (b >= 10) return "mid"; return "small"; };
  const filtered = useMemo(() => movers.filter(m => {
    if (fDir !== "all" && m.direction !== fDir) return false;
    if (fCap !== "all" && capBucket(m.market_cap) !== fCap) return false;
    if (minGap && Math.abs(m.gap_pct || 0) < minGap) return false;
    if (fCat && !m.has_analyst) return false;
    if (q && !String(m.ticker || "").toLowerCase().includes(q.toLowerCase())) return false;
    return true;
  }), [movers, fDir, fCap, minGap, fCat, q]);

  const fmtPct = (v) => v == null ? "—" : (v >= 0 ? "+" : "") + Number(v).toFixed(2) + "%";
  const fmtCap = fmtMktCap;
  const fmtVol = (v) => { if (!v) return "—"; if (v >= 1e6) return `${(v / 1e6).toFixed(1)}M`; if (v >= 1e3) return `${(v / 1e3).toFixed(0)}K`; return String(v); };

  const Chips = ({ rows }) => (
    <div className="ab-chips">
      {(rows || []).length === 0 && <span className="muted" style={{ fontSize: 12 }}>—</span>}
      {(rows || []).map((m, i) => (
        <button key={m.ticker + i} className={`ab-chip ab-${m.direction === "up" ? "bull" : "bear"}`}
                onClick={() => onSwitchTicker(m.ticker)} title={(m.reasons || []).join(" · ")}>
          {m.ticker} <b>{fmtPct(m.gap_pct)}</b>
        </button>
      ))}
    </div>
  );
  const SummaryBox = ({ title, tone, children }) => (
    <div className={`ab-sumbox ${tone || ""}`}><div className="ab-sumbox-title">{title}</div>{children}</div>
  );

  return (
    <div className="card ab-card">
      <div className="card-head">
        <div>
          <div className="kicker">Pre-market game plan</div>
          <div className="card-title">What's moving today</div>
        </div>
        <div className="ab-controls">
          <button className="scan-run-btn" onClick={startScan} disabled={scanning}>
            {scanning ? "Scanning…" : "Scan now"}
          </button>
        </div>
      </div>
      <div className="ab-status">
        {status.last_scan
          ? <span>Last scan {new Date(status.last_scan).toLocaleString()} · {status.universe_size || 0} names · {movers.length} movers</span>
          : <span className="muted">No scan yet — click <b>Scan now</b> (needs Schwab; most useful during pre-market hours).</span>}
        {status.error && <span className="ab-err"> · {status.error}</span>}
        {err && <span className="ab-err"> · {err}</span>}
      </div>
      {scanning && (
        <div className="ab-progress">
          <div className="ab-progress-bar" style={{ width: `${status.total ? (status.scanned / status.total * 100) : 0}%` }}></div>
          <span className="ab-progress-txt">{status.scanned || 0} / {status.total || 0}</span>
        </div>
      )}

      {movers.length > 0 && (
        <div className="ab-summary">
          <SummaryBox title="Top gainers" tone="up"><Chips rows={summary.top_gainers} /></SummaryBox>
          <SummaryBox title="Top losers" tone="down"><Chips rows={summary.top_losers} /></SummaryBox>
          <SummaryBox title="Heaviest volume"><Chips rows={summary.high_relvol} /></SummaryBox>
          <SummaryBox title="Moving + analyst call" tone="up"><Chips rows={summary.with_catalyst} /></SummaryBox>
        </div>
      )}

      {movers.length > 0 && (
        <div className="ab-filters">
          <input className="sb-select ab-search" placeholder="Ticker…" value={q} onChange={e => setQ(e.target.value)} />
          <select className="sb-select" value={fDir} onChange={e => setFDir(e.target.value)}>
            <option value="all">Up & down</option>
            <option value="up">Gainers</option>
            <option value="down">Losers</option>
          </select>
          <select className="sb-select" value={fCap} onChange={e => setFCap(e.target.value)}>
            <option value="all">Any cap</option>
            <option value="mega">Mega (≥$200B)</option>
            <option value="large">Large ($50–200B)</option>
            <option value="mid">Mid ($10–50B)</option>
            <option value="small">Small (&lt;$10B)</option>
          </select>
          <select className="sb-select" value={minGap} onChange={e => setMinGap(+e.target.value)}>
            <option value={0}>Any move</option>
            <option value={2}>≥ 2%</option>
            <option value={5}>≥ 5%</option>
            <option value={10}>≥ 10%</option>
          </select>
          <label className="ab-toggle"><input type="checkbox" checked={fCat} onChange={e => setFCat(e.target.checked)} /> Has analyst call</label>
        </div>
      )}

      <div className="ab-board">
        {movers.length === 0 && !scanning && (
          <div className="ab-empty">No movers yet. Run a scan (best during pre-market hours, with Schwab connected).</div>
        )}
        {filtered.map((m, i) => (
          <div key={m.ticker + i} className="ab-row" onClick={() => onSwitchTicker(m.ticker)} title="Open this ticker on the Trade tab">
            <div className={`ab-scorebadge imp-${m.importance}`}>{Math.round(m.score)}</div>
            <div className="ab-rowmain">
              <div className="ab-rowtop">
                <span className="ab-tk">{m.ticker}</span>
                <span className={`ab-pill ab-${m.direction === "up" ? "bull" : "bear"}`}>{fmtPct(m.gap_pct)}</span>
                {m.has_analyst && <span className="ab-pill ab-multi">analyst call</span>}
                {m.company && <span className="ab-company">{m.company}</span>}
                <span className="ab-sector">{m.sector}</span>
              </div>
              <div className="ab-rowsub">
                <span>Last <b>{fmtUsd(m.last)}</b></span>
                <span>Pre-mkt vol <b>{fmtVol(m.premarket_vol)}</b></span>
                {m.rel_vol != null && <span>Rel vol <b>{m.rel_vol}x</b></span>}
                <span className="ab-cap">{fmtCap(m.market_cap)}</span>
              </div>
              {m.reasons && m.reasons.length > 0 && <div className="ab-reasons">{m.reasons.join(" · ")}</div>}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function WatchlistAlertsCard({ apiFetch, onSwitchTicker }) {
  const [alerts, setAlerts] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [collapsed, setCollapsed] = useState(false);
  const [lastFetched, setLastFetched] = useState(null);

  const fetchAlerts = async () => {
    if (!apiFetch) return;
    setLoading(true);
    setError(null);
    try {
      const r = await apiFetch("/api/watchlist_alerts?lookback=7");
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const j = await r.json();
      setAlerts(Array.isArray(j.alerts) ? j.alerts : []);
      setLastFetched(new Date());
    } catch (e) {
      setError(String(e.message || e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchAlerts();
    // 5 min poll. Cheap on the analyst client which caches per-ticker.
    const id = setInterval(skipWhenHidden(fetchAlerts), 5 * 60 * 1000);
    return () => clearInterval(id);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const dismiss = async (alertId) => {
    // Optimistic remove. Backend write is best-effort.
    setAlerts(prev => prev.filter(a => a.id !== alertId));
    try {
      await apiFetch("/api/watchlist_alerts/dismiss", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: alertId }),
      });
    } catch (e) {
      // If write fails, the alert will reappear on next poll. Acceptable.
      console.warn("dismiss failed", e);
    }
  };

  if (alerts.length === 0 && !loading && !error) return null;

  const kindLabel = (k) => ({
    upgrade: "Upgrade",
    downgrade: "Downgrade",
    target_raise: "Target raised",
    target_cut: "Target cut",
  }[k] || k);
  const kindClass = (k) => ({
    upgrade: "wa-up",
    target_raise: "wa-up",
    downgrade: "wa-down",
    target_cut: "wa-down",
  }[k] || "");

  return (
    <div className="card watchlist-alerts-card"
         style={{marginBottom: "var(--row-gap)"}}>
      <div className="card-head">
        <div>
          <div className="kicker"
               title="Fresh analyst signals on tickers in your watchlist within the last 7 days. Polled every 5 minutes. Dismissed alerts do not reappear.">
            Watchlist · last 7 days · {alerts.length} fresh signal{alerts.length === 1 ? "" : "s"}
          </div>
          <div className="card-title">Analyst alerts</div>
        </div>
        <div style={{display: "flex", gap: 8, alignItems: "center"}}>
          {lastFetched && (
            <div className="muted" style={{fontSize: 11}}
                 title="Time of last poll. Auto-refreshes every 5 minutes.">
              Updated {lastFetched.toLocaleTimeString("en-US", {hour: "numeric", minute: "2-digit"})}
            </div>
          )}
          <button className="wa-collapse-btn"
                  onClick={() => setCollapsed(v => !v)}
                  title={collapsed ? "Expand the alerts list." : "Collapse the alerts list."}>
            {collapsed ? "Expand" : "Collapse"}
          </button>
        </div>
      </div>
      {error && (
        <CardNote kind="error" onRetry={fetchAlerts}>Couldn't load alerts — {error}</CardNote>
      )}
      {!collapsed && (
        <div className="wa-list">
          {alerts.map(a => (
            <div key={a.id} className={`wa-row ${kindClass(a.kind)}`}>
              <div className="wa-row-left">
                <span className="wa-symbol"
                      title={`${a.symbol}. Click Switch to load it on the dashboard.`}>
                  {a.symbol}
                </span>
                <span className={`wa-kind ${kindClass(a.kind)}`}
                      title={`${kindLabel(a.kind)} from ${a.firm} on ${a.date}.`}>
                  {kindLabel(a.kind)}
                </span>
                <span className="wa-firm" title={`Originating firm: ${a.firm}`}>
                  {a.firm}
                </span>
                {(a.from_grade && a.to_grade) && (
                  <span className="wa-grades"
                        title={`Rating change: ${a.from_grade} → ${a.to_grade}`}>
                    {a.from_grade} → {a.to_grade}
                  </span>
                )}
                <span className="wa-date" title="Date the signal was issued.">
                  {fmtUSDate(a.date)}
                </span>
              </div>
              <div className="wa-row-right">
                <button className="wa-switch"
                        onClick={() => onSwitchTicker && onSwitchTicker(a.symbol)}
                        title={`Switch the dashboard to ${a.symbol} so you can review the chart, chain, and rec verdicts.`}>
                  Switch
                </button>
                <button className="wa-dismiss"
                        onClick={() => dismiss(a.id)}
                        title="Dismiss this alert. It will not reappear on subsequent polls.">
                  ✕
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// Simply Wall St link (v3.70) — rides the Sites row and follows the globally
// selected ticker. External rather than embedded: simplywall.st refuses
// third-party framing and non-browser traffic, so an iframe panel would show
// a blank box. The URL is resolved server-side from the cached profile
function TabBar({ active, onChange, ticker, earnDate, earnDays, tabs, onReorder, apiFetch }) {
  const hasEarn = earnDate != null;
  const soon = earnDays != null && earnDays >= 0 && earnDays <= 7;
  const list = (tabs && tabs.length) ? tabs : TABS;
  const [dragId, setDragId] = useState(null);
  const [overId, setOverId] = useState(null);
  // Mobile (v3.57): the bar is a horizontal scroll strip — keep the active
  // tab visible by centering it whenever it changes, otherwise the current
  // section can sit off-screen and the bar reads as random buttons.
  const barRef = useRef(null);
  useEffect(() => {
    try {
      if (!window.matchMedia("(max-width: 900px)").matches) return;
      const btn = barRef.current && barRef.current.querySelector('[aria-selected="true"]');
      if (btn && btn.scrollIntoView) btn.scrollIntoView({ block: "nearest", inline: "center", behavior: "smooth" });
    } catch (e) { /* non-fatal */ }
  }, [active]);
  const drop = (targetId) => {
    if (!onReorder || !dragId || dragId === targetId) { setDragId(null); setOverId(null); return; }
    const ids = list.map(t => t.id);
    const from = ids.indexOf(dragId), to = ids.indexOf(targetId);
    if (from < 0 || to < 0) { setDragId(null); setOverId(null); return; }
    ids.splice(to, 0, ids.splice(from, 1)[0]);
    onReorder(ids);
    setDragId(null); setOverId(null);
  };
  // Grouped rows (v4.92). This used to be two rows — "my sections" and
  // "sites" — which meant twenty-six equal-looking buttons wrapping across
  // three lines, and finding one meant reading all of them. TAB_GROUPS in
  // app-lib is a partition, so every destination still appears exactly once
  // and none has been moved behind a menu; only the labels are new. The saved
  // drag order still decides the sequence WITHIN a group, which is why the
  // rows are built by filtering `list` rather than by iterating group.ids.
  const groupOf = (id) => {
    for (const g of TAB_GROUPS) if (g.ids.includes(id)) return g.id;
    return null;
  };
  // One row (v5.03). Four rows were 100px of the workspace column on every
  // destination — Bloomberg and Koyfin keep navigation to a line. The row
  // is the four group names on the left and the OPEN group's tools on the
  // right. The open group follows the active tab, so the tools beside you
  // are always the ones next to where you are; clicking another group name
  // shows its tools without leaving the page, and a dot on the group you
  // are actually in says where home is. Every destination is still exactly
  // one click away from any page: one click on its group, one on the tool.
  const activeGroup = groupOf(active) || TAB_GROUPS[0].id;
  const [openGroup, setOpenGroup] = useState(activeGroup);
  // Re-sync on every TAB change, not only when the tab's group changes:
  // with Scan open while on Trade, `]` to Ask AI stays in Workspace, and
  // keying on the group would have left Scan's tools on the row over the
  // tool you just moved to.
  useEffect(() => { setOpenGroup(activeGroup); }, [active]);
  const open = TAB_GROUPS.find(g => g.id === openGroup) || TAB_GROUPS[0];
  const renderBtn = (t) => (
    <button key={t.id} type="button" role="tab" data-tab={t.id}
            aria-selected={active === t.id}
            className={`tab-btn ${active === t.id ? "active" : ""}${dragId === t.id ? " dragging" : ""}${overId === t.id && dragId && overId !== dragId ? " drop-target" : ""}`}
            onClick={() => onChange(t.id)}
            draggable={!!onReorder}
            onDragStart={(e) => { setDragId(t.id); try { e.dataTransfer.effectAllowed = "move"; } catch (_) {} }}
            onDragOver={(e) => {
              // Only a same-group target accepts the drop: the groups are what
              // make the bar readable, and a drag that silently moved a tool
              // out of its group would undo that without saying so.
              if (dragId && groupOf(dragId) === groupOf(t.id)) { e.preventDefault(); setOverId(t.id); }
            }}
            onDrop={(e) => {
              e.preventDefault();
              if (groupOf(dragId) === groupOf(t.id)) drop(t.id);
              else { setDragId(null); setOverId(null); }
            }}
            onDragEnd={() => { setDragId(null); setOverId(null); }}
            title={`Show the ${t.label} section. Drag to reorder it within its group; the order is saved to all your devices.`}>
      {t.label}
    </button>
  );
  return (
    <nav ref={barRef} className="tab-bar tab-bar-grouped tab-bar-one" role="tablist" aria-label="Dashboard sections"
         title="Every tool in the app, in four groups. The group names are on the left; the open group's tools are on the right. Click a group name to see its tools. Panels stay live in the background, so switching is instant and nothing reloads.">
      <div className={`tab-row tab-row-one tab-row-${open.id}`}>
        <div className="tab-groups" role="tablist" aria-label="Tool groups">
          {TAB_GROUPS.map((g) => {
            const isOpen = g.id === open.id, isHere = g.id === activeGroup;
            return (
              <button key={g.id} type="button" role="tab" aria-selected={isOpen}
                      className={`tab-grp${isOpen ? " open" : ""}${isHere ? " here" : ""}`}
                      onClick={() => setOpenGroup(g.id)}
                      title={`${g.tip}${isHere && !isOpen ? " You are in this group." : ""}`}>
                {g.label}
              </button>
            );
          })}
        </div>
        <div className="tab-row-btns">
          {list.filter(t => open.ids.includes(t.id)).map(renderBtn)}
          {open.id === "connected" && <HelperDownloadChip />}
        </div>
        {/* Earnings chip rides the row, right-aligned. */}
        {hasEarn && (
          <div className={`tab-earn ${soon ? "soon" : ""}`}
               title={`Next earnings report for ${ticker}${earnDays != null ? ` — in ${earnDays} day${earnDays === 1 ? "" : "s"}` : ""}.`}>
            <span className="tab-earn-lbl">{ticker} earnings</span>
            <b>{fmtSwingDate(earnDate)}</b>
            {earnDays != null && <span className="tab-earn-days">{earnDays === 0 ? "today" : earnDays > 0 ? `in ${earnDays}d` : `${-earnDays}d ago`}</span>}
          </div>
        )}
      </div>
    </nav>
  );
}

function TabPanel({ tab, active, children, pending, pendingLabel, pendingError }) {
  // Lazy-mount: render children only after the tab is first activated, then
  // keep them mounted (hidden) so they stay live. Avoids paying the mount /
  // fetch cost for sections you never open — faster initial load on mobile.
  const seen = useRef(active === tab);
  if (active === tab) seen.current = true;
  // `pending` = the payload for the selected SYMBOL has not arrived. These
  // panels are built entirely from it, and the alternative to a skeleton is
  // not "an empty panel" — it is another symbol's numbers under this
  // symbol's name, which is what used to happen. One gate here covers every
  // card inside instead of auditing each one for a null it cannot survive.
  if (pending && active === tab) {
    return pendingError ? (
      <div className="tab-panel tp-in" role="tabpanel" data-tab={tab}>
        <div className="card sym-pending sym-pending-failed"
             title={`This card reads ${pendingLabel}'s own quote and option chain, and those did not load.`}>
          <div className="kicker">No data for {pendingLabel}</div>
          <div className="sym-pending-msg">{pendingError}</div>
        </div>
      </div>
    ) : (
      <div className={`tab-panel tp-in tp-pending`} role="tabpanel" data-tab={tab}
           aria-busy="true">
        <div className="card lz-loading"
             title={`Waiting for ${pendingLabel || "this symbol"}'s data. Nothing is drawn until the numbers belong to it — a price from another symbol would be worse than no price.`}>
          <div className="kicker">Loading {pendingLabel || "this symbol"}</div>
          <div className="skel skel-line" style={{ width: "36%" }} />
          <div className="skel skel-line" style={{ width: "84%" }} />
          <div className="skel skel-line" style={{ width: "70%" }} />
          <div className="skel skel-line" style={{ width: "78%" }} />
        </div>
      </div>
    );
  }
  // tp-in re-applies on every activation → the enter animation (a 180ms fade
  // + rise, reduced-motion safe) replays on each tab switch.
  return (
    <div className={`tab-panel${active === tab ? " tp-in" : ""}`} role="tabpanel" data-tab={tab}
         style={active === tab ? undefined : { display: "none" }}>
      {seen.current ? children : null}
    </div>
  );
}

// variant "bar" (v4.93) is the pill sitting in a row of other controls — the
// app bar on a desktop, the mobile header on a phone. The original pill hung in
// the sidebar's top-right corner on `position: absolute`, which stopped working
// the moment the frame made the sidebar a plain scrolling box: with nothing
// positioned to hang from, it flew to the corner of the window and hid under
// the 52-week-high rail. In a bar it is just an inline-flex button.
function WeatherBadge({ variant }) {
  const WX_KEY = "jerry_weather_v1";
  const persisted = (() => {
    try { return JSON.parse(localStorage.getItem(WX_KEY)) || {}; }
    catch { return {}; }
  })();
  const [useGeo, setUseGeo] = useState(persisted.useGeo === true);
  const [wx, setWx] = useState(null);   // { temp, code, time } or null
  const [place, setPlace] = useState(persisted.useGeo ? "your location" : WeatherUtil.DEFAULT_COORDS.label);
  const [err, setErr] = useState(false);

  const load = React.useCallback((coords, label) => {
    const url = WeatherUtil.buildForecastUrl(coords.lat, coords.lon, "fahrenheit");
    fetch(url)
      .then(r => r.ok ? r.json() : Promise.reject(new Error("HTTP " + r.status)))
      .then(j => {
        const cur = WeatherUtil.parseCurrent(j);
        if (!cur) throw new Error("bad shape");
        setWx(cur); setErr(false);
        if (label) setPlace(label);
      })
      .catch(() => setErr(true));
  }, []);

  // Device geolocation when opted in, else the Yonkers default. A denied
  // or failed geolocation falls back to Yonkers rather than going blank.
  const resolveAndLoad = React.useCallback(() => {
    if (useGeo && typeof navigator !== "undefined" && navigator.geolocation) {
      navigator.geolocation.getCurrentPosition(
        (pos) => load({ lat: pos.coords.latitude, lon: pos.coords.longitude }, "your location"),
        () => load(WeatherUtil.DEFAULT_COORDS, WeatherUtil.DEFAULT_COORDS.label),
        { timeout: 8000, maximumAge: 600000 }
      );
    } else {
      load(WeatherUtil.DEFAULT_COORDS, WeatherUtil.DEFAULT_COORDS.label);
    }
  }, [useGeo, load]);

  useEffect(() => {
    resolveAndLoad();
    const id = setInterval(skipWhenHidden(resolveAndLoad), 15 * 60 * 1000);
    return () => clearInterval(id);
  }, [resolveAndLoad]);

  const toggleGeo = () => {
    const next = !useGeo;
    setUseGeo(next);
    try { localStorage.setItem(WX_KEY, JSON.stringify({ useGeo: next })); } catch {}
  };

  const meta = wx ? WeatherUtil.wxFromCode(wx.code, wx.isDay) : null;
  const temp = wx ? WeatherUtil.formatTemp(wx.temp) : "—";
  const title = err
    ? "Weather unavailable. Open-Meteo did not respond. Tap to retry."
    : `${meta ? meta.label : "Loading"}, ${temp} at ${place}. Source Open-Meteo. Tap to ${useGeo ? "switch to Yonkers" : "use your location"}.`;

  return (
    <button type="button"
            className={`sb-weather-pill${variant === "bar" ? " wx-inline" : ""}${err ? " wx-err" : ""}`}
            onClick={toggleGeo} title={title}>
      <span className="wx-icon">{err ? "⚠️" : (meta ? meta.icon : "🌡️")}</span>
      <span className="wx-temp">{err ? "wx" : temp}</span>
    </button>
  );
}

function LevelRepriceCard({ ticker, currentPrice, calls, puts, sugCall, sugPut, expectedMove, weeklyRows, activeExpDate, frontDte, apiFetch, strategyMode, livePrice }) {
  const [mode, setMode] = useState("gap");
  const [kind, setKind] = useState(strategyMode === "csp" ? "put" : "call");
  useEffect(() => { setKind(strategyMode === "csp" ? "put" : "call"); }, [strategyMode]);

  // This week's expirations with their own chains, so names like AAPL
  // and the index ETFs can pick Mon/Wed/Fri or 0DTE. Falls back to the
  // front-weekly chain passed in props if the fetch fails or is empty.
  const [weekChains, setWeekChains] = useState(null);  // {expirations:[{date,dte}], chains:{date:{calls,puts}}}
  const [expDate, setExpDate] = useState(null);        // selected expiration ISO
  const expISOprop = activeExpDate ? isoDay(activeExpDate) : undefined;
  useEffect(() => {
    let alive = true;
    setWeekChains(null); setExpDate(null);   // the last symbol's strikes and quotes (v5.51)
    if (!ticker || !apiFetch) return;
    (async () => {
      try {
        const r = await apiFetch(`/api/reprice/chain?symbol=${encodeURIComponent(ticker)}`);
        const d = await r.json();
        if (!alive) return;
        if (r.ok && d && Array.isArray(d.expirations) && d.expirations.length) {
          setWeekChains(d);
          // Default to the dashboard's front weekly if present, else the nearest.
          const have = d.expirations.map(e => e.date);
          setExpDate(have.includes(expISOprop) ? expISOprop : have[0]);
        } else {
          setWeekChains(null);  // fall back to props chain
        }
      } catch (e) {
        if (alive) setWeekChains(null);
      }
    })();
    return () => { alive = false; };
  }, [ticker]);  // eslint-disable-line

  const expList = weekChains?.expirations || (activeExpDate ? [{ date: expISOprop, dte: frontDte || 7 }] : []);
  const selExp = expDate || expISOprop || (expList[0] && expList[0].date) || null;
  // Legs for the selected expiration and side. Use the fetched week chain
  // when available, else the front-weekly props.
  const legs = React.useMemo(() => {
    if (weekChains && selExp && weekChains.chains[selExp]) {
      const side = weekChains.chains[selExp][kind === "put" ? "puts" : "calls"] || [];
      if (side.length) return side;
    }
    return kind === "put" ? (puts || []) : (calls || []);
  }, [weekChains, selExp, kind, calls, puts]);
  const strikes = React.useMemo(
    () => legs.map(l => l.strike).filter(s => s != null).sort((a, b) => a - b),
    [legs]);
  // Default the strike to the expected-move level: the implied move up
  // for a call, down for a put, snapped to the nearest listed strike.
  // This is usually where Jerry wants to sell, so it saves retyping per
  // stock. Falls back to the suggested 0.20 delta strike, then spot.
  const expMoveStrike = (expectedMove && currentPrice)
    ? (kind === "put" ? currentPrice - expectedMove : currentPrice + expectedMove)
    : null;
  const suggested = kind === "put" ? sugPut : sugCall;
  const [strike, setStrike] = useState(null);
  // Hold a manual strike pick for 20 seconds before the expected-move
  // default reapplies, so a live price tick (which recomputes the
  // default) does not snap your temp strike back while you are checking
  // it. Resets immediately on ticker, side, or expiry change.
  const strikeEdited = React.useRef(false);
  const strikeTimer = React.useRef(null);
  const expMoveStrikeRef = React.useRef(null);
  const strikesRef = React.useRef([]);
  useEffect(() => { expMoveStrikeRef.current = expMoveStrike; strikesRef.current = strikes; });
  const snapDefaultStrike = React.useCallback(() => {
    const ss = strikesRef.current;
    if (!ss.length) return;
    const want = expMoveStrikeRef.current || suggested || currentPrice || ss[0];
    const near = ss.reduce((a, b) => Math.abs(b - want) < Math.abs(a - want) ? b : a, ss[0]);
    setStrike(near);
  }, [currentPrice, suggested]);
  useEffect(() => {  // reset the hold when side/expiry/ticker changes
    strikeEdited.current = false;
    clearTimeout(strikeTimer.current);
  }, [kind, selExp, ticker]);
  useEffect(() => {
    if (strikeEdited.current) return;  // do not clobber a held manual pick
    snapDefaultStrike();
  }, [kind, selExp, strikes.length, expMoveStrike, snapDefaultStrike]);
  const onStrikePick = (v) => {
    setStrike(Number(v));
    strikeEdited.current = true;
    clearTimeout(strikeTimer.current);
    strikeTimer.current = setTimeout(() => {
      strikeEdited.current = false;
      snapDefaultStrike();
    }, 20000);
  };

  const leg = React.useMemo(
    () => legs.find(l => l.strike === Number(strike)) || null, [legs, strike]);
  // No bid under a live ask is half the ask, never the last trade (v5.51).
  const legMid = leg ? (leg.ask > 0 ? ((leg.bid || 0) + leg.ask) / 2 : (leg.last || 0)) : 0;

  // Days to exp derived from the SELECTED expiration, not a manual field.
  const selExpMeta = expList.find(e => e.date === selExp);
  const dte = selExpMeta ? selExpMeta.dte : (frontDte || 7);
  const expLabel = selExp
    ? new Date(selExp + "T00:00:00").toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" })
    : "front weekly";
  const multiExp = expList.length > 1;

  const [rate, setRate] = useState("4.00");
  const [spotNow, setSpotNow] = useState(currentPrice ? currentPrice.toFixed(2) : "");
  const [target, setTarget] = useState("");
  const [gapHours, setGapHours] = useState(17);
  useEffect(() => { if (currentPrice) setSpotNow(currentPrice.toFixed(2)); }, [currentPrice]);

  // Jerry's default target: average Monday high percent plus average
  // Tuesday high percent across the weekly history, applied to the
  // current price. day_breakdown[day].high is the day's high versus its
  // prior close, in percent. This is the same data the Day of week card
  // reads. The target pre-fills per ticker and stays editable, so it no
  // longer carries the last stock's number over.
  const monTueTarget = React.useMemo(() => {
    if (!Array.isArray(weeklyRows) || !weeklyRows.length || !currentPrice) return null;
    const avgHigh = (day) => {
      const v = [];
      for (const r of weeklyRows) {
        const db = r.day_breakdown && r.day_breakdown[day];
        if (db && db.high != null && isFinite(db.high)) v.push(db.high);
      }
      return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
    };
    const mon = avgHigh("Mon"), tue = avgHigh("Tue");
    if (mon == null && tue == null) return null;
    const pct = (mon || 0) + (tue || 0);
    return +(currentPrice * (1 + pct / 100)).toFixed(2);
  }, [weeklyRows, currentPrice]);
  // Pre-fill the target when the ticker changes, so it starts from the
  // Mon+Tue high rather than the last stock's value.
  // Hold a manual target edit for 20 seconds before the Mon+Tue default
  // reapplies, so a live price tick does not snap your temp target back
  // while you check it. Resets immediately on ticker change.
  const targetEdited = React.useRef(false);
  const targetTimer = React.useRef(null);
  const monTueRef = React.useRef(null);
  useEffect(() => { monTueRef.current = monTueTarget; });
  const applyDefaultTarget = React.useCallback(() => {
    const d = monTueRef.current;
    setTarget(d != null ? String(d) : "");
  }, []);
  useEffect(() => {  // reset the hold on ticker change
    targetEdited.current = false;
    clearTimeout(targetTimer.current);
  }, [ticker]);
  useEffect(() => {
    if (targetEdited.current) return;  // do not clobber a held manual edit
    applyDefaultTarget();
  }, [ticker, monTueTarget, applyDefaultTarget]);
  const onTargetChange = (v) => {
    setTarget(v);
    targetEdited.current = true;
    clearTimeout(targetTimer.current);
    targetTimer.current = setTimeout(() => {
      targetEdited.current = false;
      applyDefaultTarget();
    }, 20000);
  };

  // Fade inputs
  const [contracts, setContracts] = useState(1);
  const [hoursHeld, setHoursHeld] = useState(2);
  const [pctMode, setPctMode] = useState(false);
  const [sell, setSell] = useState("");
  const [cover, setCover] = useState("");
  const [stop, setStop] = useState("");

  const [out, setOut] = useState(null);
  const [fade, setFade] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  // A result belongs to the contract it was worked out for (v5.51).
  const still = useStillOn(ticker, kind, selExp);
  useEffect(() => {
    setOut(null); setFade(null); setErr(null); setBusy(false); setSaved(false);
  }, [ticker, kind, selExp]);

  const fmt = (n, d = 2) => (n == null || isNaN(n)) ? "—" : Number(n).toFixed(d);
  const base = () => ({
    ticker, kind, strike: Number(strike), days_to_exp: dte,
    r: parseFloat(rate) / 100, expiration: selExp || expISOprop,
    current_price: legMid > 0 ? +legMid.toFixed(4) : undefined,
  });
  const toSpot = (v, ref) => { const n = parseFloat(v); if (isNaN(n)) return null; return pctMode ? +(ref * (1 + n / 100)).toFixed(2) : n; };

  const runGap = async () => {
    setErr(null); setBusy(true); setOut(null);
    try {
      if (!leg || legMid <= 0) throw new Error("no quote on the selected strike; pick another strike");
      const sNow = parseFloat(spotNow), tgt = parseFloat(target);
      if (isNaN(sNow) || isNaN(tgt)) throw new Error("enter stock now and a target price");
      const hrs = parseFloat(gapHours) || 0;
      const levels = [
        { label: "now", target_spot: sNow, hours_from_now: 0, iv_shift: 0 },
        { label: "flat", target_spot: tgt, hours_from_now: hrs, iv_shift: 0 },
        { label: "ivup", target_spot: tgt, hours_from_now: hrs, iv_shift: 0.05 },
        { label: "ivdn5", target_spot: tgt, hours_from_now: hrs, iv_shift: -0.05 },
        { label: "ivdn10", target_spot: tgt, hours_from_now: hrs, iv_shift: -0.10 },
      ];
      const r = await apiFetch("/api/reprice", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...base(), spot_now: sNow, levels }),
      });
      const d = await r.json();
      if (!still()) return;
      if (!r.ok || d.error) throw new Error(d.error || "reprice failed");
      const rows = {}; d.levels.forEach(x => { rows[x.label] = x; });
      const q = d.current_price_used != null ? d.current_price_used : legMid;
      const sd = rows.now ? rows.now.delta : (leg.delta ?? null);
      const deltaEst = (q != null && sd != null) ? q + sd * (tgt - sNow) : null;
      setOut({
        iv: d.implied_vol_now, q, startDelta: sd, deltaEst,
        flat: rows.flat ? rows.flat.price : null,
        sweep: [
          { lbl: "IV +5 pts (vol expands)", v: rows.ivup ? rows.ivup.price : null },
          { lbl: "IV flat", v: rows.flat ? rows.flat.price : null },
          { lbl: "IV -5 pts (crush)", v: rows.ivdn5 ? rows.ivdn5.price : null },
          { lbl: "IV -10 pts (hard crush)", v: rows.ivdn10 ? rows.ivdn10.price : null },
        ],
        tgt, sNow,
      });
    } catch (e) { if (still()) setErr(e.message); } finally { if (still()) setBusy(false); }
  };

  const runFade = async () => {
    setErr(null); setBusy(true); setFade(null); setSaved(false);
    try {
      if (!leg || legMid <= 0) throw new Error("no quote on the selected strike; pick another strike");
      const o = parseFloat(spotNow);
      if (isNaN(o)) throw new Error("enter the open price");
      const sellS = toSpot(sell, o), coverS = toSpot(cover, o), stopS = toSpot(stop, o);
      if (sellS == null || coverS == null) throw new Error("enter sell and cover levels");
      const r = await apiFetch("/api/fade", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...base(), spot_now: o, sell_spot: sellS, cover_spot: coverS,
          stop_spot: stopS, hours_held: parseFloat(hoursHeld) || 0, contracts: parseInt(contracts, 10) || 1 }),
      });
      const d = await r.json();
      if (!still()) return;
      if (!r.ok || d.error) throw new Error(d.error || "fade failed");
      d._sellS = sellS; d._coverS = coverS; d._stopS = stopS;
      setFade(d);
    } catch (e) { if (still()) setErr(e.message); } finally { if (still()) setBusy(false); }
  };

  const saveFade = async () => {
    try {
      const r = await apiFetch("/api/fade/save", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ticker, kind, strike: Number(strike), days_to_exp: dte,
          sell_spot: fade._sellS, cover_spot: fade._coverS, stop_spot: fade._stopS,
          contracts: parseInt(contracts, 10) || 1, fade }),
      });
      await okJson(r);
      if (still()) setSaved(true);
    } catch (e) { setErr(`${ticker} fade not saved: ${e.message}`); }
  };

  const live = livePrice ?? currentPrice;
  let status = "Waiting", statusCls = "lr-wait";
  if (mode === "fade" && fade && fade._sellS != null && live) {
    const dist = Math.abs(live - fade._sellS) / fade._sellS;
    if ((kind === "call" && live >= fade._sellS) || (kind === "put" && live <= fade._sellS)) { status = "Tagged"; statusCls = "lr-tagged"; }
    else if (dist <= 0.005) { status = "Approaching"; statusCls = "lr-approach"; }
  }

  const noChain = !strikes.length;

  return (
    <div className="card level-reprice-card" style={{marginBottom: "var(--row-gap)"}}>
      <div className="card-head">
        <div>
          <div className="kicker" title="Pick a strike from the live chain, the quote and expiration come with it. Gap shows what the contract should be worth at the open or at a target price you set. Level fade stages a sell at a high and a cover at a settle. IV is backed out of the live mid so every number is self-consistent.">
            Where the premium goes · {kind === "call" ? "call" : "put"}
          </div>
          <div className="card-title" title="Reprice this contract at a target stock level using Black Scholes, not the delta shortcut.">Level Reprice</div>
        </div>
        {mode === "fade" && fade && (
          <div className={`lr-status ${statusCls}`} title="Live trigger. Waiting until the underlying nears your sell level, Approaching within 0.50 percent, Tagged once reached.">{status}</div>
        )}
      </div>

      <div className="lr-modebar">
        <button className={mode === "gap" ? "active" : ""} onClick={() => setMode("gap")} title="What is the contract worth at the open or at a target price.">Gap</button>
        <button className={mode === "fade" ? "active" : ""} onClick={() => setMode("fade")} title="Stage an intraday fade, sell at a high and cover at a settle.">Level fade</button>
      </div>

      {noChain ? (
        <div className="lr-err" title="The option chain has not loaded for this ticker yet.">Chain not loaded yet for {ticker}. Give it a moment, then try again.</div>
      ) : (
      <>
      <div className="lr-stage">
        <div className="lr-field">
          <label title="Call or put. Defaults from the strategy toggle.">Kind</label>
          <div className="lr-seg">
            <button className={kind === "call" ? "active" : ""} onClick={() => setKind("call")} title="Price a call.">Call</button>
            <button className={kind === "put" ? "active" : ""} onClick={() => setKind("put")} title="Price a put.">Put</button>
          </div>
        </div>
        <div className="lr-field">
          <label title="Strike from the live option chain, pre-set to the expected-move level. Selecting one pulls its quote automatically.">Strike</label>
          <select value={strike ?? ""} onChange={e => onStrikePick(e.target.value)} title="Valid strikes from the current chain. Defaults to the expected-move level; a manual pick is held for 20 seconds before the default reapplies.">
            {strikes.map(s => <option key={s} value={s}>{s.toFixed(2)}</option>)}
          </select>
          {expMoveStrike != null && (
            <div className="lr-hint" title={`Expected move ${kind === "put" ? "down" : "up"} from the ATM straddle, snapped to the nearest listed strike.`}>Exp move {kind === "put" ? "↓" : "↑"} ${expMoveStrike.toFixed(2)}</div>
          )}
        </div>
        <div className="lr-field">
          <label title="Expiration this week. For names with Monday, Wednesday, Friday, or 0DTE options, pick which one. Single-expiry weeks show the front weekly.">Expiry</label>
          {multiExp ? (
            <select value={selExp || ""} onChange={e => setExpDate(e.target.value)} title="Pick which expiration this week to price against. Days to expiration and the chain update with it.">
              {expList.map(e => {
                const lbl = new Date(e.date + "T00:00:00").toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" });
                return <option key={e.date} value={e.date}>{lbl} · {e.dte}d{e.dte === 0 ? " (0DTE)" : ""}</option>;
              })}
            </select>
          ) : (
            <div className="lr-readout" title={`Expiring ${expLabel}, ${dte} days out.`}>{expLabel} · {dte}d</div>
          )}
        </div>
        <div className="lr-field">
          <label title="Live option mid for the selected strike, pulled from the chain. Read-only.">Live quote</label>
          <div className="lr-readout num" title="Current mid of the selected contract from the live chain.">{legMid > 0 ? "$" + fmt(legMid) : "no quote"}</div>
        </div>
        <div className="lr-field">
          <label title="Risk free rate, annualized percent.">Rate %</label>
          <input type="number" step="0.01" value={rate} onChange={e => setRate(e.target.value)} title="Annualized risk free rate in percent." />
        </div>
      </div>

      {mode === "gap" ? (
        <div className="lr-levels">
          <div className="lr-stage">
            <div className="lr-field">
              <label title="The stock price the live quote reflects, usually the prior close. Auto-filled, editable.">Stock now</label>
              <input type="number" step="0.01" value={spotNow} onChange={e => setSpotNow(e.target.value)} title="Spot the current quote reflects." />
            </div>
            <div className="lr-field">
              <label title="Pre-filled with the Monday plus Tuesday average high target from your weekly history, applied to the current price. This is usually where you sell. Editable for any other premarket open or target.">If stock reaches</label>
              <input type="number" step="0.01" value={target} placeholder="target price" onChange={e => onTargetChange(e.target.value)} title="Target stock price to reprice the contract at. Pre-filled from the Mon plus Tue high; a manual edit is held for 20 seconds before the default reapplies." />
              {monTueTarget != null && (
                <div className="lr-hint" title="Average Monday high percent plus average Tuesday high percent, applied to the current price.">Mon+Tue high ${monTueTarget.toFixed(2)}</div>
              )}
            </div>
            <div className="lr-field">
              <label title="Hours of decay between now and the move. Overnight to the open is about 17, an intraday target is 1 to 3.">Hours to move</label>
              <input type="number" step="0.5" value={gapHours} onChange={e => setGapHours(e.target.value)} title="Hours of time decay before the move." />
            </div>
          </div>
          <button className="lr-run" onClick={runGap} disabled={busy} title="Back out IV from the live mid and reprice the contract at the target.">{busy ? "Working…" : "Reprice at target"}</button>
        </div>
      ) : (
        <div className="lr-levels">
          <div className="lr-levels-head">
            <span title="Enter each level as a price, or as a percent move from the open.">Levels</span>
            <div className="lr-seg lr-seg-sm">
              <button className={!pctMode ? "active" : ""} onClick={() => setPctMode(false)} title="Enter levels as absolute prices.">Price</button>
              <button className={pctMode ? "active" : ""} onClick={() => setPctMode(true)} title="Enter levels as percent move from the open.">% from open</button>
            </div>
          </div>
          <div className="lr-stage">
            <div className="lr-field">
              <label title="The day's open price, the reference for percent levels and the spot the quote reflects.">Open</label>
              <input type="number" step="0.01" value={spotNow} onChange={e => setSpotNow(e.target.value)} title="Opening stock price." />
            </div>
            <div className="lr-field">
              <label title="Where you sell to open, typically near the expected high.">Sell {pctMode ? "%" : "$"}</label>
              <input type="number" step="0.01" value={sell} onChange={e => setSell(e.target.value)} title="Stock level where you sell to open." />
            </div>
            <div className="lr-field">
              <label title="Where you buy to close, typically near the expected settle.">Cover {pctMode ? "%" : "$"}</label>
              <input type="number" step="0.01" value={cover} onChange={e => setCover(e.target.value)} title="Stock level where you buy to close." />
            </div>
            <div className="lr-field">
              <label title="The adverse level that defines max risk. Optional.">Stop {pctMode ? "%" : "$"}</label>
              <input type="number" step="0.01" value={stop} onChange={e => setStop(e.target.value)} title="Adverse level used to price max risk." />
            </div>
            <div className="lr-field">
              <label title="Hours between the sell and the cover.">Hours held</label>
              <input type="number" step="0.5" value={hoursHeld} onChange={e => setHoursHeld(e.target.value)} title="Hours between selling and covering." />
            </div>
            <div className="lr-field">
              <label title="Number of contracts, scales the totals.">Contracts</label>
              <input type="number" value={contracts} onChange={e => setContracts(e.target.value)} title="Contract count for totals." />
            </div>
          </div>
          <button className="lr-run" onClick={runFade} disabled={busy} title="Back out IV from the live mid and price the sell, cover, and stop.">{busy ? "Working…" : "Price the fade"}</button>
        </div>
      )}
      </>
      )}

      {err && <div className="lr-err" title="The pricer could not produce a result, often when the quote is at or below intrinsic.">{err}</div>}

      {mode === "gap" && out && (
        <div className="lr-results">
          <div className="lr-iv" title="Implied vol backed out of the live mid at the stock-now price, used for every projection below.">Backed out IV {out.iv != null ? (out.iv * 100).toFixed(2) + "%" : "—"} · start delta {fmt(out.startDelta, 3)} · live mid ${fmt(out.q)}</div>
          <div className="lr-compare">
            <div className="lr-cmp lr-cmp-old" title="Your delta shortcut: quote plus starting delta times the move. It ignores gamma, so it undershoots on big moves.">
              <span>Delta shortcut</span><b className="num">${fmt(out.deltaEst)}</b>
            </div>
            <div className="lr-cmp-arrow" aria-hidden="true">→</div>
            <div className="lr-cmp lr-cmp-true" title="Full Black Scholes reprice at the target. Captures delta, gamma, and time decay exactly. This is where to set your sell.">
              <span>Contract at {fmt(out.tgt)}</span><b className="num">${fmt(out.flat)}</b>
            </div>
          </div>
          <table className="lr-table lr-sweep">
            <thead>
              <tr>
                <th title="IV assumption at the target, in vol points off the backed out IV.">IV scenario</th>
                <th title="Repriced contract value at the target under this IV assumption.">Contract at {fmt(out.tgt)}</th>
              </tr>
            </thead>
            <tbody>
              {out.sweep.map((s, i) => (
                <tr key={i} className={s.lbl === "IV flat" ? "lr-row-hot" : ""}>
                  <td>{s.lbl}</td>
                  <td className="num">${fmt(s.v)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {mode === "fade" && fade && (
        <div className="lr-fade">
          <div className="lr-iv" title="Implied vol backed out of the live mid, used for the sell, cover, and stop.">Backed out IV {fade.implied_vol_now != null ? (fade.implied_vol_now * 100).toFixed(2) + "%" : "—"}</div>
          <div className="lr-fade-cap" title="Net premium captured per contract, sell price minus cover price times 100.">
            <span className="lr-fade-cap-num">${fmt(fade.capture_per_contract)}</span>
            <span className="lr-fade-cap-lbl">capture per contract{fade.capture_total != null ? " · $" + fmt(fade.capture_total) + " total" : ""}</span>
          </div>
          <div className="lr-fade-grid">
            <div title="Model option price at the sell level. You sell to open here."><span>Sell at</span><b className="num">${fmt(fade.sell_price)}</b></div>
            <div title="Model option price at the cover level. You buy to close here."><span>Cover at</span><b className="num">${fmt(fade.cover_price)}</b></div>
            <div title="Cost to cover at the stop minus the sell price, per contract. Defined max risk."><span>Max risk</span><b className="num down">{fade.max_risk_per_contract != null ? "$" + fmt(fade.max_risk_per_contract) : "—"}</b></div>
            <div title="Capture divided by max risk."><span>Risk reward</span><b className="num">{fade.risk_reward != null ? fade.risk_reward.toFixed(2) : "—"}</b></div>
          </div>
          {status === "Tagged" && fade.live_quote && fade.live_quote.mid && (
            <div className="lr-trigger" title="The underlying reached your sell level. Suggested limit is the live mid; the cover target is locked to the model cover price.">
              Tagged. Suggested sell limit ${fmt(fade.live_quote.mid)} · lock cover target ${fmt(fade.cover_price)}
            </div>
          )}
          {fade.iv_sweep && fade.iv_sweep.length > 0 && (
            <table className="lr-table lr-sweep">
              <thead>
                <tr>
                  <th title="IV change in vol points applied at the sell.">IV shift</th>
                  <th title="Net capture per contract at this IV shift.">Capture / contract</th>
                  <th title="Net capture across all contracts at this IV shift.">Capture total</th>
                </tr>
              </thead>
              <tbody>
                {fade.iv_sweep.map((s, i) => (
                  <tr key={i}>
                    <td className="num">{s.iv_shift >= 0 ? "+" : ""}{s.iv_shift.toFixed(2)}</td>
                    <td className="num">${fmt(s.capture_per_contract)}</td>
                    <td className="num">${fmt(s.capture_total)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <button className="lr-save" onClick={saveFade} title="Save this staged fade to disk so it persists across reloads.">{saved ? "Saved" : "Save fade"}</button>
        </div>
      )}
    </div>
  );
}

function WinRateCard({ apiFetch }) {
  const [trades, setTrades] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const fetchJournal = async () => {
    if (!apiFetch) return;
    setLoading(true);
    setError(null);
    try {
      // Fresh (v5.51): right after a close, the cached answer lacks it.
      const j = await okJson(await apiFetch("/api/trade_journal", { noCache: true }));
      setTrades(Array.isArray(j.trades) ? j.trades : []);
    } catch (e) {
      setError(String(e.message || e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchJournal();
    // Listen for position-closed events from PositionsCard so the
    // tracker refreshes immediately instead of waiting for the next
    // page load. Custom DOM event keeps the components decoupled.
    const handler = () => fetchJournal();
    window.addEventListener("jerry:position-closed", handler);
    return () => window.removeEventListener("jerry:position-closed", handler);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Compute stats. All client-side so the math is auditable.
  const stats = React.useMemo(() => {
    if (!trades || trades.length === 0) return null;
    const opt = trades.filter(t => t.type === "call" || t.type === "put");
    if (opt.length === 0) return null;
    let wins = 0, losses = 0, breakeven = 0;
    let totalPnl = 0, totalPremiumCollected = 0;
    let best = null, worst = null;
    let deltaSum = 0, deltaCount = 0;
    for (const t of opt) {
      // Shared formula (v1.21): JournalUtil.tradePnl / premiumCollected
      // so the tiles, CSV export, and P/L chart never diverge.
      const pnl = JournalUtil.tradePnl(t);
      const premCollected = JournalUtil.premiumCollected(t);
      totalPnl += pnl;
      totalPremiumCollected += premCollected;
      if (pnl > 0.01) wins++;
      else if (pnl < -0.01) losses++;
      else breakeven++;
      if (best == null || pnl > best.pnl) best = { ...t, pnl };
      if (worst == null || pnl < worst.pnl) worst = { ...t, pnl };
      if (t.entry_delta != null) {
        deltaSum += Math.abs(t.entry_delta);
        deltaCount++;
      }
    }
    const total = wins + losses + breakeven;
    const winRate = total > 0 ? (wins / total) * 100 : 0;
    const avgDelta = deltaCount > 0 ? deltaSum / deltaCount : null;
    const avgPnl = total > 0 ? totalPnl / total : 0;
    return { wins, losses, breakeven, total, totalPnl, totalPremiumCollected,
             winRate, best, worst, avgDelta, avgPnl };
  }, [trades]);

  // Cumulative realized P/L over time for the chart (v1.21). Same
  // per-trade formula as the tiles, via JournalUtil, so they agree.
  const series = React.useMemo(
    () => JournalUtil.buildCumulativePnlSeries(trades), [trades]);

  // CSV export for tax prep (v1.21). Built client-side from the journal
  // already in memory, so there is no new backend endpoint. The export
  // includes every closed row, not just options. Downloads via a Blob.
  const exportCsv = () => {
    try {
      const csv = JournalUtil.buildJournalCsv(trades);
      const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `trade_journal_${new Date().toISOString().slice(0, 10)}.csv`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      console.error("CSV export failed", e);
    }
  };

  if (!trades || trades.length === 0) {
    return (
      <div className="card win-rate-card"
           style={{marginBottom: "var(--row-gap)"}}>
        <div className="card-head">
          <div>
            <div className="kicker"
                 title="Realized performance on closed positions. Populates as you close trades in the position tracker.">
              Realized performance
            </div>
            <div className="card-title">Win rate</div>
          </div>
        </div>
        <div className="muted" style={{padding: "12px 0", fontSize: 13}}>
          {loading ? "Loading…" : error ? `Error: ${error}` : "No closed trades yet. The win rate populates as you close positions in the tracker below."}
        </div>
      </div>
    );
  }

  const sgn = (v) => v >= 0 ? "+" : "";
  return (
    <div className="card win-rate-card"
         style={{marginBottom: "var(--row-gap)"}}>
      <div className="card-head">
        <div>
          <div className="kicker"
               title={`Realized performance from ${stats.total} closed option trade${stats.total === 1 ? "" : "s"}. Stock positions excluded so the metric reflects premium-selling skill specifically.`}>
            Closed trades · {stats.total}
          </div>
          <div className="card-title">Win rate</div>
        </div>
        <button type="button" className="wr-export-btn" onClick={exportCsv}
                title="Download the full closed-trade journal as a CSV for tax prep. One row per closed trade with realized P/L and premium collected computed per contract. Includes stock rows; P/L is filled for option rows only.">
          Export CSV
        </button>
      </div>
      <div className="wr-grid">
        <div className="wr-tile" title="Percentage of closed option trades that finished profitable. A trade is a 'win' if realized P/L exceeded $0.01. Breakevens excluded from the win count but included in the total.">
          <div className="wr-tile-lbl">Win rate</div>
          <div className={`wr-tile-val ${stats.winRate >= 70 ? "up" : stats.winRate >= 50 ? "" : "down"}`}>
            {stats.winRate.toFixed(1)}%
          </div>
          <div className="wr-tile-sub">
            {stats.wins}W · {stats.losses}L{stats.breakeven > 0 ? ` · ${stats.breakeven}BE` : ""}
          </div>
        </div>
        <div className="wr-tile" title="Total realized P/L across all closed option trades. Per-contract P/L = (entry premium − exit premium) × 100 × contracts for short positions.">
          <div className="wr-tile-lbl">Total P/L</div>
          <div className={`wr-tile-val ${stats.totalPnl >= 0 ? "up" : "down"}`}>
            {sgn(stats.totalPnl)}${stats.totalPnl.toFixed(0)}
          </div>
          <div className="wr-tile-sub">
            avg {sgn(stats.avgPnl)}${stats.avgPnl.toFixed(0)}/trade
          </div>
        </div>
        <div className="wr-tile" title="Total premium collected on short-option entries. Independent of P/L since some of this gets returned at close. Useful for tracking gross income before assignment costs and roll debits.">
          <div className="wr-tile-lbl">Premium collected</div>
          <div className="wr-tile-val">
            ${stats.totalPremiumCollected.toFixed(0)}
          </div>
        </div>
        {stats.avgDelta != null && (
          <div className="wr-tile" title="Average absolute delta at entry across closed trades. Drift away from the 0.20 target indicates strike picking is creeping more or less aggressive over time.">
            <div className="wr-tile-lbl">Avg entry Δ</div>
            <div className={`wr-tile-val ${Math.abs(stats.avgDelta - 0.20) <= 0.04 ? "up" : "warn"}`}>
              {stats.avgDelta.toFixed(2)}
            </div>
            <div className="wr-tile-sub">target 0.20</div>
          </div>
        )}
      </div>
      <div className="wr-extremes">
        {stats.best && stats.best.pnl > 0 && (
          <div className="wr-extreme wr-extreme-best"
               title={`Best closed trade: ${stats.best.ticker} ${stats.best.type} ${stats.best.strike != null ? "$" + stats.best.strike : ""} ${stats.best.expiration || ""}, opened ${stats.best.opened_at}, closed ${stats.best.closed_at}.`}>
            <span className="wr-extreme-lbl">Best</span>
            <span className="wr-extreme-sym">{stats.best.ticker}</span>
            <span className="wr-extreme-val up">+${stats.best.pnl.toFixed(0)}</span>
          </div>
        )}
        {stats.worst && stats.worst.pnl < 0 && (
          <div className="wr-extreme wr-extreme-worst"
               title={`Worst closed trade: ${stats.worst.ticker} ${stats.worst.type} ${stats.worst.strike != null ? "$" + stats.worst.strike : ""} ${stats.worst.expiration || ""}, opened ${stats.worst.opened_at}, closed ${stats.worst.closed_at}.`}>
            <span className="wr-extreme-lbl">Worst</span>
            <span className="wr-extreme-sym">{stats.worst.ticker}</span>
            <span className="wr-extreme-val down">${stats.worst.pnl.toFixed(0)}</span>
          </div>
        )}
      </div>
      {series.length >= 2 && (() => {
        const VW = 320, VH = 90, padX = 6, padY = 10;
        const cums = series.map(p => p.cum);
        const lo = Math.min(0, ...cums);
        const hi = Math.max(0, ...cums);
        const span = (hi - lo) || 1;
        const n = series.length;
        const px = (i) => padX + (n === 1 ? 0 : (i * (VW - 2 * padX) / (n - 1)));
        const py = (v) => padY + (hi - v) / span * (VH - 2 * padY);
        const pts = series.map((p, i) => [px(i), py(p.cum)]);
        const line = pts.map((p, i) => (i === 0 ? "M" : "L") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
        const area = line + " L" + px(n - 1).toFixed(1) + " " + py(0).toFixed(1)
                          + " L" + px(0).toFixed(1) + " " + py(0).toFixed(1) + " Z";
        const last = series[n - 1].cum;
        const up = last >= 0;
        const zeroY = py(0).toFixed(1);
        return (
          <div className="wr-chart"
               title="Cumulative realized P/L across closed option trades, ordered by close date. Each step is one closed trade. The dashed line is breakeven. Realized only; open positions are excluded.">
            <div className="wr-chart-head">
              <span className="wr-chart-lbl">Cumulative P/L · {n} trades</span>
              <span className={`wr-chart-now ${up ? "up" : "down"}`}>{up ? "+" : ""}${last.toFixed(0)}</span>
            </div>
            <svg className="wr-chart-svg" viewBox={`0 0 ${VW} ${VH}`} preserveAspectRatio="none"
                 role="img" aria-label="Cumulative realized P/L over time">
              <path d={area} className={`wr-area ${up ? "up" : "down"}`} />
              <line x1={padX} x2={VW - padX} y1={zeroY} y2={zeroY} className="wr-zero" />
              <path d={line} className={`wr-line ${up ? "up" : "down"}`} />
              <circle cx={px(n - 1).toFixed(1)} cy={py(last).toFixed(1)} r="3.5"
                      className={`wr-dot ${up ? "up" : "down"}`} />
            </svg>
          </div>
        );
      })()}
    </div>
  );
}

function EarningsCrushCard({ apiFetch, onSwitchTicker, onOpenEarnOps }) {
  const again = useRef(null);
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const fetchCrush = async () => {
    if (!apiFetch) return;
    setLoading(true);
    setError(null);
    try {
      const r = await apiFetch("/api/earnings_iv_crush?horizon=14");
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const j = await r.json();
      setRows(Array.isArray(j.rows) ? j.rows : []);
      // v5.51: the server works it out in the background; look again soon.
      clearTimeout(again.current);
      if (j.building) again.current = setTimeout(fetchCrush, 20 * 1000);
    } catch (e) {
      setError(String(e.message || e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchCrush();
    // Re-fetch every hour. Earnings dates do not change often.
    const id = setInterval(skipWhenHidden(fetchCrush), 60 * 60 * 1000);
    return () => { clearInterval(id); clearTimeout(again.current); };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (rows.length === 0 && !error) return null;

  return (
    <div className="card earnings-crush-card"
         style={{marginBottom: "var(--row-gap)"}}>
      <div className="card-head">
        <div>
          <div className="kicker"
               title="Watchlist tickers reporting in the next 14 days, soonest first. Worked out from today's option prices: the first expiry after the report against a later one. The difference is how much volatility is there only for the report. An estimate by the market, not a promise.">
            Watchlist · next 14 days · from option prices
          </div>
          <div className="card-title">Earnings vol crush</div>
        </div>
        {onOpenEarnOps && (
          <button className="rr-btn" onClick={onOpenEarnOps}
                  title="Open the Earnings Opportunities scanner — the same watchlist earnings names scored and classified into setups with trade plans.">
            Earnings Ops →
          </button>
        )}
        <button className="ec-refresh-btn"
                disabled={loading}
                onClick={fetchCrush}
                title="Ask again. Option prices are read every two hours.">
          {loading ? "Loading…" : "Refresh"}
        </button>
      </div>
      {error && <CardNote kind="error" onRetry={fetchCrush}>Couldn't load earnings vol crush — {error}</CardNote>}
      {rows.length > 0 && (
        <div className="ec-table">
          <div className="ec-head">
            <span title="Ticker symbol. Click any row to load it on the dashboard.">Ticker</span>
            <span title="Next earnings date.">Earnings</span>
            <span title="Days until the next earnings event.">In</span>
            <span title="Implied volatility today on the first expiry after the report.">IV now</span>
            <span title="Where that volatility should settle once the report is out, if option prices are right.">After</span>
            <span title="How much of today's implied volatility should vanish overnight. Short premium gains from it, long options lose it even when the direction is right.">Crush</span>
            <span title="The average move, up or down, that option prices allow for the report itself.">Priced move</span>
          </div>
          {rows.map(r => (
            <div key={r.symbol} className="ec-row"
                 onClick={() => onSwitchTicker && onSwitchTicker(r.symbol)}
                 title={`Click to switch the dashboard to ${r.symbol}. Read from the ${fmtUSDate(r.expiry)} expiry.`}>
              <span className="ec-sym">{r.symbol}</span>
              <span>{fmtUSDate(r.next_earnings)}</span>
              <span className={r.days_to_earnings <= 3 ? "warn" : ""}>{r.days_to_earnings}d</span>
              <span>{r.iv_now_pct.toFixed(0)}%</span>
              <span>{r.iv_after_pct.toFixed(0)}%</span>
              <span className={r.crush_pct >= 30 ? "up" : ""}>{r.crush_pct.toFixed(0)}%</span>
              <span>±{r.priced_move_pct.toFixed(1)}%</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function PushSettingsCard({ apiFetch }) {
  const [status, setStatus] = useState(null);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState(null);
  const [collapsed, setCollapsed] = useState(true);

  useEffect(() => {
    if (!apiFetch) return;
    let cancelled = false;
    (async () => {
      try {
        const r = await apiFetch("/api/push/status");
        if (!r.ok) return;
        const j = await r.json();
        if (!cancelled) setStatus(j);
      } catch {}
    })();
    return () => { cancelled = true; };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const sendTest = async () => {
    if (!apiFetch) return;
    setTesting(true);
    setTestResult(null);
    try {
      const r = await apiFetch("/api/push/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: "Test push from your dashboard. If you see this, phone alerts work." }),
      });
      const j = await r.json();
      setTestResult(j);
    } catch (e) {
      setTestResult({ ok: false, error: String(e.message || e) });
    } finally {
      setTesting(false);
    }
  };

  if (!status) return null;
  const configured = status.configured;
  // v5.51: the card named Pushover whichever service was set up.
  const viaNtfy = status.provider === "ntfy";
  const service = viaNtfy ? "ntfy" : "Pushover";
  // Is anything watching whether the site can be reached? It was off from
  // September to December and nothing said so, so it is said here.
  const alarm = status.site_alarm || {};
  const alarmText = {
    on: "Site alarm: on. The app checks its own address every 10 minutes and pushes to your phone if it can't be reached.",
    needs_setup: "Site alarm: half on. It can tell if the login disappears, but not if the site goes down. One Cloudflare step switches it on: OPERATIONS.md, “Switching the alarm on”.",
    no_push: "Site alarm: it is watching, but has no way to reach your phone. Set up push notifications below.",
    problem: `Site alarm: ${alarm.message || "the site can't be reached from outside."}`,
    starting: "Site alarm: starting.",
  }[alarm.state];

  return (
    <div className="card push-settings-card"
         style={{marginBottom: "var(--row-gap)"}}>
      <div className="card-head">
        <div>
          <div className="kicker"
               title={configured ? `${service} is set up. Roll flag alerts will fire to your phone with 12-hour dedupe per position.` : "No push service is set up yet. Open Details for the two ways to do it."}>
            Phone alerts · {configured ? `${service} · configured` : "not configured"}
          </div>
          <div className="card-title">Push notifications</div>
        </div>
        <button className="ps-collapse-btn"
                onClick={() => setCollapsed(v => !v)}
                title={collapsed ? "Show setup details and test button." : "Hide setup details."}>
          {collapsed ? "Details" : "Hide"}
        </button>
      </div>
      {alarmText && (
        <div className={`ps-alarm ${alarm.state === "problem" ? "ps-err" : alarm.state === "on" ? "" : "ps-warn"}`}>{alarmText}</div>
      )}
      {!collapsed && (
        <div className="ps-body">
          {configured ? (
            <>
              {viaNtfy ? (
              <div className="ps-row">
                <span className="ps-row-lbl" title="The private ntfy topic your phone subscribes to. Set as NTFY_TOPIC on Railway.">
                  ntfy topic
                </span>
                <span className="ps-row-val ps-ok">set</span>
              </div>
              ) : (<>
              <div className="ps-row">
                <span className="ps-row-lbl"
                      title="Pushover application token. Set via 'jerry env set PUSHOVER_APP_TOKEN xxx'.">
                  App token
                </span>
                <span className="ps-row-val ps-ok">set</span>
              </div>
              <div className="ps-row">
                <span className="ps-row-lbl"
                      title="Pushover user key. Set via 'jerry env set PUSHOVER_USER_KEY xxx'.">
                  User key
                </span>
                <span className="ps-row-val ps-ok">set</span>
              </div>
              </>)}
              <div className="ps-actions">
                <button className="ps-test-btn"
                        disabled={testing}
                        onClick={sendTest}
                        title="Send a test push to your phone right now to confirm phone alerts work.">
                  {testing ? "Sending…" : "Send test push"}
                </button>
                {testResult && (
                  <span className={`ps-test-result ${testResult.ok ? "ps-ok" : "ps-err"}`}
                        title={testResult.ok ? "The push was accepted. Check your phone." : `The push was refused: ${testResult.error || testResult.response}`}>
                    {testResult.ok ? "✓ sent · check phone" : `✕ ${testResult.error || "failed"}`}
                  </span>
                )}
              </div>
              <div className="ps-help">
                Roll flag alerts fire when an open short option position has DTE ≤ 7 and |delta| ≥ 0.40. Dedupe window is 12 hours per position so you get reminded once per day, not every poll.
              </div>
            </>
          ) : (
            <>
              <div className="ps-help">
                Free way: install the ntfy app, subscribe to a long private topic name, then add that
                name on Railway (web → Variables) as:
              </div>
              <pre className="ps-code">NTFY_TOPIC = &lt;your private topic name&gt;</pre>
              <div className="ps-help">
                Or Pushover (one-time $5 app): add PUSHOVER_APP_TOKEN and PUSHOVER_USER_KEY the same
                way. Once either is set, this card shows a "Send test push" button.
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

function BrokerImportCard({ apiFetch, positions, setPositions }) {
  const [accountsState, setAccountsState] = useState(null);
  const [selectedHash, setSelectedHash] = useState(null);
  const [brokerPositions, setBrokerPositions] = useState([]);
  const [loadingAccounts, setLoadingAccounts] = useState(false);
  const [loadingPositions, setLoadingPositions] = useState(false);
  const [error, setError] = useState(null);
  const [collapsed, setCollapsed] = useState(true);
  const [lastFetched, setLastFetched] = useState(null);

  const fetchAccounts = async () => {
    if (!apiFetch) return;
    setLoadingAccounts(true);
    setError(null);
    try {
      const j = await okJson(await apiFetch("/api/broker/accounts"));
      setAccountsState(j);
      // Auto-select the first account when only one exists.
      if (j.accounts && j.accounts.length === 1) {
        setSelectedHash(j.accounts[0].hash);
      }
    } catch (e) {
      setError(String(e.message || e));
    } finally {
      setLoadingAccounts(false);
    }
  };

  const still = useStillOn(selectedHash);
  const fetchPositions = async (hash) => {
    if (!apiFetch || !hash) return;
    setLoadingPositions(true);
    setError(null);
    try {
      const j = await okJson(await apiFetch(`/api/broker/positions?account_hash=${encodeURIComponent(hash)}`));
      if (!still()) return;
      if (j.configured === false) throw new Error(j.reason || "Schwab is not signed in");
      setBrokerPositions(Array.isArray(j.positions) ? j.positions : []);
      setLastFetched(new Date());
    } catch (e) {
      if (still()) setError(String(e.message || e));
    } finally {
      if (still()) setLoadingPositions(false);
    }
  };

  useEffect(() => {
    fetchAccounts();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    setBrokerPositions([]); setLastFetched(null);   // the last account's, if any
    if (selectedHash) fetchPositions(selectedHash);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedHash]);

  // Match a broker position to an existing local one. Composite key
  // covers ticker + type + strike + expiration so a long stock at
  // 100 shares does not match a covered call at the same ticker.
  const isAlreadyTracked = (bp) => {
    return positions.some(p => {
      if ((p.ticker || "").toUpperCase() !== (bp.ticker || "").toUpperCase()) return false;
      if (p.type !== bp.type) return false;
      if (p.type === "stock") return true;
      if (Math.abs((p.strike || 0) - (bp.strike || 0)) > 0.01) return false;
      if ((p.expiration || "") !== (bp.expiration || "")) return false;
      return true;
    });
  };

  const importPosition = (bp) => {
    const id = "schwab_" + (bp.schwab_id || Date.now().toString(36));
    // Schwab counts contracts; readPosition stores shares (v5.51).
    const local = window.JournalUtil.readPosition({
      id,
      ticker: bp.ticker,
      type: bp.type,
      strike: bp.strike,
      expiration: bp.expiration,
      qty: bp.qty,
      contracts: bp.contracts,
      entryPrice: bp.entryPrice,
      entryPremium: bp.entryPrice,
      openedAt: new Date().toISOString(),
      entryDate: new Date().toISOString().slice(0, 10),
      closed: false,
      status: "open",
      source: "schwab",
      schwab_id: bp.schwab_id,
      notes: "Imported from Schwab",
    });
    setPositions(prev => {
      // Defensive: skip if already in the list (race condition on
      // double-click).
      if (prev.some(p => p.id === id)) return prev;
      return [local, ...prev];
    });
  };

  const importAll = () => {
    const toImport = brokerPositions.filter(bp => !isAlreadyTracked(bp));
    if (toImport.length === 0) return;
    if (!confirm(`Import ${toImport.length} position${toImport.length === 1 ? "" : "s"} from Schwab into the tracker?`)) return;
    for (const bp of toImport) {
      importPosition(bp);
    }
  };

  const configured = accountsState?.configured;
  const accounts = accountsState?.accounts || [];

  return (
    <div className="card broker-import-card"
         style={{marginBottom: "var(--row-gap)"}}>
      <div className="card-head">
        <div>
          <div className="kicker"
               title="Phase 1 of broker import: read-only fetch from Schwab. You review and click Add on positions you want tracked. Phase 2 will add auto-reconciliation on fills and rolls.">
            Schwab · phase 1 · manual import
          </div>
          <div className="card-title">Broker import</div>
        </div>
        <div style={{display: "flex", gap: 8, alignItems: "center"}}>
          {lastFetched && (
            <div className="muted" style={{fontSize: 11}}
                 title="Time of last fetch from Schwab.">
              Updated {lastFetched.toLocaleTimeString("en-US", {hour: "numeric", minute: "2-digit"})}
            </div>
          )}
          <button className="bi-collapse-btn"
                  onClick={() => setCollapsed(v => !v)}
                  title={collapsed ? "Expand the broker import panel." : "Collapse the panel."}>
            {collapsed ? "Details" : "Hide"}
          </button>
        </div>
      </div>
      {!collapsed && (
        <div className="bi-body">
          {accountsState === null && !error && (
            <div className="muted" style={{fontSize: 12, padding: "8px 0"}}>Loading accounts…</div>
          )}
          {accountsState === null && error && (
            <div className="bi-help">
              <div className="bi-error" role="alert">{error}</div>
              <button className="bi-refresh-btn" style={{marginTop: 8}} disabled={loadingAccounts}
                      onClick={fetchAccounts} title="Ask Schwab for the account list again.">
                Refresh
              </button>
            </div>
          )}
          {accountsState && !configured && (
            <div className="bi-help">
              Schwab is not configured. Run <code>jerry auth</code> from terminal to authenticate, then click Refresh below.
              <button className="bi-refresh-btn"
                      style={{marginTop: 8}}
                      onClick={fetchAccounts}
                      title="Re-check Schwab configuration.">
                Refresh status
              </button>
            </div>
          )}
          {accountsState && configured && accounts.length === 0 && (
            <div className="muted" style={{fontSize: 12, padding: "8px 0"}}>
              No accounts returned by Schwab. Verify your OAuth scope includes account read.
            </div>
          )}
          {accountsState && configured && accounts.length > 0 && (
            <>
              {accounts.length > 1 && (
                <div className="bi-account-picker">
                  <span className="bi-row-lbl"
                        title="Schwab returns one or more linked accounts. Select which one to import positions from.">
                    Account
                  </span>
                  <select className="bi-account-select"
                          value={selectedHash || ""}
                          onChange={e => setSelectedHash(e.target.value)}>
                    <option value="">Select account…</option>
                    {accounts.map(a => (
                      <option key={a.hash} value={a.hash}>
                        Account ending {a.masked}
                      </option>
                    ))}
                  </select>
                </div>
              )}
              {accounts.length === 1 && (
                <div className="muted" style={{fontSize: 11, marginBottom: 8}}>
                  Account ending {accounts[0].masked} (auto-selected, only one linked)
                </div>
              )}
              <div className="bi-actions">
                <button className="bi-refresh-btn"
                        disabled={loadingPositions || !selectedHash}
                        onClick={() => fetchPositions(selectedHash)}
                        title="Re-fetch positions from Schwab. Cached server-side for 60 seconds so back-to-back clicks return the same data.">
                  {loadingPositions ? "Loading…" : "Refresh from broker"}
                </button>
                {brokerPositions.length > 0 && (
                  <button className="bi-import-all-btn"
                          onClick={importAll}
                          title="Add all broker positions to the local tracker that are not already in it. Existing positions are skipped (no duplicates).">
                    Import all new ({brokerPositions.filter(bp => !isAlreadyTracked(bp)).length})
                  </button>
                )}
              </div>
              {error && <div className="bi-error">Error: {error}</div>}
              {brokerPositions.length === 0 && !loadingPositions && lastFetched && (
                <div className="muted" style={{fontSize: 12, padding: "8px 0"}}>
                  Schwab returned 0 positions for this account. If you have open positions, this may indicate the position is in a non-equity, non-option asset class that the dashboard does not yet handle.
                </div>
              )}
              {brokerPositions.length > 0 && (
                <div className="bi-table">
                  <div className="bi-head">
                    <span title="Underlying ticker symbol.">Ticker</span>
                    <span title="Position type. stock = shares, call/put = single-leg option.">Type</span>
                    <span title="Strike for options. Empty for stock.">Strike</span>
                    <span title="Expiration for options. Empty for stock.">Exp</span>
                    <span title="Quantity. Negative = short.">Qty</span>
                    <span title="Average entry price per share.">Avg cost</span>
                    <span title="Status vs local tracker.">Status</span>
                  </div>
                  {brokerPositions.map((bp, i) => {
                    const tracked = isAlreadyTracked(bp);
                    return (
                      <div key={`${bp.ticker}-${bp.type}-${bp.strike || "x"}-${bp.expiration || "x"}-${i}`}
                           className={`bi-row ${tracked ? "bi-row-tracked" : ""}`}
                           title={tracked
                             ? "This position is already in the local tracker. Skipped on import all."
                             : "Click Add to import this position into the local tracker."}>
                        <span className="bi-sym">{bp.ticker}</span>
                        <span>{bp.type}</span>
                        <span>{bp.strike != null ? "$" + bp.strike.toFixed(2) : "—"}</span>
                        <span>{bp.expiration || "—"}</span>
                        <span className={bp.qty < 0 ? "down" : "up"}>{bp.qty}</span>
                        <span>{bp.entryPrice != null ? "$" + bp.entryPrice.toFixed(2) : "—"}</span>
                        <span>
                          {tracked ? (
                            <span className="bi-status-tracked">tracked</span>
                          ) : (
                            <button className="bi-add-btn"
                                    onClick={() => importPosition(bp)}
                                    title="Add this position to the local tracker.">
                              Add
                            </button>
                          )}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
              <div className="bi-help">
                Phase 1 is read-only manual import. Imported positions show <code>source: schwab</code> in their notes. Phase 2 will add auto-reconciliation on fills and rolls.
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

function StrategyReferenceCard() {
  const strategies = window.OptionStrats?.STRATEGIES || [];
  const docs = window.OptionStrats?.STRATEGY_DOCS || {};
  const [query, setQuery] = useState("");
  const [openKey, setOpenKey] = useState(null);
  const [filter, setFilter] = useState("all");  // all | income | speculation | volatility | synthetic | system

  // Only show strategies that have docs (sanity check)
  const items = strategies.filter(s => docs[s.key]);
  const familyOf = (key) => {
    const f = docs[key]?.family || "";
    if (/^income/i.test(f)) return "income";
    if (/^speculation/i.test(f)) return "speculation";
    if (/^volatility/i.test(f)) return "volatility";
    if (/^synthetic/i.test(f)) return "synthetic";
    if (/^system/i.test(f)) return "system";
    return "other";
  };
  const filtered = items.filter(s => {
    const d = docs[s.key];
    const q = query.trim().toLowerCase();
    if (q) {
      const hay = `${s.name} ${s.tag || ""} ${d.family || ""} ${d.summary || ""} ${d.market_view || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    if (filter !== "all" && familyOf(s.key) !== filter) return false;
    return true;
  });

  const families = [
    ["all", "All"],
    ["income", "Income"],
    ["speculation", "Direction"],
    ["volatility", "Volatility"],
    ["synthetic", "Synthetic"],
    ["system", "Systems"],
  ];

  return (
    <div className="sref-modal-body">
      <div className="sref-toolbar">
        <input className="sref-search" type="text"
               placeholder="Search by name, view, family."
               value={query}
               onChange={(e) => setQuery(e.target.value)} />
        <div className="sref-filter">
          {families.map(([k, l]) => (
            <button key={k} className={filter === k ? "active" : ""}
                    onClick={() => setFilter(k)}>{l}</button>
          ))}
        </div>
      </div>
      {filtered.length === 0 && (
        <div className="sref-empty">No strategies match.</div>
      )}
      <div className="sref-grid">
        {filtered.map(s => {
          const d = docs[s.key];
          const isOpen = openKey === s.key;
          return (
            <div key={s.key} className={`sref-tile ${isOpen ? "open" : ""}`}
                 onClick={() => setOpenKey(prev => prev === s.key ? null : s.key)}>
              <div className="sref-tile-head">
                <div className="sref-tile-name">{s.name}</div>
                <div className="sref-tile-fam">{d.family}</div>
              </div>
              <div className="sref-tile-summary">{d.summary}</div>
              {isOpen && (
                <div className="sref-tile-detail" onClick={(e) => e.stopPropagation()}>
                  <div className="sref-row">
                    <span className="sref-lbl">Market view</span>
                    <span className="sref-val">{d.market_view}</span>
                  </div>
                  <div className="sref-row">
                    <span className="sref-lbl">When to use</span>
                    <span className="sref-val">{d.when_to_use}</span>
                  </div>
                  <div className="sref-row">
                    <span className="sref-lbl">Max profit</span>
                    <span className="sref-val">{d.max_profit}</span>
                  </div>
                  <div className="sref-row">
                    <span className="sref-lbl">Max loss</span>
                    <span className="sref-val">{d.max_loss}</span>
                  </div>
                  <div className="sref-row">
                    <span className="sref-lbl">Break-even</span>
                    <span className="sref-val">{d.breakeven}</span>
                  </div>
                  <div className="sref-row">
                    <span className="sref-lbl">Ideal IV</span>
                    <span className="sref-val">{d.ideal_iv}</span>
                  </div>
                  <div className="sref-row">
                    <span className="sref-lbl">Time decay</span>
                    <span className="sref-val">{d.time_decay}</span>
                  </div>
                  <div className="sref-row">
                    <span className="sref-lbl">Assignment</span>
                    <span className="sref-val">{d.assignment}</span>
                  </div>
                  <div className="sref-row sref-row-risk">
                    <span className="sref-lbl">Risks</span>
                    <span className="sref-val">{d.risks}</span>
                  </div>
                </div>
              )}
              {!isOpen && (
                <div className="sref-tile-foot">Tap to read full breakdown</div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ── CSV helpers for the Manage Stocks importer ─────────────────────
// Required columns (case-insensitive, any order): Symbol, Tag, Industry,
// Sector, Weekly. Symbol is mandatory per row; Tag/Industry/Sector may be
// blank; Weekly must be Yes/No (anything else is flagged before import).
const WLM_CSV_COLUMNS = ["Symbol", "Tag", "Industry", "Sector", "Weekly"];

// Minimal RFC-4180-ish CSV parser: handles quoted fields, escaped quotes
// (""), and commas/newlines inside quotes. Returns an array of string rows.
function parseCsv(text) {
  const rows = [];
  let row = [], field = "", inQuotes = false;
  const s = (text || "").replace(/^﻿/, ""); // strip BOM
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (inQuotes) {
      if (c === '"') {
        if (s[i + 1] === '"') { field += '"'; i++; }
        else inQuotes = false;
      } else field += c;
    } else if (c === '"') {
      inQuotes = true;
    } else if (c === ",") {
      row.push(field); field = "";
    } else if (c === "\n" || c === "\r") {
      if (c === "\r" && s[i + 1] === "\n") i++;
      row.push(field); field = "";
      if (row.length > 1 || row[0] !== "") rows.push(row);
      row = [];
    } else field += c;
  }
  if (field !== "" || row.length) { row.push(field); rows.push(row); }
  return rows;
}

// Normalize a Weekly cell to true / false / null(unknown) + a flag for
// "present but not Yes/No" so we can warn before importing.
function normalizeWeekly(raw) {
  const v = (raw || "").trim().toLowerCase();
  if (v === "" ) return { weekly: null, bad: false };
  if (["yes", "y", "true", "1"].includes(v)) return { weekly: true, bad: false };
  if (["no", "n", "false", "0"].includes(v)) return { weekly: false, bad: false };
  return { weekly: null, bad: true };
}

function csvEscape(v) {
  const s = String(v == null ? "" : v);
  return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

// Build the export CSV (same column format) from the current watchlist.
function watchlistToCsv(symbols) {
  const lines = [WLM_CSV_COLUMNS.join(",")];
  for (const s of symbols) {
    lines.push([
      csvEscape(s.symbol),
      csvEscape(s.tag || ""),
      csvEscape(s.industry || ""),
      csvEscape(s.sector || ""),
      csvEscape(s.weekly === true ? "Yes" : s.weekly === false ? "No" : ""),
    ].join(","));
  }
  return lines.join("\r\n");
}

function CsvImportPanel({ data, onImportCsv, onClose }) {
  const [stage, setStage] = useState("pick"); // pick | preview
  const [fileName, setFileName] = useState("");
  const [parsed, setParsed] = useState(null); // {rows, missing, badWeekly, dupes, mode}
  const [mode, setMode] = useState("update"); // update | replace
  const [error, setError] = useState("");
  const fileRef = React.useRef(null);

  const handleFile = (file) => {
    if (!file) return;
    setError(""); setFileName(file.name);
    const reader = new FileReader();
    reader.onload = (e) => {
      try {
        const grid = parseCsv(String(e.target.result || ""));
        if (!grid.length) { setError("The file appears to be empty."); return; }
        const header = grid[0].map(h => h.trim().toLowerCase());
        const idx = {};
        for (const col of WLM_CSV_COLUMNS) idx[col] = header.indexOf(col.toLowerCase());
        const missing = WLM_CSV_COLUMNS.filter(c => idx[c] === -1);
        if (missing.length) {
          setError("Missing required column" + (missing.length > 1 ? "s" : "") +
                   ": " + missing.join(", ") + ". Found: " +
                   grid[0].map(h => h.trim()).filter(Boolean).join(", "));
          return;
        }
        const seen = new Set();
        const rows = [], dupes = [];
        let badWeekly = 0, skippedNoSymbol = 0;
        for (let r = 1; r < grid.length; r++) {
          const cells = grid[r];
          const symbol = (cells[idx.Symbol] || "").trim().toUpperCase();
          if (!symbol) { skippedNoSymbol++; continue; }
          const wk = normalizeWeekly(cells[idx.Weekly]);
          if (wk.bad) badWeekly++;
          if (seen.has(symbol)) { dupes.push(symbol); continue; }
          seen.add(symbol);
          rows.push({
            symbol,
            tag: (cells[idx.Tag] || "").trim(),
            industry: (cells[idx.Industry] || "").trim(),
            sector: (cells[idx.Sector] || "").trim(),
            weekly: wk.weekly,
            weeklyRaw: (cells[idx.Weekly] || "").trim(),
            weeklyBad: wk.bad,
          });
        }
        if (!rows.length) { setError("No valid rows with a Symbol were found."); return; }
        const existing = new Set(data.symbols.map(s => s.symbol));
        const fileSet = new Set(rows.map(r => r.symbol));
        // Exact symbol lists so we can tell the user precisely what changes.
        const addedSyms = rows.filter(r => !existing.has(r.symbol)).map(r => r.symbol);
        const updatedSyms = rows.filter(r => existing.has(r.symbol)).map(r => r.symbol);
        const removedSyms = data.symbols.map(s => s.symbol).filter(s => !fileSet.has(s));
        setParsed({ rows, dupes, badWeekly, skippedNoSymbol,
                    newCount: addedSyms.length, updateCount: updatedSyms.length,
                    addedSyms, updatedSyms, removedSyms });
        setStage("preview");
      } catch (err) {
        setError("Could not read the CSV: " + (err && err.message || err));
      }
    };
    reader.onerror = () => setError("Could not read the file.");
    reader.readAsText(file);
  };

  const doImport = () => {
    const n = onImportCsv(parsed.rows, mode);
    onClose(n);
  };
  // Compact symbol list: show all up to `max`, then "+N more".
  const symList = (arr, max = 40) => (
    arr.length <= max ? arr.join(", ")
      : arr.slice(0, max).join(", ") + ` +${arr.length - max} more`
  );

  return (
    <div className="wlm-csv-panel">
      {stage === "pick" && (
        <div className="wlm-csv-pick">
          <div className="wlm-csv-help">
            Import a CSV with columns <b>Symbol, Tag, Industry, Sector, Weekly</b>.
            Symbols are cleaned (trimmed + uppercased) and de-duplicated.
            Weekly must be <b>Yes</b> or <b>No</b>. Industry &amp; Sector from the
            file become the source of truth across the app.
          </div>
          <input ref={fileRef} type="file" accept=".csv,text/csv"
                 className="wlm-csv-file"
                 onChange={e => handleFile(e.target.files && e.target.files[0])} />
          <div className="wlm-csv-pick-actions">
            <button className="wlm-csv-btn"
                    title="Choose a .csv file from your device"
                    onClick={() => fileRef.current && fileRef.current.click()}>
              Choose CSV file.
            </button>
            <button className="wlm-csv-cancel" onClick={() => onClose(0)}>Cancel</button>
          </div>
          {fileName && <div className="wlm-csv-fname">{fileName}</div>}
          {error && <div className="wlm-csv-error">{error}</div>}
        </div>
      )}
      {stage === "preview" && parsed && (
        <div className="wlm-csv-preview">
          <div className="wlm-csv-summary">
            <b>{parsed.rows.length}</b> valid symbol{parsed.rows.length === 1 ? "" : "s"} in
            <span className="wlm-csv-fname"> {fileName}</span>
            {" — "}{parsed.newCount} new, {parsed.updateCount} already on your list.
          </div>
          {/* Exactly what this import changes — by symbol. */}
          <div className="wlm-csv-changes">
            {parsed.addedSyms.length > 0 && (
              <div className="wlm-csv-change add">
                <b>+ {parsed.addedSyms.length} added:</b> {symList(parsed.addedSyms)}
              </div>
            )}
            {parsed.updatedSyms.length > 0 && (
              <div className="wlm-csv-change upd">
                <b>↻ {parsed.updatedSyms.length} updated:</b> {symList(parsed.updatedSyms)}
              </div>
            )}
            {mode === "replace" && parsed.removedSyms.length > 0 && (
              <div className="wlm-csv-change rem">
                <b>− {parsed.removedSyms.length} removed:</b> {symList(parsed.removedSyms)}
              </div>
            )}
            {mode === "update" && parsed.removedSyms.length > 0 && (
              <div className="wlm-csv-change keep">
                <b>{parsed.removedSyms.length} kept</b> (not in file, left untouched):{" "}
                {symList(parsed.removedSyms)}
              </div>
            )}
          </div>
          {(parsed.badWeekly > 0 || parsed.dupes.length > 0 || parsed.skippedNoSymbol > 0) && (
            <div className="wlm-csv-warn">
              {parsed.badWeekly > 0 && (
                <div>⚠ {parsed.badWeekly} row{parsed.badWeekly === 1 ? "" : "s"} have a Weekly
                  value that isn't Yes/No — those will be imported as blank (unknown).</div>
              )}
              {parsed.dupes.length > 0 && (
                <div>⚠ {parsed.dupes.length} duplicate symbol{parsed.dupes.length === 1 ? "" : "s"} in
                  the file were collapsed: {Array.from(new Set(parsed.dupes)).slice(0, 10).join(", ")}
                  {parsed.dupes.length > 10 ? "…" : ""}.</div>
              )}
              {parsed.skippedNoSymbol > 0 && (
                <div>⚠ {parsed.skippedNoSymbol} row{parsed.skippedNoSymbol === 1 ? "" : "s"} had no
                  Symbol and were skipped.</div>
              )}
            </div>
          )}
          <div className="wlm-csv-table-wrap">
            <table className="wlm-csv-table">
              <thead>
                <tr>
                  <th title="Ticker symbol (cleaned: trimmed + uppercased)">Symbol</th>
                  <th title="Your custom category for grouping this stock">Tag</th>
                  <th title="Industry (becomes source of truth)">Industry</th>
                  <th title="Sector (becomes source of truth)">Sector</th>
                  <th title="Whether weekly options exist (Yes/No)">Weekly</th>
                </tr>
              </thead>
              <tbody>
                {parsed.rows.slice(0, 200).map((r, i) => (
                  <tr key={r.symbol + i}>
                    <td className="wlm-csv-sym">{r.symbol}</td>
                    <td>{r.tag || <span className="wlm-csv-blank">—</span>}</td>
                    <td>{r.industry || <span className="wlm-csv-blank">—</span>}</td>
                    <td>{r.sector || <span className="wlm-csv-blank">—</span>}</td>
                    <td className={r.weeklyBad ? "wlm-csv-badwk" : ""}>
                      {r.weekly === true ? "Yes" : r.weekly === false ? "No"
                        : r.weeklyBad ? (r.weeklyRaw + " ⚠") : <span className="wlm-csv-blank">—</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {parsed.rows.length > 200 && (
              <div className="wlm-csv-more">…and {parsed.rows.length - 200} more (all will be imported).</div>
            )}
          </div>
          <div className="wlm-csv-mode">
            <label title="Refresh matching symbols and add new ones; keep symbols not in the file">
              <input type="radio" name="wlm-csv-mode" checked={mode === "update"}
                     onChange={() => setMode("update")} />
              Update &amp; add <span className="wlm-csv-mode-note">(keep symbols not in the file)</span>
            </label>
            <label title="Make the watchlist exactly the imported list; symbols not in the file are removed">
              <input type="radio" name="wlm-csv-mode" checked={mode === "replace"}
                     onChange={() => setMode("replace")} />
              Replace all <span className="wlm-csv-mode-note">(remove symbols not in the file)</span>
            </label>
          </div>
          {mode === "replace" && parsed.removedSyms.length > 0 && (
            <div className="wlm-csv-warn">
              ⚠ Replace will remove {parsed.removedSyms.length} symbol
              {parsed.removedSyms.length === 1 ? "" : "s"} currently on your watchlist
              that aren't in this file: <b>{symList(parsed.removedSyms)}</b>
            </div>
          )}
          <div className="wlm-csv-actions">
            <button className="wlm-csv-btn wlm-csv-confirm" onClick={doImport}
                    title={mode === "replace" ? "Replace your watchlist with this file" : "Merge this file into your watchlist"}>
              {mode === "replace" ? "Replace watchlist" : "Import"} ({parsed.rows.length})
            </button>
            <button className="wlm-csv-cancel" onClick={() => { setStage("pick"); setParsed(null); }}>
              Back
            </button>
            <button className="wlm-csv-cancel" onClick={() => onClose(0)}>Cancel</button>
          </div>
        </div>
      )}
    </div>
  );
}

function WatchlistManager({ data, onAdd, onRemove, onToggleStar, onUpdate, onBulkAdd, onImportCsv, onSwitchTicker }) {
  const [search, setSearch] = useState("");
  const [tagFilter, setTagFilter] = useState(null);
  const [bulkText, setBulkText] = useState("");
  const [bulkOpen, setBulkOpen] = useState(false);
  const [editing, setEditing] = useState(null); // symbol being edited
  const [sortBy, setSortBy] = useState("starred"); // starred | symbol | added
  const [csvOpen, setCsvOpen] = useState(false);
  const [importMsg, setImportMsg] = useState("");
  const exportCsv = () => {
    const csv = watchlistToCsv(
      [...data.symbols].sort((a, b) => a.symbol.localeCompare(b.symbol)));
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "watchlist.csv";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const [catFilter, setCatFilter] = useState(""); // CSV "Tag" category filter
  // Derived: all unique free-form tags with counts
  const allTags = useMemo(() => {
    const counts = {};
    for (const s of data.symbols) {
      for (const t of (s.tags || [])) counts[t] = (counts[t] || 0) + 1;
    }
    return Object.entries(counts).sort((a, b) => b[1] - a[1]);
  }, [data.symbols]);
  // Derived: all unique CSV categories (the first-class "Tag" field)
  const allCats = useMemo(() => {
    const set = new Set();
    for (const s of data.symbols) if (s.tag) set.add(s.tag);
    return Array.from(set).sort((a, b) => a.localeCompare(b));
  }, [data.symbols]);
  // Filtered + sorted view
  const visible = useMemo(() => {
    const q = search.trim().toUpperCase();
    let rows = data.symbols.filter(s => {
      if (q && !s.symbol.includes(q)
            && !(s.notes || "").toUpperCase().includes(q)
            && !(s.tag || "").toUpperCase().includes(q)
            && !(s.sector || "").toUpperCase().includes(q)
            && !(s.industry || "").toUpperCase().includes(q)
            && !(s.tags || []).some(t => t.toUpperCase().includes(q))) {
        return false;
      }
      if (tagFilter && !(s.tags || []).includes(tagFilter)) return false;
      if (catFilter && (s.tag || "") !== catFilter) return false;
      return true;
    });
    if (sortBy === "starred") {
      rows.sort((a, b) => (b.starred ? 1 : 0) - (a.starred ? 1 : 0)
        || a.symbol.localeCompare(b.symbol));
    } else if (sortBy === "symbol") {
      rows.sort((a, b) => a.symbol.localeCompare(b.symbol));
    } else if (sortBy === "added") {
      rows.sort((a, b) => (b.added_at || 0) - (a.added_at || 0));
    } else if (sortBy === "tag") {
      rows.sort((a, b) => (a.tag || "~").localeCompare(b.tag || "~")
        || a.symbol.localeCompare(b.symbol));
    }
    return rows;
  }, [data.symbols, search, tagFilter, catFilter, sortBy]);
  return (
    <div className="wlm-body">
      {/* Toolbar */}
      <div className="wlm-toolbar">
        <input className="wlm-search" type="text"
               placeholder="Search symbol, tag, or note."
               value={search}
               onChange={e => setSearch(e.target.value)} />
        <select className="wlm-sort" value={sortBy}
                onChange={e => setSortBy(e.target.value)}
                title="Sort">
          <option value="starred">★ Starred first</option>
          <option value="symbol">A-Z</option>
          <option value="added">Recently added</option>
          <option value="tag">By tag</option>
        </select>
        {allCats.length > 0 && (
          <select className="wlm-sort" value={catFilter}
                  onChange={e => setCatFilter(e.target.value)}
                  title="Filter by your Tag (category)">
            <option value="">All tags</option>
            {allCats.map(c => <option key={c} value={c}>{c}</option>)}
          </select>
        )}
        <button className={`wlm-bulk-toggle${bulkOpen ? " active" : ""}`}
                onClick={() => setBulkOpen(o => !o)}
                title="Paste many tickers at once">
          {bulkOpen ? "Close bulk add" : "+ Bulk add"}
        </button>
        <button className={`wlm-bulk-toggle${csvOpen ? " active" : ""}`}
                onClick={() => { setCsvOpen(o => !o); setImportMsg(""); }}
                title="Import a stock list from a CSV (Symbol, Tag, Industry, Sector, Weekly)">
          {csvOpen ? "Close import" : "⇪ Import CSV"}
        </button>
        <button className="wlm-bulk-toggle"
                onClick={exportCsv}
                title="Download your current list as a CSV you can edit and re-import">
          ⇩ Export CSV
        </button>
      </div>
      {/* CSV import panel */}
      {csvOpen && (
        <CsvImportPanel
          data={data}
          onImportCsv={onImportCsv}
          onClose={(n) => {
            setCsvOpen(false);
            if (n > 0) setImportMsg(`Imported ${n} symbol${n === 1 ? "" : "s"} from CSV.`);
          }}
        />
      )}
      {importMsg && <div className="wlm-csv-done">{importMsg}</div>}
      {/* Tag filter chips */}
      {allTags.length > 0 && (
        <div className="wlm-tags-row">
          <button className={`wlm-tag-chip${!tagFilter ? " active" : ""}`}
                  onClick={() => setTagFilter(null)}>
            All ({data.symbols.length})
          </button>
          {allTags.map(([t, n]) => (
            <button key={t}
                    className={`wlm-tag-chip${tagFilter === t ? " active" : ""}`}
                    onClick={() => setTagFilter(tagFilter === t ? null : t)}>
              {t} ({n})
            </button>
          ))}
        </div>
      )}
      {/* Bulk add panel */}
      {bulkOpen && (
        <div className="wlm-bulk-panel">
          <textarea className="wlm-bulk-input"
                    rows={4}
                    placeholder="Paste tickers separated by commas, spaces, or new lines.&#10;Example: AAPL, NVDA, MSFT, AMD&#10;Or one per line:&#10;TSLA&#10;META"
                    value={bulkText}
                    onChange={e => setBulkText(e.target.value)} />
          <div className="wlm-bulk-actions">
            <button className="wlm-bulk-add"
                    onClick={() => {
                      const n = onBulkAdd(bulkText);
                      if (n > 0) {
                        setBulkText("");
                        setBulkOpen(false);
                      }
                    }}>
              Add to watchlist
            </button>
          </div>
        </div>
      )}
      {/* Quick add single */}
      <QuickAddRow onAdd={(s) => onAdd(s)} />
      {/* Symbol list */}
      <div className="wlm-list">
        {visible.length === 0 && (
          <div className="wlm-empty">
            {data.symbols.length === 0
              ? "Watchlist is empty. Add symbols above."
              : "No matches for current filters."}
          </div>
        )}
        {visible.map(s => (
          <WatchlistRow
            key={s.symbol}
            entry={s}
            isEditing={editing === s.symbol}
            onSwitchTicker={onSwitchTicker}
            onToggleStar={() => onToggleStar(s.symbol)}
            onRemove={() => onRemove(s.symbol)}
            onEdit={() => setEditing(s.symbol)}
            onCloseEdit={() => setEditing(null)}
            onUpdate={(patch) => onUpdate(s.symbol, patch)}
          />
        ))}
      </div>
    </div>
  );
}

function QuickAddRow({ onAdd }) {
  const [val, setVal] = useState("");
  const submit = () => {
    if (!val.trim()) return;
    onAdd(val);
    setVal("");
  };
  return (
    <div className="wlm-quick-add">
      <input type="text" className="wlm-quick-input"
             placeholder="Add a symbol."
             value={val}
             onChange={e => setVal(e.target.value)}
             onKeyDown={e => { if (e.key === "Enter") submit(); }} />
      <button className="wlm-quick-btn" onClick={submit}>Add</button>
    </div>
  );
}

function WatchlistRow({ entry, isEditing, onSwitchTicker, onToggleStar, onRemove, onEdit, onCloseEdit, onUpdate }) {
  const [tagsInput, setTagsInput] = useState((entry.tags || []).join(", "));
  const [notesInput, setNotesInput] = useState(entry.notes || "");
  const [strategyInput, setStrategyInput] = useState(entry.preferred_strategy || "");
  const [tagInput, setTagInput] = useState(entry.tag || "");
  const [sectorInput, setSectorInput] = useState(entry.sector || "");
  const [industryInput, setIndustryInput] = useState(entry.industry || "");
  const [weeklyInput, setWeeklyInput] = useState(
    entry.weekly === true ? "Yes" : entry.weekly === false ? "No" : "");
  // Reset local state when entering edit mode
  useEffect(() => {
    if (isEditing) {
      setTagsInput((entry.tags || []).join(", "));
      setNotesInput(entry.notes || "");
      setStrategyInput(entry.preferred_strategy || "");
      setTagInput(entry.tag || "");
      setSectorInput(entry.sector || "");
      setIndustryInput(entry.industry || "");
      setWeeklyInput(entry.weekly === true ? "Yes" : entry.weekly === false ? "No" : "");
    }
  }, [isEditing, entry.symbol]);
  const saveEdits = () => {
    const tags = tagsInput.split(/[,;\n]/)
      .map(t => t.trim().toLowerCase())
      .filter(t => t && t.length <= 32);
    onUpdate({
      tags: Array.from(new Set(tags)),
      notes: notesInput.slice(0, 500),
      preferred_strategy: strategyInput.trim() || null,
      tag: tagInput.trim().slice(0, 40),
      sector: sectorInput.trim().slice(0, 80),
      industry: industryInput.trim().slice(0, 80),
      weekly: weeklyInput === "Yes" ? true : weeklyInput === "No" ? false : null,
    });
    onCloseEdit();
  };
  const STRATEGY_OPTIONS = [
    { value: "", label: "(none)" },
    { value: "covered_call", label: "Covered Call" },
    { value: "cash_secured_put", label: "Cash-Secured Put" },
    { value: "short_strangle", label: "Short Strangle" },
    { value: "iron_condor", label: "Iron Condor" },
    { value: "bull_put_spread", label: "Bull Put Spread" },
    { value: "jade_lizard", label: "Jade Lizard" },
    { value: "wheel", label: "Wheel" },
  ];
  return (
    <div className={`wlm-row${entry.starred ? " starred" : ""}${isEditing ? " editing" : ""}`}>
      <div className="wlm-row-main">
        <button className={`wlm-star-btn${entry.starred ? " on" : ""}`}
                onClick={onToggleStar}
                title={entry.starred ? "Unstar" : "Star (pin to sidebar)"}>
          {entry.starred ? "★" : "☆"}
        </button>
        <button className="wlm-sym-btn" onClick={() => onSwitchTicker(entry.symbol)}
                title="Switch dashboard to this ticker">
          {entry.symbol}
        </button>
        <div className="wlm-row-meta">
          {entry.tag && (
            <span className="wlm-cat-pill" title="Your category (from CSV import)">{entry.tag}</span>
          )}
          {entry.weekly === true && (
            <span className="wlm-wk-pill" title="Has weekly options">Wk</span>
          )}
          {entry.sector && (
            <span className="wlm-sec-pill" title={"Sector: " + entry.sector}>{entry.sector}</span>
          )}
          {entry.industry && (
            <span className="wlm-ind-pill" title={"Industry: " + entry.industry}>{entry.industry}</span>
          )}
          {(entry.tags || []).map(t => (
            <span key={t} className="wlm-tag-pill">{t}</span>
          ))}
          {entry.preferred_strategy && (
            <span className="wlm-strategy-pill">{entry.preferred_strategy.replace(/_/g, " ")}</span>
          )}
          {entry.notes && (
            <span className="wlm-note-snip" title={entry.notes}>
              {entry.notes.length > 40 ? entry.notes.slice(0, 40) + "." : entry.notes}
            </span>
          )}
        </div>
        <div className="wlm-row-actions">
          <button className="wlm-edit-btn" onClick={isEditing ? onCloseEdit : onEdit}>
            {isEditing ? "Cancel" : "Edit"}
          </button>
          <button className="wlm-del-btn" onClick={onRemove} title="Remove from watchlist">×</button>
        </div>
      </div>
      {isEditing && (
        <div className="wlm-edit-panel">
          <div className="wlm-edit-row">
            <label title="Your custom category for grouping this stock">Tag</label>
            <input type="text" value={tagInput} maxLength={40}
                   placeholder="Your category, e.g. Core, Swing, AI"
                   onChange={e => setTagInput(e.target.value)} />
          </div>
          <div className="wlm-edit-row">
            <label title="Whether weekly options exist (source of truth)">Weekly</label>
            <select value={weeklyInput} onChange={e => setWeeklyInput(e.target.value)}>
              <option value="">(unknown)</option>
              <option value="Yes">Yes</option>
              <option value="No">No</option>
            </select>
          </div>
          <div className="wlm-edit-row">
            <label title="Sector (overrides external data across the app)">Sector</label>
            <input type="text" value={sectorInput} maxLength={80}
                   placeholder="e.g. Technology"
                   onChange={e => setSectorInput(e.target.value)} />
          </div>
          <div className="wlm-edit-row">
            <label title="Industry (overrides external data across the app)">Industry</label>
            <input type="text" value={industryInput} maxLength={80}
                   placeholder="e.g. Semiconductors"
                   onChange={e => setIndustryInput(e.target.value)} />
          </div>
          <div className="wlm-edit-row">
            <label title="Free-form labels for filtering (comma-separated)">Tags</label>
            <input type="text" value={tagsInput}
                   placeholder="comma-separated. e.g. semis, mega-cap, earnings-soon"
                   onChange={e => setTagsInput(e.target.value)} />
          </div>
          <div className="wlm-edit-row">
            <label>Strategy</label>
            <select value={strategyInput}
                    onChange={e => setStrategyInput(e.target.value)}>
              {STRATEGY_OPTIONS.map(o => (
                <option key={o.value} value={o.value}>{o.label}</option>
              ))}
            </select>
          </div>
          <div className="wlm-edit-row">
            <label>Notes</label>
            <textarea value={notesInput}
                      rows={2}
                      maxLength={500}
                      placeholder="Personal notes, conviction context, recent observations."
                      onChange={e => setNotesInput(e.target.value)} />
          </div>
          <div className="wlm-edit-actions">
            <button className="wlm-save-btn" onClick={saveEdits}>Save</button>
          </div>
        </div>
      )}
    </div>
  );
}

function FlashOnChange({ value, className = "", children }) {
  const [flash, setFlash] = React.useState(null);
  const prev = React.useRef(value);
  React.useEffect(() => {
    if (prev.current !== value && prev.current != null) {
      setFlash(value > prev.current ? "up" : "down");
      const t = setTimeout(() => setFlash(null), 600);
      prev.current = value;
      return () => clearTimeout(t);
    }
    prev.current = value;
  }, [value]);
  return (
    <span className={`${className}${flash ? ` price-flash-${flash}` : ""}`}>
      {children}
    </span>
  );
}

function SortableTh({ label, sortKey, current, onSort, className = "" }) {
  const isActive = current && current.key === sortKey;
  const arrow = !isActive ? "" : current.dir === "desc" ? " ▾" : " ▴";
  return (
    <th className={`${className} sortable-th${isActive ? " active" : ""}`}
        onClick={() => onSort(sortKey)}>
      <span>{label}{arrow}</span>
    </th>
  );
}

function PercentCalc({ activeTicker, livePrice, accentColor }) {
  const STORAGE_KEY = "weeklyOptionsTimer.calc.v1";
  const persisted = (() => {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch { return null; }
  })();
  const [open, setOpen] = useState(persisted?.open ?? false);
  const [fromOverride, setFromOverride] = useState(""); // empty = auto from livePrice
  // Mode: "p2p" = price-to-percent (enter target price → see % move).
  //       "pct2p" = percent-to-price (enter % → see target price).
  // Both modes share the FROM input. Persisted so the user's preferred
  // mode survives reloads.
  const [mode, setMode] = useState(persisted?.mode || "p2p");
  const [rows, setRows] = useState(persisted?.rows ?? [{ id: 1, value: "" }]);
  const [pctRows, setPctRows] = useState(persisted?.pctRows ?? [{ id: 1, value: "" }]);
  const nextIdRef = useRef(persisted?.rows?.length ? Math.max(...persisted.rows.map(r => r.id)) + 1 : 2);
  const nextPctIdRef = useRef(persisted?.pctRows?.length ? Math.max(...persisted.pctRows.map(r => r.id)) + 1 : 2);

  // Persist
  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({ open, mode, rows, pctRows }));
    } catch {}
  }, [open, mode, rows, pctRows]);

  // The "from" price: explicit user input wins, else live price
  const fromNum = (() => {
    if (fromOverride.trim() !== "") {
      const n = parseFloat(fromOverride);
      return isFinite(n) ? n : null;
    }
    return livePrice ?? null;
  })();

  const addRow = () => {
    setRows(prev => [...prev, { id: nextIdRef.current++, value: "" }]);
  };
  const updateRow = (id, value) => {
    setRows(prev => prev.map(r => r.id === id ? { ...r, value } : r));
  };
  const removeRow = (id) => {
    setRows(prev => prev.length > 1 ? prev.filter(r => r.id !== id) : prev);
  };
  const addPctRow = () => {
    setPctRows(prev => [...prev, { id: nextPctIdRef.current++, value: "" }]);
  };
  const updatePctRow = (id, value) => {
    setPctRows(prev => prev.map(r => r.id === id ? { ...r, value } : r));
  };
  const removePctRow = (id) => {
    setPctRows(prev => prev.length > 1 ? prev.filter(r => r.id !== id) : prev);
  };

  // p2p: target price → % move + $ diff
  const calc = (toStr) => {
    const to = parseFloat(toStr);
    if (!isFinite(to) || fromNum == null || fromNum <= 0) return null;
    const diff = to - fromNum;
    const pct = (diff / fromNum) * 100;
    return { diff, pct };
  };

  // pct2p: % move → target price + $ diff
  const calcPct = (pctStr) => {
    const pct = parseFloat(pctStr);
    if (!isFinite(pct) || fromNum == null || fromNum <= 0) return null;
    const diff = fromNum * (pct / 100);
    const to = fromNum + diff;
    return { diff, to };
  };

  return (
    <>
      <button
        className={`pcalc-tab${open ? " pcalc-tab-open" : ""}`}
        onClick={() => setOpen(o => !o)}
        title={open ? "Hide % calculator" : "Show % calculator"}>
        {open ? "✕" : "%"}
      </button>
      <aside className={`pcalc-panel${open ? " pcalc-panel-open" : ""}`}
             aria-hidden={!open}>
        <div className="pcalc-head">
          <div className="pcalc-title">Percent calculator</div>
          <div className="pcalc-sub">{mode === "p2p" ? "Price → percent" : "Percent → price"}</div>
          <div className="pcalc-mode-toggle" title="Switch direction">
            <button className={mode === "p2p" ? "active" : ""}
                    onClick={() => setMode("p2p")}
                    title="Enter a target price, see the percent move from FROM">$ → %</button>
            <button className={mode === "pct2p" ? "active" : ""}
                    onClick={() => setMode("pct2p")}
                    title="Enter a percent, see the target price">% → $</button>
          </div>
        </div>
        <div className="pcalc-body">
          <div className="pcalc-from-row">
            <div className="pcalc-label">FROM</div>
            <div className="pcalc-from-input-wrap">
              <span className="pcalc-currency">$</span>
              <input
                type="text"
                inputMode="decimal"
                className="pcalc-from-input"
                value={fromOverride}
                placeholder={livePrice != null ? livePrice.toFixed(2) : "—"}
                onChange={e => setFromOverride(e.target.value)} />
              {fromOverride !== "" && (
                <button className="pcalc-clear-btn"
                        onClick={() => setFromOverride("")}
                        title="Reset to live price">↺</button>
              )}
            </div>
            <div className="pcalc-from-meta">
              {fromOverride === "" && livePrice != null
                ? `live · ${activeTicker || "—"}`
                : fromOverride !== ""
                  ? "manual"
                  : "no live price"}
            </div>
          </div>
          <div className="pcalc-divider" />
          {mode === "p2p" ? (
            <div className="pcalc-to-section">
              <div className="pcalc-label">TO ($)</div>
              {rows.map((row) => {
                const result = calc(row.value);
                return (
                  <div key={row.id} className="pcalc-to-row">
                    <div className="pcalc-to-input-wrap">
                      <span className="pcalc-currency">$</span>
                      <input
                        type="text"
                        inputMode="decimal"
                        className="pcalc-to-input"
                        value={row.value}
                        placeholder="0.00"
                        onChange={e => updateRow(row.id, e.target.value)} />
                    </div>
                    <div className="pcalc-result">
                      {result ? (
                        <>
                          <div className={`pcalc-pct ${result.pct >= 0 ? "up" : "down"}`}>
                            {result.pct >= 0 ? "+" : ""}{result.pct.toFixed(2)}%
                          </div>
                          <div className={`pcalc-dollar ${result.diff >= 0 ? "up" : "down"}`}>
                            {result.diff >= 0 ? "+" : ""}${result.diff.toFixed(2)}
                          </div>
                        </>
                      ) : (
                        <div className="pcalc-empty-result">—</div>
                      )}
                    </div>
                    {rows.length > 1 && (
                      <button className="pcalc-remove-btn"
                              onClick={() => removeRow(row.id)}
                              title="Remove row">×</button>
                    )}
                  </div>
                );
              })}
              <button className="pcalc-add-btn" onClick={addRow}>+ Add row</button>
            </div>
          ) : (
            <div className="pcalc-to-section">
              <div className="pcalc-label">TO (%)</div>
              {pctRows.map((row) => {
                const result = calcPct(row.value);
                return (
                  <div key={row.id} className="pcalc-to-row">
                    <div className="pcalc-to-input-wrap">
                      <input
                        type="text"
                        inputMode="decimal"
                        className="pcalc-to-input"
                        value={row.value}
                        placeholder="0.00"
                        onChange={e => updatePctRow(row.id, e.target.value)} />
                      <span className="pcalc-currency pcalc-pct-suffix">%</span>
                    </div>
                    <div className="pcalc-result">
                      {result ? (
                        <>
                          <div className={`pcalc-pct ${result.to >= fromNum ? "up" : "down"}`}>
                            ${result.to.toFixed(2)}
                          </div>
                          <div className={`pcalc-dollar ${result.diff >= 0 ? "up" : "down"}`}>
                            {result.diff >= 0 ? "+" : ""}${result.diff.toFixed(2)}
                          </div>
                        </>
                      ) : (
                        <div className="pcalc-empty-result">—</div>
                      )}
                    </div>
                    {pctRows.length > 1 && (
                      <button className="pcalc-remove-btn"
                              onClick={() => removePctRow(row.id)}
                              title="Remove row">×</button>
                    )}
                  </div>
                );
              })}
              <button className="pcalc-add-btn" onClick={addPctRow}>+ Add row</button>
            </div>
          )}
        </div>
      </aside>
    </>
  );
}

function RollManagerCard({ ticker, positions, currentPrice, livePrice, apiFetch, uwHealth }) {
  const [quotes, setQuotes] = useState({}); // key: "exp|strike" -> {mid, delta, ...}
  const [loading, setLoading] = useState(false);
  // UW flow context — used to color roll suggestions with current flow read.
  const [flowScore, setFlowScore] = useState(null);
  // Clear stale flow score the moment ticker changes — the fetch
  // below will repopulate. Without this, the previous ticker's
  // flow read briefly bleeds into the new ticker's view.
  useEffect(() => { setFlowScore(null); }, [ticker]);
  // Latest price via ref so the fetch URL stays current WITHOUT making
  // currentPrice an effect dependency (which refetched on every 5s quote tick).
  const flowPriceRef = React.useRef(currentPrice);
  flowPriceRef.current = currentPrice;
  useEffect(() => {
    if (!ticker || !uwHealth?.connected) {
      setFlowScore(null);
      return;
    }
    let cancelled = false;
    const load = async () => {
      try {
        const r = await apiFetch(`/api/uw/flow_score?symbol=${encodeURIComponent(ticker)}&price=${flowPriceRef.current || 0}`);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const j = await r.json();
        if (!cancelled) setFlowScore(j);
      } catch {}
    };
    load();
    const id = setInterval(() => { if (!document.hidden) load(); }, 60000);
    return () => { cancelled = true; clearInterval(id); };
  }, [ticker, uwHealth?.connected]);

  // Active short calls on the displayed ticker, from every screen that saves
  // one (v5.51). Quantities are in shares, so dollars are price times shares.
  const shortCalls = (positions || [])
    .filter(p => p.status === "open" && p.ticker === ticker)
    .flatMap(p => window.JournalUtil.positionLegs(p)
      .filter(l => l.type === "call" && l.qty < 0 && l.expiration)
      .map(l => ({ ...l, positionId: p.id, shares: -l.qty })));
  // "+$12", "−$12"
  const money = (v) => `${v < 0 ? "−" : "+"}$${Math.abs(v).toFixed(0)}`;

  // Fetch current quote for each short call + roll candidates.
  useEffect(() => {
    if (!shortCalls.length) return;
    let cancelled = false;
    (async () => {
      setLoading(true);
      const next = {};
      // v5.51: the body is read now. This used to look for `found` on the
      // Response itself, so no quote ever arrived.
      const quote = async (exp, strike) => {
        const k = `${exp}|${strike}`;
        if (next[k] || cancelled) return;
        try {
          const r = await apiFetch(`/api/option_quote?symbol=${encodeURIComponent(ticker)}&exp=${exp}&strike=${strike}&type=call`);
          const q = r.ok ? await r.json() : null;
          if (q && q.found && q.mid > 0) next[k] = q;
        } catch {}
      };
      for (const sc of shortCalls) {
        // Current short call value
        await quote(sc.expiration, sc.strike);
        // Same strike +1wk, $5 higher +1wk, $10 higher +1wk
        for (const sk of [sc.strike, sc.strike + 5, sc.strike + 10]) await quote(weeklyExpiryAfter(sc.expiration, 1), sk);
        // v1.16: 4-week roll-out at same strike for the P/L modeling card.
        await quote(weeklyExpiryAfter(sc.expiration, 4), sc.strike);
      }
      if (!cancelled) {
        setQuotes(next);
        setLoading(false);
      }
    })();
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ticker, JSON.stringify(shortCalls.map(s => `${s.expiration}|${s.strike}`))]);

  if (!shortCalls.length) return null;
  const live = livePrice ?? currentPrice;

  return (
    <div className="card roll-manager">
      <div className="card-head">
        <div>
          <div className="kicker">Active short calls · roll choices</div>
          <div className="card-title">Roll Manager{loading && <span className="muted" style={{fontSize: 12, marginLeft: 8}}>fetching quotes…</span>}</div>
        </div>
      </div>
      {/* UW flow context — surfaces the read above the roll list so
          rolling decisions are made WITH flow awareness, not blind. */}
      {uwHealth?.connected && flowScore?.data_available && (() => {
        // Decide what flow says about rolling. The most dangerous case
        // is bullish flow targeting strikes ABOVE the short — that
        // means rolling same strike (or only slightly higher) is
        // walking into the targeted zone.
        const cls = flowScore.cc_risk >= 70 ? "verdict-avoid"
          : flowScore.cc_risk >= 50 ? "verdict-partial"
          : flowScore.bearish >= 60 ? "verdict-partial"
          : "verdict-sell";
        let line = "";
        if (flowScore.cc_risk >= 70 && flowScore.bullish >= 70) {
          line = `Bullish flow is targeting strikes above current. Don't roll same strike — the next-week strike has heavy call buying. Consider rolling further OTM or letting assignment play out.`;
        } else if (flowScore.cc_risk >= 60) {
          line = `Some bullish flow above current strike. If rolling, push further OTM than usual.`;
        } else if (flowScore.bearish >= 70) {
          line = `Heavy put flow. Same-strike roll may collect rich premium, but watch downside.`;
        } else if (flowScore.bullish < 40 && flowScore.bearish < 40) {
          line = `Flow is quiet. Standard roll logic applies.`;
        } else if (flowScore.overall < 45) {
          line = `Flow leaning bearish. Same-strike roll likely safer than usual.`;
        } else {
          line = flowScore.reason;
        }
        return (
          <div className={`roll-flow-context flow-verdict ${cls}`}>
            <div className="flow-verdict-label" title="Unusual Whales flow read for the active ticker. Drives roll-decision context.">
              UW FLOW · {flowScore.verdict}
            </div>
            <div className="flow-verdict-reason">{line}</div>
          </div>
        );
      })()}
      <div className="roll-list">
        {shortCalls.map((sc, i) => {
          const k = `${sc.expiration}|${sc.strike}`;
          const q = quotes[k];
          const currentMid = q?.mid ?? null;
          const entryCredit = sc.premium;   // null when none was saved
          const currentPL = currentMid != null && entryCredit != null ? (entryCredit - currentMid) * sc.shares : null;
          const intrinsic = live > sc.strike ? Math.max(0, live - sc.strike) : 0;
          const extrinsic = currentMid != null ? Math.max(0, currentMid - intrinsic) : null;
          const dte = Math.max(0, daysUntil(sc.expiration));
          const itm = live > sc.strike;

          // Roll choices
          const nextWeek = weeklyExpiryAfter(sc.expiration, 1);
          const nextWeekLabel = (() => {
            try {
              const d = new Date(nextWeek + "T12:00:00");
              return d.toLocaleDateString("en-US", {month: "short", day: "numeric"});
            } catch { return nextWeek; }
          })();
          const buildChoice = (label, strike) => {
            const rk = `${nextWeek}|${strike}`;
            const r = quotes[rk];
            if (!r || currentMid == null) {
              return { label, strike, exp: nextWeekLabel, netCredit: null, available: false };
            }
            // Roll = buy back current short + sell new short
            // Net credit = new mid - current mid (positive = credit, negative = debit)
            const netCredit = r.mid - currentMid;
            return {
              label,
              strike,
              exp: nextWeekLabel,
              netCredit: netCredit * sc.shares,
              netCreditPerShare: netCredit,
              newDelta: r.delta,
              available: true,
            };
          };
          const choices = [
            buildChoice("Same strike", sc.strike),
            buildChoice("+$5 strike", sc.strike + 5),
            buildChoice("+$10 strike", sc.strike + 10),
          ];
          const buyback = currentMid != null ? -currentMid * sc.shares : null;

          return (
            <div className="roll-item" key={`${sc.positionId}-${i}`}>
              <div className="roll-head">
                <div className="roll-strike">
                  <span className="roll-qty">{sc.shares / 100}x</span>
                  <span className={itm ? "roll-strike-itm" : ""}>${sc.strike.toFixed(2)} call</span>
                  <span className="muted"> · {sc.expiration}</span>
                  {dte != null && <span className="roll-dte">{dte}d</span>}
                  {itm && <span className="roll-itm-badge">ITM</span>}
                </div>
                <div className="roll-pl">
                  {currentPL != null && (
                    <span className={currentPL >= 0 ? "up" : "down"}>{money(currentPL)}</span>
                  )}
                </div>
              </div>
              <div className="roll-stats">
                <span><span className="muted">Entry</span> <b>{entryCredit != null ? "$" + entryCredit.toFixed(2) : "—"}</b></span>
                <span><span className="muted">Now</span> <b>{currentMid != null ? "$" + currentMid.toFixed(2) : "—"}</b></span>
                <span><span className="muted">Intrinsic</span> <b>${intrinsic.toFixed(2)}</b></span>
                <span><span className="muted">Extrinsic</span> <b>{extrinsic != null ? "$" + extrinsic.toFixed(2) : "—"}</b></span>
                {q?.delta != null && <span><span className="muted">Δ</span> <b>{q.delta.toFixed(2)}</b></span>}
              </div>
              <div className="roll-choices">
                {choices.map((c, j) => (
                  <div key={j} className={`roll-choice${c.available ? "" : " unavailable"}`}>
                    <div className="roll-choice-label">Roll {c.label} → {c.exp}</div>
                    <div className="roll-choice-strike">${c.strike.toFixed(2)}</div>
                    {c.available ? (
                      <>
                        <div className={`roll-choice-credit ${c.netCredit >= 0 ? "up" : "down"}`}>{money(c.netCredit)}</div>
                        <div className="muted" style={{fontSize: 10.5}}>
                          {c.netCredit >= 0 ? "credit" : "debit"} · Δ {c.newDelta != null ? c.newDelta.toFixed(2) : "—"}
                        </div>
                      </>
                    ) : (
                      <div className="muted" style={{fontSize: 11}}>quote unavailable</div>
                    )}
                  </div>
                ))}
                <div className="roll-choice">
                  <div className="roll-choice-label">Buy back · close</div>
                  <div className="roll-choice-strike">—</div>
                  {buyback != null ? (
                    <>
                      <div className="roll-choice-credit down">{money(buyback)}</div>
                      <div className="muted" style={{fontSize: 10.5}}>cost to close</div>
                    </>
                  ) : (
                    <div className="muted" style={{fontSize: 11}}>—</div>
                  )}
                </div>
              </div>

              {/* ─── Roll P/L modeling (v1.16) ─────────────────────
                  Four side-by-side scenarios so the user can decide
                  what to do with this short call. Each scenario
                  shows the dollar P/L outcome at expiration plus
                  any reasoning notes. */}
              {(() => {
                const fourWeek = weeklyExpiryAfter(sc.expiration, 4);
                const fourWeekLabel = (() => {
                  try {
                    const d = new Date(fourWeek + "T12:00:00");
                    return d.toLocaleDateString("en-US", {month: "short", day: "numeric"});
                  } catch { return fourWeek; }
                })();
                const fwQuote = quotes[`${fourWeek}|${sc.strike}`];
                const oneWeekRoll = choices[0]; // same strike +1wk
                // Scenario 1: roll out 1 week same strike
                const sc1 = oneWeekRoll.available ? {
                  label: "Roll +1 week",
                  detail: `Roll same strike to ${oneWeekRoll.exp}. Buy back current, sell new. Net ${oneWeekRoll.netCredit >= 0 ? "credit" : "debit"} ${money(oneWeekRoll.netCredit)}.`,
                  pnl: oneWeekRoll.netCredit,
                  positive: oneWeekRoll.netCredit >= 0,
                  available: true,
                  reasoning: itm
                    ? "ITM. Same-strike roll typically only works when next-week's premium exceeds the current intrinsic. Watch the credit closely."
                    : "OTM. Standard 1-week roll. Adds another week of theta to the position.",
                } : { label: "Roll +1 week", detail: "Quote unavailable", available: false };
                // Scenario 2: roll out 4 weeks same strike
                const sc2 = fwQuote && currentMid != null ? (() => {
                  const netCreditPerShare = fwQuote.mid - currentMid;
                  const netCredit = netCreditPerShare * sc.shares;
                  return {
                    label: "Roll +4 weeks",
                    detail: `Roll same strike to ${fourWeekLabel}. Net ${netCredit >= 0 ? "credit" : "debit"} ${money(netCredit)}. New delta ${fwQuote.delta != null ? fwQuote.delta.toFixed(2) : "—"}.`,
                    pnl: netCredit,
                    positive: netCredit >= 0,
                    available: true,
                    reasoning: "Longer DTE means more theta but also more time for price to keep moving against you. Consider only if you have conviction the stock pulls back.",
                  };
                })() : { label: "Roll +4 weeks", detail: "Quote unavailable", available: false };
                // Scenario 3: accept assignment at expiration
                // For a SHORT call, if the stock is at $X above strike at expiry,
                // you are called away at strike. You keep the entire entry credit. The
                // "lost upside" is (current price - strike) per share, but that is
                // your stock leg, not the option. The OPTION P/L on the short is
                // simply +entry_credit (you sold for entryCredit, expires worthless to you).
                const optionAssignmentPL = (entryCredit || 0) * sc.shares;
                const lostUpside = itm ? (live - sc.strike) * sc.shares : 0;
                const sc3 = entryCredit == null ? { label: "Accept assignment", detail: "No entry price saved", available: false } : {
                  label: "Accept assignment",
                  detail: itm
                    ? `Stock called away at $${sc.strike.toFixed(2)} on ${sc.expiration}. Option P/L: +$${optionAssignmentPL.toFixed(0)} (full credit kept). Lost upside on shares: $${lostUpside.toFixed(0)} vs current price.`
                    : `Currently OTM. If price stays below $${sc.strike.toFixed(2)} at expiration, the option expires worthless and you keep the full $${optionAssignmentPL.toFixed(0)} credit.`,
                  pnl: optionAssignmentPL,
                  positive: true,
                  available: true,
                  reasoning: itm
                    ? "Acceptable if you wanted to exit the stock at this price anyway. Otherwise the lost upside cost may make rolling more attractive."
                    : "Often the best outcome for OTM short calls. No additional action required.",
                };
                // Scenario 4: close at the current mid. The P/L is what came in
                // at entry less what it costs now, not the cost by itself.
                const sc4 = currentPL != null ? {
                  label: "Close now",
                  detail: `Buy back at $${currentMid.toFixed(2)} mid. Realized P/L ${money(currentPL)}.`,
                  pnl: currentPL,
                  positive: currentPL >= 0,
                  available: true,
                  reasoning: currentPL >= 0
                    ? "Locks in profit. Frees the short for a fresh setup at a different strike or expiration."
                    : "Locks in a loss. Only worth it when the trade thesis has clearly broken and rolling would compound the risk.",
                } : { label: "Close now", detail: "Quote unavailable", available: false };
                const scenarios = [sc1, sc2, sc3, sc4];
                return (
                  <div className="roll-pl-section"
                       title="Side-by-side P/L modeling for four scenarios. Helps choose between roll, assignment, and close. P/L figures are per the underlying short call only — your stock leg P/L is separate.">
                    <div className="roll-pl-head">
                      <span className="roll-pl-kicker">Decision support · option P/L, all {sc.shares / 100} contract{sc.shares === 100 ? "" : "s"}</span>
                    </div>
                    <div className="roll-pl-grid">
                      {scenarios.map((s, idx) => (
                        <div key={idx}
                             className={`roll-pl-card ${!s.available ? "unavailable" : ""}`}
                             title={s.reasoning || ""}>
                          <div className="roll-pl-label">{s.label}</div>
                          {s.available ? (
                            <>
                              <div className={`roll-pl-pnl ${s.positive ? "up" : "down"}`}>
                                {money(s.pnl)}
                              </div>
                              <div className="roll-pl-detail">{s.detail}</div>
                            </>
                          ) : (
                            <div className="muted" style={{fontSize: 11}}>{s.detail}</div>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                );
              })()}
            </div>
          );
        })}
      </div>
    </div>
  );
}

function FlowScoreCard({ ticker, currentPrice, apiFetch, uwHealth }) {
  const [score, setScore] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);
  // Expand/collapse for the trade-by-trade flow list
  const [showFlow, setShowFlow] = useState(false);
  const [flowTrades, setFlowTrades] = useState(null);
  const [flowTradesLoading, setFlowTradesLoading] = useState(false);
  const [flowTradesError, setFlowTradesError] = useState(null);
  const still = useStillOn(ticker);
  const loadFlowTrades = async () => {
    setFlowTradesLoading(true);
    setFlowTradesError(null);
    try {
      const j = await okJson(await apiFetch(`/api/uw/flow_trades?symbol=${encodeURIComponent(ticker)}&limit=50`));
      if (still()) setFlowTrades(j.data || []);
    } catch (e) {
      if (still()) setFlowTradesError(e.message);   // not an empty list (v5.51)
    } finally {
      if (still()) setFlowTradesLoading(false);
    }
  };

  // Market-hours check — same logic the rest of the app uses informally.
  // 9:30am-4:00pm ET, Mon-Fri.
  const isMarketHours = () => {
    try {
      const nowET = new Date(new Intl.DateTimeFormat("en-US", {
        timeZone: "America/New_York",
        year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", hour12: false,
      }).format(new Date()).replace(",", ""));
      const day = nowET.getDay();  // 0=Sun
      if (day === 0 || day === 6) return false;
      const h = nowET.getHours(), m = nowET.getMinutes();
      const minutes = h * 60 + m;
      return minutes >= (9 * 60 + 30) && minutes < (16 * 60);
    } catch { return false; }
  };

  // Latest price via ref so polling uses the current price without making
  // currentPrice a dependency (which double-fetched on every 5s quote tick).
  const scorePriceRef = React.useRef(currentPrice);
  scorePriceRef.current = currentPrice;
  useEffect(() => {
    if (!ticker || !uwHealth?.connected) return;
    let cancelled = false;
    const poll = async () => {
      try {
        setLoading(true);
        const url = `/api/uw/flow_score?symbol=${encodeURIComponent(ticker)}`
                  + (scorePriceRef.current ? `&price=${scorePriceRef.current}` : "");
        const j = await okJson(await apiFetch(url));
        if (cancelled) return;
        if (j.error) {
          setError(j.error);
        } else {
          setScore(j);
          setError(null);
        }
      } catch (e) {
        if (!cancelled) setError(e.message);
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    poll();
    const intervalMs = isMarketHours() ? 10000 : 60000;
    const id = setInterval(skipWhenHidden(poll), intervalMs);
    return () => { cancelled = true; clearInterval(id); };
  }, [ticker, uwHealth?.connected]);

  // CRITICAL: when ticker changes, the cached flowTrades and score
  // belong to the OLD ticker. Clear them so the user never sees stale
  // data from a previous symbol. The score effect above will refetch;
  // flowTrades will refetch on next expand.
  useEffect(() => {
    setScore(null);
    setFlowTrades(null);
    setFlowTradesLoading(false);
    setFlowTradesError(null);
    setShowFlow(false);
    setError(null);
  }, [ticker]);

  // Hide entirely if UW not configured. No clutter for non-UW users.
  if (!uwHealth?.configured) return null;
  if (!uwHealth?.connected) {
    return (
      <div className="card flow-score-card">
        <div className="card-head">
          <div>
            <div className="kicker">Unusual Whales · real-time options flow</div>
            <div className="card-title">Flow Score</div>
          </div>
        </div>
        <CardNote kind="error">
          Can't reach Unusual Whales right now — flow returns once the connection recovers.
        </CardNote>
      </div>
    );
  }
  if (!score && loading) {
    return (
      <div className="card flow-score-card">
        <div className="card-head">
          <div>
            <div className="kicker">Unusual Whales · real-time options flow</div>
            <div className="card-title">Flow Score</div>
          </div>
        </div>
        <CardNote kind="loading">Loading flow data…</CardNote>
      </div>
    );
  }
  if (!score && error) {
    return (
      <div className="card flow-score-card">
        <div className="card-head">
          <div>
            <div className="kicker">Unusual Whales · real-time options flow</div>
            <div className="card-title">Flow Score · {ticker}</div>
          </div>
        </div>
        <CardNote kind="error">The flow of {ticker} did not load: {error}</CardNote>
      </div>
    );
  }
  if (!score) return null;
  // Before the open, "today's" flow is the last session's: name the day.
  const flowDay = score.session && score.session !== etTodayISO() ? `on ${fmtUSDate(score.session)}` : "today";
  if (!score.data_available) {
    return (
      <div className="card flow-score-card">
        <div className="card-head">
          <div>
            <div className="kicker">Unusual Whales · real-time options flow</div>
            <div className="card-title">Flow Score · {ticker}</div>
          </div>
        </div>
        <div className="muted" style={{padding: "16px 0"}}>
          {score.reason || "No unusual flow detected for this ticker today."}
        </div>
      </div>
    );
  }

  const overallCls = score.overall >= 65 ? "up" : score.overall <= 35 ? "down" : "";

  // Sub-score bar component
  const SubBar = ({label, value, tone, tip}) => {
    const cls = tone === "good" ? "sub-good"
      : tone === "bad" ? "sub-bad"
      : tone === "neutral" ? "sub-neutral"
      : "sub-default";
    return (
      <div className="flow-sub" title={tip}>
        <div className="flow-sub-head">
          <span className="flow-sub-lbl">{label}</span>
          <span className="flow-sub-val">{value}</span>
        </div>
        <div className="flow-sub-bar">
          <div className={`flow-sub-fill ${cls}`} style={{width: value + "%"}}></div>
        </div>
      </div>
    );
  };

  return (
    <div className="card flow-score-card">
      <div className="card-head">
        <div>
          <div className="kicker">Unusual Whales · real-time options flow</div>
          <div className="card-title">Flow Score · {ticker}</div>
        </div>
        <div className="kicker" title={`${score.stats.alert_count} unusual flow alerts in the session shown`}>
          {score.stats.alert_count} alerts {flowDay}
        </div>
      </div>
      {error && <CardNote kind="error">The last refresh failed, so this is an earlier read: {error}</CardNote>}

      {/* Verdict block — overrides the standard CC verdict when flow signal is strong */}
      <div className={`flow-verdict ${score.verdict_class}`}>
        <div className="flow-verdict-label" title="UW decision-engine verdict for selling covered calls right now. Overrides standard verdict when bullish flow ≥ 70 AND CC Risk ≥ 70.">
          UW VERDICT
        </div>
        <div className="flow-verdict-text">{score.verdict}</div>
        <div className="flow-verdict-reason">{score.reason}</div>
      </div>

      {/* Overall score gauge — large circle */}
      <div className="flow-overall">
        <div className="flow-overall-circle" title="Overall flow score from 0 to 100. 50 = neutral. Above 50 = bullish flow lean. Below 50 = bearish flow lean. Quality-weighted: noisy flow tilts back toward 50.">
          <div className={`flow-overall-num ${overallCls}`}>{score.overall}</div>
          <div className="flow-overall-cap">OVERALL</div>
        </div>
        <div className="flow-overall-stats">
          <div className="flow-stat-row" title={`Total call premium traded ${flowDay} across all unusual flow alerts`}>
            <span className="flow-stat-lbl">Call premium</span>
            <span className="flow-stat-val up">{fmt$M(score.stats.total_call_premium)}</span>
          </div>
          <div className="flow-stat-row" title={`Total put premium traded ${flowDay} across all unusual flow alerts`}>
            <span className="flow-stat-lbl">Put premium</span>
            <span className="flow-stat-val down">{fmt$M(score.stats.total_put_premium)}</span>
          </div>
          <div className="flow-stat-row" title="Ask-side call premium specifically targeting strikes at or above current price — the dangerous zone for covered-call writers">
            <span className="flow-stat-lbl">Above strike (calls)</span>
            <span className="flow-stat-val">{fmt$M(score.stats.call_above_strike_premium)}</span>
          </div>
          <div className="flow-stat-row" title="Number of sweep orders detected. Sweeps are aggressive, multi-exchange ask-side fills — typically institutional.">
            <span className="flow-stat-lbl">Sweeps (call/put)</span>
            <span className="flow-stat-val">{score.stats.call_sweeps}/{score.stats.put_sweeps}</span>
          </div>
        </div>
      </div>

      {/* Four sub-scores */}
      <div className="flow-subs">
        <SubBar label="Bullish flow" value={score.bullish}
                tone={score.bullish >= 70 ? "good" : score.bullish >= 50 ? "neutral" : "default"}
                tip="0-100. Driven by ask-side call premium share, call sweep concentration, and total bullish premium magnitude. Higher = more aggressive bullish flow." />
        <SubBar label="Bearish flow" value={score.bearish}
                tone={score.bearish >= 70 ? "bad" : score.bearish >= 50 ? "neutral" : "default"}
                tip="0-100. Mirror of bullish. Driven by ask-side put premium share, put sweeps, and total bearish premium. Higher = more aggressive downside positioning." />
        <SubBar label="Flow quality" value={score.quality}
                tone={score.quality >= 70 ? "good" : score.quality >= 40 ? "neutral" : "default"}
                tip="0-100. Conviction of the flow. Total premium magnitude, sweep prevalence, and number of distinct alerts. Low quality = noise that should be ignored." />
        <SubBar label="CC risk"
                value={score.cc_risk}
                tone={score.cc_risk >= 70 ? "bad" : score.cc_risk >= 50 ? "neutral" : "default"}
                tip="0-100. Risk that selling covered calls right now leads to fast assignment. Driven by ask-side call premium concentrated AT or ABOVE current price. ≥70 means aggressive bullish flow is targeting your potential strike zone." />
      </div>

      {/* Trade-by-trade flow feed — collapsible to keep card compact. */}
      <div className="flow-trades-section">
        <button className="flow-trades-toggle"
                onClick={() => {
                  if (!showFlow && !flowTrades) loadFlowTrades();
                  setShowFlow(!showFlow);
                }}
                title="Show or hide the trade-by-trade flow list. Each row is one unusual options trade detected by Unusual Whales in the session shown.">
          {showFlow ? "▾" : "▸"} {showFlow ? "Hide" : "Show"} flow trades ({score.stats.alert_count})
        </button>
        {showFlow && (
          <div className="flow-trades-list">
            {flowTradesLoading && (!flowTrades || flowTrades.length === 0) && (
              <div className="muted" style={{padding: "10px 0"}}>Loading trades.</div>
            )}
            {flowTrades && flowTrades.length === 0 && !flowTradesLoading && (
              <div className="muted" style={{padding: "10px 0"}}>No unusual trades {flowDay}.</div>
            )}
            {flowTradesError && !flowTradesLoading && (
              <CardNote kind="error" onRetry={loadFlowTrades}>The trades did not load: {flowTradesError}</CardNote>
            )}
            {flowTrades && flowTrades.length > 0 && (
              <>
                <div className="flow-trades-head" title={`Each row is one unusual options trade ${flowDay}. Sort is most-recent-first (UW default).`}>
                  <span title="Time of execution">Time</span>
                  <span title="Call or put">Side</span>
                  <span title="Strike price">Strike</span>
                  <span title="Expiration date">Exp</span>
                  <span title="Trade size in contracts">Size</span>
                  <span title="Total premium paid (size × price × 100)">Premium</span>
                  <span title="IV at the contract">IV</span>
                  <span title="Where the trade printed: ask = aggressive buyer, bid = aggressive seller, mid = uncertain">Side fill</span>
                  <span title="Sentiment: bullish = ask-side calls or bid-side puts; bearish = ask-side puts or bid-side calls">Bias</span>
                  <span title="S = sweep (multi-exchange aggressive fill, usually institutional)">Flag</span>
                </div>
                {flowTrades.map((t, i) => {
                  const fmtTs = (ts) => {
                    if (!ts) return "—";
                    try {
                      const d = new Date(ts);
                      return new Intl.DateTimeFormat("en-US", {
                        timeZone: "America/New_York",
                        hour: "2-digit", minute: "2-digit", second: "2-digit",
                        hour12: false,
                      }).format(d);
                    } catch { return "—"; }
                  };
                  const sideCls = t.side === "call" ? "side-call" : t.side === "put" ? "side-put" : "";
                  const fillCls = t.side_label === "ask" ? "fill-ask" : t.side_label === "bid" ? "fill-bid" : "fill-mid";
                  const biasCls = t.sentiment === "bullish" ? "bias-bull" : t.sentiment === "bearish" ? "bias-bear" : "bias-neutral";
                  return (
                    <div key={i} className="flow-trade-row">
                      <span className="muted">{fmtTs(t.ts)}</span>
                      <span className={sideCls}>{t.side?.toUpperCase()}</span>
                      <span>{t.strike != null ? "$" + t.strike.toFixed(2) : "—"}</span>
                      <span className="muted">{t.expiry || "—"}</span>
                      <span>{t.size != null ? t.size.toLocaleString() : "—"}</span>
                      <span className="num-strong">{fmt$M(t.premium)}</span>
                      <span>{t.iv != null ? (t.iv * 100).toFixed(0) + "%" : "—"}</span>
                      <span className={fillCls}>{t.side_label}</span>
                      <span className={biasCls}>{t.sentiment}</span>
                      <span>{t.is_sweep ? <span className="sweep-flag" title="Sweep — aggressive multi-exchange fill, typically institutional">S</span> : ""}</span>
                    </div>
                  );
                })}
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function PullbackBacktest({ ticker, direction, defaultTarget, apiFetch }) {
  const isShort = direction === "short";
  const PB_BACKTEST_KEY = "weeklyOptionsTimer.pullbackBacktest.v1";
  const persisted = (() => {
    try {
      const raw = localStorage.getItem(PB_BACKTEST_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch { return null; }
  })();
  // Inputs persist so they don't reset every time the user switches tickers
  const [targetStr, setTargetStr] = useState(() => {
    if (persisted?.target != null) return String(persisted.target);
    if (defaultTarget != null) return defaultTarget.toFixed(2);
    return "1.00";
  });
  const [minGapStr, setMinGapStr] = useState(() => persisted?.minGap != null ? String(persisted.minGap) : "0");
  const [days, setDays] = useState(() => persisted?.days || 180);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    try {
      localStorage.setItem(PB_BACKTEST_KEY, JSON.stringify({
        target: parseFloat(targetStr) || null,
        minGap: parseFloat(minGapStr) || 0,
        days: days,
      }));
    } catch {}
  }, [targetStr, minGapStr, days]);

  const still = useStillOn(ticker, direction);
  const runBacktest = async () => {
    const tgt = parseFloat(targetStr);
    if (!isFinite(tgt) || tgt <= 0) {
      setError("Enter a valid target percentage greater than 0.");
      return;
    }
    const gap = parseFloat(minGapStr) || 0;
    setLoading(true);
    setError(null);
    try {
      const url = `/api/pullback_backtest?symbol=${encodeURIComponent(ticker)}`
                + `&direction=${direction}&target=${tgt}&min_gap=${gap}&days=${days}`;
      const r = await apiFetch(url);
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const j = await r.json();
      if (!still()) return;
      if (j.error) {
        setError(j.error);
        setResult(null);
      } else {
        setResult(j);
        setError(null);
      }
    } catch (e) {
      if (!still()) return;
      setError(String(e));
      setResult(null);
    } finally {
      if (still()) setLoading(false);
    }
  };

  // Re-run when direction changes — different math, different sample
  useEffect(() => {
    setResult(null); setError(null); setLoading(false);
  }, [direction, ticker]);

  const hitRateColor = result?.hit_rate != null
    ? result.hit_rate >= 70 ? "up"
    : result.hit_rate >= 50 ? ""
    : "down"
    : "";

  return (
    <div className="pullback-backtest">
      <div className="pullback-backtest-title" title="Run a custom hit-rate test against the historical bars. Asks: how often did the stock pull back (or pop) at least your target percent from the open?">
        Custom backtest
      </div>
      <div className="pullback-backtest-controls">
        <div className="pbb-field">
          <label className="pbb-label" title={isShort
            ? "Pullback target as a percentage. E.g. 1.50 means count days where the stock dropped at least 1.50% below the open at some point."
            : "Pop target as a percentage. E.g. 1.50 means count days where the stock rose at least 1.50% above the open at some point."}>
            {isShort ? "Pullback target %" : "Pop target %"}
          </label>
          <input className="pbb-input"
                 type="text" inputMode="decimal"
                 value={targetStr}
                 onChange={e => setTargetStr(e.target.value)}
                 placeholder="1.00" />
        </div>
        <div className="pbb-field">
          <label className="pbb-label" title={isShort
            ? "Only count days where today's open gapped UP at least this percent from prior close. 0 = include all days."
            : "Only count days where today's open gapped at least this percent (up or down) from prior close. 0 = include all days."}>
            Min gap %
          </label>
          <input className="pbb-input"
                 type="text" inputMode="decimal"
                 value={minGapStr}
                 onChange={e => setMinGapStr(e.target.value)}
                 placeholder="0" />
        </div>
        <div className="pbb-field">
          <label className="pbb-label" title="How many trading days back to test against. Default 180.">Days history</label>
          <input className="pbb-input"
                 type="number"
                 min="5" max="500"
                 value={days}
                 onChange={e => setDays(parseInt(e.target.value || "180", 10))}
                 placeholder="180" />
        </div>
        <button className="pbb-run"
                onClick={runBacktest}
                disabled={loading}
                title="Run the backtest with the values above">
          {loading ? "Running…" : "Run"}
        </button>
      </div>
      {error && <div className="research-error" style={{marginTop: 8}}>Error: {error}</div>}
      {result && !error && (
        <div className="pullback-backtest-result">
          {result.qualified_days === 0 ? (
            <div className="muted" style={{padding: "8px 0"}}>
              No qualifying days in the lookback. Try lowering the min gap filter.
            </div>
          ) : (
            <>
              <div className="pbb-meta" title="The lookback length the server actually used and how many days passed your filters">
                <span>Tested <b>{result.samples}</b> bars over the last {result.lookback_days} days. <b>{result.qualified_days}</b> met your filters.</span>
                {result.qualified_days < 20 && (
                  <span className="pbb-warning" title="Small sample. Hit rate is highly sensitive to one or two outlier days.">
                    Small sample. Treat as directional, not statistical.
                  </span>
                )}
              </div>
              <div className="pbb-headline">
                <div className="pbb-stat">
                  <div className="pbb-stat-label" title="Percent of qualifying days where the target was reached intraday">Hit rate</div>
                  <div className={`pbb-stat-val ${hitRateColor}`}>{result.hit_rate}%</div>
                </div>
                <div className="pbb-stat">
                  <div className="pbb-stat-label" title="Days that met the gap filter and were tested">Qualified days</div>
                  <div className="pbb-stat-val">{result.qualified_days}</div>
                </div>
                <div className="pbb-stat">
                  <div className="pbb-stat-label" title="Days where the target was reached intraday">Hits</div>
                  <div className="pbb-stat-val up">{result.hits}</div>
                </div>
                <div className="pbb-stat">
                  <div className="pbb-stat-label" title="Days where the target was NOT reached">Misses</div>
                  <div className="pbb-stat-val down">{result.misses}</div>
                </div>
              </div>
              <div className="pbb-secondary">
                <div className="pbb-sec-row">
                  <span title={isShort
                    ? "Average pullback size on hit days. Tells you whether hit days typically stretched well past the target or barely tagged it."
                    : "Average pop size on hit days. Tells you whether hit days typically stretched well past the target or barely tagged it."}>
                    <span style={{color: "var(--fg-3)"}}>Avg hit size</span> <b>{result.avg_win_size != null ? result.avg_win_size.toFixed(2) + "%" : "—"}</b>
                  </span>
                  <span title={isShort
                    ? "Largest single-day pullback in the hit set"
                    : "Largest single-day pop in the hit set"}>
                    <span style={{color: "var(--fg-3)"}}>Max hit</span> <b>{result.max_win_size != null ? result.max_win_size.toFixed(2) + "%" : "—"}</b>
                  </span>
                  <span title={isShort
                    ? "Average pullback size on miss days. If close to the target, raising stop tolerance helps. If far, the target is unrealistic."
                    : "Average pop size on miss days. If close to the target, raising stop tolerance helps. If far, the target is unrealistic."}>
                    <span style={{color: "var(--fg-3)"}}>Avg miss</span> <b>{result.avg_miss_size != null ? result.avg_miss_size.toFixed(2) + "%" : "—"}</b>
                  </span>
                  <span title={isShort
                    ? "How close the closest miss got to the pullback target"
                    : "How close the closest miss got to the pop target"}>
                    <span style={{color: "var(--fg-3)"}}>Closest miss</span> <b>{result.max_miss_size != null ? result.max_miss_size.toFixed(2) + "%" : "—"}</b>
                  </span>
                </div>
              </div>
              {result.recent && result.recent.length > 0 && (
                <div className="pbb-timeline" title="Most recent qualifying days. Green = target hit, red = target missed. Each cell shows the actual move that day.">
                  <div className="pbb-timeline-label">Recent {result.recent.length} qualifying days (oldest → newest)</div>
                  <div className="pbb-timeline-bar">
                    {result.recent.map((d, i) => (
                      <div key={i}
                           className={`pbb-day ${d.hit ? "hit" : "miss"}`}
                           title={`${d.date} · gap ${d.gap_pct >= 0 ? "+" : ""}${d.gap_pct}% · ${isShort ? "pullback" : "pop"} ${d.move_pct.toFixed(2)}% · ${d.hit ? "HIT" : "miss"}`} />
                    ))}
                  </div>
                </div>
              )}

              {result.weekday_breakdown && result.weekday_breakdown.some(w => w.n > 0) && (() => {
                // Best weekday call-out for the headline. Need ≥3 samples
                // to even consider it; otherwise the rate is meaningless.
                const eligible = result.weekday_breakdown.filter(w => w.n >= 3);
                let best = null;
                if (eligible.length > 0) {
                  best = eligible.reduce((a, b) => (b.hit_rate > (a?.hit_rate ?? -1) ? b : a), null);
                }
                const overallRate = result.hit_rate;
                return (
                  <div className="pbb-weekday" title="Same backtest split by day of the week. Helps spot day-of-week patterns. Hover any cell for detail.">
                    <div className="pbb-weekday-title">
                      Day-of-week breakdown
                      {best && best.hit_rate > overallRate && (
                        <span className="pbb-weekday-callout" title={`${best.weekday}s have a higher hit rate than the overall sample. ${best.hits}/${best.n} = ${best.hit_rate}%`}>
                          {" · "}<b>{best.weekday}s</b> lead at <b>{best.hit_rate}%</b>
                        </span>
                      )}
                    </div>
                    <div className="pbb-weekday-grid">
                      {result.weekday_breakdown.map(w => {
                        const isLowSample = w.n > 0 && w.n < 5;
                        const isBest = best && best.weekday === w.weekday && best.hit_rate > overallRate;
                        const cls = w.n === 0 ? "empty"
                          : w.hit_rate >= 70 ? "good"
                          : w.hit_rate >= 50 ? "ok"
                          : "weak";
                        return (
                          <div key={w.weekday}
                               className={`pbb-wd ${cls}${isBest ? " is-best" : ""}`}
                               title={w.n === 0
                                 ? `${w.weekday}: no qualifying days in this lookback`
                                 : `${w.weekday}: ${w.hits} hits / ${w.n} samples = ${w.hit_rate}%. Avg ${isShort ? "pullback" : "pop"} ${w.avg_move}%${isLowSample ? ". Low sample, treat as directional." : ""}`}>
                            <div className="pbb-wd-day">{w.weekday}</div>
                            <div className="pbb-wd-rate">{w.n === 0 ? "—" : w.hit_rate + "%"}</div>
                            <div className="pbb-wd-sub">
                              {w.n === 0 ? "no data" : `${w.hits}/${w.n}${isLowSample ? " · small" : ""}`}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                );
              })()}
            </>
          )}
        </div>
      )}
    </div>
  );
}

function TradeBuilderCard({
  ticker, currentPrice, callAtSug, putAtSug, FRONT_DTE, activeExpDate,
  expHigh, expLow, analystData, rec, callSafePct, putSafePct, apiFetch,
  strategyMode,
}) {
  // Cross-expiration data state. Lazy-fetched only when the user
  // clicks "Compare across expirations" — multi-expiration chain
  // loading takes 3-10 seconds on a fresh ticker so we don't want
  // it firing automatically on every ticker switch.
  const [multiExp, setMultiExp] = useState(null);
  const [multiExpLoading, setMultiExpLoading] = useState(false);
  const [multiExpError, setMultiExpError] = useState(null);
  const [multiExpExpanded, setMultiExpExpanded] = useState(false);

  // Reset the cross-exp state when ticker changes — same pattern as
  // the analyst card. Avoids showing AAPL data after switching to NVDA.
  useEffect(() => {
    setMultiExp(null);
    setMultiExpError(null);
    setMultiExpLoading(false);
    setMultiExpExpanded(false);
  }, [ticker]);
  const still = useStillOn(ticker);

  const fetchMultiExp = async () => {
    if (!apiFetch || multiExpLoading) return;
    setMultiExpLoading(true);
    setMultiExpError(null);
    try {
      const r = await apiFetch(`/api/trade_builder/multi_exp?symbol=${encodeURIComponent(ticker)}&max_weeks=8`);
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const j = await r.json();
      if (!still()) return;
      if (j.error) {
        setMultiExpError(j.error);
        setMultiExp(null);
      } else {
        setMultiExp(j);
      }
    } catch (e) {
      if (still()) setMultiExpError(String(e));
    } finally {
      if (still()) setMultiExpLoading(false);
    }
  };
  // Mid prices — same logic as the rest of the dashboard
  const mid = (q) => q && q.bid > 0 ? q.bid : (q && (q.bid + q.ask) / 2) || (q && q.last) || 0;
  const callMid = mid(callAtSug);
  const putMid = mid(putAtSug);

  // Math for the call-side trade (selling covered calls)
  const callStrike = callAtSug?.strike || 0;
  // No delta quoted, no odds (v5.51): it stood in as 0.20, an invented 80%.
  const callDelta = callAtSug?.delta ? Math.abs(callAtSug.delta) : null;
  const callBreakeven = callStrike + callMid; // assignment-adjusted breakeven
  const callPctOfStock = currentPrice > 0 ? (callMid / currentPrice) * 100 : 0;
  const callAnnualizedPct = FRONT_DTE > 0 && currentPrice > 0
    ? (callMid / currentPrice) * (365 / FRONT_DTE) * 100 : 0;
  // Probability of profit: stock stays below strike at expiration.
  // Approximation: 1 - delta. (Standard short-options PoP heuristic.)
  const callPoP = callDelta != null ? (1 - callDelta) * 100 : null;
  // Max profit if stock stays below strike: just the premium collected
  const callMaxProfit = callMid * 100; // per contract
  // Max upside if assigned: gain to strike + premium
  const callMaxUpsideIfAssigned = (callStrike - currentPrice + callMid) * 100;

  // Math for the put-side trade (selling cash-secured puts)
  const putStrike = putAtSug?.strike || 0;
  const putDelta = putAtSug?.delta ? Math.abs(putAtSug.delta) : null;
  const putBreakeven = putStrike - putMid; // effective cost basis if assigned
  const putPctOfStock = currentPrice > 0 ? (putMid / currentPrice) * 100 : 0;
  const putAnnualizedPct = FRONT_DTE > 0 && putStrike > 0
    ? (putMid / putStrike) * (365 / FRONT_DTE) * 100 : 0;
  const putPoP = putDelta != null ? (1 - putDelta) * 100 : null;
  const oddsText = (d, pop) => d != null ? `delta ${d.toFixed(2)}, PoP ${pop.toFixed(0)}%` : "no delta quoted";
  const putMaxProfit = putMid * 100;
  const putCapitalRequired = putStrike * 100; // 1 contract = 100 shares
  const putBreakevenDiscount = currentPrice > 0
    ? ((currentPrice - putBreakeven) / currentPrice) * 100 : 0;

  // Earnings proximity flag — earnings within FRONT_DTE means the
  // expiration straddles an earnings event, which spikes IV and risk.
  // We don't have earnings date in scope here, but the recommendation
  // engine already factored it in via rec.kind. We surface a simple
  // proxy: if rec.kind is "danger" for analyst reasons OR FRONT_DTE > 35
  // (long-dated traditional weekly), flag accordingly.

  // Score each strategy
  const aVerdict = analystData?.verdict || {};
  const aTargets = analystData?.targets || {};

  let callScore = 0;
  const callReasons = [];
  if (rec?.kind === "success") { callScore += 30; callReasons.push("Favorable timing per recommendation"); }
  else if (rec?.kind === "danger") { callScore -= 50; callReasons.push("Recommendation flagged as caution"); }
  if (aVerdict.fresh_downgrade) { callScore += 20; callReasons.push("Fresh downgrade: bearish backdrop favors short calls"); }
  if (aVerdict.fresh_upgrade) { callScore -= 30; callReasons.push("Fresh upgrade: re-rating risk for short calls"); }
  if (aTargets.upside_pct != null && aTargets.upside_pct < 0) { callScore += 15; callReasons.push("Trading above avg target: upside priced in"); }
  if (aTargets.upside_to_high_pct != null && aTargets.upside_to_high_pct < -5) { callScore += 15; callReasons.push("Above highest target: mean-reversion likely"); }
  if (callPoP > 70) { callScore += 20; callReasons.push(`PoP ${callPoP.toFixed(0)}%`); }
  if (callAnnualizedPct > 25) { callScore += 10; callReasons.push(`Annualized ${callAnnualizedPct.toFixed(0)}%`); }
  if (callPctOfStock > 1.0) { callScore += 10; callReasons.push(`Premium ${callPctOfStock.toFixed(2)}% of stock`); }

  let putScore = 0;
  const putReasons = [];
  if (rec?.kind === "info") { putScore += 30; putReasons.push("Recommendation suggests waiting on calls — put side may be live"); }
  else if (rec?.kind === "success") { putScore += 10; putReasons.push("Favorable timing"); }
  if (aVerdict.fresh_upgrade) { putScore += 25; putReasons.push("Fresh upgrade: bullish catalyst supports put strike"); }
  if (aVerdict.fresh_downgrade) { putScore -= 50; putReasons.push("Fresh downgrade: dropping price = high assignment risk"); }
  if (aTargets.upside_pct != null && aTargets.upside_pct > 15) { putScore += 20; putReasons.push("Significant analyst upside: bullish backdrop"); }
  if (aTargets.upside_to_high_pct != null && aTargets.upside_to_high_pct < -5) { putScore -= 25; putReasons.push("Above highest target: drop into put strike risk"); }
  if (putPoP > 70) { putScore += 20; putReasons.push(`PoP ${putPoP.toFixed(0)}%`); }
  if (putAnnualizedPct > 25) { putScore += 10; putReasons.push(`Annualized ${putAnnualizedPct.toFixed(0)}%`); }
  if (putPctOfStock > 1.0) { putScore += 10; putReasons.push(`Premium ${putPctOfStock.toFixed(2)}% of strike`); }

  // Front-runner pick — Phase C follow-up (v1.13). Honors strategyMode:
  //   "cc"   → only the call is eligible. Put score ignored even if higher.
  //   "csp"  → only the put is eligible. Call score ignored even if higher.
  //   "both" → existing logic, picks the higher of the two if both pass.
  const _mode = strategyMode || "both";
  const _ccEligible = (_mode === "both" || _mode === "cc");
  const _cspEligible = (_mode === "both" || _mode === "csp");
  let frontRunner = null;
  if (_ccEligible && callScore >= 30 && (!_cspEligible || callScore > putScore)) {
    frontRunner = {
      side: "call", score: callScore, reasons: callReasons,
      label: "Sell the covered call",
      detail: `Sell the $${callStrike.toFixed(2)} call expiring ${activeExpDate.toLocaleDateString("en-US", {month: "short", day: "numeric"})} for $${callMid.toFixed(2)} (${oddsText(callDelta, callPoP)}, $${callMaxProfit.toFixed(0)} per contract).`,
    };
  } else if (_cspEligible && putScore >= 30 && (!_ccEligible || putScore > callScore)) {
    frontRunner = {
      side: "put", score: putScore, reasons: putReasons,
      label: "Sell the cash-secured put",
      detail: `Sell the $${putStrike.toFixed(2)} put expiring ${activeExpDate.toLocaleDateString("en-US", {month: "short", day: "numeric"})} for $${putMid.toFixed(2)} (${oddsText(putDelta, putPoP)}, $${putMaxProfit.toFixed(0)} per contract). Effective cost basis if assigned: $${putBreakeven.toFixed(2)}.`,
    };
  } else if (_ccEligible && _cspEligible && callScore >= 30 && putScore >= 30) {
    // Both pass threshold and tied on score — pick whichever has higher annualized.
    if (callAnnualizedPct > putAnnualizedPct) {
      frontRunner = {
        side: "call", score: callScore, reasons: callReasons,
        label: "Sell the covered call",
        detail: `Both strategies scored, call has higher annualized return. Sell the $${callStrike.toFixed(2)} call for $${callMid.toFixed(2)}.`,
      };
    } else {
      frontRunner = {
        side: "put", score: putScore, reasons: putReasons,
        label: "Sell the cash-secured put",
        detail: `Both strategies scored, put has higher annualized return. Sell the $${putStrike.toFixed(2)} put for $${putMid.toFixed(2)}.`,
      };
    }
  }

  // No-trade verdict if both score below threshold
  const noTrade = !frontRunner;

  return (
    <CardErrorBoundary label="Trade Builder">
    <div className="card trade-builder-card">
      <div className="card-head">
        <div>
          <div className="kicker">
            Decision engine · 0.20 delta strikes · {activeExpDate.toLocaleDateString("en-US", {month: "short", day: "numeric"})} ({FRONT_DTE}d)
          </div>
          <div className="card-title">Trade Builder</div>
        </div>
        <div className="muted" style={{fontSize: 11, textAlign: "right"}}>
          ${currentPrice.toFixed(2)} live<br/>
          Score basis: rec + analyst + PoP + return
        </div>
      </div>

      {/* ── Front-runner banner ── */}
      {frontRunner && (
        <div className={`trade-front-runner trade-front-runner-${frontRunner.side}`}>
          <div className="tfr-header">
            <span className="tfr-label">Front-runner</span>
            <span className="tfr-score" title="Composite score from recommendation, analyst signals, PoP, and annualized return.">
              Score: {frontRunner.score}
            </span>
          </div>
          <div className="tfr-action">{frontRunner.label}</div>
          <div className="tfr-detail">{frontRunner.detail}</div>
          {frontRunner.reasons.length > 0 && (
            <div className="tfr-reasons">
              {frontRunner.reasons.map((r, i) => (
                <span key={i} className="tfr-reason-pill">{r}</span>
              ))}
            </div>
          )}
        </div>
      )}
      {noTrade && (
        <div className="trade-no-trade">
          <div className="tnt-label">No clear trade today</div>
          <div className="tnt-detail">
            {_mode === "cc" && `The call side did not score above threshold for ${ticker} at the current price and expiration. Premium, probability, and analyst backdrop are not combining into a strong CC signal here. Wait for a better setup or look at a different expiration.`}
            {_mode === "csp" && `The put side did not score above threshold for ${ticker} at the current price and expiration. Premium, probability, and analyst backdrop are not combining into a strong CSP signal here. Wait for a better setup or look at a different expiration.`}
            {_mode === "both" && `Neither strategy scored above threshold for ${ticker} at the current price and expiration. The premium, probability, and analyst backdrop do not combine into a strong signal. Wait for a better setup or look at a different expiration.`}
          </div>
          <div className="tnt-scores">
            {_ccEligible && (<span title="Composite score for selling covered calls. Below 30 = no signal.">Call: {callScore}</span>)}
            {_cspEligible && (<span title="Composite score for selling cash-secured puts. Below 30 = no signal.">Put: {putScore}</span>)}
          </div>
        </div>
      )}

      {/* ── Side-by-side comparison ── Mode-aware (v1.13): hides the
          irrelevant side when strategyMode is "cc" or "csp". The .single
          class flips the 2-col grid to 1-col so the visible side spans
          full width. */}
      <div className={`trade-builder-compare${_mode !== "both" ? " single" : ""}`}>
        {/* CALL side */}
        {_ccEligible && (
        <div className={`trade-side trade-side-call${frontRunner?.side === "call" ? " is-front" : ""}`}>
          <div className="trade-side-head">
            <div className="trade-side-title">Sell covered call</div>
            <div className="trade-side-score" title="Composite score: rec timing + analyst overlay + PoP + annualized return + premium.">
              {callScore}
            </div>
          </div>
          <div className="trade-side-strike" title="Strike picked by the dashboard's 0.20-delta target. The call you'd sell.">
            ${callStrike.toFixed(2)} <span className="trade-side-strike-meta">{((callStrike / currentPrice - 1) * 100).toFixed(1)}% OTM · {callDelta != null ? callDelta.toFixed(2) : "—"}Δ</span>
          </div>
          <div className="trade-side-rows">
            <div className="trade-row" title="Premium you collect per share. Multiply by 100 for per-contract dollar amount.">
              <span className="trade-lbl">Premium</span>
              <span className="trade-val">${callMid.toFixed(2)} <span className="muted">/ ${callMaxProfit.toFixed(0)} per contract</span></span>
            </div>
            <div className="trade-row" title="Premium as percentage of current stock price. Quick read on richness for this strike.">
              <span className="trade-lbl">% of stock</span>
              <span className="trade-val">{callPctOfStock.toFixed(2)}%</span>
            </div>
            <div className="trade-row" title="Annualized return assuming you collect this premium over the holding period and roll continuously. NOT a guarantee — assumes no early assignment, no IV expansion.">
              <span className="trade-lbl">Annualized</span>
              <span className={`trade-val ${callAnnualizedPct > 25 ? "up" : ""}`}>{callAnnualizedPct.toFixed(1)}%</span>
            </div>
            <div className="trade-row" title="Probability the option expires worthless (you keep all premium). Approximation: 1 - |delta|. Real-world PoP also depends on IV and time decay.">
              <span className="trade-lbl">PoP</span>
              <span className={`trade-val ${callPoP > 70 ? "up" : ""}`}>{callPoP != null ? callPoP.toFixed(0) + "%" : "—"}</span>
            </div>
            <div className="trade-row" title="Stock price at which the trade breaks even on assignment. = strike + premium collected. Above this, you start losing on the underlying.">
              <span className="trade-lbl">Breakeven</span>
              <span className="trade-val">${callBreakeven.toFixed(2)}</span>
            </div>
            <div className="trade-row" title="Maximum upside if the stock rises to your strike and gets called away. = (strike - current price) × 100 + premium. Past the strike, you give up further upside.">
              <span className="trade-lbl">Max if assigned</span>
              <span className="trade-val">${callMaxUpsideIfAssigned.toFixed(0)}</span>
            </div>
            <div className="trade-row" title="Historical probability that the weekly high stayed below this strike, measured against the same baseline as the rest of the dashboard. Independent confirmation of the delta-based PoP.">
              <span className="trade-lbl">Historical safe</span>
              <span className="trade-val">{callSafePct.toFixed(0)}%</span>
            </div>
          </div>
        </div>
        )}

        {/* PUT side */}
        {_cspEligible && (
        <div className={`trade-side trade-side-put${frontRunner?.side === "put" ? " is-front" : ""}`}>
          <div className="trade-side-head">
            <div className="trade-side-title">Sell cash-secured put</div>
            <div className="trade-side-score" title="Composite score: rec timing + analyst overlay + PoP + annualized return + premium.">
              {putScore}
            </div>
          </div>
          <div className="trade-side-strike" title="Strike picked by the dashboard's 0.20-delta target. The put you'd sell.">
            ${putStrike.toFixed(2)} <span className="trade-side-strike-meta">{((1 - putStrike / currentPrice) * 100).toFixed(1)}% OTM · {putDelta != null ? putDelta.toFixed(2) : "—"}Δ</span>
          </div>
          <div className="trade-side-rows">
            <div className="trade-row" title="Premium you collect per share. Multiply by 100 for per-contract dollar amount.">
              <span className="trade-lbl">Premium</span>
              <span className="trade-val">${putMid.toFixed(2)} <span className="muted">/ ${putMaxProfit.toFixed(0)} per contract</span></span>
            </div>
            <div className="trade-row" title="Premium as percentage of strike (the capital you'd commit). Standard CSP yield metric.">
              <span className="trade-lbl">% of strike</span>
              <span className="trade-val">{putPctOfStock.toFixed(2)}%</span>
            </div>
            <div className="trade-row" title="Annualized return on capital committed if you collect this premium over the holding period and roll continuously. Assumes no assignment.">
              <span className="trade-lbl">Annualized</span>
              <span className={`trade-val ${putAnnualizedPct > 25 ? "up" : ""}`}>{putAnnualizedPct.toFixed(1)}%</span>
            </div>
            <div className="trade-row" title="Probability the option expires worthless (you keep all premium and don't get assigned the stock). Approximation: 1 - |delta|.">
              <span className="trade-lbl">PoP</span>
              <span className={`trade-val ${putPoP > 70 ? "up" : ""}`}>{putPoP != null ? putPoP.toFixed(0) + "%" : "—"}</span>
            </div>
            <div className="trade-row" title="Effective cost basis if assigned: strike - premium. The price per share you'd own the stock at if put to you.">
              <span className="trade-lbl">If assigned at</span>
              <span className="trade-val">${putBreakeven.toFixed(2)}</span>
            </div>
            <div className="trade-row" title="Discount vs current price if assigned. Higher = more cushion below current price before assignment hurts.">
              <span className="trade-lbl">Discount</span>
              <span className={`trade-val ${putBreakevenDiscount > 5 ? "up" : ""}`}>{putBreakevenDiscount.toFixed(1)}%</span>
            </div>
            <div className="trade-row" title="Capital required to secure 1 contract = strike × 100. The cash you'd need parked to back this put.">
              <span className="trade-lbl">Capital</span>
              <span className="trade-val">${putCapitalRequired.toFixed(0)}</span>
            </div>
            <div className="trade-row" title="Historical probability that the weekly low stayed above this strike, measured against the same baseline as the rest of the dashboard. Independent confirmation of the delta-based PoP.">
              <span className="trade-lbl">Historical safe</span>
              <span className="trade-val">{putSafePct.toFixed(0)}%</span>
            </div>
          </div>
        </div>
        )}
      </div>

      {/* ── Cross-expiration comparison ── lazy fetch on click since
          loading 8 chains can take 3-10 seconds. Once loaded, lets
          the user see how the 0.20-delta strikes score across the
          next several weekly expirations side-by-side. */}
      <div className="trade-multi-exp-section">
        {!multiExpExpanded && !multiExp && (
          <button className="trade-multi-exp-toggle"
                  onClick={() => { setMultiExpExpanded(true); fetchMultiExp(); }}
                  title="Load and compare 0.20-delta strike scoring across the next 8 weekly expirations. Fetches all chains from the broker — typically 3-10 seconds.">
            Compare across expirations →
          </button>
        )}
        {multiExpExpanded && (
          <>
            <div className="trade-multi-exp-head">
              <div>
                <div className="kicker">Cross-expiration · 0.20 delta · 8 weeks out</div>
                <div className="trade-multi-exp-title">Compare across expirations</div>
              </div>
              <button className="trade-multi-exp-refresh"
                      disabled={multiExpLoading}
                      onClick={fetchMultiExp}
                      title="Re-fetch all chains. Use after market open or when prices have moved meaningfully.">
                {multiExpLoading ? "Loading…" : "Refresh"}
              </button>
            </div>
            {multiExpError && (
              <div className="trade-multi-exp-error">Error: {multiExpError}</div>
            )}
            {multiExpLoading && !multiExp && (
              <div className="trade-multi-exp-loading">
                Loading {ticker} chains across expirations… (3-10 seconds)
              </div>
            )}
            {multiExp && multiExp.rows && multiExp.rows.length > 0 && (() => {
              // Find the best annualized for each side to highlight
              const bestCallAnn = Math.max(...multiExp.rows
                .filter(r => r.call?.annualized_pct != null)
                .map(r => r.call.annualized_pct));
              const bestPutAnn = Math.max(...multiExp.rows
                .filter(r => r.put?.annualized_pct != null)
                .map(r => r.put.annualized_pct));
              return (
                <div className="trade-multi-exp-table">
                  <div className={`trade-multi-head trade-multi-mode-${_mode}`}>
                    <span title="Expiration date for this row.">Exp</span>
                    <span title="Days to expiration.">DTE</span>
                    {_ccEligible && (<>
                    <span title="Call strike at the 0.20 delta target for this expiration.">Call $</span>
                    <span title="Call premium (mid price). Multiply by 100 for per-contract.">C Prem</span>
                    <span title="Annualized return on the call premium. Higher is better, but front-week numbers are inflated by low DTE.">C Ann%</span>
                    <span title="Probability of profit for the call. Approximation: 1 - |delta|.">C PoP</span>
                    </>)}
                    {_cspEligible && (<>
                    <span title="Put strike at the 0.20 delta target for this expiration.">Put $</span>
                    <span title="Put premium (mid price). Multiply by 100 for per-contract.">P Prem</span>
                    <span title="Annualized return on capital required for the put. Higher is better.">P Ann%</span>
                    <span title="Probability of profit for the put. Approximation: 1 - |delta|.">P PoP</span>
                    </>)}
                  </div>
                  {multiExp.rows.map((r, i) => {
                    const c = r.call || {};
                    const p = r.put || {};
                    const isCallBest = c.annualized_pct === bestCallAnn;
                    const isPutBest = p.annualized_pct === bestPutAnn;
                    const expShort = r.expiration ? new Date(r.expiration + "T16:00:00")
                      .toLocaleDateString("en-US", {month: "short", day: "numeric"}) : "—";
                    return (
                      <div key={i} className={`trade-multi-row trade-multi-mode-${_mode}`}>
                        <span className="trade-multi-exp">{expShort}</span>
                        <span className="muted">{r.dte}d</span>
                        {_ccEligible && (<>
                        <span>{c.strike != null ? "$" + c.strike.toFixed(0) : "—"}</span>
                        <span>{c.mid != null ? "$" + c.mid.toFixed(2) : "—"}</span>
                        <span className={isCallBest ? "trade-multi-best" : ""}
                              title={isCallBest ? "Best call annualized return across expirations." : ""}>
                          {c.annualized_pct != null ? c.annualized_pct.toFixed(1) + "%" : "—"}
                        </span>
                        <span>{c.pop_pct != null ? c.pop_pct.toFixed(0) + "%" : "—"}</span>
                        </>)}
                        {_cspEligible && (<>
                        <span>{p.strike != null ? "$" + p.strike.toFixed(0) : "—"}</span>
                        <span>{p.mid != null ? "$" + p.mid.toFixed(2) : "—"}</span>
                        <span className={isPutBest ? "trade-multi-best" : ""}
                              title={isPutBest ? "Best put annualized return across expirations." : ""}>
                          {p.annualized_pct != null ? p.annualized_pct.toFixed(1) + "%" : "—"}
                        </span>
                        <span>{p.pop_pct != null ? p.pop_pct.toFixed(0) + "%" : "—"}</span>
                        </>)}
                      </div>
                    );
                  })}
                </div>
              );
            })()}
            {multiExp && (!multiExp.rows || multiExp.rows.length === 0) && !multiExpLoading && (
              <div className="trade-multi-exp-empty">
                No usable strikes found for {ticker} in the next 8 weeks.
              </div>
            )}
          </>
        )}
      </div>

      <div className="trade-builder-disclaimer" title="The score combines several heuristics and isn't backtested. Treat it as a structured second opinion, not a signal to blindly follow.">
        Heuristic score, not backtested. Decisions remain yours.
      </div>
    </div>
    </CardErrorBoundary>
  );
}

// Matches the server's Unusual Whales cache (unusual_whales_client.TTL_BY_KEY
// analyst_ratings) and the board's fast-lane cadence: asking sooner returns
// the same cached rows, asking later leaves a fresh note sitting unseen.
const ANALYST_REFRESH_MS = 120000;

function AnalystCard({ ticker, currentPrice, apiFetch, onData, strategyMode }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  // v5.00: the Unusual Whales leg is cached for two minutes on the server,
  // so the card re-asks on the same cadence. A note that prints at 10:40
  // is on this card by 10:42 without anyone pressing Refresh — which is
  // the only way a 30-minute cache and a one-shot fetch could ever have
  // shown the D.A. Davidson $250 PLTR target the morning it moved the stock.
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!ticker) return;
    const t = setInterval(() => setTick(k => k + 1), ANALYST_REFRESH_MS);
    return () => clearInterval(t);
  }, [ticker]);

  // Reset cached data when ticker changes — same pattern as the v85 cache fix
  useEffect(() => {
    setData(null);
    setError(null);
    if (onData) onData(null);
  }, [ticker]);

  // Latest price via ref — analyst ratings barely move with intraday price,
  // so we don't want to refetch on every 5s quote tick (deps below).
  const analystPriceRef = React.useRef(currentPrice);
  analystPriceRef.current = currentPrice;
  useEffect(() => {
    if (!ticker) return;
    let cancelled = false;
    const fetchData = async () => {
      try {
        setLoading(true);
        const url = `/api/analyst?symbol=${encodeURIComponent(ticker)}`
                  + (analystPriceRef.current ? `&price=${analystPriceRef.current}` : "")
                  + (refreshKey > 0 ? `&force=1` : "");
        const r = await apiFetch(url);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const j = await r.json();
        if (cancelled) return;
        if (j.error) {
          setError(j.error);
          setData(null);
          if (onData) onData(null);
        } else {
          setData(j);
          setError(null);
          if (onData) onData(j);
        }
      } catch (e) {
        if (!cancelled) {
          setError(String(e));
          if (onData) onData(null);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    fetchData();
    return () => { cancelled = true; };
  }, [ticker, refreshKey, tick]);

  // Color-coded action pills
  const actionClass = (action) => ({
    upgrade: "analyst-action-upgrade",
    downgrade: "analyst-action-downgrade",
    initiate: "analyst-action-initiate",
    target_change: "analyst-action-target",
    reiterate: "analyst-action-reiterate",
    unknown: "analyst-action-unknown",
  }[action] || "analyst-action-unknown");

  const actionLabel = (action) => ({
    upgrade: "Upgrade",
    downgrade: "Downgrade",
    initiate: "Initiate",
    target_change: "Target",
    reiterate: "Reiterate",
    unknown: "—",
  }[action] || "—");

  const gradeClass = (g) => {
    if (!g) return "";
    if (["Strong Buy", "Buy", "Outperform", "Overweight"].includes(g)) return "grade-bull";
    if (["Strong Sell", "Sell", "Underperform", "Underweight"].includes(g)) return "grade-bear";
    return "grade-neutral";
  };

  // Verdict pill class — color the tag based on its sentiment
  const tagClass = (tag) => {
    const t = tag.toLowerCase();
    if (t.includes("bullish") || t.includes("upgrade") || t.includes("more bullish") || t.includes("upside continuation")) return "verdict-pill-bull";
    if (t.includes("bearish") || t.includes("downgrade") || t.includes("above average") || t.includes("overextension") || t.includes("far above")) return "verdict-pill-bear";
    if (t.includes("no recent")) return "verdict-pill-neutral";
    return "verdict-pill-info";
  };

  return (
    <CardErrorBoundary label="Analyst price targets">
    <div className="card analyst-card">
      <div className="card-head">
        <div>
          <div className="kicker">Analyst price targets · ratings · catalysts</div>
          <div className="card-title">Analyst price targets</div>
        </div>
        <div className="research-controls">
          <button className="research-run-btn"
                  disabled={loading}
                  onClick={() => setRefreshKey(k => k + 1)}
                  title="Re-pull everything now. Unusual Whales rows refresh on their own every 2 minutes; this also bypasses the 30-minute Yahoo cache.">
            {loading ? "Loading…" : "Refresh"}
          </button>
        </div>
      </div>

      {error && (
        <div className="research-error">Error: {error}</div>
      )}

      {!data && !loading && !error && (
        <div className="research-empty">Loading analyst data for {ticker}…</div>
      )}

      {data && !data.data_available && (
        <div className="research-empty">
          No analyst data available for {ticker}. This is normal for very small caps,
          recent IPOs, or international tickers.
        </div>
      )}

      {data && data.data_available && (() => {
        const t = data.targets || {};
        const c = data.consensus || {};
        const v = data.verdict || {};
        const upside = t.upside_pct;
        const upsideCls = upside == null ? "" : upside > 5 ? "up" : upside < -5 ? "down" : "";
        const consensusCls = !c.label ? ""
          : ["Strong Buy", "Buy"].includes(c.label) ? "up"
          : ["Strong Sell", "Sell"].includes(c.label) ? "down" : "";
        return (
          <>
            {/* ── Stats grid ── */}
            <div className="analyst-stats-grid">
              <div className="analyst-stat" title="Current stock price the dashboard is using.">
                <div className="analyst-stat-lbl">Price</div>
                <div className="analyst-stat-val">{data.current_price != null ? "$" + Number(data.current_price).toFixed(2) : "—"}</div>
              </div>
              <div className="analyst-stat" title="Average analyst price target across all covering firms.">
                <div className="analyst-stat-lbl">Avg target</div>
                <div className="analyst-stat-val">{t.mean != null ? "$" + Number(t.mean).toFixed(2) : "—"}</div>
              </div>
              <div className="analyst-stat" title="Highest individual analyst target.">
                <div className="analyst-stat-lbl">High</div>
                <div className="analyst-stat-val up">{t.high != null ? "$" + Number(t.high).toFixed(2) : "—"}</div>
              </div>
              <div className="analyst-stat" title="Lowest individual analyst target.">
                <div className="analyst-stat-lbl">Low</div>
                <div className="analyst-stat-val down">{t.low != null ? "$" + Number(t.low).toFixed(2) : "—"}</div>
              </div>
              <div className="analyst-stat" title="Percentage from current price to average target. Positive = upside expected by analysts. Negative = trading above average target.">
                <div className="analyst-stat-lbl">Upside</div>
                <div className={`analyst-stat-val ${upsideCls}`}>
                  {upside != null ? (upside >= 0 ? "+" : "") + upside.toFixed(1) + "%" : "—"}
                </div>
              </div>
              <div className="analyst-stat" title="Aggregate consensus rating from the most recent month's recommendation breakdown. Requires FINNHUB_API_KEY in .env to populate.">
                <div className="analyst-stat-lbl">Consensus</div>
                <div className={`analyst-consensus ${consensusCls}`}>
                  {c.label && c.label !== "—" ? (
                    <span className="analyst-stat-val">
                      {c.label}
                      {c.score != null && <span className="analyst-score-num"> {c.score}</span>}
                    </span>
                  ) : (
                    <span className="analyst-finnhub-hint" title="Set FINNHUB_API_KEY in .env to enable consensus, analyst count, and trend.">
                      —<span className="analyst-needs-finnhub">needs Finnhub</span>
                    </span>
                  )}
                </div>
              </div>
              <div className="analyst-stat" title="Number of analysts contributing to the price target consensus. Comes from Finnhub.">
                <div className="analyst-stat-lbl">Analysts</div>
                <div className="analyst-stat-val">
                  {t.num_analysts != null
                    ? t.num_analysts
                    : <span className="analyst-needs-finnhub">needs Finnhub</span>}
                </div>
              </div>
              <div className="analyst-stat" title="Whether sentiment has shifted bullish, bearish, or stayed stable across the last 3 months. Requires Finnhub.">
                <div className="analyst-stat-lbl">Trend</div>
                <div className={`analyst-stat-val analyst-trend-${c.trend || "none"}`}>
                  {c.trend === "more_bullish" ? "↑ Bullish"
                   : c.trend === "more_bearish" ? "↓ Bearish"
                   : c.trend === "stable" ? "→ Stable"
                   : <span className="analyst-needs-finnhub">needs Finnhub</span>}
                </div>
              </div>
            </div>

            {/* ── Consensus breakdown bar ── */}
            {c.breakdown && c.breakdown.total > 0 && (() => {
              const bd = c.breakdown;
              const pct = (n) => bd.total > 0 ? (n / bd.total * 100) : 0;
              return (
                <div className="analyst-consensus-bar" title={`Latest consensus: ${bd.strong_buy} Strong Buy, ${bd.buy} Buy, ${bd.hold} Hold, ${bd.sell} Sell, ${bd.strong_sell} Strong Sell`}>
                  <div className="analyst-bar-segment analyst-bar-strong-buy" style={{width: pct(bd.strong_buy) + "%"}} title={`Strong Buy: ${bd.strong_buy}`} />
                  <div className="analyst-bar-segment analyst-bar-buy" style={{width: pct(bd.buy) + "%"}} title={`Buy: ${bd.buy}`} />
                  <div className="analyst-bar-segment analyst-bar-hold" style={{width: pct(bd.hold) + "%"}} title={`Hold: ${bd.hold}`} />
                  <div className="analyst-bar-segment analyst-bar-sell" style={{width: pct(bd.sell) + "%"}} title={`Sell: ${bd.sell}`} />
                  <div className="analyst-bar-segment analyst-bar-strong-sell" style={{width: pct(bd.strong_sell) + "%"}} title={`Strong Sell: ${bd.strong_sell}`} />
                </div>
              );
            })()}

            {/* ── Verdict tag pills ── */}
            {v.tags && v.tags.length > 0 && (
              <div className="analyst-verdict-row">
                {v.tags.map((tag, i) => (
                  <span key={i} className={`verdict-pill ${tagClass(tag)}`}>{tag}</span>
                ))}
              </div>
            )}

            {/* ── Trading warnings ── two-column layout: covered calls
                on the left, cash-secured puts on the right. Same root
                analyst data, strategy-specific implications. Hidden if
                the underlying data triggers no warnings for that side. */}
            {((v.call_warnings && v.call_warnings.length > 0 && (strategyMode === "both" || strategyMode === "cc" || !strategyMode)) ||
              (v.put_warnings && v.put_warnings.length > 0 && (strategyMode === "both" || strategyMode === "csp" || !strategyMode))) && (
              <div className="analyst-warnings-row">
                {v.call_warnings && v.call_warnings.length > 0 && (strategyMode === "both" || strategyMode === "cc" || !strategyMode) && (
                  <div className="analyst-warnings analyst-warnings-cc">
                    <div className="analyst-warnings-title">Selling covered calls</div>
                    <ul>
                      {v.call_warnings.map((w, i) => (<li key={i}>{w}</li>))}
                    </ul>
                  </div>
                )}
                {v.put_warnings && v.put_warnings.length > 0 && (strategyMode === "both" || strategyMode === "csp" || !strategyMode) && (
                  <div className="analyst-warnings analyst-warnings-csp">
                    <div className="analyst-warnings-title">Selling cash-secured puts</div>
                    <ul>
                      {v.put_warnings.map((w, i) => (<li key={i}>{w}</li>))}
                    </ul>
                  </div>
                )}
              </div>
            )}
            {(v.intraday_signals && v.intraday_signals.length > 0) && (
              <div className="analyst-warnings analyst-warnings-intraday">
                <div className="analyst-warnings-title">Intraday catalyst signals</div>
                <ul>
                  {v.intraday_signals.map((w, i) => (
                    <li key={i}>{w}</li>
                  ))}
                </ul>
              </div>
            )}

            {/* ── History table ── */}
            {data.history && data.history.length > 0 && (
              <div className="analyst-history">
                <div className="analyst-history-title">
                  Recent analyst updates ({data.history.length})
                  <span className="analyst-source-tag" title={`Data source: ${data.source}`}> · {data.source}</span>
                </div>
                <div className="analyst-history-table">
                  <div className="analyst-history-head">
                    <span title="Date the analyst published this rating change or price target update, and the minute it printed (Eastern) when Unusual Whales carried it. Most recent first.">Date</span>
                    <span title="Investment bank or research firm that issued the call (e.g. Morgan Stanley, JP Morgan, Wedbush), and the analyst when known.">Firm</span>
                    <span title="Type of update. Upgrade = rating raised. Downgrade = rating lowered. Initiate = first time covering. Target = price target changed but rating unchanged. Reiterate = no change to either.">Action</span>
                    <span title="Rating change. Shows prior rating → new rating when the rating moved. Bullish ratings (Buy, Outperform, Overweight) in green. Bearish (Sell, Underperform) in red. Hold/Neutral in gray.">Rating</span>
                    <span title="Price target. Shows prior target → new target when changed. Single value when only the rating moved or this is an initiation.">Target</span>
                    <span title="Percentage change in the price target from prior to new. Positive (green) = target raised. Negative (red) = target lowered. Blank = no prior target available (initiations or rating-only changes).">Δ</span>
                  </div>
                  {data.history.slice(0, 30).map((h, i) => {
                    const tcCls = h.target_change_pct == null ? ""
                      : h.target_change_pct > 0 ? "up"
                      : h.target_change_pct < 0 ? "down" : "";
                    return (
                      <div key={i} className="analyst-history-row">
                        <span className="muted">
                          {h.date || "—"}
                          {h.time_et ? <span className="analyst-time" title="Printed at this time, Eastern (Unusual Whales)">{h.time_et}</span> : null}
                        </span>
                        <span className="analyst-firm">
                          {h.firm || "—"}
                          {h.analyst ? <span className="analyst-name" title="Analyst">{h.analyst}</span> : null}
                        </span>
                        <span className={`analyst-action-pill ${actionClass(h.action_class)}`}>
                          {actionLabel(h.action_class)}
                        </span>
                        <span className="analyst-grade-cell">
                          {h.prior_grade && h.new_grade && h.prior_grade !== h.new_grade ? (
                            <>
                              <span className={`grade-pill ${gradeClass(h.prior_grade)}`}>{h.prior_grade}</span>
                              <span className="grade-arrow"> → </span>
                              <span className={`grade-pill ${gradeClass(h.new_grade)}`}>{h.new_grade}</span>
                            </>
                          ) : h.new_grade ? (
                            <span className={`grade-pill ${gradeClass(h.new_grade)}`}>{h.new_grade}</span>
                          ) : "—"}
                        </span>
                        <span className="analyst-target-cell">
                          {h.prior_target && h.new_target && h.prior_target !== h.new_target ? (
                            <>
                              <span className="muted">${h.prior_target.toFixed(0)}</span>
                              <span className="muted"> → </span>
                              <span>${h.new_target.toFixed(0)}</span>
                            </>
                          ) : h.new_target ? (
                            <span>${h.new_target.toFixed(0)}</span>
                          ) : "—"}
                        </span>
                        <span className={`analyst-target-change ${tcCls}`}>
                          {h.target_change_pct != null
                            ? (h.target_change_pct > 0 ? "+" : "") + h.target_change_pct.toFixed(1) + "%"
                            : "—"}
                        </span>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </>
        );
      })()}
    </div>
    </CardErrorBoundary>
  );
}

function PullbackProfileCard({ ticker, currentPrice, livePrice, apiFetch }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);
  const [basingData, setBasingData] = useState(null);
  // Direction toggle — "short" = sell at open, cover lower (open→low pullback);
  // "long" = buy at open, sell higher (open→high pop). Persisted in localStorage.
  const PB_DIR_KEY = "weeklyOptionsTimer.pullback.direction.v1";
  const [direction, setDirection] = useState(() => {
    try { return localStorage.getItem(PB_DIR_KEY) || "short"; } catch { return "short"; }
  });
  useEffect(() => {
    try { localStorage.setItem(PB_DIR_KEY, direction); } catch {}
  }, [direction]);

  // Historical pullback profile — fetch once per ticker
  useEffect(() => {
    let cancelled = false;
    // The last symbol's statistics and session go at once (v5.51).
    setData(null); setBasingData(null); setError(null);
    (async () => {
      setLoading(true);
      try {
        const r = await apiFetch(`/api/pullback_profile?symbol=${encodeURIComponent(ticker)}&days=180`);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const j = await r.json();
        if (cancelled) return;
        if (j.error) {
          setError(j.error);
          setData(null);
        } else {
          setData(j);
          setError(null);
        }
      } catch (e) {
        if (!cancelled) setError(String(e));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [ticker]);

  // Today's session OHL — same endpoint as BasingCard, polled every 30s
  // during market hours. Schwab cache makes this cheap.
  const isMarketOpen = () => {
    const fmt = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York",
      weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false,
    });
    const parts = fmt.formatToParts(new Date());
    const wd = parts.find(p => p.type === "weekday")?.value;
    const hh = parseInt(parts.find(p => p.type === "hour")?.value || "0", 10);
    const mm = parseInt(parts.find(p => p.type === "minute")?.value || "0", 10);
    if (wd === "Sat" || wd === "Sun") return false;
    const minutes = hh * 60 + mm;
    return minutes >= 570 && minutes < 960;
  };
  useEffect(() => {
    let cancelled = false;
    const tick = async () => {
      try {
        const r = await apiFetch(`/api/basing?symbol=${encodeURIComponent(ticker)}&weeks=4`);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const j = await r.json();
        if (!cancelled && !j.error) setBasingData(j);
      } catch {}
    };
    tick();
    let timer = null;
    if (isMarketOpen()) {
      timer = setInterval(() => {
        if (document.hidden) return;
        if (!isMarketOpen()) return;
        tick();
      }, 30000);
    }
    return () => { cancelled = true; if (timer) clearInterval(timer); };
  }, [ticker]);

  if (loading && !data) {
    return (
      <div className="card pullback-card">
        <div className="card-head">
          <div>
            <div className="kicker">Open behavior · pullback profile</div>
            <div className="card-title">Open-to-low / open-to-high</div>
          </div>
        </div>
        <div className="muted" style={{padding: "16px 0"}}>Loading historical pullback stats.</div>
      </div>
    );
  }
  if (error || !data || data.samples === 0) {
    return null;  // hide if not enough data
  }
  const fmt$ = (v) => v == null ? "—" : "$" + v.toFixed(2);
  const isShort = direction === "short";

  // Today's setup
  const live = livePrice ?? currentPrice;
  const sessionOpen = basingData?.session_open;
  const sessionLow = basingData?.session_low;
  const sessionHigh = basingData?.session_high;
  const prevClose = basingData?.prev_close;
  const todayGapPct = (sessionOpen && prevClose) ? ((sessionOpen - prevClose) / prevClose) * 100 : null;
  const todayPullbackSoFar = (sessionOpen && sessionLow) ? Math.max(0, ((sessionOpen - sessionLow) / sessionOpen) * 100) : null;
  const todayPopSoFar = (sessionOpen && sessionHigh) ? Math.max(0, ((sessionHigh - sessionOpen) / sessionOpen) * 100) : null;
  const fromOpenNow = (sessionOpen && live) ? ((live - sessionOpen) / sessionOpen) * 100 : null;

  // Pick the relevant subset for the current direction.
  // Short: gap-up days are most relevant (strong open → fade).
  // Long: gap-down days OR overall (weak open → recovery), but
  // if today gapped up, overall is the appropriate sample.
  let primaryGroup, primaryLabel;
  if (isShort) {
    const useGap = todayGapPct != null && todayGapPct >= 1.0 && data.gap_up?.n >= 15;
    primaryGroup = useGap ? data.gap_up : data.overall;
    primaryLabel = useGap ? `Gap-up days (≥1%, n=${data.gap_up.n})` : `All days (n=${data.overall.n})`;
  } else {
    // Long side: if today gapped DOWN ≥ 1%, prefer the gap-down sample
    // (recovery from a weak open). Otherwise use overall.
    const useGapDown = todayGapPct != null && todayGapPct <= -1.0 && data.gap_down?.n >= 15;
    primaryGroup = useGapDown ? data.gap_down : data.overall;
    primaryLabel = useGapDown ? `Gap-down days (≤-1%, n=${data.gap_down.n})` : `All days (n=${data.overall.n})`;
  }
  // Pick stats block by direction
  const primary = isShort ? primaryGroup.short : primaryGroup.long;

  // Suggested levels — flipped per direction
  const targetPct = primary.median;
  const stretchPct = primary.p75;
  const targetPrice = sessionOpen
    ? (isShort ? sessionOpen * (1 - targetPct / 100) : sessionOpen * (1 + targetPct / 100))
    : null;
  const stretchPrice = sessionOpen
    ? (isShort ? sessionOpen * (1 - stretchPct / 100) : sessionOpen * (1 + stretchPct / 100))
    : null;
  const stopPrice = sessionOpen
    ? (isShort ? sessionOpen * (1 + (primary.median * 0.5) / 100)
                : sessionOpen * (1 - (primary.median * 0.5) / 100))
    : null;

  // Verdict — direction-specific reasoning
  let verdict = null, verdictReason = null, verdictCls = null;
  const goAwayPct = isShort
    ? (primaryGroup.gap_and_go_pct ?? primary.open_eq_low_pct)  // % chance of running away (open=low)
    : primary.open_eq_high_pct;                                  // % chance open=high (no buy opportunity)
  const todaySoFar = isShort ? todayPullbackSoFar : todayPopSoFar;
  if (todayGapPct == null || sessionOpen == null) {
    verdict = "No setup yet";
    verdictReason = "Waiting for today's open price.";
    verdictCls = "verdict-wait";
  } else if (isShort && todayGapPct < 0.3) {
    verdict = "No setup";
    verdictReason = "Stock did not gap up. Short-the-open thesis requires a strong open.";
    verdictCls = "verdict-wait";
  } else if (!isShort && todayGapPct > -0.3 && Math.abs(todayGapPct) < 0.3) {
    verdict = "Mixed setup";
    verdictReason = "No clear gap. Buy-the-open works best on a meaningful gap up or down.";
    verdictCls = "verdict-wait";
  } else if (goAwayPct != null && goAwayPct >= 35) {
    verdict = isShort ? "Avoid short" : "Avoid long";
    verdictReason = isShort
      ? `${goAwayPct.toFixed(0)}% of similar days were gap-and-go (open = low). Risk of running away.`
      : `${goAwayPct.toFixed(0)}% of similar days had open = high (no pop). Risk of fading immediately.`;
    verdictCls = "verdict-avoid";
  } else if (todaySoFar != null && todaySoFar >= primary.median * 0.8) {
    verdict = isShort ? "Already pulled back" : "Already popped";
    verdictReason = isShort
      ? `Already ${todaySoFar.toFixed(2)}% below open. Most of the typical pullback (${primary.median.toFixed(2)}% median) is already done.`
      : `Already ${todaySoFar.toFixed(2)}% above open. Most of the typical pop (${primary.median.toFixed(2)}% median) is already done.`;
    verdictCls = "verdict-wait";
  } else if (isShort && fromOpenNow != null && fromOpenNow > 0.5) {
    verdict = "Wait for fade";
    verdictReason = `Still ${fromOpenNow >= 0 ? "+" : ""}${fromOpenNow.toFixed(2)}% above open. Better entry near open or above.`;
    verdictCls = "verdict-partial";
  } else if (!isShort && fromOpenNow != null && fromOpenNow < -0.5) {
    verdict = "Wait for bounce";
    verdictReason = `Still ${fromOpenNow.toFixed(2)}% below open. Better entry near open or below.`;
    verdictCls = "verdict-partial";
  } else {
    verdict = isShort ? "Tradable short" : "Tradable long";
    verdictReason = isShort
      ? `Typical pullback ${primary.median.toFixed(2)}% (median) on ${primaryLabel.toLowerCase()}. Open-eq-low rate ${goAwayPct.toFixed(0)}%.`
      : `Typical pop ${primary.median.toFixed(2)}% (median) on ${primaryLabel.toLowerCase()}. Open-eq-high rate ${goAwayPct.toFixed(0)}%.`;
    verdictCls = "verdict-sell";
  }

  const thresholds = primary.thresholds || {};

  return (
    <div className="card pullback-card">
      <div className="card-head">
        <div>
          <div className="kicker">{isShort ? "Short the open · pullback profile" : "Buy the open · pop profile"}</div>
          <div className="card-title">{isShort ? "Open-to-low pullback" : "Open-to-high pop"} · {data.lookback_days}d history</div>
        </div>
        <div className="pullback-card-tools">
          <div className="kicker" title="Sample size for the primary distribution">
            {primaryLabel}
          </div>
          <div className="basing-toggle" title="Switch between short-the-open (pullback) and buy-the-open (pop) views">
            <button className={isShort ? "active" : ""}
                    onClick={() => setDirection("short")}
                    title="Short the open. Sell at open, cover at the typical intraday low.">Short</button>
            <button className={!isShort ? "active" : ""}
                    onClick={() => setDirection("long")}
                    title="Buy the open. Buy at open, sell at the typical intraday high.">Long</button>
          </div>
        </div>
      </div>

      <div className={`basing-verdict ${verdictCls}`}>
        <div className="basing-verdict-label">{verdict}</div>
        <div className="basing-verdict-reason">{verdictReason}</div>
      </div>

      {/* Primary stats grid */}
      <div className="pullback-grid">
        <div className="pullback-stat">
          <div className="pullback-stat-label" title={isShort ? "Median percentage drop from open to intraday low" : "Median percentage rise from open to intraday high"}>{isShort ? "Median pullback" : "Median pop"}</div>
          <div className="pullback-stat-val">{fmtPct(primary.median)}</div>
        </div>
        <div className="pullback-stat">
          <div className="pullback-stat-label" title={isShort ? "75th percentile — pullback exceeded on 25% of days" : "75th percentile — pop exceeded on 25% of days"}>75th %ile</div>
          <div className="pullback-stat-val">{fmtPct(primary.p75)}</div>
        </div>
        <div className="pullback-stat">
          <div className="pullback-stat-label" title={isShort ? "90th percentile — pullback exceeded on 10% of days" : "90th percentile — pop exceeded on 10% of days"}>90th %ile</div>
          <div className="pullback-stat-val">{fmtPct(primary.p90)}</div>
        </div>
        <div className="pullback-stat">
          <div className="pullback-stat-label" title={isShort
            ? "Frequency of days where the open was the intraday low (gap-and-go rate). Higher = more risk for shorts."
            : "Frequency of days where the open was the intraday high (no pop). Higher = more risk for longs."}>{isShort ? "Open = low" : "Open = high"}</div>
          <div className="pullback-stat-val">{fmtPct(goAwayPct)}</div>
        </div>
      </div>

      {/* Threshold table — frequency of pullback ≥ X% */}
      <div className="pullback-thresholds">
        <div className="pullback-thresholds-title" title={isShort
          ? "How often the stock pulled back at least X% from the open over the lookback period"
          : "How often the stock popped at least X% above the open over the lookback period"}>{isShort ? "Pullback frequency" : "Pop frequency"}</div>
        <div className="pullback-thresholds-grid">
          {[0.25, 0.50, 0.75, 1.00, 1.50, 2.00].map(t => {
            const v = thresholds[t.toString()];
            return (
              <div key={t} className="pullback-thresh">
                <div className="pullback-thresh-label" title={isShort
                  ? `Frequency of days where the open-to-low pullback exceeded ${t.toFixed(2)}%`
                  : `Frequency of days where the open-to-high pop exceeded ${t.toFixed(2)}%`}>≥ {t.toFixed(2)}%</div>
                <div className="pullback-thresh-val">{v ? v.pct.toFixed(0) + "%" : "—"}</div>
              </div>
            );
          })}
        </div>
      </div>

      {/* Today's setup */}
      <div className="pullback-today">
        <div className="pullback-today-title" title="Live values for today's session vs the historical pullback profile">Today</div>
        <div className="pullback-today-grid">
          <div className="pullback-today-stat">
            <div className="pullback-today-label" title="Today's opening print at 9:30am ET">Open</div>
            <div className="pullback-today-val">{fmt$(sessionOpen)}</div>
          </div>
          <div className="pullback-today-stat">
            <div className="pullback-today-label" title="Percent gap from yesterday's close to today's open">Gap</div>
            <div className={`pullback-today-val ${todayGapPct != null && todayGapPct >= 0 ? "up" : "down"}`}>
              {fmtPct(todayGapPct)}
            </div>
          </div>
          <div className="pullback-today-stat">
            <div className="pullback-today-label" title="Current price as a percentage of today's open. Negative = pulled back below open">Now</div>
            <div className={`pullback-today-val ${fromOpenNow != null && fromOpenNow >= 0 ? "up" : "down"}`}>
              {fromOpenNow != null ? (fromOpenNow >= 0 ? "+" : "") + fromOpenNow.toFixed(2) + "%" : "—"}
            </div>
          </div>
          <div className="pullback-today-stat">
            <div className="pullback-today-label" title={isShort
              ? "Open-to-low pullback so far today. Compare to historical median to see if a typical pullback has already happened"
              : "Open-to-high pop so far today. Compare to historical median to see if a typical pop has already happened"}>{isShort ? "LoD pullback" : "HoD pop"}</div>
            <div className={`pullback-today-val ${isShort ? "down" : "up"}`}>
              {(() => {
                const v = isShort ? todayPullbackSoFar : todayPopSoFar;
                if (v == null) return "—";
                return (isShort ? "-" : "+") + v.toFixed(2) + "%";
              })()}
            </div>
          </div>
        </div>
      </div>

      {/* Suggested levels — only show when verdict is short-friendly */}
      {(verdictCls === "verdict-sell" || verdictCls === "verdict-partial") && sessionOpen && (
        <div className="pullback-levels">
          <div className="pullback-levels-title" title={isShort
            ? "Price levels for entering and managing a short-the-open trade based on historical pullback statistics"
            : "Price levels for entering and managing a buy-the-open trade based on historical pop statistics"}>
            {isShort ? "Suggested short levels" : "Suggested long levels"}
          </div>
          <div className="pullback-levels-grid">
            <div className="pullback-level">
              <div className="pullback-level-label" title={isShort
                ? "Best price area to enter a short. At or above the open captures the largest typical pullback"
                : "Best price area to enter a long. At or below the open captures the largest typical pop"}>Entry zone</div>
              <div className="pullback-level-val">{isShort ? "≥" : "≤"} {fmt$(sessionOpen)}</div>
              <div className="pullback-level-sub">{isShort ? "at or above open" : "at or below open"}</div>
            </div>
            <div className="pullback-level">
              <div className="pullback-level-label" title={isShort
                ? "Conservative cover price — the median historical open-to-low pullback. Half of historical days reach this level"
                : "Conservative profit target — the median historical open-to-high pop. Half of historical days reach this level"}>{isShort ? "Cover target" : "Profit target"}</div>
              <div className={`pullback-level-val ${isShort ? "down" : "up"}`}>{fmt$(targetPrice)}</div>
              <div className="pullback-level-sub">{isShort ? "median pullback" : "median pop"}</div>
            </div>
            <div className="pullback-level">
              <div className="pullback-level-label" title={isShort
                ? "Aggressive cover price — the 75th percentile pullback. Only 25% of historical days reach this level"
                : "Aggressive profit target — the 75th percentile pop. Only 25% of historical days reach this level"}>Stretch target</div>
              <div className={`pullback-level-val ${isShort ? "down" : "up"}`}>{fmt$(stretchPrice)}</div>
              <div className="pullback-level-sub">75th %ile</div>
            </div>
            <div className="pullback-level">
              <div className="pullback-level-label" title={isShort
                ? "If price pushes this far above open with no pullback yet, the short-the-open thesis has failed. Stop loss level"
                : "If price drops this far below open with no pop yet, the buy-the-open thesis has failed. Stop loss level"}>Stop</div>
              <div className={`pullback-level-val ${isShort ? "up" : "down"}`}>{fmt$(stopPrice)}</div>
              <div className="pullback-level-sub">{isShort ? "half median above" : "half median below"}</div>
            </div>
          </div>
          {live && targetPrice && stopPrice && (() => {
            // R:R = reward / risk. For short: reward = live - target (cover lower), risk = stop - live (stop above).
            //                     For long: reward = target - live (sell higher), risk = live - stop (stop below).
            const reward = isShort ? (live - targetPrice) : (targetPrice - live);
            const risk = isShort ? (stopPrice - live) : (live - stopPrice);
            const rr = risk > 0 ? (reward / risk) : null;
            return (
              <div className="pullback-rr">
                R:R from current {fmt$(live)} = <b>{rr != null ? rr.toFixed(2) : "—"}</b>
                {rr != null && rr >= 2 && <span className="rr-good"> · good</span>}
                {rr != null && rr < 1 && <span className="rr-bad"> · poor</span>}
              </div>
            );
          })()}
        </div>
      )}

      {/* Conditional — show strong-gap and high-rvol blocks when sample sufficient */}
      {(data.strong_gap || data.high_rvol) && (() => {
        const sg = data.strong_gap ? (isShort ? data.strong_gap.short : data.strong_gap.long) : null;
        const hr = data.high_rvol ? (isShort ? data.high_rvol.short : data.high_rvol.long) : null;
        const eqKey = isShort ? "open_eq_low_pct" : "open_eq_high_pct";
        const eqLabel = isShort ? "Open=low" : "Open=high";
        return (
          <div className="pullback-conditions">
            {sg && (
              <div className="pullback-cond">
                <div className="pullback-cond-label" title="Days where the open gapped up at least 3% from prior close. Strong gaps tend to behave differently than normal gap-ups">Strong gap (≥3%, n={data.strong_gap.n})</div>
                <div className="pullback-cond-vals">
                  <span title={isShort ? "Median open-to-low pullback on strong-gap days" : "Median open-to-high pop on strong-gap days"}><span style={{color: "var(--fg-3)"}}>Median</span> <b>{fmtPct(sg.median)}</b></span>
                  <span title={isShort ? "75th percentile pullback on strong-gap days" : "75th percentile pop on strong-gap days"}><span style={{color: "var(--fg-3)"}}>p75</span> <b>{fmtPct(sg.p75)}</b></span>
                  <span title={isShort ? "Frequency the open was the day's low on strong-gap days" : "Frequency the open was the day's high on strong-gap days"}><span style={{color: "var(--fg-3)"}}>{eqLabel}</span> <b>{fmtPct(sg[eqKey])}</b></span>
                </div>
              </div>
            )}
            {hr && (
              <div className="pullback-cond">
                <div className="pullback-cond-label" title="Days where today's volume was in the top 25% of recent volume distribution. High relative volume often signals a catalyst is driving the stock">High rel. volume (top 25%, n={data.high_rvol.n})</div>
                <div className="pullback-cond-vals">
                  <span title={isShort ? "Median open-to-low pullback on high relative volume days" : "Median open-to-high pop on high relative volume days"}><span style={{color: "var(--fg-3)"}}>Median</span> <b>{fmtPct(hr.median)}</b></span>
                  <span title={isShort ? "75th percentile pullback on high relative volume days" : "75th percentile pop on high relative volume days"}><span style={{color: "var(--fg-3)"}}>p75</span> <b>{fmtPct(hr.p75)}</b></span>
                  <span title={isShort ? "Frequency the open was the day's low on high volume days" : "Frequency the open was the day's high on high volume days"}><span style={{color: "var(--fg-3)"}}>{eqLabel}</span> <b>{fmtPct(hr[eqKey])}</b></span>
                </div>
              </div>
            )}
          </div>
        );
      })()}

      {/* Custom backtest — user-driven win rate at a specific target */}
      <PullbackBacktest
        ticker={ticker}
        direction={direction}
        defaultTarget={primary.median}
        apiFetch={apiFetch}
      />

      {/* Gap behavior split — only when gap-up sample exists */}
      {data.gap_up && data.gap_up.n >= 10 && data.gap_up.gap_and_go_pct != null && (
        <div className="pullback-split">
          <div className="pullback-split-title" title="How gap-up days resolved historically: ran straight up (gap-and-go), pulled back then closed near or above open (normal pullback), or faded all day (gap fade)">Gap-up day breakdown</div>
          <div className="pullback-split-bar">
            <div className="pullback-split-seg seg-gandgo"
                 style={{width: `${data.gap_up.gap_and_go_pct}%`}}
                 title={`Gap-and-go: ${data.gap_up.gap_and_go_pct.toFixed(0)}% — open was the low`}>
              {data.gap_up.gap_and_go_pct >= 10 && data.gap_up.gap_and_go_pct.toFixed(0) + "%"}
            </div>
            <div className="pullback-split-seg seg-normal"
                 style={{width: `${data.gap_up.normal_pullback_pct}%`}}
                 title={`Normal pullback: ${data.gap_up.normal_pullback_pct.toFixed(0)}% — pulled back then closed near or above open`}>
              {data.gap_up.normal_pullback_pct >= 10 && data.gap_up.normal_pullback_pct.toFixed(0) + "%"}
            </div>
            <div className="pullback-split-seg seg-fade"
                 style={{width: `${data.gap_up.gap_fade_pct}%`}}
                 title={`Gap fade: ${data.gap_up.gap_fade_pct.toFixed(0)}% — closed below open by ≥0.5%`}>
              {data.gap_up.gap_fade_pct >= 10 && data.gap_up.gap_fade_pct.toFixed(0) + "%"}
            </div>
          </div>
          <div className="pullback-split-legend">
            <span><i className="legend-sw seg-gandgo"></i>Gap & go</span>
            <span><i className="legend-sw seg-normal"></i>Normal pullback</span>
            <span><i className="legend-sw seg-fade"></i>Gap fade</span>
          </div>
        </div>
      )}
    </div>
  );
}

function BasingCard({ ticker, weeks, apiFetch, livePrice }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);
  // Toggle: "time" shows minutes-at-price heatmap; "volume" shows shares-at-price.
  // Persisted so the user's last view sticks across reloads.
  const BASING_PREFS_KEY = "weeklyOptionsTimer.basing.prefs.v1";
  const _basingPrefs = (() => {
    try {
      const raw = localStorage.getItem(BASING_PREFS_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch { return null; }
  })();
  const [viewMode, setViewMode] = useState(_basingPrefs?.viewMode ?? "time");
  // Overlay: when true, draw the OTHER mode's heatmap as a horizontal bar
  // beneath each price row so user can scan extreme volume / time levels.
  const [showOverlay, setShowOverlay] = useState(_basingPrefs?.showOverlay ?? false);
  // Persist any pref change
  useEffect(() => {
    try {
      localStorage.setItem(BASING_PREFS_KEY, JSON.stringify({ viewMode, showOverlay }));
    } catch {}
  }, [viewMode, showOverlay]);

  const isMarketOpen = () => {
    const fmt = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York",
      weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false,
    });
    const parts = fmt.formatToParts(new Date());
    const wd = parts.find(p => p.type === "weekday")?.value;
    const hh = parseInt(parts.find(p => p.type === "hour")?.value || "0", 10);
    const mm = parseInt(parts.find(p => p.type === "minute")?.value || "0", 10);
    if (wd === "Sat" || wd === "Sun") return false;
    const minutes = hh * 60 + mm;
    return minutes >= 570 && minutes < 960;
  };

  useEffect(() => {
    let cancelled = false;
    setData(null); setError(null);   // the last symbol's levels go at once (v5.51)
    const tick = async () => {
      // Outside market hours: still fetch once on mount so we can show
      // a snapshot, but don't keep polling.
      try {
        setLoading(true);
        const r = await apiFetch(`/api/basing?symbol=${ticker}&weeks=${weeks}`);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const j = await r.json();
        if (cancelled) return;
        if (j.error) {
          setError(j.error);
          setData(null);
        } else {
          setData(j);
          setError(null);
        }
      } catch (e) {
        if (!cancelled) setError(String(e));
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    tick();
    let timer = null;
    if (isMarketOpen()) {
      timer = setInterval(() => {
        if (document.hidden) return;
        if (!isMarketOpen()) return;
        tick();
      }, 30000);
    }
    return () => { cancelled = true; if (timer) clearInterval(timer); };
  }, [ticker, weeks]);

  if (error) {
    return (
      <div className="card basing-card">
        <div className="card-head">
          <div>
            <div className="kicker">Mean reversion · today's basing</div>
            <div className="card-title">Intraday basing levels</div>
          </div>
        </div>
        <div className="muted" style={{padding: "16px 0"}}>Couldn't load profile: {error}</div>
      </div>
    );
  }
  if (!data) {
    return (
      <div className="card basing-card">
        <div className="card-head">
          <div>
            <div className="kicker">Mean reversion · today's basing</div>
            <div className="card-title">Intraday basing levels</div>
          </div>
        </div>
        <div className="muted" style={{padding: "16px 0"}}>{loading ? "Loading…" : "No data."}</div>
      </div>
    );
  }
  const fmt$ = (v) => v == null ? "—" : "$" + v.toFixed(2);

  // Live today % — recomputed every 5s as livePrice updates.
  // Falls back to server value if prev_close or livePrice missing.
  const livePct = (livePrice != null && data.prev_close)
    ? ((livePrice - data.prev_close) / data.prev_close) * 100
    : data.today_pct;

  // Histogram bin scaling
  const bins = data.bins || [];
  const maxTime = Math.max(1, ...bins.map(b => b.time_min));
  const maxVol  = Math.max(1, ...bins.map(b => b.volume));

  // Show in price-descending order so highest price is at the top
  const binsTopDown = [...bins].reverse();

  return (
    <div className="card basing-card">
      <div className="card-head">
        <div>
          <div className="kicker">Mean reversion · today's basing</div>
          <div className="card-title">
            Intraday basing levels {data.bounce_signal && <span className="basing-signal">Possible bounce setup</span>}
          </div>
        </div>
      </div>

      {/* Verdict banner — one-line covered-call timing recommendation */}
      {data.verdict && (() => {
        const cls = data.verdict === "Sell now" ? "verdict-sell"
                  : data.verdict === "Sell partial" ? "verdict-partial"
                  : data.verdict === "Avoid" ? "verdict-avoid"
                  : "verdict-wait";
        return (
          <div className={`basing-verdict ${cls}`}>
            <div className="basing-verdict-label">{data.verdict}</div>
            <div className="basing-verdict-reason">{data.verdict_reason}</div>
          </div>
        );
      })()}

      {/* Section 1: today vs typical weekday */}
      <div className="basing-row1">
        <div className="basing-stat">
          <div className="basing-stat-label" title="Today's percent change from yesterday's close">Today</div>
          <div className={`basing-stat-val ${livePct >= 0 ? "up" : "down"}`}>
            {fmtPct(livePct)}
          </div>
        </div>
        <div className="basing-stat">
          <div className="basing-stat-label" title={`Median close-to-prior-close % move on ${data.today_dow}s across the lookback window`}>Typical {data.today_dow} close</div>
          <div className="basing-stat-val">
            {fmtPct(data.typical_dow.median)}
          </div>
          <div className="basing-stat-sub" title={`10th to 90th percentile range of ${data.today_dow} closes`}>
            range {fmtPct(data.typical_dow.p10)} to {fmtPct(data.typical_dow.p90)}
            {" · "}n={data.typical_dow.samples}
          </div>
        </div>
        <div className="basing-stat">
          <div className="basing-stat-label" title="Whether today is moving more than 1.5x the typical range for this weekday">Status</div>
          <div className={`basing-stat-val ${data.stretched ? "down" : ""}`}
               title={data.stretched
                 ? "Today's move is 1.5x larger than the typical range for this weekday — a potential mean-reversion candidate"
                 : "Today's move is within the typical range for this weekday"}>
            {data.stretched ? "Stretched" : "Normal"}
          </div>
          <div className="basing-stat-sub"
               title={data.holding_base
                 ? "The last 30 minutes have stayed within 0.5% of the Point of Control — a bounce or breakdown setup may be forming"
                 : "Price is not yet consolidating near a high-volume level"}>
            {data.holding_base ? "holding base near POC" : "not basing yet"}
          </div>
        </div>
        <div className="basing-stat basing-ohlv">
          <div className="basing-ohlv-line" title="Today's open price">
            <span className="basing-ohlv-key">Open:</span>
            <span className="basing-ohlv-val">{fmt$(data.session_open)}</span>
          </div>
          <div className="basing-ohlv-line" title="Today's intraday high so far">
            <span className="basing-ohlv-key">High:</span>
            <span className="basing-ohlv-val up">
              {fmt$(data.session_high)}
              {data.prev_close && data.session_high
                ? <span className="basing-ohlv-pct"> ({((data.session_high - data.prev_close) / data.prev_close * 100).toFixed(2)}%)</span>
                : null}
            </span>
          </div>
          <div className="basing-ohlv-line" title="Today's intraday low so far">
            <span className="basing-ohlv-key">Low:</span>
            <span className="basing-ohlv-val down">
              {fmt$(data.session_low)}
              {data.prev_close && data.session_low
                ? <span className="basing-ohlv-pct"> ({((data.session_low - data.prev_close) / data.prev_close * 100).toFixed(2)}%)</span>
                : null}
            </span>
          </div>
          <div className="basing-ohlv-line" title="Total shares traded so far today">
            <span className="basing-ohlv-key">Volume:</span>
            <span className="basing-ohlv-val">{(data.session_volume || 0).toLocaleString()}</span>
          </div>
          <div className="basing-ohlv-line" title="Today's percent change from yesterday's close">
            <span className="basing-ohlv-key">Change:</span>
            <span className={`basing-ohlv-val ${livePct >= 0 ? "up" : "down"}`}>
              {fmtPct(livePct)}
            </span>
          </div>
        </div>
      </div>

      {/* Section 2: price-level heatmap — when did price visit each level */}
      {bins.length > 0 ? (
        <div className="basing-profile">
          {/* Header row: title + Time/Volume toggle + overlay toggle */}
          <div className="basing-profile-header">
            <div className="basing-profile-title">
              {viewMode === "time" ? "Time at price" : "Volume at price"}
              {showOverlay && viewMode === "time" ? " · with volume overlay" : ""}
              {" · today (15-min cells across session)"}
            </div>
            <div className="basing-toolbar">
              <div className="basing-toggle">
                <button className={viewMode === "time" ? "active" : ""}
                        onClick={() => setViewMode("time")}
                        title="Show minutes spent at each price">Time</button>
                <button className={viewMode === "volume" ? "active" : ""}
                        onClick={() => setViewMode("volume")}
                        title="Show shares traded at each price">Volume</button>
              </div>
              <button className={`basing-overlay-switch${showOverlay ? " on" : ""}`}
                      onClick={() => setShowOverlay(o => !o)}
                      title={viewMode === "time"
                        ? "Overlay total volume per price level"
                        : "Overlay total time per price level"}>
                <span className="basing-overlay-switch-label">Overlay</span>
                <span className="basing-overlay-switch-track">
                  <span className="basing-overlay-switch-knob"></span>
                </span>
              </button>
            </div>
          </div>
          <div className="basing-heatmap-timeaxis">
            <div className="basing-heatmap-time-spacer"></div>
            <div className="basing-heatmap-time-track">
              {/* Labels live in actual grid cells matching the heatmap
               * cell grid below (26 cols, 1px gap). This guarantees the
               * label sits over the correct cell regardless of width.
               * Labels mark the START of each hour, except 4:00 which
               * marks the END of the session (right edge of last cell). */}
              <span style={{gridColumn: "1"}}>9:30</span>
              <span style={{gridColumn: "3"}}>10:00</span>
              <span style={{gridColumn: "7"}}>11:00</span>
              <span style={{gridColumn: "11"}}>12:00</span>
              <span style={{gridColumn: "15"}}>1:00</span>
              <span style={{gridColumn: "19"}}>2:00</span>
              <span style={{gridColumn: "23"}}>3:00</span>
              <span style={{gridColumn: "26", justifySelf: "end"}}>4:00</span>
            </div>
            <div className="basing-heatmap-marker-spacer"></div>
          </div>
          <div className="basing-profile-rows">
            {(() => {
              // Pick the heat array based on view mode. Compute max for scaling.
              const heatField = viewMode === "volume" ? "vol_heat" : "heat";
              const overlayField = viewMode === "volume" ? "heat" : "vol_heat";
              let maxHeat = 0;
              for (const b of bins) {
                const arr = b[heatField];
                if (arr) {
                  for (const v of arr) {
                    if (v > maxHeat) maxHeat = v;
                  }
                }
              }
              if (maxHeat <= 0) maxHeat = 1;
              // For overlay: precompute per-row totals (sum across time cells)
              // and the max total so each row's overlay bar scales correctly.
              const overlayTotals = bins.map(b => {
                const arr = b[overlayField] || [];
                let s = 0;
                for (const v of arr) s += v;
                return s;
              });
              const maxOverlayTotal = Math.max(1, ...overlayTotals);
              // Identify the SINGLE row closest to live price for the
              // dashed current-price marker. Previously used a fixed $0.50
              // tolerance which caused 5+ rows to flag for low-priced
              // stocks where bin width was much smaller than $0.50.
              const livePriceForBand = livePrice ?? data.last_price;
              let closestIdx = -1;
              if (livePriceForBand && bins.length > 0) {
                let bestDist = Infinity;
                for (let k = 0; k < bins.length; k++) {
                  const d = Math.abs(bins[k].price - livePriceForBand);
                  if (d < bestDist) { bestDist = d; closestIdx = k; }
                }
              }
              return binsTopDown.map((b, i) => {
                const isPOC = data.poc_price && Math.abs(b.price - data.poc_price) < 0.0001;
                const isTPO = data.tpo_price && Math.abs(b.price - data.tpo_price) < 0.0001 && !isPOC;
                const inVA  = data.value_area_low != null && data.value_area_high != null
                  && b.price >= data.value_area_low && b.price <= data.value_area_high;
                // Convert top-down index back to original bins index for comparison
                const origIdx = bins.length - 1 - i;
                const isCurrent = origIdx === closestIdx;
                const heat = b[heatField] || [];
                // Per-row total of the overlay metric
                let rowOverlayTotal = 0;
                if (showOverlay) {
                  const oarr = b[overlayField] || [];
                  for (const v of oarr) rowOverlayTotal += v;
                }
                const overlayPct = showOverlay ? (rowOverlayTotal / maxOverlayTotal) * 100 : 0;
                const overlayLabel = viewMode === "volume"
                  ? `${rowOverlayTotal.toFixed(1)} min total`
                  : `${Math.round(rowOverlayTotal).toLocaleString()} shares total`;
                return (
                  <div key={i} className={`basing-profile-row${inVA ? " in-va" : ""}${isPOC ? " is-poc" : ""}${isTPO ? " is-tpo" : ""}${isCurrent ? " is-current" : ""}`}>
                    <div className="basing-profile-price">{fmt$(b.price)}</div>
                    <div className="basing-heatmap-cells">
                      {showOverlay && rowOverlayTotal > 0 && (
                        <div className="basing-row-overlay"
                             style={{ width: `${Math.max(1, overlayPct)}%` }}
                             title={`${fmt$(b.price)} · ${overlayLabel}`} />
                      )}
                      {heat.map((v, j) => {
                        const ratio = v / maxHeat;
                        const opacity = ratio === 0 ? 0 : Math.max(0.08, ratio);
                        const totalMins = 9 * 60 + 30 + j * 15;
                        const hh = Math.floor(totalMins / 60);
                        const mm = totalMins % 60;
                        const clock = `${hh > 12 ? hh - 12 : hh}:${mm.toString().padStart(2, "0")} ${hh >= 12 ? "PM" : "AM"}`;
                        const primaryStr = viewMode === "volume"
                          ? `${(v).toLocaleString()} shares`
                          : `${v.toFixed(1)} min`;
                        const tip = v > 0 ? `${clock} · ${primaryStr} at ${fmt$(b.price)}` : `${clock} · no activity`;
                        return (
                          <div key={j}
                               className="basing-heatmap-cell"
                               style={{
                                 backgroundColor: opacity > 0
                                   ? `rgba(29, 158, 117, ${opacity})`
                                   : "transparent",
                               }}
                               title={tip} />
                        );
                      })}
                    </div>
                    <div className="basing-profile-marker">
                      {isPOC && <span className="basing-tag tag-poc" title="Point of Control — price level with the most volume traded today">POC</span>}
                      {isTPO && <span className="basing-tag tag-tpo" title="Time Price Opportunity — price level where price spent the most time today">TPO</span>}
                      {isCurrent && <span className="basing-tag tag-now" title="Current price">●</span>}
                    </div>
                  </div>
                );
              });
            })()}
          </div>
          <div className="basing-legend">
            <span><i className="legend-sw legend-heat-light"></i>brief {viewMode === "volume" ? "trading" : "visit"}</span>
            <span><i className="legend-sw legend-heat-mid"></i>some {viewMode === "volume" ? "volume" : "time"}</span>
            <span><i className="legend-sw legend-heat-dark"></i>most {viewMode === "volume" ? "volume" : "time"}</span>
            <span><i className="legend-sw legend-va"></i>70% value area</span>
            {showOverlay && (
              <span><i className="legend-sw legend-overlay"></i>{viewMode === "volume" ? "time" : "volume"} overlay</span>
            )}
          </div>
        </div>
      ) : (
        <div className="muted" style={{padding: "16px 0"}}>No intraday data yet.</div>
      )}

      {/* Section 3: levels summary */}
      <div className="basing-levels">
        <div title="Point of Control — price level with the most volume traded today"><span className="basing-levels-label">POC</span><span className="basing-levels-val">{fmt$(data.poc_price)}</span></div>
        <div title="Time Price Opportunity — price level where price spent the most time today"><span className="basing-levels-label">TPO</span><span className="basing-levels-val">{fmt$(data.tpo_price)}</span></div>
        <div title="Value Area High — top of the 70% volume zone"><span className="basing-levels-label">VAH</span><span className="basing-levels-val">{fmt$(data.value_area_high)}</span></div>
        <div title="Value Area Low — bottom of the 70% volume zone"><span className="basing-levels-label">VAL</span><span className="basing-levels-val">{fmt$(data.value_area_low)}</span></div>
        <div title="Current live price"><span className="basing-levels-label">Now</span><span className="basing-levels-val">{fmt$(livePrice ?? data.last_price)}</span></div>
      </div>
    </div>
  );
}

function Recommendation({ rec }) {
  const icons = { success: "✓", warn: "!", info: "i", danger: "⚠" };
  return (
    <div className={`rec ${rec.kind}`}>
      <div className="icon">{icons[rec.kind]}</div>
      <div>
        <div className="title">{rec.title}</div>
        <div className="body">{rec.body}</div>
      </div>
    </div>
  );
}

function RecommendationPair({ rec, strategyMode }) {
  const mode = strategyMode || "both";
  const showCC = mode === "both" || mode === "cc";
  const showCSP = mode === "both" || mode === "csp";
  const icons = { success: "✓", warn: "!", info: "i", danger: "⚠" };
  const cc = rec && rec.cc ? rec.cc : { kind: rec?.kind || "info", title: rec?.title || "", body: rec?.body || "" };
  const csp = rec && rec.csp ? rec.csp : null;
  return (
    <div className="rec-pair">
      {showCC && (
        <div className={`rec rec-with-kicker ${cc.kind}`}
             title="Timing verdict for selling covered calls. Combines weekly price-vs-median historicals with the analyst overlay (fresh upgrades, target proximity, trend).">
          <div className="rec-kicker">For covered calls</div>
          <div className="rec-row">
            <div className="icon">{icons[cc.kind]}</div>
            <div>
              <div className="title">{cc.title}</div>
              <div className="body">{cc.body}</div>
            </div>
          </div>
        </div>
      )}
      {showCSP && csp && (
        <div className={`rec rec-with-kicker ${csp.kind}`}
             title="Timing verdict for selling cash-secured puts. Mirrors the CC engine with inverted directional bias: weakness favors short puts (rich premium, bounce bias), strength means wait. Analyst overlay also flipped: fresh upgrade reduces danger, fresh downgrade escalates it.">
          <div className="rec-kicker">For cash-secured puts</div>
          <div className="rec-row">
            <div className="icon">{icons[csp.kind]}</div>
            <div>
              <div className="title">{csp.title}</div>
              <div className="body">{csp.body}</div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function StrategyCard({ rank, score, reason, tag, name, termKey, structure, stats, note, tone, legs, frontExpLabel, backExpLabel, frontDte, selected, onSelect, Term }) {
  const toneColor = tone === "up" ? "var(--up)" : tone === "down" ? "var(--down)" : tone === "warn" ? "var(--warn)" : "var(--accent)";
  const isTop3 = rank <= 3;
  // Format each leg into a concrete trade ticket line.
  const tradeLines = (legs || []).map(L => {
    const action = L.qty < 0 ? "SELL" : "BUY";
    const qty = Math.abs(L.qty / 100);  // contracts (or 100-share blocks for stock)
    const side = (L.type || "").toUpperCase();
    const isStock = side === "STOCK";
    // Front vs back: front_dte ± a few days = front, otherwise back.
    const isFront = !frontDte || Math.abs((L.dte || 0) - frontDte) <= 7;
    const expLabel = isStock ? "" : (isFront ? frontExpLabel : backExpLabel);
    const dteText = isStock ? "" : (L.dte != null ? `${L.dte}d` : "");
    return {
      action,
      qty,
      side,
      strike: L.strike,
      expLabel,
      dteText,
      premium: L.premium,
    };
  });
  return (
    <div className={`strat-card ${selected ? "selected" : ""} ${isTop3 ? `top-${rank}` : ""}`} style={{borderTop: `2px solid ${toneColor}`}}>
      <div className="strat-head">
        <span className={`strat-rank ${isTop3 ? "top" : ""}`}>#{rank}</span>
        <span className="strat-fit" title={`fit score ${score} of 100`}>
          <span className="strat-fit-bar"><span className="strat-fit-bar-fill" style={{width: `${score}%`, background: toneColor}}></span></span>
          <span className="strat-fit-num">{score}</span>
        </span>
        <span className="strat-tag" style={{color: toneColor, borderColor: `color-mix(in oklch, ${toneColor}, transparent 70%)`}}>{tag}</span>
      </div>
      <div className="strat-name">
        {Term && termKey ? <Term k={termKey}>{name}</Term> : name}
      </div>
      {reason && <div className="strat-why">{reason}</div>}
      {tradeLines.length > 0 && (
        <div className="strat-legs">
          {tradeLines.map((L, i) => (
            <div key={i} className={`strat-leg ${L.action === "SELL" ? "sell" : "buy"}`}>
              <span className="leg-action">{L.action}</span>
              {L.qty !== 1 && <span className="leg-qty">{L.qty}×</span>}
              <span className={`leg-side ${L.side === "CALL" ? "call" : L.side === "PUT" ? "put" : "stock"}`}>{L.side}</span>
              <span className="leg-strike">{L.side === "STOCK" ? "" : `$${L.strike.toFixed(2)}`}</span>
              <span className="leg-exp">{L.expLabel}{L.dteText ? ` · ${L.dteText}` : ""}</span>
              {L.premium != null && L.premium > 0 && (
                <span className="leg-prem">${L.premium.toFixed(2)}</span>
              )}
            </div>
          ))}
        </div>
      )}
      <div className="strat-stats">
        {stats.map(([k, v]) => (
          <div key={k} className="strat-stat"><span>{k}</span><b>{v}</b></div>
        ))}
      </div>
      <div className="strat-note">{note}</div>
      <button className="strat-pl-btn" onClick={onSelect}>
        {selected ? "● Showing P/L" : "Show P/L →"}
      </button>
    </div>
  );
}

function PositionsCard({ positions, setPositions, showAdd, setShowAdd, filter, setFilter, ticker, currentPrice, calls, puts, activeExpDate, sugCall, sugPut, callAtSug, putAtSug, FRONT_DTE, Term, fmt$, apiFetch }) {
  const bsPrice = window.OptionStrats && window.OptionStrats.bsPrice;
  const skey = s => (Math.round(s * 100) / 100).toFixed(2);
  const callMap = React.useMemo(() => Object.fromEntries(calls.map(c => [skey(c.strike), c])), [calls]);
  const putMap = React.useMemo(() => Object.fromEntries(puts.map(p => [skey(p.strike), p])), [puts]);

  // Compute live state for a position. Returns { currentPremium, pnl,
  // pnlPct, dte, status }. Status is "live" if we can value via chain,
  // "estimate" if we used Black-Scholes, "stale" if we have no data.
  function valuate(p) {
    // A P/L needs both ends (v5.51): with either price missing it is null.
    if (p.closed) {
      const known = p.closedPremium != null && p.entryPremium != null;
      const pnl = known ? p.qty * (p.closedPremium - p.entryPremium) : null;
      return { currentPremium: p.closedPremium, pnl, pnlPct: known ? pnl / Math.max(0.01, Math.abs(p.qty * p.entryPremium)) * 100 : null, dte: 0, status: "closed" };
    }
    const dte = Math.max(0, daysUntil(p.expiration) || 0);
    const onActiveTicker = (p.ticker || "").toUpperCase() === ticker.toUpperCase();
    let currentPremium = null;
    let status = "stale";
    if (p.type === "stock") {
      if (onActiveTicker) {
        currentPremium = currentPrice;
        status = "live";
      }
    } else if (onActiveTicker) {
      // Try chain match first (same expiration)
      const expMatches = p.expiration === isoDay(activeExpDate);
      const map = p.type === "call" ? callMap : putMap;
      const row = map[skey(p.strike)];
      if (expMatches && row) {
        // No bid under a live ask is half the ask, never the last trade (v5.51).
        const mid = row.ask > 0 ? ((row.bid || 0) + row.ask) / 2 : (row.bid || row.last || 0);
        currentPremium = mid;
        status = "live";
      } else if (bsPrice && p.iv && dte > 0) {
        const T = dte / 365.0;
        currentPremium = bsPrice(currentPrice, p.strike, T, p.iv, p.type === "call");
        status = "estimate";
      }
    }
    let pnl = null, pnlPct = null;
    if (currentPremium != null && p.entryPremium != null) {
      pnl = p.qty * (currentPremium - p.entryPremium);
      const cost = Math.abs(p.qty * p.entryPremium);
      pnlPct = cost > 0 ? (pnl / cost) * 100 : 0;
    }
    // Pull live delta from chain row when available — used for roll
    // alerts. Short option delta absolute value > 0.40 with DTE < 7
    // means the position is close to in-the-money near expiration —
    // classic roll trigger to avoid assignment.
    let currentDelta = null;
    if (p.type !== "stock" && (p.ticker || "").toUpperCase() === ticker.toUpperCase()) {
      const map = p.type === "call" ? callMap : putMap;
      const row = map[skey(p.strike)];
      if (row && row.delta != null) currentDelta = row.delta;
    }
    // Roll flag: short option, < 7 DTE, |delta| > 0.40, not closed
    let rollFlag = null;
    if (!p.closed && p.type !== "stock" && p.qty < 0
        && currentDelta != null && dte > 0 && dte <= 7
        && Math.abs(currentDelta) >= 0.40) {
      rollFlag = `Approaching assignment: |Δ|=${Math.abs(currentDelta).toFixed(2)} with ${dte}d left. Consider rolling out.`;
    }
    return { currentPremium, pnl, pnlPct, dte, status, currentDelta, rollFlag };
  }

  // Filter
  const visible = React.useMemo(() => {
    let v = positions;
    if (filter === "open") v = v.filter(p => !p.closed);
    if (filter === "this") v = v.filter(p => (p.ticker || "").toUpperCase() === ticker.toUpperCase());
    // Most recent first
    return [...v].sort((a, b) => (b.entryDate || "").localeCompare(a.entryDate || ""));
  }, [positions, filter, ticker]);

  // ── Push alerts on roll flag (v1.16) ──────────────────────────
  // Watches positions for newly-flagged rolls and POSTs to the
  // backend, which dedupes via _SENT_ALERTS_PATH so we do not blast
  // the phone every poll. Only fires for positions on the active
  // ticker (where we have live delta from the chain). Best effort:
  // any error is logged and ignored.
  const pushedKeysRef = React.useRef(new Set());
  React.useEffect(() => {
    if (!apiFetch) return;
    for (const p of positions) {
      if (p.closed || p.type === "stock" || (p.qty || 0) >= 0) continue;
      if ((p.ticker || "").toUpperCase() !== ticker.toUpperCase()) continue;
      const v = valuate(p);
      if (!v.rollFlag) continue;
      const key = `${p.id}|${p.expiration}|${p.strike}`;
      if (pushedKeysRef.current.has(key)) continue;
      pushedKeysRef.current.add(key);
      apiFetch("/api/push/roll_flag", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ticker: p.ticker,
          position_id: p.id,
          strike: p.strike,
          expiration: p.expiration,
          dte: v.dte,
          delta: v.currentDelta != null ? Math.abs(v.currentDelta).toFixed(2) : null,
          type: p.type,
        }),
      }).catch(e => console.warn("push roll_flag failed", e));
    }
  // Re-run when positions or ticker change. Live delta lives on
  // chain rows (callMap/putMap) but those are derived from positions
  // + ticker so this dependency set is sufficient.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [positions, ticker, callMap, putMap]);

  // Aggregate P&L for visible open positions (skip closed and stale)
  const aggPnl = visible.reduce((acc, p) => {
    if (p.closed) return acc;
    const v = valuate(p);
    if (v.pnl != null) acc.total += v.pnl;
    return acc;
  }, { total: 0 });

  function addPosition(p) {
    const id = Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    setPositions(list => [...list, window.JournalUtil.readPosition({ ...p, id, closed: false, entryDate: p.entryDate || new Date().toISOString().slice(0, 10) })]);
    setShowAdd(false);
  }
  function deletePosition(id) {
    if (!confirm("Delete this position permanently?")) return;
    setPositions(list => list.filter(p => p.id !== id));
  }
  function closePosition(p) {
    if (sending.current.has(p.id)) return;   // the second click of a double click
    const v = valuate(p);
    const suggested = v.currentPremium != null ? v.currentPremium.toFixed(2) : "";
    const promptMsg = `Closing ${p.ticker} ${p.type} ${p.strike ? "$" + p.strike : ""}\n\nClose price ($/share or $/contract):`;
    const px = window.prompt(promptMsg, suggested);
    if (px == null) return;
    const closedPremium = parseFloat(px);
    if (isNaN(closedPremium)) { alert("Invalid number."); return; }
    const done = { ...p, closed: true, status: "closed", closedPremium, closedDate: mcEtToday(),
                   closedAt: new Date().toISOString(), journaled: p.type === "stock" ? undefined : false };
    setPositions(list => list.map(x => x.id === p.id ? done : x));
    journal(done);
  }

  // Writes a closed option to the trade journal, which is what the win rate
  // counts (v5.51: nothing ever did). The row says it is missing there, and
  // why, until the server has it. A second click finds the first one here;
  // sending it again later is the same trade to the server.
  const sending = React.useRef(new Set());
  async function journal(p) {
    const trade = window.JournalUtil.closedTrade(p);
    if (!trade || sending.current.has(p.id)) return;
    sending.current.add(p.id);
    let why = null;
    try {
      await okJson(await apiFetch("/api/trade_journal", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(trade),
      }));
      window.dispatchEvent(new CustomEvent("jerry:position-closed", { detail: trade }));
    } catch (e) { why = String(e.message || e); }
    sending.current.delete(p.id);
    setPositions(list => list.map(x => x.id === p.id ? { ...x, journaled: !why, journalError: why } : x));
  }

  return (
    <div className="card" style={{marginBottom: "var(--row-gap)"}}>
      <div className="card-head">
        <div>
          <div className="kicker">My positions</div>
          <div className="card-title">
            {visible.length === 0
              ? "No positions logged"
              : `${visible.filter(p => !p.closed).length} open · live P/L `}
            {visible.length > 0 && (
              <span className={aggPnl.total >= 0 ? "up" : "down"} style={{fontFamily: "var(--font-mono)"}}>
                {aggPnl.total >= 0 ? "+" : ""}${aggPnl.total.toFixed(2)}
              </span>
            )}
          </div>
        </div>
        <div className="pos-toolbar">
          <div className="seg">
            <button className={filter === "open" ? "active" : ""} onClick={() => setFilter("open")}>Open</button>
            <button className={filter === "this" ? "active" : ""} onClick={() => setFilter("this")}>{ticker}</button>
            <button className={filter === "all" ? "active" : ""} onClick={() => setFilter("all")}>All</button>
          </div>
          <button className="pos-add-btn" onClick={() => setShowAdd(s => !s)}>
            {showAdd ? "× Cancel" : "+ Add position"}
          </button>
        </div>
      </div>

      {showAdd && (
        <AddPositionForm
          ticker={ticker}
          activeExpDate={activeExpDate}
          sugCall={sugCall}
          sugPut={sugPut}
          callAtSug={callAtSug}
          putAtSug={putAtSug}
          FRONT_DTE={FRONT_DTE}
          onAdd={addPosition}
          onCancel={() => setShowAdd(false)}
        />
      )}

      {visible.length === 0 && !showAdd && (
        <div className="pos-empty">
          <div>Log a position to track live P&amp;L, days to expiration, and net Greeks.</div>
          <button className="pos-add-btn" onClick={() => setShowAdd(true)}>+ Add your first position</button>
        </div>
      )}

      {visible.length > 0 && (
        <div className="pos-list">
          {visible.map(p => {
            const v = valuate(p);
            const sideLabel = p.qty < 0 ? "SHORT" : "LONG";
            const typeLabel = (p.type || "").toUpperCase();
            const expLabel = p.expiration
              ? new Date(p.expiration + "T16:00:00").toLocaleDateString("en-US", {month: "short", day: "numeric"})
              : "";
            return (
              <div key={p.id} className={`pos-row ${p.closed ? "closed" : ""}`}>
                <div className="pos-row-main">
                  <div className="pos-line1">
                    <span className="pos-tk">{p.ticker}</span>
                    <span className={`pos-side ${p.qty < 0 ? "short" : "long"}`}>{sideLabel}</span>
                    <span className={`pos-type ${typeLabel === "CALL" ? "call" : typeLabel === "PUT" ? "put" : "stock"}`}>{typeLabel}</span>
                    {p.strike != null && <span className="pos-k">${p.strike.toFixed(2)}</span>}
                    {expLabel && <span className="pos-exp">{expLabel}</span>}
                    {!p.closed && v.dte != null && p.expiration && <span className="pos-dte">{v.dte}d</span>}
                    <span className="pos-qty">{Math.abs(p.qty / (p.type === "stock" ? 1 : 100))}× {p.type === "stock" ? "shares" : "ctr"}</span>
                  </div>
                  <div className="pos-line2">
                    <span>Entry <b>{p.entryPremium != null ? `$${p.entryPremium.toFixed(2)}` : "—"}</b></span>
                    {v.currentPremium != null && (
                      <span>Now <b>${v.currentPremium.toFixed(2)}</b></span>
                    )}
                    {v.currentDelta != null && (
                      <span title="Live |delta| of the position. For short OTM options 0.20-0.30 is the entry zone; > 0.40 with low DTE is a roll trigger.">
                        |Δ| <b>{Math.abs(v.currentDelta).toFixed(2)}</b>
                      </span>
                    )}
                    <span className="pos-status">{v.status === "live" ? "● live" : v.status === "estimate" ? "○ estimate" : v.status === "closed" ? "✓ closed" : "load " + p.ticker}</span>
                  </div>
                  {v.rollFlag && (
                    <div className="pos-roll-flag" title="Position is approaching in-the-money near expiration. Common short-options heuristic: roll out (and possibly down for puts, up for calls) when DTE < 7 and |Δ| > 0.40 to defer assignment and collect more premium.">
                      ⚠ {v.rollFlag}
                    </div>
                  )}
                  {p.closed && p.journaled === false && !sending.current.has(p.id) && (
                    <div className="pos-roll-flag" title="The win rate, the P/L chart and the CSV export count only what is in the trade journal.">
                      Not saved to the trade journal: {window.JournalUtil.closedTrade(p)
                        ? <>{p.journalError || "the page was closed first"} <button className="pos-action" onClick={() => journal(p)}>Save again</button></>
                        : "its entry price is missing"}
                    </div>
                  )}
                </div>
                <div className="pos-row-pnl">
                  {v.pnl != null ? (
                    <>
                      <div className={`pos-pnl ${v.pnl >= 0 ? "up" : "down"}`}>
                        {v.pnl >= 0 ? "+" : ""}${v.pnl.toFixed(2)}
                      </div>
                      <div className={`pos-pnl-pct ${v.pnl >= 0 ? "up" : "down"}`}>
                        {v.pnl >= 0 ? "+" : ""}{v.pnlPct.toFixed(1)}%
                      </div>
                    </>
                  ) : (
                    <div className="pos-pnl-na">—</div>
                  )}
                </div>
                <div className="pos-row-actions">
                  {!p.closed && (
                    <button className="pos-action" onClick={() => closePosition(p)}>Close</button>
                  )}
                  <button className="pos-action danger" onClick={() => deletePosition(p.id)}>×</button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function AddPositionForm({ ticker, activeExpDate, sugCall, sugPut, callAtSug, putAtSug, FRONT_DTE, onAdd, onCancel }) {
  const [form, setForm] = React.useState({
    ticker: ticker,
    type: "call",
    side: "short",   // long | short
    qty: 1,          // number of contracts (or shares of stock)
    strike: "",
    entryPremium: "",
    expiration: isoDay(activeExpDate),
    iv: "",
  });

  function setField(k, v) { setForm(f => ({ ...f, [k]: v })); }

  function fillFromSuggestion(side) {
    if (side === "call") {
      setForm(f => ({
        ...f, type: "call", side: "short", qty: 1,
        strike: sugCall.toFixed(2),
        entryPremium: ((callAtSug.bid + callAtSug.ask) / 2 || callAtSug.last || 0).toFixed(2),
        expiration: isoDay(activeExpDate),
        iv: callAtSug.iv ? callAtSug.iv.toFixed(3) : "",
      }));
    } else {
      setForm(f => ({
        ...f, type: "put", side: "short", qty: 1,
        strike: sugPut.toFixed(2),
        entryPremium: ((putAtSug.bid + putAtSug.ask) / 2 || putAtSug.last || 0).toFixed(2),
        expiration: isoDay(activeExpDate),
        iv: putAtSug.iv ? putAtSug.iv.toFixed(3) : "",
      }));
    }
  }

  function submit() {
    const tk = (form.ticker || "").toUpperCase().trim();
    if (!tk) return alert("Ticker required.");
    const qtyNum = parseFloat(form.qty) || 0;
    if (qtyNum <= 0) return alert("Quantity must be positive.");
    const entryNum = parseFloat(form.entryPremium);
    if (isNaN(entryNum)) return alert("Entry premium required.");
    const sharesPerContract = form.type === "stock" ? 1 : 100;
    const qty = (form.side === "short" ? -1 : 1) * qtyNum * sharesPerContract;
    const strike = form.type === "stock" ? null : parseFloat(form.strike);
    if (form.type !== "stock" && (isNaN(strike) || strike <= 0)) return alert("Strike required for options.");
    onAdd({
      ticker: tk,
      type: form.type,
      qty,
      strike,
      entryPremium: entryNum,
      expiration: form.type === "stock" ? null : form.expiration,
      iv: form.iv ? parseFloat(form.iv) : null,
    });
  }

  return (
    <div className="pos-add-form">
      <div className="pos-form-quick">
        Quick fill from current setup:
        <button className="pos-quick-btn" onClick={() => fillFromSuggestion("call")}>Suggested call (${sugCall.toFixed(2)})</button>
        <button className="pos-quick-btn" onClick={() => fillFromSuggestion("put")}>Suggested put (${sugPut.toFixed(2)})</button>
      </div>
      <div className="pos-form-grid">
        <label>
          <span>Ticker</span>
          <input value={form.ticker} onChange={e => setField("ticker", e.target.value.toUpperCase())} />
        </label>
        <label>
          <span>Type</span>
          <select value={form.type} onChange={e => setField("type", e.target.value)}>
            <option value="call">Call</option>
            <option value="put">Put</option>
            <option value="stock">Stock</option>
          </select>
        </label>
        <label>
          <span>Side</span>
          <select value={form.side} onChange={e => setField("side", e.target.value)}>
            <option value="short">Short / Sold</option>
            <option value="long">Long / Bought</option>
          </select>
        </label>
        <label>
          <span>Qty ({form.type === "stock" ? "shares" : "contracts"})</span>
          <input type="number" min="1" step="1" value={form.qty} onChange={e => setField("qty", e.target.value)} />
        </label>
        {form.type !== "stock" && (
          <label>
            <span>Strike</span>
            <input type="number" step="0.5" value={form.strike} onChange={e => setField("strike", e.target.value)} />
          </label>
        )}
        <label>
          <span>Entry premium {form.type === "stock" ? "(share price)" : "($/share)"}</span>
          <input type="number" step="0.01" value={form.entryPremium} onChange={e => setField("entryPremium", e.target.value)} />
        </label>
        {form.type !== "stock" && (
          <label>
            <span>Expiration</span>
            <input type="date" value={form.expiration} onChange={e => setField("expiration", e.target.value)} />
          </label>
        )}
        {form.type !== "stock" && (
          <label>
            <span>IV at entry (optional, e.g. 0.30)</span>
            <input type="number" step="0.01" min="0" max="5" value={form.iv} onChange={e => setField("iv", e.target.value)} placeholder="for BS pricing" />
          </label>
        )}
      </div>
      <div className="pos-form-actions">
        <button className="pos-add-btn primary" onClick={submit}>Add position</button>
        <button className="pos-add-btn" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

// ──────────────────────────────────────────────────────────────────────
// Market Calendar — watchlist earnings calendar (weekly grid of stock
// cards) + economic calendar. A scannable "market command center" for the
// week ahead. Backed by /api/market_calendar/{earnings,economic} and a
// lazy /api/market_calendar/earnings_extra for the heavy per-symbol moves.
// ──────────────────────────────────────────────────────────────────────

// ── shared little formatters ──────────────────────────────────────────
function mcEtToday() {
  // The trading day in US/Eastern, as YYYY-MM-DD, regardless of the
  // browser's own timezone.
  try {
    return new Intl.DateTimeFormat("en-CA", { timeZone: "America/New_York" }).format(new Date());
  } catch (_) { return new Date().toISOString().slice(0, 10); }
}
function mcDateObj(s) { return new Date(String(s).slice(0, 10) + "T12:00:00"); }
function mcMondayOf(d) {
  const x = new Date(d.getTime());
  const wd = (x.getDay() + 6) % 7;     // 0 = Monday
  x.setDate(x.getDate() - wd);
  x.setHours(12, 0, 0, 0);
  return x;
}
function mcIso(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
function mcWeekday(s) { return mcDateObj(s).toLocaleDateString(undefined, { weekday: "short" }); }
function mcDayLabel(s) { return mcDateObj(s).toLocaleDateString(undefined, { month: "short", day: "numeric" }); }
function mcPct(v, d = 2) { return (v == null || isNaN(v)) ? "—" : `${v >= 0 ? "+" : ""}${(Math.round(v * 100) / 100).toFixed(d)}%`; }
function mcEps(v) { return (v == null || isNaN(v)) ? "—" : `${v < 0 ? "-$" : "$"}${Math.abs(v).toFixed(2)}`; }
function mcBigUSD(v) {
  if (v == null || isNaN(v)) return "—";
  const a = Math.abs(v);
  if (a >= 1e12) return `$${(v / 1e12).toFixed(2)}T`;
  if (a >= 1e9) return `$${(v / 1e9).toFixed(2)}B`;
  if (a >= 1e6) return `$${(v / 1e6).toFixed(1)}M`;
  if (a >= 1e3) return `$${(v / 1e3).toFixed(0)}K`;
  return `$${Math.round(v).toLocaleString()}`;
}
function mcInt(v) {
  if (v == null || isNaN(v)) return "—";
  const a = Math.abs(v);
  if (a >= 1e6) return `${(v / 1e6).toFixed(2)}M`;
  if (a >= 1e3) return `${(v / 1e3).toFixed(1)}K`;
  return String(Math.round(v));
}
// Report-time chip styling.
function mcTimeMeta(t, reported) {
  if (reported) return { cls: "mc-rt-reported", label: "Reported", dot: "●" };
  if (t === "BMO") return { cls: "mc-rt-bmo", label: "Before Open", dot: "☀" };
  if (t === "AMC") return { cls: "mc-rt-amc", label: "After Close", dot: "🌙" };
  return { cls: "mc-rt-tas", label: "Time TBD", dot: "•" };
}

// One stock card inside a weekday column.
function MarketEarningsCard({ e, expanded, extra, live, compact, onToggle, onSwitchTicker }) {
  const liveLast = (live && live.last != null) ? live.last : e.last;
  const liveOpen = (live && live.open != null) ? live.open : e.open;
  const liveChg = (live && live.chg != null) ? live.chg : e.change;
  const fromOpen = (liveOpen && liveLast != null) ? ((liveLast - liveOpen) / liveOpen) * 100 : null;
  const rt = mcTimeMeta(e.report_time, e.reported);
  const big = (e.market_cap || 0) >= 10e9;     // index-mover flag
  const mega = (e.market_cap || 0) >= 200e9;
  const open = expanded;
  return (
    <div className={`mc-ecard ${rt.cls} ${open ? "open" : ""}`}>
      <div className="mc-ecard-top" onClick={onToggle} title="Click to expand earnings detail">
        <div className="mc-ecard-id">
          <button className="mc-sym" onClick={(ev) => { ev.stopPropagation(); onSwitchTicker && onSwitchTicker(e.symbol); }}
                  title={`Open ${e.symbol} on the Trade tab`}>{e.symbol}</button>
          {mega ? <span className="mc-star" title="Mega-cap — high-importance print">★</span>
            : big ? <span className="mc-star dim" title="Large-cap — notable print">★</span> : null}
        </div>
        <span className={`mc-rt-badge ${rt.cls}`} title={rt.label}>
          <span className="mc-rt-dot">{rt.dot}</span>{rt.label}
        </span>
      </div>
      {!compact && e.company ? <div className="mc-co" title={e.company}>{e.company}</div> : null}
      <div className="mc-ecard-quick">
        <span className="mc-cap" title="Market cap">{fmtMktCap(e.market_cap)}</span>
        <span className={`mc-fo ${fromOpen == null ? "" : fromOpen >= 0 ? "up" : "down"}`} title="% from today's open">
          {mcPct(fromOpen)}
        </span>
      </div>
      {!compact ? (
        <div className="mc-badges">
          {e.sector ? <span className="mc-tag mc-tag-sector" title={`Sector: ${e.sector}`}>{e.sector}</span> : null}
          {e.industry ? <span className="mc-tag mc-tag-ind" title={`Industry: ${e.industry}`}>{e.industry}</span> : null}
        </div>
      ) : null}
      {open ? (
        <div className="mc-ecard-detail">
          <div className="mc-stat-grid">
            <div className="mc-stat"><span className="mc-stat-k">EPS est.</span><span className="mc-stat-v">{mcEps(e.eps_estimate)}</span></div>
            <div className="mc-stat"><span className="mc-stat-k">EPS act.</span><span className="mc-stat-v">{mcEps(e.eps_actual)}</span></div>
            <div className="mc-stat"><span className="mc-stat-k">EPS surp.</span><span className={`mc-stat-v ${e.eps_surprise == null ? "" : e.eps_surprise >= 0 ? "up" : "down"}`}>{mcPct(e.eps_surprise)}</span></div>
            <div className="mc-stat"><span className="mc-stat-k">Rev est.</span><span className="mc-stat-v">{mcBigUSD(e.revenue_estimate)}</span></div>
            <div className="mc-stat"><span className="mc-stat-k">Rev act.</span><span className="mc-stat-v">{mcBigUSD(e.revenue_actual)}</span></div>
            <div className="mc-stat"><span className="mc-stat-k">Rev surp.</span><span className={`mc-stat-v ${e.revenue_surprise == null ? "" : e.revenue_surprise >= 0 ? "up" : "down"}`}>{mcPct(e.revenue_surprise)}</span></div>
            <div className="mc-stat"><span className="mc-stat-k">Price</span><span className="mc-stat-v">{liveLast == null ? "—" : `$${Number(liveLast).toFixed(2)}`}</span></div>
            <div className="mc-stat"><span className="mc-stat-k">Change</span><span className={`mc-stat-v ${liveChg == null ? "" : liveChg >= 0 ? "up" : "down"}`}>{mcPct(liveChg)}</span></div>
            <div className="mc-stat"><span className="mc-stat-k">% from open</span><span className={`mc-stat-v ${fromOpen == null ? "" : fromOpen >= 0 ? "up" : "down"}`}>{mcPct(fromOpen)}</span></div>
            <div className="mc-stat"><span className="mc-stat-k">WTD</span><span className={`mc-stat-v ${e.wtd == null ? "" : e.wtd >= 0 ? "up" : "down"}`}>{mcPct(e.wtd)}</span></div>
            <div className="mc-stat"><span className="mc-stat-k">MTD</span><span className={`mc-stat-v ${e.mtd == null ? "" : e.mtd >= 0 ? "up" : "down"}`}>{mcPct(e.mtd)}</span></div>
            <div className="mc-stat"><span className="mc-stat-k">YTD</span><span className={`mc-stat-v ${e.ytd == null ? "" : e.ytd >= 0 ? "up" : "down"}`}>{mcPct(e.ytd)}</span></div>
          </div>
          <div className="mc-stat-grid mc-stat-extra">
            <div className="mc-stat"><span className="mc-stat-k">Implied move</span><span className="mc-stat-v accent">{extra ? (extra.implied_move_pct == null ? "—" : `±${extra.implied_move_pct}%`) : "…"}</span></div>
            <div className="mc-stat" title="Average move on the recent reports (up to 8), up or down: from the close before each one to the close after it."><span className="mc-stat-k">Avg post-ER</span><span className="mc-stat-v">{extra ? (extra.avg_post_earnings_move_pct == null ? "—" : `${extra.avg_post_earnings_move_pct}%`) : "…"}</span></div>
            <div className="mc-stat"><span className="mc-stat-k">Options vol</span><span className="mc-stat-v">{extra ? mcInt(extra.options_volume) : "…"}</span></div>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function MarketCalendarCard({ apiFetch, onSwitchTicker, onOpenEarnOps }) {
  // ── data ────────────────────────────────────────────────────────────
  const [earn, setEarn] = useState(null);
  const [econ, setEcon] = useState(null);
  const [loadingE, setLoadingE] = useState(false);
  const [loadingM, setLoadingM] = useState(false);
  const [err, setErr] = useState(null);
  const [econErr, setEconErr] = useState(null);
  const [extras, setExtras] = useState({});      // symbol -> {implied_move_pct, ...}
  const [liveQ, setLiveQ] = useState({});        // symbol -> {last, open, chg}
  const [expanded, setExpanded] = useState({});  // symbol -> bool

  // ── earnings controls ───────────────────────────────────────────────
  const [weekOff, setWeekOff] = useState(0);     // 0 = current week, 1 = next, ...
  const [view, setView] = useState("expanded");  // "compact" | "expanded"
  const [fSector, setFSector] = useState("all");
  const [fIndustry, setFIndustry] = useState("all");
  const [fMcap, setFMcap] = useState("all");
  const [sortKey, setSortKey] = useState("mcap"); // mcap | move | optvol | fromopen
  // ── economic controls ───────────────────────────────────────────────
  const [econImp, setEconImp] = useState("med");  // all | med | high

  const loadEarn = () => {
    setLoadingE(true); setErr(null);
    apiFetch("/api/market_calendar/earnings?days=35")
      .then(okJson)
      .then(d => { setEarn(d); setErr(d.error || null); })
      .catch(e => setErr(e.message || String(e)))
      .finally(() => setLoadingE(false));
  };
  const loadEcon = () => {
    setLoadingM(true); setEconErr(null);
    apiFetch("/api/market_calendar/economic?days=28")
      .then(okJson)
      .then(d => { setEcon(d); setEconErr(d.error || null); })
      .catch(e => setEconErr(e.message || String(e)))
      .finally(() => setLoadingM(false));
  };
  useEffect(() => { loadEarn(); loadEcon(); }, []);

  const entries = (earn && Array.isArray(earn.entries)) ? earn.entries : [];
  // First fetch only — a manual ↻ refresh keeps the existing rows on screen
  // rather than blanking the board back to skeletons.
  const firstLoad = loadingE && !earn;
  const today = mcEtToday();

  // Week window — Mon..Fri for the selected offset.
  const weekDays = useMemo(() => {
    const base = mcMondayOf(new Date(today + "T12:00:00"));
    base.setDate(base.getDate() + weekOff * 7);
    const out = [];
    for (let i = 0; i < 5; i++) {
      const d = new Date(base.getTime());
      d.setDate(d.getDate() + i);
      out.push(mcIso(d));
    }
    return out;
  }, [today, weekOff]);
  const weekSet = useMemo(() => new Set(weekDays), [weekDays]);

  // Entries inside the selected week, after filters.
  const weekEntries = useMemo(() => {
    return entries.filter(e =>
      weekSet.has(e.earnings_date) &&
      (fSector === "all" || e.sector === fSector) &&
      (fIndustry === "all" || e.industry === fIndustry) &&
      (fMcap === "all" || (MCAP_PRED[fMcap] || MCAP_PRED.all)(e.market_cap || 0))
    );
  }, [entries, weekSet, fSector, fIndustry, fMcap]);

  // Sorting comparator shared by the grid columns and highlight rails.
  const sortVal = (e) => {
    if (sortKey === "move") { const x = extras[e.symbol]; return x && x.implied_move_pct != null ? x.implied_move_pct : -1; }
    if (sortKey === "optvol") { const x = extras[e.symbol]; return x && x.options_volume != null ? x.options_volume : -1; }
    if (sortKey === "fromopen") {
      const q = liveQ[e.symbol]; const op = q && q.open != null ? q.open : e.open; const la = q && q.last != null ? q.last : e.last;
      return (op && la != null) ? Math.abs((la - op) / op) : -1;
    }
    return e.market_cap || 0;
  };
  const sortEntries = (arr) => arr.slice().sort((a, b) => sortVal(b) - sortVal(a));

  // Background fill of the heavy per-symbol extras for the visible week,
  // throttled so we never hammer the option-chain endpoint.
  useEffect(() => {
    let cancelled = false;
    const need = weekEntries.map(e => e.symbol).filter(s => !(s in extras));
    if (!need.length) return;
    let i = 0;
    const CONC = 3;
    const runOne = async () => {
      while (!cancelled && i < need.length) {
        const sym = need[i++];
        try {
          const r = await apiFetch(`/api/market_calendar/earnings_extra?symbol=${encodeURIComponent(sym)}`);
          const d = await r.json();
          if (!cancelled) setExtras(prev => ({ ...prev, [sym]: d || {} }));
        } catch (_) { if (!cancelled) setExtras(prev => ({ ...prev, [sym]: {} })); }
      }
    };
    const ps = []; for (let k = 0; k < CONC; k++) ps.push(runOne());
    return () => { cancelled = true; };
    // eslint-disable-next-line
  }, [weekEntries]);

  // Live quote overlay for the visible week (current price + % from open).
  useEffect(() => {
    let stop = false, timer = null;
    const syms = Array.from(new Set(weekEntries.map(e => e.symbol)));
    if (!syms.length) return;
    const tick = async () => {
      try {
        const next = {};
        for (let i = 0; i < syms.length; i += 25) {
          const batch = syms.slice(i, i + 25);
          const r = await apiFetch(`/api/quote?tickers=${batch.join(",")}`);
          const d = await r.json();
          const res = (d && d.results) || {};
          for (const s of batch) {
            const q = res[s];
            if (q) next[s] = { last: q.last, open: q.open != null ? q.open : null, chg: q.change_pct != null ? q.change_pct : null };
          }
        }
        if (!stop) setLiveQ(next);
      } catch (_) {}
      if (!stop) timer = setTimeout(tick, 30000);
    };
    tick();
    return () => { stop = true; if (timer) clearTimeout(timer); };
  }, [weekEntries]);

  const toggle = (sym) => setExpanded(p => ({ ...p, [sym]: !p[sym] }));

  // Highlight rails (operate on the filtered week).
  const todayEntries = sortEntries(weekEntries.filter(e => e.earnings_date === today));
  const importantEntries = weekEntries.slice().sort((a, b) => (b.market_cap || 0) - (a.market_cap || 0)).slice(0, 6);
  const moveEntries = weekEntries
    .filter(e => extras[e.symbol] && extras[e.symbol].implied_move_pct != null)
    .sort((a, b) => extras[b.symbol].implied_move_pct - extras[a.symbol].implied_move_pct)
    .slice(0, 6);

  const sectors = (earn && earn.sectors) || [];
  const industries = (earn && earn.industries) || [];
  const weekLabel = weekOff === 0 ? "This week" : weekOff === 1 ? "Next week" : `+${weekOff} weeks`;
  const scanning = earn && earn.board_status && earn.board_status.scanning;

  // ── economic calendar grouped by date ───────────────────────────────
  const econEvents = (econ && Array.isArray(econ.events)) ? econ.events : [];
  const econFiltered = econEvents.filter(ev =>
    econImp === "all" ? true : econImp === "high" ? ev.importance === "high" : ev.importance !== "low"
  );
  const econByDate = useMemo(() => {
    const m = new Map();
    for (const ev of econFiltered) {
      if (!m.has(ev.date)) m.set(ev.date, []);
      m.get(ev.date).push(ev);
    }
    return Array.from(m.entries());
  }, [econFiltered]);
  const impMeta = (imp) => imp === "high" ? { cls: "mc-imp-high", label: "High" }
    : imp === "medium" ? { cls: "mc-imp-med", label: "Med" } : { cls: "mc-imp-low", label: "Low" };

  const miniCard = (e) => {
    const live = liveQ[e.symbol];
    const liveLast = live && live.last != null ? live.last : e.last;
    const liveOpen = live && live.open != null ? live.open : e.open;
    const fo = (liveOpen && liveLast != null) ? ((liveLast - liveOpen) / liveOpen) * 100 : null;
    const x = extras[e.symbol];
    const rt = mcTimeMeta(e.report_time, e.reported);
    return (
      <button key={e.symbol} className={`mc-mini ${rt.cls}`} onClick={() => onSwitchTicker && onSwitchTicker(e.symbol)}
              title={`${e.company || e.symbol} — ${mcDayLabel(e.earnings_date)} ${rt.label}`}>
        <span className="mc-mini-sym">{e.symbol}</span>
        <span className="mc-mini-meta">{fmtMktCap(e.market_cap)}</span>
        {x && x.implied_move_pct != null ? <span className="mc-mini-move">±{x.implied_move_pct}%</span>
          : <span className={`mc-mini-move ${fo == null ? "" : fo >= 0 ? "up" : "down"}`}>{mcPct(fo)}</span>}
      </button>
    );
  };

  return (
    <div className="mc-wrap">
      {/* ============ EARNINGS CALENDAR ============ */}
      <div className="card mc-card">
        <div className="card-head mc-head">
          <div>
            <span className="kicker">Watchlist</span>
            <div className="card-title">Earnings Calendar</div>
          </div>
          <div className="mc-head-controls">
            {onOpenEarnOps && (
              <button className="rr-btn" onClick={onOpenEarnOps}
                      title="Open the Earnings Opportunities scanner — these same reporting names scored 0-100 and classified into setups with explicit trade plans (or NO TRADE).">
                Earnings Ops →
              </button>
            )}
            <div className="mc-weeknav">
              <button onClick={() => setWeekOff(w => Math.max(0, w - 1))} disabled={weekOff === 0} title="Previous week">‹</button>
              <span className="mc-week-label">{weekLabel}</span>
              <button onClick={() => setWeekOff(w => Math.min(3, w + 1))} disabled={weekOff >= 3} title="Next week">›</button>
            </div>
            <div className="seg">
              <button className={view === "compact" ? "active" : ""} onClick={() => setView("compact")}>Compact</button>
              <button className={view === "expanded" ? "active" : ""} onClick={() => setView("expanded")}>Expanded</button>
            </div>
            <button className="mc-refresh" onClick={loadEarn} disabled={loadingE} title="Reload earnings">{loadingE ? "…" : "↻"}</button>
          </div>
        </div>

        {err ? <div className="mc-error">Couldn't load earnings: {err}</div> : null}
        {/* First load pulls the full bulk earnings feed (paginated upstream),
            so it can take a few seconds. Say so plainly instead of rendering
            empty rails that read as "nothing is happening" (v3.70). */}
        {firstLoad ? (
          <div className="mc-loading" role="status" aria-live="polite"
               title="Fetching the bulk earnings calendar for every reporting company, then matching it against your watchlist. The result is cached for 30 minutes, so later visits are instant.">
            <span className="mc-spin" aria-hidden="true"></span>
            Loading the earnings calendar — pulling the full reporting feed and matching it to your watchlist…
          </div>
        ) : null}
        {scanning ? <div className="mc-hint">Watchlist board is still scanning — more names will appear as data fills in.</div> : null}

        {/* Filters + sort */}
        <div className="mc-filters">
          <select value={fSector} onChange={e => setFSector(e.target.value)} title="Filter by sector">
            <option value="all">All sectors</option>
            {sectors.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
          <select value={fIndustry} onChange={e => setFIndustry(e.target.value)} title="Filter by industry">
            <option value="all">All industries</option>
            {industries.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
          <select value={fMcap} onChange={e => setFMcap(e.target.value)} title="Filter by market cap">
            {MCAP_BUCKETS.map(b => <option key={b[0]} value={b[0]}>{b[1]}</option>)}
          </select>
          <select value={sortKey} onChange={e => setSortKey(e.target.value)} title="Sort cards within each day">
            <option value="mcap">Sort: Market cap</option>
            <option value="move">Sort: Expected move</option>
            <option value="optvol">Sort: Options volume</option>
            <option value="fromopen">Sort: % from open</option>
          </select>
        </div>

        {/* Highlight rails */}
        <div className="mc-rails">
          <div className="mc-rail">
            <div className="mc-rail-title">📅 Watchlist Earnings Today</div>
            <div className="mc-rail-body">{todayEntries.length ? todayEntries.map(miniCard)
              : <span className="mc-empty">{firstLoad ? "Loading…" : "No watchlist names report today."}</span>}</div>
          </div>
          <div className="mc-rail">
            <div className="mc-rail-title">⭐ Most Important This Week</div>
            <div className="mc-rail-body">{importantEntries.length ? importantEntries.map(miniCard)
              : <span className="mc-empty">{firstLoad ? "Loading…" : "No earnings this week."}</span>}</div>
          </div>
          <div className="mc-rail">
            <div className="mc-rail-title">🚀 Biggest Expected Move</div>
            <div className="mc-rail-body">{moveEntries.length ? moveEntries.map(miniCard)
              : <span className="mc-empty">{firstLoad ? "Loading…"
                  : weekEntries.length ? "Expected moves still loading — they arrive per name after the calendar."
                  : "No reporting names to price yet."}</span>}</div>
          </div>
        </div>

        {/* Weekly grid */}
        <div className="mc-grid">
          {weekDays.map(day => {
            const dayEntries = sortEntries(weekEntries.filter(e => e.earnings_date === day));
            const isToday = day === today;
            return (
              <div key={day} className={`mc-col ${isToday ? "mc-col-today" : ""}`}>
                <div className="mc-col-head">
                  <span className="mc-col-wd">{mcWeekday(day)}</span>
                  <span className="mc-col-date">{mcDayLabel(day)}</span>
                  <span className="mc-col-count">{dayEntries.length || ""}</span>
                </div>
                <div className="mc-col-body">
                  {dayEntries.length ? dayEntries.map(e => (
                    <MarketEarningsCard key={e.symbol} e={e}
                      expanded={!!expanded[e.symbol]} extra={extras[e.symbol]}
                      live={liveQ[e.symbol]} compact={view === "compact"}
                      onToggle={() => toggle(e.symbol)} onSwitchTicker={onSwitchTicker} />
                  )) : firstLoad
                    ? <div className="mc-col-skel" aria-hidden="true"><i></i><i></i></div>
                    : <div className="mc-col-empty">—</div>}
                </div>
              </div>
            );
          })}
        </div>
        {!loadingE && !err && entries.length === 0 ? (
          <div className="mc-empty-all">No watchlist earnings found in the next 4 weeks.</div>
        ) : null}
      </div>

      {/* ============ ECONOMIC CALENDAR ============ */}
      <div className="card mc-card mc-econ">
        <div className="card-head mc-head">
          <div>
            <span className="kicker">Macro</span>
            <div className="card-title">Economic Calendar</div>
          </div>
          <div className="mc-head-controls">
            <div className="seg">
              <button className={econImp === "high" ? "active" : ""} onClick={() => setEconImp("high")}>High</button>
              <button className={econImp === "med" ? "active" : ""} onClick={() => setEconImp("med")}>Med+</button>
              <button className={econImp === "all" ? "active" : ""} onClick={() => setEconImp("all")}>All</button>
            </div>
            <button className="mc-refresh" onClick={loadEcon} disabled={loadingM} title="Reload events">{loadingM ? "…" : "↻"}</button>
          </div>
        </div>
        {econErr ? <div className="mc-error">Economic data unavailable: {econErr}</div> : null}
        {econByDate.length === 0 && !loadingM && !econErr ? <div className="mc-empty-all">No events at this importance level.</div> : null}
        <div className="mc-econ-list">
          {econByDate.map(([date, evs]) => (
            <div key={date} className={`mc-econ-day ${date === today ? "mc-econ-today" : ""}`}>
              <div className="mc-econ-dayhead">
                <span className="mc-econ-wd">{mcWeekday(date)}</span>
                <span className="mc-econ-date">{mcDayLabel(date)}</span>
                {date === today ? <span className="mc-econ-todaytag">Today</span> : null}
              </div>
              <div className="mc-econ-rows">
                {evs.map((ev, i) => {
                  const im = impMeta(ev.importance);
                  return (
                    <div key={i} className={`mc-econ-row ${im.cls}`} title={ev.note || ""}>
                      <span className="mc-econ-time">{ev.time}</span>
                      <span className={`mc-imp-dot ${im.cls}`} title={`${im.label} importance`}></span>
                      <span className="mc-econ-name">{ev.event}{ev.period ? <span className="mc-econ-for"> ({ev.period})</span> : null}
                        <span className="mc-econ-ctry">{ev.country}</span>
                      </span>
                      <span className="mc-econ-vals">
                        <span className="mc-econ-val" title="Actual — the released figure (blank until reported)"><b>A</b>{ev.actual == null ? "—" : ev.actual}</span>
                        <span className="mc-econ-val" title="Forecast — consensus estimate"><b>F</b>{ev.forecast == null ? "—" : ev.forecast}</span>
                        <span className="mc-econ-val" title="Previous — last period's figure (r = revised)"><b>P</b>{ev.previous == null ? "—" : ev.previous}{ev.revised != null ? <span className="mc-econ-rev"> (r {ev.revised})</span> : null}</span>
                      </span>
                      {ev.note ? <span className="mc-econ-note">{ev.note}</span> : null}
                    </div>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

// Watchlist Analyst Actions — fresh upgrades/downgrades/PT changes/initiations
// for watchlist names, drawn from the morning analyst-board scan. Today's
// actions are highlighted so the morning read is instant.
function WatchlistAnalystCard({ apiFetch, onSwitchTicker }) {
  // On a phone this board stands between you and the stock list, so it opens
  // folded here whether or not it has rows — see the `quiet` gate below.
  const waaPhone = useIsPhone();
  const [data, setData] = useState(null);
  const [scope, setScope] = useState("today");   // today | recent
  const [type, setType] = useState("all");        // all|upgrade|downgrade|pt_up|pt_cut|initiate|high|multi
  const [sortKey, setSortKey] = useState("impact"); // legacy keys or any row field
  const [sortDir, setSortDir] = useState("desc");
  const waaSortBy = (field) => {
    const cur = { impact: "impact_score", upside: "upside_pct", date: "action_date", symbol: "symbol" }[sortKey] || sortKey;
    if (cur === field) setSortDir(d => d === "desc" ? "asc" : "desc");
    else { setSortKey(field); setSortDir(["symbol", "company", "firm", "action_type", "rating_from", "rating_to", "source"].includes(field) ? "asc" : "desc"); }
  };
  const [busy, setBusy] = useState(false);
  const pollRef = useRef(null);

  const load = async () => {
    try {
      const r = await apiFetch("/api/watchlist_analyst");
      const d = await r.json();
      setData(d);
      return d;
    } catch (_) { return null; }
  };
  useEffect(() => {
    load().then(d => { if (d && d.scanning) watchScan(); });
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, []);

  // Watch a scan to its end, whoever started it. This used to be created only
  // inside startScan, so a card that MOUNTED during the 9 AM scheduled scan
  // read `scanning` once and then nothing: it sat there saying so until the
  // tab was remounted, long after the scan had finished and the rows had
  // changed underneath it. Polling belongs to the state, not to the button.
  const watchScan = () => {
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = setInterval(async () => {
      const d = await load();
      if (!d || !d.scanning) {
        clearInterval(pollRef.current); pollRef.current = null; setBusy(false);
      }
    }, 4000);
  };

  const startScan = async () => {
    setBusy(true);
    try { await apiFetch("/api/analyst_board/scan?days=2&force=1"); } catch (_) {}
    watchScan();
  };

  const actions = (data && data.actions) || [];
  const isScanning = busy || (data && data.scanning);
  const detected = (data && data.detected_at)
    ? new Date(data.detected_at).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })
    : null;
  // v5.00: the board is no longer only the 8 AM sweep. The fast lane folds
  // the Unusual Whales tape in every two minutes through the trading day,
  // and this is when it last did — "scanned 8:00 AM" alone would say the
  // board is stale when it is two minutes old.
  const fl = data && data.fast_lane;
  const live = (fl && fl.last)
    ? new Date(fl.last).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })
    : null;
  const liveNote = live
    ? <span className="waa-live" title={`Unusual Whales analyst tape folded in at ${live}, and again every ${Math.round((fl.every_sec || 120) / 60)} minutes on weekdays 4 AM to 8 PM ET.`}>live {live}</span>
    : null;

  const typePass = (a) => {
    switch (type) {
      case "upgrade": return a.action_type === "upgrade";
      case "downgrade": return a.action_type === "downgrade";
      case "pt_up": return a.target_change_pct != null && a.target_change_pct > 0;
      case "pt_cut": return a.target_change_pct != null && a.target_change_pct < 0;
      case "initiate": return a.action_type === "initiate";
      case "high": return a.importance === "high";
      case "multi": return (a.multi_count || 1) > 1;
      default: return true;
    }
  };
  const filtered = actions.filter(a => (scope === "today" ? a.fresh_today : true) && typePass(a));
  // Column-header sorting: any column, asc/desc toggle. The Sort dropdown
  // still works (it drives the same state via the legacy keys).
  const WAA_NUM = { prev_target: 1, new_target: 1, current_price: 1, upside_pct: 1, impact_score: 1 };
  const sortField = { impact: "impact_score", upside: "upside_pct", date: "action_date", symbol: "symbol" }[sortKey] || sortKey;
  const sorted = filtered.slice().sort((x, y) => {
    const a = x[sortField], b = y[sortField];
    const r = WAA_NUM[sortField]
      ? (a == null ? -1e18 : a) - (b == null ? -1e18 : b)
      : String(a || "").localeCompare(String(b || ""));
    return sortDir === "asc" ? r : -r;
  });
  const freshCount = actions.filter(a => a.fresh_today).length;

  const AT = { upgrade: "Upgrade", downgrade: "Downgrade", initiate: "Initiation", reiterate: "Reiteration", target_change: "PT change" };
  const ptf = (v) => v == null ? "—" : "$" + Number(v).toFixed(2);
  const usDate = (s) => {
    if (!s) return "—";
    const p = String(s).slice(0, 10).split("-");   // YYYY-MM-DD -> M-D-YYYY
    return p.length === 3 ? `${+p[1]}-${+p[2]}-${p[0]}` : s;
  };
  const pctf = (v) => v == null ? "—" : (v >= 0 ? "+" : "") + Number(v).toFixed(1) + "%";
  const FILTERS = [["all", "All"], ["upgrade", "Upgrades"], ["downgrade", "Downgrades"],
    ["pt_up", "PT raised"], ["pt_cut", "PT cut"], ["initiate", "New coverage"],
    ["high", "High impact"], ["multi", "Multi-firm"]];

  // A board with nothing on it is a one-line note, not a full panel (v4.94).
  // On a phone the heading, the Today/Recent switch, the sort box, the Scan
  // button, eight filter pills and a centred "no actions" message filled the
  // entire first screen of the Watchlist — so the stocks, which are what the
  // Watchlist is, began below the fold. Everything here is still present and
  // one tap away inside the summary; only the empty table is gone.
  // A scan in flight used to un-collapse this — `quiet` required !isScanning —
  // so on every load where the scan had not landed yet the board was back to
  // 403 pixels of empty panel and the stocks were below the fold again. Which
  // load you got was a race. A board with no rows is a board with no rows; the
  // scan is a state the summary line can carry, and the Scanning… button is
  // still one tap inside.
  // …and the LIVE board is not usually empty, which the sandbox never showed:
  // measured on the deployment with a real watchlist, this card was 629px tall
  // with rows in it and the first stock card began 957px down a 415px
  // workspace. Folding only the EMPTY case fixed the screenshot and not the
  // destination. On a phone this board is always a summary line — the count is
  // the part you want at a glance, and the board itself is one tap under it.
  const quiet = sorted.length === 0;
  // The count comes FIRST, and a scan qualifies it rather than replacing it.
  // /api/watchlist_analyst returns `scanning: true` alongside the cached rows
  // while the scheduled morning scan runs, so putting the scan state first
  // meant the summary said "scanning…" over a board with six actions on it —
  // hiding the one number this line exists to show, at exactly the hour Jerry
  // reads it. Only a board with nothing on it leads with the scan.
  const scanTail = isScanning ? " · scanning…" : "";
  const quietLine = sorted.length > 0
    ? `${sorted.length} ${sorted.length === 1 ? "action" : "actions"}`
      + (scope === "today" ? " today" : " recent") + scanTail
    : isScanning
      ? "scanning…"
      : actions.length === 0
        ? "nothing scanned yet"
        : (scope === "today" && type === "all")
          ? `no actions today · ${actions.length} recent`
          : "nothing matches this filter";

  const controls = (
    <>
      <div className="waa-head-controls">
        <div className="seg">
          <button className={scope === "today" ? "active" : ""} onClick={() => setScope("today")}>Today</button>
          <button className={scope === "recent" ? "active" : ""} onClick={() => setScope("recent")}>Recent</button>
        </div>
        <select value={sortKey} onChange={e => setSortKey(e.target.value)} title="Sort actions">
          <option value="impact">Sort: Impact</option>
          <option value="upside">Sort: Upside</option>
          <option value="date">Sort: Action date</option>
          <option value="symbol">Sort: Symbol</option>
        </select>
        <button className="scan-run-btn" onClick={startScan} disabled={isScanning}>{isScanning ? "Scanning…" : "Scan now"}</button>
      </div>
      <div className="waa-filters">
        {FILTERS.map(([k, lbl]) => (
          <button key={k} className={`preset-pill ${type === k ? "active" : ""}`} onClick={() => setType(k)}>{lbl}</button>
        ))}
      </div>
    </>
  );

  if (quiet) {
    return (
      <details className="card waa-card waa-quiet">
        <summary title="No analyst action on your watchlist right now. Open this for the Today/Recent switch, the sort, the eight filters and a fresh scan.">
          <span className="waa-quiet-title">Analyst Actions</span>
          <span className="waa-quiet-note">{quietLine}</span>
          {detected ? <span className="waa-quiet-scanned">scanned {detected}</span> : null}
          {liveNote}
        </summary>
        <div className="waa-quiet-body">
          {controls}
          <div className="waa-empty waa-empty-slim">
            {actions.length === 0
              ? <>No analyst actions cached yet — <button className="wl-rescan-link" onClick={startScan}>Scan now</button> to build today&rsquo;s board.</>
              : (scope === "today" && type === "all")
                ? <>No actions dated today — {actions.length} recent {actions.length === 1 ? "action" : "actions"} on your watchlist. <button className="wl-rescan-link" onClick={() => setScope("recent")}>Show recent</button></>
                : "No actions match this filter."}
          </div>
          {/* The summary's `scanned …` is hidden on a phone to keep this to
              one line, and it was the ONLY place the scan time appeared on an
              empty board — so you could not tell a board scanned an hour ago
              from one last scanned on Tuesday. Every other board in this app
              says when it was measured; an empty one has to as well, because
              "nothing found" and "nothing looked recently" are different
              claims. It goes inside, where there is room for it. */}
          {detected ? (
            <div className="waa-quiet-when">
              <DataStatus kind="cached" note="The 8 AM sweep is a stored result. Unusual Whales rows are folded in every two minutes through the trading day." />
              scanned {detected}{live ? " · " : ""}{liveNote}
            </div>
          ) : null}
        </div>
      </details>
    );
  }

  const fullBoard = (
    <div className="card waa-card">
      <div className="card-head waa-head">
        <div>
          <span className="kicker">Watchlist · {freshCount} fresh today{detected ? ` · scanned ${detected}` : ""}{live ? " · " : ""}{liveNote}</span>
          <div className="card-title">Analyst Actions</div>
        </div>
        <div className="waa-head-controls">
          <div className="seg">
            <button className={scope === "today" ? "active" : ""} onClick={() => setScope("today")}>Today</button>
            <button className={scope === "recent" ? "active" : ""} onClick={() => setScope("recent")}>Recent</button>
          </div>
          <select value={sortKey} onChange={e => setSortKey(e.target.value)} title="Sort actions">
            <option value="impact">Sort: Impact</option>
            <option value="upside">Sort: Upside</option>
            <option value="date">Sort: Action date</option>
            <option value="symbol">Sort: Symbol</option>
          </select>
          <button className="scan-run-btn" onClick={startScan} disabled={isScanning}>{isScanning ? "Scanning…" : "Scan now"}</button>
        </div>
      </div>

      <div className="waa-filters">
        {FILTERS.map(([k, lbl]) => (
          <button key={k} className={`preset-pill ${type === k ? "active" : ""}`} onClick={() => setType(k)}>{lbl}</button>
        ))}
      </div>

      {/* Every other empty case is handled by the collapsed summary above, so
          the only way to be here with no rows is mid-scan. */}
      {sorted.length === 0 ? (
        <div className="waa-empty">Scanning for analyst actions…</div>
      ) : (
        <div className="waa-table-wrap">
          <table className="waa-table">
            <colgroup>
              <col style={{ width: "7%" }} /><col style={{ width: "16%" }} />
              <col style={{ width: "8%" }} /><col style={{ width: "13%" }} />
              <col style={{ width: "9%" }} /><col style={{ width: "8%" }} />
              <col style={{ width: "9%" }} /><col style={{ width: "7%" }} />
              <col style={{ width: "7%" }} /><col style={{ width: "7%" }} />
              <col style={{ width: "5%" }} /><col style={{ width: "8%" }} />
            </colgroup>
            <thead><tr>
              {[["symbol", "Symbol", "Ticker — click a row to open it on the Trade tab"],
                ["company", "Company", "Company name"],
                ["action_date", "Date", "Date of the analyst action"],
                ["firm", "Firm", "Brokerage / research firm"],
                ["action_type", "Type", "Action type — upgrade, downgrade, initiation, reiteration, or price-target change"],
                ["rating_from", "From", "Prior analyst rating"],
                ["rating_to", "To", "New analyst rating"],
                ["current_price", "Now", "Current stock price — compare it to the targets at a glance", 1],
                ["prev_target", "Prev PT", "Previous price target", 1],
                ["new_target", "New PT", "New price target", 1],
                ["upside_pct", "Upside", "% upside/downside from the current price to the new target", 1],
                ["impact_score", "Impact", "Impact score (0–100) — firm tier, market cap, PT move size, multi-firm agreement", 1],
                ["source", "Source", "Data source"]].map(([f, label, tip, num]) => (
                <th key={f} className={num ? "num" : ""} style={{ cursor: "pointer" }}
                    title={`${tip} — click to sort`} onClick={() => waaSortBy(f)}>
                  {label}{sortField === f ? (sortDir === "desc" ? " ↓" : " ↑") : ""}
                </th>
              ))}
            </tr></thead>
            <tbody>
              {sorted.map((a, i) => (
                <tr key={a.symbol + i} className={`waa-row ${a.fresh_today ? "waa-fresh" : ""} waa-${a.direction || "neutral"}`}
                    onClick={() => onSwitchTicker && onSwitchTicker(a.symbol)} title={(a.reasons || []).join(" · ")}>
                  <td className="waa-sym">
                    {a.fresh_today && <span className="waa-bolt" title="Fresh today">⚡</span>}{a.symbol}
                    {(a.multi_count || 1) > 1 && <span className="waa-multi" title={`${a.multi_count} firms acted`}>×{a.multi_count}</span>}
                  </td>
                  <td className="waa-co" title={a.company || ""}>{a.company || "—"}</td>
                  <td className="waa-date">{usDate(a.action_date)}{a.time_et ? <span className="waa-time" title="Printed at this time, Eastern (Unusual Whales)">{a.time_et}</span> : null}</td>
                  <td className="waa-firm" title={a.analyst ? `${a.firm} · ${a.analyst}` : a.firm}>{a.firm}</td>
                  <td><span className={`waa-type waa-type-${a.direction || "neutral"}`}>{AT[a.action_type] || a.action_type || "—"}</span></td>
                  <td className="waa-grade">{a.rating_from || "—"}</td>
                  <td className="waa-grade">{a.rating_to || "—"}</td>
                  <td className="num" title="Current stock price">{ptf(a.current_price)}</td>
                  <td className="num">{ptf(a.prev_target)}</td>
                  <td className="num">{ptf(a.new_target)}</td>
                  <td className={`num ${a.upside_pct == null ? "" : a.upside_pct >= 0 ? "up" : "down"}`}>{pctf(a.upside_pct)}</td>
                  <td className="num"><span className={`waa-score waa-imp-${a.importance || "low"}`}>{a.impact_score != null ? Math.round(a.impact_score) : "—"}</span></td>
                  <td className="waa-src">{a.source}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );

  // A board WITH rows is the live case, and on a phone it is 629 pixels of
  // thirteen-column table between you and the stock list. Same card, same
  // table, same everything — behind a summary line that leads with the count,
  // which is the part you actually want at a glance in the morning.
  if (waaPhone && sorted.length > 0) {
    return (
      <details className="card waa-card waa-quiet waa-fold">
        <summary title="Analyst upgrades, downgrades and price-target changes on your watchlist. Open for the full board, its filters and a fresh scan.">
          <span className="waa-quiet-title">Analyst Actions</span>
          <span className="waa-quiet-note">{quietLine}</span>
          {detected ? <span className="waa-quiet-scanned">scanned {detected}</span> : null}
          {liveNote}
        </summary>
        <div className="waa-quiet-body waa-fold-body">{fullBoard}</div>
      </details>
    );
  }

  return fullBoard;
}

// Company profile (Yahoo "Profile" page) — shown inside the News tab so it
// doesn't add a top-row tab. Description, sector/industry, HQ, website, execs.
function StockProfileCard({ apiFetch, ticker, alwaysShow }) {
  const [p, setP] = useState(null);
  const [open, setOpen] = useState(true);   // description expanded by default
  useEffect(() => {
    let stop = false;
    setP(null); setOpen(true);
    if (!ticker) return;
    (async () => {
      try {
        const r = await apiFetch(`/api/profile?symbol=${encodeURIComponent(ticker)}`);
        const d = await r.json();
        if (!stop) setP(d);
      } catch (_) {}
    })();
    return () => { stop = true; };
  }, [ticker]);

  const empty = !p || (!p.summary && !p.sector && !p.industry);
  if (empty) {
    if (!alwaysShow) return null;
    return <div className="card prof-card"><div className="prof-summary">{p ? "No profile available for this symbol." : "Loading profile…"}</div></div>;
  }

  const fmtEmp = (n) => n == null ? null : Number(n).toLocaleString();
  const fmtPay = (n) => n == null ? null : n >= 1e6 ? "$" + (n / 1e6).toFixed(1) + "M" : "$" + Number(n).toLocaleString();
  const site = p.website ? (p.website.startsWith("http") ? p.website : `https://${p.website}`) : null;
  const summary = p.summary || "";
  const clamped = summary.length > 340 ? summary.slice(0, 340).trimEnd() + "…" : summary;

  return (
    <div className="card prof-card">
      <div className="card-head">
        <div>
          <div className="kicker">Company profile</div>
          <div className="card-title">{p.name || p.symbol}</div>
        </div>
        {site && <a className="prof-site" href={site} target="_blank" rel="noopener noreferrer">Website ↗</a>}
      </div>
      <div className="prof-tags">
        {p.sector && <span className="prof-tag">{p.sector}</span>}
        {p.industry && <span className="prof-tag prof-tag-ind">{p.industry}</span>}
        {p.exchange && <span className="prof-tag prof-muted">{p.exchange}</span>}
      </div>
      <div className="prof-meta">
        {fmtEmp(p.employees) && <div className="prof-m"><span>Employees</span><b>{fmtEmp(p.employees)}</b></div>}
        {p.address && <div className="prof-m"><span>Headquarters</span><b>
          <a className="prof-link" href={`https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(p.address)}`}
             target="_blank" rel="noopener noreferrer">{p.address}</a></b></div>}
        {p.phone && <div className="prof-m"><span>Phone</span><b>
          <a className="prof-link" href={`tel:${String(p.phone).replace(/[^0-9+]/g, "")}`}>{p.phone}</a></b></div>}
      </div>
      {summary && (
        <div className="prof-summary">
          {open ? summary : clamped}
          {summary.length > 340 && (
            <button className="prof-more" onClick={() => setOpen(o => !o)}>{open ? " Show less" : " Show more"}</button>
          )}
        </div>
      )}
      {p.officers && p.officers.length > 0 && (
        <div className="prof-execs">
          <div className="prof-execs-title">Key executives</div>
          <div className="prof-exec prof-exec-head">
            <span>Name</span><span>Title</span><span className="prof-exec-pay">Pay</span>
          </div>
          {p.officers.map((o, i) => (
            <div className="prof-exec" key={i}>
              <span className="prof-exec-name">{o.name}</span>
              <span className="prof-exec-title">{o.title || "—"}</span>
              <span className="prof-exec-pay">{fmtPay(o.pay) || "—"}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// Streaks scanner — consecutive up/down day runs for every watchlist name,
// judged against each stock's OWN history (not a fixed 5/6/8), to surface
// names that may be near exhaustion / due for mean reversion.
function WatchlistStreaksCard({ apiFetch, onSwitchTicker }) {
  const [board, setBoard] = useState(null);
  const [liveQ, setLiveQ] = useState({});
  const [dir, setDir] = useState("all");        // all | up | down
  const [fSector, setFSector] = useState("all");
  const [minCount, setMinCount] = useState(3);
  const [flagOnly, setFlagOnly] = useState(false);
  const [sortKey, setSortKey] = useState("extremity");
  const pollRef = useRef(null);

  const load = async () => {
    try { const d = await sharedJson(apiFetch, "/api/watchlist_table", 20000); setBoard(d); return d; }
    catch (_) { return null; }
  };
  useEffect(() => {
    load();
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = setInterval(load, 5 * 60 * 1000);
    return () => { if (pollRef.current) clearInterval(pollRef.current); };
  }, []);

  const rows = (board && board.rows) || [];
  const status = (board && board.status) || {};

  // Flag/extremity logic — relative to each stock's own record.
  const decorate = (r) => {
    const longestSame = r.streak_dir === "up" ? (r.longest_up || 0) : (r.longest_down || 0);
    const ext = longestSame > 0 ? r.streak_count / longestSame : 0;
    const nearRecord = longestSame >= 4 && r.streak_count >= longestSame - 1;
    const atRecord = longestSame >= 4 && r.streak_count >= longestSame;
    const rare = r.streak_times_before != null && r.streak_times_before <= 3 && r.streak_count >= 4;
    const flags = [];
    if (r.streak_dir === "down" && nearRecord) { flags.push(atRecord ? "Record Down Streak" : "Near Record Down Streak"); flags.push("Possible Exhaustion Setup"); }
    if (r.streak_dir === "up" && nearRecord) flags.push(atRecord ? "Record Up Streak" : "Near Record Up Streak");
    if (rare) flags.push("Rare Streak");
    if (r.streak_dir === "down" && (nearRecord || rare)) flags.push("Mean Reversion Watch");
    return { ...r, ext, nearRecord, rare, flags };
  };

  const liveVal = (r) => {
    const q = liveQ[r.symbol] || {};
    const last = q.last != null ? q.last : r.last;
    const open = q.open != null ? q.open : r.open;
    const chg = q.change_pct != null ? q.change_pct : r.change;
    const fromOpen = (open && last != null) ? ((last - open) / open) * 100 : null;
    return { last, chg, fromOpen };
  };

  const sectors = useMemo(
    () => Array.from(new Set(rows.map(r => r.sector).filter(Boolean))).sort(), [rows]);

  const view = useMemo(() => {
    let v = rows
      .filter(r => r.streak_dir && r.streak_dir !== "flat" && (r.streak_count || 0) >= minCount)
      .filter(r => dir === "all" || r.streak_dir === dir)
      .filter(r => fSector === "all" || r.sector === fSector)
      .map(decorate);
    if (flagOnly) v = v.filter(r => r.flags.length > 0);
    const sv = (r) => {
      switch (sortKey) {
        case "count": return r.streak_count || 0;
        case "winrate": return r.streak_winrate == null ? -1 : r.streak_winrate;
        case "fwd5": return r.streak_fwd5 == null ? -1e9 : r.streak_fwd5;
        case "rsi": return r.rsi == null ? -1 : r.rsi;
        case "rare": return r.streak_times_before == null ? 1e9 : r.streak_times_before;  // fewest first
        default: return r.ext;   // extremity
      }
    };
    const asc = sortKey === "rare";
    return v.sort((a, b) => asc ? sv(a) - sv(b) : sv(b) - sv(a));
  }, [rows, dir, fSector, minCount, flagOnly, sortKey, liveQ]);

  // Live overlay for the visible names (price + % from open + day change).
  useEffect(() => {
    let stop = false, timer = null;
    const syms = Array.from(new Set(view.slice(0, 50).map(r => r.symbol)));
    if (!syms.length) return;
    const tick = async () => {
      try {
        const next = {};
        for (let i = 0; i < syms.length; i += 25) {
          const r = await apiFetch(`/api/quote?tickers=${syms.slice(i, i + 25).join(",")}`);
          const d = await r.json(); const res = (d && d.results) || {};
          for (const s of syms.slice(i, i + 25)) if (res[s]) next[s] = res[s];
        }
        if (!stop) setLiveQ(next);
      } catch (_) {}
      if (!stop) timer = setTimeout(tick, 30000);
    };
    tick();
    return () => { stop = true; if (timer) clearTimeout(timer); };
    // eslint-disable-next-line
  }, [view.length]);

  const pct = (v, d = 2) => v == null ? "—" : `${v >= 0 ? "+" : ""}${Number(v).toFixed(d)}%`;
  const fmtV = (v) => v == null ? "—" : v >= 1e9 ? (v / 1e9).toFixed(2) + "B" : v >= 1e6 ? (v / 1e6).toFixed(1) + "M" : v >= 1e3 ? (v / 1e3).toFixed(0) + "K" : String(Math.round(v));
  const FLAG_CLS = { "Possible Exhaustion Setup": "warn", "Mean Reversion Watch": "warn",
    "Rare Streak": "rare", "Near Record Down Streak": "bear", "Record Down Streak": "bear",
    "Near Record Up Streak": "bull", "Record Up Streak": "bull" };
  const scanning = !!status.scanning;
  const nearCount = view.filter(r => r.flags.length).length;

  return (
    <div className="card wstk-card">
      <div className="card-head wstk-head">
        <div>
          <span className="kicker">Watchlist · {view.length} streaks · {nearCount} flagged</span>
          <div className="card-title">Streak Exhaustion Scanner</div>
        </div>
        <div className="wstk-controls">
          <div className="seg">
            <button className={dir === "all" ? "active" : ""} onClick={() => setDir("all")}>All</button>
            <button className={dir === "up" ? "active" : ""} onClick={() => setDir("up")}>Up</button>
            <button className={dir === "down" ? "active" : ""} onClick={() => setDir("down")}>Down</button>
          </div>
          <select value={fSector} onChange={e => setFSector(e.target.value)} title="Filter by sector">
            <option value="all">All sectors</option>
            {sectors.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
          <label className="wstk-min" title="Minimum consecutive days">≥ <input type="number" min="1" max="20" value={minCount}
            onChange={e => setMinCount(Math.max(1, Math.min(20, +e.target.value || 1)))} /> days</label>
          <button className={`preset-pill ${flagOnly ? "active" : ""}`} onClick={() => setFlagOnly(f => !f)} title="Only stocks flagged near a historical extreme">Flagged only</button>
          <select value={sortKey} onChange={e => setSortKey(e.target.value)} title="Sort">
            <option value="extremity">Sort: Extremity</option>
            <option value="count">Sort: Streak length</option>
            <option value="rare">Sort: Rarest</option>
            <option value="winrate">Sort: Win rate</option>
            <option value="fwd5">Sort: Next-5d avg</option>
            <option value="rsi">Sort: RSI</option>
          </select>
        </div>
      </div>

      {scanning ? <div className="wstk-hint">Watchlist board is scanning — streaks fill in as data lands.</div> : null}
      {!scanning && rows.length === 0 ? <div className="wstk-empty">No board data yet. Open the Watchlist tab and run a scan to build it.</div> : null}

      {view.length > 0 && (
        <div className="wstk-wrap">
          <table className="wstk-table">
            <thead><tr>
              <th title="Ticker — click a row to open it on the Trade tab">Symbol</th>
              <th title="Company name">Company</th>
              <th title="Current consecutive up/down day streak (direction + number of days)">Streak</th>
              <th className="num" title="Longest up streak / longest down streak ever seen in the last 2 years">Rec ↑/↓</th>
              <th className="num" title="How many times this stock previously reached a streak this long in the same direction (★ = rare, ≤3 times)">Seen</th>
              <th className="num" title="Average next-1-day return after similar past streaks">Nx1</th>
              <th className="num" title="Average next-3-day return after similar past streaks">Nx3</th>
              <th className="num" title="Average next-5-day return after similar past streaks">Nx5</th>
              <th className="num" title="Win rate — % of similar past streaks that were higher 5 days later">Win5</th>
              <th className="num" title="Current price (live)">Price</th>
              <th className="num" title="% change from today's open (live)">%Open</th>
              <th className="num" title="Daily % change (live)">Day</th>
              <th className="num" title="Latest daily volume">Vol</th>
              <th className="num" title="Relative volume — today's volume vs its 20-day average">RVol</th>
              <th className="num" title="RSI(14)">RSI</th>
              <th className="num" title="Distance from the 20-day moving average">20DMA</th>
              <th className="num" title="Distance from the 50-day moving average">50DMA</th>
              <th title="Sector (hover a cell for industry)">Sector</th>
              <th title="Exhaustion / mean-reversion flags vs this stock's own record">Flags</th>
            </tr></thead>
            <tbody>
              {view.map((r, i) => {
                const lv = liveVal(r);
                const dirCls = r.streak_dir === "up" ? "up" : "down";
                return (
                  <tr key={r.symbol + i} className={`wstk-row ${r.flags.length ? "wstk-flagged" : ""}`}
                      onClick={() => onSwitchTicker && onSwitchTicker(r.symbol)}>
                    <td className="wstk-sym">{r.symbol}</td>
                    <td className="wstk-co" title={r.company || ""}>{r.company || "—"}</td>
                    <td><span className={`wstk-streak ${dirCls}`}>{r.streak_dir === "up" ? "▲" : "▼"} {r.streak_count}d</span></td>
                    <td className="num wstk-rec">{r.longest_up || "—"}/{r.longest_down || "—"}</td>
                    <td className="num">{r.streak_times_before == null ? "—" : r.streak_times_before}{r.rare ? "★" : ""}</td>
                    <td className={`num ${r.streak_fwd1 == null ? "" : r.streak_fwd1 >= 0 ? "up" : "down"}`}>{pct(r.streak_fwd1, 1)}</td>
                    <td className={`num ${r.streak_fwd3 == null ? "" : r.streak_fwd3 >= 0 ? "up" : "down"}`}>{pct(r.streak_fwd3, 1)}</td>
                    <td className={`num ${r.streak_fwd5 == null ? "" : r.streak_fwd5 >= 0 ? "up" : "down"}`}>{pct(r.streak_fwd5, 1)}</td>
                    <td className="num">{r.streak_winrate == null ? "—" : r.streak_winrate + "%"}</td>
                    <td className="num">{lv.last == null ? "—" : "$" + Number(lv.last).toFixed(2)}</td>
                    <td className={`num ${lv.fromOpen == null ? "" : lv.fromOpen >= 0 ? "up" : "down"}`}>{pct(lv.fromOpen, 1)}</td>
                    <td className={`num ${lv.chg == null ? "" : lv.chg >= 0 ? "up" : "down"}`}>{pct(lv.chg, 1)}</td>
                    <td className="num">{fmtV(r.volume)}</td>
                    <td className="num">{r.rel_vol == null ? "—" : r.rel_vol + "x"}</td>
                    <td className="num">{r.rsi == null ? "—" : Math.round(r.rsi)}</td>
                    <td className={`num ${r.from_ma20 == null ? "" : r.from_ma20 >= 0 ? "up" : "down"}`}>{pct(r.from_ma20, 1)}</td>
                    <td className={`num ${r.from_ma50 == null ? "" : r.from_ma50 >= 0 ? "up" : "down"}`}>{pct(r.from_ma50, 1)}</td>
                    <td className="wstk-sec" title={r.industry || ""}>{r.sector || "—"}</td>
                    <td className="wstk-flags">
                      {r.flags.map((f, j) => <span key={j} className={`wstk-flag wstk-f-${FLAG_CLS[f] || "warn"}`}>{f}</span>)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {!scanning && rows.length > 0 && view.length === 0 && <div className="wstk-empty">No streaks match these filters.</div>}
    </div>
  );
}

// Schwab in-app reconnect. Schwab refresh tokens die every 7 days; this turns
// the re-auth into a ~20s in-browser action: open login, paste the redirect
// URL back, done — no terminal, no Railway edits. Renders as a top banner
// only when reconnect is needed; as a full panel in the Manage tab always.
function SchwabReconnect({ apiFetch, placement }) {
  const [st, setSt] = useState(null);     // data_source.schwab
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);   // {ok, text}
  const load = async () => {
    try { const r = await apiFetch("/api/data_source"); const d = await r.json(); setSt((d && d.schwab) || null); }
    catch (_) {}
  };
  useEffect(() => { load(); const t = setInterval(load, 60000); return () => clearInterval(t); }, []);

  const needs = !!(st && st.needs_reauth);
  if (placement === "banner" && !needs) return null;   // banner only when broken

  const openLogin = async () => {
    setMsg(null);
    try {
      const r = await apiFetch("/api/broker/schwab/authorize_url");
      const d = await r.json();
      if (d.url) window.open(d.url, "_blank", "noopener");
      else setMsg({ ok: false, text: d.error || "Could not start Schwab login" });
    } catch (e) { setMsg({ ok: false, text: String(e) }); }
  };
  const complete = async () => {
    setBusy(true); setMsg(null);
    try {
      const r = await apiFetch("/api/broker/schwab/exchange", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ redirect_url: url }),
      });
      const d = await r.json();
      if (d.ok) { setMsg({ ok: true, text: "Schwab reconnected ✓" }); setUrl(""); load(); }
      else setMsg({ ok: false, text: d.error || "Reconnect failed" });
    } catch (e) { setMsg({ ok: false, text: String(e) }); }
    setBusy(false);
  };

  const connected = !!(st && st.configured && !needs);
  const cls = placement === "banner" ? "schwab-reauth schwab-banner" : "card schwab-reauth";
  return (
    <div className={cls}>
      <div className="schwab-reauth-head">
        <span className="schwab-reauth-title">Schwab connection</span>
        <span className={`schwab-dot ${connected ? "ok" : needs ? "bad" : "warn"}`}>
          {connected ? "Connected" : needs ? "Disconnected — re-authorize" : "Checking…"}
        </span>
      </div>
      <ol className="schwab-steps">
        <li>
          <button className="scan-run-btn" onClick={openLogin}>Open Schwab login</button>
          <span className="schwab-hint"> log in &amp; approve. Your browser lands on a <b>127.0.0.1</b> page that won't load — that's expected.</span>
        </li>
        <li>
          Copy that full URL and paste it here:
          <div className="schwab-paste">
            <input value={url} onChange={e => setUrl(e.target.value)}
                   placeholder="https://127.0.0.1:8182/?code=…" />
            <button className="scan-run-btn" onClick={complete} disabled={busy || !url}>{busy ? "…" : "Complete"}</button>
          </div>
        </li>
      </ol>
      {msg && <div className={`schwab-msg ${msg.ok ? "ok" : "bad"}`}>{msg.text}</div>}
      {connected && st && st.refresh_remaining_days != null && (
        <div className="schwab-note">Re-authorization will be needed again within ~7 days.</div>
      )}
    </div>
  );
}

// News tab shell: headlines by default (so the News tab opens on the news),
// with the company profile tucked behind a toggle so it has its own view.
function NewsHub({ apiFetch, ticker, companyName }) {
  const [view, setView] = useState("news");   // news | profile
  return (
    <div className="newshub">
      <div className="seg newshub-seg">
        <button className={view === "news" ? "active" : ""} onClick={() => setView("news")}>Headlines</button>
        <button className={view === "profile" ? "active" : ""} onClick={() => setView("profile")}>Profile</button>
      </div>
      {view === "news"
        ? <NewsCard apiFetch={apiFetch} ticker={ticker} companyName={companyName} />
        : <StockProfileCard apiFetch={apiFetch} ticker={ticker} alwaysShow />}
    </div>
  );
}

// Top-of-app news ticker tape — the user's Finviz Elite feed. Hides itself
// entirely until FINVIZ_AUTH_TOKEN is configured and headlines arrive, so it
// never shows an empty strip. Headlines scroll right-to-left; hover pauses.
function NewsTicker({ apiFetch, onSwitchTicker, placement }) {
  const atBottom = placement === "bottom";
  const [items, setItems] = useState([]);
  const [quotes, setQuotes] = useState({});   // SYM -> {last, chg}
  const [feedState, setFeedState] = useState("loading");   // loading | ok | down
  const stackRef = useRef(null);

  useEffect(() => {
    let stop = false, timer = null;
    const tick = async () => {
      try {
        const r = await apiFetch("/api/finviz_news?limit=60");
        const d = await r.json();
        if (!stop) {
          const rows = Array.isArray(d && d.items) ? d.items : [];
          setItems(rows);
          setFeedState(rows.length ? "ok" : "down");
        }
      } catch (_) {
        /* keep last items — only a failure with nothing to show says "down" */
        if (!stop) setFeedState(s => (s === "ok" ? "ok" : "down"));
      }
      if (!stop) timer = setTimeout(tick, 60000);
    };
    tick();
    return () => { stop = true; if (timer) clearTimeout(timer); };
  }, []);

  // Tickers mentioned across the headlines (Finviz tags them, comma-joined).
  const symbols = useMemo(() => {
    const seen = new Set(), out = [];
    for (const it of items) {
      for (const raw of String(it.ticker || "").split(/[,\s]+/)) {
        const s = raw.toUpperCase().trim();
        if (s && /^[A-Z][A-Z.\-]{0,5}$/.test(s) && !seen.has(s)) { seen.add(s); out.push(s); }
      }
      if (out.length >= 40) break;
    }
    return out;
  }, [items]);

  // Live quotes for the mentioned tickers — Bloomberg/CNBC-style tape below.
  useEffect(() => {
    let stop = false, timer = null;
    if (!symbols.length) { setQuotes({}); return; }
    const tick = async () => {
      try {
        const next = {};
        for (let i = 0; i < symbols.length; i += 25) {
          const batch = symbols.slice(i, i + 25);
          const r = await apiFetch(`/api/quote?tickers=${batch.join(",")}`);
          const d = await r.json();
          const res = (d && d.results) || {};
          for (const s of batch) if (res[s]) next[s] = { last: res[s].last, chg: res[s].change_pct };
        }
        if (!stop) setQuotes(next);
      } catch (_) {}
      if (!stop) timer = setTimeout(tick, 30000);
    };
    tick();
    return () => { stop = true; if (timer) clearTimeout(timer); };
  }, [symbols]);

  // Keep the tab bar parked flush against the bottom of the (sticky) stack so
  // there's no transparent seam between them — the stack's own padding-bottom
  // provides the visual gap. 0 when nothing renders. Measured each render.
  useEffect(() => {
    // Only the TOP placement drives --mn-h (the tab bar parks under it). The
    // bottom copy is a fixed footer on desktop — publish its height so the page
    // and the side rails reserve room and never hide behind it.
    if (atBottom) {
      document.documentElement.style.setProperty("--mn-h", "0px");
      const el = stackRef.current;
      document.documentElement.style.setProperty("--mn-footer-h", el ? `${el.offsetHeight + 12}px` : "0px");
      return;
    }
    const el = stackRef.current;
    const h = el ? el.offsetHeight : 0;
    document.documentElement.style.setProperty("--mn-h", h ? `${h}px` : "0px");
    return () => { document.documentElement.style.setProperty("--mn-h", "0px"); };
  });

  // The two bottom rows are part of the frame now: their height is reserved
  // by the layout, so vanishing would move every other row on the page and
  // would say "there is no news" when what happened is "the feed did not
  // answer". It keeps its frame and says which.
  if (!items.length) {
    return (
      <div className={`mn-stack${atBottom ? " mn-bottom" : ""}`} ref={stackRef}
           aria-label="Market news and ticker tape">
        <div className="newsticker" aria-label="Market news feed">
          <div className="nt-badge" title="Live market news feed"><span>Market</span><span>News</span></div>
          <div className="nt-viewport">
            <div className="nt-quiet"
                 title={feedState === "down"
                   ? "The headline feed did not answer. That is a fault on our side, not a quiet news day."
                   : "Fetching headlines…"}>
              {feedState === "down"
                ? "The news feed is not answering right now — this is a fetch problem, not an empty tape."
                : "Loading headlines…"}
            </div>
          </div>
        </div>
      </div>
    );
  }

  const dur = Math.max(55, items.length * 6.5);
  const Seq = ({ hidden }) => (
    <div className="nt-seq" aria-hidden={hidden || undefined}>
      {items.map((it, i) => (
        <a key={i} className="nt-item" href={it.url} target="_blank" rel="noopener noreferrer"
           title={`${it.source || ""}${it.date ? " · " + it.date : ""}`}>
          {it.ticker ? <span className="nt-tkr">{it.ticker}</span> : null}
          {it.source ? <span className="nt-src">{it.source}</span> : null}
          <span className="nt-ttl">{it.title}</span>
          <span className="nt-sep">●</span>
        </a>
      ))}
    </div>
  );

  const qsyms = symbols.filter(s => quotes[s] && quotes[s].last != null);
  const qdur = Math.max(31, qsyms.length * 3.0);   // a touch faster than the news tape
  const QSeq = ({ hidden }) => (
    <div className="nt-seq" aria-hidden={hidden || undefined}>
      {qsyms.map((s, i) => {
        const q = quotes[s], up = (q.chg || 0) >= 0;
        return (
          <button key={s + i} className="mnq-item" onClick={() => onSwitchTicker && onSwitchTicker(s)}
                  title={`Open ${s}`}>
            <b className="mnq-sym">{s}</b>
            <span className="mnq-px">${Number(q.last).toFixed(2)}</span>
            <span className={`mnq-chg ${up ? "up" : "down"}`}>
              {q.chg == null ? "" : `${up ? "▲" : "▼"} ${Math.abs(q.chg).toFixed(2)}%`}
            </span>
          </button>
        );
      })}
    </div>
  );

  return (
    <div className={`mn-stack${atBottom ? " mn-bottom" : ""}`} ref={stackRef} aria-label="Market news and ticker tape">
      <div className="newsticker" aria-label="Market news feed">
        <div className="nt-badge" title="Live market news feed"><span>Market</span><span>News</span></div>
        <div className="nt-viewport">
          <div className="nt-track" style={{ animationDuration: `${dur}s` }}>
            <Seq />
            <Seq hidden />
          </div>
        </div>
      </div>
      {qsyms.length > 0 && (
        <div className="newsticker mnq-bar" aria-label="Mentioned tickers">
          <div className="nt-badge mnq-badge" title="Live quotes for tickers in the news"><span>Tickers</span></div>
          <div className="nt-viewport">
            <div className="nt-track" style={{ animationDuration: `${qdur}s` }}>
              <QSeq />
              <QSeq hidden />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

// Most-frequent Tag among a rail's current rows → {tag, n} (or null). Powers
// the sub-header that tells you which group is dominating the list right now.
function lrailTopTag(rows) {
  const counts = {};
  for (const r of (rows || [])) {
    const t = r && r.tag;
    if (t) counts[t] = (counts[t] || 0) + 1;
  }
  let best = null, n = 0;
  for (const t in counts) if (counts[t] > n) { n = counts[t]; best = t; }
  return best ? { tag: best, n } : null;
}

// ── Extreme rails (v3.64) — ONE parameterized component ────────────────────
// Formerly four near-identical ~110-line components (LeftRail52W,
// LeftRailDailyHigh, RightRail52WLow, RightRailDailyLow). Everything that
// differed is data in RAIL_CFG below; everything shared (owned-highlight,
// live-quote overlay, viewport measurement, the seamless scroll loop, the
// 3-line item layout) exists exactly once. DOM classes are unchanged, so
// all existing CSS applies as before.
const RAIL_CFG = {
  // Watchlist names within 3% of their 52-week HIGH (scan + live overlay).
  high52: {
    source: "scan",
    scanPick: all => all
      .filter(x => x.from_52wh != null && x.from_52wh >= -6 && x.high_52w != null)
      .sort((a, b) => b.from_52wh - a.from_52wh).slice(0, 60),
    // Recompute distance against the LIVE price so a stale scan bar can't
    // pin a stock at a high it isn't near; then the real 3% display gate.
    liveFrom: (r, last) => r.high_52w ? Math.round((last / r.high_52w - 1) * 1000) / 10 : r.from_52wh,
    keep: from => from != null && from >= -3,
    sort: (a, b) => b._from - a._from,
    wrapCls: "lrail rrail", titleCls: "lrail-title", subtagCls: "lrail-subtag",
    aria: "Watchlist names near 52-week high", heading: "NEAR 52W HIGH",
    headTip: "Watchlist stocks within 3% of their 52-week high",
    subtagTip: t => `Most-represented tag near the 52-week high right now: ${t.tag} (${t.n})`,
    itemTip: (r, own) => `${r.company || r.symbol} — ${r._from >= 0 ? "at" : Math.abs(r._from) + "% below"} 52-week high ($${r.high_52w != null ? r.high_52w : "?"})${own ? " · you own this (Schwab)" : ""}`,
    cell2: r => <span className="lr-52" title="% from 52-week high">{r._from >= 0 ? "HIGH" : `${r._from}%`}</span>,
    dash: false, emptyNote: null,
  },
  // Watchlist names within 3% of their 52-week LOW.
  low52: {
    source: "scan",
    scanPick: all => all
      .filter(x => x.from_52wl != null && x.from_52wl <= 6 && x.low_52w != null)
      .sort((a, b) => a.from_52wl - b.from_52wl).slice(0, 60),
    liveFrom: (r, last) => r.low_52w ? Math.round((last / r.low_52w - 1) * 1000) / 10 : r.from_52wl,
    keep: from => from != null && from <= 3,
    sort: (a, b) => a._from - b._from,
    wrapCls: "lrail", titleCls: "lrail-title lrail-title--low", subtagCls: "lrail-subtag lrail-subtag--low",
    aria: "Watchlist names near 52-week low", heading: "NEAR 52W LOW",
    headTip: "Watchlist stocks within 3% of their 52-week low",
    subtagTip: t => `Most-represented tag near the 52-week low right now: ${t.tag} (${t.n})`,
    itemTip: (r, own) => `${r.company || r.symbol} — ${r._from <= 0 ? "at" : r._from + "% above"} 52-week low ($${r.low_52w != null ? r.low_52w : "?"})${own ? " · you own this (Schwab)" : ""}`,
    cell2: r => <span className="lr-52" title="% above 52-week low">{r._from <= 0 ? "LOW" : `+${r._from}%`}</span>,
    dash: false, emptyNote: null,
  },
  // Names AT (≤1% from) TODAY's session high — server does the ranking.
  dailyHigh: {
    source: "/api/daily_highs",
    wrapCls: "lrail lrail--daily rrail rrail--daily",
    titleCls: "lrail-title lrail-title--daily", subtagCls: "lrail-subtag",
    aria: "Watchlist names at today's daily high", heading: "DAILY HIGH",
    headTip: "Watchlist stocks at or within 1% of today's session high",
    subtagTip: t => `Most-represented tag at the daily high right now: ${t.tag} (${t.n})`,
    itemTip: (r, own) => `${r.company || r.symbol} — ${r.from_high >= 0 ? "at" : Math.abs(r.from_high) + "% below"} today's high ($${r.day_high != null ? Number(r.day_high).toFixed(2) : "?"})${own ? " · you own this (Schwab)" : ""}`,
    ageTip: "Time since it last touched today's high",
    dash: true,
    emptyNote: "No names at the daily high yet — they show up after the open.",
    emptyTip: "Nothing is at or near its intraday high right now — names appear once the session is underway.",
  },
  // Names AT today's session LOW.
  dailyLow: {
    source: "/api/daily_lows",
    wrapCls: "lrail lrail--daily",
    titleCls: "lrail-title lrail-title--low lrail-title--lowdaily", subtagCls: "lrail-subtag lrail-subtag--low",
    aria: "Watchlist names at today's daily low", heading: "DAILY LOW",
    headTip: "Watchlist stocks at or within 1% of today's session low",
    subtagTip: t => `Most-represented tag at the daily low right now: ${t.tag} (${t.n})`,
    itemTip: (r, own) => `${r.company || r.symbol} — ${r.from_low <= 0 ? "at" : r.from_low + "% above"} today's low ($${r.day_low != null ? Number(r.day_low).toFixed(2) : "?"})${own ? " · you own this (Schwab)" : ""}`,
    ageTip: "Time since it last touched today's low",
    dash: true,
    emptyNote: "No names at the daily low yet — they show up after the open.",
    emptyTip: "Nothing is at or near its intraday low right now — names appear once the session is underway.",
  },
};

function ExtremeRail({ kind, apiFetch, onSwitchTicker, variant }) {
  const cfg = RAIL_CFG[kind];
  // "panel" draws the SAME rows as a plain list inside a card instead of the
  // fixed marquee column. It exists because on a phone the four rails were
  // display:none — the data was fetched, the component was mounted, and four
  // of the app's most-used lists were simply unreachable. Same rows, same
  // gates, same tooltips; only the frame around them differs.
  const asPanel = variant === "panel";
  const isScan = cfg.source === "scan";
  const [scanRows, setScanRows] = useState([]);   // scan kinds: candidates
  const [srvRows, setSrvRows] = useState([]);     // server kinds: final rows
  const [liveQ, setLiveQ] = useState({});          // scan kinds: sym -> {last, chg}
  const [owned, setOwned] = useState(() => new Set()); // Schwab-held symbols
  const [vpH, setVpH] = useState(0);
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000));
  // Whether the source has ANSWERED yet. "No rows" before the first answer
  // is not "empty" — it is "not loaded" — and the two must not look alike:
  // an empty daily rail collapses and hands the frame its width, so calling
  // a loading rail empty would collapse it on every page load and snap the
  // frame open again a second later.
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);
  const vpRef = useRef(null);

  // Data source. Scan kinds: candidate set from the shared watchlist board,
  // then a live-quote overlay (below) so a stale scan can never show a price
  // the stock didn't trade. Server kinds: /api/daily_* does the ranking.
  useEffect(() => {
    let stop = false, t = null;
    const load = async () => {
      try {
        if (isScan) {
          const d = await sharedJson(apiFetch, "/api/watchlist_table", 30000);
          if (!stop) { setScanRows(cfg.scanPick((d && d.rows) || [])); if (d) setLoaded(true); }
        } else {
          const d = await okJson(await apiFetch(cfg.source));
          if (!stop) { setSrvRows((d && d.rows) || []); if (d && Array.isArray(d.rows)) setLoaded(true); }
        }
      } catch (_) { if (!stop) setFailed(true); }   // the rows already here stay
      if (!stop) t = setTimeout(load, isScan ? 60000 : 30000);
    };
    load();
    return () => { stop = true; if (t) clearTimeout(t); };
  }, [kind]);

  // Owned symbols from the Schwab portfolio (cached server-side ~5 min).
  useEffect(() => {
    let stop = false, t = null;
    const grab = async () => {
      try {
        const d = await sharedJson(apiFetch, "/api/broker/owned", 120000);
        if (!stop && d && Array.isArray(d.symbols)) {
          setOwned(new Set(d.symbols.map(s => String(s).toUpperCase())));
        }
      } catch (_) { /* highlight is best-effort */ }
      if (!stop) t = setTimeout(grab, 5 * 60 * 1000);
    };
    grab();
    return () => { stop = true; if (t) clearTimeout(t); };
  }, []);

  // Live-quote overlay for scan kinds (batched, pauses when hidden).
  const candKey = isScan ? scanRows.map(r => r.symbol).join(",") : "";
  useEffect(() => {
    if (!candKey) return;
    const syms = candKey.split(",");
    let stop = false, t = null;
    const poll = async () => {
      if (!document.hidden) {
        for (let i = 0; i < syms.length && !stop; i += 25) {
          const batch = syms.slice(i, i + 25);
          try {
            const r = await apiFetch(`/api/quote?tickers=${encodeURIComponent(batch.join(","))}`);
            if (!r.ok) continue;
            const j = await r.json();
            if (stop) return;
            const res = j.results || {};
            setLiveQ(prev => {
              const next = { ...prev };
              for (const s of batch) {
                const q = res[s];
                if (q && q.last != null) next[s] = { last: q.last, chg: q.change_pct != null ? q.change_pct : null };
              }
              return next;
            });
          } catch (_) {}
        }
      }
      if (!stop) t = setTimeout(poll, 30000);
    };
    poll();
    return () => { stop = true; if (t) clearTimeout(t); };
  }, [candKey]);

  // Age ticker for daily kinds: re-render every 5s so "35s/5m/2h since the
  // touch" ages live without refetching (the CSS scroll keeps running).
  useEffect(() => {
    if (isScan) return;
    const id = setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 5000);
    return () => clearInterval(id);
  }, [kind]);
  const ageStr = (ts) => {
    if (!ts) return "";
    const s = Math.max(0, nowSec - Math.floor(ts));
    if (s < 60) return `${s}s`;
    if (s < 3600) return `${Math.floor(s / 60)}m`;
    return `${Math.floor(s / 3600)}h`;
  };

  // Display rows. Scan kinds: prefer live price/change, recompute the
  // distance from the extreme, apply the real display gate, sort, cap 40.
  const rows = useMemo(() => {
    if (!isScan) return srvRows;
    const out = [];
    for (const r of scanRows) {
      const q = liveQ[r.symbol];
      const last = q && q.last != null ? q.last : r.last;
      if (last == null) continue;
      const chg = q && q.chg != null ? q.chg : r.change;
      const from = cfg.liveFrom(r, last);
      if (!cfg.keep(from)) continue;
      out.push({ ...r, _last: last, _chg: chg, _from: from });
    }
    out.sort(cfg.sort);
    return out.slice(0, 40);
  }, [kind, scanRows, liveQ, srvRows]);

  // Measure the (full-height) viewport. Each list copy is forced to AT LEAST
  // this height (min-height + space-evenly), so the rail always fills top to
  // bottom AND the same symbol never shows twice (one copy = one viewport).
  useEffect(() => {
    const measure = () => { if (vpRef.current) setVpH(vpRef.current.offsetHeight); };
    measure();
    window.addEventListener("resize", measure);
    const id = setTimeout(measure, 80);
    return () => { window.removeEventListener("resize", measure); clearTimeout(id); };
  }, [rows]);

  // v5.01: an empty daily rail collapses to a 30px label (CSS), and when BOTH
  // daily rails are empty the frame takes their width back. The frame is not
  // this component's to size, so the fact goes on <body> as a class and the
  // CSS does the arithmetic — the same way the theme reaches every rule.
  const railEmpty = !asPanel && !!cfg.emptyNote && loaded && rows.length === 0;
  useEffect(() => {
    const cls = `rail-empty-${kind}`;
    document.body.classList.toggle(cls, railEmpty);
    return () => document.body.classList.remove(cls);
  }, [kind, railEmpty]);

  if (!rows.length) {
    const note = loaded ? cfg.emptyNote || "No names on this list right now."
      : failed ? "This list did not load. Trying again shortly." : "Loading this list…";
    // Daily rails keep their frame with a note (pre-open nothing qualifies —
    // vanishing read as a missing feature); 52W rails simply hide. In panel
    // form nothing may vanish: the tab you picked must answer, even if the
    // answer is "no names yet".
    if (asPanel) {
      return (
        <div className="hlc-list hlc-empty" title={cfg.emptyTip || cfg.headTip}>
          {note}
        </div>
      );
    }
    if (!cfg.emptyNote) return null;
    return (
      <div className={`${cfg.wrapCls}${railEmpty ? " lrail--empty" : ""}`} aria-label={cfg.aria}>
        <div className={cfg.titleCls} title={`${cfg.emptyTip} ${cfg.headTip}.`}>{cfg.heading}</div>
        <div className="lrail-empty" title={cfg.emptyTip}>{note}</div>
      </div>
    );
  }
  const colH = Math.max(vpH || 0, rows.length * 62);
  const dur = Math.max(16, Math.round(colH / 35));   // ~35 px/s scroll
  const topTag = lrailTopTag(rows);
  const Col = ({ hidden }) => (
    <div className="lr-col" aria-hidden={hidden || undefined} style={vpH ? { minHeight: `${vpH}px` } : undefined}>
      {rows.map((r, i) => {
        const isOwned = owned.has(String(r.symbol).toUpperCase());
        const last = isScan ? r._last : r.last;
        const chg = isScan ? r._chg : r.change;
        return (
        <button key={i} className={`lr-item${isOwned ? " owned" : ""}`} onClick={() => onSwitchTicker && onSwitchTicker(r.symbol)}
                title={cfg.itemTip(r, isOwned)}>
          <span className="lr-line1">
            <span className="lr-sym">{r.symbol}</span>
            {cfg.dash && <span className="lr-dash">-</span>}
            <span className="lr-px">${Number(last).toFixed(2)}</span>
          </span>
          <span className="lr-line2">
            <span className={`lr-chg ${(chg || 0) >= 0 ? "up" : "down"}`}>
              {chg == null ? "—" : `${chg >= 0 ? "+" : ""}${Number(chg).toFixed(2)}%`}
            </span>
            {isScan
              ? cfg.cell2(r)
              : <span className="lr-age" title={cfg.ageTip}>{ageStr(r.hit_ts)}</span>}
          </span>
          <span className="lr-line3" title={r.tag ? `Tag: ${r.tag}` : "No tag"}>
            {r.tag || "—"}
          </span>
        </button>
        );
      })}
    </div>
  );
  if (asPanel) {
    return (
      <div className="hlc-list" aria-label={cfg.aria}>
        {topTag && (
          <div className="hlc-subtag" title={cfg.subtagTip(topTag)}>
            Most common tag: {topTag.tag} · {topTag.n}
          </div>
        )}
        <Col />
      </div>
    );
  }
  return (
    <div className={cfg.wrapCls} aria-label={cfg.aria}>
      <div className={cfg.titleCls} title={cfg.headTip}>{cfg.heading}</div>
      {topTag && (
        <div className={cfg.subtagCls} title={cfg.subtagTip(topTag)}>
          {topTag.tag} · {topTag.n}
        </div>
      )}
      <div className="lrail-vp" ref={vpRef}>
        <div className="lrail-track" style={{ animationDuration: `${dur}s` }}>
          <Col inner />
          <Col hidden />
        </div>
      </div>
    </div>
  );
}

// ── Highs and lows, on a phone (v4.92) ─────────────────────────────────────
//
// The four rails only exist above a 2080px viewport; below it they were hidden
// entirely, so on the device Jerry actually carries, four of the lists he uses
// most had no route at all. Here they are one card with four tabs, inside the
// workspace, with the same rows and the same gates. Only the SELECTED list
// mounts — so this polls less than the four hidden rails it replaces, not
// more.
const HIGHLOW_TABS = [
  { kind: "low52", label: "Near 52W Low", cls: "low",
    tip: "Watchlist stocks within 3% of their 52-week low." },
  { kind: "dailyLow", label: "Daily Low", cls: "lowdaily",
    tip: "Watchlist stocks at or within 1% of today's session low." },
  { kind: "dailyHigh", label: "Daily High", cls: "daily",
    tip: "Watchlist stocks at or within 1% of today's session high." },
  { kind: "high52", label: "Near 52W High", cls: "high",
    tip: "Watchlist stocks within 3% of their 52-week high." },
];
const HIGHLOW_KEY = "jerry_highlow_tab_v1";

function HighLowCard({ apiFetch, onSwitchTicker }) {
  const [kind, setKind] = useState(() => {
    try { return localStorage.getItem(HIGHLOW_KEY) || "dailyHigh"; }
    catch (e) { return "dailyHigh"; }
  });
  const pick = (k) => {
    setKind(k);
    try { localStorage.setItem(HIGHLOW_KEY, k); } catch (e) {}
  };
  const cur = HIGHLOW_TABS.find(t => t.kind === kind) || HIGHLOW_TABS[2];
  return (
    <div className="card hlc-card">
      <div className="kicker" title="The same four high/low lists that flank the desktop layout. On a wide screen they are always-on side columns; here they share one card so all four stay reachable.">
        Highs &amp; Lows
      </div>
      <div className="hlc-tabs" role="tablist" aria-label="High and low lists">
        {HIGHLOW_TABS.map(t => (
          <button key={t.kind} type="button" role="tab"
                  aria-selected={t.kind === kind}
                  className={`hlc-tab hlc-${t.cls}${t.kind === kind ? " on" : ""}`}
                  title={t.tip} onClick={() => pick(t.kind)}>
            {t.label}
          </button>
        ))}
      </div>
      <div className="hlc-body" title={cur.tip}>
        <ExtremeRail key={kind} kind={kind} variant="panel" apiFetch={apiFetch}
                     onSwitchTicker={onSwitchTicker} />
      </div>
    </div>
  );
}

// Memoize the heavy, self-contained ticker cards so unrelated App state
// changes (hovers, sidebar, other tabs) don't re-render them. Their props
// (apiFetch, switchTicker, ticker) are stable identities from App.
const SwingPatternCardM = React.memo(SwingPatternCard);
const NewsCardM = React.memo(NewsCard);
const ScreenersHubM = React.memo(ScreenersHub);
Object.assign(window, {
  SwingPatternCard: SwingPatternCardM, NewsCard: NewsCardM, ScreenersHub: ScreenersHubM,
});
// Heavy, prop-driven cards are wrapped in React.memo so they don't re-render
// every time the App re-renders for unrelated state (settings toggles, the 30s
// staleness tick, sibling-card updates). memo only ever SKIPS a render when
// props are shallow-equal, so it's safe for these pure components; small
// helpers/rows are left unwrapped.
// ── Market Breadth: grouped HOD/LOD rotation scanner ──────────────────────
// A pure derived view: reads a per-symbol snapshot (price + day/52w extremes +
// group meta) and aggregates it by sector / industry / tag to show which groups
// are broadly making new highs vs lows (rotation strength). No API calls of its
// own beyond fetching that one snapshot.
const BREADTH_KEY = "jerry_breadth_v1";
const BREADTH_THRESH = 0.0015;   // 0.15% — "at/near" tolerance for HOD/LOD
const BREADTH_COLS = [
  { k: "name", label: "Group", str: true, title: "Sector / industry / tag" },
  { k: "strength", label: "Str", title: "Rotation strength: (HOD−LOD)/total × 100, −100…+100" },
  { k: "hod", label: "HOD", title: "Names at/near their high of day" },
  { k: "lod", label: "LOD", title: "Names at/near their low of day" },
  { k: "net", label: "Net", title: "HOD − LOD" },
  { k: "hodPct", label: "HOD%", title: "Share of the group at its high of day" },
  { k: "lodPct", label: "LOD%", title: "Share of the group at its low of day" },
  { k: "total", label: "Stk", title: "Stocks in the group" },
  { k: "h52", label: "52H", title: "Names printing a new 52-week high" },
  { k: "l52", label: "52L", title: "Names printing a new 52-week low" },
];

function aggregateBreadth(livePrices, stockMeta, view) {
  const groups = {};
  for (const sym in livePrices) {
    if (sym[0] === "/" || sym[0] === "^") continue;         // futures / indices
    const p = livePrices[sym];
    if (!p || !(p.price > 0)) continue;
    const meta = stockMeta[sym];
    if (!meta) continue;
    const key = String(meta[view] || "").trim();
    if (!key || key === "ETF") continue;
    const isHOD = p.dayHigh > 0 && p.price >= p.dayHigh * (1 - BREADTH_THRESH);
    const isLOD = p.dayLow > 0 && p.price <= p.dayLow * (1 + BREADTH_THRESH);
    const is52H = p.high52 > 0 && p.dayHigh > 0 && p.dayHigh >= p.high52 * 0.998;
    const is52L = p.low52 > 0 && p.dayLow > 0 && p.dayLow <= p.low52 * 1.002;
    const g = groups[key] || (groups[key] = {
      name: key, total: 0, hod: 0, lod: 0, h52: 0, l52: 0, hodStocks: [], lodStocks: [] });
    g.total++;
    if (is52H) g.h52++;
    if (is52L) g.l52++;
    const rec = { sym, name: meta.name || sym, price: p.price, chg: p.changePct,
                  mktCap: p.marketCap, is52H, is52L };
    if (isHOD) { g.hod++; g.hodStocks.push(rec); }
    if (isLOD) { g.lod++; g.lodStocks.push(rec); }
  }
  return Object.values(groups).map(g => ({
    ...g, net: g.hod - g.lod,
    hodPct: g.total ? g.hod / g.total : 0,
    lodPct: g.total ? g.lod / g.total : 0,
    strength: g.total ? Math.round((g.hod - g.lod) / g.total * 100) : 0,
  }));
}

function strengthTier(s) {
  return s > 30 ? "hh" : s > 10 ? "h" : s < -30 ? "ll" : s < -10 ? "l" : "n";
}

function BreadthStockList({ title, tone, stocks, sort, setSort, onLoadTicker }) {
  const cols = [
    { k: "sym", label: "Sym", str: true,
      tip: "Ticker symbol. Click a row to load this stock across the dashboard." },
    { k: "name", label: "Name", str: true, tip: "Company name." },
    { k: "price", label: "Price", tip: "Latest traded price." },
    { k: "chg", label: "Chg%", tip: "Percent change on the session so far." },
    { k: "mktCap", label: "Cap", tip: "Market capitalisation — shares outstanding times price." },
  ];
  const rows = stocks.slice().sort((a, b) => {
    const c = cols.find(x => x.k === sort.k);
    let av = a[sort.k], bv = b[sort.k], r;
    r = c && c.str ? String(av || "").localeCompare(String(bv || "")) : (av || 0) - (bv || 0);
    return sort.dir === "desc" ? -r : r;
  });
  const th = (c) => (
    <th key={c.k} className={c.str ? "" : "num"} onClick={() =>
      setSort(sort.k === c.k ? { k: c.k, dir: sort.dir === "desc" ? "asc" : "desc" }
                             : { k: c.k, dir: c.str ? "asc" : "desc" })}
      title={`${c.tip} Click to sort by this column.`}>{c.label}{sort.k === c.k ? (sort.dir === "desc" ? " ↓" : " ↑") : ""}</th>
  );
  return (
    <div className={`mb-drill-col mb-${tone}`}>
      <div className="mb-drill-h">{title} <span className="mb-drill-n">{stocks.length}</span></div>
      <div className="scan-table-wrap">
        <table className="scan-table mb-drill-table">
          <thead><tr>{cols.map(th)}</tr></thead>
          <tbody>
            {rows.map(s => (
              <tr key={s.sym} className={`scan-row${s.is52H || s.is52L ? " mb-52" : ""}`}
                  onClick={() => onLoadTicker && onLoadTicker(s.sym)} title={`Load ${s.sym}`}>
                <td>
                  <b>{s.sym}</b>
                  {s.is52H && <span className="mb-badge mb-badge-h" title="New 52-week high">52H</span>}
                  {s.is52L && <span className="mb-badge mb-badge-l" title="New 52-week low">52L</span>}
                </td>
                <td className="mb-name">{s.name}</td>
                <td className="num">${s.price != null ? Number(s.price).toFixed(2) : "—"}</td>
                <td className={`num ${(s.chg || 0) >= 0 ? "up" : "down"}`}>{s.chg == null ? "—" : `${s.chg >= 0 ? "+" : ""}${Number(s.chg).toFixed(2)}%`}</td>
                <td className="num">{fmtMktCap(s.mktCap)}</td>
              </tr>
            ))}
            {!rows.length && <tr><td colSpan={5} className="mb-empty-cell">none</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function MarketBreadthCard({ apiFetch, onLoadTicker }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);
  const saved = (() => { try { return JSON.parse(localStorage.getItem(BREADTH_KEY)) || {}; } catch (_) { return {}; } })();
  const [view, setView] = useState(saved.view || "sector");
  const [sortCol, setSortCol] = useState(saved.sortCol || "net");
  const [sortDir, setSortDir] = useState(saved.sortDir || "desc");
  const [minStocks, setMinStocks] = useState(saved.minStocks || 3);
  const [drill, setDrill] = useState(null);
  const [hodSort, setHodSort] = useState({ k: "chg", dir: "desc" });
  const [lodSort, setLodSort] = useState({ k: "chg", dir: "asc" });

  // Deep-link from the context bar's rotation chips: clicking "Technology"
  // there opens THIS tab already drilled into Technology (sector view), and
  // scrolls the drill panel into view. Handles both the first mount (handoff
  // via window.__breadthDrill) and later clicks (custom event) since this
  // panel stays mounted once visited.
  useEffect(() => {
    const apply = (name) => {
      if (!name) return;
      setView("sector");
      setDrill(name);
      setTimeout(() => {
        try { document.querySelector(".mb-drill") && document.querySelector(".mb-drill").scrollIntoView({ behavior: "smooth", block: "start" }); } catch (_) {}
      }, 350);
    };
    apply(window.__breadthDrill);
    window.__breadthDrill = null;
    const h = (e) => apply(e.detail);
    window.addEventListener("breadth-drill", h);
    return () => window.removeEventListener("breadth-drill", h);
  }, []);

  useEffect(() => {
    let stop = false, t = null;
    const load = async () => {
      try {
        const r = await apiFetch("/api/market_breadth");
        const d = await r.json();
        if (!stop) { setData(d); setErr(d && d.error ? d.error : null); setLoading(false); }
      } catch (e) { if (!stop) { setErr(String(e)); setLoading(false); } }
      if (!stop) t = setTimeout(load, document.hidden ? 60000 : 20000);
    };
    load();
    const onVis = () => { if (!document.hidden) load(); };
    document.addEventListener("visibilitychange", onVis);
    return () => { stop = true; if (t) clearTimeout(t); document.removeEventListener("visibilitychange", onVis); };
  }, []);

  useEffect(() => {   // persist settings (debounced ~500ms)
    const id = setTimeout(() => {
      try { localStorage.setItem(BREADTH_KEY, JSON.stringify({ view, sortCol, sortDir, minStocks })); } catch (_) {}
    }, 500);
    return () => clearTimeout(id);
  }, [view, sortCol, sortDir, minStocks]);

  const { livePrices, stockMeta } = useMemo(() => {
    const lp = {}, sm = {}, stocks = (data && data.stocks) || {};
    for (const sym in stocks) {
      const s = stocks[sym];
      lp[sym] = { price: s.price, dayHigh: s.dayHigh, dayLow: s.dayLow, high52: s.high52,
                  low52: s.low52, changePct: s.changePct, marketCap: s.marketCap };
      sm[sym] = { name: s.name, sector: s.sector, industry: s.industry, tag: s.tag };
    }
    return { livePrices: lp, stockMeta: sm };
  }, [data]);

  const groups = useMemo(() => aggregateBreadth(livePrices, stockMeta, view), [livePrices, stockMeta, view]);
  const filtered = useMemo(() => groups.filter(g => g.total >= minStocks), [groups, minStocks]);
  const sorted = useMemo(() => {
    const col = BREADTH_COLS.find(c => c.k === sortCol) || BREADTH_COLS[0];
    const arr = filtered.slice().sort((a, b) => {
      const av = a[sortCol], bv = b[sortCol];
      const r = col.str ? String(av || "").localeCompare(String(bv || "")) : (av || 0) - (bv || 0);
      return sortDir === "desc" ? -r : r;
    });
    return arr;
  }, [filtered, sortCol, sortDir]);
  const byStrength = useMemo(() =>
    filtered.slice().sort((a, b) => b.strength - a.strength), [filtered]);
  const totals = useMemo(() => {
    let H = 0, L = 0, T = 0;
    filtered.forEach(g => { H += g.hod; L += g.lod; T += g.total; });
    return { groups: filtered.length, hod: H, lod: L, total: T };
  }, [filtered]);
  const drillGroup = drill ? filtered.find(g => g.name === drill) : null;

  const setSort = (k) => {
    if (sortCol === k) setSortDir(sortDir === "desc" ? "asc" : "desc");
    else { setSortCol(k); setSortDir(BREADTH_COLS.find(c => c.k === k) && BREADTH_COLS.find(c => c.k === k).str ? "asc" : "desc"); }
  };
  const maxStr = Math.max(1, ...byStrength.map(g => Math.abs(g.strength)));

  if (loading) return <div className="card mb-card"><CardNote kind="loading">Reading breadth…</CardNote></div>;
  if (err && !filtered.length) return <div className="card mb-card"><CardNote kind="error" onRetry={() => { setLoading(true); setData(null); }}>Breadth unavailable — {err}</CardNote></div>;

  return (
    <div className="card mb-card">
      <div className="mb-head">
        <div>
          <div className="mb-title" title="Which groups are broadly making new highs vs lows right now — sector/industry rotation strength, live.">Market Breadth <span className="mb-sub">rotation by {view}</span></div>
          <div className="mb-summary">{totals.groups} groups · <b className="up">{totals.hod} HOD</b> · <b className="down">{totals.lod} LOD</b> · {totals.total} stocks</div>
        </div>
        <div className="mb-controls">
          <div className="mb-seg" role="tablist">
            {["sector", "industry", "tag"].map(v => (
              <button key={v} className={view === v ? "active" : ""} onClick={() => { setView(v); setDrill(null); }}
                      title={`Group by ${v}`}>{v[0].toUpperCase() + v.slice(1)}</button>
            ))}
          </div>
          <label className="mb-min" title="Hide groups with fewer than this many stocks">
            min <b>{minStocks}</b>
            <input type="range" min="1" max="10" value={minStocks}
                   onChange={e => setMinStocks(Number(e.target.value))} />
          </label>
        </div>
      </div>

      {/* Rotation strength bar chart — top 15 by strength */}
      <div className="mb-bars" title="Top 15 groups by rotation strength. Click a bar to drill in.">
        {byStrength.slice(0, 15).map(g => (
          <button key={g.name} className="mb-bar-row" onClick={() => setDrill(g.name)} title={`${g.name}: strength ${g.strength}`}>
            <span className="mb-bar-lbl">{g.name}</span>
            <span className="mb-bar-track">
              <span className={`mb-bar-fill ${g.strength >= 0 ? "pos" : "neg"}`}
                    style={{ width: `${Math.abs(g.strength) / maxStr * 100}%` }} />
            </span>
            <span className={`mb-bar-val ${g.strength >= 0 ? "up" : "down"}`}>{g.strength > 0 ? "+" : ""}{g.strength}</span>
          </button>
        ))}
        {!byStrength.length && <div className="mb-empty">No groups meet the minimum — lower the slider or wait for the scan.</div>}
      </div>

      {/* Heatmap tiles */}
      {/* Heatmap: tile WIDTH ∝ √(stocks in group) — the market-weight feel of a
          real sector map — and background intensity is CONTINUOUS with rotation
          strength (not tiered), so +40 visibly outglows +10. */}
      <div className="mb-heat">
        {byStrength.map(g => {
          const s = g.strength;
          // srgb mix against a neutral dark keeps reds red and greens green
          // (an oklch mix with the blue-tinted bg goes muddy purple).
          const mag = Math.min(85, 28 + Math.abs(s) * 1.5);
          const bg = s > 0 ? `color-mix(in srgb, var(--up) ${mag}%, #0d1015)`
                   : s < 0 ? `color-mix(in srgb, var(--down) ${mag}%, #0d1015)` : undefined;
          return (
          <button key={g.name} className={`mb-heat-tile${Math.abs(s) >= 12 ? " mb-heat-hot" : ""}`}
                  style={{ flexGrow: Math.max(1, Math.sqrt(g.total)), ...(bg ? { background: bg, borderColor: "transparent" } : {}) }}
                  onClick={() => setDrill(g.name)} title={`${g.name} — strength ${s} · ${g.hod} at highs / ${g.lod} at lows of ${g.total} stocks · tile width ∝ group size, color ∝ strength · click to drill in`}>
            <span className="mb-heat-name">{g.name}</span>
            <span className="mb-heat-str">{s > 0 ? "+" : ""}{s}</span>
            <span className="mb-heat-cnt">{g.hod}H / {g.lod}L / {g.total}</span>
          </button>
          );
        })}
      </div>

      {/* Data table */}
      <div className="scan-table-wrap">
        <table className="scan-table mb-table">
          <thead>
            <tr>{BREADTH_COLS.map(c => (
              <th key={c.k} className={c.str ? "" : "scan-th-num"} title={c.title}
                  onClick={() => setSort(c.k)}>{c.k === "name" ? view[0].toUpperCase() + view.slice(1) : c.label}{sortCol === c.k ? (sortDir === "desc" ? " ↓" : " ↑") : ""}</th>
            ))}</tr>
          </thead>
          <tbody>
            {sorted.map(g => (
              <tr key={g.name} className="scan-row" onClick={() => setDrill(g.name)} title="Drill into this group">
                <td className="mb-gname">{g.name}</td>
                <td className="scan-num mb-strcell">
                  <span className={`mb-strbar ${g.strength >= 0 ? "pos" : "neg"}`} style={{ width: `${Math.min(100, Math.abs(g.strength))}%` }} />
                  <b className={g.strength >= 0 ? "up" : "down"}>{g.strength > 0 ? "+" : ""}{g.strength}</b>
                </td>
                <td className="scan-num up">{g.hod}</td>
                <td className="scan-num down">{g.lod}</td>
                <td className={`scan-num ${g.net >= 0 ? "up" : "down"}`}>{g.net > 0 ? "+" : ""}{g.net}</td>
                <td className="scan-num">{Math.round(g.hodPct * 100)}%</td>
                <td className="scan-num">{Math.round(g.lodPct * 100)}%</td>
                <td className="scan-num">{g.total}</td>
                <td className="scan-num up">{g.h52 || "·"}</td>
                <td className="scan-num down">{g.l52 || "·"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Drill-down */}
      {drillGroup && (
        <div className="mb-drill">
          <div className="mb-drill-top">
            <b>{drillGroup.name}</b>
            <span className="mb-drill-meta">strength {drillGroup.strength > 0 ? "+" : ""}{drillGroup.strength} · {drillGroup.hod} HOD / {drillGroup.lod} LOD / {drillGroup.total} stocks</span>
            <button className="mb-drill-x" onClick={() => setDrill(null)} title="Close">✕</button>
          </div>
          <div className="mb-drill-grid">
            <BreadthStockList title="At high of day" tone="hod" stocks={drillGroup.hodStocks} sort={hodSort} setSort={setHodSort} onLoadTicker={onLoadTicker} />
            <BreadthStockList title="At low of day" tone="lod" stocks={drillGroup.lodStocks} sort={lodSort} setSort={setLodSort} onLoadTicker={onLoadTicker} />
          </div>
        </div>
      )}
    </div>
  );
}

// ── Market Context bar ────────────────────────────────────────────────────
// Fills the band under the futures strip: is premium safe today (SPY gamma
// regime), what can blow up today (macro events + watchlist earnings within a
// week), and where the flow is rotating (sector ribbon from the board). One
// always-on strip so you never trade blind into a Fed day or an earnings gap.
function MarketContextBar({ apiFetch, onSwitchTicker, onOpenBreadth }) {
  const [ctx, setCtx] = useState(null);
  const [ctxFailed, setCtxFailed] = useState(false);
  const [board, setBoard] = useState(null);
  useEffect(() => {
    let stop = false, t1 = null, t2 = null;
    const grab = async (u, set, ms, ref) => {
      try { const d = await sharedJson(apiFetch, u, Math.min(ms / 2, 30000)); if (!stop) set(d); }
      catch (_) { if (!stop && set === setCtx) setCtxFailed(true); }
      if (!stop) ref.id = setTimeout(() => grab(u, set, ms, ref), document.hidden ? ms * 3 : ms);
    };
    const r1 = {}, r2 = {};
    grab("/api/market_context", setCtx, 120000, r1);
    grab("/api/watchlist_table", setBoard, 60000, r2);
    return () => { stop = true; clearTimeout(r1.id); clearTimeout(r2.id); };
  }, []);

  const rotation = useMemo(() => {
    const scored = board && board.rows ? edgesFor(board.rows) : [];
    const agg = {};
    scored.forEach(r => {
      if (r.edge == null || !r.sector) return;
      const s = agg[r.sector] || (agg[r.sector] = { sector: r.sector, net: 0, n: 0 });
      s.n++; if (r.edge >= 25) s.net++; else if (r.edge <= -25) s.net--;
    });
    return Object.values(agg).filter(s => s.n >= 3).sort((a, b) => b.net - a.net);
  }, [board]);

  if (!ctx && !board) return <div className="mctx mctx-skel" />;
  const gamma = ctx && ctx.gamma;
  const macro = (ctx && ctx.macro) || [];
  const earn = (ctx && ctx.earnings_soon) || [];
  // "Nothing today" is only said by an answer that looked (v5.51).
  const looked = !!ctx && !ctx.error && Array.isArray(ctx.macro);
  const quiet = looked && !macro.length && !earn.length;
  const maxNet = Math.max(1, ...rotation.map(r => Math.abs(r.net)));
  return (
    <div className="mctx">
      <div className="mctx-line">
        {gamma
          ? <span className={`mctx-gamma mctx-g-${gamma.regime}`}
                  title={gamma.regime === "long"
                    ? `SPY dealers are LONG gamma (net GEX +$${gamma.net_gex}B) — expect pinning / mean-reversion. Premium-selling friendly.`
                    : `SPY dealers are SHORT gamma (net GEX $${gamma.net_gex}B) — expect trending / explosive moves. Premium is a trap; favor buying or sizing down.`}>
              <span className="mctx-dot" />GAMMA <b>{gamma.regime === "long" ? "Long γ · pinning" : "Short γ · explosive"}</b>
            </span>
          : <span className="mctx-gamma mctx-g-na" title="SPY gamma read unavailable (needs the option chain).">GAMMA <b>—</b></span>}
        <span className="mctx-events">
          {quiet && <span className="mctx-quiet">No major catalysts today</span>}
          {!looked && <span className="mctx-quiet" title="Macro events and watchlist earnings could not be read. It is asked for again every two minutes.">
            {ctx || ctxFailed ? "Today's catalysts did not load" : "Reading today's catalysts…"}</span>}
          {macro.map((e, i) => (
            <span key={i} className="mctx-ev" title={`${e.event} — ${e.today ? "today " + (e.time || "") : "tomorrow"}. High-impact macro; expect a volatility spike.`}>
              <span className="mctx-ev-dot" /><b>{e.event}</b> {e.today ? (e.time || "today") : "tmrw"}
            </span>
          ))}
          {earn.length > 0 && (
            <span className="mctx-earn" title="Watchlist names reporting earnings within a week — do NOT sell premium or open a directional ticket whose expiry crosses these dates.">
              ⚠ earnings {earn.slice(0, 5).map(x => (
                <button key={x.sym} className="mctx-earn-sym" onClick={() => onSwitchTicker && onSwitchTicker(x.sym)} title={`Load ${x.sym} — earnings in ${x.days}d`}>{x.sym}<small>{x.days}d</small></button>
              ))}
            </span>
          )}
        </span>
      </div>
      <div className="mctx-ribbon" onClick={onOpenBreadth} title="Sector rotation by options flow (net bullish − bearish EDGE). Click a sector to open it drilled-in on the Breadth tab.">
        <span className="mctx-rlbl">Rotation</span>
        {rotation.slice(0, 14).map(r => (
          <button key={r.sector} className={`mctx-chip ${r.net > 0 ? "pos" : r.net < 0 ? "neg" : "flat"}`}
                style={{ opacity: 0.55 + 0.45 * Math.abs(r.net) / maxNet }}
                title={`${r.sector}: net flow ${r.net > 0 ? "+" : ""}${r.net} across ${r.n} names — click to open ${r.sector} on the Breadth tab (drilled into its HOD/LOD lists)`}
                onClick={(e) => {
                  e.stopPropagation();
                  try { window.__breadthDrill = r.sector; window.dispatchEvent(new CustomEvent("breadth-drill", { detail: r.sector })); } catch (_) {}
                  onOpenBreadth && onOpenBreadth();
                }}>
            {r.sector}<b>{r.net > 0 ? "+" : ""}{r.net}</b>
          </button>
        ))}
        {!rotation.length && <span className="mctx-quiet">rotation pending scan…</span>}
      </div>
    </div>
  );
}

// ── Opportunity ribbon (v3.64) ─────────────────────────────────────────────
// ONE compact cross-scanner line under the context bar: the strongest
// current setup from each ALREADY-CACHED scanner board. Strictly read-only:
// every source is a pure snapshot endpoint (juice/radar are deliberately
// EXCLUDED — reading them starts their background workers), fetched through
// sharedJson so the ribbon never adds a poll a card isn't already making.
// No black-box score: each chip shows the source scanner's own number and
// the tooltip spells out exactly what produced it. Boards older than 20
// minutes are labeled with their age; demo earnings data never qualifies;
// nothing qualifying = an explicit "no current setups" line.
const OPP_STALE_MIN = 20;
function OpportunityRibbon({ apiFetch, onSwitchTicker, onChangeTab }) {
  const [b, setB] = useState(null);
  useEffect(() => {
    let stop = false, t = null;
    const load = async () => {
      const grab = (u, ttl) => sharedJson(apiFetch, u, ttl).catch(() => null);
      const [wl, iv, eo, rg, pb] = await Promise.all([
        grab("/api/watchlist_table", 60000), grab("/api/ivrank", 120000),
        grab("/api/earnings_scan", 120000), grab("/api/range_scan", 120000),
        grab("/api/playbook", 120000),   // pure join of cached boards — never scans
      ]);
      if (!stop) setB({ wl, iv, eo, rg, pb });
      if (!stop) t = setTimeout(load, document.hidden ? 300000 : 90000);
    };
    load();
    return () => { stop = true; if (t) clearTimeout(t); };
  }, []);

  const chips = useMemo(() => {
    if (!b) return [];
    const out = [];
    const ageMin = (iso) => {
      if (!iso) return null;
      const ms = Date.now() - new Date(iso).getTime();
      return Number.isFinite(ms) && ms >= 0 ? Math.round(ms / 60000) : null;
    };
    // FLOW EDGE — the strongest |edge| on the watchlist board (same number
    // as the Watchlist tab's EDGE column; computed from data already here).
    if (b.wl && b.wl.rows && b.wl.rows.length) {
      const scored = edgesFor(b.wl.rows).filter(r => r.edge != null);
      const top = scored.slice().sort((x, y) => Math.abs(y.edge) - Math.abs(x.edge))[0];
      if (top && Math.abs(top.edge) >= 40) out.push({
        key: "edge", label: "FLOW EDGE", sym: top.symbol,
        val: `${top.edge > 0 ? "+" : ""}${Math.round(top.edge)}`,
        tone: top.edge > 0 ? "up" : "down", tab: "watchlist",
        age: ageMin(b.wl.as_of || b.wl.generated_at),
        tip: `${top.symbol}: watchlist flow-edge ${Math.round(top.edge)} — net options-flow conviction (−100…+100) from premium lean, cross-sectional net-premium rank and signal confluence. Identical to the EDGE column on the Watchlist tab (source board, not a new scan). Click → Watchlist.`,
      });
    }
    // HV RANK — richest realized-vol rank (premium-selling candidate).
    if (b.iv && b.iv.rows && b.iv.rows.length) {
      const top = b.iv.rows[0];   // board is sorted rank-desc
      if (top && top.rank >= 70) out.push({
        key: "hv", label: "HV RANK", sym: top.ticker, val: String(Math.round(top.rank)),
        tone: "up", tab: "discover",
        age: ageMin(b.iv.status && b.iv.status.last_scan),
        tip: `${top.ticker}: HV rank ${Math.round(top.rank)} — current 20d realized vol vs its own 1-year range ${top.hv_low}–${top.hv_high}%${top.rank_n ? ` (n=${top.rank_n} readings)` : ""}. A proxy for IV rank (premium likely rich). From the HV Rank scanner board. Click → Discover scanners.`,
      });
    }
    // EARNINGS — best actionable earnings-ops setup (never demo rows).
    if (b.eo && !b.eo.demo && b.eo.rows && b.eo.rows.length) {
      const cand = b.eo.rows.filter(r => (r.score || 0) >= 70 &&
        !/no.?trade|avoid/i.test(String(r.action || r.setup || "")));
      const top = cand.sort((x, y) => (y.score || 0) - (x.score || 0))[0];
      if (top) out.push({
        key: "earn", label: "EARNINGS", sym: top.ticker, val: String(Math.round(top.score)),
        tone: "up", tab: "earnops",
        age: ageMin(b.eo.status && b.eo.status.last_scan),
        tip: `${top.ticker}: earnings-ops score ${Math.round(top.score)} (${String(top.setup || "").replace(/_/g, " ")}${top.days_to_earnings != null ? `, reports in ${top.days_to_earnings}d` : ""}). Score = the Earnings Ops scanner's own liquidity/IV-edge/confirmation blend — full breakdown on its row. Click → Earnings Ops.`,
      });
    }
    // PLAYBOOK — highest-conviction direction×premium quadrant call.
    if (b.pb && b.pb.rows && b.pb.rows.length) {
      const top = b.pb.rows[0];   // board is sorted conviction-desc
      if (top && top.conviction >= 70 && !top.earnings_soon) out.push({
        key: "playbook", label: "PLAYBOOK", sym: top.ticker,
        val: `${top.play} ${Math.round(top.conviction)}`,
        tone: top.tone === "bull" ? "up" : "down", tab: "discover",
        age: ageMin((b.pb.sources && b.pb.sources.trend && b.pb.sources.trend.last_scan) || null),
        tip: `${top.ticker}: ${top.play} — conviction ${Math.round(top.conviction)} (60% trend strength ${Math.round(top.trend_score || 0)} + 40% premium edge, HV rank ${Math.round(top.hv_rank)}). ${(top.reasons || [])[0] || ""} Click → Discover › Playbook.`,
      });
    }
    // RANGE — closest to a multi-week extreme (weekly-selling location).
    if (b.rg && b.rg.rows && b.rg.rows.length) {
      const top = b.rg.rows[0];   // board is sorted edge-desc
      if (top && top.edge >= 80) out.push({
        key: "range", label: "RANGE", sym: top.ticker, val: `${Math.round(top.edge)}%`,
        tone: top.side === "put" ? "down" : "up", tab: "scanners",
        age: ageMin(b.rg.status && b.rg.status.last_scan),
        tip: `${top.ticker}: ${Math.round(top.edge)}% proximity to its ${top.side === "put" ? "multi-week LOW (put-selling zone)" : "multi-week HIGH (call-selling zone)"} — the Range Location scan's own edge number (location, not a probability). Click → Scanners.`,
      });
    }
    return out;
  }, [b]);

  if (!b) return null;                       // nothing fetched yet — no flash
  const anyBoard = b.wl || b.iv || b.eo || b.rg;
  return (
    <div className="opp-ribbon" role="navigation" aria-label="Current opportunities across scanners">
      <span className="opp-title" title="The strongest current setup from each cached scanner board (watchlist flow edge, HV rank, earnings ops, range location). Read-only: reuses each scanner's existing data — never triggers a scan. Each chip shows that scanner's own number; hover for the exact inputs.">OPPORTUNITIES</span>
      {chips.length === 0 && (
        <span className="opp-none">{anyBoard ? "no current setups — scanners have nothing above threshold" : "scanners idle — boards not populated yet"}</span>
      )}
      {chips.map(c => (
        <button key={c.key} className={`opp-chip ${c.tone}`} title={c.tip}
                onClick={() => { onSwitchTicker && onSwitchTicker(c.sym); onChangeTab && onChangeTab(c.tab); }}>
          <em>{c.label}</em><b>{c.sym}</b><span className="num">{c.val}</span>
          {c.age != null && c.age > OPP_STALE_MIN && <span className="opp-stale" title={`This board last refreshed ${c.age} minutes ago — treat as stale until its scanner runs again.`}>{c.age}m old</span>}
        </button>
      ))}
    </div>
  );
}

// ── Picks Journal ─────────────────────────────────────────────────────────
// The log of every early-mover pick you snapshotted from the posture card:
// what you saw (price, ticket, thesis, posture) at the moment you logged it,
// plus the live price and how far it has moved toward the thesis since — so you
// can actually score how good the picks were.
function pjWhen(iso) {
  try {
    const d = new Date(iso);
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric" })
      + ", " + d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  } catch (_) { return iso || "—"; }
}
const pj2 = (v) => v != null && v === v ? Number(v).toFixed(2) : "—";

function PicksJournalCard({ apiFetch, onSwitchTicker }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [loading, setLoading] = useState(true);
  const load = React.useCallback(async () => {
    try { setData(await okJson(await apiFetch("/api/pick_journal", { noCache: true }))); setErr(null); }
    catch (e) { setErr("Your picks did not load: " + e.message); }
    setLoading(false);
  }, [apiFetch]);
  useEffect(() => {
    let stop = false, t = null;
    const run = async () => { await load(); if (!stop) t = setTimeout(run, document.hidden ? 120000 : 45000); };
    run();
    const onVis = () => { if (!document.hidden) load(); };
    document.addEventListener("visibilitychange", onVis);
    return () => { stop = true; if (t) clearTimeout(t); document.removeEventListener("visibilitychange", onVis); };
  }, [load]);
  const del = async (id) => {
    try { await okJson(await apiFetch("/api/pick_journal/delete", { method: "POST", body: JSON.stringify({ id }) })); load(); }
    catch (e) { setErr("Not removed: " + e.message); }
  };
  const picks = (data && data.picks) || [];
  const stats = useMemo(() => {
    const scored = picks.filter(p => p.pct_toward != null);
    const wins = scored.filter(p => p.pct_toward > 0).length;
    const avg = scored.length ? scored.reduce((a, p) => a + p.pct_toward, 0) / scored.length : null;
    return { total: picks.length, scored: scored.length,
             hit: scored.length ? Math.round(wins / scored.length * 100) : null,
             avg: avg != null ? Math.round(avg * 10) / 10 : null };
  }, [picks]);

  if (loading && !data) return <div className="card pj-card"><CardNote kind="loading">Loading your picks journal…</CardNote></div>;
  return (
    <div className="card pj-card">
      <div className="pj-head">
        <div className="pj-title" title="Every early-mover pick you logged from the Market Posture card, with how it has performed since.">Picks Journal <span className="pj-sub">score your early-mover picks</span></div>
        <div className="pj-summary">
          <b>{stats.total}</b> logged
          {stats.scored ? <> · hit rate <b className={stats.hit >= 50 ? "up" : "down"}>{stats.hit}%</b></> : null}
          {stats.avg != null ? <> · avg <b className={stats.avg >= 0 ? "up" : "down"}>{stats.avg > 0 ? "+" : ""}{stats.avg}%</b> toward thesis</> : null}
        </div>
      </div>
      {err && <CardNote kind="error" onRetry={load}>{err}</CardNote>}
      {!picks.length
        ? !err && <CardNote kind="empty">No picks logged yet. On the Market Posture card up top, hit the ＋ on an early mover to snapshot it here — price, time, the ticket and the full reasoning.</CardNote>
        : (
        <div className="pj-list">
          {picks.map(p => {
            const t = p.pct_toward;
            // A radar signal has a plan instead of a ticket, and said which
            // way in `side` alone until v5.51.
            const radar = p.kind === "radar", dir = p.dir || p.side || "?";
            return (
            <div key={p.id} className="pj-entry">
              <div className="pj-row1">
                <button className="pj-sym" onClick={() => onSwitchTicker && onSwitchTicker(p.symbol)} title={`Load ${p.symbol}`}>{p.symbol}</button>
                <span className="pj-when" title="When you logged it">{pjWhen(p.saved_at)}</span>
                <span className={`pj-tkt ${p.action === "buy" ? "buy" : "sell"}`}>
                  {radar ? `Radar ${dir} · stop $${pj2(p.stop)} · T1 $${pj2(p.t1)} · T2 $${pj2(p.t2)}` : p.ticket}</span>
                {t != null && <span className={`pj-move ${t >= 0 ? "up" : "down"}`} title="Move toward the pick's thesis since you logged it (long → up is good, short → down is good)">{t > 0 ? "+" : ""}{t}%</span>}
                <button className="pj-del" onClick={() => del(p.id)} title="Remove from journal" aria-label="Delete">✕</button>
              </div>
              <div className="pj-row2">
                logged @ <b>${pj2(p.price)}</b>{p.now_price != null && <> → now <b>${pj2(p.now_price)}</b></>}
                {" · "}{dir} · {radar ? `score ${p.score ?? "?"}`
                  : <>{p.swing_pct != null ? Math.round(p.swing_pct) : "?"}% into a {p.swing_med_pct != null ? Math.round(p.swing_med_pct) : "?"}% move</>}
                {p.edge != null && <> · edge {p.edge > 0 ? "+" : ""}{p.edge}</>}
                {p.posture ? <> · {p.posture}{p.score != null ? ` (${p.score})` : ""}</> : null}
                {p.regime ? ` · ${p.regime}` : ""}
              </div>
              {(p.why || p.note) && <div className="pj-why">{p.why || p.note}</div>}
            </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

// ── Open-reversal scanner ─────────────────────────────────────────────────
// Finds the CRDO pattern: opened, sold off >= dip% below the REGULAR-SESSION
// open, then reclaimed the open — the failed-breakdown / trapped-shorts
// reversal. Order is guaranteed by construction (price is above the open NOW,
// so the session low came first). Reversal time = first 1-minute close back
// above the open after the low (server-side).
const OREV_COLS = [
  { k: "symbol", label: "Symbol", str: true, title: "Ticker — click a row to load it on the chart" },
  { k: "tag", label: "Tag", str: true, title: "Your watchlist tag for this name (from the CSV import)" },
  { k: "open", label: "Open", title: "Official regular-session opening price" },
  { k: "low", label: "Low", title: "Lowest price printed after the open (the flush)" },
  { k: "drop_pct", label: "Drop", title: "Depth of the sell-off from the open to the low" },
  { k: "last", label: "Now", title: "Current price" },
  { k: "above_pct", label: "Above open", title: "How far ABOVE the open it has reclaimed — the strength of the reversal" },
  { k: "reversal_time", label: "Reversal", str: true, title: "Time (ET) of the first intraday close back above the open after the low (~ = 5-minute resolution)" },
  { k: "volume", label: "Volume", title: "Session volume — conviction behind the reversal" },
];

function OpenReversalCard({ apiFetch, onSwitchTicker }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [dip, setDip] = useState(2);
  const [sort, setSort] = useState({ k: "above_pct", dir: "desc" });
  useEffect(() => {
    let stop = false, t = null;
    const load = async () => {
      try {
        const d = await sharedJson(apiFetch, `/api/scan/open_reversal?dip=${dip}`, 45000);
        if (!stop) { setData(d); setLoading(false); }
      } catch (_) { if (!stop) setLoading(false); }
      if (!stop) t = setTimeout(load, document.hidden ? 180000 : 60000);
    };
    load();
    const onVis = () => { if (!document.hidden) load(); };
    document.addEventListener("visibilitychange", onVis);
    return () => { stop = true; if (t) clearTimeout(t); document.removeEventListener("visibilitychange", onVis); };
  }, [dip]);
  const rows = useMemo(() => {
    const arr = ((data && data.rows) || []).slice();
    const col = OREV_COLS.find(c => c.k === sort.k) || OREV_COLS[5];
    arr.sort((a, b) => {
      const av = a[sort.k], bv = b[sort.k];
      const r = col.str ? String(av || "").localeCompare(String(bv || ""))
                        : (av == null ? -1e18 : av) - (bv == null ? -1e18 : bv);
      return sort.dir === "desc" ? -r : r;
    });
    return arr;
  }, [data, sort]);
  return (
    <div className="card orev-card" style={{ marginBottom: "var(--row-gap)" }}>
      <div className="card-head">
        <div>
          <div className="kicker" title="Watchlist stocks that sold off below the regular-session open, then reclaimed it — the failed-breakdown reversal (like CRDO: opened $260, dipped to $250, ran to $277).">Watchlist · intraday reversal</div>
          <div className="card-title">Open reclaim — dip &amp; reverse</div>
        </div>
        <label className="orev-dip" title="Minimum sell-off below the open before the reclaim counts. Deeper dip = stronger trap, fewer hits.">
          min dip
          <select className="sb-select" value={dip} onChange={e => setDip(Number(e.target.value))}>
            {[1, 2, 3, 4, 5].map(v => <option key={v} value={v}>{v}%</option>)}
          </select>
        </label>
      </div>
      {loading && !data ? <CardNote kind="loading">Scanning for open reclaims…</CardNote>
      : !rows.length ? <CardNote kind="empty">No open-reclaim reversals right now — nothing on the watchlist has dipped {dip}% below its open and recovered it. Checks every minute during the session.</CardNote>
      : (
      <div className="scan-table-wrap">
        <table className="scan-table mtable">
          <thead>
            <tr>
              {OREV_COLS.map(c => (
                <th key={c.k} className={c.k === "symbol" || c.k === "tag" ? "" : "scan-th-num"}
                    style={{ cursor: "pointer" }} title={`${c.title} — click to sort`}
                    onClick={() => setSort(s => s.k === c.k
                      ? { k: c.k, dir: s.dir === "desc" ? "asc" : "desc" }
                      : { k: c.k, dir: c.str ? "asc" : "desc" })}>
                  {c.label}{sort.k === c.k ? (sort.dir === "desc" ? " ↓" : " ↑") : ""}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data && data.stage2_error && rows.every(r => !r.reversal_time) && (
              <tr><td colSpan={9} className="orev-warn" title={String(data.stage2_error)}>⚠ reversal times unavailable right now — {String(data.stage2_error).slice(0, 90)}</td></tr>
            )}
            {rows.map(r => (
              <tr key={r.symbol} className="scan-row" onClick={() => onSwitchTicker && onSwitchTicker(r.symbol)}
                  title={`${r.company || r.symbol} — opened $${r.open}, flushed to $${r.low} (${r.drop_pct}%), now $${r.last} (+${r.above_pct}% above the open)${r.reversal_time ? `, reclaimed at ${r.reversal_time} ET` : ""}. Click to load.`}>
                <td data-label="Symbol"><b>{r.symbol}</b></td>
                <td data-label="Tag" className="orev-tag" title={r.tag ? `Tag: ${r.tag}` : "No tag"}>{r.tag || "—"}</td>
                <td data-label="Open" className="scan-num">${r.open}</td>
                <td data-label="Low" className="scan-num down">${r.low}</td>
                <td data-label="Drop" className="scan-num down">{r.drop_pct}%</td>
                <td data-label="Now" className="scan-num">${r.last}</td>
                <td data-label="Above open" className="scan-num up"><b>+{r.above_pct}%</b></td>
                <td data-label="Reversal" className="scan-num">{r.reversal_time || "—"}</td>
                <td data-label="Volume" className="scan-num">{fmtVol(r.volume)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      )}
    </div>
  );
}

// ── Reversal alerts (site-wide toasts) ────────────────────────────────────
// Watches the open-reversal scanner from ANYWHERE in the app (mounted at the
// shell level, not inside the lazily-mounted Scanners tab) and pops a toast
// when a NEW symbol first reclaims its open. The first poll of the day
// baselines silently (no spam for everything already triggered before you
// opened the site); after that, each fresh reclaim gets one toast. Clicking a
// toast loads the ticker. Seen-set is day-keyed in localStorage.
function ReversalAlerts({ apiFetch, onSwitchTicker }) {
  const [toasts, setToasts] = useState([]);
  const baselined = useRef(false);
  useEffect(() => {
    let stop = false, t = null;
    const dayKey = () => "jerry_orev_seen_" + new Date().toISOString().slice(0, 10);
    const load = async () => {
      try {
        const d = await sharedJson(apiFetch, "/api/scan/open_reversal?dip=2", 45000);
        const rows = (d && d.rows) || [];
        if (!stop && rows.length) {
          let seen;
          try { seen = new Set(JSON.parse(localStorage.getItem(dayKey())) || []); } catch (_) { seen = new Set(); }
          const fresh = rows.filter(r => !seen.has(r.symbol));
          rows.forEach(r => seen.add(r.symbol));
          try { localStorage.setItem(dayKey(), JSON.stringify([...seen])); } catch (_) {}
          if (baselined.current && fresh.length) {
            setToasts(ts => [...ts, ...fresh.slice(0, 3).map(r => ({
              id: `${r.symbol}-${Date.now()}`, sym: r.symbol,
              msg: `reclaimed its open — dipped ${r.drop_pct}%, now +${r.above_pct}% above`,
            }))].slice(-3));
          }
          baselined.current = true;
        } else if (!stop) {
          baselined.current = true;
        }
      } catch (_) {}
      if (!stop) t = setTimeout(load, document.hidden ? 240000 : 90000);
    };
    load();
    return () => { stop = true; if (t) clearTimeout(t); };
  }, []);
  useEffect(() => {   // auto-dismiss oldest after 12s
    if (!toasts.length) return undefined;
    const id = setTimeout(() => setToasts(ts => ts.slice(1)), 12000);
    return () => clearTimeout(id);
  }, [toasts]);
  if (!toasts.length) return null;
  return (
    <div className="toast-stack" aria-live="polite">
      {toasts.map(t => (
        <button key={t.id} className="toast toast-rev"
                title={`${t.sym} triggered the open-reclaim reversal scanner. Click to load it on the chart.`}
                onClick={() => { setToasts(ts => ts.filter(x => x.id !== t.id)); onSwitchTicker && onSwitchTicker(t.sym); }}>
          <span className="toast-ico">⚡</span>
          <span className="toast-body"><b>{t.sym}</b> {t.msg}</span>
          <span className="toast-x" onClick={(e) => { e.stopPropagation(); setToasts(ts => ts.filter(x => x.id !== t.id)); }}>✕</span>
        </button>
      ))}
    </div>
  );
}

// ── Radar alerts (v3.20) — score-80 signals reach you anywhere in the app ──
// Mounted globally like ReversalAlerts. Polls the same /api/radar snapshot
// the Scanners card uses (sharedJson dedupes the request), remembers what it
// has already announced per day, and toasts new hot signals. Clicking a
// toast loads the symbol on the Trade tab in 1-Min chart mode.
function RadarAlerts({ apiFetch, onOpenIntraday }) {
  const [toasts, setToasts] = useState([]);
  const baselined = useRef(false);
  useEffect(() => {
    let stop = false, t = null;
    const dayKey = () => "jerry_radar_seen_" + new Date().toISOString().slice(0, 10);
    const load = async () => {
      try {
        const d = await sharedJson(apiFetch, "/api/radar", 20000);
        if (!stop && d && d.market_open) {
          const rows = [...(d.long || []), ...(d.short || [])].filter(r => r.score >= 80);
          let seen;
          try { seen = new Set(JSON.parse(localStorage.getItem(dayKey())) || []); } catch (_) { seen = new Set(); }
          const fresh = rows.filter(r => !seen.has(`${r.symbol}|${r.side}`));
          rows.forEach(r => seen.add(`${r.symbol}|${r.side}`));
          try { localStorage.setItem(dayKey(), JSON.stringify([...seen])); } catch (_) {}
          if (baselined.current && fresh.length) {
            setToasts(ts => [...ts, ...fresh.slice(0, 3).map(r => ({
              id: `${r.symbol}-${r.side}-${Date.now()}`, sym: r.symbol, side: r.side,
              score: r.score, msg: (r.reasons || [])[0] || "",
              rr: r.ticket && r.ticket.rr != null ? r.ticket.rr : null,
            }))].slice(-3));
          }
          baselined.current = true;
        } else if (!stop && d) {
          baselined.current = true;
        }
      } catch (_) {}
      if (!stop) t = setTimeout(load, document.hidden ? 240000 : 60000);
    };
    load();
    return () => { stop = true; if (t) clearTimeout(t); };
  }, []);
  useEffect(() => {
    if (!toasts.length) return undefined;
    const id = setTimeout(() => setToasts(ts => ts.slice(1)), 14000);
    return () => clearTimeout(id);
  }, [toasts]);
  if (!toasts.length) return null;
  return (
    <div className="toast-stack" aria-live="polite">
      {toasts.map(t => (
        <button key={t.id} className={`toast toast-radar ${t.side === "long" ? "toast-long" : "toast-short"}`}
                title={`Reversal Radar ${t.side} signal, score ${t.score}/100${t.rr != null ? `, ${t.rr}R to VWAP` : ""}. Click to open the 1-minute chart with VWAP and levels.`}
                onClick={() => { setToasts(ts => ts.filter(x => x.id !== t.id)); onOpenIntraday && onOpenIntraday(t.sym); }}>
          <span className="toast-ico">{t.side === "long" ? "▲" : "▼"}</span>
          <span className="toast-body"><b>{t.sym}</b> {t.side === "long" ? "LONG" : "SHORT"} {t.score} — {t.msg}{t.rr != null ? ` · ${t.rr}R` : ""}</span>
          <span className="toast-x" onClick={(e) => { e.stopPropagation(); setToasts(ts => ts.filter(x => x.id !== t.id)); }}>✕</span>
        </button>
      ))}
    </div>
  );
}

// ── Command palette (⌘K) ─────────────────────────────────────────────────
// One search box that reaches everything: tabs (with plain-English blurbs —
// doubles as first-time-user documentation), any watchlist symbol, any typed
// ticker, and quick actions. Desktop: centered dialog. Phone: bottom sheet
// (same component, CSS switches the presentation). Full keyboard support.
const TAB_BLURBS = {
  trade: "Strike cards, premium quotes and the covered-call / CSP workbench",
  discover: "Screeners and idea feeds across your watchlist",
  analyze: "Deep-dive analytics for the loaded symbol",
  patterns: "Swing decision — where price is in its move, odds & trade plan",
  news: "Headlines for the loaded symbol and your watchlist",
  flow: "Options-flow intelligence from Unusual Whales",
  scanners: "Open-reclaim reversals + market-wide unusual-flow scans",
  recovery: "Stocks recovering toward a prior high — measured levels, historically backtested odds",
  juice: "0-3 DTE premium-selling scanner — fattest same-week straddles, ranked by Juice Score with ready-made strangle/condor/spread structures",
  finviz: "Finviz rendered inside the dashboard (via the one-time helper extension) — follows the global ticker, real Elite login and account",
  tview: "TradingView Supercharts inside the dashboard (helper v2.0) — your real layouts, indicators and alerts, following the global ticker",
  whales: "Unusual Whales inside the dashboard — flow, sweeps, OI, IV and dark pool for the global ticker, with your real UW account",
  breadth: "Which sectors are making highs vs lows — rotation map",
  journal: "Your logged early-mover picks, scored against live prices",
  watchlist: "Every tracked stock with full metrics, EDGE and setups",
  streaks: "Consecutive up/down-day streaks vs each stock's history",
  calendar: "Earnings dates + macro events for the weeks ahead",
  manage: "Import/export the watchlist, tags and app settings",
};

function CommandPalette({ open, onClose, onSwitchTicker, onChangeTab, symbols, apiFetch }) {
  const [q, setQ] = useState("");
  const [sel, setSel] = useState(0);
  const inputRef = useRef(null);
  useEffect(() => {
    if (open) { setQ(""); setSel(0); setTimeout(() => inputRef.current && inputRef.current.focus(), 30); }
  }, [open]);
  useEffect(() => {           // lock page scroll behind the palette
    if (!open) return undefined;
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { document.body.style.overflow = prev; };
  }, [open]);

  const items = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const score = (text) => {
      const t = text.toLowerCase();
      if (!needle) return 1;
      if (t === needle) return 100;
      if (t.startsWith(needle)) return 80;
      if (t.split(/[\s·/-]+/).some(w => w.startsWith(needle))) return 60;
      if (t.includes(needle)) return 40;
      let i = 0;                                  // subsequence
      for (const ch of t) if (ch === needle[i]) i++;
      return i === needle.length ? 15 : 0;
    };
    const out = [];
    // Symbols — watchlist matches, plus the raw query as a loadable ticker.
    const seen = new Set();
    if (needle && /^[a-z.\-]{1,6}$/i.test(needle)) {
      out.push({ kind: "sym", label: needle.toUpperCase(), hint: "Load on the chart", s: 90 });
      seen.add(needle.toUpperCase());
    }
    (symbols || []).forEach(sym => {
      if (seen.has(sym)) return;
      const s = score(sym);
      if (s > 0 && needle) out.push({ kind: "sym", label: sym, hint: "Watchlist — load on the chart", s: s + 2 });
    });
    // Tabs — always browsable when the query is empty.
    (window.TABS || []).forEach(t => {
      const s = Math.max(score(t.label), score(TAB_BLURBS[t.id] || "") * 0.5);
      if (s > 0) out.push({ kind: "tab", id: t.id, label: t.label, hint: TAB_BLURBS[t.id] || "", s });
    });
    // Actions.
    [{ id: "finviz", label: "Open in Finviz", hint: "Embedded Finviz on the active ticker", tab: "finviz" },
     { id: "tview", label: "Open in TradingView", hint: "Embedded Supercharts on the active ticker", tab: "tview" },
     { id: "whales", label: "Open in Unusual Whales", hint: "Embedded UW flow/OI/IV on the active ticker", tab: "whales" },
     { id: "rescan", label: "Rescan watchlist now", hint: "Kick a fresh full-metrics scan" },
     { id: "journal", label: "Open Picks Journal", hint: "Score your logged early movers", tab: "journal" },
     { id: "breadth", label: "Open Market Breadth", hint: "Sector rotation map", tab: "breadth" }]
      .forEach(a => { const s = score(a.label); if (s > 0) out.push({ kind: "act", ...a, s }); });
    out.sort((a, b) => b.s - a.s);
    return out.slice(0, 12);
  }, [q, symbols]);

  useEffect(() => { setSel(0); }, [q]);
  if (!open) return null;
  const run = (it) => {
    if (!it) return;
    if (it.kind === "sym") onSwitchTicker && onSwitchTicker(it.label);
    else if (it.kind === "tab") onChangeTab && onChangeTab(it.id);
    else if (it.kind === "act") {
      if (it.tab) onChangeTab && onChangeTab(it.tab);
      else if (it.id === "rescan") apiFetch("/api/watchlist_table/scan?force=1").catch(() => {});
    }
    onClose();
  };
  const onKey = (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); setSel(s => Math.min(s + 1, items.length - 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setSel(s => Math.max(s - 1, 0)); }
    else if (e.key === "Enter") { e.preventDefault(); run(items[sel]); }
    else if (e.key === "Escape") { e.preventDefault(); onClose(); }
  };
  return (
    <div className="cp-backdrop" onClick={onClose}>
      <div className="cp-modal" role="dialog" aria-modal="true" aria-label="Command palette" onClick={e => e.stopPropagation()}>
        <div className="cp-inputrow">
          <span className="cp-glass" aria-hidden="true">⌕</span>
          <input ref={inputRef} className="cp-input" value={q} onChange={e => setQ(e.target.value)}
                 onKeyDown={onKey} placeholder="Type a ticker, tab or action…"
                 autoComplete="off" autoCorrect="off" autoCapitalize="characters" spellCheck="false" />
          <span className="cp-kbd">esc</span>
        </div>
        <div className="cp-list" role="listbox">
          {items.map((it, i) => (
            <button key={`${it.kind}-${it.label}-${i}`} role="option" aria-selected={i === sel}
                    className={`cp-item${i === sel ? " sel" : ""}`}
                    onMouseEnter={() => setSel(i)} onClick={() => run(it)}>
              <span className={`cp-tag cp-tag-${it.kind}`}>{it.kind === "sym" ? "TICKER" : it.kind === "tab" ? "TAB" : "ACTION"}</span>
              <span className="cp-label">{it.label}</span>
              <span className="cp-hint">{it.hint}</span>
            </button>
          ))}
          {!items.length && <div className="cp-empty">Nothing matches "{q}"</div>}
        </div>
        <div className="cp-foot">↑↓ navigate · enter select · <b>⌘K</b> or <b>/</b> opens this anywhere · <b>?</b> all shortcuts</div>
      </div>
    </div>
  );
}

// ── Keyboard-shortcuts sheet (?) ──────────────────────────────────────────
function ShortcutsSheet({ open, onClose }) {
  if (!open) return null;
  const rows = [
    ["⌘K  or  /", "Open the command palette (tickers, tabs, actions)"],
    ["A – Z", "Start typing a ticker"],
    ["[  and  ]", "Previous / next tab"],
    ["{  and  }", "Previous / next expiration"],
    ["1 – 9", "Select the strategy of that rank"],
    ["F", "Focus — shrink the top frame to one strip of numbers; press again to restore it"],
    ["?", "This shortcuts sheet"],
    ["esc", "Close any dialog"],
  ];
  return (
    <div className="cp-backdrop" onClick={onClose}>
      <div className="cp-modal cp-help" role="dialog" aria-modal="true" aria-label="Keyboard shortcuts" onClick={e => e.stopPropagation()}>
        <div className="cp-help-title">Keyboard shortcuts</div>
        {rows.map(([k, d]) => (
          <div key={k} className="cp-help-row"><span className="cp-kbd">{k}</span><span>{d}</span></div>
        ))}
      </div>
    </div>
  );
}

// ── Valuation vs history & peers ──────────────────────────────────────────
// "Is this multiple cheap?" answered two ways: against the stock's OWN 5-year
// average trailing P/E (annual EPS × that year's average price — no feed has
// forward-P/E history, so this is the honest computable version), and against
// same-industry watchlist peers on forward P/E.
function ValuationCard({ apiFetch, ticker }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let stop = false;
    setLoading(true); setData(null);
    sharedJson(apiFetch, `/api/valuation?symbol=${encodeURIComponent(ticker)}`, 30 * 60 * 1000)
      .then(d => { if (!stop) { setData(d); setLoading(false); } })
      .catch(() => { if (!stop) setLoading(false); });
    return () => { stop = true; };
  }, [ticker]);
  const x1 = (v) => v == null ? "—" : `${Number(v).toFixed(1)}×`;
  if (loading) return <div className="card val-card"><CardNote kind="loading">Computing valuation history…</CardNote></div>;
  if (!data || data.error) return null;
  const h = data.history || {}, p = data.peers || {}, c = data.current || {};
  const years = h.years || [];
  const maxPe = Math.max(1, ...years.map(y => y.pe), h.avg_pe || 0);
  // Below average/median = cheaper = GREEN (a discount is good for a buyer).
  const tone = (v) => v == null ? "" : v < 0 ? "up" : "down";
  const verdictTxt = { cheap: "Historically cheap", fair: "Fairly valued", rich: "Historically rich" }[data.verdict] || "";
  return (
    <div className="card val-card" style={{ marginBottom: "var(--row-gap)" }}>
      <div className="card-head">
        <div>
          <div className="kicker" title="Compares today's earnings multiple against this stock's OWN 5-year average (annual EPS × each year's average price) and against same-industry watchlist peers — the classic 'MSFT at 22.9× fwd, below its 5-year average' read.">Valuation · {ticker}</div>
          <div className="card-title">Multiple vs history &amp; peers</div>
        </div>
        {data.verdict && (
          <span className={`val-verdict val-${data.verdict}`}
                title={`${verdictTxt}: ${h.vs_avg_pct != null ? `trading ${Math.abs(h.vs_avg_pct)}% ${h.vs_avg_pct < 0 ? "BELOW" : "above"} its own 5-year average multiple` : "based on the peer comparison"}${p.vs_median_pct != null ? ` and ${Math.abs(p.vs_median_pct)}% ${p.vs_median_pct < 0 ? "below" : "above"} the ${p.basis} median` : ""}.`}>
            {verdictTxt}
          </span>
        )}
      </div>
      <div className="val-now">
        <div title="Forward P/E — today's price over NEXT year's expected earnings. The multiple analysts quote.">
          <span>Fwd P/E</span><b>{x1(c.forward_pe)}</b>
        </div>
        <div title="Trailing P/E — today's price over the LAST 12 months' earnings. This is what the 5-year history below compares against (apples to apples).">
          <span>Trailing P/E</span><b>{x1(c.pe)}</b>
        </div>
        {h.avg_pe != null && (
          <div title="Average of the annual trailing P/E over the last five fiscal years.">
            <span>5-yr avg</span><b>{x1(h.avg_pe)}</b>
          </div>
        )}
      </div>
      {years.length >= 2 ? (
        <div className="val-hist" title="Trailing P/E by fiscal year (bar height = multiple). The dashed line is the 5-year average — where today's bar sits vs that line is the whole story.">
          <div className="val-bars">
            {years.map(y => (
              <div key={y.year} className="val-baru" title={`FY${y.year}: ${y.pe}× (EPS $${y.eps})`}>
                <div className="val-bar" style={{ height: `${Math.max(8, y.pe / maxPe * 100)}%` }} />
                <span className="val-yr">{String(y.year).slice(2)}</span>
              </div>
            ))}
            {c.pe != null && (
              <div className="val-baru val-baru-now" title={`Now: ${c.pe}× trailing`}>
                <div className="val-bar now" style={{ height: `${Math.max(8, Math.min(c.pe, maxPe) / maxPe * 100)}%` }} />
                <span className="val-yr">now</span>
              </div>
            )}
            {h.avg_pe != null && <div className="val-avgline" style={{ bottom: `${h.avg_pe / maxPe * 100}%` }} />}
          </div>
          {h.vs_avg_pct != null && (
            <div className="val-read" title="Percent above/below the stock's own 5-year average trailing multiple. Negative = cheaper than its own history.">
              vs its 5-yr average: <b className={tone(h.vs_avg_pct)}>{h.vs_avg_pct > 0 ? "+" : ""}{h.vs_avg_pct}%</b>
            </div>
          )}
        </div>
      ) : (
        <div className="val-empty">No positive-EPS fiscal years found — the history comparison needs a profitable track record (pre-profit names can't have a meaningful P/E).</div>
      )}
      {p.median != null && (
        <div className="val-peers" title={`Forward P/E across the ${p.count} ${p.basis} names on your watchlist. Percentile = share of peers cheaper than ${ticker}.`}>
          vs <b>{p.basis}</b> peers ({p.count}): median <b>{x1(p.median)}</b>
          {p.vs_median_pct != null && <> · <b className={tone(p.vs_median_pct)}>{p.vs_median_pct > 0 ? "+" : ""}{p.vs_median_pct}%</b></>}
          {p.percentile != null && <span className="val-pct"> · cheaper than {100 - p.percentile}% of peers</span>}
        </div>
      )}
    </div>
  );
}

// ── Priced for Perfection (v3.67) ──────────────────────────────────────────
// Pre-earnings module answering ONE question: how much future success is
// already in the price, and can the stock fall even on strong results?
// Everything renders from /api/perfection — a versioned, transparent model
// (weights shipped in the payload, contributions reconcile to the composite,
// missing data renormalizes and lowers confidence, nothing fabricated).
const PF_BAND_CLASS = { Low: "low", Moderate: "mod", Elevated: "elev", High: "high", Extreme: "extreme" };
const pfFmt = (v, d = 1, suf = "") => (v == null ? "—" : `${Number(v).toFixed(d)}${suf}`);
const pfSign = (v, d = 1, suf = "%") => (v == null ? "—" : `${v > 0 ? "+" : ""}${Number(v).toFixed(d)}${suf}`);
const pfBig = (v) => {
  if (v == null) return "—";
  const a = Math.abs(v);
  return a >= 1e12 ? `$${(v / 1e12).toFixed(2)}T` : a >= 1e9 ? `$${(v / 1e9).toFixed(1)}B`
    : a >= 1e6 ? `$${(v / 1e6).toFixed(0)}M` : `$${Math.round(v).toLocaleString()}`;
};

function PfScoreBar({ score }) {
  if (score == null) return null;
  return (
    <div className="pf-bar" aria-hidden="true">
      <i style={{ width: `${Math.max(2, Math.min(100, score))}%` }} />
    </div>
  );
}

function PfKv({ items }) {
  const rows = (items || []).filter(([, v]) => v !== null && v !== undefined && v !== "—");
  if (!rows.length) return null;
  return (
    <div className="pf-kv">
      {rows.map(([k, v, tip]) => (
        <div key={k} title={tip || undefined}><span>{k}</span><b>{v}</b></div>
      ))}
    </div>
  );
}

// Whisper/expectation sources (v3.68): every provider's own value, clearly
// labeled by KIND (provider whisper vs community estimate vs published
// consensus vs what you entered), each provider's live status, quick-open
// links, and the source-attributed manual entry form. Nothing here is ever
// synthesized — a provider with no number shows why it has none.
const PF_KIND_LABEL = {
  provider_whisper: "PROVIDER WHISPER",
  community_estimate: "COMMUNITY EST",
  consensus_only: "CONSENSUS ONLY",
  user_supplied: "YOU ENTERED",
};
const PF_STATUS_TEXT = {
  ok: "read OK",
  no_data: "no data published yet",
  no_public_data: "no public data (registration required)",
  blocked: "blocked by anti-bot challenge — not evaded by design",
  unreachable: "unreachable from this deploy",
  layout_changed: "page/API shape changed — extraction disabled rather than guessing",
  error: "adapter error",
};

function PfWhisperSources({ panel, symbol, apiFetch, reload }) {
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState({ source: "", eps: "", revenue: "", url: "", note: "" });
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState(null);
  if (!panel) return null;
  const links = panel.quick_links || {};
  const statuses = panel.statuses || {};
  const sources = panel.sources || [];

  const submit = async (e) => {
    e.preventDefault();
    if (!form.source.trim() || (!form.eps && !form.revenue)) {
      setMsg("Source attribution and at least one value are required."); return;
    }
    setBusy(true); setMsg(null);
    try {
      const r = await apiFetch("/api/whisper/manual", {
        method: "POST",
        body: JSON.stringify({
          symbol, source: form.source, eps: form.eps || null,
          revenue: form.revenue || null, url: form.url || null, note: form.note || null,
        }),
      });
      const j = await r.json();
      if (j.error) { setMsg(j.error); }
      else {
        setMsg("Saved — attributed to you and tied to this earnings event.");
        setForm({ source: "", eps: "", revenue: "", url: "", note: "" });
        if (reload) reload();
      }
    } catch (err) { setMsg(String(err)); }
    setBusy(false);
  };

  return (
    <div className="pf-wsrc">
      <div className="pf-wh-head">Expectation sources</div>
      {sources.length > 0 && (
        <div className="pf-wsrc-wrap"><table className="pf-wsrc-table">
          <thead><tr>
            <th title="Which provider this row came from. The name links to the exact page the value was read from.">Source</th>
            <th title="What KIND of number this is. PROVIDER WHISPER = the provider's own published whisper. COMMUNITY EST = an aggregated individual-investor expectation. CONSENSUS ONLY = published sell-side consensus, no whisper. YOU ENTERED = a value you typed in, with your attribution.">Type</th>
            <th title="The whisper EPS this source publishes — the unofficial bar the market actually trades against. Blank means this source publishes no whisper for this event; nothing is ever inferred to fill it.">Whisper EPS</th>
            <th title="The published sell-side consensus EPS as THIS source reports it. It can differ from the app's own consensus if the vintage or quarter differs — when it does, a conflict warning appears and the gap math switches to same-source pairs.">Consensus EPS</th>
            <th title="Consensus revenue for the quarter as this source reports it.">Consensus rev</th>
            <th title="The earnings date and session this source has on file. ✓ means the source marks the date as confirmed by the company rather than estimated.">Earnings</th>
            <th title="When this value was collected from the source (UTC). Fresh provider values within 7 days score high confidence; older ones are downgraded.">As of</th>
          </tr></thead>
          <tbody>
            {sources.map((s, i) => (
              <tr key={i}>
                <td className="pf-wsrc-name">
                  {s.source_url
                    ? <a href={s.source_url} target="_blank" rel="noopener noreferrer">{s.source_name}</a>
                    : s.source_name}
                  {s.validation_note && <div className="pf-wsrc-note" title="Value rejected by validation — not shown as data.">{s.validation_note}</div>}
                  {s.note && <div className="pf-wsrc-note">{s.note}</div>}
                </td>
                <td><span className={`pf-kind pf-kind-${s.kind}`}>{PF_KIND_LABEL[s.kind] || s.kind}</span></td>
                <td className="num">{s.whisper_eps != null ? `$${s.whisper_eps}` : <span className="muted">—</span>}</td>
                <td className="num">{s.consensus_eps != null ? `$${s.consensus_eps}` : <span className="muted">—</span>}</td>
                <td className="num">{s.consensus_revenue != null ? pfBig(s.consensus_revenue) : <span className="muted">—</span>}</td>
                <td className="num">{s.earnings_date || "—"}{s.session && s.session !== "unknown" ? ` ${s.session}` : ""}{s.confirmed ? " ✓" : ""}</td>
                <td className="num">{String(s.asof || "").replace("T", " ").slice(0, 16)}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      )}
      <div className="pf-wstatus">
        {Object.keys(statuses).map(k2 => {
          const st = statuses[k2] || {};
          const good = st.status === "ok";
          return (
            <span key={k2} className={`pf-wstat ${good ? "ok" : "off"}`}
                  title={`${k2}: ${PF_STATUS_TEXT[st.status] || st.status}${st.error ? ` — ${st.error}` : ""}`}>
              {k2} <b>{st.status}</b>
            </span>
          );
        })}
      </div>
      {(panel.conflicts || []).length > 0 && (
        <div className="pf-wconflict" title="Providers disagree on the published consensus — usually a different vintage or quarter. The headline gap switches to same-provider pairs so numbers are never mixed across sources.">
          {panel.conflicts.map((c2, i) => <div key={i}>⚠ {c2}</div>)}
          {panel.gap_basis && <div className="pf-wsrc-note">Gap basis: {panel.gap_basis}</div>}
        </div>
      )}
      <div className="pf-wlinks">
        <span>Open source:</span>
        {Object.keys(links).map(k2 => (
          <a key={k2} href={links[k2]} target="_blank" rel="noopener noreferrer" className="pf-wlink">{k2}</a>
        ))}
      </div>
      <button type="button" className="pf-why" onClick={() => setOpen(o => !o)} aria-expanded={open}>
        {open ? "▾" : "▸"} Add a whisper you read yourself (source required)
      </button>
      {open && (
        <form className="pf-wform" onSubmit={submit}>
          <label>Source<input required value={form.source} placeholder="e.g. Earnings Whispers"
            onChange={e => setForm(f => ({ ...f, source: e.target.value }))} /></label>
          <label>Whisper EPS<input type="number" step="0.01" value={form.eps} placeholder="1.61"
            onChange={e => setForm(f => ({ ...f, eps: e.target.value }))} /></label>
          <label>Whisper revenue<input type="number" step="1000000" value={form.revenue} placeholder="13400000000"
            onChange={e => setForm(f => ({ ...f, revenue: e.target.value }))} /></label>
          <label className="pf-wform-wide">Source URL<input type="url" value={form.url} placeholder="https://…"
            onChange={e => setForm(f => ({ ...f, url: e.target.value }))} /></label>
          <label className="pf-wform-wide">Note<input value={form.note} placeholder="optional context"
            onChange={e => setForm(f => ({ ...f, note: e.target.value }))} /></label>
          <button type="submit" disabled={busy} className="pf-asm-apply">{busy ? "Saving…" : "Save entry"}</button>
          {msg && <span className="pf-wmsg">{msg}</span>}
          <div className="pf-wsrc-note pf-wform-wide">
            Stored with your attribution and this earnings date. A URL raises its confidence from low to medium;
            it never counts as a provider whisper.
          </div>
        </form>
      )}
    </div>
  );
}

function PfComponentDetail({ k, c, d, asm, setAsm, applyAsm, apiFetch, reload }) {
  const cur = c.current || {}, bm = c.benchmarks || {}, det = c.detail || {};
  return (
    <div className="pf-detail">
      {k === "execution_hurdle" && (
        <React.Fragment>
          <PfKv items={[
            ["Market cap", pfBig(cur.market_cap)], ["Enterprise value", pfBig(cur.enterprise_value)],
            ["Revenue (TTM)", pfBig(cur.revenue_ttm)],
            ["Implied revenue CAGR", `${cur.implied_edge || ""}${pfFmt(cur.implied_rev_cagr_pct, 1, "%")}`,
             "Revenue growth the current EV requires under the assumptions below (reverse DCF, bisection-solved)."],
            ["Consensus growth (FY0/FY1 blend)", pfFmt(cur.consensus_rev_growth_pct, 1, "%")],
            ["Delivered 3y CAGR", pfFmt(cur.revenue_cagr_3y_pct, 1, "%")],
            ["Gap vs consensus", pfSign(bm.gap_vs_consensus_pp, 1, "pp"),
             "Positive = the price demands MORE than analysts model."],
            ["Gap vs history", pfSign(bm.gap_vs_history_pp, 1, "pp")],
            ["Required FCF margin", `${cur.required_edge || ""}${pfFmt(cur.required_fcf_margin_pct, 1, "%")}`],
            ["FCF margin now / best-3y", `${pfFmt(cur.fcf_margin_ttm_pct, 1, "%")} / ${pfFmt(cur.fcf_margin_best_pct, 1, "%")}`],
          ]} />
          <div className="pf-asm">
            <span className="pf-asm-title" title="The reverse-DCF assumptions. Change them and re-solve — the score updates from the server, nothing is hidden in the UI.">Assumptions</span>
            <label>Horizon <input type="number" min="3" max="7" value={asm.horizon ?? (det.assumptions && det.assumptions.horizon_years) ?? 5}
              onChange={e => setAsm(s => ({ ...s, horizon: e.target.value }))} />y</label>
            <label>Discount <input type="number" step="0.5" min="6" max="18"
              value={asm.discount ?? ((det.assumptions && det.assumptions.discount_rate) != null ? (det.assumptions.discount_rate * 100) : 10)}
              onChange={e => setAsm(s => ({ ...s, discount: e.target.value }))} />%</label>
            <label>Terminal <input type="number" step="0.25" min="0" max="4"
              value={asm.terminal ?? ((det.assumptions && det.assumptions.terminal_growth) != null ? (det.assumptions.terminal_growth * 100) : 2.5)}
              onChange={e => setAsm(s => ({ ...s, terminal: e.target.value }))} />%</label>
            <label>End FCF margin <input type="number" step="1" min="0" max="60"
              value={asm.margin ?? ((det.assumptions && det.assumptions.fcf_margin_target) != null ? Math.round(det.assumptions.fcf_margin_target * 100) : "")}
              onChange={e => setAsm(s => ({ ...s, margin: e.target.value }))} />%</label>
            <button type="button" className="pf-asm-apply" onClick={applyAsm}>Re-solve</button>
            <button type="button" className="pf-asm-reset" onClick={() => { setAsm({}); applyAsm(true); }}>Reset</button>
          </div>
          {det.sensitivity_implied_cagr_pct && (
            <div className="pf-sens" title="Implied CAGR under shifted assumptions — how sensitive the hurdle is.">
              Sensitivity: dr −1% → <b>{pfFmt(det.sensitivity_implied_cagr_pct["dr-1"], 1, "%")}</b> ·
              dr +1% → <b>{pfFmt(det.sensitivity_implied_cagr_pct["dr+1"], 1, "%")}</b> ·
              tg −0.5% → <b>{pfFmt(det.sensitivity_implied_cagr_pct["tg-05"], 1, "%")}</b> ·
              tg +0.5% → <b>{pfFmt(det.sensitivity_implied_cagr_pct["tg+05"], 1, "%")}</b>
            </div>
          )}
          {(det.checklist || []).length > 0 && (
            <div className="pf-check">
              <div className="pf-check-title">What must go right</div>
              {det.checklist.map((t, i) => <div key={i} className="pf-check-item">☐ {t}</div>)}
            </div>
          )}
        </React.Fragment>
      )}
      {k === "valuation_stretch" && (
        <PfKv items={[
          ["Forward P/E", pfFmt(cur.forward_pe, 1, "×")], ["EV/Revenue", pfFmt(cur.ev_to_revenue, 1, "×")],
          ["EV/EBITDA", pfFmt(cur.ev_to_ebitda, 1, "×")], ["PEG", pfFmt(cur.peg, 2)],
          ["Price/FCF", pfFmt(cur.price_to_fcf, 1, "×")], ["FCF yield", pfFmt(cur.fcf_yield_pct, 2, "%")],
          [`EV/S percentile (own ${bm.evs_hist_years || 3}y, trailing)`, pfFmt(bm.evs_hist_pctile, 0),
           "Needs a year of daily multiples from SEC filings; a foreign filer without them shows none."],
          [`P/E percentile (own ${bm.evs_hist_years || 3}y, trailing)`, pfFmt(bm.pe_hist_pctile, 0)],
          ["vs peers (fwd P/E pctile)", bm.peer_fwd_pe_pctile != null ? `${Math.round(bm.peer_fwd_pe_pctile)} (median ${pfFmt(bm.peer_median_fwd_pe, 1, "×")})` : null],
          ["Multiple expansion 30/90/180d", bm.evs_expansion_pct ?
            `${pfSign(bm.evs_expansion_pct.d30, 0)} / ${pfSign(bm.evs_expansion_pct.d90, 0)} / ${pfSign(bm.evs_expansion_pct.d180, 0)}` : null],
        ]} />
      )}
      {k === "expectations_gap" && (
        <React.Fragment>
          <PfKv items={[
            ["Consensus EPS (this qtr)", cur.consensus_eps != null ? `$${Number(cur.consensus_eps).toFixed(2)} (${cur.consensus_eps_analysts || "?"} analysts)` : null],
            ["Consensus revenue", pfBig(cur.consensus_revenue)],
            ["EPS revisions 7/30/90d", cur.eps_rev_pct ? `${pfSign(cur.eps_rev_pct.d7)} / ${pfSign(cur.eps_rev_pct.d30)} / ${pfSign(cur.eps_rev_pct.d90)}` : null],
            ["Up / down revisions (30d)", cur.revisions_up_30d != null ? `${cur.revisions_up_30d} / ${cur.revisions_down_30d}` : null],
            ["Estimate dispersion", pfFmt(cur.eps_dispersion_pct, 1, "%"),
             "(high − low) / |avg|. TIGHT dispersion = a crowded single-point consensus."],
            ["Required acceleration", pfSign(cur.required_accel_pp, 1, "pp"),
             "Consensus quarter growth minus the growth actually delivered last quarter."],
          ]} />
          <div className="pf-whisper">
            <div className="pf-wh-head">Whisper</div>
            {bm.whisper && bm.whisper.available ? (
              <PfKv items={[
                ["Median whisper EPS", bm.whisper.median_eps != null ? `$${bm.whisper.median_eps}` : null],
                ["Range", bm.whisper.range ? `$${bm.whisper.range[0]} – $${bm.whisper.range[1]}` : null],
                ["Gap vs consensus", pfSign(bm.whisper.eps_gap_pct)],
                ["Sources", (bm.whisper.sources || []).join(", ") || null],
                ["Confidence", bm.whisper.confidence], ["As of", bm.whisper.asof],
              ]} />
            ) : (
              <div className="pf-wh-none">{(bm.whisper && bm.whisper.note) || "No reliable whisper estimate available."}</div>
            )}
            {bm.market_implied_hurdle && (
              <div className="pf-mih" title="Derived from the reverse valuation — a requirement embedded in the price. Deliberately NOT called a whisper.">
                <b>{bm.market_implied_hurdle.label}</b>
                <div>{bm.market_implied_hurdle.read}</div>
              </div>
            )}
            {bm.guidance && !bm.guidance.available && (
              <div className="pf-wh-none muted-line">{bm.guidance.note}</div>
            )}
            <PfWhisperSources panel={d.whisper_panel} symbol={(d.header || {}).symbol}
                              apiFetch={apiFetch} reload={reload} />
          </div>
        </React.Fragment>
      )}
      {k === "reaction_asymmetry" && (
        <React.Fragment>
          <PfKv items={[
            ["Events analyzed", cur.events_analyzed], ["Beats / misses", `${cur.beats} / ${cur.misses}`],
            ["Beat-and-fade", cur.beat_fade_count != null ? `${cur.beat_fade_count} (${pfFmt(cur.beat_fade_freq_pct, 0, "%")} of beats)` : null],
            ["Avg reaction after a beat", pfSign(cur.avg_reaction_after_beat_pct)],
            ["Avg reaction after a miss", pfSign(cur.avg_reaction_after_miss_pct)],
            ["Beat-reaction trend", pfSign(cur.beat_reaction_trend_pp, 1, "pp"), "Newer beats vs older beats — negative = good news paying less."],
            ["Moves beyond recorded implied", cur.moves_exceeding_implied],
          ]} />
          {(det.events || []).length > 0 && (
            <div className="pf-events-wrap"><table className="pf-events">
              <thead><tr>
                <th title="The date the company reported this quarter's results.">Date</th>
                <th title="When the report landed: BMO = before market open (the reaction is that same trading day), AMC = after market close (the reaction is the NEXT trading day). This determines which day's move is measured.">Session</th>
                <th title="Published consensus EPS going into the report → the EPS the company actually reported.">EPS est → act</th>
                <th title="Percent by which reported EPS beat (+) or missed (−) published consensus. Positive does NOT guarantee a positive stock reaction — that is exactly what this table shows.">Surprise</th>
                <th title="ONE-DAY stock reaction: the percent price change from the last close BEFORE the announcement to the close of the first session that could trade on it. Negative after a beat = the market wanted more (a beat-and-fade).">1d</th>
                <th title="FIVE-DAY stock reaction: percent change from that same pre-announcement close through five trading days later. Shows whether the initial move stuck, faded or reversed.">5d</th>
                <th title="The 1-day reaction MINUS SPY's move over the same day — the company-specific part of the move with the whole market's move stripped out. +2% here means it outperformed the index by 2 points that day.">vs SPY</th>
              </tr></thead>
              <tbody>
                {det.events.slice(0, 10).map((e, i) => (
                  <tr key={i} className={e.beat_consensus === false ? "pf-ev-miss" : (e.reaction_1d_pct != null && e.reaction_1d_pct <= 0 ? "pf-ev-fade" : "")}>
                    <td>{e.date}</td><td>{e.session}</td>
                    <td className="num">{e.eps_estimate != null ? Number(e.eps_estimate).toFixed(2) : "—"} → {e.eps_actual != null ? Number(e.eps_actual).toFixed(2) : "—"}</td>
                    <td className={`num ${e.surprise_pct > 0 ? "cu" : "cd"}`}>{pfSign(e.surprise_pct)}</td>
                    <td className={`num ${e.reaction_1d_pct > 0 ? "cu" : "cd"}`}>{pfSign(e.reaction_1d_pct)}</td>
                    <td className={`num ${e.reaction_5d_pct > 0 ? "cu" : "cd"}`}>{pfSign(e.reaction_5d_pct)}</td>
                    <td className="num">{pfSign(e.rel_spy_1d_pct)}</td>
                  </tr>
                ))}
              </tbody>
            </table></div>
          )}
          {bm.classification_note && <div className="pf-note">{bm.classification_note}</div>}
        </React.Fragment>
      )}
      {k === "momentum_stretch" && (
        <PfKv items={[
          ["Returns 5/20/60/120d", cur.returns_pct ? `${pfSign(cur.returns_pct.d5)} / ${pfSign(cur.returns_pct.d20)} / ${pfSign(cur.returns_pct.d60)} / ${pfSign(cur.returns_pct.d120)}` : null],
          ["vs sector (20/60d)", cur.vs_sector_pct ? `${pfSign(cur.vs_sector_pct.d20)} / ${pfSign(cur.vs_sector_pct.d60)}` : null],
          ["vs market (20/60d)", cur.vs_market_pct ? `${pfSign(cur.vs_market_pct.d20)} / ${pfSign(cur.vs_market_pct.d60)}` : null],
          ["Distance from MA20/50/200", cur.ma_distance_pct ? `${pfSign(cur.ma_distance_pct.ma20)} / ${pfSign(cur.ma_distance_pct.ma50)} / ${pfSign(cur.ma_distance_pct.ma200)}` : null],
          ["From 52-wk high", pfSign(cur.from_52wk_high_pct)],
          ["20d pre-earnings run-up", pfSign(cur.runup_20d_pct)],
          ["Drift since last report", pfSign(cur.drift_since_last_er_pct)],
          ["Rel-60d percentile (own 3y)", pfFmt(bm.rel60_hist_pctile, 0)],
          ["MA50-distance percentile", pfFmt(bm.ma50_dist_hist_pctile, 0)],
          ["Volume vs 120d", cur.rvol20 != null ? `${cur.rvol20}×` : null],
          ["3%+ gaps (60d)", cur.gap_days_60d],
        ]} />
      )}
      {k === "crowding" && (
        <PfKv items={[
          ["Mean price target", cur.target_mean != null ? `$${Number(cur.target_mean).toFixed(0)} (${pfSign(cur.pt_upside_pct, 1)} upside)` : null],
          ["Buy ratings", cur.buy_ratio_pct != null ? `${Math.round(cur.buy_ratio_pct)}% of ${cur.analyst_count || "?"}` : null],
          ["Rating actions net (30d)", pfSign(cur.pt_changes_net_30d, 0, "")],
          ["Short interest", cur.short_pct_float != null ? `${cur.short_pct_float}% float · ${pfFmt(cur.days_to_cover, 1)}d to cover` : null],
          ["Call/put OI · volume", cur.call_put_oi_ratio != null || cur.call_put_vol_ratio != null ?
            `${pfFmt(cur.call_put_oi_ratio, 2, "×")} · ${pfFmt(cur.call_put_vol_ratio, 2, "×")}` : null],
          ["25Δ skew", cur.call_put_skew_vol_pts != null ? `${pfSign(cur.call_put_skew_vol_pts, 1)} vol pts` : null],
          ["Institutional", pfFmt(cur.institutional_pct, 0, "%")],
        ]} />
      )}
      {k === "conversion_risk" && (
        <PfKv items={[
          ["Gross-margin trend", pfSign(cur.gross_margin_slope_pp_q, 2, "pp/q")],
          ["Op-margin trend", pfSign(cur.op_margin_slope_pp_q, 2, "pp/q")],
          ["FCF margin (TTM)", pfFmt(cur.fcf_margin_ttm_pct, 1, "%")],
          ["OCF / net income", pfFmt(cur.ocf_conversion, 2, "×")],
          ["SBC % of OCF", pfFmt(cur.sbc_pct_ocf, 0, "%")],
          ["CapEx % of revenue", pfFmt(cur.capex_pct_revenue, 1, "%")],
          ["Revenue vs FCF growth", pfSign(cur.rev_vs_fcf_growth_gap, 0, "pp")],
          ["Revenue vs EPS growth", pfSign(cur.rev_vs_eps_growth_gap, 0, "pp")],
          ["Inventory vs revenue growth", pfSign(cur.inventory_vs_rev_growth_gap, 0, "pp")],
        ]} />
      )}
      {(c.signals_up || []).length > 0 && (
        <div className="pf-signals">{c.signals_up.map((s, i) => <span key={i} className="pf-sig up" title="Risk-increasing signal">▲ {s}</span>)}</div>
      )}
      {(c.signals_down || []).length > 0 && (
        <div className="pf-signals">{c.signals_down.map((s, i) => <span key={i} className="pf-sig down" title="Risk-reducing signal">▼ {s}</span>)}</div>
      )}
      <div className="pf-explain">{c.explain}</div>
      <div className="pf-sources">
        {(c.sources || []).map((s, i) => (
          <span key={i}>{s.source}{s.stmt_asof ? ` (filing ${s.stmt_asof})` : ""}{s.asof ? ` · as of ${String(s.asof).replace("T", " ").slice(0, 16)}` : ""}</span>
        ))}
      </div>
    </div>
  );
}

function PerfectionCard({ apiFetch, ticker }) {
  const [d, setD] = useState(null);
  const [err, setErr] = useState(null);
  const [loading, setLoading] = useState(true);
  const [why, setWhy] = useState(false);
  const [openComp, setOpenComp] = useState(null);
  const [showLimits, setShowLimits] = useState(false);
  const [asm, setAsm] = useState({});

  const url = (withAsm, bust) => {
    let u = `/api/perfection?symbol=${encodeURIComponent(ticker)}`;
    if (withAsm) {
      if (asm.horizon) u += `&horizon=${asm.horizon}`;
      if (asm.discount) u += `&discount=${Number(asm.discount) / 100}`;
      if (asm.terminal) u += `&terminal=${Number(asm.terminal) / 100}`;
      if (asm.margin) u += `&margin_target=${Number(asm.margin) / 100}`;
    }
    // A fresh key after a manual whisper entry — otherwise the shared 10-min
    // cache would hand back the pre-entry payload.
    if (bust) u += `&_r=${bust}`;
    return u;
  };
  const still = useStillOn(ticker);
  const load = (withAsm, bust) => {
    setLoading(true); setErr(null);
    sharedJson(apiFetch, url(withAsm, bust), 10 * 60 * 1000)
      .then(x => { if (still()) { setD(x); setLoading(false); } })
      .catch(e => { if (still()) { setErr(String(e)); setLoading(false); } });
  };
  useEffect(() => { setD(null); setAsm({}); setOpenComp(null); setWhy(false); load(false); }, [ticker]);
  const applyAsm = (reset) => load(!reset);

  if (loading && !d) return (
    <div className="card pf-card"><CardNote kind="loading">Scoring how much perfection is priced into {ticker}… (reverse DCF + history percentiles + reaction history; first load takes a few seconds)</CardNote></div>
  );
  if (err && !d) return <div className="card pf-card"><CardNote kind="error">Priced-for-Perfection unavailable: {err}</CardNote></div>;
  if (!d || d.error) return (
    <div className="card pf-card"><CardNote kind="empty">Priced-for-Perfection unavailable{d && d.error ? `: ${d.error}` : ""}.</CardNote></div>
  );

  const h = d.header || {};
  const comps = d.components || {};
  const order = ["execution_hurdle", "valuation_stretch", "expectations_gap", "reaction_asymmetry", "momentum_stretch", "crowding", "conversion_risk"];
  const band = PF_BAND_CLASS[d.classification] || "none";
  const op = d.options_panel || {};
  const warn = d.warning || {};
  const ex = d.explanations || {};
  const countdown = h.days_to_earnings == null ? null
    : h.days_to_earnings === 0 ? "TODAY" : `in ${h.days_to_earnings}d`;

  return (
    <div className="card pf-card" style={{ marginBottom: "var(--row-gap)" }}>
      <div className="card-head">
        <div>
          <div className="kicker">Pre-earnings · how much perfection is already priced in</div>
          <div className="card-title">Priced for Perfection · {h.symbol}{h.company ? ` — ${h.company}` : ""}</div>
        </div>
        <div className={`pf-score pf-${band}`}
             title={`Perfection Risk Score ${d.score != null ? d.score : "—"}/100 (${d.classification || "not shown"}). Model v${d.model && d.model.version}: weighted average of the component scores below — weights ship in the payload and contributions reconcile to this number${d.reconciled === false ? " (RECONCILIATION FAILED — treat with suspicion)" : ""}.`}>
          <b>{d.score != null ? Math.round(d.score) : "—"}</b>
          <span>{d.classification || (d.confidence === "Insufficient" ? "insufficient data" : "—")}</span>
        </div>
      </div>

      <div className="pf-meta">
        {h.next_earnings ? (
          <span title={`Next earnings ${h.next_earnings} (${h.session === "AMC" ? "after market close" : h.session === "BMO" ? "before market open" : "session unknown"})`}>
            Earnings <b>{h.next_earnings}</b> <span className={`pf-sess ${h.session}`}>{h.session}</span> {countdown && <b className="pf-count">{countdown}</b>}
          </span>
        ) : <span className="muted">No upcoming earnings date found</span>}
        {h.price != null && <span>Price <b>${h.price}</b></span>}
        <span title="Weighted share of the model that had real data behind it, minus freshness penalties.">
          Confidence <b className={`pf-conf pf-conf-${(d.confidence || "").toLowerCase()}`}>{d.confidence}</b> ({Math.round(d.coverage_pct || 0)}% coverage)
        </span>
        <span title="Composite blended 70/30 with the reaction-asymmetry score — how dangerous an UNHEDGED long is into the print.">
          Unprotected long risk <b className={`pf-ulr pf-${PF_BAND_CLASS[d.unprotected_long_risk] || "none"}`}>{d.unprotected_long_risk || "—"}</b>
        </span>
        <span className="muted">as of {String(h.as_of || "").replace("T", " ").slice(0, 16)}Z</span>
        {d.snapshot_stored && <span className="pf-snap" title="Today's pre-earnings snapshot was stored (append-only). Snapshots accumulate so future reaction analysis can compare against what was ACTUALLY priced in beforehand — point-in-time by construction.">● snapshot stored</span>}
      </div>

      {d.summary && <div className="pf-summary">{d.summary}</div>}
      {d.reconciled === false && (
        <div className="pf-warnbanner">Component contributions failed to reconcile to the composite — treat this score as suspect (bug guard).</div>
      )}

      <button type="button" className="pf-why" onClick={() => setWhy(w => !w)} aria-expanded={why}>
        {why ? "▾" : "▸"} Why this score?
      </button>
      {why && (
        <div className="pf-whybox">
          {(ex.risk_increasing || []).length > 0 && (
            <div>
              <div className="pf-why-title up">Risk increasing</div>
              {ex.risk_increasing.map((r, i) => <div key={i} className="pf-why-item">▲ {r.text} <span className="pf-why-src">({r.component})</span></div>)}
            </div>
          )}
          {(ex.risk_reducing || []).length > 0 && (
            <div>
              <div className="pf-why-title down">Risk reducing</div>
              {ex.risk_reducing.map((r, i) => <div key={i} className="pf-why-item">▼ {r.text} <span className="pf-why-src">({r.component})</span></div>)}
            </div>
          )}
          <div className="pf-formula" title="The full model ships in the payload — nothing hidden in the UI.">
            Score = Σ component × weight (renormalized over available components) · model v{d.model && d.model.version} ·
            weights: hurdle 25 / valuation 20 / expectations 15 / reactions 15 / momentum 10 / crowding 10 / conversion 5 ·
            contributions total {d.contribution_total != null ? d.contribution_total : "—"} {d.reconciled ? "✓" : ""}
          </div>
        </div>
      )}

      {warn.fired && (
        <div className="pf-warnbanner" role="alert">
          <b>⚠ {warn.headline}</b>
          <ul>{(warn.conditions || []).map((c, i) => <li key={i}>{c}</li>)}</ul>
        </div>
      )}
      {d.good_news_saturation && !warn.fired && (
        <div className="pf-satbanner" title="Repeated beats have produced small, flat or negative reactions — good news has been getting saturated.">
          Good-news saturation: recent beats are no longer being paid.
        </div>
      )}

      <div className="pf-comps">
        {order.map(k => {
          const c = comps[k];
          if (!c) return (
            <div key={k} className="pf-comp pf-comp-missing" title="This component could not be computed from available data — its weight was redistributed and confidence reduced. Nothing was estimated in its place.">
              <span className="pf-comp-name">{{ execution_hurdle: "Implied execution hurdle", valuation_stretch: "Valuation stretch", expectations_gap: "Expectations & whisper gap", reaction_asymmetry: "Earnings reaction asymmetry", momentum_stretch: "Momentum stretch", crowding: "Crowding & positioning", conversion_risk: "Conversion risk" }[k]}</span>
              <span className="pf-comp-na">unavailable — weight redistributed</span>
            </div>
          );
          const isOpen = openComp === k;
          return (
            <div key={k} className={`pf-comp ${isOpen ? "open" : ""}`}>
              <button type="button" className="pf-comp-row" onClick={() => setOpenComp(isOpen ? null : k)}
                      aria-expanded={isOpen}
                      title={`${c.label}: score ${c.score}/100 · weight ${c.weight_effective_pct}% (base ${c.weight_base_pct}%) · contributes ${c.contribution} points · ${c.coverage != null ? c.coverage + "% of its sub-signals had data" : ""}`}>
                <span className="pf-comp-name">{c.label}</span>
                <PfScoreBar score={c.score} />
                <span className="pf-comp-score num">{Math.round(c.score)}</span>
                <span className="pf-comp-w num">{c.weight_effective_pct}%{c.weight_effective_pct !== c.weight_base_pct ? <i title={`Renormalized from base ${c.weight_base_pct}% because other components are missing.`}>*</i> : null}</span>
                <span className="pf-comp-contrib num" title="Points contributed to the composite.">+{c.contribution}</span>
                <span className="pf-comp-caret">{isOpen ? "▾" : "▸"}</span>
              </button>
              {isOpen && <PfComponentDetail k={k} c={c} d={d} asm={asm} setAsm={setAsm}
                                            applyAsm={applyAsm} apiFetch={apiFetch}
                                            reload={() => load(false, Date.now())} />}
            </div>
          );
        })}
      </div>

      <div className="pf-options">
        <div className="pf-sec-title" title={op.disclaimer || ""}>Options & expected move <span className="pf-sec-sub">(event uncertainty — deliberately NOT part of the risk score)</span></div>
        {op.available ? (
          <PfKv items={[
            ["Straddle implied move", op.implied_move_pct != null ? `±${op.implied_move_pct}% ($${op.straddle} @ ${op.expiry})` : null],
            ["Implied range", op.implied_range ? `$${op.implied_range[0]} – $${op.implied_range[1]}` : null],
            ["IV percentile (own history)", op.iv_percentile != null ? `${op.iv_percentile} (${op.iv_history_days}d observed)` : null],
            ["Median realized ER move", op.median_realized_move_pct != null ? `±${op.median_realized_move_pct}% (${(op.realized_er_moves_pct || []).length} events)` : null],
            ["Implied ÷ realized", pfFmt(op.implied_vs_realized, 2, "×"),
             "Above 1 = options price MORE movement than this stock's typical earnings move."],
            ["25Δ skew", op.call_put_skew_vol_pts != null ? `${pfSign(op.call_put_skew_vol_pts, 1)} vol pts` : null],
            ["Key OI strikes", (op.oi_concentration || []).slice(0, 3).map(w => `${w.kind}$${w.strike} (${(w.oi / 1000).toFixed(0)}k)`).join(" · ") || null],
            ["~5% OTM put", op.protection ? `$${op.protection.mid} (${op.protection.pct_of_spot}% of spot)` : null],
          ]} />
        ) : (
          <div className="pf-note">{op.note || "Options data unavailable right now."} Historical realized moves{(op.realized_er_moves_pct || []).length ? ` (median ±${op.median_realized_move_pct}%)` : ""} still shown in the reaction component.</div>
        )}
      </div>

      {(d.scenarios || []).length > 0 && (
        <div className="pf-scen">
          <div className="pf-sec-title">Scenario matrix <span className="pf-sec-sub">(historical analogs from this stock's own events — no manufactured price targets)</span></div>
          <div className="pf-scen-wrap"><table className="pf-scen-table">
            <thead><tr>
              <th title="A possible outcome of this earnings report, ordered from worst to best. These are the six ways a print can land relative to the bars that matter.">Scenario</th>
              <th title="Which expectation bars this outcome actually satisfies: published consensus, the higher bar (whisper or market-implied hurdle), and guidance.">Bar cleared</th>
              <th title="The likely direction of risk to the share price in this scenario — not a prediction, a read on which way the setup leans if it happens.">Risk</th>
              <th title="Whether multiple compression stays live even if results are good — i.e. the stock can still fall because the valuation was demanding, independent of the numbers.">Compression</th>
              <th title="What actually happened to THIS stock in the closest comparable past quarters: which events were used, their median 1-day reaction, and a range when at least 4 similar events exist. Never a manufactured price target.">Historical analog</th>
            </tr></thead>
            <tbody>
              {d.scenarios.map(s => (
                <tr key={s.key}>
                  <td className="pf-scen-label">{s.label}{s.note ? <div className="pf-scen-note">{s.note}</div> : null}</td>
                  <td>{(s.satisfies || []).join(", ") || "none"}</td>
                  <td><span className={`pf-dir ${s.risk_direction}`}>{s.risk_direction === "up" ? "▲ up" : s.risk_direction === "down" ? "▼ down" : "◆ mixed"}</span></td>
                  <td>{s.compression_risk ? "live" : "—"}</td>
                  <td className="pf-scen-analog">
                    {s.analog && s.analog.n > 0 ? (
                      <React.Fragment>
                        {s.analog.basis}: median {pfSign(s.analog.median_pct)}
                        {s.analog.range ? ` (range ${pfSign(s.analog.range[0])} … ${pfSign(s.analog.range[1])})` : " (too few samples for a range)"}
                      </React.Fragment>
                    ) : (s.analog && s.analog.basis) || "insufficient history"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table></div>
        </div>
      )}

      <button type="button" className="pf-why" onClick={() => setShowLimits(s => !s)} aria-expanded={showLimits}>
        {showLimits ? "▾" : "▸"} Data limitations & point-in-time notes
      </button>
      {showLimits && (
        <div className="pf-limits">
          {(d.limitations || []).map((l, i) => <div key={i}>• {l}</div>)}
          {(d.data_issues || []).length > 0 && (
            <div className="pf-issues">Fetch issues this load: {d.data_issues.join(" · ")}</div>
          )}
        </div>
      )}
      <div className="pf-disclaimer">{d.disclaimer}</div>
    </div>
  );
}

// ── Credit Risk monitor (v3.65) ─────────────────────────────────────────────
// Bloomberg-style single-name credit view WITHOUT Bloomberg. Single-name CDS
// quotes are paid dealer data (S&P Global/Bloomberg/ICE) — never shown,
// never faked. Instead: the Merton structural-model 5Y spread (market cap +
// equity vol + balance-sheet debt, the Moody's-KMV approach) trended daily,
// the live crash-put skew gauge (dealers hedge CDS with deep OTM puts), and
// the REAL traded credit-index backdrop (ICE BofA OAS via FRED).
function CRSeriesSvg({ series }) {
  if (!series || series.length < 10) return null;
  const W = 620, H = 120, PAD = 6;
  const vals = series.map(p => p.spread_bps);
  const lo = Math.min(...vals), hi = Math.max(...vals);
  const span = Math.max(1, hi - lo);
  const x = i => PAD + (W - 2 * PAD) * (i / (series.length - 1));
  const y = v => H - PAD - (H - 2 * PAD) * ((v - lo) / span);
  const widening = vals[vals.length - 1] > vals[0];
  return (
    <div className="cr-chart" title={`Merton model 5Y credit spread, daily, ${series[0].date} → ${series[series.length - 1].date}. Range ${Math.round(lo)}–${Math.round(hi)} bps. A STRUCTURAL MODEL from market cap, equity vol and balance-sheet debt — trends with real CDS, but is not a traded quote.`}>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none">
        <polyline className={`cr-line ${widening ? "down" : "up"}`}
                  points={series.map((p, i) => `${x(i).toFixed(1)},${y(p.spread_bps).toFixed(1)}`).join(" ")} />
      </svg>
      <div className="cr-chart-lbls num">
        <span>{series[0].date}</span>
        <span>{Math.round(lo)}–{Math.round(hi)} bps</span>
        <span>{series[series.length - 1].date}</span>
      </div>
    </div>
  );
}

function CreditRiskCard({ apiFetch, ticker }) {
  const [d, setD] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => { setD(null); setErr(null); }, [ticker]);
  useEffect(() => {
    let stop = false, again = null;
    const load = (fresh) => {
      const url = `/api/credit_risk?symbol=${encodeURIComponent(ticker)}`, ttl = fresh ? 0 : 5 * 60 * 1000;
      // A cached copy's retry_after_s was counted from when it was fetched:
      // a card opened again on it waits only what is left (Codex, #433).
      const age = sharedJsonAge(url, ttl);
      sharedJson(apiFetch, url, ttl)
        .then(x => {
          if (stop) return;
          if (x && !x.error) {
            setD(x);
            // v5.48: share counts still being read, or partial: the server
            // says when it will have more, and the card asks then rather
            // than at its next 10-minute poll (Codex, #433).
            const s = x.merton && x.merton.retry_after_s;
            // A fresh answer decides; the poll's cached copy only starts a
            // retry when none is pending, and never puts a due one off
            // (Codex, #433).
            if (fresh || !again) {
              if (again) clearTimeout(again);
              again = s ? setTimeout(() => { again = null; load(true); }, Math.max(0, s * 1000 - age) + 5000) : null;
            }
          } else setErr((x && x.error) || "no data");
        })
        .catch(e => { if (!stop) setErr(String(e && e.message || e)); });
    };
    load(false);
    const t = setInterval(skipWhenHidden(() => load(false)), 10 * 60 * 1000);
    return () => { stop = true; clearInterval(t); if (again) clearTimeout(again); };
  }, [ticker]);

  if (err && !d) return (
    <div className="card cr-card"><div className="card-head"><div>
      <div className="kicker">structural credit · no Bloomberg required</div>
      <div className="card-title">Credit Risk</div></div></div>
      <div className="tsy-sigd">Unavailable: {err}</div></div>
  );
  if (!d) return null;
  const m = d.merton || {};
  const latest = m.latest;
  const mk = d.market || {};
  const skew = d.skew;
  const fmtChg = (v) => v == null ? "" : `${v >= 0 ? "+" : ""}${v} bps/1m`;
  return (
    <div className="card cr-card">
      <div className="card-head">
        <div>
          <div className="kicker" title={(d.notes || []).join("\n\n")}>
            structural credit · single-name CDS is paid dealer data — this is the honest free version
          </div>
          <div className="card-title">Credit Risk — model 5Y spread</div>
        </div>
        {latest && (
          <div className="cr-big num" title={`Merton structural estimate. Distance-to-default ${latest.dd ?? "—"}σ · risk-neutral 5Y default probability ${latest.pd_pct}% · leverage (default point ÷ assets) ${latest.leverage_pct}%.`}>
            {Math.round(latest.spread_bps)} <em>bps</em>
          </div>
        )}
      </div>

      {m.interpretation && <div className="cr-interp">{m.interpretation}</div>}
      {m.unavailable_reason
        ? <div className="tsy-sigd">Model series unavailable: {m.unavailable_reason}.</div>
        : <CRSeriesSvg series={m.series} />}
      {/* v5.48: why the history is short or missing (no filed share counts
          to use, still being read, prices on another basis). */}
      {m.history_note && <div className="tsy-sigd cr-history-note">{m.history_note}</div>}
      {/* v5.49: the debt is from each day's SEC balance sheet; when that
          history isn't current, Yahoo's latest stands for every day. */}
      {m.debt_note && <div className="tsy-sigd cr-debt-note">{m.debt_note}</div>}

      {latest && (
        <div className="cr-stats">
          <span title="Distance to default: how many standard deviations of asset value sit between the firm and its default point over 5 years. Higher = safer.">DD <b className="num">{latest.dd ?? "—"}σ</b></span>
          <span title="Risk-neutral probability of hitting the default point within 5 years — the model's raw output; real-world PDs are lower.">PD₅ᵧ <b className="num">{latest.pd_pct}%</b></span>
          <span title={m.inputs ? `Default point ${fmt$M(m.inputs.default_point)} (${m.inputs.default_point_basis || "—"}${m.inputs.default_point_source === "sec"
              ? `; SEC balance sheet of ${m.inputs.default_point_as_of}${m.inputs.default_point_form ? ` (${m.inputs.default_point_form})` : ""}, each past day using the one dated on or before it`
              : m.inputs.default_point_source === "yahoo" ? "; Yahoo's latest balance sheet, for every day" : ""}) vs total debt ${fmt$M(m.inputs.debt_total)}. Risk-free: ${m.inputs.risk_free ? m.inputs.risk_free.source : "—"}. Equity vol: ${m.inputs ? m.inputs.equity_vol : ""}.`
            + (m.inputs.shares_basis === "filed"
              ? ` Market cap each day: that day's close × the share count filed for it (SEC; today ${m.inputs.shares_outstanding ? (m.inputs.shares_outstanding / 1e9).toFixed(2) + "B" : "—"}${m.inputs.shares_as_of ? `, as of ${m.inputs.shares_as_of}${m.inputs.shares_form ? ` (${m.inputs.shares_form})` : ""}` : ""}).`
              : m.inputs.shares_basis === "today_only" ? " Today's market cap uses Yahoo's current share count; no past days are shown." : "") : ""}>leverage <b className="num">{latest.leverage_pct}%</b></span>
        </div>
      )}

      {skew && (
        <div className="cr-skew" title={skew.note}>
          <em>LIVE CREDIT FEAR (options market · {skew.expiry}, {skew.dte}d)</em>
          {skew.rr25_vol_pts != null && (
            <span title={`25Δ risk reversal: OTM put IV ${skew.put25_iv}% − OTM call IV ${skew.call25_iv}%. Rising = downside protection getting bid — the same flow that widens CDS.`}>
              25Δ skew <b className="num">{skew.rr25_vol_pts} pts</b>
            </span>
          )}
          {skew.crash_put && (
            <span title={`The ${skew.crash_put.strike} put (${skew.crash_put.otm_pct}% OTM) costs ${skew.crash_put.cost_pct_of_spot}% of spot — ${skew.crash_put.annualized_pct}%/year to insure a >20% collapse. This is the equity market's closest listed analogue to paying CDS premium.`}>
              crash insurance <b className="num">{skew.crash_put.annualized_pct}%/yr</b>
            </span>
          )}
        </div>
      )}

      {mk && (mk.ig || mk.hy) && (
        <div className="cr-mkt" title={`${mk.source}. The sector backdrop: if IG/HY are widening too, it's a credit-market story; if only this name's model spread moves, it's idiosyncratic.`}>
          <em>REAL TRADED CREDIT (ICE BofA OAS · FRED)</em>
          {["ig", "bbb", "hy"].map(k => mk[k] && (
            <span key={k} className={mk[k].chg_1m_bps > 0 ? "warn" : ""}>
              {mk[k].label.replace("US ", "").replace(" OAS", "")} <b className="num">{mk[k].bps}</b>
              <i className="num">{fmtChg(mk[k].chg_1m_bps)}</i>
            </span>
          ))}
        </div>
      )}
      <div className="cr-note">Model + options-market gauges — not a traded CDS quote (that data is dealer/paid only). Hover anything for the full math.</div>
    </div>
  );
}

// ── Expected Move card (v3.17) ─────────────────────────────────────────────
// Options-implied expected move for the selected ticker: pick an expiration
// (weeklies / monthly / earnings), see the ±range, how it compares with the
// stock's own realized behavior, and a plain-English summary. Reports the
// band back up via onBand so the price chart can draw the EM levels.
function ExpectedMoveCard({ apiFetch, ticker, onBand }) {
  const [data, setData] = useState(null);
  const [expiry, setExpiry] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => { setExpiry(null); setData(null); setErr(null); }, [ticker]);
  useEffect(() => {
    let stop = false;
    const load = () => {
      const url = `/api/expected_move?symbol=${encodeURIComponent(ticker)}` + (expiry ? `&expiry=${encodeURIComponent(expiry)}` : "");
      sharedJson(apiFetch, url, 55 * 1000)
        .then(d => {
          if (stop) return;
          if (d && !d.error && d.em) {
            setData(d); setErr(d.stale ? (d.stale_reason || "stale") : null);
            if (onBand) onBand({ symbol: d.symbol, high: d.em.upper, low: d.em.lower, expiry: d.expiry });
          } else {
            // Transient failure (overnight quote gap, upstream hiccup):
            // KEEP the last good data on screen instead of flashing the
            // card into an error state — just record the reason.
            setErr((d && d.error) || "no data");
          }
        })
        .catch(e => { if (!stop) setErr(String((e && e.message) || e)); });
    };
    load();
    const t = setInterval(skipWhenHidden(load), 60 * 1000);
    return () => { stop = true; clearInterval(t); };
  }, [ticker, expiry]);

  if (!data) return (
    <div className="expected-move-card chart-em-section">
      <div className="card-head"><div><div className="kicker">options-implied range</div>
        <div className="card-title">Expected Move</div></div></div>
      <div className="emx-empty" title="The expected move needs a live option chain. It fills in once Schwab quotes are available for this symbol. Retries every minute.">
        {err ? `${err} — retrying…` : "Loading chain…"}
      </div>
    </div>
  );

  const em = data.em, cmp = data.compare || {}, sum = data.summary || {}, lv = data.levels || {};
  const updated = (() => { try { return new Date(data.as_of).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }); } catch (e) { return "—"; } })();
  const expLabel = (x) =>
    x.earnings ? "🎯 Earnings" : x.monthly ? "Monthly" : x.nearest ? "This wk" : x.next_weekly ? "Next wk" : fmtUSDate(x.date);
  // Pills: nearest, next weekly, monthly, earnings — plus the selected one if
  // it came from somewhere else. Dedupe by date, keep chain order.
  const pills = (data.expirations || []).filter(x =>
    x.nearest || x.next_weekly || x.monthly || x.earnings || x.date === data.expiry);
  const pos = (v) => { // position 0-100 inside the band, padded 6% each side
    if (v == null || em.upper === em.lower) return null;
    const raw = (v - em.lower) / (em.upper - em.lower);
    return Math.max(0, Math.min(100, 6 + raw * 88));
  };
  const nearRes = (lv.resistance || [])[0], nearSup = (lv.support || [])[0];
  const ratioChip = cmp.em_vs_hist == null ? null
    : cmp.em_vs_hist >= 1.15 ? { cls: "warn", txt: `${cmp.em_vs_hist}× — options pricing MORE than usual` }
    : cmp.em_vs_hist <= 0.85 ? { cls: "up", txt: `${cmp.em_vs_hist}× — options pricing LESS than usual` }
    : { cls: "", txt: `${cmp.em_vs_hist}× — in line with history` };
  const prevDelta = (cmp.prev && cmp.prev.em_pct != null && em.pct != null)
    ? +(em.pct - cmp.prev.em_pct).toFixed(2) : null;
  const volTone = sum.vol_state === "elevated" ? "warn" : sum.vol_state === "subdued" ? "up" : "";

  return (
    <div className="expected-move-card chart-em-section">
      <div className="card-head">
        <div>
          <div className="kicker" title={`How the range is computed. "ATM straddle" = at-the-money call mid + put mid — the market's own price for the move to expiration (≈1.25σ under Black-Scholes). "1σ (IV·√t)" = the one-standard-deviation move S·σ·√t — the theoretical fallback when straddle quotes are missing. These are two DIFFERENT measures and the method shown is the one actually used. ATM strike: ${em.atm_strike != null ? "$" + em.atm_strike : "n/a"}.${err ? ` Latest refresh failed (${err}) — showing the last good reading and retrying every minute.` : ""}`}>
            {em.method_label || em.method} · ATM IV {em.iv != null ? (em.iv * 100).toFixed(1) + "%" : "—"} · updated {updated}
            {err && <span className="emx-stale"> · stale — retrying</span>}
          </div>
          <div className="card-title">Expected Move</div>
        </div>
        <div className="emx-exp-pills" title="Switch the expiration the expected move is computed for. 🎯 marks the first expiration that captures the earnings report.">
          {pills.map(x => (
            <button key={x.date}
                    className={`emx-pill ${x.date === data.expiry ? "active" : ""} ${x.earnings ? "earn" : ""}`}
                    onClick={() => setExpiry(x.date)}
                    title={`${fmtUSDate(x.date)} — ${x.dte} day${x.dte === 1 ? "" : "s"} out${x.earnings ? " · first expiry that includes earnings" : x.monthly ? " · standard monthly (3rd Friday)" : ""}`}>
              {expLabel(x)}<span className="emx-pill-dte">{x.dte}d</span>
            </button>
          ))}
        </div>
      </div>

      <div className="em-stats-grid">
        <div className="em-stat" title="Current stock price the range is anchored to (Schwab real-time quote).">
          <div className="em-stat-lbl">Price</div>
          <div className="em-stat-val">{fmt$(data.spot)}</div>
        </div>
        <div className="em-stat" title={`Selected expiration date. ${data.dte} calendar day${data.dte === 1 ? "" : "s"} remain — time decay accelerates in the final week.`}>
          <div className="em-stat-lbl">Expiry</div>
          <div className="em-stat-val">{fmtUSDate(data.expiry)}<span className="emx-dte-sub">{data.dte}d</span></div>
        </div>
        <div className="em-stat" title="Expected dollar move from now to expiration as priced by the options market. About 68% of the time the stock should stay within ± this amount.">
          <div className="em-stat-lbl">Expected $</div>
          <div className="em-stat-val">±{fmt$(em.dollars)}</div>
        </div>
        <div className="em-stat" title="Expected move as a percent of the stock price. 1-2% is calm, 3-5% active, 6%+ usually means earnings or a big catalyst inside the window.">
          <div className="em-stat-lbl">Expected %</div>
          <div className="em-stat-val">±{em.pct != null ? em.pct.toFixed(2) : "—"}%</div>
        </div>
        <div className="em-stat" title="Upper edge of the expected range = price + expected move. Only ~16% of outcomes should close above this by expiration.">
          <div className="em-stat-lbl">Up to</div>
          <div className="em-stat-val up">{fmt$(em.upper)}</div>
        </div>
        <div className="em-stat" title="Lower edge of the expected range = price − expected move. Only ~16% of outcomes should close below this by expiration.">
          <div className="em-stat-lbl">Down to</div>
          <div className="em-stat-val down">{fmt$(em.lower)}</div>
        </div>
      </div>

      {/* Range meter: where price sits inside the band right now, with the
          day's high/low ticked so "already used most of the move" is visible
          at a glance. */}
      <div className="emx-range" title={`Where the stock is trading inside its expected range right now. Band position ${sum.band_position_pct != null ? sum.band_position_pct + "%" : "—"} (50% = dead center). Small ticks mark today's high and low.`}>
        <span className="emx-range-edge down">{fmt$(em.lower)}</span>
        <div className="emx-range-bar">
          {pos(data.day_low) != null && <span className="emx-tick" style={{ left: pos(data.day_low) + "%" }} title={`Today's low ${fmt$(data.day_low)}`} />}
          {pos(data.day_high) != null && <span className="emx-tick" style={{ left: pos(data.day_high) + "%" }} title={`Today's high ${fmt$(data.day_high)}`} />}
          {pos(data.spot) != null && <span className="emx-dot" style={{ left: pos(data.spot) + "%" }} title={`Now ${fmt$(data.spot)}`} />}
        </div>
        <span className="emx-range-edge up">{fmt$(em.upper)}</span>
      </div>

      <div className="emx-cmp">
        {em.straddle_dollars != null && em.one_sigma_dollars != null && (
          <div className="emx-cmp-row" title="The two distinct move measures, side by side. ATM Straddle Price = call mid + put mid — what the market charges for the move (≈1.25σ). One Sigma Move = S·σ·√t — the statistical 68% band. They are related but NOT interchangeable; the bold method above is the one driving this card's range.">
            <span className="emx-cmp-lbl">Straddle vs 1σ</span>
            <b>±{fmt$(em.straddle_dollars)} ({em.straddle_pct != null ? em.straddle_pct.toFixed(2) : "—"}%) · 1σ ±{fmt$(em.one_sigma_dollars)} ({em.one_sigma_pct != null ? em.one_sigma_pct.toFixed(2) : "—"}%)</b>
          </div>
        )}
        <div className="emx-cmp-row" title={`The stock's AVERAGE actual move over ${data.dte}-day stretches during the past year (${cmp.avg_actual_windows || 0} samples). Comparing what options PRICE vs what the stock actually DOES tells you if premium is rich or cheap.`}>
          <span className="emx-cmp-lbl">Avg actual {data.dte}d move</span>
          <b>{cmp.avg_actual_pct != null ? "±" + cmp.avg_actual_pct.toFixed(2) + "%" : "—"}</b>
          {ratioChip && <span className={`emx-chip ${ratioChip.cls}`}>{ratioChip.txt}</span>}
        </div>
        {cmp.prev && cmp.prev.em_pct != null && (
          <div className="emx-cmp-row" title={`The last saved expected-move reading for this same expiration (taken ${cmp.prev.date}). A rising EM means the market is pricing MORE movement than before; falling means vol is bleeding out.`}>
            <span className="emx-cmp-lbl">Previous EM reading</span>
            <b>±{cmp.prev.em_pct.toFixed(2)}%</b>
            {prevDelta != null && prevDelta !== 0 && (
              <span className={`emx-chip ${prevDelta > 0 ? "warn" : "up"}`}>{prevDelta > 0 ? "+" : ""}{prevDelta} pts since {fmtUSDate(cmp.prev.date)}</span>
            )}
          </div>
        )}
        {cmp.post_earnings_avg_pct != null && (
          <div className="emx-cmp-row" title={`Average move the stock ACTUALLY made on its recent earnings reports (up to 8), up or down: from the close before each report to the close after it. Earnings in ${cmp.days_to_earnings} day${cmp.days_to_earnings === 1 ? "" : "s"} (${fmtUSDate(cmp.next_earnings)}). If the EM is far below this, the market may be underpricing the event.`}>
            <span className="emx-cmp-lbl">Avg post-earnings move</span>
            <b>±{Number(cmp.post_earnings_avg_pct).toFixed(2)}%</b>
            <span className="emx-chip earn">earnings in {cmp.days_to_earnings}d</span>
          </div>
        )}
        <div className="emx-cmp-row" title="Today's traded range so far, and how much of the full expected move today's swing (vs yesterday's close) has already consumed. If most of the EM is gone, chasing gets expensive.">
          <span className="emx-cmp-lbl">Today's range</span>
          <b>{data.day_low != null && data.day_high != null ? `${fmt$(data.day_low)} – ${fmt$(data.day_high)}` : "—"}</b>
          {sum.used_pct != null && (
            <span className={`emx-chip ${sum.used_pct >= 70 ? "warn" : ""}`}>{sum.used_pct}% of EM used today</span>
          )}
        </div>
        {(nearSup || nearRes) && (
          <div className="emx-cmp-row" title="Nearest support/resistance from daily-chart pivot levels (touch count in parentheses). If the expected range extends past a heavily-touched level, that level is where the move is likely to stall.">
            <span className="emx-cmp-lbl">Support / Resistance</span>
            <b>
              {nearSup ? <span className="up">{fmt$(nearSup.price)} ({nearSup.touches}×)</span> : "—"}
              {" / "}
              {nearRes ? <span className="down">{fmt$(nearRes.price)} ({nearRes.touches}×)</span> : "—"}
            </b>
            {nearRes && em.upper > nearRes.price && <span className="emx-chip">upper band sits past resistance</span>}
            {nearSup && em.lower < nearSup.price && <span className="emx-chip">lower band sits past support</span>}
          </div>
        )}
      </div>

      <div className="emx-summary">
        <span className={`emx-chip big ${sum.size_verdict === "unusually large" || sum.size_verdict === "large" ? "warn" : sum.size_verdict === "unusually small" || sum.size_verdict === "small" ? "up" : ""}`}
              title="Is this expected move big or small FOR THIS STOCK? Compares the options-implied % move against the stock's own average actual move over the same number of days.">
          EM {sum.size_verdict || "—"}
        </span>
        <span className={`emx-chip big ${volTone}`}
              title={`Is the options market pricing elevated volatility? ATM IV ${em.iv != null ? (em.iv * 100).toFixed(1) + "%" : "—"} vs 20-day realized vol ${cmp.hv20 != null ? cmp.hv20 + "%" : "—"} (${cmp.iv_vs_hv != null ? cmp.iv_vs_hv + "×" : "—"})${cmp.iv_rank != null ? ` · true IV rank ${cmp.iv_rank} (${cmp.iv_rank_days || "?"}d of stored IV history)` : ""}${cmp.hv_percentile != null ? ` · realized vol at its ${cmp.hv_percentile}th percentile this year` : ""}. Elevated = premium selling has an edge; subdued = long options are cheap.`}>
          vol {sum.vol_state || "—"}
        </span>
        <span className="emx-chip big"
              title="Room left inside the expected range from the current price. Once one side is nearly exhausted, continuation trades in that direction fight the odds the options market has priced.">
          ↑ {fmt$(sum.remaining_up)} ({sum.remaining_up_pct != null ? sum.remaining_up_pct.toFixed(1) : "—"}%) · ↓ {fmt$(sum.remaining_down)} ({sum.remaining_down_pct != null ? sum.remaining_down_pct.toFixed(1) : "—"}%)
        </span>
        {sum.rr_up != null && (
          <span className={`emx-chip big ${sum.rr_up >= 1.5 ? "up" : sum.rr_up <= 0.67 ? "warn" : ""}`}
                title={`Upside room ÷ downside room inside the band, from the current price. ${sum.rr_up}:1 — above ~1.5 the entry favors longs (more room up than down); below ~0.67 it favors shorts/put buyers. Near 1.0 the price sits mid-range with no positioning edge.`}>
            R:R {sum.rr_up}:1 {sum.rr_up >= 1.5 ? "favors upside" : sum.rr_up <= 0.67 ? "favors downside" : "balanced"}
          </span>
        )}
      </div>
      {sum.headline && (
        <div className="emx-headline" title="One-line read of everything above: the priced move, whether it's unusual, how much is already used, and which side of the vol trade has the edge.">
          {sum.headline}
        </div>
      )}
    </div>
  );
}

// ── Reversal Radar (v3.19) ─────────────────────────────────────────────────
// The app's core mission on one screen: ranked LONG candidates parked near
// their low of day and SHORT candidates parked near their high, scored
// 0-100 on stretch / exhaustion / location / confirmation / context, with a
// trend-day guard, structure-derived trade tickets, and one-click journaling.

function RRSpark({ points, side }) {
  if (!points || points.length < 3) return null;
  const w = 88, h = 26;
  const mn = Math.min(...points), mx = Math.max(...points);
  const rng = mx - mn || 1;
  const pts = points.map((p, i) => `${(i / (points.length - 1)) * w},${h - 2 - ((p - mn) / rng) * (h - 4)}`).join(" ");
  return (
    <svg className="rr-spark" width={w} height={h} viewBox={`0 0 ${w} ${h}`} aria-hidden="true">
      <polyline points={pts} fill="none" stroke={side === "long" ? "var(--up)" : "var(--down)"} strokeWidth="1.5" opacity="0.9" />
    </svg>
  );
}

function RRRow({ r, expanded, onToggle, onSwitchTicker, onOpenIntraday, onOpenFinviz, apiFetch }) {
  const [logged, setLogged] = useState(false);
  const [logErr, setLogErr] = useState(null);
  const scoreCls = r.score >= 80 ? "rr-hot" : r.score >= 70 ? "rr-warm" : "rr-cool";
  const tk = r.ticket || {};
  const logPick = async () => {
    setLogErr(null);
    try {
      // `dir` is what the server scores by (v5.51): without it a short that
      // worked was counted as a miss.
      await okJson(await apiFetch("/api/pick_journal", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          symbol: r.symbol, kind: "radar", side: r.side, dir: r.side, score: r.score,
          price: tk.entry, stop: tk.stop, t1: tk.t1, t2: tk.t2,
          note: `Radar ${r.side} ${r.score}: ${(r.reasons || []).join("; ")}`,
        }),
      }));
      setLogged(true);
    } catch (e) { setLogErr("Not saved: " + e.message); }
  };
  return (
    <div className={`rr-row ${expanded ? "rr-open" : ""}`}>
      <div className="rr-main" onClick={onToggle}
           title={`Score ${r.score}/100 — stretch ${r.groups?.stretch ?? "—"} · exhaustion ${r.groups?.exhaustion ?? "—"} · location ${r.groups?.location ?? "—"} · confirmation ${r.groups?.confirmation ?? "—"} · context ${r.groups?.context ?? "—"}. Click for the trade plan.`}>
        <span className={`rr-score ${scoreCls}`}>{r.score}</span>
        <span className="rr-sym">{r.symbol}</span>
        <span className="rr-px">{fmt$(r.last)}</span>
        <span className={`rr-stretch ${r.side === "long" ? "down" : "up"}`}
              title="Distance from session VWAP in volume-weighted standard deviations — the volatility-normalized measure of 'stretched'.">
          {r.stretch != null ? `${r.stretch > 0 ? "+" : ""}${r.stretch}σ` : "—"}
        </span>
        <RRSpark points={r.spark} side={r.side} />
        <span className="rr-reasons">
          {(r.reasons || []).slice(0, 2).map((x, i) => <span key={i} className="rr-chip">{x}</span>)}
          {(r.flags || []).length > 0 && <span className="rr-flag" title={r.flags.join("\n")}>⚠</span>}
        </span>
        {tk.rr != null && <span className={`rr-rr ${tk.rr >= 1.5 ? "up" : tk.rr < 1 ? "down" : ""}`}
              title="Reward-to-risk to target 1 (VWAP) from the current price against the structure stop.">{tk.rr}R</span>}
      </div>
      {expanded && (
        <div className="rr-detail">
          <div className="rr-ticket">
            {[["Entry", tk.entry, "Current price — the zone the signal fired from."],
              ["Trigger", tk.trigger, "Confirmation trigger: break of the most recent 5-minute swing against the extreme. Enter aggressive at the entry zone, or wait for this."],
              ["Stop", tk.stop, "Structure stop: the day's extreme padded by 0.25× the 5-minute ATR. If this trades, the reversal thesis is wrong — exit."],
              ["T1 · VWAP", tk.t1, "First target = session VWAP, the natural magnet for any mean-reversion bounce. Where the trade pays."],
              ["T2 · Open", tk.t2, "Stretch target = the session open. Only for the strongest reversals."],
              ["R:R", tk.rr != null ? `${tk.rr}:1` : "—", "Reward-to-risk to T1. Below 1.5 the entry is late — wait for a pullback or skip."]]
              .map(([lbl, v, tip]) => (
                <div key={lbl} className="rr-tk" title={tip}>
                  <span>{lbl}</span><b>{typeof v === "number" ? fmt$(v) : (v || "—")}</b>
                </div>
              ))}
          </div>
          {(r.reasons || []).length > 2 && (
            <div className="rr-all-reasons">{r.reasons.slice(2).map((x, i) => <span key={i} className="rr-chip">{x}</span>)}</div>
          )}
          {(r.flags || []).map((f, i) => <div key={i} className="rr-flagline">⚠ {f}</div>)}
          <div className="rr-actions">
            <button className="rr-btn" onClick={() => (onOpenIntraday ? onOpenIntraday(r.symbol) : onSwitchTicker && onSwitchTicker(r.symbol))}
                    title="Load this symbol on the Trade tab in 1-Min chart mode — VWAP bands, levels, and radar markers already drawn.">
              Chart →
            </button>
            {onOpenFinviz && (
              <button className="rr-btn" onClick={() => onOpenFinviz(r.symbol)}
                      title="Open this symbol in the embedded Finviz tab — fundamentals, news, insider activity, short interest.">
                Finviz →
              </button>
            )}
            <button className={`rr-btn ${logged ? "rr-logged" : ""}`} onClick={logPick} disabled={logged}
                    title="Write this signal + plan into the Picks Journal. (Signals scoring 70+ are also auto-logged server-side for the hit-rate report.)">
              {logged ? "Logged ✓" : "Log pick"}
            </button>
            {logErr && <span className="down" role="alert">{logErr}</span>}
          </div>
        </div>
      )}
    </div>
  );
}

function ReversalRadarCard({ apiFetch, onSwitchTicker, onOpenIntraday, onOpenFinviz }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [open, setOpen] = useState(null); // "SYM|side"
  useEffect(() => {
    let stop = false;
    const load = () => sharedJson(apiFetch, "/api/radar", 15 * 1000)
      .then(d => { if (!stop) { if (d && !d.error) { setData(d); setErr(null); } else setErr((d && d.error) || "no data"); } })
      .catch(e => { if (!stop) setErr(String((e && e.message) || e)); });
    load();
    const t = setInterval(skipWhenHidden(load), 20 * 1000);
    return () => { stop = true; clearInterval(t); };
  }, []);

  const regime = (data && data.regime) || {};
  const regimeCls = regime.verdict === "trend_down" || regime.verdict === "trend_up" ? "rr-trend"
    : regime.verdict === "rotational" ? "rr-rot" : "rr-unk";
  const updated = data && data.as_of ? (() => { try { return new Date(data.as_of).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", second: "2-digit" }); } catch (e) { return ""; } })() : "";

  const stack = (side, rows, title, sub) => (
    <div className="rr-col">
      <div className="rr-col-head" title={side === "long"
        ? "Stocks parked in the bottom of their day range showing reversal evidence — candidates to BUY before the bounce is obvious. Ranked by composite score."
        : "Stocks parked at the top of their day range showing exhaustion — candidates to SHORT before the fade is obvious. Ranked by composite score."}>
        <span className={`rr-col-title ${side === "long" ? "up" : "down"}`}>{title}</span>
        <span className="rr-col-sub">{sub}</span>
      </div>
      {(rows || []).length === 0 ? (
        <div className="rr-empty">{data && data.market_open ? "Nothing qualifying yet — the radar only surfaces real candidates." : "—"}</div>
      ) : rows.map(r => (
        <RRRow key={`${r.symbol}|${r.side}`} r={r} apiFetch={apiFetch}
               expanded={open === `${r.symbol}|${r.side}`}
               onToggle={() => setOpen(open === `${r.symbol}|${r.side}` ? null : `${r.symbol}|${r.side}`)}
               onSwitchTicker={onSwitchTicker} onOpenIntraday={onOpenIntraday} onOpenFinviz={onOpenFinviz} />
      ))}
    </div>
  );

  return (
    <div className="card rr-card" style={{ marginBottom: "var(--row-gap)" }}>
      <div className="card-head">
        <div>
          <div className="kicker" title="Two-stage scan: a free quote screen across the whole watchlist finds stocks parked near their day extreme, then minute-bar analysis (VWAP stretch, volume climax, level confluence, 5-minute structure) scores the best candidates 0-100. Sub-$5B market caps are excluded. Refreshes about once a minute during market hours. Signals 80+ toast in-app; 85+ also push to your phone (when push is configured).">
            reversal radar · $5B+ · {data ? `${data.universe} scanned` : "…"}{updated ? ` · ${updated}` : ""}
          </div>
          <div className="card-title">Bottoms &amp; Tops — live</div>
        </div>
        {data && !data.market_open && <span className="rr-closed" title="The radar only scans 9:30–16:00 ET on trading days. Last session's board stays visible.">market closed</span>}
      </div>
      {regime.label && (
        <div className={`rr-regime ${regimeCls}`} title={`${regime.detail || ""}${regime.spy_above_vwap_pct != null ? ` SPY above VWAP ${regime.spy_above_vwap_pct}% of the last 90 min; QQQ ${regime.qqq_above_vwap_pct}%.` : ""} On a trend day, counter-trend scores are capped at 60 — the radar will not talk you into fading a freight train.`}>
          {regime.label}
        </div>
      )}
      {err && !data && <div className="rr-empty">{err} — retrying…</div>}
      {data && data.error && (
        <div className="pj-note" title="The Schwab client caps the whole app at 110 requests/min. When a pass gets squeezed, the radar keeps the last good stacks instead of blanking.">{data.error}</div>
      )}
      {data && (
        <div className="rr-cols">
          {stack("long", data.long, "LONGS — near low of day", "buy the bounce")}
          {stack("short", data.short, "SHORTS — near high of day", "fade the rip")}
        </div>
      )}
    </div>
  );
}

// Hit-rate report: how the radar's own logged signals actually resolved.
function RadarReportCard({ apiFetch }) {
  const [rep, setRep] = useState(null);
  useEffect(() => {
    let stop = false;
    sharedJson(apiFetch, "/api/radar/report", 5 * 60 * 1000)
      .then(d => { if (!stop && d && !d.error) setRep(d); })
      .catch(() => {});
    return () => { stop = true; };
  }, []);
  if (!rep) return null;
  return (
    <div className="card rr-report" style={{ marginBottom: "var(--row-gap)" }}>
      <div className="card-head">
        <div>
          <div className="kicker" title="Every radar signal scoring 70+ is auto-logged with its plan, then resolved against the tape: did price hit T1 (VWAP) before the stop? This table is the evidence that tunes the score — trust buckets that prove themselves.">
            radar performance · {rep.total_signals} signals logged
          </div>
          <div className="card-title">Did the signals pay?</div>
        </div>
      </div>
      {(!rep.buckets || rep.buckets.length === 0) ? (
        <div className="rr-empty">No resolved signals yet — this fills in automatically as the radar logs live signals (score ≥ 70) and watches whether they hit target or stop.</div>
      ) : (
        <table className="rr-rep-table">
          <thead><tr>
            <th title="Signal score bucket">Score</th><th title="Long or short side">Side</th>
            <th className="num" title="Signals logged">N</th>
            <th className="num" title="Hit T1 (VWAP) before the stop">T1</th>
            <th className="num" title="Stopped out">Stop</th>
            <th className="num" title="Neither hit while watched; marked at that day's close">Exp</th>
            <th className="num" title="Still open / unresolved">Open</th>
            <th className="num" title="T1 hits as % of resolved signals">Hit %</th>
            <th className="num" title="Average R multiple across resolved signals (stop = −1R)">Avg R</th>
          </tr></thead>
          <tbody>
            {rep.buckets.map((b, i) => (
              <tr key={i}>
                <td>{b.bucket}</td>
                <td className={b.side === "long" ? "up" : "down"}>{b.side}</td>
                <td className="num">{b.signals}</td>
                <td className="num up">{b.t1}</td>
                <td className="num down">{b.stop}</td>
                <td className="num">{b.expired}</td>
                <td className="num">{b.open}</td>
                <td className="num">{b.hit_rate != null ? `${b.hit_rate}%` : "—"}</td>
                <td className={`num ${b.avg_r > 0 ? "up" : b.avg_r < 0 ? "down" : ""}`}>{b.avg_r != null ? b.avg_r : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {rep.hours && rep.hours.length > 0 && (
        <div className="rr-hours" title="Hit rate by the time band the signal fired in. Expect 9:30-10 to underperform — the open drive punishes fading; that is why early signals get a score penalty.">
          {rep.hours.map((h, i) => (
            <span key={i} className="rr-chip">{h.band}: {h.hit_rate != null ? `${h.hit_rate}%` : "—"} ({h.n})</span>
          ))}
        </div>
      )}
      {rep.tuning && (Object.keys(rep.tuning.learned_tod || {}).length > 0 || (rep.tuning.suggestions || []).length > 0) && (
        <div className="rr-tuning" title={`Self-tuning from evidence: once a time band has ${rep.tuning.min_n}+ resolved signals, its own hit rate adjusts the score automatically (bad band −5, great band +3). Suggestions below are the human-readable version of what the data says.`}>
          {Object.entries(rep.tuning.learned_tod || {}).map(([band, adj]) => (
            <span key={band} className={`rr-chip ${adj > 0 ? "up" : "down"}`}>auto: {band} {adj > 0 ? "+" : ""}{adj} pts</span>
          ))}
          {(rep.tuning.suggestions || []).map((s, i) => (
            <div key={i} className="rr-suggestion">→ {s}</div>
          ))}
        </div>
      )}
    </div>
  );
}

// ── Premium Juice scanner (v3.22) ──────────────────────────────────────────
// Which stocks still have the most premium left with almost no time on the
// clock? Ranked 0-3 DTE straddle richness with ready-made selling structures,
// defined vs undefined risk clearly separated. Sortable, filterable, fast.

const PJ_STRAT_NAMES = {
  short_strangle: "Short Strangle", iron_condor: "Iron Condor",
  iron_fly: "Iron Fly", put_credit_spread: "Put Credit Spread",
  call_credit_spread: "Call Credit Spread", csp: "Cash-Secured Put",
  covered_call: "Covered Call",
};

function PJStrategy({ s }) {
  const F = (v) => v == null ? "—" : (typeof v === "number" ? (Math.abs(v) >= 100 ? "$" + v.toLocaleString() : fmt$(v)) : v);
  // Strike formatter — strips floating-point noise (1026.6399999 → 1026.64).
  const K = (v) => v == null ? "—" : String(+(+v).toFixed(2));
  // POP basis, from the server's pop_basis tag — each estimate says exactly
  // which approximation produced it (never presented as a fill probability).
  const POP_TIP = s.pop_basis === "one_sigma"
    ? "Probability of closing inside the break-evens: 2·Φ(credit ÷ 1σ) − 1, where 1σ = S·σ·√t from ATM IV. A normal-distribution estimate of P(profit at expiration), not a fill."
    : "Delta-based estimate: P(expiring OTM) ≈ 1 − |short delta| per side. This approximates P(in the money at expiration) — NOT P(touch), which is roughly 2× higher. Not a fill.";
  const rows = [];
  const push = (lbl, v, tip) => rows.push([lbl, v, tip]);
  if (s.kind === "short_strangle") {
    push("Strikes", `${K(s.put_strike)}P / ${K(s.call_strike)}C`, "Suggested short put and short call — ~18-delta or one expected move out, whichever the chain supports.");
    push("Credit", fmt$(s.credit), "Total credit for selling both sides (per share; ×100 per contract).");
    push("Break-evens", `${fmt$(s.be_low)} – ${fmt$(s.be_high)}`, "Profitable at expiration anywhere inside this range.");
    push("Max profit", F(s.max_profit), "Full credit if both sides expire worthless.");
    push("Buying power", F(s.bp), "Approximate margin requirement (max(20% spot − OTM, 10% strike) + credit — broker formulas vary).");
    push("POP (delta est.)", s.pop != null ? s.pop + "%" : "—", POP_TIP);
    push("EM coverage", s.em_coverage != null ? s.em_coverage + "×" : "—", "Nearest strike distance ÷ the expected move. Above 1.0 = strikes sit outside the priced move.");
    push("Strike distance", `−${s.put_dist_pct}% / +${s.call_dist_pct}%`, "How far each short strike sits from the current price.");
    push("Exit / stop", `take ${fmt$(s.exit_target)} · stop ${fmt$(s.stop_level)}`, "Suggested management: buy back at 50% of the credit; stop or adjust if the position marks at 2× the credit received.");
  } else if (s.kind === "iron_condor" || s.kind === "iron_fly") {
    push("Strikes", s.kind === "iron_condor"
      ? `${K(s.put_wing)}/${K(s.put_strike)}P · ${K(s.call_strike)}/${K(s.call_wing)}C`
      : `${K(s.put_wing)}/${K(s.short_strike)}/${K(s.call_wing)}`,
      s.kind === "iron_condor" ? "Short strangle with protective wings." : "Short the ATM straddle, wings ~1 straddle-width out.");
    push("Credit", fmt$(s.credit), "Net credit after buying the wings.");
    push("Break-evens", `${fmt$(s.be_low)} – ${fmt$(s.be_high)}`, "Profitable range at expiration.");
    push("Max profit / loss", `${F(s.max_profit)} / ${F(s.max_loss)}`, "Defined risk: worst case is the wing width minus the credit — known before entry.");
    push("Return on risk", s.ror != null ? s.ror + "%" : "—", "Max profit ÷ max loss.");
    push(s.pop_basis === "one_sigma" ? "POP (1σ est.)" : "POP (delta est.)", s.pop != null ? s.pop + "%" : "—", POP_TIP);
  } else if (s.kind.endsWith("credit_spread")) {
    push("Strikes", `${K(s.short_strike)} / ${K(s.long_strike)}`, "Sell the short strike, buy the long strike for protection.");
    push("Credit", fmt$(s.credit), "Net credit received.");
    push("Break-even", fmt$(s.be), "Short strike adjusted by the credit.");
    push("Max profit / loss", `${F(s.max_profit)} / ${F(s.max_loss)}`, "Defined risk — width minus credit is the most you can lose.");
    push("Return on risk", s.ror != null ? s.ror + "%" : "—", "Max profit ÷ max loss.");
    push("POP (delta est.)", s.pop != null ? s.pop + "%" : "—", POP_TIP);
  } else {
    push("Strike", K(s.short_strike), s.kind === "csp" ? "Sell this put with cash to cover assignment." : "Sell this call against 100 shares.");
    push("Credit", fmt$(s.credit), "Premium collected per share.");
    push("Break-even", fmt$(s.be), s.kind === "csp" ? "Effective cost basis if assigned." : "Shares called away above this = still profitable.");
    if (s.bp != null) push("Cash required", F(s.bp), "Cash to secure the put (strike × 100).");
    push("Yield", s.yield_pct != null ? s.yield_pct + "%" : "—", "Credit as % of the collateral, for this expiration alone.");
    push("POP (delta est.)", s.pop != null ? s.pop + "%" : "—", POP_TIP);
  }
  return (
    <div className={`pj-strat ${s.risk === "undefined" ? "pj-undef" : "pj-def"}`}>
      <div className="pj-strat-head">
        <b>{PJ_STRAT_NAMES[s.kind] || s.kind}</b>
        <span className={`pj-risk ${s.risk === "undefined" ? "warn" : "ok"}`}
              title={s.risk === "undefined"
                ? "UNDEFINED RISK: losses are theoretically unlimited (calls) or down to zero (puts). Only appropriate with a margin account, small size, and active management."
                : "DEFINED RISK: the maximum loss is fixed and known before entry."}>
          {s.risk === "undefined" ? "UNDEFINED RISK" : "defined risk"}
        </span>
      </div>
      <div className="pj-strat-grid">
        {rows.map(([lbl, v, tip], i) => (
          <div key={i} className="pj-strat-row" title={tip}><span>{lbl}</span><b>{v}</b></div>
        ))}
      </div>
    </div>
  );
}

function PremiumJuiceCard({ apiFetch, onSwitchTicker, onOpenFinviz }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [open, setOpen] = useState(null);
  const [sortKey, setSortKey] = useState("score");
  const [sortDir, setSortDir] = useState(-1);
  const [flt, setFlt] = useState({ dte: "all", minIV: "", minPrem: "", minVol: "",
                                   maxSpread: "", minOI: "", earnings: "all", definedOnly: false });
  useEffect(() => {
    let stop = false;
    const load = () => sharedJson(apiFetch, "/api/juice", 30 * 1000)
      .then(d => { if (!stop) { if (d && !d.error) { setData(d); setErr(null); } else setErr((d && d.error) || "no data"); } })
      .catch(e => { if (!stop) setErr(String((e && e.message) || e)); });
    load();
    const t = setInterval(skipWhenHidden(load), 45 * 1000);
    return () => { stop = true; clearInterval(t); };
  }, []);

  const sortBy = (k) => { if (sortKey === k) setSortDir(d => -d); else { setSortKey(k); setSortDir(-1); } };
  const arrow = (k) => sortKey === k ? (sortDir < 0 ? " ↓" : " ↑") : "";
  const num = (v, f) => v == null ? "—" : f(v);

  const rows = useMemo(() => {
    let r = (data && data.rows) || [];
    if (flt.dte !== "all") r = r.filter(x => x.dte === Number(flt.dte));
    if (flt.minIV) r = r.filter(x => x.atm_iv != null && x.atm_iv * 100 >= Number(flt.minIV));
    if (flt.minPrem) r = r.filter(x => x.em_pct != null && x.em_pct >= Number(flt.minPrem));
    if (flt.minVol) r = r.filter(x => (x.total_vol || 0) >= Number(flt.minVol));
    if (flt.maxSpread) r = r.filter(x => x.spread_pct != null && x.spread_pct <= Number(flt.maxSpread));
    if (flt.minOI) r = r.filter(x => (x.total_oi || 0) >= Number(flt.minOI));
    if (flt.earnings === "with") r = r.filter(x => x.earnings_inside);
    if (flt.earnings === "without") r = r.filter(x => !x.earnings_inside);
    const get = (x) => { const v = x[sortKey]; return v == null ? -Infinity : v; };
    return [...r].sort((a, b) => (get(a) < get(b) ? 1 : get(a) > get(b) ? -1 : 0) * (sortDir < 0 ? 1 : -1));
  }, [data, flt, sortKey, sortDir]);

  const upd = data && data.as_of ? (() => { try { return new Date(data.as_of).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }); } catch (e) { return ""; } })() : "";
  const setF = (k, v) => setFlt(f => ({ ...f, [k]: v }));

  const HEADERS = [
    ["score", "Juice", "Juice Score 0-100: premium richness per day left (40) + liquidity (25) + options activity (10) + support/resistance structure (15) + context (10). Higher = more premium for the time and risk."],
    ["symbol", "Sym", "Ticker — click a row for full detail and ready-made structures."],
    ["spot", "Price", "Current stock price (chain underlying quote)."],
    ["dte", "DTE", "Calendar days to the nearest expiration in the 0-3 day window. 0 = expires today."],
    ["atm_iv", "ATM IV", "At-the-money implied volatility for this expiration, with IV rank underneath (falls back to realized-vol rank while IV history builds)."],
    ["em_pct", "Straddle", "ATM call mid + put mid — the market's expected move AND the max collectible double-sided premium, as $ and % of the stock price."],
    ["prem_per_day", "$/day", "Straddle % of spot ÷ trading days remaining — THE ranking stat: how much premium is left per unit of time. 0DTE uses hours to the close."],
    ["iv_vs_hv", "IV/HV", "ATM IV ÷ 20-day realized vol. Above ~1.25 the market is paying more than the stock has been moving — the seller's edge."],
    ["total_vol", "Vol", "Total option volume at this expiration (calls + puts)."],
    ["total_oi", "OI", "Total open interest at this expiration."],
    ["spread_pct", "Sprd", "ATM bid-ask spread as % of mid, averaged across call and put. Above 5% is hard to exit."],
  ];

  return (
    <div className="card pj-card" style={{ marginBottom: "var(--row-gap)" }}>
      <div className="card-head">
        <div>
          <div className="kicker" title="Two-stage scan: the $5B+ watchlist board ranked by realized-vol richness, earnings proximity and day movement, then one light chain call (today through +3 days) per candidate. Rescans every ~4 minutes while you watch. All POP and buying-power figures are standard approximations — verify in your broker before entering.">
            premium juice · 0-3 DTE · {data ? `${data.scanned || 0}/${data.universe || 0} scanned` : "…"}{upd ? ` · ${upd}` : ""}
          </div>
          <div className="card-title">Who still has premium left?</div>
        </div>
        {data && !data.market_open && <span className="rr-closed" title="Scans 9:30–16:00 ET. Last session's board stays visible.">market closed</span>}
      </div>

      <div className="pj-filters">
        <div className="seg" title="Filter by days to expiration. 0 DTE = expires today (Thursday/Friday juice).">
          {["all", "0", "1", "2", "3"].map(v => (
            <button key={v} className={flt.dte === v ? "active" : ""} onClick={() => setF("dte", v)}>
              {v === "all" ? "All" : v + " DTE"}
            </button>
          ))}
        </div>
        <label className="pj-f" title="Minimum at-the-money implied volatility, in percent (e.g. 60).">
          IV≥ <input type="number" value={flt.minIV} onChange={e => setF("minIV", e.target.value)} placeholder="%" />
        </label>
        <label className="pj-f" title="Minimum straddle premium as a percent of the stock price (e.g. 1.5).">
          Prem≥ <input type="number" value={flt.minPrem} onChange={e => setF("minPrem", e.target.value)} placeholder="%" />
        </label>
        <label className="pj-f" title="Minimum total option volume at the expiration.">
          Vol≥ <input type="number" value={flt.minVol} onChange={e => setF("minVol", e.target.value)} placeholder="#" />
        </label>
        <label className="pj-f" title="Maximum ATM bid-ask spread as % of mid — your entry AND exit cost.">
          Sprd≤ <input type="number" value={flt.maxSpread} onChange={e => setF("maxSpread", e.target.value)} placeholder="%" />
        </label>
        <label className="pj-f" title="Minimum total open interest at the expiration.">
          OI≥ <input type="number" value={flt.minOI} onChange={e => setF("minOI", e.target.value)} placeholder="#" />
        </label>
        <div className="seg" title="Earnings filter: 'earnings' = report lands BEFORE this expiration (IV-crush setups — highest premium, highest risk); 'clean' = no earnings in the window.">
          {[["all", "All"], ["with", "Earnings"], ["without", "Clean"]].map(([v, l]) => (
            <button key={v} className={flt.earnings === v ? "active" : ""} onClick={() => setF("earnings", v)}>{l}</button>
          ))}
        </div>
        <button className={`pj-toggle ${flt.definedOnly ? "active" : ""}`}
                onClick={() => setF("definedOnly", !flt.definedOnly)}
                title="Show only defined-risk structures (spreads, condors, flies, CSP/CC) in the strategy panels — hides the short strangle.">
          Defined risk only
        </button>
      </div>

      {err && !data && <div className="rr-empty">{err} — retrying…</div>}
      {data && data.error && (
        <div className="pj-note" title="The Schwab client caps the whole app at 110 requests/min. When a scan cycle gets squeezed (radar + juice + browsing at once), the board keeps the last good rows instead of blanking and refreshes on the next cycle.">
          {data.error}
        </div>
      )}
      {data && rows.length === 0 && (
        <div className="rr-empty">{data.market_open ? (data.rows || []).length === 0 ? "Scanning chains… first pass takes ~30 seconds." : "Nothing passes the current filters." : "Market closed — the board fills during the session."}</div>
      )}
      {rows.length > 0 && (
        <div className="pj-table-wrap">
          <table className="pj-table">
            <thead><tr>
              {HEADERS.map(([k, l, tip]) => (
                <th key={k} className={k !== "symbol" ? "num" : ""} onClick={() => sortBy(k)} title={tip + " Click to sort."}>{l}{arrow(k)}</th>
              ))}
              <th title="Earnings before this expiration?">Earn</th>
            </tr></thead>
            <tbody>
              {rows.map(r => {
                const key = r.symbol + r.expiry;
                const strategies = (r.strategies || []).filter(s => !flt.definedOnly || s.risk === "defined");
                return (
                  <React.Fragment key={key}>
                    <tr className={`pj-row ${open === key ? "pj-open" : ""} ${r.stale ? "pj-stale" : ""}`} onClick={() => setOpen(open === key ? null : key)}
                        title={`${r.company || r.symbol} — ${(r.reasons || []).join(" · ") || "click for detail"}`}>
                      <td className="num"><span className={`rr-score ${r.score >= 80 ? "rr-hot" : r.score >= 65 ? "rr-warm" : "rr-cool"}`}>{r.score}</span></td>
                      <td className="pj-sym">{r.symbol}{(r.flags || []).length > 0 && <span className="rr-flag" title={r.flags.join("\n")}> ⚠</span>}</td>
                      <td className="num">{fmt$(r.spot)}</td>
                      <td className="num">{r.dte === 0 ? <b className="pj-0dte">0d</b> : r.dte + "d"}</td>
                      <td className="num">{r.atm_iv != null ? (r.atm_iv * 100).toFixed(0) + "%" : "—"}
                        <div className="pj-sub">{r.iv_rank != null ? "rank " + Math.round(r.iv_rank) : ""}</div></td>
                      <td className="num">{fmt$(r.straddle)}<div className="pj-sub">±{r.em_pct}%</div></td>
                      <td className="num"><b>{num(r.prem_per_day, v => v.toFixed(1) + "%")}</b></td>
                      <td className={`num ${r.iv_vs_hv >= 1.25 ? "up" : ""}`}>{num(r.iv_vs_hv, v => v.toFixed(2) + "×")}</td>
                      <td className="num">{fmtVol(r.total_vol)}</td>
                      <td className="num">{fmtVol(r.total_oi)}</td>
                      <td className={`num ${r.spread_pct > 5 ? "down" : ""}`}>{num(r.spread_pct, v => v.toFixed(1) + "%")}</td>
                      <td>{r.earnings_inside ? <span className="emx-chip earn" title={`Earnings ${r.next_earnings || ""} lands BEFORE this expiration — that is why the premium is fat. IV crush play; defined risk preferred.`}>📊</span> : ""}</td>
                    </tr>
                    {open === key && (
                      <tr className="pj-detail-row"><td colSpan={12}>
                        <div className="pj-detail">
                          <div className="pj-quotes">
                            <div className="pj-q" title="ATM call market: bid × ask (mid), with this strike's volume and open interest.">
                              <span>Call {r.atm_strike}</span>
                              <b>{fmt$(r.call_bid)} × {fmt$(r.call_ask)} <i>({fmt$(r.call_mid)})</i></b>
                              <em>vol {fmtVol(r.call_vol)} · OI {fmtVol(r.call_oi)}</em>
                            </div>
                            <div className="pj-q" title="ATM put market: bid × ask (mid), with this strike's volume and open interest.">
                              <span>Put {r.atm_strike}</span>
                              <b>{fmt$(r.put_bid)} × {fmt$(r.put_ask)} <i>({fmt$(r.put_mid)})</i></b>
                              <em>vol {fmtVol(r.put_vol)} · OI {fmtVol(r.put_oi)}</em>
                            </div>
                            <div className="pj-q" title="Relative options activity: today's total volume ÷ total open interest at this expiration. Above 1× = unusually busy.">
                              <span>Vol / OI</span><b>{num(r.vol_oi, v => v.toFixed(2) + "×")}</b>
                              <em>HV20 {r.hv20 != null ? r.hv20 + "%" : "—"}</em>
                            </div>
                            <div className="pj-q" title="Nearest daily-chart support and resistance pivots, with distance from the current price. Strikes beyond a defended level are safer to sell.">
                              <span>S / R</span>
                              <b>
                                {r.support ? <span className="up">{fmt$(r.support.price)}</span> : "—"}{" / "}
                                {r.resistance ? <span className="down">{fmt$(r.resistance.price)}</span> : "—"}
                              </b>
                              <em>{r.support ? ((r.spot - r.support.price) / r.spot * 100).toFixed(1) + "% below" : ""}{r.resistance ? ` · ${((r.resistance.price - r.spot) / r.spot * 100).toFixed(1)}% above` : ""}</em>
                            </div>
                          </div>
                          {(r.reasons || []).length > 0 && (
                            <div className="rr-all-reasons">{r.reasons.map((x, i) => <span key={i} className="rr-chip">{x}</span>)}</div>
                          )}
                          {(r.flags || []).map((f, i) => <div key={i} className="rr-flagline">⚠ {f}</div>)}
                          <div className="pj-strats">
                            {strategies.map((s, i) => <PJStrategy key={i} s={s} />)}
                            {strategies.length === 0 && <div className="rr-empty">No structures pass the defined-risk filter for this name.</div>}
                          </div>
                          <div className="rr-actions">
                            <button className="rr-btn" onClick={(e) => { e.stopPropagation(); onSwitchTicker && onSwitchTicker(r.symbol); }}
                                    title="Load this symbol on the Trade tab for the full chain and strike workbench.">Trade tab →</button>
                            {onOpenFinviz && (
                              <button className="rr-btn" onClick={(e) => { e.stopPropagation(); onOpenFinviz(r.symbol); }}
                                      title="Open this symbol in the embedded Finviz tab — fundamentals, float, short interest, news.">Finviz →</button>
                            )}
                          </div>
                        </div>
                      </td></tr>
                    )}
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// ── Cookie-setup chip (v3.37, reworked v3.41) ───────────────────────────────
// Two jobs now: (1) nudge ANY helper older than v2.7 to update — v2.7 both
// removes the Chrome frame-reload regression and adds the empirical cookie-
// header fallback that finally makes Comet/Brave logins stick; (2) once the
// fallback is actually active (the helper SAW this browser drop cookies on a
// frame request), show a quiet informational chip instead of a warning.
function CookieSetupChip() {
  const read = () => {
    try {
      const d = document.documentElement.dataset;
      return {
        present: d.finvizHelper === "1",
        ver: parseFloat(d.finvizHelperVersion || "0"),
        compat: d.jthCompat === "1",
      };
    } catch (e) { return { present: false, ver: 0, compat: false }; }
  };
  const [st, setSt] = useState(read);
  useEffect(() => {
    const on = () => setSt(read());
    window.addEventListener("finviz-helper-ready", on);
    let n = 0;
    const t = setInterval(() => { on(); if (++n > 15) clearInterval(t); }, 2000);
    return () => { window.removeEventListener("finviz-helper-ready", on); clearInterval(t); };
  }, []);
  if (!st.present) return null;
  if (st.ver > 0 && st.ver < 2.7) {
    // Below 2.7 the helper has known regressions (frame reloads that lose
    // TradingView work; Comet/Brave logins that never stick), so this stays a
    // WARNING rather than a quiet nudge. The version shown is the shared
    // HELPER_LATEST — this chip once displayed three different versions in
    // one block (gate 2.7, tooltip 2.8, label 2.7).
    return (
      <span className="emx-chip warn"
            title={`Site Helper v${HELPER_LATEST} is an important update for every browser:\n• Chrome: fixes embedded TradingView sometimes reloading on a click and losing unsaved changes, and makes the Simply Wall St login stick.\n• Comet / Brave: logins inside the embedded sites finally stick — the helper detects the browser dropping cookies and compensates automatically.\n\nUpdate: click the ⤓ Helper chip on the Sites row (or the link on the Finviz tab), unzip over the old folder, then click the ↻ reload icon on 'JerryTrade Site Helper' at chrome://extensions.`}>
        ⚠ update helper to v{HELPER_LATEST} (hover)
      </span>
    );
  }
  if (!st.compat) return null;
  return (
    <span className="emx-chip"
          title={"This browser blocks cookies on embedded-site requests, so the helper is running its compat mode: it attaches your own login cookies to those requests itself (kept in memory inside your browser — nothing stored or sent anywhere).\n\nIf an embedded site ever shows you logged OUT: sign in once in a normal tab of that site (TradingView: the 'Sign in ↗' button here), then press Reload on this toolbar."}>
      cookies: compat mode
    </span>
  );
}

// ── Unusual Whales embedded view (v3.34) ────────────────────────────────────
// UW doesn't block framing, so the frame always renders; helper v2.1+ makes
// the login persist inside it (cookie SameSite + third-party exception).
// Two-way ticker sync via the /stock/SYMBOL URL reported by uw-sync.js.
function UWPanel({ ticker, onSwitchTicker, inWatchlist, onAddWatchlist,
                   onResearch, onResearch1m, apiFetch }) {
  const [follow, setFollow] = useState(UWHALES.follow());
  const [src, setSrc] = useState(() => UWHALES.stockUrl(ticker));
  const [nonce, setNonce] = useState(0);
  const frameSym = useRef(null);
  const tickerRef = useRef(ticker);
  tickerRef.current = ticker;
  const followRef = useRef(follow);
  followRef.current = follow;

  useEffect(() => {
    const onMsg = (e) => {
      if (!/^https:\/\/(www\.)?unusualwhales\.com$/.test(e.origin)) return;
      const d = e.data;
      if (!d || d.type !== "jth-uw-ticker" || typeof d.symbol !== "string") return;
      const sym = d.symbol.toUpperCase();
      if (!/^[A-Z]{1,5}(\.[A-Z])?$/.test(sym)) return;
      frameSym.current = sym;
      if (followRef.current && onSwitchTicker && sym !== tickerRef.current) onSwitchTicker(sym);
    };
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, [onSwitchTicker]);

  useEffect(() => {
    if (follow && ticker && ticker !== frameSym.current) setSrc(UWHALES.stockUrl(ticker));
  }, [ticker, follow]);

  const [radarHit, setRadarHit] = useState(null);
  useEffect(() => {
    if (!apiFetch) return undefined;
    let stop = false;
    const load = () => sharedJson(apiFetch, "/api/radar", 20 * 1000).then(d => {
      if (stop || !d) return;
      const hit = [...(d.long || []), ...(d.short || [])].find(r => r.symbol === ticker);
      setRadarHit(hit ? { side: hit.side, score: hit.score } : null);
    }).catch(() => {});
    load();
    const t = setInterval(skipWhenHidden(load), 45 * 1000);
    return () => { stop = true; clearInterval(t); };
  }, [ticker]);

  const helperVer = (() => { try { return parseFloat(document.documentElement.dataset.finvizHelperVersion || "0"); } catch (e) { return 0; } })();

  return (
    <div className="card fv-card fv-live" style={{ marginBottom: "var(--row-gap)" }}>
      <div className="fv-toolbar" style={{ marginTop: 0 }}>
        <span className="fv-now" title="The Unusual Whales stock page follows the dashboard's globally selected ticker — flow, sweeps, volume/OI, IV, expected move and dark pool for the symbol you're working. Navigating to another /stock page inside UW drives the app's ticker back.">{ticker}</span>
        {inWatchlist ? (
          <span className="fv-star on fv-star-static"
                title={`${ticker} is on your JerryTrade watchlist. Not a button — removal only happens in Manage.`}>
            ★ on watchlist
          </span>
        ) : (onAddWatchlist && (
          <button className="fv-star" onClick={onAddWatchlist}
                  title={`Add ${ticker} to your JerryTrade watchlist. Add-only — this control can never remove.`}>
            ☆ add to watchlist
          </button>
        ))}
        {radarHit && (
          <span className={`emx-chip ${radarHit.side === "long" ? "up" : "warn"}`}
                title={`Live Reversal Radar ${radarHit.side.toUpperCase()} signal on ${ticker} (score ${radarHit.score}/100).`}>
            radar {radarHit.side === "long" ? "▲" : "▼"}{radarHit.score}
          </span>
        )}
        {onResearch && (
          <button className="rr-btn" onClick={() => onResearch(ticker)}
                  title={`Jump to the Trade tab with ${ticker} loaded.`}>Trade →</button>
        )}
        {onResearch1m && (
          <button className="rr-btn" onClick={() => onResearch1m(ticker)}
                  title={`Jump to the app's 1-minute chart for ${ticker}.`}>1-Min →</button>
        )}
        <CookieSetupChip />
        {helperVer < 2.1 && (
          <a className="fv-upd" href="/finviz-helper.zip" download
             title="Unusual Whales renders without the helper, but your UW LOGIN only persists inside the frame with Site Helper v2.1+. Download, replace the unzipped folder's files, then click reload on the extension at chrome://extensions.">update helper for login</a>
        )}
      </div>
      <div className="fv-toolbar fv-row2">
        <button className={`pj-toggle ${follow ? "active" : ""}`}
                onClick={() => { UWHALES.setFollow(!follow); setFollow(!follow); }}
                title="Two-way sync. ON: ticker changes anywhere in the dashboard load that symbol's UW stock page, and browsing to another /stock page inside UW drives the app. OFF: browse UW freely (flow feed, screeners) with no effect either way.">
          Follow {follow ? "ON" : "OFF"}
        </button>
        <button className="rr-btn" onClick={() => setSrc(UWHALES.stockUrl(ticker))}
                title="Point the frame back at the active ticker's stock page.">↺ {ticker}</button>
        <button className="rr-btn" onClick={() => setNonce(n => n + 1)}
                title="Hard-reload the embedded view.">Reload</button>
        <a className="rr-btn fv-ext-link" href={src} target="_blank" rel="noopener noreferrer"
           title="Open the current view in a full browser tab.">⧉</a>
        <span className="fv-sep" />
        {[["Live Flow", "/live-options-flow", "The real-time options flow feed — sweeps, blocks, premium, sentiment."],
          ["Flow Alerts", "/option-flow-alerts", "Unusual Whales' curated flow alerts feed."],
          ["Overview", "/flow/overview", "Market-wide flow overview — tide, sectors, net premium."],
          ["Dark Pool", "/dark-pool-flow", "Dark pool prints feed."],
          ["Earnings", "/earnings", "Earnings calendar with implied moves."],
          ["Alerts", "/alerts", "Your configured UW alerts (account)."]].map(([l, p, tip]) => (
          <button key={l} className="fv-chip" onClick={() => setSrc(UWHALES.url(p))} title={tip}>{l}</button>
        ))}
      </div>
      <iframe key={nonce} className="fv-frame" src={src} title="Unusual Whales"
              referrerPolicy="no-referrer-when-downgrade" allow="clipboard-write; fullscreen" />
      <details className="panel-method fv-method">
        <summary title="It's the real unusualwhales.com with your account.">Signed out inside the frame?</summary>
        <div className="panel-method-body">
          Log into UW inside the frame once — account, watchlists and alert
          settings are all yours. Flow, sweeps, OI and IV live on the stock
          page's own tabs. If the login doesn't stick between visits, update the
          Site Helper to v2.1+: it applies the same cookie handling that keeps
          Finviz and TradingView signed in.
        </div>
      </details>
    </div>
  );
}

// ── Site Helper download chip (v3.73b) ──────────────────────────────────────
// Rides the Sites row and is ALWAYS present. Every other link to the zip in
// this app is conditional — the Finviz setup card only renders when no helper
// is detected, and the per-panel "update" chips only fire below 2.1/1.4/2.3 —
// so anyone already running a helper saw no download link anywhere. This is
// the one link that is never gated; it just reports the installed version.
function HelperDownloadChip() {
  const [ver, setVer] = useState(() => SWST.helperVersion());
  useEffect(() => {
    const on = () => setVer(SWST.helperVersion());
    window.addEventListener("finviz-helper-ready", on);
    const t = setInterval(on, 3000);
    return () => { window.removeEventListener("finviz-helper-ready", on); clearInterval(t); };
  }, []);
  // Single source: app-lib's HELPER_LATEST (a string — `3.0` as a Number
  // renders as "3"). The label once hard-coded its own version and went stale.
  const LATEST = HELPER_LATEST;
  const stale = ver < parseFloat(LATEST);
  return (
    <a className={`fv-chip helper-dl${stale ? " helper-dl-stale" : ""}`}
       href="/finviz-helper.zip" download
       title={(ver > 0 ? `Site Helper v${ver} is installed. ` : "No Site Helper detected. ")
              + `Latest is v${LATEST} (Simply Wall St login persistence + exact-URL learning). Download the zip, unzip it OVER your existing `
              + `finviz-helper folder, then click the \u21bb reload icon on "JerryTrade Site Helper" at `
              + "chrome://extensions. The extension is what lets these four sites render inside the dashboard."}>
      ⤓ Helper {ver > 0 ? `v${SWST.helperVersionLabel() || ver}` : "—"}{stale ? ` → ${LATEST}` : ""}
    </a>
  );
}

// ── Simply Wall St embedded view (v3.73) ────────────────────────────────────
// Same architecture as the Finviz / TradingView / Unusual Whales panels: the
// Site Helper extension (v2.8+) removes simplywall.st's X-Frame-Options on
// sub-frame responses so the REAL site renders in-panel, and sws-sync.js
// reports the ticker back for two-way sync.
//
// One difference from the other three: a Simply Wall St stock URL is not
// derivable from the ticker alone (their path carries their own sector and
// company slugs), so the frame src is resolved server-side via
// /api/site_link. Cloudflare's bot challenge on those pages is a non-issue
// here — the frame is fetched by YOUR browser with your normal cookies,
// exactly as if you had typed the address.
function SWSTPanel({ ticker, onSwitchTicker, inWatchlist, onAddWatchlist,
                     onResearch, onResearch1m, apiFetch }) {
  const SWS_NEED_VER = 2.8;      // renders the frame at all
  const SWS_LOGIN_VER = 3.8;     // login actually PERSISTS from here on
  const SWS_LATEST = HELPER_LATEST;   // single source — see app-lib.jsx
  const [helperVer, setHelperVer] = useState(SWST.helperVersion());
  const [follow, setFollow] = useState(SWST.follow());
  const [src, setSrc] = useState(null);
  // Which symbol the CURRENT src belongs to. Without this a failed
  // re-resolve would silently keep the previous company on screen while the
  // dashboard header said a different ticker — the worst possible outcome
  // for a panel whose whole job is to follow the ticker.
  const [srcSym, setSrcSym] = useState(null);
  const [learned, setLearned] = useState(() => SWST.learned());
  const [diag, setDiag] = useState(null);
  const [diagBusy, setDiagBusy] = useState(false);
  const frameRef = useRef(null);
  const [resolveErr, setResolveErr] = useState(null);
  const [resolving, setResolving] = useState(false);
  const [nonce, setNonce] = useState(0);
  const frameSym = useRef(null);
  const tickerRef = useRef(ticker); tickerRef.current = ticker;
  const followRef = useRef(follow); followRef.current = follow;

  // Diagnostic reply from inside the frame (helper v3.1+).
  useEffect(() => {
    const onDiag = (e) => {
      if (!/^https:\/\/(www\.)?simplywall\.st$/.test(e.origin)) return;
      if (!e.data || e.data.type !== "jth-sws-diag") return;
      setDiag(e.data); setDiagBusy(false);
    };
    window.addEventListener("message", onDiag);
    return () => window.removeEventListener("message", onDiag);
  }, []);

  const runDiag = () => {
    setDiag(null); setDiagBusy(true);
    try {
      frameRef.current.contentWindow.postMessage(
        { type: "jth-sws-diag-req" }, "https://simplywall.st");
    } catch (err) { setDiagBusy(false); }
    // No reply means the helper is too old to answer.
    setTimeout(() => setDiagBusy(b => {
      if (b) setDiag({ noReply: true });
      return false;
    }), 2500);
  };

  // Watch for the helper appearing/updating without a page reload.
  useEffect(() => {
    if (helperVer >= SWS_NEED_VER) return undefined;
    const on = () => setHelperVer(SWST.helperVersion());
    window.addEventListener("finviz-helper-ready", on);
    let n = 0;
    const t = setInterval(() => {
      const v = SWST.helperVersion();
      if (v >= SWS_NEED_VER) { setHelperVer(v); clearInterval(t); }
      if (++n > 20) clearInterval(t);
    }, 1500);
    return () => { window.removeEventListener("finviz-helper-ready", on); clearInterval(t); };
  }, [helperVer]);

  // Two-way sync: sws-sync.js posts the symbol it is showing.
  useEffect(() => {
    const onMsg = (e) => {
      if (!/^https:\/\/(www\.)?simplywall\.st$/.test(e.origin)) return;
      const d = e.data;
      if (!d || d.type !== "jth-sws-ticker" || typeof d.symbol !== "string") return;
      const sym = d.symbol.toUpperCase();
      if (!/^[A-Z]{1,5}(\.[A-Z])?$/.test(sym)) return;
      frameSym.current = sym;
      // Learn the REAL path (helper v2.9+). This is the only channel that can
      // see the truth — the server can merely derive a URL — so whatever page
      // you actually land on becomes the remembered one for that symbol.
      if (d.path && SWST.learn(sym, d.path)) setLearned(SWST.learned());
      if (followRef.current && onSwitchTicker && sym !== tickerRef.current) onSwitchTicker(sym);
    };
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, [onSwitchTicker]);

  // Resolve the per-ticker URL whenever the global ticker changes.
  const resolve = React.useCallback((sym, bust) => {
    if (!sym) return Promise.resolve(null);
    // A path learned from the frame beats anything the server can derive.
    const known = !bust && SWST.learnedUrl(sym);
    if (known) { setSrc(known); setSrcSym(sym); setResolveErr(null); return Promise.resolve(known); }
    if (!apiFetch) return Promise.resolve(null);
    setResolving(true); setResolveErr(null);
    return sharedJson(apiFetch,
      `/api/site_link?site=simplywallst&symbol=${encodeURIComponent(sym)}${bust ? `&_r=${bust}` : ""}`,
      12 * 3600 * 1000)
      .then(d => {
        if (d && d.url) { setSrc(d.url); setSrcSym(sym); return d.url; }
        setResolveErr((d && d.reason) || "no page found for this ticker");
        return null;
      })
      .catch(e => { setResolveErr(String(e)); return null; })
      .finally(() => setResolving(false));
  }, [apiFetch]);

  useEffect(() => {
    if (!follow || !ticker || ticker === frameSym.current) return undefined;
    let cancelled = false;
    // One automatic retry: the resolver touches upstream metadata endpoints,
    // and a single transient failure should not strand the panel.
    resolve(ticker).then(url => {
      if (!url && !cancelled) setTimeout(() => { if (!cancelled) resolve(ticker, Date.now()); }, 1200);
    });
    return () => { cancelled = true; };
  }, [ticker, follow, resolve]);

  // The frame is only trustworthy while it shows the active ticker.
  const stale = !!src && !!srcSym && srcSym !== ticker && ticker !== frameSym.current;

  return (
    <div className="card fv-card fv-live" style={{ marginBottom: "var(--row-gap)" }}>
      <div className="fv-toolbar" style={{ marginTop: 0 }}>
        <span className="fv-now" title="The Simply Wall St company page follows the dashboard's globally selected ticker — valuation, future growth, past performance, financial health and dividend for the symbol you're working. Navigating to another company inside Simply Wall St drives the app's ticker back.">{ticker}</span>
        {inWatchlist ? (
          <span className="fv-star on fv-star-static"
                title={`${ticker} is on your JerryTrade watchlist. Not a button — removal only happens in Manage.`}>
            ★ on watchlist
          </span>
        ) : (onAddWatchlist && (
          <button className="fv-star" onClick={onAddWatchlist}
                  title={`Add ${ticker} to your JerryTrade watchlist. Add-only — this control can never remove.`}>
            ☆ add to watchlist
          </button>
        ))}
        {onResearch && (
          <button className="rr-btn" onClick={() => onResearch(ticker)}
                  title={`Jump to the Trade tab with ${ticker} loaded.`}>Trade →</button>
        )}
        {onResearch1m && (
          <button className="rr-btn" onClick={() => onResearch1m(ticker)}
                  title={`Jump to the app's 1-minute chart for ${ticker}.`}>1-Min →</button>
        )}
        <CookieSetupChip />
      </div>
      <div className="fv-toolbar fv-row2">
        <button className={`pj-toggle ${follow ? "active" : ""}`}
                onClick={() => { SWST.setFollow(!follow); setFollow(!follow); }}
                title="Two-way sync. ON: ticker changes anywhere in the dashboard load that company's Simply Wall St page, and opening another company inside the frame drives the app. OFF: browse Simply Wall St freely with no effect either way.">
          Follow {follow ? "ON" : "OFF"}
        </button>
        <button className="rr-btn" onClick={() => resolve(ticker, Date.now())}
                title="Re-resolve and point the frame back at the active ticker's company page.">
          ↺ {ticker}
        </button>
        <button className="rr-btn" onClick={() => setNonce(n => n + 1)}
                title="Hard-reload the embedded view.">Reload</button>
        <span className="fv-sep" />
        <button className="fv-chip" onClick={() => setSrc(SWST.url("/stocks"))}
                title={"Wrong page for this ticker? Simply Wall St's sector and company slugs are their own and can't be verified from the server, so the link is derived. Browse to the right company here — the panel LEARNS the real address from the frame and uses it for this symbol from then on."}>
          Find {ticker}
        </button>
        {learned[ticker] && (
          <button className="fv-chip"
                  onClick={() => { const a = SWST.learned(); delete a[ticker];
                                   try { localStorage.setItem(SWST.LEARN_KEY, JSON.stringify(a)); } catch (e) {}
                                   setLearned(a); resolve(ticker, Date.now()); }}
                  title={`This panel learned ${ticker}'s real Simply Wall St address from the frame (${learned[ticker]}). Click to forget it and go back to the derived link.`}>
            ✓ learned
          </button>
        )}
        <button className="fv-chip" onClick={runDiag} disabled={diagBusy}
                title="Ask the embedded page what it can actually see — cookie and storage KEY NAMES only, never values or page content. This is what decides whether a login that won't stick is a cookie problem (fixable) or a partitioned-localStorage one (not fixable from here).">
          {diagBusy ? "Checking…" : "Diagnose login"}
        </button>
        <span className="fv-sep" />
        {[["Stocks", "/stocks", "Simply Wall St's stock screener and browse pages."],
          ["Markets", "/markets/us", "US market overview — sector performance and valuation."],
          ["Watchlist", "/user/watchlist", "Your Simply Wall St watchlist (requires login inside the frame)."],
          ["Portfolio", "/user/portfolio", "Your Simply Wall St portfolio (requires login inside the frame)."]].map(([l, p, tip]) => (
          <button key={l} className="fv-chip" onClick={() => setSrc(SWST.url(p))} title={tip}>{l}</button>
        ))}
      </div>
      {helperVer < SWS_LOGIN_VER && (
        <div className="sws-err" role="status">
          {helperVer < SWS_NEED_VER ? (
            <React.Fragment>
              Simply Wall St sends <code>X-Frame-Options</code>, so it needs <b>Site Helper v{SWS_LATEST}</b>
              {helperVer > 0 ? ` (you have v${SWST.helperVersionLabel() || helperVer})` : " (not detected)"} to render here and to keep you logged in.
            </React.Fragment>
          ) : (
            <React.Fragment>
              You're on <b>Site Helper v{SWST.helperVersionLabel() || helperVer}</b>, so the page renders — but a Google/email login
              here will <b>not stick</b>: Simply Wall St's session cookie is SameSite-restricted and the
              browser won't send it from inside a frame until <b>v{SWS_LATEST}</b> allows it.
            </React.Fragment>
          )}
          <a className="fv-dl" href="/finviz-helper.zip" download
             title={`Downloads Site Helper v${SWS_LATEST}. Unzip it OVER your existing finviz-helper folder (replace the files), then click the ↻ reload icon on 'JerryTrade Site Helper' at chrome://extensions, then sign in inside the frame once. Same extension that already powers the Finviz, TradingView and Unusual Whales tabs.`}>
            Download helper v{SWS_LATEST}
          </a>
          <span className="sws-dim">unzip over the old folder → ↻ reload at chrome://extensions → <b>then hard-refresh THIS page</b> (the version above is set by a script that only runs on page load, so it keeps showing the old number until you do)</span>
        </div>
      )}
      {resolving && (!src || stale) && (
        <div className="fv-hint" role="status">Resolving the Simply Wall St page for {ticker}…</div>
      )}
      {resolveErr && (!src || stale) && (
        <div className="sws-err" role="alert">
          Couldn't load the Simply Wall St page for <b>{ticker}</b> — {resolveErr}.
          <button className="rr-btn" onClick={() => resolve(ticker, Date.now())}>Retry</button>
          <button className="rr-btn" onClick={() => { setSrc(SWST.home()); setSrcSym(ticker); }}>Browse stocks instead</button>
        </div>
      )}
      {stale && !resolving && !resolveErr && (
        <div className="sws-err" role="status">
          Showing <b>{srcSym}</b> — still switching to <b>{ticker}</b>.
          <button className="rr-btn" onClick={() => resolve(ticker, Date.now())}>Load {ticker}</button>
        </div>
      )}
      {diag && (
        <div className="sws-diag">
          {diag.noReply ? (
            <div>
              No reply from the embedded page — that means <b>Site Helper v3.1+</b> isn't
              installed yet (older versions can't answer). Update from the ⤓ Helper chip and try again.
            </div>
          ) : (
            <React.Fragment>
              <div className="sws-diag-verdict">
                {(() => {
                  const m = diag.missingVsTopTab;
                  const a = diag.cookieAudit;
                  // The cookie jar is decisive and needs no normal tab, so it
                  // is read FIRST — the earlier flow asked the user to stage a
                  // comparison that this makes unnecessary.
                  if (a && a.ok) {
                    if (!a.authish || a.authish.length === 0) {
                      const missCk = (diag.missingVsTopTab && diag.missingVsTopTab.cookies) || [];
                      return <React.Fragment>
                        <b>No session cookie visible for this site</b> — the jar holds {a.total}
                        {" "}cookie{a.total === 1 ? "" : "s"} and none looks like a login.
                        {missCk.length ? (
                          <div style={{ marginTop: 6 }}>
                            But a normal tab has {missCk.length} cookie{missCk.length === 1 ? "" : "s"}
                            {" "}this frame does not — <b>{missCk.slice(0, 6).join(", ")}</b>
                            {missCk.length > 6 ? "…" : ""}. A session cookie the audit cannot see is
                            usually a <b>host-permission</b> gap: cookies without the Secure flag
                            belong to the <code>http://</code> origin, so an https-only permission
                            hides them. That is exactly the bug v3.8 fixed for simplywall.st.
                          </div>
                        ) : (
                          <div style={{ marginTop: 6 }}>
                            A normal tab shows no extra cookies either, so the session is genuinely
                            not a cookie — check the IndexedDB list below.
                          </div>
                        )}
                      </React.Fragment>;
                    }
                    if (a.crossSiteReady === 0) {
                      return <React.Fragment>
                        <b>A login cookie exists but can't be sent from a frame.</b>
                        {" "}{a.authish.map(c => c.name).slice(0, 4).join(", ")} — none is
                        {" "}<code>SameSite=None</code>, so the browser withholds it here. The helper
                        rewrites these on sign-in; sign in again inside the frame and re-check.
                      </React.Fragment>;
                    }
                    if (a.authish.some(c => c.partitioned)) {
                      return <React.Fragment>
                        <b>The login cookie is partitioned.</b> The frame holds its own isolated copy
                        rather than your real session, so it reads as signed out.
                      </React.Fragment>;
                    }
                    return <React.Fragment>
                      <b>The login cookie looks correctly set for framing</b>
                      {" "}({a.crossSiteReady} cross-site-ready). If it still drops, the app is
                      rejecting the session for another reason.
                    </React.Fragment>;
                  }
                  if (!diag.topTab) {
                    return <React.Fragment>
                      <b>No normal-tab snapshot yet</b> — without one there is nothing to compare
                      against, so the cause can't be identified. Open Simply Wall St in a normal
                      tab, sign in there, give it ~10 seconds, then press Diagnose again.
                      {" "}
                      <button className="rr-btn"
                              onClick={() => { try { window.open("https://simplywall.st/user/portfolio", "_blank", "noopener"); } catch (e) {} }}
                              title="Opens Simply Wall St in a normal browser tab purely for this diagnostic. Sign in there, wait ~10 seconds so the helper can record which keys a normal tab sees (names only, stored on this machine), then come back and press Diagnose again.">
                        Open a normal tab to compare
                      </button>
                    </React.Fragment>;
                  }
                  const lsMissing = (m && m.localStorage) || [];
                  const ckMissing = (m && m.cookies) || [];
                  if (lsMissing.length && !ckMissing.length) {
                    return <React.Fragment>
                      <b>Partitioned storage.</b> A normal tab has {lsMissing.length} localStorage
                      key{lsMissing.length === 1 ? "" : "s"} this frame cannot see
                      ({lsMissing.slice(0, 4).join(", ")}{lsMissing.length > 4 ? "…" : ""}).
                      Chrome isolates localStorage per top-level site and no extension can cross
                      that boundary — if the login lives there, it cannot be carried into the panel.
                    </React.Fragment>;
                  }
                  if (ckMissing.length) {
                    return <React.Fragment>
                      <b>Cookies are missing in the frame.</b> A normal tab has
                      {" "}{ckMissing.slice(0, 5).join(", ")}{ckMissing.length > 5 ? "…" : ""} and this
                      frame does not — that is a cookie-delivery problem, which the helper can act on.
                    </React.Fragment>;
                  }
                  return <React.Fragment>
                    The frame sees <b>everything a normal tab sees</b>. If the login still drops, it is
                    not storage isolation — most likely the session cookie is <code>httpOnly</code>
                    {" "}(invisible to this check) and is being refused on the request itself.
                  </React.Fragment>;
                })()}
                <div className="sws-dim">helper: v{diag.helperVersion || "unknown (older than 3.4)"} · storage access: {String(diag.storageAccess)} · cookies enabled: {String(diag.cookieEnabled)}
                  {diag.indexedDB && diag.indexedDB.length ? ` · IndexedDB in frame: ${diag.indexedDB.join(", ")}` : ""}
                  {diag.topTab ? ` · compared against a normal tab seen ${diag.topTab.at}` : " · no normal-tab snapshot yet"}</div>
              </div>
              <pre className="sws-diag-pre">{JSON.stringify(diag, null, 1)}</pre>
              <button className="rr-btn"
                      onClick={() => { try { navigator.clipboard.writeText(JSON.stringify(diag, null, 2)); } catch (e) {} }}>
                Copy result
              </button>
              <button className="rr-btn" onClick={() => setDiag(null)}>Close</button>
            </React.Fragment>
          )}
        </div>
      )}
      {src && (
        <iframe ref={frameRef} key={`${src}#${nonce}`} className={`fv-frame${stale ? " sws-stale" : ""}`} src={src}
                title="Simply Wall St"
                referrerPolicy="no-referrer-when-downgrade" allow="clipboard-write; fullscreen" />
      )}
      <details className="panel-method fv-method">
        <summary title="The page is fetched by your own browser with your own session.">How this renders, and making the login stick</summary>
        <div className="panel-method-body">
          Real simplywall.st inside the dashboard. Simply Wall St sends
          X-Frame-Options: SAMEORIGIN, so the Site Helper must remove it on
          frame responses — the same mechanism that lets TradingView and
          Unusual Whales render here. Needs Site Helper v2.8+ to render, and
          v3.0+ for the Google/email login to STICK (v3.0 lets the frame send
          their session cookie). Log in inside the frame once and your account,
          watchlist and portfolio are all yours.
        </div>
      </details>
    </div>
  );
}

// ── TradingView embedded view (v3.33) ───────────────────────────────────────
// Same architecture as the Finviz tab: the helper extension (v2.0+) lifts
// TradingView's frame-ancestors block and keeps its login cookies working
// inside the frame, so this is the REAL tradingview.com — your layouts,
// indicators, alerts and watchlists. Two-way ticker sync: the app drives the
// chart; changing the chart symbol inside TradingView drives the app.
function TVPanel({ ticker, onSwitchTicker, inWatchlist, onAddWatchlist,
                   onResearch, onResearch1m, apiFetch }) {
  const needVer = 2.0;
  const [helperVer, setHelperVer] = useState(TVIEW.helperVersion());
  const [follow, setFollow] = useState(TVIEW.follow());
  const [src, setSrc] = useState(() => TVIEW.chartUrl(ticker));
  const [nonce, setNonce] = useState(0);
  const frameSym = useRef(null);
  const tickerRef = useRef(ticker);
  tickerRef.current = ticker;
  const followRef = useRef(follow);
  followRef.current = follow;

  useEffect(() => {
    if (helperVer >= needVer) return undefined;
    const on = () => setHelperVer(TVIEW.helperVersion());
    window.addEventListener("finviz-helper-ready", on);
    let n = 0;
    const t = setInterval(() => {
      const v = TVIEW.helperVersion();
      if (v >= needVer) { setHelperVer(v); clearInterval(t); }
      if (++n > 20) clearInterval(t);
    }, 1500);
    return () => { window.removeEventListener("finviz-helper-ready", on); clearInterval(t); };
  }, [helperVer]);

  // Frame -> app: tv-sync.js reports the active chart symbol (from the
  // page title) whenever it changes. Validate origin + symbol.
  useEffect(() => {
    const onMsg = (e) => {
      if (!/^https:\/\/([a-z0-9-]+\.)?tradingview\.com$/.test(e.origin)) return;
      const d = e.data;
      if (!d || d.type !== "jth-tv-ticker" || typeof d.symbol !== "string") return;
      const sym = d.symbol.toUpperCase();
      if (!/^[A-Z]{1,5}(\.[A-Z])?$/.test(sym)) return;
      frameSym.current = sym;
      if (followRef.current && onSwitchTicker && sym !== tickerRef.current) onSwitchTicker(sym);
    };
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, [onSwitchTicker]);

  // App -> frame. NOTE: navigating reloads the whole TradingView chart app
  // (it is heavy) — the frameSym guard prevents pointless reloads when the
  // chart itself initiated the change.
  useEffect(() => {
    if (follow && ticker && ticker !== frameSym.current) setSrc(TVIEW.chartUrl(ticker));
  }, [ticker, follow]);

  // App-intel badges (same as the Finviz tab).
  const [radarHit, setRadarHit] = useState(null);
  useEffect(() => {
    if (!apiFetch) return undefined;
    let stop = false;
    const load = () => sharedJson(apiFetch, "/api/radar", 20 * 1000).then(d => {
      if (stop || !d) return;
      const hit = [...(d.long || []), ...(d.short || [])].find(r => r.symbol === ticker);
      setRadarHit(hit ? { side: hit.side, score: hit.score } : null);
    }).catch(() => {});
    load();
    const t = setInterval(skipWhenHidden(load), 45 * 1000);
    return () => { stop = true; clearInterval(t); };
  }, [ticker]);

  if (helperVer >= needVer) {
    return (
      <div className="card fv-card fv-live" style={{ marginBottom: "var(--row-gap)" }}>
        <div className="fv-toolbar">
          <span className="fv-now" title="The chart follows the dashboard's globally selected ticker — and changing the chart's symbol inside TradingView drives the app's ticker back (US-equity symbols only).">{ticker}</span>
          {inWatchlist ? (
            <span className="fv-star on fv-star-static"
                  title={`${ticker} is on your JerryTrade watchlist. Not a button — removal only happens in Manage so tags and metadata can't be lost by a stray click.`}>
              ★ on watchlist
            </span>
          ) : (onAddWatchlist && (
            <button className="fv-star" onClick={onAddWatchlist}
                    title={`Add ${ticker} to your JerryTrade watchlist. Add-only — this control can never remove.`}>
              ☆ add to watchlist
            </button>
          ))}
          {radarHit && (
            <span className={`emx-chip ${radarHit.side === "long" ? "up" : "warn"}`}
                  title={`Live Reversal Radar ${radarHit.side.toUpperCase()} signal on ${ticker} (score ${radarHit.score}/100) — see the Scanners tab for the ticket.`}>
              radar {radarHit.side === "long" ? "▲" : "▼"}{radarHit.score}
            </span>
          )}
          {onResearch && (
            <button className="rr-btn" onClick={() => onResearch(ticker)}
                    title={`Jump to the Trade tab with ${ticker} loaded.`}>Trade →</button>
          )}
          {onResearch1m && (
            <button className="rr-btn" onClick={() => onResearch1m(ticker)}
                    title={`Jump to the app's 1-minute chart for ${ticker} — VWAP bands, day levels, radar markers.`}>1-Min →</button>
          )}
          <CookieSetupChip />
        </div>
        <div className="fv-toolbar fv-row2">
          <button className={`pj-toggle ${follow ? "active" : ""}`}
                  onClick={() => { TVIEW.setFollow(!follow); setFollow(!follow); }}
                  title="Two-way sync. ON: ticker changes anywhere in the dashboard reload this chart to the new symbol, and symbol changes made inside TradingView drive the app. OFF: the chart stays put — recommended while you're drawing or working in one layout, since navigation reloads TradingView's (heavy) chart app.">
            Follow {follow ? "ON" : "OFF"}
          </button>
          <button className="rr-btn" onClick={() => setSrc(TVIEW.chartUrl(ticker))}
                  title="Point the chart back at the active ticker.">↺ {ticker}</button>
          <button className="rr-btn" onClick={() => setNonce(n => n + 1)}
                  title="Hard-reload the embedded TradingView.">Reload</button>
          <button className="rr-btn" onClick={() => {
                    // First-party sign-in: a normal top-level popup where the
                    // browser accepts TV's cookies unconditionally. The helper
                    // (v2.3+) then rewrites ONLY the named auth cookies so the
                    // embedded frame sends them too. When the popup closes,
                    // reload the frame — it comes back signed in.
                    const w = window.open("https://www.tradingview.com/accounts/signin/", "jerry_tv_login",
                                          "width=520,height=760,noopener=no");
                    if (!w) return;
                    const t = setInterval(() => {
                      try {
                        if (w.closed) { clearInterval(t); setNonce(n => n + 1); }
                      } catch (e) { clearInterval(t); }
                    }, 800);
                  }}
                  title="Getting asked to log in on every TradingView page? Sign in HERE once: this opens TradingView's real sign-in page as a normal popup (first-party, so the login always sticks), and with helper v2.3+ the embedded view picks the session up automatically when the popup closes.">
            Sign in ↗
          </button>
          <button className="rr-btn" onClick={() => {
                    // Ask the helper (v2.2+) to clear tradingview.com cookies —
                    // the fix for TV's 'Back before you know it' error page,
                    // which a corrupted cookie jar causes on every route.
                    const onDone = (e) => {
                      if (e.data && e.data.type === "jth-cmd-done" && e.data.cmd === "clear-cookies") {
                        window.removeEventListener("message", onDone);
                        setNonce(n => n + 1);
                      }
                    };
                    window.addEventListener("message", onDone);
                    window.postMessage({ type: "jth-cmd", cmd: "clear-cookies", domain: "tradingview.com" }, "*");
                    setTimeout(() => { window.removeEventListener("message", onDone); setNonce(n => n + 1); }, 1500);
                  }}
                  title="Seeing TradingView's 'Back before you know it' error on every page? That's a corrupted cookie jar. This clears your tradingview.com cookies through the helper (v2.2+) and reloads the frame — log in once afterwards and everything works again.">
            Repair session
          </button>
          {(() => {
            try {
              const v = document.documentElement.dataset.finvizHelperVersion;
              if (!v || parseFloat(v) < 2.3) {
                return <a className="fv-upd" href="/finviz-helper.zip" download
                          title="Helper v2.3 makes the TradingView LOGIN persist inside the embedded view (surgical rewrite of only TV's auth cookies — anti-abuse cookies stay untouched so the error-page corruption can't recur). Download, replace the folder's files, reload the extension at chrome://extensions.">update helper to v2.3</a>;
              }
            } catch (e) {}
            return null;
          })()}
          <a className="rr-btn fv-ext-link" href={src} target="_blank" rel="noopener noreferrer"
             title="Open the current chart in a full browser tab.">⧉</a>
          <span className="fv-sep" />
          {[["Supercharts", "/chart/", "The full TradingView chart app — your saved layouts load here."],
            ["Screener", "/screener/", "TradingView's stock screener."],
            ["Heatmap", "/heatmap/stock/", "Stock market heatmap."],
            ["Calendar", "/economic-calendar/", "Economic calendar."],
            ["News", "/news/", "TradingView news flow."]].map(([l, p, tip]) => (
            <button key={l} className="fv-chip" onClick={() => setSrc(TVIEW.url(p))} title={tip}>{l}</button>
          ))}
        </div>
        <iframe key={nonce} className="fv-frame" src={src} title="TradingView"
                referrerPolicy="no-referrer-when-downgrade" allow="clipboard-write; fullscreen" />
        {/* v4.94: this was three permanent lines of help under the chart, in a
            panel where the chart is the whole point. Same words, one line away.
            A <details> stays keyboard-reachable and findable by browser search
            — it is folded, not removed. */}
        <details className="panel-method fv-method">
          <summary title="If TradingView shows you logged out inside the frame while a normal tab is logged in, reload this tab once — the helper upgrades existing login cookies on install and as they change.">
            Asked to log in repeatedly?
          </summary>
          <div className="panel-method-body">
            Use &lsquo;Sign in ↗&rsquo; above once — it signs you in on a normal
            TradingView page, and the embedded view (helper v2.3+) picks the
            session up automatically. Layouts, indicators and alerts are your
            real account. Alerts fire server-side on TradingView regardless of
            where the chart is open.
          </div>
        </details>
      </div>
    );
  }

  return (
    <div className="card fv-card" style={{ marginBottom: "var(--row-gap)" }}>
      <div className="card-head">
        <div>
          <div className="kicker" title="TradingView blocks embedding via CSP frame-ancestors — the same one-time helper that unlocks Finviz also unlocks TradingView from v2.0.">
            tradingview · embedded view · helper v2.0 needed
          </div>
          <div className="card-title">Show TradingView inside this tab</div>
        </div>
      </div>
      <div className="fv-setup">
        {FINVIZ.isMobile() ? (
          <>
            <p>Mobile browsers don't support extensions, so the embedded view is desktop-only. Fastest route on this device:</p>
            <a className="rr-btn fv-main" href={TVIEW.chartUrl(ticker)} target="_blank" rel="noopener noreferrer">Open TradingView — {ticker}</a>
          </>
        ) : (
          <>
            <p><b>Already have the Finviz helper?</b> Just update it: <a className="fv-dl" href="/finviz-helper.zip" download>download the new zip</a>, replace the folder's files, and click ↻ reload on the extension at <code>chrome://extensions</code> — v2.0 adds TradingView.</p>
            <p>New here? Follow the same 4 steps shown on the Finviz tab.</p>
          </>
        )}
      </div>
    </div>
  );
}

// ── Finviz embedded view (v3.25) ───────────────────────────────────────────
// Finviz rendered INSIDE the dashboard. Requires the JerryTrade Finviz
// Helper — a tiny user-installed extension whose only capability is letting
// this dashboard embed finviz.com (Chrome's official declarativeNetRequest
// API; no data access, no other sites). With the helper present, the tab is
// a full-height live Finviz frame that follows the global ticker; without
// it, a clean setup panel with the download and honest platform notes.
function FinvizPanel({ ticker, onSwitchTicker, inWatchlist, onAddWatchlist,
                      watchlistSymbols, onResearch, onResearch1m, apiFetch }) {
  const [helper, setHelper] = useState(FINVIZ.helperPresent());
  const [follow, setFollow] = useState(FINVIZ.follow());
  const [base, setBase] = useState(FINVIZ.base().includes("elite") ? "elite" : "free");
  const [src, setSrc] = useState(() => FINVIZ.quoteUrl(ticker));
  const [nonce, setNonce] = useState(0);      // manual reload counter
  // Two-way sync bookkeeping: the symbol the FRAME is currently showing
  // (reported by the helper's ticker-sync script) and the current app ticker,
  // both as refs so the message handler never sees stale values.
  const frameSym = useRef(null);
  const tickerRef = useRef(ticker);
  tickerRef.current = ticker;
  const followRef = useRef(follow);
  followRef.current = follow;

  // App-intel badges for the active symbol: radar signal + juice score.
  // Radar is already polled app-wide by the alerts loop (sharedJson dedupes);
  // juice is fetched at a slow cadence only while this tab is mounted.
  const [radarHit, setRadarHit] = useState(null);
  const [juiceHit, setJuiceHit] = useState(null);
  useEffect(() => {
    if (!apiFetch) return undefined;
    let stop = false;
    const load = () => {
      sharedJson(apiFetch, "/api/radar", 20 * 1000).then(d => {
        if (stop || !d) return;
        const hit = [...(d.long || []), ...(d.short || [])].find(r => r.symbol === ticker);
        setRadarHit(hit ? { side: hit.side, score: hit.score } : null);
      }).catch(() => {});
      sharedJson(apiFetch, "/api/juice", 240 * 1000).then(d => {
        if (stop || !d) return;
        const hit = (d.rows || []).find(r => r.symbol === ticker);
        setJuiceHit(hit ? { score: hit.score, dte: hit.dte } : null);
      }).catch(() => {});
    };
    load();
    const t = setInterval(skipWhenHidden(load), 45 * 1000);
    return () => { stop = true; clearInterval(t); };
  }, [ticker]);

  // Frame -> app: helper v1.3 posts {type:'fvh-ticker', symbol} from inside
  // the embedded Finviz page whenever it lands on a quote page (i.e. you
  // clicked a stock). Validate origin + symbol, then drive the global
  // ticker. frameSym doubles as the reload-loop guard below.
  useEffect(() => {
    const onMsg = (e) => {
      if (!/^https:\/\/(elite\.)?finviz\.com$/.test(e.origin)) return;
      const d = e.data;
      if (!d || d.type !== "fvh-ticker" || typeof d.symbol !== "string") return;
      const sym = d.symbol.toUpperCase();
      if (!/^[A-Z0-9.\-]{1,10}$/.test(sym)) return;
      frameSym.current = sym;
      if (followRef.current && onSwitchTicker && sym !== tickerRef.current) {
        onSwitchTicker(sym);
      }
    };
    window.addEventListener("message", onMsg);
    return () => window.removeEventListener("message", onMsg);
  }, [onSwitchTicker]);

  // Helper detection: the extension announces via a DOM dataset flag +
  // event at document_start; poll briefly too in case we mounted first.
  useEffect(() => {
    if (helper) return undefined;
    const on = () => setHelper(true);
    window.addEventListener("finviz-helper-ready", on);
    let n = 0;
    const t = setInterval(() => {
      if (FINVIZ.helperPresent()) { setHelper(true); clearInterval(t); }
      if (++n > 20) clearInterval(t);
    }, 1500);
    return () => { window.removeEventListener("finviz-helper-ready", on); clearInterval(t); };
  }, [helper]);

  // App -> frame: navigate on ticker change — but NOT when the frame itself
  // just reported this symbol (that would reload the page the user is
  // already reading and reset their scroll).
  useEffect(() => {
    if (follow && ticker && ticker !== frameSym.current) setSrc(FINVIZ.quoteUrl(ticker));
  }, [ticker, follow, base]);

  const navChip = (label, path, tip) => (
    <button key={label} className="fv-chip" onClick={() => setSrc(FINVIZ.base() + path)} title={tip}>{label}</button>
  );
  const wlScreenerPath = (() => {
    const syms = (watchlistSymbols || []).slice(0, 100);
    return syms.length ? `/screener.ashx?v=111&t=${syms.join(",")}` : null;
  })();
  const toolbar = (
    <div className="fv-toolbar">
      <span className="fv-now" title="The frame follows the dashboard's globally selected ticker — and clicking a stock inside Finviz drives it back. Change the symbol anywhere and this view navigates with it.">
        {ticker}
      </span>
      {inWatchlist ? (
        <span className="fv-star on fv-star-static"
              title={`${ticker} is on your JerryTrade watchlist. This badge is NOT a button — removing a symbol wipes its tags, sector, notes and weekly flags, so removal only happens deliberately in Manage, never from here.`}>
          ★ on watchlist
        </span>
      ) : (onAddWatchlist && (
        <button className="fv-star" onClick={onAddWatchlist}
                title={`Add ${ticker} to your JerryTrade watchlist (scanned by the board, radar and juice from the next pass). Add-only — this control can never remove.`}>
          ☆ add to watchlist
        </button>
      ))}
      {radarHit && (
        <span className={`emx-chip ${radarHit.side === "long" ? "up" : "warn"}`}
              title={`The Reversal Radar has a live ${radarHit.side.toUpperCase()} signal on ${ticker} right now (score ${radarHit.score}/100). See the Scanners tab for the ticket.`}>
          radar {radarHit.side === "long" ? "▲" : "▼"}{radarHit.score}
        </span>
      )}
      {juiceHit && (
        <span className="emx-chip earn"
              title={`${ticker} is on the 0-3 DTE Premium Juice board (score ${juiceHit.score}, ${juiceHit.dte}d to expiry) — fat same-week premium. See the Friday tab for structures.`}>
          juice {juiceHit.score}
        </span>
      )}
      {onResearch && (
        <button className="rr-btn" onClick={() => onResearch(ticker)}
                title={`Jump to the Trade tab with ${ticker} loaded — chart, expected move, strikes, trade builder.`}>
          Trade →
        </button>
      )}
      {onResearch1m && (
        <button className="rr-btn" onClick={() => onResearch1m(ticker)}
                title={`Jump straight to the 1-minute chart for ${ticker} — VWAP bands, day levels, radar markers.`}>
          1-Min →
        </button>
      )}
      <CookieSetupChip />
      {(() => {
        try {
          const v = document.documentElement.dataset.finvizHelperVersion;
          if (!v || parseFloat(v) < 1.4) {
            return <a className="fv-upd" href="/finviz-helper.zip" download
                      title="A newer Site Helper is available (login persistence + theme toggle fixes). Download, replace the unzipped folder's files, then click the reload icon on the extension at chrome://extensions.">update helper</a>;
          }
        } catch (e) {}
        return null;
      })()}
    </div>
  );
  const toolbar2 = (
    <div className="fv-toolbar fv-row2">
      <button className={`pj-toggle ${follow ? "active" : ""}`}
              onClick={() => { FINVIZ.setFollow(!follow); setFollow(!follow); }}
              title="Two-way sync. ON: every symbol selected anywhere in the dashboard navigates this Finviz view — AND every stock you click inside Finviz (screener, maps, news) becomes the dashboard&#39;s active ticker, ready for research on any tab. OFF: browse Finviz freely with no effect either way.">
        Follow {follow ? "ON" : "OFF"}
      </button>
      <div className="seg" title="Elite = your paid real-time account at elite.finviz.com. Free = the public site.">
        {[["elite", "Elite"], ["free", "Free"]].map(([v, l]) => (
          <button key={v} className={base === v ? "active" : ""}
                  onClick={() => { FINVIZ.setBase(v); setBase(v); setSrc(FINVIZ.quoteUrl(ticker)); }}>{l}</button>
        ))}
      </div>
      <button className="rr-btn" onClick={() => setSrc(FINVIZ.quoteUrl(ticker))}
              title="Jump the frame back to the active ticker's quote page.">↺ {ticker}</button>
      <button className="rr-btn" onClick={() => setNonce(n => n + 1)}
              title="Hard-reload the embedded Finviz view.">Reload</button>
      <a className="rr-btn fv-ext-link" href={src} target="_blank" rel="noopener noreferrer"
         title="Open the current view in a full browser tab (useful for printing or very dense screener work).">⧉</a>
      <span className="fv-sep" />
      {navChip("Screener", "/screener.ashx", "Your Finviz screener — saved Elite presets included. (Clicking a result drives the app's ticker.)")}
      {navChip("Portfolio", "/portfolio.ashx", "Your Finviz portfolios and watchlists (account-synced).")}
      {navChip("Map", "/map.ashx?t=sec", "S&P 500 heat map by sector.")}
      {navChip("Earnings", "/calendar.ashx", "Economic & earnings calendar.")}
      {navChip("News", "/news.ashx", "Finviz market news and blogs.")}
      {wlScreenerPath && navChip("My watchlist", wlScreenerPath,
        `Open Finviz's screener filtered to YOUR JerryTrade watchlist symbols${(watchlistSymbols || []).length > 100 ? " (first 100 of " + watchlistSymbols.length + ")" : ""} — run Finviz's fundamental and technical columns over your own list, no re-typing.`)}
    </div>
  );

  if (helper) {
    return (
      <div className="card fv-card fv-live" style={{ marginBottom: "var(--row-gap)" }}>
        {toolbar}
        {toolbar2}
        <iframe key={nonce} className="fv-frame" src={src} title="Finviz"
                referrerPolicy="no-referrer-when-downgrade" allow="clipboard-write" />
        <details className="panel-method fv-method">
          <summary title="It's the real finviz.com, with your account.">Showing you logged out?</summary>
          <div className="panel-method-body">
            Log into Elite inside the frame once if prompted — it's the real
            finviz.com, so your account, screens and watchlists are all there.
            If a normal Finviz tab is logged in and this one isn't, your browser
            is isolating third-party cookies: either allow cookies for
            finviz.com in the browser's settings, or just log in right here —
            most browsers keep an in-frame login alive across visits.
          </div>
        </details>
      </div>
    );
  }

  // No helper: setup panel (desktop) / honest limitation note (mobile).
  return (
    <div className="card fv-card" style={{ marginBottom: "var(--row-gap)" }}>
      <div className="card-head">
        <div>
          <div className="kicker" title="Finviz sends X-Frame-Options: SAMEORIGIN — every browser refuses to render it inside another site, and no website can override that from its side. The one-time helper below is the official, user-consented way to grant YOUR browser that ability, scoped to this dashboard only.">
            finviz · embedded view · setup needed
          </div>
          <div className="card-title">Show Finviz inside this tab</div>
        </div>
      </div>
      {FINVIZ.isMobile() ? (
        <div className="fv-setup">
          <p>Mobile browsers don't support extensions, and Finviz itself blocks being displayed inside other sites — so the embedded view is desktop-only. On this device, the fastest route is Finviz directly:</p>
          <a className="rr-btn fv-main" href={FINVIZ.quoteUrl(ticker)} target="_blank" rel="noopener noreferrer">Open Finviz — {ticker}</a>
        </div>
      ) : (
        <div className="fv-setup">
          <p><b>One-time setup (~1 minute), Chrome / Edge / Brave:</b></p>
          <ol>
            <li><a className="fv-dl" href="/finviz-helper.zip" download title="A four-file extension: a rule that lets THIS dashboard embed finviz.com, and a one-line script that tells the dashboard it's installed. No data access, no other sites — the README inside explains every line.">Download the Finviz Helper</a> and unzip it.</li>
            <li>Open <code>chrome://extensions</code>, switch on <b>Developer mode</b> (top-right).</li>
            <li>Click <b>Load unpacked</b> and pick the unzipped <code>finviz-helper</code> folder.</li>
            <li>Come back here and reload — this panel becomes a live, full-height Finviz that follows every ticker you select.</li>
          </ol>
          <p className="fv-fineprint" title="Why is this needed? Finviz sends X-Frame-Options: SAMEORIGIN, which makes browsers refuse to render it inside any other website. The helper uses Chrome's official declarativeNetRequest API — installed and controlled by you — to permit exactly one thing: Finviz displayed inside this dashboard. Nothing is proxied or scraped; Finviz loads from Finviz with your own cookies, so your Elite login and account data work as normal.">
            Why a helper? Finviz blocks all embedding at the browser level; this is the official, user-consented way to allow it — for this dashboard only. Hover for the full story.
          </p>
        </div>
      )}
    </div>
  );
}



// ─────────────────────────────────────────────────────────────────────────
// Big Money Map (v5.33). Jerry upgraded Unusual Whales to API Basic and
// asked what it could do that the app did not. This card reads what the
// plan unlocked for one ticker: the gamma levels dealers hedge around,
// max pain, the dark pool's busiest prices, what opened overnight,
// whether premium is rich, and what insiders and Congress did. Every
// section is one plain sentence first; the numbers sit under it.
// ─────────────────────────────────────────────────────────────────────────
const MM_MISSING = {
  gex_levels: "gamma levels", max_pain: "max pain", darkpool_levels: "dark pool levels",
  variance_risk_premium: "implied vs realized", oi_change: "overnight open interest",
  insider_transactions: "insider trades", congress_trades: "Congress trades",
  fda_calendar: "FDA calendar", short_interest: "short interest", earnings_history: "earnings history",
  oi_per_strike: "open interest by strike", seasonality_monthly: "seasonality",
};
const mmPx = (v) => (v == null ? "—" : `$${Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
const mmMoney = (v) => {
  if (v == null || !isFinite(v)) return "—";
  const a = Math.abs(v);
  return a >= 1e9 ? `$${(a / 1e9).toFixed(1)}B` : a >= 1e6 ? `$${(a / 1e6).toFixed(1)}M`
    : a >= 1e3 ? `$${Math.round(a / 1e3)}K` : `$${Math.round(a)}`;
};
const mmPct = (v) => (v == null ? "" : `${v > 0 ? "+" : ""}${Number(v).toFixed(1)}%`);
const mmDay = (iso) => {
  if (!iso) return "";
  const d = new Date(`${iso}T12:00:00`);
  return isNaN(d) ? iso : d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
};

function MoneyMapCard({ ticker, currentPrice, apiFetch, uwHealth }) {
  const [map, setMap] = useState(null);
  const [error, setError] = useState(null);
  const [loadedAt, setLoadedAt] = useState(null);
  const priceRef = React.useRef(currentPrice);
  priceRef.current = currentPrice;
  useEffect(() => { setMap(null); setError(null); setLoadedAt(null); }, [ticker]);
  useEffect(() => {
    if (!ticker || !uwHealth?.connected) return;
    let cancelled = false;
    const load = async () => {
      try {
        const url = `/api/uw/money_map?symbol=${encodeURIComponent(ticker)}`
                  + (priceRef.current ? `&price=${priceRef.current}` : "");
        const r = await apiFetch(url);
        const j = await r.json();
        if (cancelled) return;
        if (j.error) setError(j.error);
        else if (j.data) { setMap(j.data); setError(null); setLoadedAt(new Date()); }
      } catch (e) {
        if (!cancelled) setError(String(e.message || e));
      }
    };
    load();
    // Gamma levels refresh about once a minute on UW's side; the filings
    // and overnight OI once a day. A minute costs seven cached calls.
    const id = setInterval(skipWhenHidden(load), 60000);
    return () => { cancelled = true; clearInterval(id); };
  }, [ticker, uwHealth?.connected]);

  if (!uwHealth?.configured) return null;
  const head = (
    <div className="card-head">
      <div>
        <div className="kicker">Unusual Whales · where the big money sits</div>
        <div className="card-title">Big Money Map · {ticker}</div>
      </div>
    </div>
  );
  if (!uwHealth?.connected) {
    return <div className="card mm-card">{head}
      <CardNote kind="error">Can't reach Unusual Whales right now. The map comes back when the connection does.</CardNote></div>;
  }
  if (!map) {
    return <div className="card mm-card">{head}
      {error ? <CardNote kind="error">{error}</CardNote> : <CardNote kind="loading">Reading the levels…</CardNote>}</div>;
  }
  const spot = map.spot;
  const above = (map.levels || []).filter(l => spot == null || l.price > spot);
  const below = (map.levels || []).filter(l => spot != null && l.price <= spot);
  const lvRow = (l, i) => (
    <li key={`${l.kind}-${l.price}-${i}`} className={`mm-lv mm-k-${l.kind}`}>
      <span className="mm-px">{mmPx(l.price)}</span>
      <span className="mm-name">{l.label}</span>
      <span className={`mm-dist ${l.side || ""}`}>{mmPct(l.pct)}</span>
      <span className="mm-why">{l.meaning}</span>
    </li>
  );
  const prem = map.premium;
  const ins = map.insiders;
  const cong = map.congress;
  const missing = (map.missing || []).map(k => MM_MISSING[k] || k);
  return (
    <div className="card mm-card">
      {head}
      {/* A failed refresh after a good load says so, with the time of the
          answer still on screen: gamma levels go stale in minutes (Codex, #420). */}
      {error ? (
        <p className="mm-stale">
          Couldn't refresh ({error}). Showing the answer from {loadedAt
            ? loadedAt.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : "earlier"}.
        </p>
      ) : null}
      {/* v5.36 — warnings first: an FDA decision ahead, or squeeze risk. */}
      {(map.fda || []).length || (map.squeeze && map.squeeze.level !== "low") ? (
        <section className="mm-sec mm-warns">
          {(map.fda || []).slice(0, 3).map((e, i) => (
            <div key={`fda-${i}`} className="mm-warn mm-warn-high">
              <b>⚠ FDA</b> {e.text} A decision can move the stock 40% overnight.
            </div>
          ))}
          {map.squeeze && map.squeeze.level !== "low" ? (
            <div className={`mm-warn mm-warn-${map.squeeze.level}`}><b>⚠ Squeeze</b> {map.squeeze.text}</div>
          ) : null}
        </section>
      ) : null}
      {map.regime ? (
        <div className={`mm-regime mm-${map.regime.state}`}>
          <b>{map.regime.state === "calm" ? "Calm tape" : "Wild tape"}</b> {map.regime.text}
        </div>
      ) : null}

      {(map.levels || []).length ? (
        <section className="mm-sec">
          <div className="mm-h">Price levels that matter</div>
          <ul className="mm-ladder">
            {above.map(lvRow)}
            {spot != null ? (
              <li className="mm-lv mm-now">
                <span className="mm-px">{mmPx(spot)}</span>
                <span className="mm-name">Price now</span>
                <span className="mm-dist"></span>
                <span className="mm-why"></span>
              </li>
            ) : null}
            {below.map(lvRow)}
          </ul>
          {(map.seller || []).length ? (
            <ul className="mm-seller">
              {map.seller.map(s => <li key={s.side} className={`mm-sell-${s.side}`}>{s.text}</li>)}
            </ul>
          ) : null}
        </section>
      ) : null}

      {prem ? (
        <section className="mm-sec">
          <div className="mm-h">Is premium worth selling?</div>
          <div className={`mm-verdict mm-${prem.state}`}>
            <b>{prem.state === "rich" ? "RICH" : prem.state === "thin" ? "THIN" : "FAIR"}</b>
            <span>{prem.text}</span>
          </div>
        </section>
      ) : null}

      {map.earnings ? (
        <section className="mm-sec">
          <div className="mm-h">Earnings: expected vs actual moves</div>
          <div className={`mm-verdict mm-earn-${map.earnings.state}`}>
            <b>{map.earnings.state === "under" ? "UNDERPRICED" : map.earnings.state === "over" ? "OVERPRICED" : "FAIR"}</b>
            <span>{map.earnings.text}</span>
          </div>
        </section>
      ) : null}

      {map.seasonality ? (
        <section className="mm-sec">
          <div className="mm-h">Seasonality</div>
          <div className="mm-verdict"><span>{map.seasonality.text}</span></div>
        </section>
      ) : null}

      {(map.opened || []).length ? (
        <section className="mm-sec">
          <div className="mm-h">New positions opened since yesterday</div>
          <ul className="mm-list">
            {map.opened.map(o => (
              <li key={o.symbol}>
                <span className={`mm-lean ${o.lean || "none"}`}>
                  {o.lean === "bullish" ? "▲ Bullish" : o.lean === "bearish" ? "▼ Bearish" : "• Mixed"}
                </span>
                <span>{o.text}</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {ins ? (
        <section className="mm-sec">
          <div className="mm-h">Insiders</div>
          <div className={`mm-verdict mm-ins-${ins.state}`}><span>{ins.text}</span></div>
          {(ins.recent || []).length ? (
            <ul className="mm-list mm-small">
              {ins.recent.map((x, i) => (
                <li key={i}>
                  <span className={`mm-lean ${x.sell ? "bearish" : "bullish"}`}>{x.sell ? "Sold" : "Bought"}</span>
                  <span>{x.title ? `${x.title} ` : ""}{x.name} · {mmMoney(x.value)} · {mmDay(x.date)}{x.planned ? " · pre-planned" : ""}</span>
                </li>
              ))}
            </ul>
          ) : null}
        </section>
      ) : null}

      {cong ? (
        <section className="mm-sec">
          <div className="mm-h">Congress</div>
          <div className="mm-verdict"><span>{cong.text}</span></div>
        </section>
      ) : null}

      {missing.length ? (
        <p className="mm-missing">Not available right now: {missing.join(", ")}.</p>
      ) : null}
    </div>
  );
}


// v5.36 — the walls into Friday, on the Friday screen: where the most
// open contracts sit either side of the price, max pain and the gamma
// magnet. Same answer as the Big Money Map (one cached route), cut down
// to what pins a stock into expiry.
const FW_KINDS = ["fri_call", "call_wall", "gamma_magnet", "max_pain", "put_wall", "fri_put"];
function FridayWallsCard({ ticker, currentPrice, apiFetch, uwHealth }) {
  const [map, setMap] = useState(null);
  const [error, setError] = useState(null);
  // The latest price via a ref, and a refetch the moment the first price
  // arrives: without one the walls cannot be placed either side of it,
  // and a card mounted before the quote stayed empty (Codex, #423).
  const priceRef = React.useRef(currentPrice);
  priceRef.current = currentPrice;
  const hasPrice = currentPrice != null && currentPrice > 0;
  useEffect(() => { setMap(null); setError(null); }, [ticker]);
  useEffect(() => {
    if (!ticker || !uwHealth?.connected) return;
    let cancelled = false;
    const load = async () => {
      try {
        const r = await apiFetch(`/api/uw/friday_walls?symbol=${encodeURIComponent(ticker)}`
                                 + (priceRef.current ? `&price=${priceRef.current}` : ""));
        const j = await r.json();
        if (cancelled) return;
        if (j.error) setError(j.error); else if (j.data) { setMap(j.data); setError(null); }
      } catch (e) { if (!cancelled) setError(String(e.message || e)); }
    };
    load();
    const id = setInterval(skipWhenHidden(load), 60000);
    return () => { cancelled = true; clearInterval(id); };
  }, [ticker, uwHealth?.connected, hasPrice]);
  if (!uwHealth?.configured) return null;
  const lv = ((map && map.levels) || []).filter(l => FW_KINDS.includes(l.kind));
  const spot = map && map.spot;
  return (
    <div className="card mm-card fw-card">
      <div className="card-head">
        <div>
          <div className="kicker">Unusual Whales · into the {map && map.expiry ? mmDay(map.expiry) : "Friday"} expiry</div>
          <div className="card-title">Friday walls · {ticker}</div>
        </div>
      </div>
      {error && !map ? <CardNote kind="error">{error}</CardNote> : null}
      {!map && !error ? <CardNote kind="loading">Reading open interest…</CardNote> : null}
      {map && !lv.length ? <p className="mm-missing">No walls came back for {ticker}{map.has_weekly === false ? `: no options expiring ${mmDay(map.expiry)} carry open interest` : ""}.</p> : null}
      {lv.length ? (
        <ul className="mm-ladder">
          {lv.filter(l => spot == null || l.price > spot).map((l, i) => (
            <li key={`a${i}`} className={`mm-lv mm-k-${l.kind}`}>
              <span className="mm-px">{mmPx(l.price)}</span><span className="mm-name">{l.label}</span>
              <span className="mm-dist">{mmPct(l.pct)}</span><span className="mm-why">{l.meaning}</span>
            </li>
          ))}
          {spot != null ? (
            <li className="mm-lv mm-now"><span className="mm-px">{mmPx(spot)}</span>
              <span className="mm-name">Price now</span><span className="mm-dist"></span><span className="mm-why"></span></li>
          ) : null}
          {lv.filter(l => spot != null && l.price <= spot).map((l, i) => (
            <li key={`b${i}`} className={`mm-lv mm-k-${l.kind}`}>
              <span className="mm-px">{mmPx(l.price)}</span><span className="mm-name">{l.label}</span>
              <span className="mm-dist">{mmPct(l.pct)}</span><span className="mm-why">{l.meaning}</span>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

// ── When to sell (v5.37) ───────────────────────────────────────────────────
// trigger_sell.py's answer for this week, computed with the ticker page
// (payload.whenToSell): wait for the trigger, sell now, sell the tap, or
// skip. The trigger comes from Jerry's regime table: last week's move picks
// the row. Money is shown per contract (100 shares).
const WTS_TONE = { wait: "wts-wait", sell_now: "wts-sell", sell_at_trigger: "wts-sell", skip: "wts-skip" };
function wtsPct(v, dp = 1) { return v == null ? "—" : `${v >= 0 ? "+" : ""}${(v * 100).toFixed(dp)}%`; }
function wtsUsd(v) { return v == null ? "—" : `$${Number(v).toFixed(2)}`; }
function wtsContract(v) {
  if (v == null) return "—";
  const n = Math.round(v * 100);
  return `${n < 0 ? "-" : ""}$${Math.abs(n).toLocaleString()}`;
}
function wtsDay(iso) {
  if (!iso) return "";
  const d = new Date(`${String(iso).slice(0, 10)}T12:00:00`);
  return d.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
}
function WhenToSellCard({ ticker, plan, planTicker, currentPrice }) {
  if (!ticker) return null;
  const same = String(planTicker || "").toUpperCase() === String(ticker).toUpperCase();
  const mine = plan && same ? plan : null;
  if (!mine) {
    return (
      <div className="card wts-card">
        <div className="card-head"><div>
          <div className="kicker">Your trigger system</div>
          <div className="card-title">When to sell · {ticker}</div>
        </div></div>
        {same ? <CardNote kind="empty">Could not work out this week's trigger for {ticker} right now.</CardNote>
              : <CardNote kind="loading">Working out this week's trigger…</CardNote>}
      </div>
    );
  }
  const p = mine;
  const reg = p.regime || {};
  const spot = currentPrice != null && currentPrice > 0 ? currentPrice : p.spot;
  const toGo = p.trigger_price && spot ? p.trigger_price / spot - 1 : null;
  const tap = p.tap || {};
  const now = p.now || {}, wait = p.wait || {};
  const kicker = p.weekend ? `Your trigger system · Monday plan for the week of ${wtsDay(p.decision_day)}`
                           : `Your trigger system · expiry ${wtsDay(p.expiry)}`;
  return (
    <div className="card wts-card">
      <div className="card-head"><div>
        <div className="kicker">{kicker}</div>
        <div className="card-title">When to sell · {ticker}</div>
      </div></div>
      {p.trigger_price == null ? (
        <CardNote kind="empty">{p.reason || "Not enough history to set a trigger for this stock."}</CardNote>
      ) : (<>
        <div className={`wts-verdict ${WTS_TONE[p.action] || ""}`}>
          <b>{p.headline || "No answer"}</b>
          {p.monday_rule ? <span className="wts-rule">No Monday sales: re-check Tuesday</span> : null}
        </div>
        <div className="wts-trigger">
          <div className="wts-big">
            <span className="wts-label">Trigger</span>
            <span className="wts-px">{wtsUsd(p.trigger_price)}</span>
            <span className="wts-pct">{wtsPct(p.trigger_pct)} from Friday's {wtsUsd(p.anchor)}</span>
          </div>
          <div className="wts-where">
            {tap.tapped
              ? (tap.at_spot ? <>Price {wtsUsd(spot)} is at the trigger now.</>
                             : <>Tapped {tap.first_seen ? wtsDay(tap.first_seen) : "earlier this week"}; price is {wtsUsd(spot)} now.</>)
              : toGo != null && toGo <= 0
                ? <>Price {wtsUsd(spot)} is past the trigger now: reload to price the sale.</>
                : <>Price {wtsUsd(spot)} needs <b>{wtsPct(toGo)}</b> more to reach it.</>}
          </div>
        </div>
        <p className="wts-why">
          {reg.on
            ? <>Last week closed <b>{wtsPct(reg.prior_week_pct / 100)}</b>, so this week uses row <b>{reg.quintile} of 5</b> of your table
                {reg.unconditional != null ? <> (normally {wtsPct(reg.unconditional)})</> : null}.
                {reg.basis === "quintile" ? ` Odds below come from the ${reg.weeks} past weeks that started like this one.`
                                          : ` Only ${reg.weeks} past weeks started like this one, so the odds use all weeks.`}</>
            : reg.why === "no_quintiles"
              ? <>Your table has one trigger for this stock, not one per row, so that is the trigger.</>
              : <>{reg.why === "no_last_week" ? "Last week's move could not be read (a missing or short week)"
                   : reg.why === "no_table" ? "No regime table is loaded"
                   : reg.why === "not_in_table" ? "This stock is not in your table"
                   : "The table could not answer for this stock"}, so the trigger is the 70th percentile of its own weekly highs over the last year ({p.weeks} weeks).</>}
        </p>
        <div className="wts-pair">
          <div className="wts-opt">
            <div className="wts-h">Sell now</div>
            <div className="wts-line">{now.delta != null ? `${now.delta.toFixed(2)}-delta` : ""} call, strike <b>{wtsUsd(now.strike)}</b></div>
            <div className="wts-line">Credit about <b>{wtsContract(now.credit)}</b> a contract</div>
            <div className="wts-line wts-ev">Average on past weeks: <b>{wtsContract(now.ev)}</b></div>
          </div>
          <div className="wts-opt">
            <div className="wts-h">{tap.tapped ? "Sell the tap" : "Wait for the trigger"}</div>
            <div className="wts-line">{wait.delta != null ? `${wait.delta.toFixed(2)}-delta` : ""} call, strike <b>{wtsUsd(wait.strike)}</b></div>
            <div className="wts-line">Credit about <b>{wtsContract(wait.credit)}</b> a contract</div>
            {!tap.tapped && wait.p_hit != null
              ? (wait.p_hit === 0 && !wait.tap_weeks
                  ? <div className="wts-line">Never reached in past weeks like this</div>
                  : <div className="wts-line">Trigger reached in <b>{Math.round(wait.p_hit * 100)}%</b> of weeks like this</div>)
              : null}
            <div className="wts-line wts-ev">Average on past weeks{tap.tapped ? "" : ", misses included"}: <b>{wtsContract(wait.ev)}</b></div>
          </div>
        </div>
        {p.trigger_too_far ? <p className="wts-note wts-note-warn">{p.note || "Waiting cost more time value than it gained two weeks running: the trigger is too far out for this stock."}</p> : null}
        {p.delta && p.delta.capped
          ? <p className="wts-note">Delta held at {Number(p.delta.adaptive).toFixed(2)} (at the money): in past weeks {reg.on ? "like this one" : "for this stock"}, a stretched tap did not pull back harder, so a deeper call is not earned yet.</p>
          : null}
        {p.iv_source === "realized" ? <p className="wts-note">No option IV came back, so prices use the stock's realized volatility.</p> : null}
        {p.reason && (!p.ok || p.action === "skip")
          ? <p className="wts-reason">{p.reason.charAt(0).toUpperCase() + p.reason.slice(1)}.</p> : null}
        {p.table && p.table_as_of ? <p className="wts-foot">Regime table as of {p.table_as_of}.</p> : null}
      </>)}
    </div>
  );
}

// ── Debt & rates (v5.39) ───────────────────────────────────────────────────
// Jerry: rates are rising and the companies with the most debt are selling
// off, while the smart money shorts them with tools like the Bloomberg
// terminal. This card is that view for one stock: what it owes against what
// it earns, the cash it burns, when its debt comes due (from its own annual
// report), what its interest costs, how heavily it is shorted, and how it has
// moved when the 10-year yield rose. /api/debt?symbol= (debt_risk.py).
const DR_TONE = { High: "dr-high", Elevated: "dr-elev", Low: "dr-low" };
function drMoney(v, ccy) {
  if (v == null || !isFinite(v)) return "—";
  const a = Math.abs(v), c = !ccy || ccy === "USD" ? "$" : `${ccy} `;
  const s = a >= 1e12 ? `${(a / 1e12).toFixed(1)}T` : a >= 1e9 ? `${(a / 1e9).toFixed(1)}B`
    : a >= 1e6 ? `${Math.round(a / 1e6)}M` : `${Math.round(a).toLocaleString()}`;
  return `${v < 0 ? "-" : ""}${c}${s}`;
}
function drDate(iso) {
  if (!iso) return "";
  return new Date(`${String(iso).slice(0, 10)}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}
function DebtRatesCard({ ticker, apiFetch }) {
  const [d, setD] = useState(null);
  const [err, setErr] = useState(null);
  const [si, setSi] = useState(null);
  useEffect(() => {
    if (!ticker) return undefined;
    let cancelled = false;
    setSi(null);
    (async () => {
      try {
        const r = await apiFetch(`/api/short_trend?symbol=${encodeURIComponent(ticker)}`);
        const j = await r.json();
        if (!cancelled && j && j.trend) setSi(j);
      } catch (e) { /* the section simply stays away */ }
    })();
    return () => { cancelled = true; };
  }, [ticker]);
  useEffect(() => {
    if (!ticker) return undefined;
    let cancelled = false;
    setD(null); setErr(null);
    (async () => {
      try {
        const r = await apiFetch(`/api/debt?symbol=${encodeURIComponent(ticker)}`);
        const j = await r.json();
        if (cancelled) return;
        if (j && j.ok) setD(j); else setErr((j && j.error) || "No answer");
      } catch (e) { if (!cancelled) setErr(String(e.message || e)); }
    })();
    return () => { cancelled = true; };
  }, [ticker]);
  if (!ticker) return null;
  const sc = (d && d.screen) || {};
  const ccy = sc.debt_ccy;
  // the filings' figures (interest, the maturity schedule) are in dollars
  // whatever currency the company reports its balance sheet in (Codex, #428)
  const fccy = (d && d.filing_ccy) || "USD";
  const rates = d && d.rates;
  const mat = d && d.maturities;
  const maxB = mat ? Math.max(1, ...mat.buckets.map(b => b.value || 0)) : 1;
  const reasons = d ? [...(sc.debt_reasons || []), ...(d.filing_flags || [])] : [];
  const kicker = rates && rates.now != null
    ? `Debt & rates · 10-year yield ${rates.now.toFixed(2)}%${rates.change_1m != null ? ` (${rates.change_1m >= 0 ? "+" : ""}${rates.change_1m.toFixed(2)}% in a month)` : ""}`
    : "Debt & rates";
  return (
    <div className="card dr-card">
      <div className="card-head"><div>
        <div className="kicker">{kicker}</div>
        <div className="card-title">Debt & rates · {ticker}</div>
      </div></div>
      {err && !d ? <CardNote kind="error">{err}</CardNote> : null}
      {!d && !err ? <CardNote kind="loading">Reading the balance sheet…</CardNote> : null}
      {d ? (<>
        <div className={`dr-verdict ${DR_TONE[sc.debt_risk] || ""}`}>
          <b>{sc.debt_risk ? `Debt risk: ${sc.debt_risk}` : "Debt risk: not rated"}</b>
          {sc.rate_move != null
            ? <span className="dr-rate">Moves <b>{sc.rate_move > 0 ? "+" : ""}{sc.rate_move.toFixed(1)}%</b> for each +0.10% in the 10-year yield (last six months)</span>
            : null}
        </div>
        <div className="dr-grid">
          <div className="dr-stat"><span className="dr-k">Total debt</span>
            <span className="dr-v">{drMoney(sc.debt_total, ccy)}</span>
            <span className="dr-s">cash {drMoney(sc.debt_cash, ccy)}</span></div>
          <div className="dr-stat"><span className="dr-k">Debt / EBITDA</span>
            <span className="dr-v">{sc.net_debt != null && sc.net_debt <= 0 ? "net cash"
              : sc.ebitda != null && sc.ebitda <= 0 ? "no profit"
              : sc.net_debt_ebitda != null ? `${sc.net_debt_ebitda.toFixed(1)}x` : "—"}</span>
            <span className="dr-s">years of operating profit to repay</span></div>
          <div className="dr-stat"><span className="dr-k">Debt vs company value</span>
            <span className="dr-v">{sc.debt_to_mcap != null ? `${Math.round(sc.debt_to_mcap * 100)}%` : "—"}</span>
            <span className="dr-s">of its market value</span></div>
          <div className="dr-stat"><span className="dr-k">Free cash flow</span>
            <span className={`dr-v ${sc.fcf != null && sc.fcf < 0 ? "down" : ""}`}>{drMoney(sc.fcf, ccy)}</span>
            <span className="dr-s">{sc.fcf != null && sc.fcf < 0 ? "burning cash, last year" : "last year"}</span></div>
          <div className="dr-stat"><span className="dr-k">Interest, last 12 months</span>
            <span className="dr-v">{d.interest ? drMoney(d.interest.value, fccy) : "—"}</span>
            <span className="dr-s">{d.avg_rate != null ? `about ${d.avg_rate.toFixed(1)}% on its debt` : "not reported separately"}</span></div>
          <div className="dr-stat"><span className="dr-k">Interest cover</span>
            <span className={`dr-v ${(d.coverage != null && d.coverage < 3) || (d.interest && d.operating_income != null && d.operating_income <= 0) ? "down" : ""}`}>
              {d.coverage != null ? `${d.coverage.toFixed(1)}x` : d.interest && d.operating_income != null && d.operating_income <= 0 ? "loss" : "—"}</span>
            <span className="dr-s">operating profit ÷ interest</span></div>
          <div className="dr-stat"><span className="dr-k">Sold short</span>
            <span className="dr-v">{sc.short_pct != null ? `${sc.short_pct.toFixed(1)}%` : "—"}</span>
            <span className="dr-s">{sc.short_chg != null ? `${sc.short_chg > 0 ? "+" : ""}${Math.round(sc.short_chg)}% vs a month ago` : "of the float"}</span></div>
        </div>
        {mat ? (
          <div className="dr-wall">
            <div className="dr-wall-h">When its debt comes due
              <span className="dr-wall-sub">{mat.due_2y != null ? ` · ${drMoney(mat.due_2y, fccy)} within two years` : ""}{mat.due_2y != null && mat.due_2y_share != null ? ` (${Math.round(mat.due_2y_share * 100)}%)` : ""} · annual report, {drDate(mat.as_of)}</span></div>
            <ul className="dr-bars">
              {mat.buckets.map((b, i) => (
                <li key={b.label} className={`dr-bar-row${i < 2 ? " soon" : ""}`}
                    title={`${b.label}: ${drMoney(b.value, fccy)}${i < 2 ? " (refinanced at today's rates if not repaid)" : ""}`}>
                  <span className="dr-bar-l">{b.label}{i < 2 ? <em> · soon</em> : null}</span>
                  <span className="dr-bar-track"><span className="dr-bar-fill" style={{ width: `${Math.max(0, (b.value || 0) / maxB * 100)}%` }} /></span>
                  <span className="dr-bar-v">{drMoney(b.value, fccy)}</span>
                </li>
              ))}
            </ul>
          </div>
        ) : <p className="dr-note">No debt schedule in its SEC filings (a fund, a foreign filer, or it does not tag one).</p>}
        {si && si.trend ? (() => {
          const t = si.trend, pts = t.points || [];
          const maxS = Math.max(1, ...pts.map(p => p.short || 0));
          const live = (si.symbol_alerts || []).find(a => a.settlement === t.settlement);
          return (
            <div className="dr-wall dr-si">
              <div className="dr-wall-h">Short interest, last {pts.length} FINRA reports
                <span className="dr-wall-sub"> · {t.change_pct > 0 ? "+" : ""}{t.change_pct}% in the latest
                  {t.rises >= 2 ? `, up ${t.rises} reports in a row (${t.run_pct > 0 ? "+" : ""}${t.run_pct}%)` : ""}
                  {t.days_to_cover != null ? ` · ${t.days_to_cover} days to cover` : ""}</span></div>
              {live ? <p className="dr-si-alert">{live.text}</p> : null}
              <ul className="dr-bars">
                {pts.map((p, i) => {
                  const prev = i ? pts[i - 1].short : null;
                  const ch = prev ? (p.short / prev - 1) * 100 : null;
                  return (
                    <li key={p.settlement} className={`dr-bar-row${ch != null && ch > 0 ? " rise" : ""}`}
                        title={`${drDate(p.settlement)}: ${(p.short / 1e6).toFixed(1)}M shares short${ch != null ? ` (${ch > 0 ? "+" : ""}${ch.toFixed(1)}%)` : ""}`}>
                      <span className="dr-bar-l">{drDate(p.settlement)}</span>
                      <span className="dr-bar-track"><span className="dr-bar-fill" style={{ width: `${p.short / maxS * 100}%` }} /></span>
                      <span className="dr-bar-v">{(p.short / 1e6).toFixed(1)}M{ch != null ? <em> {ch > 0 ? "+" : ""}{Math.round(ch)}%</em> : null}</span>
                    </li>);
                })}
              </ul>
            </div>);
        })() : null}
        {reasons.length ? <ul className="dr-why">{reasons.map((t, i) => <li key={i}>{t}</li>)}</ul> : null}
        <p className="dr-foot">Debt, cash, EBITDA, cash flow and short interest: the company profile (Yahoo).
          Schedule and interest: its SEC filings. Rate move: daily changes against the 10-year Treasury yield (FRED). Short interest trend: FINRA's twice-monthly reports.
          {d.on_watchlist ? "" : " Not on your watchlist, so worked out just now."}</p>
      </>) : null}
    </div>
  );
}

const _memo = React.memo;
Object.assign(window, { TickerLogo, CardNote, MarketBreadthCard: _memo(MarketBreadthCard),
  FridayCard: _memo(FridayCard),
  WeeklySellSetupCard: _memo(WeeklySellSetupCard),
  PremiumJuiceCard: _memo(PremiumJuiceCard),
  FinvizPanel: _memo(FinvizPanel),
  TVPanel: _memo(TVPanel),
  UWPanel: _memo(UWPanel),
  ValuationCard: _memo(ValuationCard), CreditRiskCard: _memo(CreditRiskCard),
  PerfectionCard: _memo(PerfectionCard),
  ExpectedMoveCard: _memo(ExpectedMoveCard),
  ReversalRadarCard: _memo(ReversalRadarCard), RadarReportCard: _memo(RadarReportCard),
  RadarAlerts: _memo(RadarAlerts),
  OpenReversalCard: _memo(OpenReversalCard), ReversalAlerts: _memo(ReversalAlerts),
  CommandPalette, ShortcutsSheet,
  MarketContextBar: _memo(MarketContextBar), OpportunityRibbon: _memo(OpportunityRibbon),
  PicksJournalCard: _memo(PicksJournalCard),
  VolSkewCard: _memo(VolSkewCard), WatchlistTableCard: _memo(WatchlistTableCard),
  AnalystBoardCard: _memo(AnalystBoardCard), MoversCard: _memo(MoversCard),
  TrendCard: _memo(TrendCard), IVRankCard: _memo(IVRankCard),
  PlaybookCard: _memo(PlaybookCard),
  RangeEdgeScanCard: _memo(RangeEdgeScanCard),
  WatchlistAlertsCard: _memo(WatchlistAlertsCard), TabBar, TabPanel, WeatherBadge,
  SWSTPanel: _memo(SWSTPanel), HelperDownloadChip,
  LevelRepriceCard: _memo(LevelRepriceCard), WinRateCard: _memo(WinRateCard),
  EarningsCrushCard: _memo(EarningsCrushCard),
  PushSettingsCard: _memo(PushSettingsCard), BrokerImportCard: _memo(BrokerImportCard),
  StrategyReferenceCard: _memo(StrategyReferenceCard), WatchlistManager, QuickAddRow,
  WatchlistRow, FlashOnChange, SortableTh, PercentCalc: _memo(PercentCalc),
  RollManagerCard: _memo(RollManagerCard),
  FlowScoreCard: _memo(FlowScoreCard), MoneyMapCard: _memo(MoneyMapCard), FridayWallsCard: _memo(FridayWallsCard), WhenToSellCard: _memo(WhenToSellCard), DebtRatesCard: _memo(DebtRatesCard), PullbackBacktest,
  TradeBuilderCard: _memo(TradeBuilderCard), AnalystCard: _memo(AnalystCard),
  PullbackProfileCard: _memo(PullbackProfileCard), BasingCard: _memo(BasingCard),
  Recommendation, RecommendationPair, StrategyCard: _memo(StrategyCard),
  PositionsCard: _memo(PositionsCard), AddPositionForm,
  MarketCalendarCard: _memo(MarketCalendarCard), NewsTicker: _memo(NewsTicker),
  WatchlistAnalystCard: _memo(WatchlistAnalystCard), StockProfileCard: _memo(StockProfileCard),
  NewsHub: _memo(NewsHub), SchwabReconnect: _memo(SchwabReconnect),
  WatchlistStreaksCard: _memo(WatchlistStreaksCard),
  ExtremeRail: _memo(ExtremeRail), HighLowCard: _memo(HighLowCard),
  MarketOverview: _memo(MarketOverview), MarketPosture: _memo(MarketPosture) });

// ── Weekly Option Selling Setup (v3.48) ─────────────────────────────────────
// Compact glance panel under Weekly Returns History: where does THIS week sit
// between the selected period's worst weekly low and best weekly high, and
// what does the currently selected weekly put/call look like from here.
// Data rules (per spec): premiums/IV/greeks come from the live Schwab chain;
// when the chain's greeks are backfilled (delta_est/theta_est flags from the
// backend, or an invalid value) the panel falls back to Black-Scholes FROM THE
// CHAIN'S OWN IV and labels it est.; breach rates come from the displayed
// weekly history; expected move = the chain's own ATM straddle to the selected
// Friday (emBand from the EM engine wins when present). Anything missing
// renders "Data unavailable" — nothing is manufactured.
function _wosCdf(x) {
  // Abramowitz-Stegun normal CDF (no Math.erf in older engines)
  const t = 1 / (1 + 0.2316419 * Math.abs(x));
  const d = 0.3989423 * Math.exp(-x * x / 2);
  let p = d * t * (0.3193815 + t * (-0.3565638 + t * (1.781478 + t * (-1.821256 + t * 1.330274))));
  return x > 0 ? 1 - p : p;
}
function _wosGreeks(spot, strike, ivPct, dteDays, side) {
  const iv = ivPct > 3 ? ivPct / 100 : ivPct;          // chain iv may be 0.42 or 42
  if (!spot || !strike || !iv || iv <= 0 || dteDays == null) return null;
  const T = Math.max(0.5, dteDays) / 365, r = 0.04;
  const d1 = (Math.log(spot / strike) + (r + iv * iv / 2) * T) / (iv * Math.sqrt(T));
  const d2 = d1 - iv * Math.sqrt(T);
  const delta = side === "put" ? _wosCdf(d1) - 1 : _wosCdf(d1);
  const pdf = Math.exp(-d1 * d1 / 2) / Math.sqrt(2 * Math.PI);
  const theta = (-(spot * pdf * iv) / (2 * Math.sqrt(T))
    + (side === "put" ? r * strike * Math.exp(-r * T) * _wosCdf(-d2)
                      : -r * strike * Math.exp(-r * T) * _wosCdf(d2))) / 365;
  return { delta, theta, probOTM: side === "put" ? (1 - Math.abs(delta)) * 100 : (1 - delta) * 100 };
}

// ── The plan comes from the server's strike engine (weekly_sell.py). It is
// matched to the ticker on screen so a stale plan from the previous symbol
// can never be drawn under this one's price.
function _wosPlan(ticker) {
  try {
    const L = window.__LIVE;
    if (!L || !L.sellPlan || !ticker) return null;
    if (String(L.ticker || "").toUpperCase() !== String(ticker).toUpperCase()) return null;
    return L.sellPlan;
  } catch (e) { return null; }
}

// A strike the engine already measured, looked up by price. Used to show
// Jerry's OWN picked strike on the same footing as the recommendation.
function _wosFind(list, strike) {
  if (!Array.isArray(list) || strike == null) return null;
  for (const r of list) {
    if (r && r.strike != null && Math.abs(r.strike - strike) < 0.001) return r;
  }
  return null;
}

function WeeklySellSetupCard({ rows, weeks, ticker, currentPrice, baselinePrice, currReturn,
                               putC, callC, emBand, emStraddle, expiration }) {
  if (!rows || rows.length < 4 || !currentPrice || !baselinePrice) {
    return null;
  }
  const plan = _wosPlan(ticker);
  const lows = rows.map(r => r.low_return), highs = rows.map(r => r.high_return);
  const worstLow = Math.min(...lows), bestHigh = Math.max(...highs);
  const pLow = baselinePrice * (1 + worstLow / 100);
  const pHigh = baselinePrice * (1 + bestHigh / 100);
  const span = Math.max(0.01, bestHigh - worstLow);
  const rawPos = ((currReturn - worstLow) / span) * 100;
  const pos = Math.max(0, Math.min(100, rawPos));
  const outside = rawPos < 0 ? "below" : rawPos > 100 ? "above" : null;
  const bottomProx = 100 - pos;

  // Day-of-week context: CURRENT is a week in progress measured against
  // COMPLETED weeks, so how much week is left matters.
  const DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"];
  const dow = (() => {
    try {
      const d = new Date().toLocaleDateString("en-US", { timeZone: "America/New_York", weekday: "short" });
      const i = { Mon: 0, Tue: 1, Wed: 2, Thu: 3, Fri: 4 }[d.slice(0, 3)];
      return i == null ? 4 : i;             // weekend → treat week as complete
    } catch (e) { return 4; }
  })();
  const withDays = rows.filter(r => r.low_day != null && r.high_day != null);
  const lowsInBy = withDays.length ? withDays.filter(r => r.low_day <= dow).length / withDays.length * 100 : null;
  const highsInBy = withDays.length ? withDays.filter(r => r.high_day <= dow).length / withDays.length * 100 : null;

  // Days to the selected weekly expiration (calendar), 4pm ET close.
  let dte = null;
  if (expiration) {
    const ms = new Date(expiration + "T16:00:00-04:00") - new Date();
    dte = Math.max(0, Math.round(ms / 86400000 * 10) / 10);
  }
  if (plan && plan.dte_cal != null) dte = plan.dte_cal;

  // Expected move to the selected Friday — the engine's band when loaded,
  // else the chain's own ATM straddle mid.
  const emFromBand = emBand && emBand.high != null && emBand.low != null;
  let emUp = null, emDn = null;
  if (emFromBand) {
    emUp = emBand.high - currentPrice;
    emDn = currentPrice - emBand.low;
  } else if (emStraddle > 0) {
    emUp = emStraddle;
    emDn = emStraddle;
  }
  let emPct = emUp != null && emDn != null ? ((emUp + emDn) / 2) / currentPrice * 100 : null;
  if (emPct == null && plan && plan.em && plan.em.pct != null) emPct = plan.em.pct;

  const NA = <span className="wos-na" title="Live option-chain data for this field is unavailable right now — nothing is estimated in its place.">Data unavailable</span>;
  const f$ = v => v == null ? NA : fmt$(v, v >= 1000 ? 0 : 2);
  const fp = (v, d = 1) => v == null ? NA : `${v >= 0 ? "+" : ""}${v.toFixed(d)}%`;
  const pct0 = v => v == null ? "—" : `${v.toFixed(0)}%`;

  const Row = ({ l, v, hot, tip, tone }) => (
    <div className={`wos-r ${hot ? "hot" : ""} ${tone || ""}`} title={tip}><em>{l}</em><b>{v}</b></div>
  );

  // The NOW label is centred on the marker, so near either end of the scale
  // a nowrap label hangs past the track and the card gains a sliver of
  // sideways scroll. The marker keeps its exact position; only the label's
  // centre is pulled in, far enough that even a phone-width track holds it.
  const labelAt = v => `${Math.min(80, Math.max(20, v))}%`;

  // ══ ENGINE VIEW ═════════════════════════════════════════════════════════
  // Everything below reads the server's plan. Nothing is recomputed here, so
  // the panel and the tests measure the same numbers.
  const zone = plan && plan.band ? plan.band.zone : null;
  const typical = plan && plan.band ? plan.band.typical : null;

  function ZoneScale() {
    const lo = zone.low, hi = zone.high;
    const pk = s => plan[s] && plan[s].pick ? plan[s].pick.strike : null;
    const putK = pk("put"), callK = pk("call");
    const ends = [lo.price, hi.price, putK, callK, currentPrice].filter(v => v != null);
    let min = Math.min(...ends), max = Math.max(...ends);
    const pad = Math.max((max - min) * 0.06, currentPrice * 0.004);
    min -= pad; max += pad;
    const at = v => v == null ? null : Math.max(0, Math.min(100, (v - min) / (max - min) * 100));
    const tLo = typical && typical.low ? at(typical.low.price) : null;
    const tHi = typical && typical.high ? at(typical.high.price) : null;
    const nowAt = at(currentPrice);
    const sized = !!plan.sample.sized;
    const sizedWord = sized ? ", judged at how much it moves now" : "";
    const srcWord = s => s === "history" ? "this stock's own history" : "the option market's implied move";
    return (
      <React.Fragment>
        <div className="wos-rl-h" title={`Every number here is measured over the ${plan.sessions} trading session${plan.sessions === 1 ? "" : "s"} between now and this expiry — not a calendar week.`}>
          SELL ZONE · NEXT {plan.sessions} SESSION{plan.sessions === 1 ? "" : "S"}
        </div>
        <div className="wos-trackwrap">
          <span className="wos-now-label" style={{ left: labelAt(nowAt) }} title="Live price.">
            NOW <b className="num">{fmt$(currentPrice, currentPrice >= 1000 ? 0 : 2)}</b>
          </span>
          <div className="wos-track wsz-track">
            {tLo != null && tHi != null && (
              <i className="wsz-typical" style={{ left: `${tLo}%`, width: `${Math.max(1, tHi - tLo)}%` }}
                 title={`Half of all matched ${plan.sessions}-session windows closed inside this band.`}></i>
            )}
            {putK != null && <i className="wsz-strike put" style={{ left: `${at(putK)}%` }} title={`Recommended put strike ${fmt$(putK, 2)}`}></i>}
            {callK != null && <i className="wsz-strike call" style={{ left: `${at(callK)}%` }} title={`Recommended call strike ${fmt$(callK, 2)}`}></i>}
            <i className="wos-marker" style={{ left: `${nowAt}%` }}></i>
          </div>
        </div>
        <div className="wos-ends">
          <span className="wos-end lo" title={`Sell puts at or below this level. This stock should close below it about ${plan.band.target_itm_pct.toFixed(0)}% of the time${sizedWord}. The line came from ${srcWord(lo.source)} — the engine keeps whichever of the two is more cautious.`}>
            <em>SELL PUTS BELOW</em><b className="num">{f$(lo.price)}</b>
            <span className="num">{fp(lo.pct)} · {lo.source}</span>
          </span>
          <span className="wos-end hi" title={`Sell calls at or above this level. This stock should close above it about ${plan.band.target_itm_pct.toFixed(0)}% of the time${sizedWord}. The line came from ${srcWord(hi.source)} — the engine keeps whichever of the two is more cautious.`}>
            <em>SELL CALLS ABOVE</em><b className="num">{f$(hi.price)}</b>
            <span className="num">{fp(hi.pct)} · {hi.source}</span>
          </span>
        </div>
        {typical && typical.low && typical.low.price != null && (
          <div className="wos-prox-box"
               title={`The middle half of matched windows: a quarter closed below the low end and a quarter above the high end. Measured exactly like the sell zone, one line looser, so it always sits inside it.`}>
            <em>ORDINARY WEEK</em>
            <b className="num">{fmt$(typical.low.price, 2)}</b>
            <span>to {fmt$(typical.high.price, 2)}</span>
          </div>
        )}
        <div className="wos-posline">
          <span title={sized
              ? "Each past stretch of the same length is resized to how much this stock moves now, so a calm year does not make a wild week look safe. Earnings weeks are left out, and this stock's usual earnings move is added when a report lands before this expiry. On years and stocks it had never seen, the 15% level was passed 13 to 19% of the time, wild weeks and earnings weeks included. Counted the old way, up to 32%."
              : "Past stretches of the same length, counted as they fell. This stock's earnings dates or a long enough history were not available, so they could not be resized to how much it moves now. Be careful when it is moving more than usual."}>
            {plan.sample.n ? <React.Fragment><b className="num">{plan.sample.n}</b> past stretches of {plan.sessions} session{plan.sessions === 1 ? "" : "s"}{sized ? ", sized to how it moves now" : ""}</React.Fragment>
              : "past weeks not used: too little is known about this stock's earnings moves"}
          </span>
          {emPct != null && (
            <span title={plan.em && plan.em.source === "straddle" ? "The at-the-money straddle mid on the live chain — what the option market is charging for the move to this expiry." : "Expected move to this expiry."}>
              market&rsquo;s priced move <b className="num">±{emPct.toFixed(1)}%</b>
            </span>
          )}
        </div>
      </React.Fragment>
    );
  }

  function PickCol({ side }) {
    const S = plan[side] || {};
    const p = S.pick;
    const label = side === "put" ? "SELL PUT" : "SELL CALL";
    const col = side === "put" ? "var(--up)" : "var(--down)";
    const userC = side === "put" ? putC : callC;
    const userK = userC && userC.strike != null ? userC.strike : null;
    const mine = p && userK != null && Math.abs(userK - p.strike) > 0.001
      ? _wosFind(S.all, userK) : null;
    if (!p) {
      return (
        <div className="wos-side">
          <div className="wos-side-h" style={{ color: col }}>{label}</div>
          <div className="wos-na" style={{ padding: "8px 0" }}
               title="The engine scored every strike on the live chain for this expiry and none of them cleared both the sell zone and the fill-quality checks. Not selling is the answer, not a missing number.">
            {S.note || "Nothing worth selling on this side."}
          </div>
        </div>
      );
    }
    const evTone = p.ev_ann_pct == null ? "" : p.ev_ann_pct >= 0 ? "good" : "bad";
    const evTip = side === "put"
      ? `Average result of selling this put across all ${p.sample} matched windows: the credit collected, minus what it cost on the windows that finished below the strike, as a yearly rate on the cash the trade ties up. History, not a forecast.`
      : `Average result of selling this call instead of simply holding the shares, across all ${p.sample} matched windows, as a yearly rate. A negative number means the stock ran through this strike often enough that the premium did not pay for the upside given up.`;
    return (
      <div className="wos-side">
        <div className="wos-side-h" style={{ color: col }}>
          {label}
          <span className="wos-strike num" title={(p.why || []).join(" · ")}>{fmt$(p.strike, p.strike >= 1000 ? 0 : 2)}</span>
        </div>
        {p.relaxed && (
          <div className="wos-relaxed" title={S.note || ""}>best available — see note</div>
        )}
        {p.quote_est
          ? <Row l="Last trade · not live" tone="bad" v={<span className="num">{fmt$(p.mid, 2)}</span>}
                 tip="There is no bid or ask on this strike right now, so this is its last trade. It may be old. Check the live bid before you sell." />
          : <Row l="Credit · bid/mid" v={<span className="num">{p.bid != null ? fmt$(p.bid, 2) : "—"} / {fmt$(p.mid, 2)}</span>}
                 tip="Live chain bid and mid for this contract." />}
        <Row hot l="Breakeven" v={<span className="num">{fmt$(p.breakeven, 2)} · {fp(p.cushion_pct)}</span>}
             tip="Strike ∓ the credit, and how far price is from it. The real cushion." />
        <Row hot l="Assigned odds"
             v={<span className="num">{pct0(p.itm_pct)} hist · {p.p_otm == null ? "—" : pct0(100 - p.p_otm)} mkt</span>}
             tip={`Two independent reads on the one thing that costs money. HIST: out of ${p.sample} matched ${plan.sessions}-session windows in this stock's own daily history, this share FINISHED through the strike. MKT: the option market's own implied odds, from the chain's delta. A strike has to clear ${plan.band.target_itm_pct.toFixed(0)}% on BOTH to be offered here — which is why a strike history likes can still be refused.`} />
        <Row l="Tested" v={<span className="num">{pct0(p.touch_pct)}</span>}
             tip={`How often price merely REACHED the strike at some point before expiry. Always higher than the assigned number — being tested is a scare, not a loss.`} />
        <Row hot l={<React.Fragment>Edge · a year <i className="wos-est">hist</i></React.Fragment>}
             v={<span className="num">{p.ev_ann_pct == null ? "—" : `${p.ev_ann_pct >= 0 ? "+" : ""}${p.ev_ann_pct.toFixed(0)}%`}</span>}
             tone={evTone} tip={evTip} />
        <Row l="Return · week · year" v={<span className="num">{p.rbp_pct.toFixed(2)}% · {p.ann_pct == null ? "—" : p.ann_pct.toFixed(0) + "%"}</span>}
             tip={side === "put" ? "Credit ÷ cash-secured collateral for this week, and the same rate annualized." : "Credit ÷ the share value it covers for this week, and the same rate annualized."} />
        <Row l="Delta" v={<span className="num">{p.delta == null ? "—" : p.delta.toFixed(2)}</span>}
             tip="Live delta from the option chain. The market's assignment odds above are derived from it." />
        <Row hot l="Fill quality" v={<span className="num">{p.liq_grade} · {p.oi == null ? "—" : p.oi.toLocaleString()} OI{p.spread_pct != null ? ` · ${p.spread_pct.toFixed(0)}%` : ""}</span>}
             tip="Graded on the bid/ask width first, then open interest and today's volume. A strike that cannot be filled is not a trade, so this is a hard gate as well as a score." />
        {(() => {
          // The heaviest open interest on this side. Dealers hedge around
          // it, so price tends to stick near it — which is comfort when it
          // sits past your strike and a warning when it sits between the
          // stock and your strike.
          const w = plan.walls && plan.walls[side];
          if (!w || w.strike == null) return null;
          const past = side === "put" ? w.strike <= p.strike : w.strike >= p.strike;
          return (
            <Row l="Open-interest wall"
                 v={<span className="num">{fmt$(w.strike, w.strike >= 1000 ? 0 : 2)} · {w.oi.toLocaleString()}</span>}
                 tone={past ? "good" : ""}
                 tip={past
                   ? `The heaviest ${side} open interest on this expiry sits at ${fmt$(w.strike, 2)}, past your strike. Big open interest is a level dealers hedge around, so price tends to stick near it — here that works in your favour.`
                   : `The heaviest ${side} open interest on this expiry sits at ${fmt$(w.strike, 2)}, between the stock and your strike. Price tends to gravitate to levels like this, so treat it as the magnet on the way to you.`} />
          );
        })()}
        {Array.isArray(S.alts) && S.alts.length > 0 && (
          <div className="wos-alts" title="Runners-up on the same scoring. Each one cleared the sell zone and the fill checks too.">
            <em>ALSO</em>
            {S.alts.map(a => (
              <span key={a.strike} className="wos-alt num"
                    title={`${fmt$(a.strike, 2)} · assigned ${pct0(a.itm_pct)} hist / ${a.p_otm == null ? "—" : pct0(100 - a.p_otm)} mkt · ${a.ev_ann_pct == null ? "—" : (a.ev_ann_pct >= 0 ? "+" : "") + a.ev_ann_pct.toFixed(0) + "%/yr"} · fill ${a.liq_grade}`}>
                {fmt$(a.strike, a.strike >= 1000 ? 0 : 2)}
              </span>
            ))}
          </div>
        )}
        {mine && (
          <div className={`wos-mine ${mine.gate ? "warn" : ""}`}
               title={mine.gate
                 ? `Your picked strike, measured exactly the same way. It is ${mine.gate} — the engine would not sell it here.`
                 : "Your picked strike, measured exactly the same way. It clears the zone too; the engine simply scored another strike higher."}>
            <em>YOUR PICK</em>
            <b className="num">{fmt$(mine.strike, mine.strike >= 1000 ? 0 : 2)}</b>
            <span>assigned {pct0(mine.itm_pct)} hist · {mine.p_otm == null ? "—" : pct0(100 - mine.p_otm)} mkt{mine.ev_ann_pct != null ? ` · ${mine.ev_ann_pct >= 0 ? "+" : ""}${mine.ev_ann_pct.toFixed(0)}%/yr` : ""}{mine.gate ? ` — ${mine.gate}` : ""}</span>
          </div>
        )}
      </div>
    );
  }

  // ══ FALLBACK VIEW ═══════════════════════════════════════════════════════
  // No plan (an old cached payload, or the engine could not measure this
  // symbol). The panel keeps working on the range numbers it always had,
  // and says plainly that the recommendation is missing.
  function LegacyRange() {
    const dLow$ = currentPrice - pLow, dLowPts = currReturn - worstLow;
    const dHigh$ = pHigh - currentPrice, dHighPts = bestHigh - currReturn;
    return (
      <React.Fragment>
        <div className="wos-rl-h">{rows.length} WEEK RANGE LOCATION</div>
        <div className="wos-trackwrap">
          <span className="wos-now-label" style={{ left: labelAt(pos) }} title="This week, live.">
            NOW <b className="num">{fp(currReturn, 2)}</b>{outside ? ` · ${outside.toUpperCase()} RANGE` : ""}
          </span>
          <div className="wos-track"><i className="wos-marker" style={{ left: `${pos}%` }}></i></div>
        </div>
        <div className="wos-ends">
          <span className="wos-end lo" title={`Worst weekly low of the ${rows.length} displayed weeks.`}>
            <em>WORST LOW</em><b className="num">{fp(worstLow)}</b><span className="num">{f$(pLow)}</span>
          </span>
          <span className="wos-end hi" title={`Best weekly high of the ${rows.length} displayed weeks.`}>
            <em>BEST HIGH</em><b className="num">{fp(bestHigh)}</b><span className="num">{f$(pHigh)}</span>
          </span>
        </div>
        <div className="wos-prox-box" title="Where this week's return sits inside the displayed range. A location measure only.">
          <em>BOTTOM PROXIMITY</em>
          <b className={`num ${bottomProx >= 66 ? "cu" : bottomProx <= 33 ? "cd" : ""}`}>{bottomProx.toFixed(1)}%</b>
          <span>{bottomProx >= 66 ? `close to the ${rows.length}-week low side` : bottomProx <= 33 ? `close to the ${rows.length}-week high side` : "middle of the range"}</span>
        </div>
        <div className="wos-posline">
          <span><b className="num cd">{f$(Math.abs(dLow$))}</b> · {Math.abs(dLowPts).toFixed(1)}% above the worst low
            &nbsp;·&nbsp; <b className="num cu">{f$(Math.abs(dHigh$))}</b> · {Math.abs(dHighPts).toFixed(1)}% below the best high</span>
        </div>
      </React.Fragment>
    );
  }

  const verdict = plan && plan.verdict ? plan.verdict : null;
  const vTone = !verdict ? "mut"
    : verdict.side === "put" ? "up" : verdict.side === "call" ? "down" : "mut";

  return (
    <div className="card wos-card">
      <div className="card-head">
        <div>
          <div className="kicker" title={plan
            ? `Every strike on the live chain for this expiry, scored on what this stock actually did over the last ${plan.sample ? plan.sample.n : 0} matching ${plan.sessions}-session windows and on whether the strike can be filled. Not a fixed delta.`
            : `Where this week sits inside the last ${rows.length} weeks' range.`}>
            {plan ? "Which strike is worth selling" : "Weekly option selling setup"}
          </div>
          <div className="card-title">{plan
            ? "Sell where history and the option market both say it is safe"
            : "Sell puts near the lows · calls near the highs"}</div>
        </div>
        {dte != null && expiration && (
          <span className="wos-dte" title={`Selected weekly expiration ${expiration} — ${dte} days away${plan ? `, ${plan.sessions} trading session${plan.sessions === 1 ? "" : "s"} of risk` : ""}.`}>
            EXP {new Date(expiration + "T12:00:00").toLocaleDateString("en-US", { weekday: "short" }).toUpperCase()} {expiration.slice(5).replace("-", "/")} · <b>{dte}d</b>
          </span>
        )}
        {plan && plan.earnings && plan.earnings.inside && (
          <span className="wos-earn-warn" title={`Earnings are due ${plan.earnings.date}, inside this expiry. The history behind these numbers is mostly ordinary weeks, so it understates the risk here.`}>
            EARNINGS INSIDE
          </span>
        )}
        <span className={`wos-bias ${vTone}`}
              title={plan
                ? "Leads with expected value measured on this stock's own history, then assignment odds, fill quality and the cushion against the option market's own priced move. A read on where the pay is, not an instruction."
                : "The engine's plan is not available for this symbol right now, so the panel is showing range location only."}>
          {verdict ? verdict.line : "Range location only"}
        </span>
      </div>

      <div className="wos-range">
        {plan && zone ? <ZoneScale /> : <LegacyRange />}
        {lowsInBy != null && (
          <div className="wos-dayctx"
               title={`CURRENT is this week IN PROGRESS measured against COMPLETED weeks' full Mon–Fri extremes. In the displayed ${withDays.length} weeks, the weekly LOW had already printed by ${DAY_NAMES[dow]} in ${lowsInBy.toFixed(0)}% of them, the HIGH in ${highsInBy.toFixed(0)}%. Late in the week and near the range low means historically little room left below.`}>
            <em>{DAY_NAMES[dow].toUpperCase()}{dow === 4 ? " · WEEK NEARLY COMPLETE" : ""}</em>
            <span>low already in: <b className={`num ${lowsInBy >= 70 ? "cu" : ""}`}>{lowsInBy.toFixed(0)}%</b>
              {"  ·  "}high already in: <b className="num">{highsInBy.toFixed(0)}%</b></span>
          </div>
        )}
        {(() => {
          // The whole panel in one sentence. Hovering a tooltip is fine for
          // detail, but the headline answer should be readable without it.
          if (!plan || !verdict || verdict.side === "none") return null;
          const lead = verdict.side === "call" ? "call" : "put";
          const S = plan[lead] || {};
          const p = S.pick;
          if (!p) return null;
          const word = lead === "put" ? "below" : "above";
          const mkt = p.p_otm == null ? null : 100 - p.p_otm;
          return (
            <div className="wos-plain" title="The same numbers as the column on the right, said once in plain words.">
              Sell the <b>{fmt$(p.strike, p.strike >= 1000 ? 0 : 2)} {lead}</b> for about <b>{fmt$(p.mid, 2)}</b>{p.quote_est ? " (its last trade, not a live quote)" : ""}.
              {" "}Over <b>{p.sample}</b> matching {plan.sessions}-session stretches {ticker} closed {word} it{" "}
              <b>{pct0(p.itm_pct)}</b> of the time{mkt != null ? <React.Fragment>, and the option market puts it at <b>{pct0(mkt)}</b></React.Fragment> : null}.
              {p.ev_ann_pct != null && (
                <React.Fragment>{" "}Counting the times it went wrong, that trade averaged{" "}
                  <b className={p.ev_ann_pct >= 0 ? "cu" : "cd"}>{p.ev_ann_pct >= 0 ? "+" : ""}{p.ev_ann_pct.toFixed(0)}% a year</b>
                  {lead === "call" ? " against just holding the shares" : " on the cash it ties up"}.</React.Fragment>
              )}
              {p.relaxed ? " Nothing cleared the usual line this week, so this is the best available." : ""}
              {plan.earnings && plan.earnings.inside ? " Earnings land inside this expiry, so the history behind these odds understates the risk." : ""}
            </div>
          );
        })()}
        {plan && plan.quote_note && (
          <div className="wos-plan-note" title="The option market is shut, so there is nothing live to price against.">{plan.quote_note}</div>
        )}
        {plan && !plan.ok && plan.note && (
          <div className="wos-plan-note" title="The engine ran and found nothing it would sell. That is an answer.">{plan.note}</div>
        )}
      </div>

      <div className="wos-sides">
        {plan && zone ? (
          <React.Fragment>
            <PickCol side="put" />
            <PickCol side="call" />
          </React.Fragment>
        ) : (
          <React.Fragment>
            <LegacySide label="SELL PUT" c={putC} side="put" currentPrice={currentPrice}
                        baselinePrice={baselinePrice} rows={rows} weeks={weeks} dte={dte}
                        emPct={emPct} emUp={emUp} emDn={emDn} emFromBand={emFromBand} />
            <LegacySide label="SELL CALL" c={callC} side="call" currentPrice={currentPrice}
                        baselinePrice={baselinePrice} rows={rows} weeks={weeks} dte={dte}
                        emPct={emPct} emUp={emUp} emDn={emDn} emFromBand={emFromBand} />
          </React.Fragment>
        )}
      </div>
    </div>
  );
}

// The pre-engine side column, kept for the fallback path only.
function LegacySide({ label, c, side, currentPrice, baselinePrice, rows, weeks, dte,
                      emPct, emUp, emDn, emFromBand }) {
  const col = side === "put" ? "var(--up)" : "var(--down)";
  // No bid, no credit: the ask is not what a seller gets (v5.51).
  const chainOK = o => o && o.strike != null && (o.bid || 0) > 0;
  const midOf = o => o.ask > 0 ? (o.bid + o.ask) / 2 : o.bid;
  const NA = <span className="wos-na">Data unavailable</span>;
  if (!chainOK(c)) {
    return (
      <div className="wos-side">
        <div className="wos-side-h" style={{ color: col }}>{label}</div>
        <div className="wos-na" style={{ padding: "8px 0" }}>
          {c && c.strike != null && c.ask > 0 ? `No bid on the ${fmt$(c.strike, 2)}, so nothing to sell it for` : "Data unavailable"}
        </div>
      </div>
    );
  }
  const mid = midOf(c);
  const breakeven = side === "put" ? c.strike - mid : c.strike + mid;
  const beDistPct = side === "put"
    ? (currentPrice - breakeven) / currentPrice * 100
    : (breakeven - currentPrice) / currentPrice * 100;
  const liveDelta = (!c.delta_est && typeof c.delta === "number" && isFinite(c.delta) && Math.abs(c.delta) <= 1 && c.delta !== 0) ? c.delta : null;
  const g = _wosGreeks(currentPrice, c.strike, c.iv, dte != null ? dte : 5, side);
  const delta = liveDelta != null ? liveDelta : (g && g.delta);
  const probOTM = delta != null ? (side === "put" ? (1 - Math.abs(delta)) * 100 : (1 - Math.max(0, delta)) * 100) : null;
  const strikeEq = (c.strike / baselinePrice - 1) * 100;
  const breachN = side === "put"
    ? rows.filter(r => r.low_return <= strikeEq).length
    : rows.filter(r => r.high_return >= strikeEq).length;
  const rbp = side === "put" ? mid / (c.strike - mid) * 100 : mid / currentPrice * 100;
  const R = ({ l, v, hot }) => (<div className={`wos-r ${hot ? "hot" : ""}`}><em>{l}</em><b>{v}</b></div>);
  return (
    <div className="wos-side">
      <div className="wos-side-h" style={{ color: col }}>{label}
        <span className="wos-strike num">{fmt$(c.strike, 2)}</span>
      </div>
      <R l="Bid / mid" v={<span className="num">{c.bid != null ? fmt$(c.bid, 2) : "—"} / {fmt$(mid, 2)}</span>} />
      <R hot l="Breakeven" v={<span className="num">{fmt$(breakeven, 2)} · {beDistPct >= 0 ? "+" : ""}{beDistPct.toFixed(1)}%</span>} />
      <R l="Delta" v={delta != null ? <span className="num">{delta.toFixed(2)}</span> : NA} />
      <R hot l="P(expire OTM)" v={probOTM != null ? <span className="num">{probOTM.toFixed(0)}% <i className="wos-est">est</i></span> : NA} />
      <R hot l={`Breach rate · ${weeks}w`} v={<span className="num">{(breachN / rows.length * 100).toFixed(0)}% ({breachN}/{rows.length})</span>} />
      <R l="EM to Friday" v={emPct != null ? <span className="num">±{emPct.toFixed(1)}%</span> : NA} />
      <R l="Return on BP" v={<span className="num">{rbp.toFixed(2)}%</span>} />
    </div>
  );
}

// ── Friday (v5.24) ──────────────────────────────────────────────────────────
//
// Jerry: "Lets put anything that has to do with selling Friday options or
// 0DTE on Friday's on its own Tab called Friday."
//
// This is the head of that tab: which Friday the weeklies expire on, how much
// of it is left, and whether today is the day the expiring ones are 0DTE. The
// boards under it are the ones that already answer "sell what" — this answers
// "when", which nothing did, and which is the thing his whole routine hangs
// on.
//
// Everything here is the Eastern calendar, not the browser's: a seller in any
// other zone still trades New York's Friday. A market holiday can move an
// expiry and this does not know the calendar, so it says Friday, not "the
// expiry" — naming what it actually computed.
function FridayCard({ onOpenTab }) {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const t = setInterval(skipWhenHidden(() => setNow(new Date())), 30000);
    return () => clearInterval(t);
  }, []);

  const et = useMemo(() => {
    // Weekday and wall clock in New York, whatever the browser's zone.
    try {
      const parts = new Intl.DateTimeFormat("en-US", {
        timeZone: "America/New_York", weekday: "short", month: "short",
        day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
      }).formatToParts(now);
      const get = (t) => (parts.find(p => p.type === t) || {}).value;
      return {
        wd: get("weekday"),
        month: get("month"),
        day: parseInt(get("day"), 10),
        mins: parseInt(get("hour"), 10) * 60 + parseInt(get("minute"), 10),
      };
    } catch (_) { return null; }
  }, [now]);

  if (!et) return null;

  const CLOSE = 16 * 60;            // 4:00pm ET
  const OPEN = 9 * 60 + 30;
  // v5.25 (Codex on #412): WHICH Friday comes from the one shared Eastern
  // definition, the same call the timing card's expiry picker makes. The
  // two sit on this tab together, and a head card that names one Friday
  // above a picker defaulted to another is how a wrong expiry gets sent.
  // Days out is then derived from that date rather than computed a second
  // time, so there is nothing for the two to disagree about.
  const fridayISO = etNextFridayISO(now);
  const daysOut = daysUntil(fridayISO, now);
  if (daysOut == null) return null;
  // v5.51: expiry day, not "Friday": a holiday Friday's weeklies die Thursday.
  const zeroDte = daysOut === 0 && et.mins < CLOSE;
  const expDay = new Date(fridayISO + "T00:00:00Z").getUTCDay() === 4 ? "Thursday" : "Friday";
  const minsLeft = zeroDte ? Math.max(0, CLOSE - et.mins) : null;
  const preOpen = zeroDte && et.mins < OPEN;

  const when = daysOut === 0
    ? "today"
    : daysOut === 1 ? "tomorrow" : `in ${daysOut} days`;
  const left = minsLeft == null ? null
    : preOpen ? `opens in ${Math.floor((OPEN - et.mins) / 60)}h ${(OPEN - et.mins) % 60}m`
    : minsLeft >= 60 ? `${Math.floor(minsLeft / 60)}h ${minsLeft % 60}m to the close`
    : `${minsLeft}m to the close`;

  return (
    <div className="card fri-card">
      <div className="card-head">
        <div>
          <span className="kicker">Friday</span>
          <h3 className="card-title">
            {zeroDte ? "The weeklies expire today" : `The weeklies expire ${when}`}
          </h3>
          <p className="card-sub">
            The names that have reached their usual weekly high or low, priced
            for the option that dies at {expDay}&rsquo;s close.
          </p>
        </div>
      </div>
      <div className="fri-state">
        <div className={`fri-pill ${zeroDte ? "on" : ""}`}>
          <span className="fri-pill-k">Expiry</span>
          <span className="fri-pill-v">{expDay.slice(0, 3)} {fridayLabel(fridayISO)}</span>
        </div>
        <div className="fri-pill">
          <span className="fri-pill-k">{zeroDte ? "Today" : "Days out"}</span>
          <span className="fri-pill-v">{zeroDte ? (left || "0DTE") : String(daysOut)}</span>
        </div>
        <div className={`fri-pill ${zeroDte ? "on" : ""}`}>
          <span className="fri-pill-k">0DTE</span>
          <span className="fri-pill-v">{zeroDte ? "yes — today is the day" : "not today"}</span>
        </div>
      </div>
      {/* Codex on #411, and right: the premium board below this card reads
          the NEAREST expiry inside three days (juice.py takes `min(exps)`
          with no weekday test), so on a Tuesday it is quoting Wednesday.
          Under a card headed "Friday" that is a promise the tab cannot
          keep, so the tab says what the board actually shows rather than
          the board being made to lie. On Friday the two coincide, which is
          the day the pairing was for. */}
      <p className={`fri-note ${zeroDte ? "" : "warn"}`}>
        {zeroDte
          ? `Today is ${expDay}, so the premium board below is reading this same expiry.`
          : "The premium board below reads the nearest expiry within three days — "
            + `that is not ${expDay}'s until ${expDay}.`}
      </p>
      <p className="fri-note">
        {expDay === "Thursday"
          ? "That Friday is a market holiday, so the weeklies expire on Thursday. "
          : ""}{onOpenTab ? (
          <button className="fri-link" onClick={() => onOpenTab("trade")}>
            The per-symbol strike lives on Trade
          </button>
        ) : null}
      </p>
    </div>
  );
}

// "Sep 25" from an ISO date, read as a calendar date rather than an instant
// (the Z, so no zone can shift which day it names).
function fridayLabel(iso) {
  try {
    return new Intl.DateTimeFormat("en-US", {
      timeZone: "UTC", month: "short", day: "numeric",
    }).format(new Date(iso + "T00:00:00Z"));
  } catch (_) {
    return "";
  }
}
