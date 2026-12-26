// journal.js (v1.21) — pure helpers over the closed-trade journal and,
// since v5.51, over the tracked positions that feed it.
// One source of truth for the realized P/L math so the Win Rate tiles,
// the CSV export, and the cumulative P/L chart can never disagree.
// No DOM, no network. Dual exported for node tests (test_journal.js)
// and the browser via window.JournalUtil.
//
// Journal entry shape (POSTed to /api/trade_journal in v1.15):
//   ticker, type ("call"|"put"|stock), entry_premium, closed_premium,
//   qty (negative = short / sold), opened_at, closed_at,
//   optional: strike, expiration, entry_delta.

(function () {
  // Realized P/L per trade, in dollars. Short (qty<0, sold premium)
  // profits when the close price is below entry. Mirrors the formula
  // that shipped inline in WinRateCard (v1.15) exactly.
  function tradePnl(t) {
    if (!t) return 0;
    var qtyAbs = Math.abs(Number(t.qty) || 0);
    var entry = Number(t.entry_premium) || 0;
    var close = Number(t.closed_premium) || 0;
    var isShort = (Number(t.qty) || 0) < 0;
    return isShort
      ? (entry - close) * 100 * qtyAbs
      : (close - entry) * 100 * qtyAbs;
  }

  // Gross premium collected on a short entry. Long entries collect none.
  function premiumCollected(t) {
    if (!t) return 0;
    var isShort = (Number(t.qty) || 0) < 0;
    if (!isShort) return 0;
    return (Number(t.entry_premium) || 0) * 100 * Math.abs(Number(t.qty) || 0);
  }

  // True only for option rows. Stock rows are excluded from win-rate and
  // the P/L chart so the metric reflects premium-selling specifically.
  function isOption(t) {
    return t && (t.type === "call" || t.type === "put");
  }

  // Escape one CSV field per RFC 4180: wrap in quotes and double any
  // embedded quote when the value contains a comma, quote, or newline.
  function csvField(v) {
    if (v === null || v === undefined) return "";
    var s = String(v);
    if (/[",\n\r]/.test(s)) return '"' + s.replace(/"/g, '""') + '"';
    return s;
  }

  // Build a tax-prep CSV string from the full journal (all rows, not
  // just options). realized_pnl and premium_collected are filled for
  // option rows and left blank otherwise. Returns header-only when empty.
  function buildJournalCsv(trades) {
    var cols = ["ticker", "type", "strike", "expiration", "qty",
                "entry_premium", "closed_premium", "entry_delta",
                "opened_at", "closed_at", "realized_pnl", "premium_collected"];
    var lines = [cols.join(",")];
    var list = Array.isArray(trades) ? trades : [];
    for (var i = 0; i < list.length; i++) {
      var t = list[i];
      var pnl = isOption(t) ? tradePnl(t).toFixed(2) : "";
      var prem = isOption(t) ? premiumCollected(t).toFixed(2) : "";
      lines.push([
        csvField(t.ticker), csvField(t.type), csvField(t.strike),
        csvField(t.expiration), csvField(t.qty), csvField(t.entry_premium),
        csvField(t.closed_premium), csvField(t.entry_delta),
        csvField(t.opened_at), csvField(t.closed_at),
        csvField(pnl), csvField(prem),
      ].join(","));
    }
    return lines.join("\n");
  }

  // Cumulative realized P/L over time for the chart. Option rows only,
  // sorted ascending by closed_at, running sum carried forward. Returns
  // [{ t: closed_at, pnl, cum }]. Rows without a closed_at are dropped.
  function buildCumulativePnlSeries(trades) {
    var list = (Array.isArray(trades) ? trades : [])
      .filter(function (t) { return isOption(t) && t.closed_at; })
      .slice()
      .sort(function (a, b) {
        return String(a.closed_at).localeCompare(String(b.closed_at));
      });
    var cum = 0;
    var out = [];
    for (var i = 0; i < list.length; i++) {
      var p = tradePnl(list[i]);
      cum += p;
      out.push({ t: list[i].closed_at, pnl: p, cum: cum });
    }
    return out;
  }

  // ── Tracked positions (v5.51) ─────────────────────────────────────────
  // Three screens save positions, each in its own shape: the chain builder
  // (legs, no type), the "+ Add position" form (one contract, quantity in
  // shares) and the Schwab import (one contract, quantity in contracts).
  // A card written for one of them divided by a hundred, multiplied by one
  // or threw on the others. Everything saved is read through
  // readPositions() and everything added goes through readPosition(), so
  // the cards see one shape:
  //   qty is in SHARES, signed: -200 is two contracts sold (stock: shares)
  //   contracts = |qty| / 100 for a single contract, or how many times the
  //     legs were traded for a built one
  //   status and closed agree; expiration and expDate are YYYY-MM-DD or null
  //   a number that is missing or not a number is null, never 0
  // An entry that cannot be read keeps what was saved and gets bad: true.
  // The cards leave it out of every number and offer only to delete it.

  function num(v) {
    if (v === null || v === undefined || v === "" || typeof v === "boolean") return null;
    var n = Number(v);
    return isFinite(n) ? n : null;
  }
  function day(v) {
    var m = /^\d{4}-\d{2}-\d{2}/.exec(typeof v === "string" ? v : "");
    return m && !isNaN(new Date(m[0] + "T12:00:00")) ? m[0] : null;
  }
  function stamp(v) {
    return typeof v === "string" && !isNaN(new Date(v)) ? v : null;
  }
  function kind(v) {
    var t = String(v || "").toLowerCase();
    return t === "call" || t === "put" || t === "stock" ? t : null;
  }
  // Option quantity in shares. A contract count beside it settles the unit;
  // without one, only a whole number of hundreds can already be shares.
  function optionShares(qty, contracts) {
    var q = num(qty), n = Math.abs(num(contracts) || 0);
    if (!q) return null;
    if (n) return (q < 0 ? -1 : 1) * n * 100;
    return q % 100 === 0 ? q : q * 100;
  }

  function readPosition(p) {
    if (!p || typeof p !== "object" || Array.isArray(p)) return null;
    var out = {};
    for (var k in p) out[k] = p[k];
    delete out.bad;
    out.id = p.id != null ? String(p.id) : "pos_" + Math.random().toString(36).slice(2);
    out.ticker = String(p.ticker || p.symbol || "").toUpperCase().trim();
    out.closed = p.closed === true || p.status === "closed";
    out.status = out.closed ? "closed" : "open";
    out.openedAt = stamp(p.openedAt);
    out.closedAt = stamp(p.closedAt);
    out.entryDate = day(p.entryDate) || day(p.openedAt);
    out.expiration = out.expDate = day(p.expiration) || day(p.expDate);
    out.entryPrice = num(p.entryPrice);
    out.exitPrice = num(p.exitPrice);
    var type = kind(p.type || p.kind), ok = !!out.ticker;
    if (type) {
      out.type = type;
      out.strike = num(p.strike);
      out.qty = type === "stock" ? (num(p.qty) || null) : optionShares(p.qty, p.contracts);
      out.contracts = type === "stock" || !out.qty ? null : Math.abs(out.qty) / 100;
      out.entryPremium = num(p.entryPremium);
      // Schwab's average price is the option's premium.
      if (out.entryPremium === null) out.entryPremium = out.entryPrice;
      out.closedPremium = num(p.closedPremium);
      ok = ok && !!out.qty && (type === "stock" || out.strike > 0);
    } else {
      delete out.type;
      out.contracts = Math.abs(num(p.contracts) || 1);
      var legs = Array.isArray(p.legs) ? p.legs : [];
      out.legs = legs.map(function (l) {
        l = l && typeof l === "object" ? l : {};
        return { type: kind(l.type), strike: num(l.strike), qty: optionShares(l.qty),
                 premium: num(l.premium), expiration: day(l.expiration) || out.expiration };
      });
      ok = ok && legs.length > 0 && out.legs.every(function (l) {
        return (l.type === "call" || l.type === "put") && l.strike > 0 && l.qty && l.premium !== null;
      });
    }
    if (ok) return out;
    var bad = {};
    for (k in p) bad[k] = p[k];
    bad.id = out.id;
    bad.bad = true;
    return bad;
  }

  // What localStorage holds, as a list of readable positions.
  function readPositions(raw) {
    var list;
    try { list = JSON.parse(raw || "[]"); } catch (e) { list = []; }
    return (Array.isArray(list) ? list : []).map(readPosition).filter(Boolean);
  }

  // The contracts a position holds, whatever screen saved it, quantity in
  // shares for the whole position.
  function positionLegs(p) {
    if (p.type) {
      return [{ type: p.type, strike: p.strike, qty: p.qty, premium: p.entryPremium, expiration: p.expiration }];
    }
    return p.legs.map(function (l) {
      return { type: l.type, strike: l.strike, qty: l.qty * p.contracts, premium: l.premium, expiration: l.expiration };
    });
  }

  // The open short options, for the timing card's shared-shock table, which
  // prices every leg as sold and naked (v5.51). A spread's bought leg would be
  // missing from its loss, and a sale with no price has no credit, so those
  // positions are counted in `left` instead of being half counted in the table.
  function shortLegs(positions) {
    var legs = [], left = 0;
    (Array.isArray(positions) ? positions : []).forEach(function (p) {
      if (!p || p.bad || p.closed) return;
      var held = positionLegs(p);
      if (!held.some(function (l) { return isOption(l) && l.qty < 0; })) return;
      if (!held.every(function (l) { return isOption(l) && l.qty < 0 && l.premium !== null && l.expiration; })) { left++; return; }
      held.forEach(function (l) {
        legs.push({ symbol: p.ticker, strike: l.strike, kind: l.type, expiry: l.expiration,
                    credit: l.premium, contracts: -l.qty / 100 });
      });
    });
    return { legs: legs, left: left };
  }

  // What a closed position adds to the trade journal (v5.51). Contracts are
  // signed there, and position_id tells two identical lots apart, so sending
  // the same close twice is still one trade. null when there is nothing to
  // score: shares, or a price at either end that is not known (a missing one
  // would count as zero and turn the whole premium into profit or loss).
  function closedTrade(p) {
    if (!p || p.bad || !p.closed || !isOption(p) || p.entryPremium === null || p.closedPremium === null) return null;
    return {
      ticker: p.ticker, type: p.type, strike: p.strike, expiration: p.expiration, qty: p.qty / 100,
      entry_premium: p.entryPremium, closed_premium: p.closedPremium, entry_delta: num(p.entryDelta),
      opened_at: p.openedAt || p.entryDate, closed_at: p.closedAt || day(p.closedDate), position_id: p.id,
    };
  }

  var api = {
    tradePnl: tradePnl,
    premiumCollected: premiumCollected,
    isOption: isOption,
    csvField: csvField,
    buildJournalCsv: buildJournalCsv,
    buildCumulativePnlSeries: buildCumulativePnlSeries,
    readPosition: readPosition,
    readPositions: readPositions,
    positionLegs: positionLegs,
    shortLegs: shortLegs,
    closedTrade: closedTrade,
  };

  if (typeof window !== "undefined") { window.JournalUtil = api; }
  if (typeof module !== "undefined" && module.exports) { module.exports = api; }
})();
