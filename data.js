// The page's per-symbol data store: what /api/ticker last answered, and the
// small date and statistics helpers the app reads it with.
//
// Until v5.51 this file also carried six made-up companies (AAPL, TSLA,
// NVDA, SPY, MSFT, META) with invented prices, histories and option chains,
// for looking at the page without a server. They were drawn as those symbols'
// real numbers whenever a load failed or had not finished, so they are gone:
// a symbol with no answer yet has no data. The name MockData stays because
// every tab reads it.

(function () {
  // One entry per symbol whose live answer has arrived: { name, current, ... }.
  const PRESETS = {};
  const LIVE_CACHE = {};

  function buildWeekly(symbol, weeks) {
    const e = LIVE_CACHE[symbol];
    if (!e) return { rows: [], current: { baseline: null, current: null, week_start: null, earnings: false, name: null, sector: null } };
    // Defensive slice. Server already returns head(weeks), but if weeks
    // shrinks (slider) and a refetch is in flight, slicing keeps math
    // and labels in sync until the new payload lands.
    const r = (weeks && e.rows.length > weeks) ? e.rows.slice(0, weeks) : e.rows;
    return { rows: r, current: e.current };
  }
  function buildDaily(symbol) {
    const e = LIVE_CACHE[symbol];
    return e ? e.daily : [];
  }
  function buildOptionChain(symbol) {
    const e = LIVE_CACHE[symbol];
    return e ? e.chain : { calls: [], puts: [] };
  }

  // The loaded symbol's own expiration, else the coming Friday.
  function nextFriday() {
    const e = LIVE_CACHE[(window.__LIVE && window.__LIVE.ticker) || Object.keys(LIVE_CACHE)[0]];
    if (e && e.expiration) return new Date(e.expiration + "T12:00:00");   // noon: one day everywhere
    const d = new Date();
    const dow = d.getDay();
    const offset = ((5 - dow) + 7) % 7 || 7;
    d.setDate(d.getDate() + offset);
    d.setHours(12, 0, 0, 0);
    return d;
  }

  function median(arr) {
    if (!arr.length) return 0;
    const s = [...arr].sort((a, b) => a - b);
    const m = Math.floor(s.length / 2);
    return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
  }
  function mode(arr) {
    const c = new Map();
    for (const v of arr) c.set(v, (c.get(v) || 0) + 1);
    let best = null, bc = -1;
    for (const [k, n] of c) if (n > bc) { best = k; bc = n; }
    return best;
  }

  function roundStrike(px) {
    if (px <= 0) return 0;
    const inc = px < 25 ? 0.5 : px < 200 ? 1.0 : 5.0;
    return Math.round(px / inc) * inc;
  }

  window.MockData = {
    PRESETS,
    buildWeekly,
    buildDaily,
    buildOptionChain,
    nextFriday,
    median,
    mode,
    roundStrike,
    parseDay,
  };

  // ───────────────────────────────────────────────────────────────────────
  //  Live bootstrap — stores a payload from the /api/ticker endpoint served
  //  by `python3 options_dashboard.py --serve`.
  // ───────────────────────────────────────────────────────────────────────
  // A bare YYYY-MM-DD is a CALENDAR date, not an instant. The Date
  // constructor parses it as midnight UTC, which is the PREVIOUS day
  // everywhere west of Greenwich — so every Monday week_start the server
  // sends rendered as the Sunday before it in New York, and the returns
  // chart, the recap strip and their tooltips all labelled the wrong day.
  // Anything carrying a time (the daily bars ship an explicit offset) is
  // an instant and is left alone.
  function parseDay(v) {
    if (v instanceof Date) return v;
    var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(v));
    if (m) return new Date(+m[1], +m[2] - 1, +m[3]);
    return new Date(v);
  }

  function hydrateRows(rows) {
    return rows.map(r => Object.assign({}, r, { week_start: parseDay(r.week_start) }));
  }
  function hydrateDaily(daily) {
    return daily.map(d => Object.assign({}, d, { date: new Date(d.date) }));
  }

  function bootstrapLive(payload) {
    const sym = payload.ticker;
    const rows = hydrateRows(payload.rows);
    const daily = hydrateDaily(payload.daily);
    const cur = Object.assign({}, payload.current, {
      week_start: parseDay(payload.current.week_start),
    });
    LIVE_CACHE[sym] = {
      rows, daily, current: cur,
      chain: payload.chain,
      expiration: payload.expiration,
      expirations: Array.isArray(payload.expirations) ? payload.expirations.slice() : [],
      earningsHistory: payload.earningsHistory && typeof payload.earningsHistory === "object"
        ? { past: Array.isArray(payload.earningsHistory.past) ? payload.earningsHistory.past.slice() : [],
            next: payload.earningsHistory.next || null }
        : { past: [], next: null },
    };

    PRESETS[sym] = {
      name: cur.name || sym,
      current: cur.current,
      baseline: cur.baseline,
      earningsThisWeek: !!cur.earnings,
      sector: cur.sector || "",
    };

    window.__LIVE = payload;
    const banner = document.getElementById("__live_banner");
    if (banner) {
      banner.textContent = "● LIVE · " + sym + " · " + payload.fetchedAt + " · baseline: " + payload.baselineMode;
      banner.style.display = "block";
    }
  }

  window.__bootstrapLive = bootstrapLive;
  window.__installLive = bootstrapLive;
  window.MockData.getLiveExpirations = function (sym) {
    const e = LIVE_CACHE[sym];
    return e && Array.isArray(e.expirations) ? e.expirations : [];
  };
  window.MockData.getLiveEarnings = function (sym) {
    const e = LIVE_CACHE[sym];
    return e && e.earningsHistory ? e.earningsHistory : { past: [], next: null };
  };
})();
