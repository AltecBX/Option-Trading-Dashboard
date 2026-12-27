(function () {
// charts.jsx
// SVG charts. PriceChart, ReturnsChart (bars), DayBarChart, PLChart (generic legs).

const {
  useMemo,
  useState,
  useRef,
  useEffect
} = React;

// ── helpers ────────────────────────────────────────────────────────────────

// A candle needs FOUR numbers. lightweight-charts throws "Value is null" out
// of its Candlestick constructor if any one of open/high/low/close is missing,
// and the throw escapes into the page: one uncaught error per render attempt,
// a dozen in ten seconds, and the chart never draws.
//
// Two of the three call sites filtered on `close != null` alone, which is the
// field a forming bar is LEAST likely to be missing, and the third did not
// filter at all. At the 9:30 open the first bar of the session arrives with a
// null `open` and every chart on the page started throwing.
//
// The rule is: a bar that is not complete is not drawn. Carrying the previous
// close forward would also silence it, but this is a trading app and a price
// nobody printed must never appear on a chart — a gap in the series is honest,
// an invented candle is not. Volume is allowed to be missing; it is drawn as
// zero on its own series and cannot throw.
function isCompleteBar(o, h, l, c) {
  return [o, h, l, c].every(isDrawable);
}
// The same rule for a one-value point: line, area and histogram series reject
// null the same way the candlestick does. NaN passes a `!= null` check and
// fails inside the library, so this asks for a real number, not a non-null.
function isDrawable(v) {
  return v != null && typeof v === "number" && isFinite(v);
}

// A series is INDEXED BY TIME, and lightweight-charts requires those times to
// be strictly ascending. Hand it a repeat or a step backwards and its index
// can no longer find a bar: the renderer throws "Value is null" on every
// frame, the chart never draws, and the console fills — the same failure mode
// an incomplete bar causes, from a different direction.
//
// Upstream is where a duplicate should be prevented (app.jsx's dateKey is the
// one that let today's live bar sit beside today's real one). This is the
// boundary that stops any such mistake from taking the page down. A repeat
// keeps the LATER point, because the live bar is the newer truth about that
// day; a step backwards is dropped, because there is no honest way to place
// it.
function ascendingByTime(points) {
  const out = [];
  for (const p of points || []) {
    if (!p || p.time == null) continue;
    const prev = out.length ? out[out.length - 1] : null;
    if (prev == null || p.time > prev.time) {
      out.push(p);
      continue;
    }
    if (p.time === prev.time) out[out.length - 1] = p;
    // else: out of order — dropped.
  }
  return out;
}
function fmt$(v, d = 2) {
  return "$" + (v >= 0 ? v.toFixed(d) : "-" + (-v).toFixed(d));
}
function fmtPct(v, d = 2) {
  return (v >= 0 ? "+" : "") + v.toFixed(d) + "%";
}
function fmtDate(d, opts = {
  month: "short",
  day: "numeric"
}) {
  return d.toLocaleDateString("en-US", opts);
}
// Labels in an axis gutter must not sit on one another — and a label that is
// DROPPED to avoid that makes the chart lie, because the line it belongs to is
// still drawn. So a colliding label is MOVED, never removed: it steps just
// past the one already placed, in the direction it was already heading, and is
// kept inside the plot. `fixed` are labels that cannot move (the axis ends).
function placeGutterLabels(fixed, movers, minGap, lo, hi) {
  const taken = (fixed || []).slice();
  const out = [];
  for (const m of (movers || []).slice().sort((a, b) => a.y - b.y)) {
    let y = m.y;
    // Bounded: each pass clears one neighbour, and there are never more
    // labels than passes.
    for (let pass = 0; pass < 8; pass++) {
      let hit = null;
      for (const t of taken) if (Math.abs(y - t) < minGap) {
        hit = t;
        break;
      }
      if (hit === null) break;
      y = y >= hit ? hit + minGap : hit - minGap;
    }
    y = Math.min(hi, Math.max(lo, y));
    taken.push(y);
    out.push(Object.assign({}, m, {
      y
    }));
  }
  return out;
}
function niceTicks(min, max, target = 6) {
  const range = max - min;
  if (range <= 0) return [min];
  const rough = range / target;
  const mag = Math.pow(10, Math.floor(Math.log10(rough)));
  const norm = rough / mag;
  const step = (norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10) * mag;
  const start = Math.ceil(min / step) * step;
  const out = [];
  for (let v = start; v <= max + 1e-9; v += step) out.push(v);
  return out;
}

// ── TradingView (Lightweight Charts) price chart for the Trade tab ─────────
// Real TradingView charting engine. Honors chartStyle (candles/area/ohlc),
// MA50/MA200/EMA21 toggles, and overlays the trade-relevant levels (current
// price, suggested call/put strikes, expected range) + earnings markers.
// Native-feeling touch zoom for Lightweight-Charts (v3.97). The library's
// built-in pinch is coarse on phones — a small finger move slams the zoom to
// its limit and it's hard to recover. We disable it (handleScale.pinch:false)
// and drive the visible logical range ourselves: zoom tracks finger spread
// 1:1, anchored at the pinch midpoint, span clamped to [7 bars, 1.5× data].
// Double-tap = back to the chart's home view. Returns a detach function.
function attachTouchZoom(el, chart, {
  getBarCount,
  onDoubleTap
} = {}) {
  let pinch = null; // {d0, from, to, anchor} while two fingers down
  let hadPinch = false; // suppress the tap logic after a pinch ends
  let tap = null; // {x, y, moved} for double-tap detection
  let lastTap = 0;
  const dist = t => Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY);
  const onStart = e => {
    if (e.touches.length === 2) {
      e.preventDefault();
      e.stopPropagation();
      hadPinch = true;
      const ts = chart.timeScale();
      const lr = ts.getVisibleLogicalRange();
      if (!lr) return;
      const rect = el.getBoundingClientRect();
      const x = (e.touches[0].clientX + e.touches[1].clientX) / 2 - rect.left;
      let anchor = null;
      try {
        anchor = ts.coordinateToLogical(x);
      } catch (err) {}
      if (anchor == null || !isFinite(anchor)) anchor = (lr.from + lr.to) / 2;
      pinch = {
        d0: dist(e.touches),
        from: lr.from,
        to: lr.to,
        anchor
      };
    } else if (e.touches.length === 1) {
      tap = {
        x: e.touches[0].clientX,
        y: e.touches[0].clientY,
        moved: false
      };
    }
  };
  const onMove = e => {
    if (e.touches.length === 2 && pinch) {
      e.preventDefault();
      e.stopPropagation();
      const k = pinch.d0 / Math.max(dist(e.touches), 1); // spread fingers → k<1 → zoom in
      const span0 = pinch.to - pinch.from;
      const maxSpan = Math.max((getBarCount ? getBarCount() : 500) * 1.5, 60);
      const span = Math.min(Math.max(span0 * k, 7), maxSpan);
      const frac = (pinch.anchor - pinch.from) / span0;
      const from = pinch.anchor - frac * span;
      try {
        chart.timeScale().setVisibleLogicalRange({
          from,
          to: from + span
        });
      } catch (err) {}
    } else if (e.touches.length === 1 && tap && !tap.moved) {
      if (Math.hypot(e.touches[0].clientX - tap.x, e.touches[0].clientY - tap.y) > 12) tap.moved = true;
    }
  };
  const onEnd = e => {
    if (e.touches.length < 2) pinch = null;
    if (e.touches.length === 0) {
      if (hadPinch) {
        hadPinch = false;
        lastTap = 0;
        tap = null;
        return;
      }
      if (tap && !tap.moved) {
        const now = Date.now();
        if (now - lastTap < 300) {
          lastTap = 0;
          if (onDoubleTap) onDoubleTap();
        } else lastTap = now;
      }
      tap = null;
    }
  };
  const optsA = {
    passive: false,
    capture: true
  };
  const optsE = {
    capture: true
  };
  el.addEventListener("touchstart", onStart, optsA);
  el.addEventListener("touchmove", onMove, optsA);
  el.addEventListener("touchend", onEnd, optsE);
  el.addEventListener("touchcancel", onEnd, optsE);
  return () => {
    el.removeEventListener("touchstart", onStart, optsA);
    el.removeEventListener("touchmove", onMove, optsA);
    el.removeEventListener("touchend", onEnd, optsE);
    el.removeEventListener("touchcancel", onEnd, optsE);
  };
}

// ── Market cap, shared by the Trade, 1-minute and swing charts (v5.47) ──
// The axis in $T/$B. The strip and the volume sit under the candles, where
// the market-cap scale runs down to zero and below: those labels are left
// blank, not "$0.00K" or "-$10.00T".
function capPriceFormat(more = 0) {
  const MC = window.MarketCap;
  return {
    type: "custom",
    formatter: v => v <= 0 ? "" : MC.fmtCap(v, more),
    minMove: 1
  };
}
// The shares outstanding as a step line in a strip of its own under the
// candles, with a dot on the bar each count begins on (`cap.starts`, worked
// out on the whole series, Codex #431). `rows` carry `cap` (capBars);
// `timeOf(row)` is the chart's time for it. Returns the series.
function addShareStrip(chart, rows, timeOf, margins = SHARE_MARGINS) {
  const LC = window.LightweightCharts,
    MC = window.MarketCap;
  const strip = chart.addLineSeries({
    color: "rgba(56,189,248,0.9)",
    lineWidth: 2,
    lineType: LC.LineType && LC.LineType.WithSteps || 1,
    priceScaleId: "shares",
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
    priceFormat: {
      type: "custom",
      formatter: MC.fmtShares,
      minMove: 1
    }
  });
  chart.priceScale("shares").applyOptions({
    scaleMargins: margins
  });
  const live = (rows || []).filter(r => r && timeOf(r) != null);
  strip.setData(ascendingByTime(live.map(r => r.cap ? {
    time: timeOf(r),
    value: r.cap.shares
  } : {
    time: timeOf(r)
  })));
  const marks = live.filter(r => r.cap && r.cap.starts).map(r => ({
    time: timeOf(r),
    position: "inBar",
    color: "rgba(56,189,248,1)",
    shape: "circle",
    size: 0.2
  }));
  try {
    strip.setMarkers(ascendingByTime(marks));
  } catch (e) {}
  return strip;
}
// The candles' own scale makes room for the strip in market cap.
const CAP_MARGINS = {
    top: 0.08,
    bottom: 0.32
  },
  PRICE_MARGINS = {
    top: 0.2,
    bottom: 0.1
  };
const VOL_MARGINS = {
    top: 0.85,
    bottom: 0
  },
  SHARE_MARGINS = {
    top: 0.72,
    bottom: 0.17
  };

// ── RSI and the probability cone, shared by the SVG and TradingView charts (v5.49) ──
// RSI14, Wilder's smoothing, standard 14-period: null until period+1
// closes have accumulated. `closes` is one unbroken run.
function rsiWilder(closes, period = 14) {
  const out = new Array(closes.length).fill(null);
  if (closes.length < period + 1) return out;
  let gains = 0,
    losses = 0;
  for (let i = 1; i <= period; i++) {
    const ch = closes[i] - closes[i - 1];
    if (ch >= 0) gains += ch;else losses -= ch;
  }
  let avgGain = gains / period;
  let avgLoss = losses / period;
  out[period] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);
  for (let i = period + 1; i < closes.length; i++) {
    const ch = closes[i] - closes[i - 1];
    const g = ch > 0 ? ch : 0;
    const l = ch < 0 ? -ch : 0;
    avgGain = (avgGain * (period - 1) + g) / period;
    avgLoss = (avgLoss * (period - 1) + l) / period;
    out[i] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);
  }
  return out;
}
// The RSI line's colour by zone: overbought red, oversold green.
function rsiColor(last, up = "#22c55e", down = "#ef4444", neutral = "rgb(150, 130, 220)") {
  return last == null ? neutral : last >= 70 ? down : last <= 30 ? up : neutral;
}
// The probability cone `tDays` out: [low, high] of the ±k·σ band around
// `spot`, lognormal. Implied volatility is quoted over a calendar year and
// `tDays` are calendar days, so σ a day = IV / √365 (v5.51: √252 drew every
// cone a fifth too wide).
function coneBand(spot, ivAnnualized, tDays, k) {
  const sigmaT = ivAnnualized * Math.sqrt(Math.max(0, tDays) / 365);
  return [spot * Math.exp(-k * sigmaT), spot * Math.exp(k * sigmaT)];
}
// The TradingView chart's cone colour. Not the theme's accent: that is an
// oklch() colour, which the chart library cannot parse.
const CONE_COLOR = "rgba(20,184,166,0.9)";
// The averages' colours, for the lines, the legend and the buttons alike
// (v5.51: the legend's blue was the EMA 21, the chart's the 200-day).
const MA_COLORS = {
  ema21: "#a855f7",
  ma50: "#eab308",
  ma200: "#3b82f6"
};
// With RSI on, the TradingView chart grows by a quarter (as the SVG chart
// grows its RSI pane) and every other scale keeps to the top 80%: the RSI
// has the band under them all to itself.
const RSI_SHARE = 0.2,
  RSI_MARGINS = {
    top: 0.83,
    bottom: 0.02
  };
function withRsiRoom(m, on) {
  if (!on) return m;
  const f = 1 - RSI_SHARE;
  return {
    top: m.top * f,
    bottom: 1 - f * (1 - m.bottom)
  };
}
// What a chart says above itself in market cap (capState's answer): why it
// shows the price instead, or where market cap starts, and the history's
// own warnings, folded.
function CapNotes({
  view
}) {
  if (!view) return null;
  if (!view.draw) return /*#__PURE__*/React.createElement("div", {
    className: "chart-range-note cap-note",
    role: "status"
  }, view.note);
  if (!window.LightweightCharts) return /*#__PURE__*/React.createElement("div", {
    className: "chart-range-note cap-note",
    role: "status"
  }, "Market cap needs the chart library, which didn't load. Showing price.");
  return /*#__PURE__*/React.createElement(React.Fragment, null, view.notes.map((n, i) => /*#__PURE__*/React.createElement("div", {
    key: i,
    className: "chart-range-note cap-note",
    role: "status"
  }, n)), view.warnings.length > 0 && /*#__PURE__*/React.createElement("details", {
    className: "cap-about"
  }, /*#__PURE__*/React.createElement("summary", null, "About these share counts (", view.warnings.length, " ", view.warnings.length === 1 ? "note" : "notes", ")"), /*#__PURE__*/React.createElement("ul", null, view.warnings.map((w, i) => /*#__PURE__*/React.createElement("li", {
    key: i
  }, w))), view.source && /*#__PURE__*/React.createElement("div", {
    className: "cap-source"
  }, view.source, ".")));
}

// Market cap (v5.46): with `cap` (window.MarketCap.capState's answer) the
// bars are market caps, the axis reads $2.95T, the moving averages are
// worked out on the market cap, every price line is moved to what the
// company is worth at that price with today's share count, and a step line
// of the shares outstanding runs under the candles with a dot at each
// filing. A line above the chart shows the sum for the bar under the cursor.
//
// `daily` is the window on show; `full` is the series it was cut from. The
// averages are worked out on `full` and drawn for the window, so MA200 is
// there on a 120-day chart and right at its left edge (Codex, #431).
//
// RSI and the probability cone (v5.49): the toggles used to reach only the
// SVG fallback. RSI14 runs in a band of its own under the volume, the chart
// growing to make room, worked out like the averages: on `full`, in
// unbroken stretches, then cut to the window. In market cap it is the
// market cap's RSI. The cone fans ±1σ/±2σ from the current price to the
// expiry over the weekdays ahead; in market cap at today's share count,
// and not at all without one (as the strike lines).
function TVPriceChart({
  daily,
  full = null,
  expHigh,
  expLow,
  emHigh,
  emLow,
  callStrike,
  putStrike,
  currentPrice,
  chartStyle = "candles",
  earnings,
  showMA50 = false,
  showMA200 = false,
  showEMA21 = false,
  showRSI = false,
  showProbCone = false,
  ivAnnualized = null,
  dteToExp = null,
  levels = null,
  resetKey = "",
  cap = null
}) {
  const LC = window.LightweightCharts;
  const MC = window.MarketCap;
  const capMode = !!(cap && MC);
  const wrapRef = React.useRef(null);
  const chartRef = React.useRef(null);
  const mainRef = React.useRef(null);
  const volRef = React.useRef(null);
  const extraRef = React.useRef({
    lines: [],
    series: []
  });
  const rsiRef = React.useRef({
    series: null,
    lines: []
  });
  const coneRef = React.useRef([]);
  const dailyRef = React.useRef(daily);
  dailyRef.current = daily; // touch-zoom reads the live length
  const norm = s => {
    const m = /^(\d{4}-\d{2}-\d{2})/.exec(String(s));
    return m ? m[1] : new Date(s).toISOString().slice(0, 10);
  };

  // Create the chart + volume series ONCE (not on every style toggle). Keeping
  // chartStyle out of these deps means switching candles/area/ohlc no longer
  // tears down and rebuilds the whole chart — and your zoom/pan is preserved.
  React.useEffect(() => {
    if (!LC || !wrapRef.current) return;
    const el = wrapRef.current;
    const chart = LC.createChart(el, {
      width: el.clientWidth,
      height: el.clientHeight || 460,
      layout: {
        background: {
          type: "solid",
          color: "transparent"
        },
        textColor: "#9aa4b2",
        fontFamily: "JetBrains Mono, ui-monospace, monospace"
      },
      grid: {
        vertLines: {
          color: "rgba(255,255,255,0.04)"
        },
        horzLines: {
          color: "rgba(255,255,255,0.06)"
        }
      },
      rightPriceScale: {
        borderColor: "rgba(255,255,255,0.1)"
      },
      // minBarSpacing (v5.44): the library's 0.5px floor fits about six
      // years of daily bars across a desktop chart; 10Y needs ten.
      timeScale: {
        borderColor: "rgba(255,255,255,0.1)",
        rightOffset: 14,
        minBarSpacing: 0.1
      },
      crosshair: {
        mode: LC.CrosshairMode.Normal
      },
      // Mobile touch (v3.97): built-in pinch OFF — attachTouchZoom drives a
      // smooth, anchored pinch instead. Horizontal drag pans the chart,
      // vertical swipes stay with the page.
      handleScale: {
        mouseWheel: true,
        pinch: false,
        axisPressedMouseMove: true
      },
      handleScroll: {
        mouseWheel: true,
        pressedMouseMove: true,
        horzTouchDrag: true,
        vertTouchDrag: false
      }
    });
    const vol = chart.addHistogramSeries({
      priceFormat: {
        type: "volume"
      },
      priceScaleId: "vol"
    });
    chart.priceScale("vol").applyOptions({
      scaleMargins: VOL_MARGINS
    });
    chartRef.current = chart;
    volRef.current = vol;
    el.__chart = chart; // the render tests read the visible range
    el.__parts = () => ({
      main: mainRef.current,
      vol: volRef.current,
      lines: extraRef.current.lines,
      series: extraRef.current.series,
      rsi: rsiRef.current.series,
      rsiLines: rsiRef.current.lines,
      cone: coneRef.current
    });
    const detachTouch = attachTouchZoom(el, chart, {
      getBarCount: () => (dailyRef.current || []).length,
      onDoubleTap: () => {
        try {
          chart.timeScale().fitContent();
        } catch (e) {}
      }
    });
    // Height too (v5.49): the chart grows when the RSI is on.
    const ro = new window.ResizeObserver(() => {
      const w = wrapRef.current;
      if (w) chart.applyOptions({
        width: w.clientWidth,
        height: w.clientHeight || 460
      });
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
      detachTouch();
      el.__chart = null;
      el.__parts = null;
      try {
        chart.remove();
      } catch (e) {}
      chartRef.current = null;
      mainRef.current = null;
      volRef.current = null;
      rsiRef.current = {
        series: null,
        lines: []
      };
      coneRef.current = [];
    };
  }, [LC]);

  // Add/swap ONLY the main price series when the style changes. The chart
  // itself survives, so the toggle is instant.
  React.useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    let main;
    if (chartStyle === "area") main = chart.addAreaSeries({
      lineColor: "#22c55e",
      topColor: "rgba(34,197,94,0.35)",
      bottomColor: "rgba(34,197,94,0.02)",
      lineWidth: 2
    });else if (chartStyle === "ohlc") main = chart.addBarSeries({
      upColor: "#22c55e",
      downColor: "#ef4444"
    });else main = chart.addCandlestickSeries({
      upColor: "#22c55e",
      downColor: "#ef4444",
      borderUpColor: "#22c55e",
      borderDownColor: "#ef4444",
      wickUpColor: "#22c55e",
      wickDownColor: "#ef4444"
    });
    mainRef.current = main;
    return () => {
      try {
        chart.removeSeries(main);
      } catch (e) {}
      if (mainRef.current === main) mainRef.current = null;
    };
  }, [LC, chartStyle]);
  React.useEffect(() => {
    if (!mainRef.current || !daily || !daily.length) return;
    // `close` alone was the old guard; a candle needs all four.
    const drawn = d => d && (chartStyle === "area" ? d.close != null && isFinite(d.close) : isCompleteBar(d.open, d.high, d.low, d.close));
    const rows = daily.filter(drawn);
    // A day with no share count has no market cap. It stays on the axis as
    // an empty slot, so the time scale (and your zoom) are the price
    // chart's, and an empty stretch says plainly where there is no count.
    const axis = capMode ? daily.filter(d => d && d.date != null) : rows;
    const point = d => !drawn(d) ? {
      time: norm(d.date)
    } : chartStyle === "area" ? {
      time: norm(d.date),
      value: d.close
    } : {
      time: norm(d.date),
      open: d.open,
      high: d.high,
      low: d.low,
      close: d.close
    };
    mainRef.current.applyOptions({
      priceFormat: capMode ? capPriceFormat() : {
        type: "price",
        precision: 2,
        minMove: 0.01
      }
    });
    mainRef.current.setData(ascendingByTime(axis.map(point)));
    const up = d => {
      const b = drawn(d) ? d : d.px || d;
      return b.close >= b.open;
    };
    const hasVol = axis.some(d => d.volume);
    if (volRef.current) volRef.current.setData(hasVol ? ascendingByTime(axis.map(d => ({
      time: norm(d.date),
      value: d.volume || 0,
      color: up(d) ? "rgba(34,197,94,0.3)" : "rgba(239,68,68,0.3)"
    }))) : []);
  }, [daily, chartStyle, capMode]); // eslint-disable-line react-hooks/exhaustive-deps

  // Where each scale sits: the candles make room for the share strip in
  // market cap, and everything keeps to the top 80% while the RSI is on.
  React.useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    chart.priceScale("right").applyOptions({
      scaleMargins: withRsiRoom(capMode ? CAP_MARGINS : PRICE_MARGINS, showRSI)
    });
    chart.priceScale("vol").applyOptions({
      scaleMargins: withRsiRoom(VOL_MARGINS, showRSI)
    });
  }, [LC, capMode, showRSI]);

  // Fit the time scale when the WINDOW changes (a new symbol or range, a new
  // day's bar), NOT on a style toggle and NOT on each update of today's live
  // candle: the quote poll rebuilds `daily` every 15 seconds, and fitting on
  // every one threw away your zoom and pan within seconds (v5.44).
  const fitKeyRef = React.useRef("");
  React.useEffect(() => {
    if (!chartRef.current || !daily || !daily.length) return;
    const key = `${resetKey}|${norm(daily[0].date)}|${norm(daily[daily.length - 1].date)}|${daily.length}`;
    if (key === fitKeyRef.current) return;
    fitKeyRef.current = key;
    chartRef.current.timeScale().fitContent();
  }, [daily, resetKey]);

  // What the averages and the RSI run over: the whole series, in unbroken
  // stretches of bars. In market cap a day with no share count ends one,
  // rather than being averaged across. Only the window's part is drawn.
  const closeRuns = () => {
    const series = full && full.length ? full : daily;
    const runs = [];
    if (capMode) {
      let run = [];
      series.forEach(d => {
        if (d && isDrawable(d.close)) run.push(d);else if (run.length) {
          runs.push(run);
          run = [];
        }
      });
      if (run.length) runs.push(run);
    } else runs.push(series.filter(d => d && isDrawable(d.close)));
    return runs;
  };
  React.useEffect(() => {
    const chart = chartRef.current,
      main = mainRef.current;
    if (!chart || !main || !daily || !daily.length) return;
    extraRef.current.series.forEach(s => {
      try {
        chart.removeSeries(s);
      } catch (e) {}
    });
    extraRef.current.lines.forEach(pl => {
      try {
        main.removePriceLine(pl);
      } catch (e) {}
    });
    extraRef.current = {
      lines: [],
      series: []
    };
    const from = norm(daily[0].date),
      to = norm(daily[daily.length - 1].date);
    const runs = closeRuns();
    const inWindow = out => out.filter(p => p.time >= from && p.time <= to);
    const sma = n => {
      const out = [];
      runs.forEach(rows => {
        let s = 0;
        rows.forEach((d, i) => {
          s += d.close;
          if (i >= n) s -= rows[i - n].close;
          if (i >= n - 1) out.push({
            time: norm(d.date),
            value: s / n
          });
        });
      });
      return inWindow(out);
    };
    const ema = n => {
      const k = 2 / (n + 1);
      const out = [];
      runs.forEach(rows => {
        let prev = null;
        rows.forEach((d, i) => {
          prev = prev == null ? d.close : d.close * k + prev * (1 - k);
          if (i >= n - 1) out.push({
            time: norm(d.date),
            value: prev
          });
        });
      });
      return inWindow(out);
    };
    const fmtOpt = capMode ? {
      priceFormat: capPriceFormat()
    } : {};
    const addLine = (data, color) => {
      if (!data.length) return;
      const s = chart.addLineSeries(Object.assign({
        color,
        lineWidth: 1,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false
      }, fmtOpt));
      s.setData(data);
      extraRef.current.series.push(s);
    };
    if (showMA50) addLine(sma(50), MA_COLORS.ma50);
    if (showMA200) addLine(sma(200), MA_COLORS.ma200);
    if (showEMA21) addLine(ema(21), MA_COLORS.ema21);
    // In market-cap mode a price line is what the company is worth at that
    // price, with the share count that applies today, and its label keeps
    // the price: "call $150.00". No current count, no line (capState says).
    const pl = (price, color, style, title) => {
      if (price == null || !isFinite(+price)) return;
      let at = +price,
        label = title;
      if (capMode) {
        if (!cap.levelShares) return;
        at = +price * cap.levelShares;
        label = `${title} ${fmt$(+price)}`;
      }
      extraRef.current.lines.push(main.createPriceLine({
        price: at,
        color,
        lineWidth: 1,
        lineStyle: style,
        axisLabelVisible: true,
        title: label
      }));
    };
    pl(currentPrice, "rgba(255,255,255,0.6)", LC.LineStyle.Solid, "now");
    pl(callStrike, "#ef4444", LC.LineStyle.Dashed, "call");
    pl(putStrike, "#22c55e", LC.LineStyle.Dashed, "put");
    pl(expHigh, "rgba(234,179,8,0.85)", LC.LineStyle.Dotted, "exp hi");
    pl(expLow, "rgba(234,179,8,0.85)", LC.LineStyle.Dotted, "exp lo");
    // Options-implied expected-move band (v3.17) — distinct sky-blue dashed
    // lines so it never blends with the historical weekly band above.
    pl(emHigh, "rgba(56,189,248,0.9)", LC.LineStyle.Dashed, "EM hi");
    pl(emLow, "rgba(56,189,248,0.9)", LC.LineStyle.Dashed, "EM lo");
    // Prior High Recovery levels (v3.91) — named horizontal lines lifted up
    // from the Recovery tab. Kind→color mirrors the tab's own legend.
    const RCV_COLOR = {
      prior_high: "rgba(34,197,94,0.9)",
      correction_low: "rgba(234,179,8,0.9)",
      invalidation: "rgba(239,68,68,0.95)",
      bounce_high: "rgba(56,189,248,0.85)",
      higher_low: "rgba(168,85,247,0.85)"
    };
    (levels || []).forEach(lv => {
      if (!lv || lv.price == null) return;
      pl(lv.price, RCV_COLOR[lv.kind] || "rgba(148,163,184,0.7)", lv.kind === "invalidation" ? LC.LineStyle.Dashed : LC.LineStyle.Dotted, lv.label);
    });
    // The shares outstanding, in a strip of its own under the candles.
    if (capMode) extraRef.current.series.push(addShareStrip(chart, daily, d => d.date != null ? norm(d.date) : null, withRsiRoom(SHARE_MARGINS, showRSI)));
    if (earnings) {
      const m = [];
      (earnings.past || []).forEach(d => {
        const t = norm(d && d.date ? d.date : d);
        if (t) m.push({
          time: t,
          position: "belowBar",
          color: "#a855f7",
          shape: "circle",
          text: "E"
        });
      });
      if (earnings.next) m.push({
        time: norm(earnings.next),
        position: "aboveBar",
        color: "#a855f7",
        shape: "circle",
        text: "E"
      });
      m.sort((x, y) => x.time < y.time ? -1 : x.time > y.time ? 1 : 0);
      try {
        main.setMarkers(m);
      } catch (e) {}
    }
  }, [daily, full, currentPrice, callStrike, putStrike, expHigh, expLow, emHigh, emLow, showMA50, showMA200, showEMA21, showRSI, earnings, chartStyle, levels, capMode, cap]); // eslint-disable-line react-hooks/exhaustive-deps

  // RSI14 (v5.49) on a scale of its own, 0 to 100, in the band under the
  // volume, with the 70 and 30 guides. Coloured by where it ends, as the
  // SVG chart's.
  React.useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    if (rsiRef.current.series) {
      try {
        chart.removeSeries(rsiRef.current.series);
      } catch (e) {}
    }
    rsiRef.current = {
      series: null,
      lines: []
    };
    if (!showRSI || !daily || !daily.length) return;
    const from = norm(daily[0].date),
      to = norm(daily[daily.length - 1].date);
    const data = [];
    closeRuns().forEach(rows => {
      const vals = rsiWilder(rows.map(d => d.close));
      rows.forEach((d, i) => {
        const t = norm(d.date);
        if (vals[i] != null && t >= from && t <= to) data.push({
          time: t,
          value: vals[i]
        });
      });
    });
    if (!data.length) return;
    const s = chart.addLineSeries({
      priceScaleId: "rsi",
      color: rsiColor(data[data.length - 1].value),
      lineWidth: 1,
      title: "RSI 14",
      priceLineVisible: false,
      lastValueVisible: true,
      crosshairMarkerVisible: false,
      priceFormat: {
        type: "price",
        precision: 1,
        minMove: 0.1
      },
      autoscaleInfoProvider: () => ({
        priceRange: {
          minValue: 0,
          maxValue: 100
        }
      })
    });
    chart.priceScale("rsi").applyOptions({
      scaleMargins: RSI_MARGINS
    });
    s.setData(ascendingByTime(data));
    const guide = (price, color) => s.createPriceLine({
      price,
      color,
      lineWidth: 1,
      lineStyle: LC.LineStyle.Dashed,
      axisLabelVisible: false,
      title: String(price)
    });
    rsiRef.current = {
      series: s,
      lines: [guide(70, "rgba(239,68,68,0.55)"), guide(30, "rgba(34,197,94,0.55)")]
    };
  }, [daily, full, showRSI, capMode]); // eslint-disable-line react-hooks/exhaustive-deps

  // The probability cone (v5.49): ±1σ and ±2σ from the current price, out
  // over the weekdays to the expiry, which is `dteToExp` calendar days from
  // today, New York time: on a weekend the last bar is Friday's, and the
  // cone is measured from today, not from it (the SVG chart's math, coneBand). In market cap, at today's share
  // count; without one, none. Turning it on fits the chart so its end is
  // in view, and turning it off fits it back.
  const coneFitRef = React.useRef("");
  React.useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    coneRef.current.forEach(s => {
      try {
        chart.removeSeries(s);
      } catch (e) {}
    });
    coneRef.current = [];
    const spot = +currentPrice,
      mult = capMode ? cap.levelShares : 1;
    if (!showProbCone || !(ivAnnualized > 0) || !(dteToExp > 0) || !(spot > 0) || !mult || !daily || !daily.length) {
      if (coneFitRef.current) {
        coneFitRef.current = "";
        chart.timeScale().fitContent();
      }
      return;
    }
    const start = norm(daily[daily.length - 1].date),
      t0 = Date.parse(start + "T00:00:00Z");
    const today = new Date().toLocaleDateString("en-CA", {
      timeZone: "America/New_York"
    });
    const lag = Math.max(0, Math.round((Date.parse(today + "T00:00:00Z") - t0) / 86400000));
    const n = Math.max(1, Math.round(dteToExp)) + lag,
      dayAt = t => new Date(t0 + t * 86400000);
    const days = [];
    for (let t = lag + 1; t <= n; t++) {
      const wd = dayAt(t).getUTCDay();
      if (wd !== 0 && wd !== 6) days.push(t);
    }
    if (!days.length) days.push(n);
    const fmtOpt = capMode ? {
      priceFormat: capPriceFormat()
    } : {};
    const line = (k, side, title, style) => {
      const s = chart.addLineSeries(Object.assign({
        color: CONE_COLOR,
        lineWidth: 1,
        lineStyle: style,
        title,
        priceLineVisible: false,
        lastValueVisible: true,
        crosshairMarkerVisible: false
      }, fmtOpt));
      s.setData([{
        time: start,
        value: spot * mult
      }].concat(days.map(t => ({
        time: dayAt(t).toISOString().slice(0, 10),
        value: coneBand(spot, ivAnnualized, t - lag, k)[side] * mult
      }))));
      return s;
    };
    coneRef.current = [line(2, 1, "+2σ", LC.LineStyle.Dashed), line(1, 1, "+1σ", LC.LineStyle.Solid), line(1, 0, "-1σ", LC.LineStyle.Solid), line(2, 0, "-2σ", LC.LineStyle.Dashed)];
    const key = `${resetKey}|${norm(daily[0].date)}|${start}|${daily.length}|${n}`;
    if (key !== coneFitRef.current) {
      coneFitRef.current = key;
      chart.timeScale().fitContent();
    }
  }, [daily, showProbCone, ivAnnualized, dteToExp, currentPrice, capMode, cap, resetKey]); // eslint-disable-line react-hooks/exhaustive-deps

  // The day under the cursor, for the market-cap readout.
  const [hoverDay, setHoverDay] = React.useState(null);
  React.useEffect(() => {
    const chart = chartRef.current;
    setHoverDay(null);
    if (!chart || !capMode) return;
    const pad = n => String(n).padStart(2, "0");
    const onMove = param => {
      const t = param && param.time;
      setHoverDay(t == null ? null : typeof t === "string" ? t : typeof t === "object" ? `${t.year}-${pad(t.month)}-${pad(t.day)}` : new Date(t * 1000).toISOString().slice(0, 10));
    };
    chart.subscribeCrosshairMove(onMove);
    return () => {
      try {
        chart.unsubscribeCrosshairMove(onMove);
      } catch (e) {}
    };
  }, [LC, capMode]);
  if (!LC) return null;
  let shown = null;
  if (capMode) {
    const rowsNow = (daily || []).filter(Boolean);
    shown = hoverDay && rowsNow.find(d => norm(d.date) === hoverDay) || rowsNow.slice().reverse().find(d => d.cap) || rowsNow[rowsNow.length - 1];
  }
  // One shape in both modes: the chart lives in the second child, and a
  // root that changed shape would hand React a new node and lose it.
  return /*#__PURE__*/React.createElement(React.Fragment, null, capMode && /*#__PURE__*/React.createElement("div", {
    className: "cap-readout"
  }, MC.readout(shown, cap.hist)), /*#__PURE__*/React.createElement("div", {
    className: `tv-price-chart${showRSI ? " with-rsi" : ""}`,
    ref: wrapRef
  }));
}

// ── Candlestick / Area / OHLC ──────────────────────────────────────────────
function PriceChart({
  daily,
  expHigh,
  expLow,
  emHigh,
  emLow,
  callStrike,
  putStrike,
  currentPrice,
  chartStyle = "candles",
  colors,
  earnings,
  showMA50 = false,
  showMA200 = false,
  showEMA21 = false,
  showRSI = false,
  showProbCone = false,
  ivAnnualized = null,
  dteToExp = null,
  fullDailyLength = null,
  visibleStart = 0,
  onViewRangeChange = null
}) {
  const W = 1200;
  // RSI pane is conditional — grow the SVG when active instead of
  // compressing the price pane.
  const rsiH = showRSI ? 90 : 0;
  const rsiGap = showRSI ? 8 : 0;
  const H = 593 + rsiH + rsiGap;
  const padL = 56,
    padR = 16,
    padT = 28,
    padB = 36;
  const innerW = W - padL - padR,
    innerH = H - padT - padB;
  const gapH = 8;
  const macdH = 163;
  const priceH = innerH - macdH - gapH - rsiH - rsiGap;
  const macdTop = padT + priceH + gapH;
  const rsiTop = macdTop + macdH + rsiGap;
  const [hover, setHover] = useState(null);
  // Clear stale hover whenever the visible window changes. After a
  // zoom-in or pan, the previous hover index may no longer point to a
  // valid bar, which would crash on daily[hover].close. Reset to null
  // so the user has to re-hover.
  useEffect(() => {
    setHover(null);
  }, [daily.length, daily[0]?.date]);
  const svgRef = useRef(null);
  const [pan, setPan] = useState(null); // {startClientX, startStart, startEnd}

  // Convert a screen pixel X to a fractional bar index in the visible
  // window. The SVG uses viewBox="0 0 W H" so we scale pixels back to
  // viewBox space, subtract the left padding, then divide by the bar
  // pitch.
  const pixelToFrac = clientX => {
    if (!svgRef.current || !daily.length) return 0;
    const rect = svgRef.current.getBoundingClientRect();
    const vbX = (clientX - rect.left) / rect.width * W;
    const frac = (vbX - padL) / innerW;
    return Math.max(0, Math.min(1, frac));
  };

  // Wheel handler — zoom anchored on cursor. Scrolling up zooms in,
  // scrolling down zooms out. We compute the absolute index in the full
  // daily series under the cursor, then resize the window so that index
  // stays at the same screen position after zoom.
  // Note: React attaches wheel listeners as passive by default, which
  // means preventDefault inside the handler is ignored and the page
  // still scrolls. We register the wheel listener manually with
  // {passive: false} so we can actually block page scroll while zooming.
  const onWheelImpl = e => {
    if (!onViewRangeChange || !fullDailyLength || !daily.length) return;
    e.preventDefault();
    const cursorFrac = pixelToFrac(e.clientX);
    const visSize = daily.length;
    const absIdxAtCursor = visibleStart + cursorFrac * visSize;
    const stepRaw = Math.exp(-e.deltaY * 0.0015);
    const factor = Math.max(0.5, Math.min(2.0, stepRaw));
    let newSize = visSize * factor;
    newSize = Math.max(10, Math.min(fullDailyLength, newSize));
    let newStart = absIdxAtCursor - cursorFrac * newSize;
    let newEnd = newStart + newSize;
    if (newStart < 0) {
      newEnd -= newStart;
      newStart = 0;
    }
    if (newEnd > fullDailyLength) {
      newStart -= newEnd - fullDailyLength;
      newEnd = fullDailyLength;
    }
    newStart = Math.max(0, Math.round(newStart));
    newEnd = Math.min(fullDailyLength, Math.round(newEnd));
    if (newEnd - newStart < 10) return;
    onViewRangeChange([newStart, newEnd]);
  };
  useEffect(() => {
    const node = svgRef.current;
    if (!node) return;
    node.addEventListener("wheel", onWheelImpl, {
      passive: false
    });
    return () => node.removeEventListener("wheel", onWheelImpl);
  });

  // Pan: mousedown begins drag, global mousemove/mouseup track and
  // commit. We capture the starting visible range so deltas are
  // computed against that anchor. Shift+click is preserved for chain
  // wing selection so we explicitly opt out when shift is held.
  const onChartMouseDown = e => {
    if (!onViewRangeChange || !fullDailyLength || !daily.length) return;
    if (e.shiftKey) return;
    if (e.button !== 0) return;
    e.preventDefault();
    setPan({
      startClientX: e.clientX,
      startStart: visibleStart,
      startEnd: visibleStart + daily.length
    });
  };
  useEffect(() => {
    if (!pan) return;
    const onMove = e => {
      if (!svgRef.current) return;
      const rect = svgRef.current.getBoundingClientRect();
      const deltaPx = e.clientX - pan.startClientX;
      // Convert pixel delta to bar delta. Drag right = scroll back in
      // time (older bars come into view), so we negate.
      const pxPerBar = rect.width * (innerW / W) / Math.max(1, pan.startEnd - pan.startStart);
      const deltaBars = -deltaPx / pxPerBar;
      let newStart = pan.startStart + deltaBars;
      let newEnd = pan.startEnd + deltaBars;
      if (newStart < 0) {
        newEnd -= newStart;
        newStart = 0;
      }
      if (newEnd > fullDailyLength) {
        newStart -= newEnd - fullDailyLength;
        newEnd = fullDailyLength;
      }
      onViewRangeChange([Math.round(Math.max(0, newStart)), Math.round(Math.min(fullDailyLength, newEnd))]);
    };
    const onUp = () => setPan(null);
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    return () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
  }, [pan, fullDailyLength, onViewRangeChange]);

  // Reserve right-side projection space when the prob cone is on so the
  // ±1σ/±2σ fan has somewhere to actually fan into. Without this reserve,
  // xScale(lastIdx) lands at the chart's right edge and the cone has
  // zero width — it draws as a single vertical line and looks invisible.
  const projW = showProbCone && ivAnnualized && dteToExp > 0 ? innerW * 0.18 : 0;
  const dataW = innerW - projW;
  const {
    xScale,
    yScale,
    yMin,
    yMax
  } = useMemo(() => {
    if (!daily.length) return {
      xScale: () => 0,
      yScale: () => 0,
      yMin: 0,
      yMax: 0
    };
    const allHi = daily.map(d => d.high),
      allLo = daily.map(d => d.low);
    let yMin = Math.min(...allLo, putStrike || Infinity, expLow || Infinity, emLow || Infinity);
    let yMax = Math.max(...allHi, callStrike || 0, expHigh || 0, emHigh || 0);
    // Extend y-axis to include ±2σ cone bounds at full DTE so the cone
    // doesn't get clipped above or below the visible range.
    if (showProbCone && ivAnnualized && dteToExp > 0 && currentPrice > 0) {
      const [lo2, hi2] = coneBand(currentPrice, ivAnnualized, dteToExp, 2);
      yMax = Math.max(yMax, hi2);
      yMin = Math.min(yMin, lo2);
    }
    const pad = (yMax - yMin) * 0.08;
    yMin -= pad;
    yMax += pad;
    const xScale = i => padL + i / Math.max(1, daily.length - 1) * dataW;
    const yScale = v => padT + (1 - (v - yMin) / (yMax - yMin)) * priceH;
    return {
      xScale,
      yScale,
      yMin,
      yMax
    };
  }, [daily, expHigh, expLow, emHigh, emLow, callStrike, putStrike, priceH, dataW, showProbCone, ivAnnualized, dteToExp, currentPrice]);

  // MACD: use server-side values if present (preferred — already warmed up
  // across the full visible window). Fall back to client compute otherwise.
  const macdData = useMemo(() => {
    if (!daily.length) return null;
    if (daily.some(d => d.macd != null)) {
      return {
        macd: daily.map(d => d.macd ?? null),
        signal: daily.map(d => d.signal ?? null),
        hist: daily.map(d => d.hist ?? null)
      };
    }
    if (daily.length < 26) return null;
    const closes = daily.map(d => d.close);
    const ema = (vals, period) => {
      const out = new Array(vals.length).fill(null);
      if (vals.length < period) return out;
      let sum = 0;
      for (let i = 0; i < period; i++) sum += vals[i];
      out[period - 1] = sum / period;
      const k = 2 / (period + 1);
      for (let i = period; i < vals.length; i++) {
        out[i] = vals[i] * k + out[i - 1] * (1 - k);
      }
      return out;
    };
    const e12 = ema(closes, 12);
    const e26 = ema(closes, 26);
    const macdLine = e12.map((v, i) => v == null || e26[i] == null ? null : v - e26[i]);
    const firstValid = macdLine.findIndex(v => v != null);
    const signal = new Array(closes.length).fill(null);
    if (firstValid !== -1 && firstValid + 9 <= closes.length) {
      let sum = 0;
      for (let i = firstValid; i < firstValid + 9; i++) sum += macdLine[i];
      signal[firstValid + 8] = sum / 9;
      const k = 2 / 10;
      for (let i = firstValid + 9; i < closes.length; i++) {
        signal[i] = macdLine[i] * k + signal[i - 1] * (1 - k);
      }
    }
    const hist = macdLine.map((v, i) => v == null || signal[i] == null ? null : v - signal[i]);
    return {
      macd: macdLine,
      signal,
      hist
    };
  }, [daily]);
  const macdScale = useMemo(() => {
    if (!macdData) return null;
    const all = [];
    [macdData.macd, macdData.signal, macdData.hist].forEach(arr => {
      arr.forEach(v => {
        if (v != null) all.push(v);
      });
    });
    if (!all.length) return null;
    const absMax = Math.max(...all.map(Math.abs)) * 1.15 || 1;
    const mMin = -absMax,
      mMax = absMax;
    const yScaleM = v => macdTop + (1 - (v - mMin) / (mMax - mMin)) * macdH;
    return {
      mMin,
      mMax,
      yScaleM
    };
  }, [macdData, macdTop, macdH]);

  // RSI14 series — Wilder's smoothing, standard 14-period.
  // Returns null entries until period+1 closes have accumulated.
  const rsiData = useMemo(() => {
    if (!daily.length) return null;
    return {
      values: rsiWilder(daily.map(d => d.close ?? null))
    };
  }, [daily]);
  const rsiScale = useMemo(() => {
    if (!showRSI || !rsiData) return null;
    // Fixed 0-100 scale for RSI
    const yScaleR = v => rsiTop + (1 - v / 100) * rsiH;
    return {
      yScaleR
    };
  }, [showRSI, rsiData, rsiTop, rsiH]);
  const ticks = useMemo(() => niceTicks(yMin, yMax, 6), [yMin, yMax]);
  const xTicks = useMemo(() => {
    if (!daily.length) return [];
    const n = 6,
      out = [];
    for (let i = 0; i <= n; i++) {
      const idx = Math.round(i / n * (daily.length - 1));
      if (daily[idx]) out.push({
        idx,
        date: daily[idx].date
      });
    }
    return out;
  }, [daily]);
  const candleW = Math.max(2, innerW / daily.length * 0.65);

  // Map past earnings dates onto the closest daily bar index. Earnings often
  // print after-hours so the marker lands on the next session bar; that
  // matches how traders read the chart.
  const earningsMarkers = useMemo(() => {
    if (!earnings || !Array.isArray(earnings.past) || !daily.length) return [];
    const dailyTimes = daily.map(d => +new Date(d.date));
    const out = [];
    earnings.past.forEach(s => {
      const t = +new Date(s + "T16:00:00");
      if (Number.isNaN(t)) return;
      // require the earnings date to be within the chart window
      if (t < dailyTimes[0] - 86400000 || t > dailyTimes[dailyTimes.length - 1] + 86400000) return;
      let bestI = 0,
        bestD = Infinity;
      for (let i = 0; i < dailyTimes.length; i++) {
        const d = Math.abs(dailyTimes[i] - t);
        if (d < bestD) {
          bestD = d;
          bestI = i;
        }
      }
      out.push({
        idx: bestI,
        date: s
      });
    });
    return out;
  }, [earnings, daily]);

  // Render-empty fallback. After all hooks have been called (rules of
  // hooks compliance), if there's nothing to draw we render a minimal
  // placeholder rather than letting downstream JSX index into empty
  // arrays.
  if (!daily.length) {
    return /*#__PURE__*/React.createElement("div", {
      className: "chart-wrap"
    }, /*#__PURE__*/React.createElement("svg", {
      viewBox: `0 0 ${W} ${H}`,
      className: "chart-svg"
    }, /*#__PURE__*/React.createElement("text", {
      x: W / 2,
      y: H / 2,
      textAnchor: "middle",
      fill: colors?.fg3 || "#888",
      fontSize: "12",
      fontFamily: "ui-monospace, monospace"
    }, "No price data available")));
  }
  return /*#__PURE__*/React.createElement("div", {
    className: "chart-wrap",
    onMouseLeave: () => setHover(null)
  }, /*#__PURE__*/React.createElement("svg", {
    ref: svgRef,
    viewBox: `0 0 ${W} ${H}`,
    className: `chart-svg ${pan ? "is-panning" : ""}`,
    onMouseDown: onChartMouseDown
  }, ticks.map((t, i) => /*#__PURE__*/React.createElement("g", {
    key: i
  }, /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(t),
    y2: yScale(t),
    className: "grid"
  }), /*#__PURE__*/React.createElement("text", {
    x: padL - 8,
    y: yScale(t) + 4,
    className: "axis-text",
    textAnchor: "end"
  }, "$", t.toFixed(2)))), xTicks.map((t, i) => /*#__PURE__*/React.createElement("text", {
    key: i,
    x: xScale(t.idx),
    y: H - 10,
    className: "axis-text",
    textAnchor: "middle"
  }, fmtDate(t.date))), expHigh && expLow && /*#__PURE__*/React.createElement("g", null, /*#__PURE__*/React.createElement("rect", {
    x: padL,
    y: yScale(expHigh),
    width: innerW,
    height: yScale(expLow) - yScale(expHigh),
    fill: colors.band,
    opacity: "0.18"
  }), /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(expHigh),
    y2: yScale(expHigh),
    stroke: colors.band,
    strokeDasharray: "3 3",
    strokeWidth: "1",
    opacity: "0.6"
  }), /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(expLow),
    y2: yScale(expLow),
    stroke: colors.band,
    strokeDasharray: "3 3",
    strokeWidth: "1",
    opacity: "0.6"
  })), emHigh && emLow && /*#__PURE__*/React.createElement("g", null, /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(emHigh),
    y2: yScale(emHigh),
    stroke: "#38bdf8",
    strokeDasharray: "6 4",
    strokeWidth: "1.2",
    opacity: "0.85"
  }), /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(emLow),
    y2: yScale(emLow),
    stroke: "#38bdf8",
    strokeDasharray: "6 4",
    strokeWidth: "1.2",
    opacity: "0.85"
  }), /*#__PURE__*/React.createElement("text", {
    x: padL + 6,
    y: yScale(emHigh) - 5,
    className: "strike-label",
    fill: "#38bdf8"
  }, "EM ", fmt$(emHigh)), /*#__PURE__*/React.createElement("text", {
    x: padL + 6,
    y: yScale(emLow) + 13,
    className: "strike-label",
    fill: "#38bdf8"
  }, "EM ", fmt$(emLow))), chartStyle === "area" && (() => {
    const path = daily.map((d, i) => `${i === 0 ? "M" : "L"} ${xScale(i)} ${yScale(d.close)}`).join(" ");
    const fill = `${path} L ${xScale(daily.length - 1)} ${padT + priceH} L ${xScale(0)} ${padT + priceH} Z`;
    return /*#__PURE__*/React.createElement("g", null, /*#__PURE__*/React.createElement("path", {
      d: fill,
      fill: colors.up,
      opacity: "0.12"
    }), /*#__PURE__*/React.createElement("path", {
      d: path,
      fill: "none",
      stroke: colors.up,
      strokeWidth: "1.8"
    }));
  })(), chartStyle === "candles" && daily.map((d, i) => {
    const up = d.close >= d.open;
    const x = xScale(i);
    const yO = yScale(d.open),
      yC = yScale(d.close);
    return /*#__PURE__*/React.createElement("g", {
      key: i
    }, /*#__PURE__*/React.createElement("line", {
      x1: x,
      x2: x,
      y1: yScale(d.high),
      y2: yScale(d.low),
      stroke: up ? colors.up : colors.down,
      strokeWidth: "1"
    }), /*#__PURE__*/React.createElement("rect", {
      x: x - candleW / 2,
      y: Math.min(yO, yC),
      width: candleW,
      height: Math.max(1, Math.abs(yC - yO)),
      fill: up ? colors.up : colors.down
    }));
  }), chartStyle === "ohlc" && daily.map((d, i) => {
    const up = d.close >= d.open;
    const x = xScale(i);
    const yO = yScale(d.open),
      yC = yScale(d.close);
    const w = candleW * 0.6;
    return /*#__PURE__*/React.createElement("g", {
      key: i,
      stroke: up ? colors.up : colors.down,
      strokeWidth: "1.2"
    }, /*#__PURE__*/React.createElement("line", {
      x1: x,
      x2: x,
      y1: yScale(d.high),
      y2: yScale(d.low)
    }), /*#__PURE__*/React.createElement("line", {
      x1: x - w,
      x2: x,
      y1: yO,
      y2: yO
    }), /*#__PURE__*/React.createElement("line", {
      x1: x,
      x2: x + w,
      y1: yC,
      y2: yC
    }));
  }), (showEMA21 || showMA50 || showMA200) && (() => {
    const buildPath = key => {
      let cur = "";
      const segs = [];
      for (let i = 0; i < daily.length; i++) {
        const v = daily[i][key];
        if (v == null) {
          if (cur) segs.push(cur);
          cur = "";
          continue;
        }
        cur += `${cur === "" ? "M" : "L"} ${xScale(i)} ${yScale(v)} `;
      }
      if (cur) segs.push(cur);
      return segs.join(" ");
    };
    // Detect MA50 / MA200 crossovers within visible window. A cross
    // is recorded only when both averages are valid on both the prior
    // and current bar AND the relative position flips. Returns an
    // array of {idx, type: "golden"|"death", price}.
    const crosses = [];
    if (showMA50 && showMA200) {
      for (let i = 1; i < daily.length; i++) {
        const a50 = daily[i - 1].ma50,
          a200 = daily[i - 1].ma200;
        const b50 = daily[i].ma50,
          b200 = daily[i].ma200;
        if (a50 == null || a200 == null || b50 == null || b200 == null) continue;
        const wasBelow = a50 < a200,
          nowAbove = b50 > b200;
        const wasAbove = a50 > a200,
          nowBelow = b50 < b200;
        if (wasBelow && nowAbove) crosses.push({
          idx: i,
          type: "golden",
          price: daily[i].close
        });else if (wasAbove && nowBelow) crosses.push({
          idx: i,
          type: "death",
          price: daily[i].close
        });
      }
    }
    return /*#__PURE__*/React.createElement("g", null, showEMA21 && /*#__PURE__*/React.createElement("path", {
      d: buildPath("ema21"),
      fill: "none",
      stroke: MA_COLORS.ema21,
      strokeWidth: "1.5",
      opacity: "0.9"
    }), showMA50 && /*#__PURE__*/React.createElement("path", {
      d: buildPath("ma50"),
      fill: "none",
      stroke: MA_COLORS.ma50,
      strokeWidth: "1.6",
      opacity: "0.85"
    }), showMA200 && /*#__PURE__*/React.createElement("path", {
      d: buildPath("ma200"),
      fill: "none",
      stroke: MA_COLORS.ma200,
      strokeWidth: "1.8",
      opacity: "0.85"
    }), crosses.map((c, k) => {
      const cx = xScale(c.idx);
      const cy = yScale(c.price);
      const fill = c.type === "golden" ? colors.up : colors.down;
      const label = c.type === "golden" ? "GOLDEN" : "DEATH";
      return /*#__PURE__*/React.createElement("g", {
        key: `mx${k}`
      }, /*#__PURE__*/React.createElement("circle", {
        cx: cx,
        cy: cy,
        r: "6",
        fill: fill,
        stroke: "white",
        strokeWidth: "1.5",
        opacity: "0.95"
      }), /*#__PURE__*/React.createElement("rect", {
        x: cx + 8,
        y: cy - 14,
        width: "58",
        height: "14",
        rx: "3",
        fill: fill,
        opacity: "0.18",
        stroke: fill,
        strokeOpacity: "0.55"
      }), /*#__PURE__*/React.createElement("text", {
        x: cx + 12,
        y: cy - 4,
        fontSize: "9",
        fontWeight: "700",
        fill: fill,
        fontFamily: "ui-monospace, monospace",
        letterSpacing: "0.08em"
      }, label));
    }));
  })(), showProbCone && ivAnnualized && dteToExp > 0 && currentPrice > 0 && daily.length > 0 && (() => {
    const lastIdx = daily.length - 1;
    const xStart = xScale(lastIdx);
    const xEnd = padL + innerW; // full right edge — projection space
    if (xEnd <= xStart) return null;
    // Build smooth fan with ~24 sample points across the projection.
    const N = 24;
    const T_total = dteToExp;
    const sample = sigmaMult => {
      const upper = [];
      const lower = [];
      for (let i = 0; i <= N; i++) {
        const tDays = i / N * T_total;
        const [dnPrice, upPrice] = coneBand(currentPrice, ivAnnualized, tDays, sigmaMult);
        const x = xStart + (xEnd - xStart) * i / N;
        upper.push([x, yScale(upPrice)]);
        lower.push([x, yScale(dnPrice)]);
      }
      const path = `M ${upper[0][0]} ${upper[0][1]} ` + upper.slice(1).map(p => `L ${p[0]} ${p[1]}`).join(" ") + " " + lower.slice().reverse().map(p => `L ${p[0]} ${p[1]}`).join(" ") + " Z";
      // Stroke paths so the cone is visible even when fill is subtle.
      const upperLine = `M ${upper[0][0]} ${upper[0][1]} ` + upper.slice(1).map(p => `L ${p[0]} ${p[1]}`).join(" ");
      const lowerLine = `M ${lower[0][0]} ${lower[0][1]} ` + lower.slice(1).map(p => `L ${p[0]} ${p[1]}`).join(" ");
      return {
        fill: path,
        upperLine,
        lowerLine,
        lastUpper: upper[upper.length - 1],
        lastLower: lower[lower.length - 1]
      };
    };
    const s2 = sample(2);
    const s1 = sample(1);
    // Vertical separator marking the projection start
    return /*#__PURE__*/React.createElement("g", null, /*#__PURE__*/React.createElement("line", {
      x1: xStart,
      y1: padT,
      x2: xStart,
      y2: padT + priceH,
      stroke: colors.accent,
      strokeWidth: "1",
      strokeDasharray: "2 4",
      opacity: "0.3"
    }), /*#__PURE__*/React.createElement("path", {
      d: s2.fill,
      fill: colors.accent,
      fillOpacity: "0.07",
      stroke: "none"
    }), /*#__PURE__*/React.createElement("path", {
      d: s1.fill,
      fill: colors.accent,
      fillOpacity: "0.13",
      stroke: "none"
    }), /*#__PURE__*/React.createElement("path", {
      d: s2.upperLine,
      fill: "none",
      stroke: colors.accent,
      strokeWidth: "1",
      strokeDasharray: "3 3",
      opacity: "0.55"
    }), /*#__PURE__*/React.createElement("path", {
      d: s2.lowerLine,
      fill: "none",
      stroke: colors.accent,
      strokeWidth: "1",
      strokeDasharray: "3 3",
      opacity: "0.55"
    }), /*#__PURE__*/React.createElement("path", {
      d: s1.upperLine,
      fill: "none",
      stroke: colors.accent,
      strokeWidth: "1.4",
      opacity: "0.85"
    }), /*#__PURE__*/React.createElement("path", {
      d: s1.lowerLine,
      fill: "none",
      stroke: colors.accent,
      strokeWidth: "1.4",
      opacity: "0.85"
    }), /*#__PURE__*/React.createElement("line", {
      x1: xStart,
      y1: yScale(currentPrice),
      x2: xEnd,
      y2: yScale(currentPrice),
      stroke: colors.accent,
      strokeWidth: "1",
      strokeDasharray: "2 3",
      opacity: "0.4"
    }), /*#__PURE__*/React.createElement("text", {
      x: s2.lastUpper[0] - 4,
      y: s2.lastUpper[1] - 3,
      fontSize: "10",
      textAnchor: "end",
      fill: colors.accent,
      fontFamily: "ui-monospace, monospace",
      opacity: "0.7"
    }, "+2\u03C3"), /*#__PURE__*/React.createElement("text", {
      x: s1.lastUpper[0] - 4,
      y: s1.lastUpper[1] - 3,
      fontSize: "10",
      textAnchor: "end",
      fill: colors.accent,
      fontFamily: "ui-monospace, monospace",
      opacity: "0.85"
    }, "+1\u03C3"), /*#__PURE__*/React.createElement("text", {
      x: s1.lastLower[0] - 4,
      y: s1.lastLower[1] + 11,
      fontSize: "10",
      textAnchor: "end",
      fill: colors.accent,
      fontFamily: "ui-monospace, monospace",
      opacity: "0.85"
    }, "-1\u03C3"), /*#__PURE__*/React.createElement("text", {
      x: s2.lastLower[0] - 4,
      y: s2.lastLower[1] + 11,
      fontSize: "10",
      textAnchor: "end",
      fill: colors.accent,
      fontFamily: "ui-monospace, monospace",
      opacity: "0.7"
    }, "-2\u03C3"));
  })(), callStrike > 0 && /*#__PURE__*/React.createElement("g", null, /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(callStrike),
    y2: yScale(callStrike),
    stroke: colors.up,
    strokeWidth: "1.5",
    strokeDasharray: "6 4",
    opacity: "0.85"
  }), /*#__PURE__*/React.createElement("text", {
    x: W - padR - 6,
    y: yScale(callStrike) - 6,
    className: "strike-label",
    textAnchor: "end",
    fill: colors.up
  }, "CALL $", callStrike.toFixed(2))), putStrike > 0 && /*#__PURE__*/React.createElement("g", null, /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(putStrike),
    y2: yScale(putStrike),
    stroke: colors.down,
    strokeWidth: "1.5",
    strokeDasharray: "6 4",
    opacity: "0.85"
  }), /*#__PURE__*/React.createElement("text", {
    x: W - padR - 6,
    y: yScale(putStrike) + 14,
    className: "strike-label",
    textAnchor: "end",
    fill: colors.down
  }, "PUT $", putStrike.toFixed(2))), currentPrice && /*#__PURE__*/React.createElement("g", null, /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(currentPrice),
    y2: yScale(currentPrice),
    stroke: colors.accent,
    strokeWidth: "1",
    opacity: "0.5"
  }), /*#__PURE__*/React.createElement("rect", {
    x: W - padR - 60,
    y: yScale(currentPrice) - 9,
    width: "58",
    height: "18",
    fill: colors.accent,
    rx: "3"
  }), /*#__PURE__*/React.createElement("text", {
    x: W - padR - 31,
    y: yScale(currentPrice) + 4,
    className: "strike-label",
    textAnchor: "middle",
    fill: colors.accentText
  }, "$", currentPrice.toFixed(2))), earningsMarkers.map((m, i) => /*#__PURE__*/React.createElement("g", {
    key: `erm${i}`
  }, /*#__PURE__*/React.createElement("line", {
    x1: xScale(m.idx),
    x2: xScale(m.idx),
    y1: padT,
    y2: padT + innerH,
    stroke: colors.warn,
    strokeOpacity: "0.35",
    strokeDasharray: "2 4",
    strokeWidth: "1"
  }), /*#__PURE__*/React.createElement("g", {
    transform: `translate(${xScale(m.idx)}, ${padT + 4})`
  }, /*#__PURE__*/React.createElement("circle", {
    r: "9",
    fill: colors.warn,
    opacity: "0.95"
  }), /*#__PURE__*/React.createElement("text", {
    x: "0",
    y: "4",
    textAnchor: "middle",
    fontSize: "11",
    fontWeight: "700",
    fill: "white",
    fontFamily: "ui-sans-serif, system-ui"
  }, "E")))), (() => {
    if (!earnings || !earnings.next || !daily.length) return null;
    const nextDate = new Date(earnings.next + "T16:00:00");
    if (Number.isNaN(nextDate.getTime())) return null;
    const lastBarTime = +new Date(daily[daily.length - 1].date);
    const daysAway = (nextDate.getTime() - lastBarTime) / 86400000;
    if (daysAway < 0) return null; // already happened
    // Use 21 trading-ish days as the projection scale — most weekly
    // setups are inside that window. Earnings further out get
    // pinned at the right edge with a "30+d" label.
    const projDays = 21;
    const xLast = xScale(daily.length - 1);
    const xRight = padL + innerW;
    const projW = Math.max(0, xRight - xLast);
    const frac = Math.min(1, daysAway / projDays);
    const xE = xLast + frac * projW;
    const dteLabel = `${window.daysUntil(earnings.next)}d`; // from today, not from the last bar (v5.51)
    const isClose = daysAway <= 14;
    return /*#__PURE__*/React.createElement("g", null, /*#__PURE__*/React.createElement("line", {
      x1: xE,
      x2: xE,
      y1: padT,
      y2: padT + innerH,
      stroke: colors.warn,
      strokeWidth: "1.4",
      strokeDasharray: isClose ? "4 3" : "2 4",
      opacity: isClose ? 0.85 : 0.55
    }), /*#__PURE__*/React.createElement("g", {
      transform: `translate(${xE}, ${padT + 4})`
    }, /*#__PURE__*/React.createElement("circle", {
      r: "11",
      fill: colors.warn,
      stroke: "white",
      strokeWidth: "1.5",
      opacity: "0.95"
    }), /*#__PURE__*/React.createElement("text", {
      x: "0",
      y: "4",
      textAnchor: "middle",
      fontSize: "11",
      fontWeight: "800",
      fill: "white",
      fontFamily: "ui-sans-serif, system-ui"
    }, "E")), /*#__PURE__*/React.createElement("g", {
      transform: `translate(${xE}, ${padT + innerH - 12})`
    }, /*#__PURE__*/React.createElement("rect", {
      x: "-22",
      y: "-9",
      width: "44",
      height: "18",
      rx: "3",
      fill: colors.warn,
      opacity: "0.9"
    }), /*#__PURE__*/React.createElement("text", {
      x: "0",
      y: "4",
      textAnchor: "middle",
      fontSize: "11",
      fontWeight: "700",
      fill: "white",
      fontFamily: "ui-monospace, monospace"
    }, dteLabel)));
  })(), /*#__PURE__*/React.createElement("rect", {
    x: padL,
    y: padT,
    width: innerW,
    height: innerH,
    fill: "transparent",
    onMouseMove: e => {
      // Convert pixel coords to viewBox coords. SVG has
      // viewBox 0 0 W H but is rendered at arbitrary CSS
      // size, so we scale through the bounding rect of the
      // outer SVG. Without this the crosshair drifts off
      // because the rect we attached the handler to is
      // already in viewBox units inside the SVG.
      if (!svgRef.current) return;
      const svgRect = svgRef.current.getBoundingClientRect();
      const vbX = (e.clientX - svgRect.left) / svgRect.width * W;
      const vbY = (e.clientY - svgRect.top) / svgRect.height * H;
      // Snap idx for date label + bar dot (still useful) but
      // store the raw pixel position so crosshair lines
      // follow the mouse exactly.
      const px = vbX - padL;
      const idx = Math.max(0, Math.min(daily.length - 1, Math.round(px / innerW * (daily.length - 1))));
      setHover({
        idx,
        x: vbX,
        y: vbY
      });
    },
    onTouchStart: e => {
      // Tap-to-inspect on mobile (no hover). Mirrors the mouse path.
      if (!svgRef.current || !e.touches[0]) return;
      const r = svgRef.current.getBoundingClientRect();
      const vbX = (e.touches[0].clientX - r.left) / r.width * W;
      const vbY = (e.touches[0].clientY - r.top) / r.height * H;
      const idx = Math.max(0, Math.min(daily.length - 1, Math.round((vbX - padL) / innerW * (daily.length - 1))));
      setHover({
        idx,
        x: vbX,
        y: vbY
      });
    },
    onTouchMove: e => {
      if (!svgRef.current || !e.touches[0]) return;
      const r = svgRef.current.getBoundingClientRect();
      const vbX = (e.touches[0].clientX - r.left) / r.width * W;
      const vbY = (e.touches[0].clientY - r.top) / r.height * H;
      const idx = Math.max(0, Math.min(daily.length - 1, Math.round((vbX - padL) / innerW * (daily.length - 1))));
      setHover({
        idx,
        x: vbX,
        y: vbY
      });
    }
  }), hover != null && daily[hover.idx] && (() => {
    // Clamp the crosshair lines to the chart's plot area so they
    // don't draw over the y-axis labels or above the title.
    const cx = Math.max(padL, Math.min(padL + innerW, hover.x));
    const cy = Math.max(padT, Math.min(padT + priceH, hover.y));
    // Invert yScale: y = padT + (1 - (v - yMin)/(yMax-yMin)) * priceH
    // so v = yMin + (1 - (y - padT)/priceH) * (yMax - yMin)
    const priceAtY = yMin + (1 - (cy - padT) / priceH) * (yMax - yMin);
    return /*#__PURE__*/React.createElement("g", {
      pointerEvents: "none"
    }, /*#__PURE__*/React.createElement("line", {
      x1: cx,
      x2: cx,
      y1: padT,
      y2: padT + priceH,
      stroke: "currentColor",
      opacity: "0.35",
      strokeDasharray: "2 3"
    }), /*#__PURE__*/React.createElement("line", {
      x1: padL,
      x2: padL + innerW,
      y1: cy,
      y2: cy,
      stroke: "currentColor",
      opacity: "0.35",
      strokeDasharray: "2 3"
    }), /*#__PURE__*/React.createElement("g", {
      transform: `translate(${padL - 1}, ${cy})`
    }, /*#__PURE__*/React.createElement("rect", {
      x: "-50",
      y: "-9",
      width: "49",
      height: "18",
      rx: "3",
      fill: colors.accent,
      opacity: "0.95"
    }), /*#__PURE__*/React.createElement("text", {
      x: "-25",
      y: "4",
      textAnchor: "middle",
      fontSize: "11",
      fontWeight: "700",
      fill: colors.accentText,
      fontFamily: "ui-monospace, monospace"
    }, "$", priceAtY.toFixed(2))), /*#__PURE__*/React.createElement("g", {
      transform: `translate(${cx}, ${padT + priceH + 1})`
    }, /*#__PURE__*/React.createElement("rect", {
      x: "-36",
      y: "0",
      width: "72",
      height: "16",
      rx: "3",
      fill: colors.fg2 || "#666",
      opacity: "0.95"
    }), /*#__PURE__*/React.createElement("text", {
      x: "0",
      y: "11",
      textAnchor: "middle",
      fontSize: "10",
      fontWeight: "700",
      fill: "white",
      fontFamily: "ui-monospace, monospace"
    }, fmtDate(daily[hover.idx].date, {
      month: "short",
      day: "numeric"
    }))), /*#__PURE__*/React.createElement("circle", {
      cx: xScale(hover.idx),
      cy: yScale(daily[hover.idx].close),
      r: "4",
      fill: colors.accent,
      stroke: "white",
      strokeWidth: "1.5"
    }));
  })(), macdData && macdScale && (() => {
    const {
      mMin,
      mMax,
      yScaleM
    } = macdScale;
    const zeroY = yScaleM(0);
    const barW = Math.max(1.5, innerW / daily.length * 0.55);
    // y-axis labels for MACD: -absMax/1.15, 0, +absMax/1.15
    const macdLabel = mMax / 1.15;
    // Build MACD and signal polylines, breaking on null gaps.
    const buildPath = arr => {
      const segs = [];
      let cur = "";
      for (let i = 0; i < arr.length; i++) {
        const v = arr[i];
        if (v == null) {
          if (cur) segs.push(cur);
          cur = "";
          continue;
        }
        cur += `${cur === "" ? "M" : "L"} ${xScale(i)} ${yScaleM(v)} `;
      }
      if (cur) segs.push(cur);
      return segs.join(" ");
    };
    const macdPath = buildPath(macdData.macd);
    const signalPath = buildPath(macdData.signal);
    return /*#__PURE__*/React.createElement("g", null, /*#__PURE__*/React.createElement("line", {
      x1: padL,
      x2: W - padR,
      y1: macdTop - gapH / 2,
      y2: macdTop - gapH / 2,
      stroke: "currentColor",
      opacity: "0.08"
    }), /*#__PURE__*/React.createElement("text", {
      x: padL - 8,
      y: yScaleM(macdLabel) + 4,
      className: "axis-text",
      textAnchor: "end"
    }, macdLabel >= 1 ? `+${macdLabel.toFixed(1)}` : `+${macdLabel.toFixed(2)}`), /*#__PURE__*/React.createElement("text", {
      x: padL - 8,
      y: zeroY + 4,
      className: "axis-text",
      textAnchor: "end"
    }, "0"), /*#__PURE__*/React.createElement("text", {
      x: padL - 8,
      y: yScaleM(-macdLabel) + 4,
      className: "axis-text",
      textAnchor: "end"
    }, macdLabel >= 1 ? `-${macdLabel.toFixed(1)}` : `-${macdLabel.toFixed(2)}`), /*#__PURE__*/React.createElement("line", {
      x1: padL,
      x2: W - padR,
      y1: zeroY,
      y2: zeroY,
      stroke: "currentColor",
      opacity: "0.25",
      strokeWidth: "1"
    }), macdData.hist.map((h, i) => {
      if (h == null) return null;
      const prev = i > 0 ? macdData.hist[i - 1] : null;
      const rising = prev != null && Math.abs(h) > Math.abs(prev);
      const positive = h >= 0;
      // Bright green when positive AND building, muted green when fading.
      // Bright red when negative AND building, muted red when fading.
      const fillC = positive ? colors.up : colors.down;
      const opacity = rising ? 0.85 : 0.35;
      const x = xScale(i) - barW / 2;
      const y = positive ? yScaleM(h) : zeroY;
      const height = Math.max(1, Math.abs(yScaleM(h) - zeroY));
      return /*#__PURE__*/React.createElement("rect", {
        key: `h${i}`,
        x: x,
        y: y,
        width: barW,
        height: height,
        fill: fillC,
        opacity: opacity
      });
    }), /*#__PURE__*/React.createElement("path", {
      d: macdPath,
      fill: "none",
      stroke: colors.accent,
      strokeWidth: "1.5",
      opacity: "0.9"
    }), /*#__PURE__*/React.createElement("path", {
      d: signalPath,
      fill: "none",
      stroke: colors.warn,
      strokeWidth: "1.5",
      strokeDasharray: "4 3",
      opacity: "0.9"
    }), /*#__PURE__*/React.createElement("text", {
      x: padL + 6,
      y: macdTop + 12,
      className: "axis-text",
      fontFamily: "ui-monospace, monospace",
      fontSize: "11",
      style: {
        fontWeight: 600,
        opacity: 0.7
      }
    }, "MACD (12, 26, 9)"));
  })(), showRSI && rsiData && rsiScale && (() => {
    const {
      yScaleR
    } = rsiScale;
    const vals = rsiData.values;
    // Build path skipping null entries
    let d = "";
    let started = false;
    for (let i = 0; i < vals.length; i++) {
      if (vals[i] == null) {
        started = false;
        continue;
      }
      const x = xScale(i);
      const y = yScaleR(vals[i]);
      if (!started) {
        d += `M${x},${y}`;
        started = true;
      } else {
        d += `L${x},${y}`;
      }
    }
    const lastVal = vals[vals.length - 1];
    // Color line by zone — red overbought, green oversold, neutral default
    const lineColor = lastVal == null ? colors.fg2 : rsiColor(lastVal, colors.up, colors.down);
    return /*#__PURE__*/React.createElement("g", null, /*#__PURE__*/React.createElement("rect", {
      x: padL,
      y: rsiTop,
      width: innerW,
      height: rsiH,
      fill: "none",
      stroke: colors.line,
      strokeOpacity: "0.3"
    }), /*#__PURE__*/React.createElement("rect", {
      x: padL,
      y: rsiTop,
      width: innerW,
      height: yScaleR(70) - rsiTop,
      fill: colors.down,
      fillOpacity: "0.06"
    }), /*#__PURE__*/React.createElement("rect", {
      x: padL,
      y: yScaleR(30),
      width: innerW,
      height: rsiTop + rsiH - yScaleR(30),
      fill: colors.up,
      fillOpacity: "0.06"
    }), [70, 50, 30].map(level => /*#__PURE__*/React.createElement("line", {
      key: level,
      x1: padL,
      x2: padL + innerW,
      y1: yScaleR(level),
      y2: yScaleR(level),
      stroke: level === 50 ? colors.fg2 : level === 70 ? colors.down : colors.up,
      strokeWidth: "1",
      strokeDasharray: level === 50 ? "2,3" : "3,3",
      strokeOpacity: level === 50 ? "0.4" : "0.55"
    })), [70, 30].map(level => /*#__PURE__*/React.createElement("text", {
      key: level,
      x: padL - 6,
      y: yScaleR(level),
      textAnchor: "end",
      dominantBaseline: "middle",
      fontFamily: "ui-monospace, monospace",
      fontSize: "10",
      fill: level === 70 ? colors.down : colors.up,
      opacity: "0.85"
    }, level)), /*#__PURE__*/React.createElement("path", {
      d: d,
      fill: "none",
      stroke: lineColor,
      strokeWidth: "1.6",
      opacity: "0.92"
    }), lastVal != null && (() => {
      const x = padL + innerW + 4;
      const y = yScaleR(lastVal);
      return /*#__PURE__*/React.createElement("g", null, /*#__PURE__*/React.createElement("rect", {
        x: x,
        y: y - 8,
        width: 32,
        height: 16,
        rx: "3",
        fill: lineColor,
        opacity: "0.92"
      }), /*#__PURE__*/React.createElement("text", {
        x: x + 16,
        y: y + 1,
        textAnchor: "middle",
        dominantBaseline: "middle",
        fontFamily: "ui-monospace, monospace",
        fontSize: "10",
        fill: "white",
        fontWeight: "700"
      }, lastVal.toFixed(0)));
    })(), /*#__PURE__*/React.createElement("text", {
      x: padL + 6,
      y: rsiTop + 14,
      fill: colors.fg2,
      fontFamily: "ui-monospace, monospace",
      fontSize: "11",
      style: {
        fontWeight: 600,
        opacity: 0.7
      }
    }, "RSI 14"));
  })()), hover != null && daily[hover.idx] && /*#__PURE__*/React.createElement("div", {
    className: "chart-tooltip",
    style: {
      left: `${xScale(hover.idx) / W * 100}%`
    }
  }, /*#__PURE__*/React.createElement("div", {
    className: "tt-date"
  }, fmtDate(daily[hover.idx].date, {
    weekday: "short",
    month: "short",
    day: "numeric"
  })), /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, "Open"), /*#__PURE__*/React.createElement("b", null, fmt$(daily[hover.idx].open))), /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, "High"), /*#__PURE__*/React.createElement("b", null, fmt$(daily[hover.idx].high))), /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, "Low"), /*#__PURE__*/React.createElement("b", null, fmt$(daily[hover.idx].low))), /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, "Close"), /*#__PURE__*/React.createElement("b", null, fmt$(daily[hover.idx].close)))));
}

// ── Returns history bars ───────────────────────────────────────────────────
// One bar per week: vertical range from low_return to high_return.
// Close shown as a dot. Median high / median low / median close drawn as dashed lines.
// Current week marker at the right edge with a separate styling.
// The weeks, oldest first, with real Dates on them.
//
// `week_start` normally arrives as a Date because data.js hydrates every
// live row. A caller handing over RAW payload rows gets ISO strings, and a
// string breaks these components in two different places: subtracting two
// strings is NaN, and a comparator returning NaN leaves the array untouched
// (so a strip captioned "oldest to newest" draws backwards with nothing to
// show for it), while fmtDate calls toLocaleDateString, which strings do not
// have, so the render throws outright.
//
// An earlier pass made only the COMPARATOR tolerant, which fixed the silent
// half and left the loud half — worse, because it advertised support for a
// shape that still crashed. Normalizing once here fixes both at the source:
// everything downstream sees a Date and can stop asking.
// The weekly grid, shared by the returns chart and the range strip beneath
// it. They are two SVGs in one card, drawn at the same container width, and
// a reader reads them as ONE picture — so week i has to sit at the same x in
// both. Keeping these numbers in one place is what makes that true: the
// strip first shipped with its own (no padding, one fewer slot) and its bars
// sat 59px left of the chart's at one end and 72px right at the other.
//
// The +1 slot is the NOW column: the chart draws the week in progress there,
// and the strip leaves it empty, because a week still running has no
// finished range to show.
const WEEK_VB_W = 720; // viewBox width both SVGs declare
const WEEK_PAD_L = 54; // room the y-axis labels need
const WEEK_PAD_R = 16;
function weekSlot(n) {
  return (WEEK_VB_W - WEEK_PAD_L - WEEK_PAD_R) / (n + 1);
}
function weekX(i, n) {
  return WEEK_PAD_L + weekSlot(n) * (i + 0.5);
}
function _weekRows(rows) {
  // parseDay, not the Date constructor: a bare YYYY-MM-DD parses as midnight
  // UTC, which is the previous day west of Greenwich. data.js owns the
  // canonical version because it hydrates the live rows; this falls back to
  // the same rule rather than to the constructor, or the defensive path
  // would quietly reintroduce the off-by-a-day it exists to survive.
  const day = v => {
    if (v instanceof Date) return v;
    if (window.MockData && window.MockData.parseDay) return window.MockData.parseDay(v);
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(v));
    return m ? new Date(+m[1], +m[2] - 1, +m[3]) : new Date(v);
  };
  return (rows || []).map(r => r.week_start instanceof Date ? r : Object.assign({}, r, {
    week_start: day(r.week_start)
  })).filter(r => !Number.isNaN(+r.week_start)).sort((a, b) => a.week_start - b.week_start);
}

// ── This week's high and low (v5.52) ───────────────────────────────────────
// week_extremes.py's answer for the week in progress: whether each end is
// already in, where it should finish, and the prices the week should not reach.
function WeekExtremesCard({
  data,
  ticker,
  price
}) {
  const d = data && data.symbol === ticker ? data : null;
  if (!d) return null;
  if (!d.ok) {
    return /*#__PURE__*/React.createElement("div", {
      className: "card wx-card",
      style: {
        marginBottom: "var(--row-gap)"
      }
    }, /*#__PURE__*/React.createElement("div", {
      className: "kicker"
    }, "This week's high and low"), /*#__PURE__*/React.createElement("div", {
      className: "wx-note"
    }, d.reason || "The forecast did not load. It will try again."));
  }
  const now = price || d.price;
  const away = p => {
    const v = (p / now - 1) * 100;
    return Math.abs(v) < 0.05 ? "here" : fmtPct(v, 1);
  };
  const Side = ({
    side,
    name
  }) => {
    const s = d[side],
      up = side === "high";
    const held = p => s.so_far != null && Math.abs(p / s.so_far - 1) < 1e-6;
    const Row = ({
      label,
      p,
      tip
    }) => /*#__PURE__*/React.createElement("div", {
      className: "wx-row",
      title: tip
    }, /*#__PURE__*/React.createElement("span", null, label), held(p) ? /*#__PURE__*/React.createElement("b", {
      className: "wx-held"
    }, "no new ", side) : /*#__PURE__*/React.createElement(React.Fragment, null, /*#__PURE__*/React.createElement("b", null, fmt$(p)), /*#__PURE__*/React.createElement("i", null, away(p))));
    return /*#__PURE__*/React.createElement("div", {
      className: `wx-side ${up ? "up" : "down"}`,
      "data-side": side
    }, /*#__PURE__*/React.createElement("div", {
      className: "wx-top"
    }, /*#__PURE__*/React.createElement("span", {
      className: "wx-name"
    }, name), s.in_pct != null && /*#__PURE__*/React.createElement("span", {
      className: "wx-in",
      title: `The chance the week's ${side} has already printed. Checked on weeks it had never seen: when it says 75%, it happens about 75% of the time.`
    }, /*#__PURE__*/React.createElement("b", null, Math.min(99, Math.max(1, Math.round(s.in_pct))), "%"), " already in")), s.in_pct != null && /*#__PURE__*/React.createElement("div", {
      className: "wx-meter"
    }, /*#__PURE__*/React.createElement("i", {
      style: {
        width: `${s.in_pct}%`
      }
    })), s.so_far != null && /*#__PURE__*/React.createElement("div", {
      className: "wx-row"
    }, /*#__PURE__*/React.createElement("span", null, "So far, ", s.day), /*#__PURE__*/React.createElement("b", null, fmt$(s.so_far)), /*#__PURE__*/React.createElement("i", null, away(s.so_far))), /*#__PURE__*/React.createElement(Row, {
      label: "Likely end",
      p: s.likely,
      tip: `The middle case: half of weeks like this one end with a ${up ? "higher high" : "lower low"} than this, or stay here.`
    }), /*#__PURE__*/React.createElement(Row, {
      label: `1 in 5 go ${up ? "above" : "below"}`,
      p: s.one_in_5,
      tip: "Weeks like this one get past this price one time in five."
    }), /*#__PURE__*/React.createElement(Row, {
      label: `1 in 10 go ${up ? "above" : "below"}`,
      p: s.one_in_10,
      tip: "Weeks like this one get past this price one time in ten."
    }));
  };
  const r = d.record;
  return /*#__PURE__*/React.createElement("div", {
    className: "card wx-card",
    style: {
      marginBottom: "var(--row-gap)"
    }
  }, /*#__PURE__*/React.createElement("div", {
    className: "card-head"
  }, /*#__PURE__*/React.createElement("div", null, /*#__PURE__*/React.createElement("div", {
    className: "kicker"
  }, d.next_week ? "Next week's" : "This week's", " high and low \xB7 ", d.sessions_left, " session", d.sessions_left === 1 ? "" : "s", " left", d.pace !== "normal" && ` · moving ${d.pace === "hot" ? "more" : "less"} than usual`), /*#__PURE__*/React.createElement("div", {
    className: "card-title"
  }, d.headline))), /*#__PURE__*/React.createElement("div", {
    className: "wx-sides"
  }, /*#__PURE__*/React.createElement(Side, {
    side: "high",
    name: "High"
  }), /*#__PURE__*/React.createElement(Side, {
    side: "low",
    name: "Low"
  })), d.report && /*#__PURE__*/React.createElement("div", {
    className: "wx-note warn"
  }, "Reports ", d.report.when, ". The prices above leave room for ", d.report.past >= 3 ? `its last ${d.report.past} report moves` : "a usual report move", "."), d.report_out && /*#__PURE__*/React.createElement("div", {
    className: "wx-note warn"
  }, "A report just came out. The prices above allow for the rest of the move."), !d.reports_known && /*#__PURE__*/React.createElement("div", {
    className: "wx-note warn"
  }, "Report dates did not load. A report this week would need much more room than this."), d.today_missing && /*#__PURE__*/React.createElement("div", {
    className: "wx-note warn"
  }, "Today's high and low have not arrived yet."), /*#__PURE__*/React.createElement("details", {
    className: "wx-more"
  }, /*#__PURE__*/React.createElement("summary", null, "How good is this?"), r ? /*#__PURE__*/React.createElement("p", null, "On ", ticker, "'s last ", r.weeks, " weeks, using only what was known at the time: two days in, the likely end missed by ", /*#__PURE__*/React.createElement("b", null, r.miss_pct.toFixed(1), "%"), " on average, against ", /*#__PURE__*/React.createElement("b", null, r.line_miss_pct.toFixed(1), "%"), " for the dashed line.", r.sure_right_pct != null && /*#__PURE__*/React.createElement(React.Fragment, null, " When it said an end was at least 70% in, that was right ", /*#__PURE__*/React.createElement("b", null, r.sure_right_pct.toFixed(0), "%"), " of the time."), " ", "From the start of the week, the 1 in 10 price was passed ", /*#__PURE__*/React.createElement("b", null, r.passed_1_in_10_pct.toFixed(0), "%"), " of the time.") : /*#__PURE__*/React.createElement("p", null, ticker, " does not have enough finished weeks to grade it on this stock yet."), /*#__PURE__*/React.createElement("p", null, "It tells you how much room the week has left. It does not find the exact top or bottom, and orders placed at these prices did not fill closer to them than a fixed line did.")));
}
function ReturnsChart({
  rows,
  medianHigh,
  medianLow,
  medianClose,
  currentReturn,
  colors,
  earnings,
  forecast,
  base
}) {
  const W = WEEK_VB_W,
    H = 385;
  const padL = WEEK_PAD_L,
    padR = WEEK_PAD_R,
    padT = 18,
    padB = 30;
  const innerW = W - padL - padR,
    innerH = H - padT - padB;
  const data = useMemo(() => _weekRows(rows), [rows]);
  // The week-in-progress colour, distinct from the earnings amber.
  const nowC = colors.now || colors.accent;

  // Tag each week (Mon..Sun span starting at week_start) with whether it
  // contained an earnings announcement. We compare on the date level so the
  // user sees a marker on the bar covering that week.
  const earningsByWeek = useMemo(() => {
    if (!earnings || !Array.isArray(earnings.past) || !data.length) return {};
    const earnTimes = earnings.past.map(s => +new Date(s + "T16:00:00")).filter(t => !Number.isNaN(t));
    const out = {};
    data.forEach((d, i) => {
      const start = +new Date(d.week_start);
      const end = start + 7 * 86400000;
      if (earnTimes.some(t => t >= start && t < end)) out[i] = true;
    });
    return out;
  }, [earnings, data]);

  // The week in progress as returns, on the same baseline as the bars.
  const fc = useMemo(() => {
    if (!forecast || !forecast.ok || !base) return null;
    const r = p => p == null ? null : (p / base - 1) * 100;
    const side = s => ({
      far: r(s.so_far),
      likely: r(s.likely),
      edge: r(s.one_in_10),
      in: s.in_pct
    });
    return {
      high: side(forecast.high),
      low: side(forecast.low),
      next: forecast.next_week
    };
  }, [forecast, base]);
  const allY = useMemo(() => {
    const ys = data.flatMap(d => [d.high_return, d.low_return, d.close_return]);
    if (medianHigh != null) ys.push(medianHigh);
    if (medianLow != null) ys.push(medianLow);
    if (medianClose != null) ys.push(medianClose);
    if (currentReturn != null) ys.push(currentReturn);
    if (fc) ys.push(...[fc.high.far, fc.low.far].filter(v => v != null));
    ys.push(0);
    return ys;
  }, [data, medianHigh, medianLow, medianClose, currentReturn, fc]);
  let yMin = Math.min(...allY),
    yMax = Math.max(...allY);
  // Exact extremes of the displayed weeks (before padding) — labeled on the
  // axis so the user reads the true best high / worst low at a glance.
  const dataHi = yMax,
    dataLo = yMin;
  // Room for the forecast, which is not a record and must not be labelled one.
  if (fc) {
    yMin = Math.min(yMin, fc.low.edge);
    yMax = Math.max(yMax, fc.high.edge);
  }
  const padY = Math.max((yMax - yMin) * 0.12, 0.5);
  yMin -= padY;
  yMax += padY;
  const slot = weekSlot(data.length);
  const barW = Math.max(4, slot * 0.55);
  const xCenter = i => weekX(i, data.length);
  const yScale = v => padT + (1 - (v - yMin) / (yMax - yMin)) * innerH;

  // v5.15: the three dashed lines are the TYPICAL week — the median high,
  // the median low and the median close. They were drawn from the first
  // version of this chart and never labelled, so the only way to read their
  // values was the behaviour-summary card above the chart, which never says
  // it is describing these lines. They carry their own number in the gutter
  // now. Weight is the distinction: BOLD is the record (the best high and
  // worst low, dotted), NORMAL is the typical (dashed).
  const medianLines = useMemo(() => {
    const movers = [{
      v: medianHigh,
      c: colors.up
    }, {
      v: medianLow,
      c: colors.down
    }, {
      v: medianClose,
      c: "var(--fg-3)"
    }].filter(m => m.v != null && Number.isFinite(m.v)).map(m => Object.assign({}, m, {
      y: yScale(m.v)
    }));
    const fixed = [dataHi, dataLo].filter(v => v != null && Number.isFinite(v)).map(yScale);
    // Two medians can land within a label's height of each other — a week
    // that closes on its low puts the median close on the median low — and
    // both lines are still drawn, so both keep their number.
    return placeGutterLabels(fixed, movers, 11, padT + 6, H - padB - 2);
  }, [medianHigh, medianLow, medianClose, dataHi, dataLo, yMin, yMax]);
  const ticks = useMemo(() => niceTicks(yMin, yMax, 5), [yMin, yMax]);
  const [hover, setHover] = useState(null);
  // Same defensive reset as PriceChart — when the rows change we drop
  // any stale hover index that might point past the new array.
  useEffect(() => {
    setHover(null);
  }, [data.length]);
  if (!data.length) {
    return /*#__PURE__*/React.createElement("div", {
      className: "chart-wrap",
      style: {
        padding: 40,
        textAlign: "center",
        color: "var(--fg-3)"
      }
    }, "No history yet.");
  }
  return /*#__PURE__*/React.createElement("div", {
    className: "chart-wrap",
    onMouseLeave: () => setHover(null)
  }, /*#__PURE__*/React.createElement("svg", {
    viewBox: `0 0 ${W} ${H}`,
    className: "chart-svg"
  }, ticks.map((t, i) =>
  // Skip generic ticks that would collide with the exact extreme
  // labels below (v3.47) — the true top/bottom of the data owns
  // the axis ends now.
  Math.abs(yScale(t) - yScale(dataHi)) < 12 || Math.abs(yScale(t) - yScale(dataLo)) < 12 || medianLines.some(m => Math.abs(yScale(t) - m.y) < 12) ? null : /*#__PURE__*/React.createElement("g", {
    key: i
  }, /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(t),
    y2: yScale(t),
    className: "grid"
  }), /*#__PURE__*/React.createElement("text", {
    x: padL - 6,
    y: yScale(t) + 4,
    className: "axis-text",
    textAnchor: "end"
  }, t.toFixed(0), "%"))), /*#__PURE__*/React.createElement("g", null, /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(dataHi),
    y2: yScale(dataHi),
    stroke: colors.up,
    strokeDasharray: "2 5",
    strokeWidth: "1",
    opacity: "0.5"
  }), /*#__PURE__*/React.createElement("text", {
    x: padL - 6,
    y: yScale(dataHi) + 4,
    textAnchor: "end",
    className: "axis-text",
    style: {
      fill: colors.up,
      fontWeight: 700
    }
  }, dataHi >= 0 ? "+" : "", dataHi.toFixed(1), "%"), /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(dataLo),
    y2: yScale(dataLo),
    stroke: colors.down,
    strokeDasharray: "2 5",
    strokeWidth: "1",
    opacity: "0.5"
  }), /*#__PURE__*/React.createElement("text", {
    x: padL - 6,
    y: yScale(dataLo) + 4,
    textAnchor: "end",
    className: "axis-text",
    style: {
      fill: colors.down,
      fontWeight: 700
    }
  }, dataLo.toFixed(1), "%")), /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(0),
    y2: yScale(0),
    stroke: "currentColor",
    opacity: "0.35",
    strokeWidth: "1"
  }), /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(medianHigh),
    y2: yScale(medianHigh),
    stroke: colors.up,
    strokeDasharray: "4 3",
    strokeWidth: "1",
    opacity: "0.65"
  }), /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(medianLow),
    y2: yScale(medianLow),
    stroke: colors.down,
    strokeDasharray: "4 3",
    strokeWidth: "1",
    opacity: "0.65"
  }), /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: yScale(medianClose),
    y2: yScale(medianClose),
    stroke: "var(--fg-3)",
    strokeDasharray: "2 4",
    strokeWidth: "1",
    opacity: "0.7"
  }), medianLines.map((m, i) => /*#__PURE__*/React.createElement("text", {
    key: `ml${i}`,
    x: padL - 6,
    y: m.y + 4,
    textAnchor: "end",
    className: "axis-text wk-median",
    style: {
      fill: m.c
    }
  }, m.v >= 0 ? "+" : "", m.v.toFixed(1), "%")), data.map((d, i) => {
    const x = xCenter(i);
    const yHi = yScale(d.high_return),
      yLo = yScale(d.low_return);
    const yCl = yScale(d.close_return);
    // Open tick — short horizontal mark on the LEFT of the bar so
    // it doesn't collide with the Close circle in the center.
    // open_return may be missing on older payloads; render only
    // when present.
    const yOp = d.open_return != null ? yScale(d.open_return) : null;
    const positive = d.close_return >= 0;
    const fill = positive ? colors.up : colors.down;
    return /*#__PURE__*/React.createElement("g", {
      key: i,
      onMouseEnter: () => setHover({
        kind: "row",
        i
      })
    }, /*#__PURE__*/React.createElement("rect", {
      x: x - slot / 2,
      y: padT,
      width: slot,
      height: innerH,
      fill: earningsByWeek[i] ? colors.warn : "transparent",
      opacity: earningsByWeek[i] ? 0.10 : 1
    }), /*#__PURE__*/React.createElement("line", {
      x1: x,
      x2: x,
      y1: yHi,
      y2: yLo,
      stroke: fill,
      strokeWidth: "1.5",
      opacity: "0.45"
    }), /*#__PURE__*/React.createElement("line", {
      x1: x - barW / 2,
      x2: x + barW / 2,
      y1: yHi,
      y2: yHi,
      stroke: colors.up,
      strokeWidth: "2"
    }), /*#__PURE__*/React.createElement("line", {
      x1: x - barW / 2,
      x2: x + barW / 2,
      y1: yLo,
      y2: yLo,
      stroke: colors.down,
      strokeWidth: "2"
    }), yOp != null && /*#__PURE__*/React.createElement("line", {
      x1: x - barW / 2,
      x2: x,
      y1: yOp,
      y2: yOp,
      stroke: "var(--fg-2)",
      strokeWidth: "2"
    }), /*#__PURE__*/React.createElement("circle", {
      cx: x,
      cy: yCl,
      r: "3.6",
      fill: "var(--bg-2)",
      stroke: "var(--fg)",
      strokeWidth: "2"
    }), earningsByWeek[i] && /*#__PURE__*/React.createElement("g", {
      transform: `translate(${x}, ${padT - 2})`
    }, /*#__PURE__*/React.createElement("circle", {
      r: "6.5",
      fill: colors.warn
    }), /*#__PURE__*/React.createElement("text", {
      x: "0",
      y: "3",
      textAnchor: "middle",
      fontSize: "9",
      fontWeight: "700",
      fill: "white",
      fontFamily: "ui-sans-serif, system-ui"
    }, "E")));
  }), currentReturn != null && (() => {
    const x = xCenter(data.length);
    const yC = yScale(currentReturn);
    return (
      /*#__PURE__*/
      // v5.12: the week in progress gets its OWN colour. It shared the
      // earnings amber, so the one column that is not a past earnings
      // week was shaded like one.
      React.createElement("g", {
        onMouseEnter: () => setHover({
          kind: "now"
        })
      }, /*#__PURE__*/React.createElement("rect", {
        x: x - slot / 2,
        y: padT,
        width: slot,
        height: innerH,
        fill: nowC,
        opacity: "0.10"
      }), /*#__PURE__*/React.createElement("line", {
        x1: x,
        x2: x,
        y1: padT,
        y2: padT + innerH,
        stroke: nowC,
        strokeWidth: "1",
        strokeDasharray: "2 3",
        opacity: "0.6"
      }), fc && [["high", colors.up], ["low", colors.down]].map(([k, c]) => {
        const s = fc[k],
          from = s.far != null ? s.far : 0;
        const box = (a, b, o) => /*#__PURE__*/React.createElement("rect", {
          x: x - barW / 2,
          width: barW,
          y: Math.min(yScale(a), yScale(b)),
          height: Math.abs(yScale(a) - yScale(b)),
          fill: c,
          opacity: o
        });
        return /*#__PURE__*/React.createElement("g", {
          key: k,
          className: `wk-fc wk-fc-${k}`
        }, box(from, s.likely, 0.45), box(s.likely, s.edge, 0.18), s.far != null && /*#__PURE__*/React.createElement("line", {
          x1: x - barW / 2,
          x2: x + barW / 2,
          y1: yScale(s.far),
          y2: yScale(s.far),
          stroke: c,
          strokeWidth: "2"
        }));
      }), fc && fc.high.far != null && /*#__PURE__*/React.createElement("line", {
        x1: x,
        x2: x,
        y1: yScale(fc.high.far),
        y2: yScale(fc.low.far),
        stroke: nowC,
        strokeWidth: "1.5"
      }), /*#__PURE__*/React.createElement("circle", {
        cx: x,
        cy: yC,
        r: "5",
        fill: nowC,
        stroke: "var(--bg-2)",
        strokeWidth: "2"
      }), /*#__PURE__*/React.createElement("text", {
        x: x,
        y: padT - 4,
        className: "axis-text",
        textAnchor: "middle",
        fill: nowC,
        style: {
          fontWeight: 700
        }
      }, fc && fc.next ? "NEXT" : "NOW"))
    );
  })(), data.map((d, i) => {
    const stride = Math.max(1, Math.ceil(data.length / 6));
    if (i % stride !== 0 || (data.length - i) * slot < 62) return null; // clear of the last column's label
    return /*#__PURE__*/React.createElement("text", {
      key: i,
      x: xCenter(i),
      y: H - 10,
      className: "axis-text",
      textAnchor: "middle"
    }, fmtDate(d.week_start, {
      month: "short",
      day: "numeric"
    }));
  }), /*#__PURE__*/React.createElement("text", {
    x: xCenter(data.length),
    y: H - 10,
    className: "axis-text",
    textAnchor: "middle",
    fill: nowC,
    style: {
      fontWeight: 700
    }
  }, fc && fc.next ? "next" : "now")), hover && hover.kind === "row" && data[hover.i] && /*#__PURE__*/React.createElement("div", {
    className: "chart-tooltip small",
    style: {
      left: `${xCenter(hover.i) / W * 100}%`
    }
  }, /*#__PURE__*/React.createElement("div", {
    className: "tt-date"
  }, fmtDate(data[hover.i].week_start, {
    month: "short",
    day: "numeric"
  })), /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, "High"), /*#__PURE__*/React.createElement("b", {
    style: {
      color: colors.up
    }
  }, fmtPct(data[hover.i].high_return, 2))), /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, "Low"), /*#__PURE__*/React.createElement("b", {
    style: {
      color: colors.down
    }
  }, fmtPct(data[hover.i].low_return, 2))), data[hover.i].open_return != null && /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, "Open"), /*#__PURE__*/React.createElement("b", null, fmtPct(data[hover.i].open_return, 2))), /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, "Close"), /*#__PURE__*/React.createElement("b", null, fmtPct(data[hover.i].close_return, 2))), earningsByWeek[hover.i] && /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, "Earnings"), /*#__PURE__*/React.createElement("b", {
    style: {
      color: colors.warn
    }
  }, "this week"))), hover && hover.kind === "now" && currentReturn != null && /*#__PURE__*/React.createElement("div", {
    className: "chart-tooltip small",
    style: {
      left: `${xCenter(data.length) / W * 100}%`
    }
  }, /*#__PURE__*/React.createElement("div", {
    className: "tt-date",
    style: {
      color: nowC
    }
  }, fc && fc.next ? "Next week" : "This week so far"), fc && [["High", fc.high, colors.up], ["Low", fc.low, colors.down]].map(([n, s, c]) => /*#__PURE__*/React.createElement(React.Fragment, {
    key: n
  }, s.far != null && /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, n, " so far"), /*#__PURE__*/React.createElement("b", {
    style: {
      color: c
    }
  }, fmtPct(s.far, 2))), /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, n, ", likely end"), /*#__PURE__*/React.createElement("b", {
    style: {
      color: c
    }
  }, fmtPct(s.likely, 2))), /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, n, ", 1 in 10 past"), /*#__PURE__*/React.createElement("b", {
    style: {
      color: c
    }
  }, fmtPct(s.edge, 2))))), /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, "vs baseline"), /*#__PURE__*/React.createElement("b", {
    style: {
      color: currentReturn >= 0 ? colors.up : colors.down
    }
  }, fmtPct(currentReturn, 2)))));
}

// ── What the weeks add up to (v5.12) ───────────────────────────────────────
// The returns card drew its chart and stopped, leaving ~200px of empty card
// under it while the Day-of-week card beside it ran to the bottom. This
// fills that space with the four things fifteen weeks of OHLC say that the
// bars themselves do not.
//
// Deliberately NOT a repeat of what is already on this screen. The row of
// tiles above the chart gives median high, median low, median close and the
// typical high/low weekday; the card to the right gives the weekday
// distribution. None of them answer: does this name grind or chop, are its
// ranges opening up or settling down, and what does it do over a weekend.
//
// Every number is derived from the same `rows` the chart draws, so nothing
// here can disagree with the bars above it.
function WeeklyRecap({
  rows,
  colors
}) {
  const data = useMemo(() => _weekRows(rows), [rows]);
  const stats = useMemo(() => {
    const n = data.length;
    if (n < 3) return null;
    const ranges = data.map(d => d.high_return - d.low_return);
    const avgRange = ranges.reduce((a, b) => a + b, 0) / n;
    const green = data.filter(d => d.close_return > 0).length;

    // Current run, counted back from the most recent completed week.
    const lastUp = data[n - 1].close_return > 0;
    let streak = 0;
    for (let i = n - 1; i >= 0; i--) {
      if (data[i].close_return > 0 !== lastUp) break;
      streak++;
    }

    // Recent four weeks against everything before them. Under eight weeks
    // there is no "before", so the tile says so rather than inventing one.
    let trend = null;
    if (n >= 8) {
      const recent = ranges.slice(-4);
      const prior = ranges.slice(0, -4);
      const rAvg = recent.reduce((a, b) => a + b, 0) / recent.length;
      const pAvg = prior.reduce((a, b) => a + b, 0) / prior.length;
      if (pAvg > 0) trend = {
        pct: (rAvg / pAvg - 1) * 100,
        recent: rAvg,
        prior: pAvg
      };
    }

    // The weekend gap only exists in Friday-baseline mode; in Monday-open
    // mode open_return is 0 by construction, so an "average gap" would be a
    // row of zeros dressed up as a finding. Detect and drop the tile.
    const gaps = data.map(d => d.open_return).filter(v => typeof v === "number");
    const gapReal = gaps.length >= 3 && gaps.some(v => Math.abs(v) > 0.01);
    const gapUp = gaps.filter(v => v > 0).length;
    const gapAvg = gaps.length ? gaps.reduce((a, b) => a + b, 0) / gaps.length : null;
    let widest = data[0],
      tightest = data[0];
    data.forEach((d, i) => {
      if (ranges[i] > widest.high_return - widest.low_return) widest = d;
      if (ranges[i] < tightest.high_return - tightest.low_return) tightest = d;
    });
    return {
      n,
      ranges,
      avgRange,
      green,
      streak,
      lastUp,
      trend,
      gapReal,
      gapUp,
      gapAvg,
      gapN: gaps.length,
      widest,
      tightest
    };
  }, [data]);
  if (!stats) return null;
  const {
    n,
    ranges,
    avgRange,
    green,
    streak,
    lastUp,
    trend
  } = stats;
  const pct = (v, d = 1) => `${v >= 0 ? "+" : ""}${v.toFixed(d)}%`;
  const day = d => fmtDate(d.week_start, {
    month: "short",
    day: "numeric"
  });

  // The range strip. One bar per completed week, oldest to newest, height by
  // the week's high-to-low span and colour by where it closed. The bars above
  // are positioned by return, which makes comparing SPANS across weeks hard;
  // this isolates the span alone.
  const SW = WEEK_VB_W,
    SH = 64,
    sPadT = 6,
    sPadB = 14;
  const innerH = SH - sPadT - sPadB;
  const maxRange = Math.max(...ranges, 0.01);
  // Same slot, same x, same empty NOW column as the chart above.
  const slot = weekSlot(n);
  const barW = Math.max(3, Math.min(26, slot * 0.62));
  const avgY = sPadT + (1 - avgRange / maxRange) * innerH;
  const Tile = ({
    lbl,
    val,
    sub,
    tone,
    tip
  }) => /*#__PURE__*/React.createElement("div", {
    className: "wrc-tile",
    title: tip
  }, /*#__PURE__*/React.createElement("em", null, lbl), /*#__PURE__*/React.createElement("b", {
    className: tone ? `wrc-${tone}` : ""
  }, val), /*#__PURE__*/React.createElement("span", null, sub));
  return /*#__PURE__*/React.createElement("div", {
    className: "wrc"
  }, /*#__PURE__*/React.createElement("div", {
    className: "wrc-head"
  }, "What these ", n, " weeks add up to"), /*#__PURE__*/React.createElement("div", {
    className: "wrc-tiles"
  }, /*#__PURE__*/React.createElement(Tile, {
    lbl: "WEEKS CLOSED GREEN",
    val: `${green} of ${n}`,
    tone: green * 2 > n ? "up" : green * 2 < n ? "down" : null,
    sub: `${streak} ${lastUp ? "green" : "red"} in a row now`,
    tip: `How many of the ${n} completed weeks finished above their baseline, and how long the current run of same-direction weeks is. A name that grinds one way is a different sale from one that chops.`
  }), /*#__PURE__*/React.createElement(Tile, {
    lbl: "TYPICAL WEEK RANGE",
    val: `${avgRange.toFixed(1)}%`,
    sub: `widest ${(stats.widest.high_return - stats.widest.low_return).toFixed(0)}% · tightest ${(stats.tightest.high_return - stats.tightest.low_return).toFixed(0)}%`,
    tip: `Average high-to-low span of a week, and the widest and tightest of the ${n}. This is the room a strike has to survive, not the distance to where price closed.`
  }), trend ? /*#__PURE__*/React.createElement(Tile, {
    lbl: "RANGE TREND",
    val: `${trend.pct < 0 ? "narrowing" : "widening"} ${Math.abs(trend.pct).toFixed(0)}%`,
    tone: trend.pct < 0 ? "up" : "down",
    sub: `last 4 wks ${trend.recent.toFixed(1)}% vs ${trend.prior.toFixed(1)}%`,
    tip: "The last four weeks' average range against every week before them. Widening ranges breach strikes that used to be safe; narrowing ranges make the same strike safer and the premium thinner."
  }) : /*#__PURE__*/React.createElement(Tile, {
    lbl: "RANGE TREND",
    val: "\u2014",
    sub: `needs 8 weeks, have ${n}`,
    tip: "Comparing the recent weeks against the earlier ones needs at least eight weeks of history. Raise the weeks slider."
  }), stats.gapReal ? /*#__PURE__*/React.createElement(Tile, {
    lbl: "WEEKEND GAP",
    val: pct(stats.gapAvg),
    tone: stats.gapAvg > 0 ? "up" : "down",
    sub: `opened up ${stats.gapUp} of ${stats.gapN} weeks`,
    tip: "Monday's open against the previous Friday's close, averaged. This is the move a position held over a weekend takes before you can do anything about it."
  }) : /*#__PURE__*/React.createElement(Tile, {
    lbl: "WIDEST WEEK",
    val: `${(stats.widest.high_return - stats.widest.low_return).toFixed(0)}%`,
    sub: `week of ${day(stats.widest)}`,
    tip: "The largest high-to-low span in the window. The weekend-gap reading needs the Friday baseline; on the Monday-open baseline every week opens at zero by definition."
  })), /*#__PURE__*/React.createElement("div", {
    className: "wrc-strip"
  }, /*#__PURE__*/React.createElement("div", {
    className: "wrc-strip-lbl"
  }, /*#__PURE__*/React.createElement("span", null, "WEEKLY RANGE \xB7 OLDEST TO NEWEST"), /*#__PURE__*/React.createElement("span", {
    className: "wrc-strip-avg"
  }, "average ", avgRange.toFixed(1), "%")), /*#__PURE__*/React.createElement("svg", {
    viewBox: `0 0 ${SW} ${SH}`,
    className: "chart-svg wrc-svg",
    preserveAspectRatio: "none"
  }, /*#__PURE__*/React.createElement("line", {
    x1: WEEK_PAD_L,
    x2: SW - WEEK_PAD_R,
    y1: avgY,
    y2: avgY,
    stroke: "var(--fg-3)",
    strokeDasharray: "3 4",
    strokeWidth: "1",
    opacity: "0.7"
  }), data.map((d, i) => {
    const r = ranges[i];
    const h = Math.max(1.5, r / maxRange * innerH);
    const x = weekX(i, n) - barW / 2;
    return /*#__PURE__*/React.createElement("rect", {
      key: i,
      x: x,
      y: sPadT + innerH - h,
      width: barW,
      height: h,
      rx: "1.5",
      fill: d.close_return >= 0 ? colors.up : colors.down,
      opacity: r >= avgRange ? 0.95 : 0.7
    }, /*#__PURE__*/React.createElement("title", null, `${day(d)} · range ${r.toFixed(1)}% · closed ${pct(d.close_return, 1)}`));
  }))));
}

// ── Day of week bars ───────────────────────────────────────────────────────
// Bar height = number of weeks where that day produced the week's overall
// peak (HIGH chart) or trough (LOW chart). Same visual as the original
// chart so it's easy to scan.
//
// % label = average day-over-day excursion for that weekday. Computed as
// (day_high / prior_close - 1) * 100 averaged across every week in the
// lookback, NOT just weeks where the day was the peak. So Wednesday's
// label is the typical Wed daily high vs Tue close, even on weeks where
// the actual week-high landed Friday. Same logic for the LOW chart with
// day_low / prior_close.
//
// With `odds` (v5.52: week_extremes.py's sessions) a bar is instead the chance
// that THIS week's high or low lands on that day, over what is usual for it.
// Counting past weeks could not say that: a stock's favourite day came true no
// more often than the same day does for every stock.
function DayBarChart({
  rows,
  colors,
  mode = "high",
  odds
}) {
  const days = ["Mon", "Tue", "Wed", "Thu", "Fri"];
  const live = odds && odds.length ? days.map(d => odds.find(s => s.day === d) || null) : null;
  const peakKey = mode === "low" ? "low_day_name" : "high_day_name";
  const breakdownKey = mode === "low" ? "low" : "high";
  const fillColor = mode === "low" ? colors.down : colors.up;
  const counts = live ? live.map(s => s ? s[mode] : 0) : days.map(d => rows.filter(r => r[peakKey] === d).length);
  const max = Math.max(...counts, 1);
  const avgPcts = days.map(d => {
    const vals = [];
    for (const r of rows) {
      const v = r.day_breakdown && r.day_breakdown[d] && r.day_breakdown[d][breakdownKey];
      if (typeof v === "number" && !Number.isNaN(v)) vals.push(v);
    }
    if (!vals.length) return null;
    return vals.reduce((a, b) => a + b, 0) / vals.length;
  });
  const peakCount = Math.max(...counts);

  // Close to the width it is drawn at, so the text stays readable (v5.52).
  const W = 380,
    H = 190;
  const padL = 6,
    padR = 6,
    padT = 28,
    padB = 46;
  const innerW = W - padL - padR,
    innerH = H - padT - padB;
  const bw = innerW / days.length * 0.56;
  const gap = innerW / days.length;
  const baseY = padT + innerH;

  // Unique gradient/filter ids so the high and low charts (and multiple
  // instances) never cross-reference each other's <defs>.
  const uid = useMemo(() => "dow" + mode + Math.floor(Math.random() * 1e6), [mode]);

  // Rectangle path with only the TOP two corners rounded — bars sit flush
  // on the baseline, so a fully-rounded rect would float oddly.
  const topRoundRect = (x, y, w, h, r) => {
    r = Math.max(0, Math.min(r, w / 2, h));
    if (h <= 0) return "";
    return `M${x},${baseY} L${x},${y + r} Q${x},${y} ${x + r},${y}` + ` L${x + w - r},${y} Q${x + w},${y} ${x + w},${y + r}` + ` L${x + w},${baseY} Z`;
  };
  return /*#__PURE__*/React.createElement("div", {
    className: "chart-wrap dow-wrap"
  }, /*#__PURE__*/React.createElement("svg", {
    viewBox: `0 0 ${W} ${H}`,
    className: "chart-svg dow-chart"
  }, /*#__PURE__*/React.createElement("defs", null, /*#__PURE__*/React.createElement("linearGradient", {
    id: `${uid}-fill`,
    x1: "0",
    y1: "0",
    x2: "0",
    y2: "1"
  }, /*#__PURE__*/React.createElement("stop", {
    offset: "0%",
    stopColor: fillColor,
    stopOpacity: "1"
  }), /*#__PURE__*/React.createElement("stop", {
    offset: "100%",
    stopColor: fillColor,
    stopOpacity: "0.42"
  })), /*#__PURE__*/React.createElement("linearGradient", {
    id: `${uid}-mute`,
    x1: "0",
    y1: "0",
    x2: "0",
    y2: "1"
  }, /*#__PURE__*/React.createElement("stop", {
    offset: "0%",
    stopColor: colors.bandSolid,
    stopOpacity: "0.72"
  }), /*#__PURE__*/React.createElement("stop", {
    offset: "100%",
    stopColor: colors.bandSolid,
    stopOpacity: "0.26"
  })), /*#__PURE__*/React.createElement("filter", {
    id: `${uid}-glow`,
    x: "-60%",
    y: "-60%",
    width: "220%",
    height: "220%"
  }, /*#__PURE__*/React.createElement("feGaussianBlur", {
    stdDeviation: "4",
    result: "b"
  }), /*#__PURE__*/React.createElement("feMerge", null, /*#__PURE__*/React.createElement("feMergeNode", {
    in: "b"
  }), /*#__PURE__*/React.createElement("feMergeNode", {
    in: "SourceGraphic"
  })))), [0, 0.25, 0.5, 0.75, 1].map((p, i) => /*#__PURE__*/React.createElement("line", {
    key: i,
    x1: padL,
    x2: W - padR,
    y1: padT + innerH * (1 - p),
    y2: padT + innerH * (1 - p),
    className: "grid"
  })), /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: baseY,
    y2: baseY,
    className: "dow-baseline"
  }), days.map((d, i) => {
    const x = padL + i * gap + (gap - bw) / 2;
    const h = counts[i] / max * innerH;
    const y = baseY - h;
    const top = peakCount === counts[i] && counts[i] > 0;
    const avg = avgPcts[i];
    const day = live && live[i],
      usual = day && day[`usual_${mode}`];
    const avgText = live ? !day ? "closed" : usual == null ? "" : `usual ${Math.round(usual)}%` : avg == null ? "—" : (avg >= 0 ? "+" : "") + avg.toFixed(2) + "%";
    const countText = !live ? counts[i] : !day || day.state === "done" && counts[i] < 0.5 ? "–" : counts[i] > 0 && counts[i] < 1 ? "<1%" : `${Math.round(counts[i])}%`;
    const expectedSign = mode === "low" ? -1 : 1;
    const inDirection = avg != null && Math.sign(avg) === expectedSign;
    const labelStyle = avg == null || live ? {
      fill: "var(--fg-3)",
      fontWeight: 500
    } : inDirection ? {
      fill: fillColor,
      opacity: top ? 1 : 0.85,
      fontWeight: top ? 700 : 600
    } : {
      fill: "var(--fg-3)",
      fontWeight: 500
    };
    return /*#__PURE__*/React.createElement("g", {
      key: d
    }, h > 0 && /*#__PURE__*/React.createElement("path", {
      d: topRoundRect(x, y, bw, h, 7),
      className: "dow-bar",
      style: {
        animationDelay: `${i * 70}ms`
      },
      fill: top ? `url(#${uid}-fill)` : `url(#${uid}-mute)`,
      filter: top ? `url(#${uid}-glow)` : undefined
    }), /*#__PURE__*/React.createElement("text", {
      x: x + bw / 2,
      y: y - 10,
      textAnchor: "middle",
      fontSize: "15",
      fontFamily: "ui-monospace, monospace",
      style: {
        fontWeight: top ? 700 : 500,
        fill: top ? fillColor : "var(--fg-2)"
      }
    }, countText), /*#__PURE__*/React.createElement("text", {
      x: x + bw / 2,
      y: H - 24,
      textAnchor: "middle",
      fontSize: "15",
      style: {
        fontWeight: top ? 700 : 500,
        fill: top ? fillColor : "var(--fg-2)"
      }
    }, day && day.state === "today" ? "Today" : d), /*#__PURE__*/React.createElement("text", {
      x: x + bw / 2,
      y: H - 8,
      textAnchor: "middle",
      fontFamily: "ui-monospace, monospace",
      fontSize: "11.5",
      style: labelStyle
    }, avgText));
  })));
}

// ── Generic legs-based P/L diagram ─────────────────────────────────────────
function PLChart({
  legs,
  currentPrice,
  expectedMove,
  colors,
  strategyName = ""
}) {
  const W = 1000,
    H = 400;
  const padL = 64,
    padR = 24,
    padT = 56,
    padB = 64;
  const innerW = W - padL - padR,
    innerH = H - padT - padB;
  const uid = useMemo(() => "pl" + Math.floor(Math.random() * 1e6), []);
  const [hoverX, setHoverX] = useState(null);
  const optionStrikes = legs.filter(l => l.type !== "stock").map(l => l.strike);
  const minStrike = optionStrikes.length ? Math.min(...optionStrikes) : currentPrice * 0.9;
  const maxStrike = optionStrikes.length ? Math.max(...optionStrikes) : currentPrice * 1.1;
  const halfWidth = Math.max(maxStrike - currentPrice, currentPrice - minStrike, currentPrice * 0.10) * 1.7;
  const lower = Math.max(0.5, currentPrice - halfWidth);
  const upper = currentPrice + halfWidth;
  const curve = useMemo(() => window.OptionStrats.pnlCurve(legs, lower, upper, 240), [legs, lower, upper]);
  const {
    min: plMin,
    max: plMax
  } = useMemo(() => window.OptionStrats.pnlBounds(curve), [curve]);
  const headroom = Math.max(Math.abs(plMin), Math.abs(plMax)) * 0.25;
  const yMin = Math.min(plMin - headroom, -Math.abs(plMax) * 0.3);
  const yMax = Math.max(plMax + headroom, Math.abs(plMin) * 0.3);
  const xScale = v => padL + (v - lower) / (upper - lower) * innerW;
  const yScale = v => padT + (1 - (v - yMin) / (yMax - yMin)) * innerH;
  const zeroY = yScale(0);
  const ticks = useMemo(() => niceTicks(yMin, yMax, 7), [yMin, yMax]);
  const xTicks = useMemo(() => niceTicks(lower, upper, 8), [lower, upper]);
  const bes = useMemo(() => window.OptionStrats.breakEvens(curve), [curve]);
  const sigma = Math.max(expectedMove || currentPrice * 0.06, currentPrice * 0.01);
  const probPath = useMemo(() => {
    const pts = [];
    const peakY = (yMax - 0) * 0.75;
    for (let i = 0; i <= 120; i++) {
      const p = lower + i / 120 * (upper - lower);
      const z = (p - currentPrice) / sigma;
      const y = peakY * Math.exp(-0.5 * z * z);
      pts.push([xScale(p), yScale(y)]);
    }
    return pts;
  }, [lower, upper, sigma, currentPrice, yMin, yMax]);
  const hoverIdx = hoverX == null ? null : Math.max(0, Math.min(curve.length - 1, Math.round((hoverX - padL) / innerW * (curve.length - 1))));
  const hoverPt = hoverIdx != null ? curve[hoverIdx] : null;

  // Split curve into sign-uniform segments with zero-cross interpolation
  const pathSegments = useMemo(() => {
    const segs = [];
    if (curve.length === 0) return segs;
    let current = {
      sign: curve[0].pl >= 0,
      pts: [[curve[0].s, curve[0].pl]]
    };
    for (let i = 1; i < curve.length; i++) {
      const prev = curve[i - 1],
        pt = curve[i];
      const sign = pt.pl >= 0;
      if (sign !== current.sign && prev.pl !== pt.pl) {
        const t = -prev.pl / (pt.pl - prev.pl);
        const sCross = prev.s + t * (pt.s - prev.s);
        current.pts.push([sCross, 0]);
        segs.push(current);
        current = {
          sign,
          pts: [[sCross, 0], [pt.s, pt.pl]]
        };
      } else {
        current.pts.push([pt.s, pt.pl]);
      }
    }
    segs.push(current);
    return segs;
  }, [curve]);
  return /*#__PURE__*/React.createElement("div", {
    className: "chart-wrap pl-3d"
  }, /*#__PURE__*/React.createElement("svg", {
    viewBox: `0 0 ${W} ${H}`,
    className: "chart-svg",
    onMouseLeave: () => setHoverX(null),
    onMouseMove: e => {
      const rect = e.currentTarget.getBoundingClientRect();
      const x = (e.clientX - rect.left) / rect.width * W;
      if (x >= padL && x <= W - padR) setHoverX(x);else setHoverX(null);
    },
    onTouchStart: e => {
      if (!e.touches[0]) return;
      const rect = e.currentTarget.getBoundingClientRect();
      const x = (e.touches[0].clientX - rect.left) / rect.width * W;
      if (x >= padL && x <= W - padR) setHoverX(x);
    },
    onTouchMove: e => {
      if (!e.touches[0]) return;
      const rect = e.currentTarget.getBoundingClientRect();
      const x = (e.touches[0].clientX - rect.left) / rect.width * W;
      if (x >= padL && x <= W - padR) setHoverX(x);
    }
  }, /*#__PURE__*/React.createElement("defs", null, /*#__PURE__*/React.createElement("linearGradient", {
    id: `${uid}-bg`,
    x1: "0",
    y1: "0",
    x2: "0",
    y2: "1"
  }, /*#__PURE__*/React.createElement("stop", {
    offset: "0%",
    stopColor: "#0d1530"
  }), /*#__PURE__*/React.createElement("stop", {
    offset: "100%",
    stopColor: "#060a1c"
  })), /*#__PURE__*/React.createElement("radialGradient", {
    id: `${uid}-prob`,
    cx: "50%",
    cy: "100%",
    r: "80%"
  }, /*#__PURE__*/React.createElement("stop", {
    offset: "0%",
    stopColor: "#3b6cd9",
    stopOpacity: "0.55"
  }), /*#__PURE__*/React.createElement("stop", {
    offset: "60%",
    stopColor: "#1d3a7a",
    stopOpacity: "0.32"
  }), /*#__PURE__*/React.createElement("stop", {
    offset: "100%",
    stopColor: "#1d3a7a",
    stopOpacity: "0"
  })), /*#__PURE__*/React.createElement("linearGradient", {
    id: `${uid}-profit`,
    x1: "0",
    y1: "0",
    x2: "0",
    y2: "1"
  }, /*#__PURE__*/React.createElement("stop", {
    offset: "0%",
    stopColor: "#22e07a",
    stopOpacity: "0.50"
  }), /*#__PURE__*/React.createElement("stop", {
    offset: "100%",
    stopColor: "#22e07a",
    stopOpacity: "0.05"
  })), /*#__PURE__*/React.createElement("linearGradient", {
    id: `${uid}-loss`,
    x1: "0",
    y1: "0",
    x2: "0",
    y2: "1"
  }, /*#__PURE__*/React.createElement("stop", {
    offset: "0%",
    stopColor: "#ff3b6b",
    stopOpacity: "0.05"
  }), /*#__PURE__*/React.createElement("stop", {
    offset: "100%",
    stopColor: "#7a1230",
    stopOpacity: "0.55"
  })), /*#__PURE__*/React.createElement("filter", {
    id: `${uid}-glow`,
    x: "-30%",
    y: "-30%",
    width: "160%",
    height: "160%"
  }, /*#__PURE__*/React.createElement("feGaussianBlur", {
    stdDeviation: "2.4",
    result: "b"
  }), /*#__PURE__*/React.createElement("feMerge", null, /*#__PURE__*/React.createElement("feMergeNode", {
    in: "b"
  }), /*#__PURE__*/React.createElement("feMergeNode", {
    in: "SourceGraphic"
  })))), /*#__PURE__*/React.createElement("rect", {
    x: "0",
    y: "0",
    width: W,
    height: H,
    fill: `url(#${uid}-bg)`,
    rx: "10"
  }), ticks.map((t, i) => /*#__PURE__*/React.createElement("line", {
    key: `g${i}`,
    x1: padL,
    x2: W - padR,
    y1: yScale(t),
    y2: yScale(t),
    stroke: "#3a5a99",
    strokeOpacity: "0.18",
    strokeWidth: "1"
  })), xTicks.map((t, i) => /*#__PURE__*/React.createElement("line", {
    key: `gx${i}`,
    x1: xScale(t),
    x2: xScale(t),
    y1: padT,
    y2: padT + innerH,
    stroke: "#3a5a99",
    strokeOpacity: "0.10",
    strokeWidth: "1"
  })), /*#__PURE__*/React.createElement("path", {
    d: `M ${probPath[0][0]} ${zeroY} ${probPath.map(p => `L ${p[0]} ${p[1]}`).join(" ")} L ${probPath[probPath.length - 1][0]} ${zeroY} Z`,
    fill: `url(#${uid}-prob)`
  }), /*#__PURE__*/React.createElement("path", {
    d: probPath.map((p, i) => `${i === 0 ? "M" : "L"} ${p[0]} ${p[1]}`).join(" "),
    fill: "none",
    stroke: "#6aa8ff",
    strokeOpacity: "0.7",
    strokeWidth: "1.4"
  }), pathSegments.map((seg, i) => {
    if (seg.pts.length < 2) return null;
    const grad = seg.sign ? `${uid}-profit` : `${uid}-loss`;
    const first = seg.pts[0],
      last = seg.pts[seg.pts.length - 1];
    const d = `M ${xScale(first[0])} ${zeroY} ` + seg.pts.map(p => `L ${xScale(p[0])} ${yScale(p[1])}`).join(" ") + ` L ${xScale(last[0])} ${zeroY} Z`;
    return /*#__PURE__*/React.createElement("path", {
      key: i,
      d: d,
      fill: `url(#${grad})`
    });
  }), /*#__PURE__*/React.createElement("line", {
    x1: padL,
    x2: W - padR,
    y1: zeroY,
    y2: zeroY,
    stroke: "white",
    strokeOpacity: "0.85",
    strokeWidth: "1.2"
  }), /*#__PURE__*/React.createElement("line", {
    x1: xScale(currentPrice),
    x2: xScale(currentPrice),
    y1: padT,
    y2: padT + innerH,
    stroke: "white",
    strokeOpacity: "0.55",
    strokeDasharray: "3 4",
    strokeWidth: "1"
  }), /*#__PURE__*/React.createElement("g", {
    transform: `translate(${xScale(currentPrice)}, ${padT + innerH + 18})`
  }, /*#__PURE__*/React.createElement("rect", {
    x: "-44",
    y: "-11",
    width: "88",
    height: "18",
    rx: "9",
    fill: "#0a1228",
    stroke: "white",
    strokeOpacity: "0.4"
  }), /*#__PURE__*/React.createElement("text", {
    x: "0",
    y: "3",
    textAnchor: "middle",
    fill: "white",
    opacity: "0.95",
    fontSize: "11",
    fontFamily: "ui-monospace, monospace"
  }, "spot $", currentPrice.toFixed(2))), pathSegments.map((seg, i) => {
    if (seg.pts.length < 2) return null;
    const stroke = seg.sign ? "#22e07a" : "#ff3057";
    const d = "M " + seg.pts.map(p => `${xScale(p[0])} ${yScale(p[1])}`).join(" L ");
    return /*#__PURE__*/React.createElement("path", {
      key: `l${i}`,
      d: d,
      fill: "none",
      stroke: stroke,
      strokeWidth: "2.4",
      filter: `url(#${uid}-glow)`
    });
  }), legs.filter(l => l.type !== "stock").map((leg, i) => {
    const isShort = leg.qty < 0;
    const color = leg.type === "call" ? "#5fd6ff" : "#ffd75f";
    // Stack labels in two rows. Row 0 sits 14px above the chart, row 1
    // sits 32px above so the chip never collides with the upper edge.
    const labelY = padT - (i % 2 === 0 ? 14 : 32);
    return /*#__PURE__*/React.createElement("g", {
      key: `s${i}`
    }, /*#__PURE__*/React.createElement("line", {
      x1: xScale(leg.strike),
      x2: xScale(leg.strike),
      y1: padT,
      y2: padT + innerH,
      stroke: color,
      strokeWidth: isShort ? "1.6" : "1.0",
      strokeDasharray: isShort ? null : "4 3",
      strokeOpacity: isShort ? "0.85" : "0.55"
    }), /*#__PURE__*/React.createElement("text", {
      x: xScale(leg.strike),
      y: labelY,
      textAnchor: "middle",
      fill: color,
      fontFamily: "ui-monospace, monospace",
      fontSize: "11",
      fontWeight: "600"
    }, isShort ? "−" : "+", leg.type === "call" ? "C" : "P", " $", leg.strike.toFixed(2), leg.dte > 7 ? `  ${leg.dte}d` : ""));
  }), bes.map((be, i) => {
    // Alternate above / below the zero line so two close B/E points
    // don't overlap. Push further away if too close to the spot label.
    const above = i % 2 === 0;
    const dy = above ? -10 : 18;
    return /*#__PURE__*/React.createElement("g", {
      key: `b${i}`
    }, /*#__PURE__*/React.createElement("circle", {
      cx: xScale(be),
      cy: zeroY,
      r: "4",
      fill: "white"
    }), /*#__PURE__*/React.createElement("text", {
      x: xScale(be),
      y: zeroY + dy,
      textAnchor: "middle",
      fill: "white",
      opacity: "0.92",
      fontSize: "11",
      fontFamily: "ui-monospace, monospace"
    }, "B/E $", be.toFixed(2)));
  }), ticks.map((t, i) => /*#__PURE__*/React.createElement("text", {
    key: `yt${i}`,
    x: padL - 10,
    y: yScale(t) + 4,
    fill: "#9fb6e0",
    fontSize: "11",
    fontFamily: "ui-monospace, monospace",
    textAnchor: "end"
  }, t < 0 ? "−" : "", "$", Math.abs(t).toFixed(2))), xTicks.map((t, i) => {
    // skip any tick whose label would collide with the spot pill
    const spotX = xScale(currentPrice);
    if (Math.abs(xScale(t) - spotX) < 50) return null;
    return /*#__PURE__*/React.createElement("text", {
      key: `xt${i}`,
      x: xScale(t),
      y: padT + innerH + 22,
      fill: "#9fb6e0",
      fontSize: "11",
      fontFamily: "ui-monospace, monospace",
      textAnchor: "middle"
    }, "$", t.toFixed(2));
  }), hoverPt && /*#__PURE__*/React.createElement("g", null, /*#__PURE__*/React.createElement("line", {
    x1: xScale(hoverPt.s),
    x2: xScale(hoverPt.s),
    y1: padT,
    y2: padT + innerH,
    stroke: "white",
    strokeOpacity: "0.4",
    strokeDasharray: "2 3"
  }), /*#__PURE__*/React.createElement("circle", {
    cx: xScale(hoverPt.s),
    cy: yScale(hoverPt.pl),
    r: "4.5",
    fill: hoverPt.pl >= 0 ? "#22e07a" : "#ff3057",
    stroke: "white",
    strokeWidth: "1.5"
  })), /*#__PURE__*/React.createElement("g", {
    transform: `translate(${padL + 10}, ${padT + 10})`
  }, /*#__PURE__*/React.createElement("rect", {
    x: "0",
    y: "0",
    width: "240",
    height: "22",
    rx: "11",
    fill: "#0a1228",
    stroke: "#2a4a85",
    strokeOpacity: "0.6"
  }), /*#__PURE__*/React.createElement("polygon", {
    points: "10,16 17,7 24,16",
    fill: "#6aa8ff"
  }), /*#__PURE__*/React.createElement("text", {
    x: "32",
    y: "15",
    fill: "#bcd0f5",
    fontSize: "11",
    fontFamily: "ui-sans-serif, system-ui"
  }, strategyName ? strategyName + " · " : "", "\xB1$", sigma.toFixed(2), " 1\u03C3"))), hoverPt && /*#__PURE__*/React.createElement("div", {
    className: "chart-tooltip pl-tip",
    style: {
      left: `${xScale(hoverPt.s) / W * 100}%`
    }
  }, /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, "Stock at expiry"), /*#__PURE__*/React.createElement("b", null, "$", hoverPt.s.toFixed(2))), /*#__PURE__*/React.createElement("div", {
    className: "tt-row"
  }, /*#__PURE__*/React.createElement("span", null, "P/L"), /*#__PURE__*/React.createElement("b", {
    style: {
      color: hoverPt.pl >= 0 ? "#22e07a" : "#ff3057"
    }
  }, hoverPt.pl >= 0 ? "+" : "", "$", hoverPt.pl.toFixed(2)))));
}

// ── Theta vs gamma timing panel ────────────────────────────────────────────
// Models the suggested call's premium across each remaining trading day
// of the current week. Spot path uses the historical day-of-week pattern:
//   spot[day] = baseline * (1 + dayReturn[day] / 100)
// where dayReturn is the median historical close return on that weekday.
// On the typical-high-day, the high return (not close) is used to capture
// the rally Jerry is trying to time around.
//
// Outputs three scenarios: "sell now + close pre-rally", "sell now + hold
// to expiry", "wait + sell on rally day". Recommendation picks the highest
// expected captured credit.
function ThetaPanel({
  rows,
  sugCall,
  sugPut,
  callIv,
  putIv,
  side,
  currentPrice,
  baselinePrice,
  expDate,
  FRONT_DTE,
  typicalHighDay,
  typicalLowDay,
  medianHigh,
  medianLow,
  colors
}) {
  const bs = window.OptionStrats?.bsPrice;
  if (!bs) return /*#__PURE__*/React.createElement("div", {
    className: "muted",
    style: {
      padding: 12
    }
  }, "BS engine not loaded.");

  // Side selector — call by default, but user can flip to put.
  const isCall = side !== "put";
  const strike = isCall ? sugCall : sugPut;
  const iv = (isCall ? callIv : putIv) || 0.30;
  const targetDay = isCall ? typicalHighDay : typicalLowDay;
  const targetMove = isCall ? medianHigh : medianLow;

  // Build per-day spot estimates for Mon..Fri ahead of expiry. We only model
  // the trading days remaining until expiration. If today is mid-week we
  // start there.
  const dayNames = ["Mon", "Tue", "Wed", "Thu", "Fri"];
  // Noon of the New York day, so whole days are counted (v5.51): by the clock
  // Monday was five days before Friday, and Friday itself went missing after 4.
  const today = new Date(window.etTodayISO() + "T12:00:00"),
    expNoon = new Date(expDate);
  expNoon.setHours(12, 0, 0, 0);

  // Compute per-day return estimate from historical rows. Each weekday gets
  // the median *close-vs-baseline* return on that day. If there's no data
  // for a day, fall back to 0 (assume flat).
  const dayMedianClose = (() => {
    const m = {};
    dayNames.forEach((d, i) => {
      // Approximate: weeks where high or low landed on this day, use
      // partial-week return between baseline and that day's level. Without
      // intraday data we approximate using the linear fraction of the
      // close return distributed across days — except on the typical-high
      // day where we use the high return.
      const sameHigh = rows.filter(r => r.high_day_name === d).map(r => r.high_return);
      const sameLow = rows.filter(r => r.low_day_name === d).map(r => r.low_return);
      const avgHigh = sameHigh.length ? sameHigh.reduce((a, b) => a + b, 0) / sameHigh.length : 0;
      const avgLow = sameLow.length ? sameLow.reduce((a, b) => a + b, 0) / sameLow.length : 0;
      // Use the higher-magnitude of the two so the day's "typical excursion"
      // dominates. This reflects the day's historical contribution.
      m[d] = Math.abs(avgHigh) >= Math.abs(avgLow) ? avgHigh : avgLow;
    });
    return m;
  })();

  // Build trading-day schedule from today (or next trading day if weekend)
  // through expiration day.
  function nextWeekday(from) {
    const d = new Date(from);
    while (d.getDay() === 0 || d.getDay() === 6) d.setDate(d.getDate() + 1);
    return d;
  }
  const startDay = nextWeekday(today);
  const days = [];
  let cursor = new Date(startDay);
  while (cursor <= expNoon) {
    if (cursor.getDay() >= 1 && cursor.getDay() <= 5) {
      const dowName = dayNames[cursor.getDay() - 1];
      // DTE in calendar days. BS gets 1/365 minimum to avoid div-by-zero.
      const dte = Math.max(1, Math.round((expNoon - cursor) / 86400000));
      // Spot estimate: baseline * (1 + median return for this day)
      const ret = dayMedianClose[dowName] || 0;
      const spot = baselinePrice * (1 + ret / 100);
      const T = dte / 365;
      const price = bs(spot, strike, T, iv, isCall, 0.045);
      days.push({
        date: new Date(cursor),
        dowName,
        dte,
        spot,
        price,
        isTargetDay: dowName === targetDay
      });
    }
    cursor.setDate(cursor.getDate() + 1);
  }
  if (days.length < 2) {
    return /*#__PURE__*/React.createElement("div", {
      className: "muted",
      style: {
        padding: 16,
        fontSize: 13
      }
    }, "Not enough trading days left this cycle to model theta capture. Pick a later expiration.");
  }

  // Three scenarios.
  const entry = days[0];
  const expDay = days[days.length - 1];
  // 1. Sell now + hold to expiry. Captured = entry premium - intrinsic at exp.
  const expIntrinsic = isCall ? Math.max(expDay.spot - strike, 0) : Math.max(strike - expDay.spot, 0);
  const scenarioHold = {
    label: "Sell now, hold to expiry",
    entry: entry.price,
    exitDay: expDay,
    exit: expIntrinsic,
    captured: entry.price - expIntrinsic,
    daysAtRisk: days.length
  };
  // 2. Sell now + close at end of day BEFORE the typical rally / target day.
  //    Find the last day where dowName != targetDay and there is at least
  //    one more day after it (otherwise we're at expiry anyway).
  let preTargetIdx = -1;
  for (let i = days.length - 1; i >= 1; i--) {
    if (days[i].isTargetDay) {
      preTargetIdx = i - 1;
      break;
    }
  }
  const scenarioClose = preTargetIdx >= 0 ? {
    label: `Sell now, close ${days[preTargetIdx].dowName} EOD`,
    entry: entry.price,
    exitDay: days[preTargetIdx],
    exit: days[preTargetIdx].price,
    captured: entry.price - days[preTargetIdx].price,
    daysAtRisk: preTargetIdx + 1
  } : null;
  // 3. Wait, sell on target day (typical-high day for calls). Hold to expiry.
  const targetIdx = days.findIndex(d => d.isTargetDay);
  const scenarioWait = targetIdx >= 0 ? {
    label: `Wait, sell ${days[targetIdx].dowName} on rally`,
    entry: days[targetIdx].price,
    exitDay: expDay,
    exit: expIntrinsic,
    captured: days[targetIdx].price - expIntrinsic,
    daysAtRisk: days.length - targetIdx
  } : null;
  const scenarios = [scenarioHold];
  if (scenarioClose) scenarios.push(scenarioClose);
  if (scenarioWait && targetIdx > 0) scenarios.push(scenarioWait);

  // Pick the winner (highest captured premium per day at risk, but display
  // raw $ captured as the headline number).
  const winner = scenarios.reduce((a, b) => b.captured > a.captured ? b : a);

  // Chart layout
  const W = 720,
    H = 200;
  const padL = 44,
    padR = 16,
    padT = 16,
    padB = 32;
  const innerW = W - padL - padR,
    innerH = H - padT - padB;
  const xs = days.map((_, i) => i);
  const xScale = i => padL + innerW * i / Math.max(1, days.length - 1);
  const minPrice = Math.min(0, ...days.map(d => d.price));
  const maxPrice = Math.max(...days.map(d => d.price)) * 1.15;
  const yScale = v => padT + innerH - (v - minPrice) / (maxPrice - minPrice || 1) * innerH;
  const linePath = days.map((d, i) => `${i === 0 ? "M" : "L"} ${xScale(i)} ${yScale(d.price)}`).join(" ");

  // Theta per day (forward-difference of price) — last entry has no next.
  const thetas = days.map((d, i) => i + 1 < days.length ? d.price - days[i + 1].price : null);
  return /*#__PURE__*/React.createElement("div", null, /*#__PURE__*/React.createElement("div", {
    style: {
      display: "flex",
      justifyContent: "space-between",
      alignItems: "center",
      marginBottom: 10
    }
  }, /*#__PURE__*/React.createElement("div", {
    className: "muted",
    style: {
      fontSize: 12
    }
  }, "Modeling the ", isCall ? "call" : "put", " at ", /*#__PURE__*/React.createElement("b", {
    style: {
      color: "var(--fg)"
    }
  }, "$", strike.toFixed(2)), " · ", "IV ", /*#__PURE__*/React.createElement("b", {
    style: {
      color: "var(--fg)"
    }
  }, (iv * 100).toFixed(1), "%"), " · ", "target day ", /*#__PURE__*/React.createElement("b", {
    style: {
      color: isCall ? "var(--up)" : "var(--down)"
    }
  }, targetDay))), /*#__PURE__*/React.createElement("div", {
    className: "chart-wrap"
  }, /*#__PURE__*/React.createElement("svg", {
    viewBox: `0 0 ${W} ${H}`,
    className: "chart-svg"
  }, [0, 0.25, 0.5, 0.75, 1].map((p, i) => /*#__PURE__*/React.createElement("line", {
    key: i,
    x1: padL,
    x2: W - padR,
    y1: padT + innerH * (1 - p),
    y2: padT + innerH * (1 - p),
    className: "grid"
  })), days.map((d, i) => d.isTargetDay && /*#__PURE__*/React.createElement("rect", {
    key: `hl${i}`,
    x: xScale(i) - 16,
    y: padT,
    width: "32",
    height: innerH,
    fill: isCall ? colors.up : colors.down,
    opacity: "0.10",
    rx: "3"
  })), /*#__PURE__*/React.createElement("path", {
    d: linePath,
    fill: "none",
    stroke: colors.accent,
    strokeWidth: "2"
  }), days.map((d, i) => /*#__PURE__*/React.createElement("g", {
    key: i
  }, /*#__PURE__*/React.createElement("circle", {
    cx: xScale(i),
    cy: yScale(d.price),
    r: "4",
    fill: d.isTargetDay ? isCall ? colors.up : colors.down : colors.accent,
    stroke: "var(--bg-2)",
    strokeWidth: "1.5"
  }), /*#__PURE__*/React.createElement("text", {
    x: xScale(i),
    y: yScale(d.price) - 10,
    textAnchor: "middle",
    fontSize: "10",
    fontFamily: "ui-monospace, monospace",
    fill: "var(--fg-2)"
  }, "$", d.price.toFixed(2)), /*#__PURE__*/React.createElement("text", {
    x: xScale(i),
    y: H - 16,
    textAnchor: "middle",
    className: "axis-text",
    style: {
      fontWeight: d.isTargetDay ? 700 : 500,
      fill: d.isTargetDay ? isCall ? colors.up : colors.down : "currentColor"
    }
  }, d.dowName), /*#__PURE__*/React.createElement("text", {
    x: xScale(i),
    y: H - 4,
    textAnchor: "middle",
    fontSize: "9",
    fill: "var(--fg-3)",
    fontFamily: "ui-monospace, monospace"
  }, d.dte, "d"))), [minPrice, (minPrice + maxPrice) / 2, maxPrice].map((v, i) => /*#__PURE__*/React.createElement("text", {
    key: `yt${i}`,
    x: padL - 6,
    y: yScale(v) + 3,
    textAnchor: "end",
    className: "axis-text"
  }, "$", v.toFixed(2))))), /*#__PURE__*/React.createElement("div", {
    className: "theta-scenarios"
  }, scenarios.map((s, i) => {
    const isWinner = s.label === winner.label;
    return /*#__PURE__*/React.createElement("div", {
      key: i,
      className: `theta-scenario ${isWinner ? "winner" : ""}`
    }, /*#__PURE__*/React.createElement("div", {
      className: "theta-scenario-name"
    }, s.label), /*#__PURE__*/React.createElement("div", {
      className: "theta-scenario-stats"
    }, /*#__PURE__*/React.createElement("span", null, "Entry ", /*#__PURE__*/React.createElement("b", null, "$", s.entry.toFixed(2))), /*#__PURE__*/React.createElement("span", null, "Exit ", /*#__PURE__*/React.createElement("b", null, "$", s.exit.toFixed(2))), /*#__PURE__*/React.createElement("span", null, "Days ", /*#__PURE__*/React.createElement("b", null, s.daysAtRisk))), /*#__PURE__*/React.createElement("div", {
      className: "theta-scenario-cap",
      style: {
        color: s.captured >= 0 ? "var(--up)" : "var(--down)"
      }
    }, s.captured >= 0 ? "+" : "", "$", s.captured.toFixed(2), "/sh captured"), isWinner && /*#__PURE__*/React.createElement("div", {
      className: "theta-scenario-badge"
    }, "Best expected capture"));
  })), /*#__PURE__*/React.createElement("div", {
    className: "muted",
    style: {
      fontSize: 12,
      lineHeight: 1.55,
      marginTop: 10
    }
  }, /*#__PURE__*/React.createElement("b", {
    style: {
      color: "var(--fg)"
    }
  }, "Read."), " ", "Premium at expiration is intrinsic only, $", expIntrinsic.toFixed(2), ".", " ", "Today's mid is $", entry.price.toFixed(2), ".", " ", "Theta from today through expiry totals $", (entry.price - expIntrinsic).toFixed(2), " if the spot path follows history.", scenarioClose && /*#__PURE__*/React.createElement(React.Fragment, null, " ", " ", "Closing ", scenarioClose.exitDay.dowName, " EOD captures", /*#__PURE__*/React.createElement("b", {
    style: {
      color: "var(--fg)"
    }
  }, " $", scenarioClose.captured.toFixed(2)), " ", "and removes the ", targetDay, " gamma exposure."), " ", "IV used is the chain's marked IV, not a forward forecast.", " ", "Spot path is purely historical median behavior, actuals will deviate."));
}

// ── Intraday chart (v3.19) ─────────────────────────────────────────────────
// Today's 1-minute candles with session VWAP + σ bands, the day-level map
// (prev day H/L/C, premarket, opening range, EM band, rounds) as labeled
// price lines, and Reversal-Radar signal markers. Data = /api/intraday.
// Market cap (v5.47): with `cap` ({shares, as_of, form}, the count that
// applies today) every price on the chart (the bars, VWAP and its bands,
// the level lines) is times it. One count stands for the whole session, so
// the shape is the price's; the axis and the line above say what the
// company was worth, and the level labels keep their price.
function IntradayChart({
  data,
  cap = null
}) {
  const LC = window.LightweightCharts;
  const MC = window.MarketCap;
  const capMode = !!(cap && MC && cap.shares);
  const k = capMode ? cap.shares : 1;
  const wrapRef = React.useRef(null);
  const chartRef = React.useRef(null);
  const refs = React.useRef({});
  const [hoverT, setHoverT] = React.useState(null);
  React.useEffect(() => {
    if (!LC || !wrapRef.current) return;
    const el = wrapRef.current;
    const chart = LC.createChart(el, {
      width: el.clientWidth,
      height: el.clientHeight || 460,
      layout: {
        background: {
          type: "solid",
          color: "transparent"
        },
        textColor: "#9aa4b2",
        fontFamily: "JetBrains Mono, ui-monospace, monospace"
      },
      grid: {
        vertLines: {
          color: "rgba(255,255,255,0.04)"
        },
        horzLines: {
          color: "rgba(255,255,255,0.06)"
        }
      },
      rightPriceScale: {
        borderColor: "rgba(255,255,255,0.1)"
      },
      timeScale: {
        borderColor: "rgba(255,255,255,0.1)",
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 8
      },
      crosshair: {
        mode: LC.CrosshairMode.Normal
      }
    });
    const candles = chart.addCandlestickSeries({
      upColor: "#22c55e",
      downColor: "#ef4444",
      borderUpColor: "#22c55e",
      borderDownColor: "#ef4444",
      wickUpColor: "#22c55e",
      wickDownColor: "#ef4444"
    });
    const vol = chart.addHistogramSeries({
      priceFormat: {
        type: "volume"
      },
      priceScaleId: "vol"
    });
    chart.priceScale("vol").applyOptions({
      scaleMargins: {
        top: 0.85,
        bottom: 0
      }
    });
    const mkLine = (color, width, style) => chart.addLineSeries({
      color,
      lineWidth: width,
      lineStyle: style,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false
    });
    refs.current = {
      candles,
      vol,
      vwap: mkLine("#38bdf8", 2, LC.LineStyle.Solid),
      u1: mkLine("rgba(56,189,248,0.45)", 1, LC.LineStyle.Dotted),
      l1: mkLine("rgba(56,189,248,0.45)", 1, LC.LineStyle.Dotted),
      u2: mkLine("rgba(56,189,248,0.25)", 1, LC.LineStyle.Dotted),
      l2: mkLine("rgba(56,189,248,0.25)", 1, LC.LineStyle.Dotted),
      priceLines: []
    };
    chartRef.current = chart;
    el.__chart = chart; // the render tests read the series
    el.__parts = () => ({
      main: refs.current.candles,
      vol: refs.current.vol,
      vwap: refs.current.vwap,
      lines: refs.current.priceLines || [],
      series: []
    });
    chart.subscribeCrosshairMove(p => setHoverT(p && typeof p.time === "number" ? p.time : null));
    const ro = new window.ResizeObserver(() => {
      if (wrapRef.current) chart.applyOptions({
        width: wrapRef.current.clientWidth
      });
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
      el.__chart = null;
      el.__parts = null;
      try {
        chart.remove();
      } catch (e) {}
      chartRef.current = null;
      refs.current = {};
    };
  }, [LC]);
  React.useEffect(() => {
    const chart = chartRef.current,
      r = refs.current;
    if (!chart || !r.candles || !data || !data.bars || !data.bars.length) return;
    const t = ms => Math.floor(ms / 1000);
    const bars = data.bars.filter(b => b && isCompleteBar(b.open, b.high, b.low, b.close));
    // A session moves a percent or two: the axis needs a decimal more.
    r.candles.applyOptions({
      priceFormat: capMode ? capPriceFormat(1) : {
        type: "price",
        precision: 2,
        minMove: 0.01
      }
    });
    r.candles.setData(ascendingByTime(bars.map(b => ({
      time: t(b.ts),
      open: b.open * k,
      high: b.high * k,
      low: b.low * k,
      close: b.close * k,
      // Premarket prints dimmed so the regular session pops.
      ...(b.pm ? {
        color: "rgba(148,163,184,0.45)",
        borderColor: "rgba(148,163,184,0.45)",
        wickColor: "rgba(148,163,184,0.45)"
      } : {})
    }))));
    r.vol.setData(ascendingByTime(bars.map(b => ({
      time: t(b.ts),
      value: b.volume || 0,
      color: b.pm ? "rgba(148,163,184,0.2)" : b.close >= b.open ? "rgba(34,197,94,0.3)" : "rgba(239,68,68,0.3)"
    }))));
    const vw = data.vwap;
    const set = (series, arr) => series.setData(vw && arr ? vw.ts.map((ts, i) => ({
      time: t(ts),
      value: arr[i] == null ? null : arr[i] * k
    })).filter(p => p.value != null) : []);
    set(r.vwap, vw && vw.vwap);
    set(r.u1, vw && vw.upper1);
    set(r.l1, vw && vw.lower1);
    set(r.u2, vw && vw.upper2);
    set(r.l2, vw && vw.lower2);
    // Level map as labeled price lines (replace on every refresh).
    r.priceLines.forEach(pl => {
      try {
        r.candles.removePriceLine(pl);
      } catch (e) {}
    });
    r.priceLines = [];
    const lvColor = k => k === "pdh" || k === "pdl" || k === "pdc" ? "rgba(234,179,8,0.8)" : k === "pmh" || k === "pml" ? "rgba(168,85,247,0.8)" : k === "orh" || k === "orl" ? "rgba(255,255,255,0.55)" : k === "emh" || k === "eml" ? "rgba(56,189,248,0.8)" : "rgba(148,163,184,0.5)";
    (data.levels || []).forEach(lv => {
      try {
        r.priceLines.push(r.candles.createPriceLine({
          price: lv.price * k,
          color: lvColor(lv.kind),
          lineWidth: 1,
          lineStyle: lv.kind === "round" ? LC.LineStyle.SparseDotted : LC.LineStyle.Dashed,
          axisLabelVisible: true,
          title: capMode ? `${lv.label} ${fmt$(+lv.price)}` : lv.label
        }));
      } catch (e) {}
    });
    // Radar signal markers.
    const marks = (data.signals || []).filter(s => s.ts_ms).map(s => ({
      time: t(s.ts_ms),
      position: s.side === "long" ? "belowBar" : "aboveBar",
      color: s.side === "long" ? "#22c55e" : "#ef4444",
      shape: s.side === "long" ? "arrowUp" : "arrowDown",
      text: `R${s.score}`
    })).sort((a, b) => a.time - b.time);
    try {
      r.candles.setMarkers(marks);
    } catch (e) {}
    chart.timeScale().fitContent();
  }, [data, k]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!LC) return /*#__PURE__*/React.createElement("div", {
    className: "ic-nolc"
  }, "Intraday chart needs the chart library (offline?) \u2014 falling back unavailable.");
  let readout = null;
  if (capMode) {
    const bs = (data && data.bars || []).filter(b => b && isDrawable(b.close));
    const b = hoverT != null && bs.find(x => Math.floor(x.ts / 1000) === hoverT) || bs[bs.length - 1];
    if (b) {
      const when = new Date(b.ts).toLocaleTimeString("en-US", {
        timeZone: "America/New_York",
        hour: "numeric",
        minute: "2-digit"
      });
      readout = `${when} ET · Market cap ${MC.fmtCap(b.close * k)} = ${MC.fmtPrice(b.close)} × ${MC.fmtShares(k)} shares` + ` · shares as of ${MC.fmtDay(cap.as_of)}${cap.form ? ` (${cap.form})` : ""}`;
    }
  }
  // One shape in both modes, as in TVPriceChart: the chart is the second child.
  return /*#__PURE__*/React.createElement(React.Fragment, null, capMode && /*#__PURE__*/React.createElement("div", {
    className: "cap-readout"
  }, readout), /*#__PURE__*/React.createElement("div", {
    className: "tv-price-chart",
    ref: wrapRef
  }));
}
Object.assign(window, {
  capPriceFormat,
  coneBand,
  addShareStrip,
  CAP_MARGINS,
  PRICE_MARGINS,
  CONE_COLOR,
  MA_COLORS,
  CapNotes,
  PriceChart,
  TVPriceChart,
  IntradayChart,
  ReturnsChart,
  WeekExtremesCard,
  WeeklyRecap,
  _weekRows,
  DayBarChart,
  PLChart,
  ThetaPanel,
  attachTouchZoom,
  fmt$,
  fmtPct,
  fmtDate,
  niceTicks,
  isCompleteBar,
  isDrawable,
  placeGutterLabels,
  ascendingByTime
});
})();
