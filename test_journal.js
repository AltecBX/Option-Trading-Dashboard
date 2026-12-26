// test_journal.js (v1.21) — verifies the journal P/L math, CSV export,
// and cumulative series. Pure node. Run:  node test_journal.js
const path = require("path");
const J = require(path.join(__dirname, "journal.js"));

let passed = 0, failed = 0; const fails = [];
function ok(name, cond) {
  if (cond) { passed++; console.log("  PASS  " + name); }
  else { failed++; fails.push(name); console.log("  FAIL  " + name); }
}
function close(a, b) { return Math.abs(a - b) < 1e-6; }

// Reference: short call, sold at 1.50, bought back at 0.40, 2 contracts.
// (1.50 - 0.40) * 100 * 2 = 220 profit.
const shortWin = { ticker: "AAPL", type: "call", entry_premium: 1.50, closed_premium: 0.40, qty: -2, opened_at: "2026-05-01", closed_at: "2026-05-10", strike: 240, expiration: "2026-05-16", entry_delta: 0.21 };
ok("short win pnl", close(J.tradePnl(shortWin), 220));
ok("short win premium collected", close(J.premiumCollected(shortWin), 300));

// Short put that went against us: sold 1.00, closed 1.80, 1 contract = -80.
const shortLoss = { ticker: "TSLA", type: "put", entry_premium: 1.00, closed_premium: 1.80, qty: -1, opened_at: "2026-05-02", closed_at: "2026-05-12" };
ok("short loss pnl", close(J.tradePnl(shortLoss), -80));

// Long position: bought 2.00, sold 3.00, qty +1 = +100.
const longWin = { ticker: "NVDA", type: "call", entry_premium: 2.00, closed_premium: 3.00, qty: 1, opened_at: "2026-05-03", closed_at: "2026-05-11" };
ok("long win pnl", close(J.tradePnl(longWin), 100));
ok("long collects no premium", J.premiumCollected(longWin) === 0);

// Parity check against the inline formula that shipped in WinRateCard.
function inlineFormula(t) {
  const isShort = (t.qty || 0) < 0;
  const qtyAbs = Math.abs(t.qty || 0);
  return isShort
    ? (t.entry_premium - t.closed_premium) * 100 * qtyAbs
    : (t.closed_premium - t.entry_premium) * 100 * qtyAbs;
}
ok("parity with shipped formula (win)", close(J.tradePnl(shortWin), inlineFormula(shortWin)));
ok("parity with shipped formula (loss)", close(J.tradePnl(shortLoss), inlineFormula(shortLoss)));
ok("parity with shipped formula (long)", close(J.tradePnl(longWin), inlineFormula(longWin)));

ok("null trade pnl is 0", J.tradePnl(null) === 0);
ok("missing qty pnl is 0", J.tradePnl({ entry_premium: 1, closed_premium: 0 }) === 0);

// isOption gate
ok("call is option", J.isOption(shortWin) === true);
ok("stock is not option", J.isOption({ type: "stock" }) === false);

// CSV escaping
ok("plain field unquoted", J.csvField("AAPL") === "AAPL");
ok("comma field quoted", J.csvField("a,b") === '"a,b"');
ok("quote field escaped", J.csvField('he said "hi"') === '"he said ""hi"""');
ok("null field empty", J.csvField(null) === "");

// CSV build
const csv = J.buildJournalCsv([shortWin, shortLoss, longWin]);
const rows = csv.split("\n");
ok("csv has header + 3 rows", rows.length === 4);
ok("csv header first col", rows[0].split(",")[0] === "ticker");
ok("csv header has realized_pnl", rows[0].indexOf("realized_pnl") !== -1);
ok("csv short win pnl cell", rows[1].indexOf("220.00") !== -1);
ok("empty journal is header only", J.buildJournalCsv([]).split("\n").length === 1);
ok("stock row leaves pnl blank", (function () {
  const c = J.buildJournalCsv([{ ticker: "AAPL", type: "stock", qty: 100, entry_premium: 0, closed_premium: 0, opened_at: "x", closed_at: "y" }]);
  const cells = c.split("\n")[1].split(",");
  return cells[cells.length - 2] === "" && cells[cells.length - 1] === "";
})());

// Cumulative series: sorted by closed_at, running sum, options only.
const series = J.buildCumulativePnlSeries([longWin, shortWin, shortLoss, { type: "stock", qty: 10, closed_at: "2026-05-09" }]);
ok("series drops stock + sorts", series.length === 3 && series[0].t === "2026-05-10");
ok("series cumulative carries", close(series[series.length - 1].cum, 220 - 80 + 100));
ok("series first cum equals first pnl", close(series[0].cum, series[0].pnl));
ok("series drops rows without closed_at", J.buildCumulativePnlSeries([{ type: "call", entry_premium: 1, closed_premium: 0, qty: -1 }]).length === 0);

// ── Tracked positions (v5.51): three saved shapes, one way to read them ──
// As each screen saved them before v5.51.
const formPos = { id: "f1", ticker: "aapl", type: "call", qty: -200, strike: 260, entryPremium: 2.5,
  expiration: "2027-01-08", iv: 0.3, closed: false, entryDate: "2026-12-20" };
const schwabPos = { id: "schwab_x", ticker: "AAPL", type: "call", strike: 260, expiration: "2027-01-08", qty: -2,
  contracts: 2, entryPrice: 2.5, entryPremium: 2.5, openedAt: "2026-12-20T15:00:00Z", closed: false,
  status: "open", source: "schwab", schwab_id: "x" };
const builtPos = { id: "pos_1", ticker: "AAPL", legs: [{ type: "call", strike: 260, qty: -100, premium: 2.5 },
  { type: "call", strike: 270, qty: 100, premium: 1 }], openedAt: "2026-12-20T15:00:00Z", entryPrice: 251.2,
  expDate: "2027-01-08", contracts: 2, status: "open", notes: "" };
const leg = (p) => J.positionLegs(J.readPosition(p))[0];
ok("two contracts sold read the same from the form, from Schwab and from the builder",
   [formPos, schwabPos, builtPos].every(p => JSON.stringify(leg(p)) === JSON.stringify(
     { type: "call", strike: 260, qty: -200, premium: 2.5, expiration: "2027-01-08" })));
ok("reading twice changes nothing",
   [formPos, schwabPos, builtPos].every(p => JSON.stringify(J.readPosition(J.readPosition(p))) === JSON.stringify(J.readPosition(p))));
ok("a form entry has a status, a ticker in capitals and a contract count",
   (p => p.status === "open" && p.ticker === "AAPL" && p.contracts === 2)(J.readPosition(formPos)));
ok("a form entry closed before v5.51 is closed for every card",
   J.readPosition({ ...formPos, closed: true, closedPremium: 0.4 }).status === "closed");
ok("shares stay shares", J.readPosition({ id: 1, ticker: "AAPL", type: "stock", qty: 250, entryPremium: 200 }).qty === 250);
ok("a missing entry premium is missing, not zero", J.readPosition({ ...formPos, entryPremium: undefined }).entryPremium === null);
const junk = [null, 7, "x", [], {}, { ticker: 5 }, { ticker: "AAPL", type: "call" }, { ...formPos, strike: "abc" },
  { ...builtPos, legs: null }, { ...builtPos, legs: [null] }, { ...builtPos, legs: [{ type: "call", strike: 260 }] }];
const readJunk = J.readPositions(JSON.stringify([...junk, formPos]));
ok("entries that cannot be read are marked, and the good one beside them still reads",
   readJunk.length === 8 && readJunk.slice(0, 7).every(p => p.bad) && !readJunk[7].bad);
ok("what was saved in an unreadable entry is kept", readJunk[3].strike === "abc" && readJunk[3].expiration === "2027-01-08");
ok("storage that is not a list is an empty list",
   ["{", "null", '{"a":1}', null, ""].every(r => J.readPositions(r).length === 0));

// ── Short legs for the timing card's shock table (v5.51) ──
const strangle = { ...builtPos, id: "s1", contracts: 3, legs: [{ type: "call", strike: 270, qty: -100, premium: 1.5 },
  { type: "put", strike: 230, qty: -100, premium: 1.2 }] };
const book = J.shortLegs([formPos, schwabPos, strangle, { ...formPos, closed: true, closedPremium: 1 }, builtPos,
  { ...formPos, entryPremium: "" }, { ...formPos, qty: 200 }, { id: 1, ticker: "AAPL", type: "stock", qty: -100, entryPremium: 9 },
  { ...formPos, strike: "abc" }].map(J.readPosition));
ok("each open short is counted in contracts, at the credit it was sold for",
   JSON.stringify(book.legs.map(l => [l.symbol, l.strike, l.kind, l.expiry, l.credit, l.contracts])) === JSON.stringify([
     ["AAPL", 260, "call", "2027-01-08", 2.5, 2], ["AAPL", 260, "call", "2027-01-08", 2.5, 2],
     ["AAPL", 270, "call", "2027-01-08", 1.5, 3], ["AAPL", 230, "put", "2027-01-08", 1.2, 3]]));
ok("a spread and a sale without a price are left out and said, the rest is not short options", book.left === 2);

// ── Closing a position (v5.51) ──
const shut = (p, premium) => J.closedTrade(J.readPosition({ ...p, closed: true, closedPremium: premium, closedAt: "2026-12-24T15:00:00Z" }));
ok("a closed position is one journal trade, in contracts, whatever screen saved it",
   [formPos, schwabPos].every(p => { const t = shut(p, 0.4);
     return t.ticker === "AAPL" && t.type === "call" && t.strike === 260 && t.expiration === "2027-01-08" && t.qty === -2
       && t.closed_at === "2026-12-24T15:00:00Z" && String(t.opened_at).startsWith("2026-12-20")
       && close(J.tradePnl(t), 420); }));
ok("two identical lots stay two trades", shut(formPos, 1).position_id === "f1" && shut(schwabPos, 1).position_id === "schwab_x");
ok("an option that expired worthless is a trade at zero", shut(formPos, 0).closed_premium === 0);
ok("nothing is journaled for an open position, shares, a missing price or an unreadable entry",
   [J.closedTrade(J.readPosition(formPos)), shut({ id: 1, ticker: "AAPL", type: "stock", qty: 100, entryPremium: 9 }, 10),
    shut({ ...formPos, entryPremium: "" }, 1), shut(formPos, null), shut({ ...formPos, strike: "abc" }, 1), J.closedTrade(null)]
     .every(t => t === null));

console.log("\n" + passed + "/" + (passed + failed) + " passed, " + failed + " failed");
if (failed) { console.log("FAILED: " + fails.join(", ")); process.exit(1); }
