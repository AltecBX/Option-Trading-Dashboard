(function () {
// Shared helpers, constants, and error boundaries — split out of the app.jsx monolith (v1.40).
// Loads before app.js; every binding is published to window so later
// files resolve bare references exactly as they did in one file.

const {
  useState,
  useEffect,
  useMemo,
  useRef
} = React;
const skipWhenHidden = fn => (...args) => {
  if (typeof document !== "undefined" && document.hidden) return;
  return fn(...args);
};
const ACCENT_PRESETS = {
  emerald: {
    h: 152,
    c: 0.16,
    l: 0.55,
    name: "Emerald"
  },
  indigo: {
    h: 264,
    c: 0.17,
    l: 0.55,
    name: "Indigo"
  },
  amber: {
    h: 70,
    c: 0.16,
    l: 0.62,
    name: "Amber"
  },
  rose: {
    h: 12,
    c: 0.18,
    l: 0.58,
    name: "Rose"
  },
  teal: {
    h: 195,
    c: 0.13,
    l: 0.55,
    name: "Teal"
  }
};
function fmt$M(v) {
  const n = typeof v === "number" ? v : v == null ? null : Number(v);
  if (n == null || !isFinite(n) || n === 0) return "—";
  const a = Math.abs(n);
  const sign = n < 0 ? "-" : "";
  if (a >= 1e9) return `${sign}$${(a / 1e9).toFixed(2)}B`;
  if (a >= 1e6) return `${sign}$${(a / 1e6).toFixed(2)}M`;
  if (a >= 1e3) return `${sign}$${(a / 1e3).toFixed(0)}K`;
  return `${sign}$${a.toFixed(0)}`;
}
function fmtPct(v, opts) {
  const n = typeof v === "number" ? v : v == null ? null : Number(v);
  if (n == null || !isFinite(n)) return "—";
  // Accept both calling conventions:
  //   fmtPct(v)                              → signed, 2 decimals
  //   fmtPct(v, 0)                           → signed, 0 decimals (legacy)
  //   fmtPct(v, {digits: 0, signed: false})  → object form
  let digits = 2;
  let signed = true;
  if (typeof opts === "number") {
    digits = opts;
  } else if (opts && typeof opts === "object") {
    if (typeof opts.digits === "number") digits = opts.digits;
    if (opts.signed === false) signed = false;
  }
  const prefix = signed && n >= 0 ? "+" : "";
  return prefix + n.toFixed(digits) + "%";
}
function fmtVol(v) {
  const n = typeof v === "number" ? v : v == null ? null : Number(v);
  if (n == null || !isFinite(n)) return "—";
  const a = Math.abs(n);
  if (a >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (a >= 1e3) return (n / 1e3).toFixed(1) + "K";
  return Math.round(n).toLocaleString();
}
function fmt$(v, digits) {
  const n = typeof v === "number" ? v : v == null ? null : Number(v);
  if (n == null || !isFinite(n)) return "—";
  const d = typeof digits === "number" ? digits : 2;
  return "$" + n.toFixed(d);
}
window.fmt$M = fmt$M;
window.fmtPct = fmtPct;
window.fmtVol = fmtVol;
window.fmt$ = fmt$;
class CardErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = {
      error: null
    };
  }
  static getDerivedStateFromError(error) {
    return {
      error
    };
  }
  componentDidCatch(error, info) {
    console.error("Card crashed:", error, info);
  }
  render() {
    if (this.state.error) {
      return /*#__PURE__*/React.createElement("div", {
        className: "card card-error"
      }, /*#__PURE__*/React.createElement("div", {
        className: "kicker"
      }, this.props.label || "Card", " failed to render"), /*#__PURE__*/React.createElement("div", {
        className: "card-error-msg"
      }, String(this.state.error.message || this.state.error)), /*#__PURE__*/React.createElement("button", {
        className: "card-error-btn",
        onClick: () => this.setState({
          error: null
        })
      }, "Retry"));
    }
    return this.props.children;
  }
}
const TABS = [{
  id: "trade",
  label: "Trade"
}, {
  id: "friday",
  label: "Friday"
}, {
  id: "ask",
  label: "Ask AI"
}, {
  id: "discover",
  label: "Discover"
}, {
  id: "analyze",
  label: "Analyze"
}, {
  id: "patterns",
  label: "Patterns"
}, {
  id: "news",
  label: "News"
}, {
  id: "finviz",
  label: "Finviz"
}, {
  id: "tview",
  label: "TradingView"
}, {
  id: "whales",
  label: "Unusual Whales"
}, {
  id: "swst",
  label: "Simply Wall St"
}, {
  id: "flow",
  label: "Flow"
}, {
  id: "live",
  label: "Live Scanner"
}, {
  id: "buyers",
  label: "Insider & Congress"
}, {
  id: "hotlist",
  label: "Options Hotlist"
}, {
  id: "scanners",
  label: "Scanners"
}, {
  id: "invest",
  label: "Investment"
}, {
  id: "hedge",
  label: "Hedge Funds"
}, {
  id: "edge",
  label: "Premium Edge"
}, {
  id: "gap",
  label: "Gap Scan"
}, {
  id: "recovery",
  label: "Recovery"
}, {
  id: "backtest",
  label: "Backtest"
}, {
  id: "sectors",
  label: "Sectors"
}, {
  id: "context",
  label: "Market Context"
}, {
  id: "gex",
  label: "Gamma Exposure"
}, {
  id: "breadth",
  label: "Breadth"
}, {
  id: "journal",
  label: "Journal"
}, {
  id: "watchlist",
  label: "Watchlist"
}, {
  id: "streaks",
  label: "Streaks"
}, {
  id: "calendar",
  label: "Market Calendar"
}, {
  id: "treasuries",
  label: "US Treasuries"
}, {
  id: "earnops",
  label: "Earnings Ops"
}, {
  id: "manage",
  label: "Manage"
}];

// ── The next Friday, on New York's calendar (v5.25) ────────────────────────
//
// Codex on #412: the Friday head card and the timing card's expiry picker
// sat on the same tab computing Friday two different ways, so in a browser
// outside Eastern they could disagree and Watch would submit the expiry the
// header said had already gone.
//
// The picker's own version was worse than that finding: it took the
// browser's weekday and hour and then serialised through `toISOString()`,
// which is UTC. From 8pm Eastern the UTC date is already tomorrow, so it
// answered SATURDAY — in Eastern, on a machine with the clock set right,
// for anyone looking at the app in the evening.
//
// One definition, and the arithmetic is done in UTC on the Eastern Y/M/D so
// no zone can drag it across a midnight.
function fridayIsHoliday(f) {
  // A Friday the NYSE is closed (market_calendar.py's rules; f is a UTC date).
  const y = f.getUTCFullYear(),
    m = f.getUTCMonth() + 1,
    d = f.getUTCDate();
  if (m === 1 && d === 1) return true;
  if (m === 6 && (d === 19 || d === 18)) return true; // Juneteenth, or observed from Saturday
  if (m === 7 && (d === 4 || d === 3)) return true;
  if (m === 12 && (d === 25 || d === 24)) return true;
  // Good Friday: two days before Easter Sunday (Gregorian).
  const a = y % 19,
    b = Math.floor(y / 100),
    c = y % 100,
    h = (19 * a + b - (b >> 2) - Math.floor((b - Math.floor((b + 8) / 25) + 1) / 3) + 15) % 30;
  const l = (32 + 2 * (b % 4) + 2 * (c >> 2) - h - c % 4) % 7;
  const k = Math.floor((a + 11 * h + 22 * l) / 451),
    n = h + l - 7 * k + 114;
  const easter = Date.UTC(y, Math.floor(n / 31) - 1, n % 31 + 1);
  return f.getTime() === easter - 2 * 864e5;
}
function etNextFridayISO(now) {
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York",
      weekday: "short",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      hour12: false
    }).formatToParts(now || new Date());
    const get = t => (parts.find(p => p.type === t) || {}).value;
    const dow = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].indexOf(get("weekday"));
    if (dow < 0) return null;
    const hour = parseInt(get("hour"), 10) % 24; // some ICU builds say "24"
    const today = Date.UTC(+get("year"), +get("month") - 1, +get("day"));
    // The weekly expiry closing the week `add` days out: Friday, or the
    // Thursday before a holiday Friday (v5.51: 2027-01-01).
    const expiry = add => {
      const f = new Date(today + add * 864e5);
      return fridayIsHoliday(f) ? f.getTime() - 864e5 : f.getTime();
    };
    const add = (5 - dow + 7) % 7;
    const exp = expiry(add);
    const over = exp < today || exp === today && hour >= 16; // after the close, next week's
    return new Date(over ? expiry(add + 7) : exp).toISOString().slice(0, 10);
  } catch (_) {
    return null;
  }
}

// The weekly expiry `weeks` weeks after the week of a YYYY-MM-DD: the Friday,
// or the Thursday before a holiday Friday (v5.51). Seven days after such a
// Thursday is a Thursday with no options on it.
function weeklyExpiryAfter(iso, weeks) {
  const day = new Date(iso + "T00:00:00Z");
  const f = new Date(day.getTime() + (5 - day.getUTCDay() + 7 * weeks) * 864e5);
  return new Date(f.getTime() - (fridayIsHoliday(f) ? 864e5 : 0)).toISOString().slice(0, 10);
}

// Today, on New York's calendar — the other half of the day count, and the
// same shape as etNextFridayISO so the two subtract cleanly.
function etTodayISO(now) {
  try {
    const p = new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York",
      year: "numeric",
      month: "2-digit",
      day: "2-digit"
    }).formatToParts(now || new Date());
    const get = t => (p.find(x => x.type === t) || {}).value;
    return `${get("year")}-${get("month")}-${get("day")}`;
  } catch (_) {
    return null;
  }
}

// The YYYY-MM-DD a date object shows on this computer. Not toISOString(): that
// is the day in UTC, which is tomorrow for a Pacific afternoon and yesterday
// for a New Zealand morning (v5.51).
function isoDay(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

// Calendar days from today in New York to a YYYY-MM-DD: 0 on the day itself,
// negative after it, null when there is no date (v5.51). Subtracting the
// clock instead made tomorrow's earnings "in 2d" until 4pm.
function daysUntil(iso, now) {
  const n = (Date.parse(String(iso || "").slice(0, 10) + "T00:00:00Z") - Date.parse(etTodayISO(now) + "T00:00:00Z")) / 864e5;
  return isNaN(n) ? null : n;
}
const TAB_KEY = "jerry_active_tab_v1";

// ── Navigation groups (v4.92) ──────────────────────────────────────────────
//
// Thirty destinations in one wrapping strip read as thirty equal buttons, so
// finding the one you want meant reading all of them. These four groups are
// LABELS OVER THE SAME LIST — every destination appears exactly once, none is
// hidden behind a menu, and the saved drag order still decides the sequence
// inside each group. `test_ui_frame.js` asserts the partition is total and
// disjoint, because a destination silently belonging to no group is a
// destination that silently disappears from the bar.
const TAB_GROUPS = [{
  id: "workspace",
  label: "Workspace",
  tip: "Where you decide and record: the trade screen, Friday's expiry, research on one name, your list, your positions and your journal.",
  ids: ["trade", "friday", "discover", "analyze", "watchlist", "manage", "journal", "ask"]
}, {
  id: "scan",
  label: "Scan",
  tip: "Tools that look across many names at once and hand back candidates.",
  ids: ["live", "buyers", "hotlist", "scanners", "patterns", "streaks", "edge", "gap", "earnops", "recovery"]
}, {
  id: "research",
  label: "Research",
  tip: "Whole-market context: breadth, rotation, positioning, rates, the calendar and the news.",
  ids: ["context", "sectors", "gex", "breadth", "flow", "hedge", "invest", "backtest", "calendar", "treasuries", "news"]
}, {
  id: "connected",
  label: "Connected",
  tip: "Partner sites rendered inside the dashboard. Each follows the ticker you have selected, both ways.",
  ids: ["finviz", "tview", "whales", "swst"]
}];
class RootErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = {
      error: null
    };
  }
  static getDerivedStateFromError(error) {
    return {
      error
    };
  }
  componentDidCatch(error, info) {
    console.error("App crashed:", error, info);
  }
  render() {
    if (this.state.error) {
      return /*#__PURE__*/React.createElement("div", {
        style: {
          padding: 32,
          fontFamily: "system-ui",
          background: "#0b0d12",
          color: "#fafafa",
          minHeight: "100vh"
        }
      }, /*#__PURE__*/React.createElement("h2", {
        style: {
          color: "#dc2626"
        }
      }, "Dashboard crashed"), /*#__PURE__*/React.createElement("pre", {
        style: {
          whiteSpace: "pre-wrap",
          fontSize: 12,
          color: "#9ca3af",
          maxWidth: 800
        }
      }, String(this.state.error?.stack || this.state.error?.message || this.state.error)), /*#__PURE__*/React.createElement("button", {
        style: {
          padding: "8px 16px",
          marginTop: 16,
          background: "#16a34a",
          color: "white",
          border: "none",
          borderRadius: 6,
          cursor: "pointer"
        },
        onClick: () => location.reload()
      }, "Reload page"), /*#__PURE__*/React.createElement("button", {
        style: {
          padding: "8px 16px",
          marginTop: 16,
          marginLeft: 8,
          background: "#374151",
          color: "white",
          border: "none",
          borderRadius: 6,
          cursor: "pointer"
        },
        onClick: () => this.setState({
          error: null
        })
      }, "Try again"));
    }
    return this.props.children;
  }
}

// ── Shared JSON fetch (v3.07) ──────────────────────────────────────────────
// Several components poll the SAME endpoints on their own timers (the 1,285-row
// watchlist board alone had 6 independent pollers; broker/owned had 4). This
// dedupes them: identical GETs within the TTL share one cached result, and
// concurrent calls share one in-flight request. Components keep their own
// polling loops — only the network call is coalesced.
// v3.64: + stale-while-revalidate, hidden-tab pause, and a size bound.
//   fresh (age < ttl)          → cached data, no request
//   stale (ttl ≤ age < 4×ttl)  → cached data NOW + one background refresh
//                                (skipped while the tab is hidden — pollers
//                                keep painting the last data for free)
//   expired (≥ 4×ttl) or miss  → real fetch (deduped while in flight)
const _SJ_CACHE = new Map(); // url -> { t, data }
const _SJ_INFLIGHT = new Map(); // url -> promise
const _SJ_MAX = 300; // bound: ~worst case a few MB, LRU-ish trim
function _sjFetch(apiFetch, url) {
  if (_SJ_INFLIGHT.has(url)) return _SJ_INFLIGHT.get(url);
  const p = apiFetch(url).then(r => r.json()).then(d => {
    if (_SJ_CACHE.size >= _SJ_MAX) {
      let oldest = null,
        oldestT = Infinity;
      for (const [k, v] of _SJ_CACHE) if (v.t < oldestT) {
        oldestT = v.t;
        oldest = k;
      }
      if (oldest) _SJ_CACHE.delete(oldest);
    }
    _SJ_CACHE.set(url, {
      t: Date.now(),
      data: d
    });
    _SJ_INFLIGHT.delete(url);
    return d;
  }).catch(e => {
    _SJ_INFLIGHT.delete(url);
    throw e;
  });
  _SJ_INFLIGHT.set(url, p);
  return p;
}
function sharedJson(apiFetch, url, ttlMs = 15000) {
  const hit = _SJ_CACHE.get(url);
  const age = hit ? Date.now() - hit.t : Infinity;
  if (age < ttlMs) return Promise.resolve(hit.data);
  if (hit && age < ttlMs * 4) {
    // Stale-while-revalidate: serve instantly, refresh behind the scenes
    // (unless hidden — no point refreshing a tab nobody is looking at).
    if (!(typeof document !== "undefined" && document.hidden)) {
      _sjFetch(apiFetch, url).catch(() => {});
    }
    return Promise.resolve(hit.data);
  }
  return _sjFetch(apiFetch, url);
}
// How old, in ms, the copy sharedJson(url, ttlMs) is about to hand back:
// 0 when it will fetch. An answer that says "ask again in N seconds"
// counted them from when it was fetched (v5.48, the credit card).
function sharedJsonAge(url, ttlMs = 15000) {
  const hit = _SJ_CACHE.get(url);
  const age = hit ? Date.now() - hit.t : Infinity;
  return age < ttlMs * 4 ? age : 0;
}

// ── Bounded board rendering (v3.64) ────────────────────────────────────────
// The scanner boards (~600 names) used to render EVERY row into the DOM at
// once. Boards are sorted best-first, so render the top slice and let the
// user pull more on demand — no virtualization dep, no scroll-jitter, and
// the count is always shown so nothing is silently hidden.
// Where a watchlist row's sector label came from (v4.76). Yahoo is the
// usual source; when it throttles a big sweep the row keeps last scan's
// label or takes the SEC's classification, and the hover says which.
const SECTOR_SOURCE_TIP = {
  csv: "Sector from your imported watchlist CSV (overrides every other source)",
  yahoo: "Sector from Yahoo Finance",
  prior: "Sector remembered from this stock's last scan — Yahoo did not answer this time",
  sec: "Sector from the SEC's industry classification (SIC code) — Yahoo did not answer this time"
};
function sectorSourceTip(r) {
  if (!r || !r.sector) return "No sector yet — Yahoo did not answer and the SEC has no filer under this ticker";
  const src = SECTOR_SOURCE_TIP[r.sector_source] || "Sector";
  return r.industry ? `${src} · Industry: ${r.industry}` : src;
}
function useBoundedList(items, initial = 150, step = 300) {
  const [n, setN] = useState(initial);
  const arr = items || [];
  const shown = arr.length > n ? arr.slice(0, n) : arr;
  const more = arr.length - shown.length;
  const controls = more > 0 ? /*#__PURE__*/React.createElement("div", {
    className: "bl-more"
  }, /*#__PURE__*/React.createElement("button", {
    className: "rr-btn",
    onClick: () => setN(x => x + step)
  }, "Show ", Math.min(step, more), " more"), /*#__PURE__*/React.createElement("button", {
    className: "rr-btn",
    onClick: () => setN(arr.length)
  }, "Show all ", arr.length), /*#__PURE__*/React.createElement("span", {
    className: "bl-count"
  }, shown.length, " of ", arr.length, " shown")) : null;
  return [shown, controls];
}

// ── Lazy tab chunks (v3.64) ────────────────────────────────────────────────
// Heavy tabs (Treasuries, Earnings Ops, Patterns discovery, Backtest Lab)
// live in dist/tab-*.min.js chunks that are NOT part of the initial page
// load. loadChunk() injects the script on first activation and caches the
// promise for the session; LazyTab renders a skeleton while it arrives and
// the real component (a window export the chunk publishes) afterwards.
// Version comes from the app.min.js tag so chunk URLs bust caches in
// lock-step with the main bundle.
const _CHUNKS = new Map(); // chunk name -> load promise
// A chunk's version is a hash of the CHUNK's own bytes, stamped into
// index.html by the build. It used to be the app bundle's hash, which meant
// changing a tab chunk alone left its URL identical — and dist/* is served
// `immutable, max-age=31536000`, so every browser that had already opened
// that tab kept the old code for a year and no amount of redeploying could
// reach it. The app hash remains only as a fallback for a page served before
// the manifest existed.
function chunkVersion(name) {
  try {
    const own = (window.__CHUNK_V || {})[name];
    if (own) return own;
    const s = document.querySelector('script[src*="dist/app.min.js"]');
    const m = s && /[?&]v=([^&]+)/.exec(s.src);
    return m ? m[1] : null;
  } catch (e) {
    return null;
  }
}
function loadChunk(name) {
  if (_CHUNKS.has(name)) return _CHUNKS.get(name);
  const v = chunkVersion(name);
  const p = new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = `dist/${name}.min.js${v ? `?v=${v}` : ""}`;
    s.async = true;
    s.onload = () => resolve(true);
    s.onerror = () => {
      _CHUNKS.delete(name);
      reject(new Error(`${name} failed to load`));
    };
    document.head.appendChild(s);
  });
  _CHUNKS.set(name, p);
  return p;
}
function LazyTab({
  chunk,
  component,
  label,
  ...props
}) {
  const [, bump] = useState(0);
  const [err, setErr] = useState(null);
  const Comp = window[component];
  useEffect(() => {
    if (Comp || err) return;
    let stop = false;
    loadChunk(chunk).then(() => {
      if (!stop) bump(x => x + 1);
    }).catch(e => {
      if (!stop) setErr(e);
    });
    return () => {
      stop = true;
    };
  }, [chunk, Comp, err]);
  if (Comp) return /*#__PURE__*/React.createElement(Comp, props);
  if (err) return /*#__PURE__*/React.createElement("div", {
    className: "card lz-fail"
  }, /*#__PURE__*/React.createElement("div", {
    className: "kicker"
  }, label || component), /*#__PURE__*/React.createElement("div", {
    className: "lz-fail-msg"
  }, "This section failed to load (", String(err.message || err), ") \u2014 usually a dropped connection."), /*#__PURE__*/React.createElement("button", {
    className: "card-error-btn",
    onClick: () => {
      setErr(null);
      bump(x => x + 1);
    }
  }, "Retry"));
  return /*#__PURE__*/React.createElement("div", {
    className: "card lz-loading",
    "aria-busy": "true",
    "aria-label": `Loading ${label || component}…`
  }, /*#__PURE__*/React.createElement("div", {
    className: "skel skel-line",
    style: {
      width: "34%"
    }
  }), /*#__PURE__*/React.createElement("div", {
    className: "skel skel-line",
    style: {
      width: "88%"
    }
  }), /*#__PURE__*/React.createElement("div", {
    className: "skel skel-line",
    style: {
      width: "72%"
    }
  }), /*#__PURE__*/React.createElement("div", {
    className: "skel skel-line",
    style: {
      width: "80%"
    }
  }));
}

// ── Finviz embed helper (v3.25) ─────────────────────────────────────────────
// The Finviz tab renders finviz.com INSIDE the dashboard via an iframe. That
// only works when the user has installed the JerryTrade Finviz Helper — a
// tiny user-consented browser extension (official declarativeNetRequest API)
// whose sole capability is letting THIS dashboard embed finviz.com. The
// helper's content script announces itself by setting
// documentElement.dataset.finvizHelper and firing 'finviz-helper-ready'.
// No proxying, no scraping: Finviz loads straight from Finviz's servers with
// the user's own cookies, so the real Elite login and account data apply.
const FINVIZ = {
  base() {
    return localStorage.getItem("jerry_finviz_base") === "free" ? "https://finviz.com" : "https://elite.finviz.com";
  },
  setBase(v) {
    try {
      localStorage.setItem("jerry_finviz_base", v);
    } catch (e) {}
  },
  follow() {
    return localStorage.getItem("jerry_finviz_follow") !== "0";
  },
  // default ON
  setFollow(v) {
    try {
      localStorage.setItem("jerry_finviz_follow", v ? "1" : "0");
    } catch (e) {}
  },
  quoteUrl(sym) {
    return `${this.base()}/quote.ashx?t=${encodeURIComponent(sym)}&p=d`;
  },
  helperPresent() {
    try {
      return document.documentElement.dataset.finvizHelper === "1";
    } catch (e) {
      return false;
    }
  },
  isMobile() {
    try {
      return /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
    } catch (e) {
      return false;
    }
  }
};

// ── TradingView embed helper (v3.33) ────────────────────────────────────────
// Mirror of FINVIZ for tradingview.com — same helper extension (v2.0+)
// unlocks the frame; the in-frame script reports the active chart symbol.
const TVIEW = {
  chartUrl(sym) {
    return `https://www.tradingview.com/chart/?symbol=${encodeURIComponent(sym)}`;
  },
  url(path) {
    return `https://www.tradingview.com${path}`;
  },
  follow() {
    return localStorage.getItem("jerry_tv_follow") !== "0";
  },
  // default ON
  setFollow(v) {
    try {
      localStorage.setItem("jerry_tv_follow", v ? "1" : "0");
    } catch (e) {}
  },
  helperVersion() {
    try {
      return parseFloat(document.documentElement.dataset.finvizHelperVersion || "0");
    } catch (e) {
      return 0;
    }
  },
  // The RAW string for display: helperVersion() parses to a Number for
  // comparison, and "3.0" as a Number renders as "3".
  helperVersionLabel() {
    try {
      return document.documentElement.dataset.finvizHelperVersion || "";
    } catch (e) {
      return "";
    }
  },
  // Learned paths (v3.73c). The server can only DERIVE a Simply Wall St URL —
  // their sector/company slugs are their own and their pages can't be fetched
  // server-side to verify a guess (Cloudflare). When the frame reports the
  // real path for a symbol, remember it and prefer it forever after, so a bad
  // guess self-corrects the first time you land on the right page.
  LEARN_KEY: "jerry_sws_paths_v1",
  learned() {
    try {
      return JSON.parse(localStorage.getItem(this.LEARN_KEY) || "{}") || {};
    } catch (e) {
      return {};
    }
  },
  learnedUrl(sym) {
    const p = this.learned()[(sym || "").toUpperCase()];
    return p ? "https://simplywall.st" + p : null;
  },
  learn(sym, path) {
    if (!sym || typeof path !== "string" || !path.startsWith("/stocks/")) return false;
    try {
      const all = this.learned();
      const key = sym.toUpperCase();
      // Store the company root, dropping tab suffixes like /health or /past.
      const m = /^(\/stocks\/[a-z]{2}\/[^/]+\/[a-z]+-[a-z.\-]+\/[^/]+)/.exec(path);
      const clean = m ? m[1] : path;
      if (all[key] === clean) return false;
      all[key] = clean;
      const keys = Object.keys(all);
      if (keys.length > 400) delete all[keys[0]]; // bound the store
      localStorage.setItem(this.LEARN_KEY, JSON.stringify(all));
      return true;
    } catch (e) {
      return false;
    }
  }
};

// ── Unusual Whales embed helper (v3.34) ─────────────────────────────────────
// UW does NOT block framing, so the embed works even without the helper;
// helper v2.1+ makes the LOGIN persist inside the frame (cookie handling).
const UWHALES = {
  stockUrl(sym) {
    return `https://unusualwhales.com/stock/${encodeURIComponent(sym)}/overview`;
  },
  url(path) {
    return `https://unusualwhales.com${path}`;
  },
  follow() {
    return localStorage.getItem("jerry_uw_follow") !== "0";
  },
  // default ON
  setFollow(v) {
    try {
      localStorage.setItem("jerry_uw_follow", v ? "1" : "0");
    } catch (e) {}
  }
};

// The one place the CURRENT helper version is written in the frontend.
// Five separate bugs in this feature were a version literal drifting from its
// source of truth (APP_VERSION cache-buster, chip label, banner text,
// announce.js, the cookie-setup chip). test_helper_swssync.js asserts this
// constant equals the shipped manifest's version, and every component reads
// it from here — never a local literal.
const HELPER_LATEST = "3.9";

// Simply Wall St (v3.73). Unlike the other three, its per-ticker URL is not
// derivable from the symbol alone — the path carries Simply Wall St's own
// sector and company slugs — so the frame src comes from /api/site_link.
// Everything else (frame, follow toggle, two-way sync) matches UWHALES.
const SWST = {
  url(path) {
    return `https://simplywall.st${path}`;
  },
  home() {
    return "https://simplywall.st/stocks";
  },
  follow() {
    return localStorage.getItem("jerry_sws_follow") !== "0";
  },
  // default ON
  setFollow(v) {
    try {
      localStorage.setItem("jerry_sws_follow", v ? "1" : "0");
    } catch (e) {}
  },
  // Simply Wall St BLOCKS framing, so the panel is unusable without the
  // helper — it reads the version the extension stamps on <html>.
  helperVersion() {
    try {
      return parseFloat(document.documentElement.dataset.finvizHelperVersion || "0");
    } catch (e) {
      return 0;
    }
  },
  // The RAW string for display: helperVersion() parses to a Number for
  // comparison, and "3.0" as a Number renders as "3".
  helperVersionLabel() {
    try {
      return document.documentElement.dataset.finvizHelperVersion || "";
    } catch (e) {
      return "";
    }
  },
  // Learned paths (v3.73c). The server can only DERIVE a Simply Wall St URL —
  // their sector/company slugs are their own and their pages can't be fetched
  // server-side to verify a guess (Cloudflare). When the frame reports the
  // real path for a symbol, remember it and prefer it forever after, so a bad
  // guess self-corrects the first time you land on the right page.
  LEARN_KEY: "jerry_sws_paths_v1",
  learned() {
    try {
      return JSON.parse(localStorage.getItem(this.LEARN_KEY) || "{}") || {};
    } catch (e) {
      return {};
    }
  },
  learnedUrl(sym) {
    const p = this.learned()[(sym || "").toUpperCase()];
    return p ? "https://simplywall.st" + p : null;
  },
  learn(sym, path) {
    if (!sym || typeof path !== "string" || !path.startsWith("/stocks/")) return false;
    try {
      const all = this.learned();
      const key = sym.toUpperCase();
      // Store the company root, dropping tab suffixes like /health or /past.
      const m = /^(\/stocks\/[a-z]{2}\/[^/]+\/[a-z]+-[a-z.\-]+\/[^/]+)/.exec(path);
      const clean = m ? m[1] : path;
      if (all[key] === clean) return false;
      all[key] = clean;
      const keys = Object.keys(all);
      if (keys.length > 400) delete all[keys[0]]; // bound the store
      localStorage.setItem(this.LEARN_KEY, JSON.stringify(all));
      return true;
    } catch (e) {
      return false;
    }
  }
};

// ── The permanent frame (v4.92) ────────────────────────────────────────────
//
// The ten market charts, the four high/low rails and the two bottom feeds are
// the FRAME: they are outside the workspace's scrolling box, so scrolling a
// long panel or switching tools can never move them off screen. Everything
// below exists because the workspace is now its own scroll container rather
// than the window.
//
// PHONE_Q is the one place the phone breakpoint is written. It used to be
// repeated as a literal in a dozen media queries and two components, which is
// how the mobile bottom bar and the bottom tapes ended up fighting over the
// same edge at slightly different widths.
const PHONE_Q = "(max-width: 900px)";
// Where the Focus rules apply (v5.01): the desktop grid's own breakpoint.
// The switch, the key and the CSS all read this one line, so none of the
// three can claim focus is on where the frame has a different shape.
const FOCUS_FRAME_Q = "(min-width: 1081px)";

// …and then v4.95 wrote a SECOND definition, in CSS only. A rotated phone is
// 956x440 — past `max-width: 900px` — so the stylesheet grew a branch keyed on
// height to drawer the sidebar there. The components never heard about it, and
// the two halves disagreed about what a phone is:
//
//   * Trade and Scanners kept the 904px chip strip the searchable picker was
//     added to replace (found by a review bot);
//   * and the four high/low rails stayed mounted at `display: none` with the
//     tabbed card absent, so all four lists were fetched and unreachable —
//     which is the exact defect the permanent frame was built to end.
//
// So there are two questions here, and they are not the same question:
//
//   useIsPhone()      — is the viewport NARROW? Partners with the width-keyed
//                       `max-width: 900px` CSS: the mobile header and the bar
//                       controls inside it, the watchlist's one-card-per-row
//                       layout. Answer no in landscape and those stay desktop,
//                       which is what their stylesheets do too.
//   useIsPhoneFrame() — is the FRAME in phone mode: sidebar in a drawer, one
//                       column, no room for furniture? True in landscape too.
//                       Partners with the branch below.
//
// Pick by which stylesheet the component has to agree with. The union is
// written once, here, from the same two numbers the CSS branch uses.
const SHORT_LANDSCAPE_Q = "(max-height: 560px) and (max-width: 1180px)";
const PHONE_FRAME_Q = `${PHONE_Q}, ${SHORT_LANDSCAPE_Q}`;
function useMediaQuery(query) {
  const [hit, setHit] = useState(() => {
    try {
      return window.matchMedia(query).matches;
    } catch (e) {
      return false;
    }
  });
  useEffect(() => {
    let mq;
    try {
      mq = window.matchMedia(query);
    } catch (e) {
      return;
    }
    const on = () => setHit(mq.matches);
    on();
    // addEventListener is the modern API; addListener is the Safari <14
    // fallback, which matters because this decides where the rails MOUNT.
    if (mq.addEventListener) mq.addEventListener("change", on);else if (mq.addListener) mq.addListener(on);
    return () => {
      if (mq.removeEventListener) mq.removeEventListener("change", on);else if (mq.removeListener) mq.removeListener(on);
    };
  }, [query]);
  return hit;
}

// Phone/tablet layout? Components use this to CHOOSE A MOUNT POINT (the
// high/low rails render as fixed side columns on desktop and as one tabbed
// card inside the workspace on a phone) — CSS cannot move DOM.
function useIsPhone() {
  return useMediaQuery(PHONE_Q);
}

// True wherever the FRAME is in phone mode — narrow, or a phone on its side.
// See the note above PHONE_Q for which of the two to use.
function useIsPhoneFrame() {
  return useMediaQuery(PHONE_FRAME_Q);
}

// The workspace's scrolling element. Before the frame this was the window, so
// every "scroll to top" and every remembered scroll position went through
// window.scrollY. Those all read/write HERE now — a window scroll would move
// nothing, silently.
function workspaceEl() {
  try {
    return document.querySelector(".main");
  } catch (e) {
    return null;
  }
}
function workspaceScrollTop() {
  const el = workspaceEl();
  return el ? el.scrollTop : 0;
}
function scrollWorkspaceTo(y, smooth) {
  const el = workspaceEl();
  if (!el) return;
  try {
    el.scrollTo({
      top: y,
      behavior: smooth ? "smooth" : "auto"
    });
  } catch (e) {
    el.scrollTop = y;
  }
}

// ── One vocabulary for "where did this number come from" (v4.92) ───────────
//
// The app can show a live quote, last Friday's cached scan, a modeled
// probability and a measured base rate on ONE screen. They used to look
// identical, so a green LIVE badge in the corner read as a claim about every
// panel under it. Each kind below is a different claim, and the tooltip says
// which — the timestamp belongs to the RESULT, not to the page.
const DATA_STATUS = {
  live: {
    label: "Live",
    cls: "ds-live",
    tip: "A live quote — this number is being updated right now."
  },
  close: {
    label: "Last close",
    cls: "ds-close",
    tip: "The last completed session's close, not a live price."
  },
  cached: {
    label: "Cached scan",
    cls: "ds-cached",
    tip: "The stored result of an earlier scan. Nothing has been re-measured since it ran."
  },
  modeled: {
    label: "Modeled",
    cls: "ds-modeled",
    tip: "An estimate from a model, not something that was observed. It can be wrong in ways a measurement cannot."
  },
  measured: {
    label: "Measured",
    cls: "ds-measured",
    tip: "Counted from this stock's own history — what actually happened, not what a model expects."
  },
  loading: {
    label: "Loading",
    cls: "ds-loading",
    tip: "Still fetching. Nothing here is final until it lands."
  },
  none: {
    label: "Unavailable",
    cls: "ds-none",
    tip: "The source did not answer. That is a fault on our side, not a quiet market."
  },
  // "Has not run yet" is NOT "unavailable". A board that nobody has asked to
  // scan yet is the ordinary state before the open; a source that refused to
  // answer is a fault. Showing the fault wording for the ordinary state is
  // the same mistake in the opposite direction from the one this vocabulary
  // exists to prevent — it manufactures alarm instead of hiding it.
  pending: {
    label: "Not scanned yet",
    cls: "ds-pending",
    tip: "Nothing has been scanned for this board yet. That is ordinary — the scan runs on its own schedule during the session, and you can run it now with Refresh."
  }
};

// `at` is the time the RESULT belongs to — spelled out, never ISO on screen.
function fmtStatusAt(at) {
  if (!at) return null;
  try {
    const d = at instanceof Date ? at : new Date(at);
    if (isNaN(d.getTime())) return String(at);
    return d.toLocaleString("en-US", {
      month: "long",
      day: "numeric",
      year: "numeric",
      hour: "numeric",
      minute: "2-digit"
    });
  } catch (e) {
    return String(at);
  }
}
function DataStatus({
  kind,
  at,
  note,
  label
}) {
  const k = DATA_STATUS[kind] || DATA_STATUS.none;
  const when = fmtStatusAt(at);
  const tip = [k.tip, when ? `As of ${when}.` : null, note || null].filter(Boolean).join(" ");
  return /*#__PURE__*/React.createElement("span", {
    className: `ds-badge ${k.cls}`,
    title: tip
  }, /*#__PURE__*/React.createElement("span", {
    className: "ds-dot",
    "aria-hidden": "true"
  }), /*#__PURE__*/React.createElement("span", {
    className: "ds-lbl"
  }, label || k.label), when && /*#__PURE__*/React.createElement("span", {
    className: "ds-at"
  }, when));
}

// ── Long explanations, out of the way but not gone (v4.92) ─────────────────
//
// Several boards spend the top of the panel — the most valuable space on the
// screen — explaining themselves, and put the verdict underneath. The review
// measured this on Sold Into Strength: an introduction, then scan metadata,
// then the actual answer. The explanation is not noise and must not be cut;
// it just should not come first. This is a plain <details>, so it is
// keyboard-reachable, findable by the browser's own search when open, and
// costs one line when closed.
function PanelMethod({
  label,
  children,
  open
}) {
  return /*#__PURE__*/React.createElement("details", {
    className: "panel-method",
    open: open || undefined
  }, /*#__PURE__*/React.createElement("summary", {
    title: "The reasoning behind this board \u2014 what it measures, and what it refuses to claim."
  }, label || "Method — what this board measures"), /*#__PURE__*/React.createElement("div", {
    className: "panel-method-body"
  }, children));
}

// One compact line for a board's answer: the verdict, why, and what to do
// next. Everything else on the panel is supporting material.
function PanelVerdict({
  tone,
  verdict,
  reason,
  at,
  tip,
  children
}) {
  return /*#__PURE__*/React.createElement("div", {
    className: `panel-verdict pv-${tone || "neutral"}`,
    title: tip
  }, /*#__PURE__*/React.createElement("span", {
    className: "pv-badge"
  }, verdict), reason && /*#__PURE__*/React.createElement("span", {
    className: "pv-reason"
  }, reason), at && /*#__PURE__*/React.createElement("span", {
    className: "pv-at",
    title: "When this answer was worked out."
  }, fmtStatusAt(at)), children && /*#__PURE__*/React.createElement("span", {
    className: "pv-actions"
  }, children));
}

// ── Local section navigation for long pages (v4.92) ────────────────────────
//
// Trade is ~12,000 CSS pixels tall and Scanners stacks thirteen tools, so a
// panel you want twice a day can be a thirty-second hunt. This builds the
// index FROM THE RENDERED PAGE rather than from a hand-kept list: every card
// heading inside the active panel becomes an anchor. A list would have to be
// edited every time a panel is added, and nothing would enforce that — the
// panel would simply stop being reachable from the index while still being on
// the page. Reading the DOM cannot go stale that way.
function SectionNav({
  tab,
  active,
  groups,
  label
}) {
  const [items, setItems] = useState([]);
  const [hereId, setHere] = useState(null);
  // The phone's picker: a sheet in the same shape as the tool picker, because
  // that shape already solved "too many destinations to sit in a row".
  const [pick, setPick] = useState(false);
  const [find, setFind] = useState("");
  // The frame's question, not the width's: in landscape the sidebar is a
  // drawer and there is no room for a 904px strip either.
  const isPhone = useIsPhoneFrame();
  const scan = React.useCallback(() => {
    // A destination is not one panel: Trade alone is nine separate
    // `<TabPanel tab="trade">` blocks interleaved with other tabs, so this
    // walks ALL of them in document order.
    const roots = document.querySelectorAll(`.tab-panel[data-tab="${tab}"]`);
    if (!roots.length) {
      setItems([]);
      return;
    }
    const out = [];
    const seen = new Set();
    roots.forEach(root => root.querySelectorAll(".card").forEach(card => {
      if (card.closest(".card") !== card) return; // top-level cards only
      if (!card.getClientRects().length) return; // not on screen at all
      const h = card.querySelector(".kicker, h2, h3, .card-title");
      const text = h ? (h.textContent || "").trim() : "";
      if (!text || seen.has(text)) return;
      if (!card.id) {
        card.id = "sec-" + text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
      }
      seen.add(text);
      // Long headings carry live detail — "Roll candidates · if you're
      // already short the suggested strike" is sixty-two characters. A length
      // cap dropped exactly those two panels out of the index while leaving
      // them on the page, which is the failure this component exists to
      // avoid. The CHIP is shortened; the entry is never discarded, and the
      // full heading stays in the tooltip.
      const short = text.length > 34 ? text.slice(0, 32).replace(/[\s·—-]+$/, "") + "…" : text;
      out.push({
        id: card.id,
        text,
        short,
        group: groups && groups(text) || ""
      });
    }));
    // Ordered by group, then by where the panel sits on the page. The natural
    // document order interleaves the four groups, so an index that followed it
    // printed "Opportunities" three separate times.
    if (groups) {
      const rank = new Map();
      out.forEach(it => {
        if (it.group && !rank.has(it.group)) rank.set(it.group, rank.size);
      });
      // A panel this map does not know still appears — at the end, under no
      // label. Falling through to "not in the index" is how a new panel would
      // quietly stop being reachable from here.
      const at = g => g && rank.has(g) ? rank.get(g) : rank.size + 1;
      out.sort((a, b) => at(a.group) - at(b.group));
    }
    setItems(out);
  }, [tab, groups]);
  useEffect(() => {
    if (!active) return;
    const t1 = setTimeout(scan, 400);
    const t2 = setTimeout(scan, 2500);
    return () => {
      clearTimeout(t1);
      clearTimeout(t2);
    };
  }, [active, scan]);
  // Which section is on screen now, so the chip row says where you are.
  useEffect(() => {
    if (!active || !items.length) return;
    const root = workspaceEl();
    if (!root) return;
    const onScroll = () => {
      let best = null,
        bestTop = -Infinity;
      const top = root.getBoundingClientRect().top + 90;
      for (const it of items) {
        const el = document.getElementById(it.id);
        if (!el) continue;
        const t = el.getBoundingClientRect().top;
        if (t <= top && t > bestTop) {
          bestTop = t;
          best = it.id;
        }
      }
      setHere(best);
    };
    onScroll();
    root.addEventListener("scroll", onScroll, {
      passive: true
    });
    return () => root.removeEventListener("scroll", onScroll);
  }, [active, items]);
  if (!active || items.length < 3) return null;
  const go = id => {
    const el = document.getElementById(id);
    const root = workspaceEl();
    if (!el || !root) return;
    const y = root.scrollTop + el.getBoundingClientRect().top - root.getBoundingClientRect().top - 8;
    scrollWorkspaceTo(y, true);
  };

  // On a phone this was a horizontally scrolling strip of seventeen chips with
  // their labels clipped: pinned to the top, and still no help in reaching a
  // panel near the bottom. The tool picker solved the same problem — too many
  // destinations for a row — with a searchable sheet, and it works, so this is
  // that shape. The desktop keeps the strip, where the labels fit and the row
  // shows where you are.
  if (isPhone) {
    const here = items.find(i => i.id === hereId);
    return /*#__PURE__*/React.createElement(React.Fragment, null, /*#__PURE__*/React.createElement("nav", {
      className: "secnav secnav-phone",
      "aria-label": label || "Sections on this page"
    }, /*#__PURE__*/React.createElement("button", {
      type: "button",
      className: "secnav-open",
      onClick: () => setPick(true),
      title: "Every panel on this page, searchable. Nothing is hidden \u2014 this only moves you to one."
    }, /*#__PURE__*/React.createElement("span", {
      className: "secnav-lbl-sm"
    }, "Jump to"), /*#__PURE__*/React.createElement("span", {
      className: "secnav-here"
    }, here ? here.short || here.text : "a section"), /*#__PURE__*/React.createElement("span", {
      className: "secnav-count"
    }, items.length))), pick && /*#__PURE__*/React.createElement("div", {
      className: "tabsheet-overlay",
      onClick: () => {
        setPick(false);
        setFind("");
      }
    }, /*#__PURE__*/React.createElement("div", {
      className: "tabsheet secnav-sheet",
      role: "dialog",
      "aria-label": label || "Sections on this page",
      onClick: e => e.stopPropagation()
    }, /*#__PURE__*/React.createElement("div", {
      className: "tabsheet-head"
    }, /*#__PURE__*/React.createElement("span", null, label || "Sections"), /*#__PURE__*/React.createElement("button", {
      className: "tabsheet-x",
      "aria-label": "Close",
      onClick: () => {
        setPick(false);
        setFind("");
      }
    }, "\u2715")), /*#__PURE__*/React.createElement("input", {
      className: "tabsheet-find",
      type: "search",
      autoFocus: true,
      placeholder: "Find a panel on this page\u2026",
      "aria-label": "Find a panel",
      value: find,
      onChange: e => setFind(e.target.value)
    }), /*#__PURE__*/React.createElement("div", {
      className: "tabsheet-scroll"
    }, (() => {
      const q = find.trim().toLowerCase();
      const shown = q ? items.filter(i => i.text.toLowerCase().includes(q)) : items;
      if (!shown.length) {
        return /*#__PURE__*/React.createElement("div", {
          className: "secnav-none"
        }, "No panel on this page matches \u201C", find, "\u201D.");
      }
      let g = null;
      return shown.map(it => {
        const head = it.group && it.group !== g ? /*#__PURE__*/React.createElement("div", {
          className: "tabsheet-glbl",
          key: it.id + "-g"
        }, it.group) : null;
        g = it.group || g;
        return /*#__PURE__*/React.createElement(React.Fragment, {
          key: it.id
        }, head, /*#__PURE__*/React.createElement("button", {
          type: "button",
          className: `tabsheet-btn secnav-pick${hereId === it.id ? " on" : ""}`,
          title: `Jump to ${it.text}`,
          onClick: () => {
            go(it.id);
            setPick(false);
            setFind("");
          }
        }, it.text));
      });
    })()))));
  }
  let lastGroup = null;
  return /*#__PURE__*/React.createElement("nav", {
    className: "secnav",
    "aria-label": label || "Sections on this page",
    title: "Jump to a panel on this page. Every panel is still here \u2014 this only moves you to it."
  }, /*#__PURE__*/React.createElement("span", {
    className: "secnav-lbl"
  }, "On this page"), /*#__PURE__*/React.createElement("span", {
    className: "secnav-lbl-sm",
    "aria-hidden": "true"
  }, "Jump to"), /*#__PURE__*/React.createElement("div", {
    className: "secnav-row"
  }, items.map(it => {
    const head = it.group && it.group !== lastGroup ? /*#__PURE__*/React.createElement("span", {
      key: it.id + "-g",
      className: "secnav-group"
    }, it.group) : null;
    lastGroup = it.group || lastGroup;
    return /*#__PURE__*/React.createElement(React.Fragment, {
      key: it.id
    }, head, /*#__PURE__*/React.createElement("button", {
      type: "button",
      className: `secnav-btn${hereId === it.id ? " on" : ""}`,
      onClick: () => go(it.id),
      title: `Jump to ${it.text}`
    }, it.short || it.text));
  })));
}

// ── one throttle clock for the whole app ────────────────────────────────
//
// The broker throttles the CONNECTION, not one request. Three cards each
// running their own backoff means three independent waves of retries at a
// broker that just asked for fewer — which is how a short throttle turns
// into a long one. So the wait is shared: whoever hits it first sets the
// clock, everyone else reads it, and the escalation is counted once.
//
// Times are epoch milliseconds. The budget resets after a clean stretch,
// so an unrelated throttle an hour later starts from the short wait again.
const THROTTLE_STEPS = [3, 8, 20]; // seconds
const THROTTLE_FORGET_MS = 120000; // quiet this long ⇒ start over
const _THROTTLE = {
  until: 0,
  tries: 0,
  last: 0
};

// Register a throttle and return the shared wait in seconds, or null when
// the budget is spent and the caller should stop retrying and say so.
function throttleHit() {
  const now = Date.now();
  if (now - _THROTTLE.last > THROTTLE_FORGET_MS) _THROTTLE.tries = 0;
  _THROTTLE.last = now;
  // Someone else is already waiting — join their wait rather than adding
  // a second clock on top of it.
  if (_THROTTLE.until > now) {
    return Math.max(1, Math.ceil((_THROTTLE.until - now) / 1000));
  }
  if (_THROTTLE.tries >= THROTTLE_STEPS.length) return null;
  const wait = THROTTLE_STEPS[_THROTTLE.tries];
  _THROTTLE.tries += 1;
  _THROTTLE.until = now + wait * 1000;
  return wait;
}

// Is a throttle wait in effect right now? Used to keep the notice in one
// place instead of repeating the same sentence in every card.
function throttleWaiting() {
  return Date.now() < _THROTTLE.until;
}
function throttleClear() {
  _THROTTLE.until = 0;
  _THROTTLE.tries = 0;
}

// ── an answer belongs to the question it was asked for (v5.51) ──────────
//
// Switch from AAPL to TSLA while AAPL's answer is still on its way, and the
// late answer was drawn under TSLA's name. Pass what the answer will be
// about; the function that comes back says, when the answer lands, whether
// the card still shows what it showed when the request was made:
//   const still = useStillOn(ticker);
//   const load = async () => { const d = await …; if (still()) setData(d); };
// Clearing the old numbers on a switch is the card's own effect.
function useStillOn(...about) {
  const key = about.join("|");
  const now = useRef(key);
  now.current = key;
  useEffect(() => () => {
    now.current = null;
  }, []); // off the page: nobody is asking
  return () => now.current === key;
}

// The body of an answer that worked. A failed one throws with the server's own
// reason, so it cannot be read as an answer with no rows (v5.51).
async function okJson(r) {
  const d = await r.json().catch(() => null);
  if (r.ok && d && d.ok !== false) return d;
  throw new Error(d && (d.error || d.reason) || `the dashboard's server answered HTTP ${r.status}`);
}

// Follows a job on the server until it ends: onEnd(error, result), once. The
// server keeps jobs in memory, so a restart loses them: "unknown job" was
// asked for again for ever, under a spinner (v5.51). So was one that never
// answered; ten failed reads in a row end it.
function pollJob(ref, ask, ms, onEnd, onProgress) {
  let failed = 0,
    over = false;
  if (ref.current) clearInterval(ref.current);
  const id = ref.current = setInterval(async () => {
    let s = null;
    try {
      s = await (await ask()).json();
    } catch (_) {/* counted below */}
    if (over || ref.current !== id) return;
    if (s && s.status) {
      failed = 0;
      if (s.progress && onProgress) onProgress(s.progress);
      if (s.status !== "done" && s.status !== "error") return;
    } else if (!(s && s.error === "unknown job") && ++failed < 10) return;
    over = true;
    clearInterval(id);
    ref.current = null;
    if (!s || !s.status) onEnd(s && s.error === "unknown job" ? "The app restarted and this run was lost. Start it again." : "The app stopped answering. Start it again.");else onEnd(s.result && s.result.error || (s.status === "error" ? s.error || "the run failed" : null), s.result);
  }, ms);
}

// Shared US date format (M-D-YYYY, e.g. 6-19-2026) used app-wide.
function fmtUSDate(s) {
  if (!s) return "—";
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(s));
  if (!m) return String(s);
  return `${+m[2]}-${+m[3]}-${m[1]}`;
}
Object.assign(window, {
  etNextFridayISO,
  etTodayISO,
  isoDay,
  daysUntil,
  weeklyExpiryAfter,
  fridayIsHoliday,
  useState,
  useEffect,
  useMemo,
  useRef,
  skipWhenHidden,
  useStillOn,
  okJson,
  pollJob,
  ACCENT_PRESETS,
  fmt$M,
  fmtPct,
  fmtVol,
  fmt$,
  CardErrorBoundary,
  TABS,
  TAB_KEY,
  TAB_GROUPS,
  RootErrorBoundary,
  fmtUSDate,
  sharedJson,
  sharedJsonAge,
  loadChunk,
  LazyTab,
  useBoundedList,
  FINVIZ,
  TVIEW,
  UWHALES,
  SWST,
  HELPER_LATEST,
  throttleHit,
  throttleWaiting,
  throttleClear,
  sectorSourceTip,
  PHONE_Q,
  PHONE_FRAME_Q,
  FOCUS_FRAME_Q,
  useMediaQuery,
  useIsPhone,
  useIsPhoneFrame,
  workspaceEl,
  workspaceScrollTop,
  scrollWorkspaceTo,
  DATA_STATUS,
  DataStatus,
  fmtStatusAt,
  SectionNav,
  PanelMethod,
  PanelVerdict
});
})();
