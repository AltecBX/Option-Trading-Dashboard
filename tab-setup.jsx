// tab-setup.jsx — LAZY CHUNK. The Best Setup card: one explained
// recommendation built from every layer the app already computes, so the
// answer arrives without visiting five tabs and combining them by hand.
//
// The card's job is not to look confident. It is to show the trade AND the
// evidence behind it, including the evidence that is missing — because the
// one thing that would make this feature dangerous is a recommendation to
// sell closer to the money that reads exactly like a well-supported one.
//
// Endpoint: GET /api/setup?symbol=X

// A throttled request is a "not now", not an answer about the symbol. The
// backend marks those refusals retryable; both cards below wait them out on
// this schedule instead of parking a button in front of the reader.
// The wait itself comes from throttleHit() in app-lib, shared with the main
// symbol load and the other card. The broker throttles the CONNECTION, so
// three components each keeping their own backoff means three waves of
// retries at something that just asked for fewer — which is how a few
// seconds of throttling turns into a minute of it.
const SU_RETRY_TIP =
  "Your broker limits how many requests it will answer in a short window, "
  + "and switching between symbols quickly can cross that line. It is a "
  + "temporary refusal, not a problem with this symbol or your account, so "
  + "the card is waiting it out and will load by itself. Try again asks "
  + "sooner.";

// Shared by both cards: hold a countdown, fire the reload when it hits zero,
// and start over whenever the thing being looked at changes.
//
// The reload arrives as a ref rather than a value because the card's load
// function has to be able to report back into this hook, and a plain
// argument would make the two definitions depend on each other's order.
function useThrottleRetry(loadRef, resetKey) {
  const [retryIn, setRetryIn] = useState(null);
  // Only this card's countdown resets on a new symbol. The shared budget
  // deliberately does not: switching symbols is what provokes the broker,
  // so resetting the escalation on every switch defeats the backoff.
  useEffect(() => { setRetryIn(null); }, [resetKey]);
  useEffect(() => {
    if (retryIn == null) return;
    if (retryIn <= 0) {
      setRetryIn(null);
      if (loadRef.current) loadRef.current(true);
      return;
    }
    const t = setTimeout(() => setRetryIn((s) => (s == null ? null : s - 1)), 1000);
    return () => clearTimeout(t);
  }, [retryIn, loadRef]);
  // Called with each payload: joins the shared wait when the refusal was
  // transient. throttleHit returns null once the budget is spent, and the
  // card then leaves the message and the button standing.
  const consider = React.useCallback((d) => {
    if (!(d && d.ok === false && d.retryable)) return false;
    const wait = throttleHit();
    if (!wait) return false;
    setRetryIn(wait);
    return true;
  }, []);
  const cancel = React.useCallback(() => setRetryIn(null), []);
  return { retryIn, consider, cancel };
}

// The waiting notice, so both cards say it the same way.
function SuRetryNote({ err, retryIn, onRetry }) {
  return (
    <React.Fragment>
      <div className="research-error" title={retryIn != null ? SU_RETRY_TIP : null}>
        {err}
        {retryIn != null
          ? ` Trying again in ${retryIn} second${retryIn === 1 ? "" : "s"}…`
          : null}
      </div>
      <button className="card-error-btn st-retry" onClick={onRetry}>
        Try again
      </button>
    </React.Fragment>
  );
}

// The hosting layer can answer a data request with a PAGE — a gateway error
// while the server is busy, or the sign-in screen once the Cloudflare
// session expires. Reading a page as JSON throws "Unexpected token '<'",
// which is a sentence about the browser's parser, not about anything the
// reader can act on — and it went on screen verbatim (LITE, 8:57 AM).
// So: read text, try JSON, and when it is a page say WHICH KIND in words.
// Only the gateway kind self-heals, so only it joins the retry countdown.
const SU_ERR_GATEWAY =
  "The server answered with an error page instead of data — that is the "
  + "hosting layer having a moment, not a problem with this symbol.";
const SU_ERR_SIGNIN =
  "The app's sign-in page answered instead of data. Reload the page to "
  + "sign back in — nothing is wrong with this symbol.";
const SU_ERR_OFFLINE =
  "The app could not be reached. Check the connection, then press Try again.";

async function suReadJson(r) {
  const text = await r.text();
  try { return { d: JSON.parse(text) }; }
  catch (_e) {
    // A 2xx page is Cloudflare Access serving its sign-in screen with a
    // success status; retrying cannot sign anyone in. Anything else with a
    // page body is the gateway failing, which clears by itself.
    return r.ok
      ? { d: null, err: SU_ERR_SIGNIN, retryable: false }
      : { d: null, err: SU_ERR_GATEWAY, retryable: true };
  }
}

function suHumanError(e) {
  const m = String(e && e.message ? e.message : e);
  return /fetch|network/i.test(m) ? SU_ERR_OFFLINE : m;
}

const SU_TIP = {
  action: "The side, expiration, strike and delta the evidence supports, from every layer the app already computes — weekly range, streaks, swing maturity, premium, implied volatility, probability, liquidity and gamma exposure.",
  negative_ev: "The best contract the evidence allows pays less than it is worth at the volatility this stock actually realizes. A high probability of keeping the credit is not the same as a profitable trade: sold repeatedly at this price it loses money, because the occasional loss is bigger than all the credits it took to get there. Nothing is recommended rather than the least-bad option.",
  veto: "Refused on dealer positioning: price sits below the gamma flip AND the strike sits in negative gamma nearby, which is the arrangement where an adverse move accelerates instead of fading. Gamma never opens a trade here, but it is allowed to stop one.",
  no_trade: "No contract on this expiration satisfies both the delta band and the measured distance the evidence supports. Saying nothing is the honest answer when the ladder has nothing that qualifies.",
  no_trade_today: "Both sides were examined and neither produced a sale worth making. This is a finding, not a gap in the data — the reason below names the contract that came closest on each side and why it was turned down. Most days on most symbols there is no edge, and a card that always finds one is not measuring anything.",
  credit: "The credit at the BID, not the mid. The bid is the only price a resting sell order is actually promised.",
  premium: "The credit as a percentage of the collateral this trade ties up.",
  annual: "That premium rate extended to a full year. A comparison figure, not a forecast — it assumes you keep finding the same trade.",
  keep: "How often this strike finishes out of the money, at the volatility this stock actually realizes rather than the volatility the market is charging for.",
  ev: "Credit at the bid, minus what the contract is worth at the volatility this stock actually realizes, minus costs. Positive means the market is paying more than the risk is worth.",
  tail: "In the worst 5% of outcomes, the average loss. Not the worst case — the average of the bad cases.",
  breakeven: "The price at which this trade stops making money at expiration.",
  collateral: "The capital this position ties up.",
  spread: "The bid-ask spread as a percentage of the mid. A wide market is expensive to manage even when the credit looks good.",
  band: "The delta range the evidence supports. It stays at the conservative default unless a measured sample says this stock, in this state, travels less far than the market is pricing.",
  raised: "The measured evidence supports selling nearer the money than the default. The distance floor below is the promise being made — the strike must sit at least that far out.",
  notraised: "No measured evidence supports selling nearer the money, so this is the conservative default strike rather than an optimised one.",
  floor: "How far out of the money the strike must sit for the MEASURED keep rate to clear the target, on the conservative (lower-bound) reading of the sample.",
  conditioning: "Which past bars counted as 'this state'. The rule is fixed in advance and shown here, because choosing it after seeing which answer is better would be picking the winner and calling it evidence.",
  confidence: "How much of this recommendation is actually supported. It falls when the layers disagree, when the sample is thin, when gamma positioning argues the other way, or when the contract cannot be traded well.",
  gex: "Gamma exposure is never a reason to take this trade. It can leave it alone, pull the strike back when the path runs through negative gamma, or refuse it outright.",
  iv30: "Constant-maturity 30-day implied volatility — what the market is charging.",
  erv: "The volatility this stock is forecast to actually realize. The gap between this and implied volatility is where premium selling makes money.",
  vrp: "Implied volatility minus expected realized volatility, in points. Positive means options are priced above what the stock is likely to do.",
  report_card: "Every trade this board has shown is written down the first day it appears. Later, each leg is priced with Unusual Whales' real daily history for that exact option: on the expiry day for a finished trade, today for one still open. Credit taken in minus the cost to buy it back, per contract, if held to expiry.",
  uw_check: "Unusual Whales' second opinion: its 30-day implied volatility against how much the stock actually moved over the last 21 trading days. RICH means options are priced for more than the stock has been doing, so sellers are overpaid; THIN means underpaid. Rows where UW agrees it is RICH lead the board; THIN rows drop to the bottom because the two measurements disagree.",
  measured: "How often price actually travelled each distance within the life of this option — in this state, and from any ordinary bar for comparison. The keep rate is shown on its conservative lower bound.",
  baseline: "The same question asked of every ordinary bar. The conditional rate has to beat this, or the state is not special.",
  alt: "The other side, for comparison. It is shown so the choice is visible rather than assumed.",
  // ── the board ─────────────────────────────────────────────────────────
  board: "What is worth SELLING today, ranked by how rich each option is against what that stock itself realizes — not by how many dollars it pays, which mostly just tracks how volatile the stock is.",
  richness: "Where today's premium sits against this stock's OWN past premiums. 90 means richer than 90% of the readings on file. When too few readings exist for a percentile, it falls back to the raw ratio and the row says which.",
  rich_basis: "Which measurement the ranking used. PERCENTILE means enough of this stock's own history is on file to say where today sits in it. RATIO means there is not yet, so this is simply how many times over the option pays what the stock realizes.",
  roc: "What you collect as a percentage of the money the trade ties up — for a spread, the most you can lose. Independent of share price.",
  board_skip: "Names the scan measured and then refused, with the reason. A short list is only trustworthy if you can see what did not make it and why.",
  universe: "How many names were ranked for free against how many had their option chain actually measured. Every chain costs a network round trip, so the scan ranks everything and measures the best few.",
  expiry: "The expiration this credit and return are quoted for — the one the premium engine judged richest inside the selling window, not automatically the nearest monthly.",
  stale: "The Premium Edge scan writes its board to disk and reloads it on restart, so a board can outlive the connection that produced it. When the scan has not completed within the day, every price and premium below is from whenever it last succeeded — usually a lapsed broker sign-in.",
  tally: "Why the measured names did not qualify, counted by reason. If nearly all of them say the same thing — especially 'no premium reading' — that points at the data upstream rather than a quiet market.",
  collect: "The credit for one contract (100 shares), at the BID — the only price a resting sell order is promised. Yours to keep if the stock stays on the right side of the strike you sell.",
  max_loss: "The most this trade can lose, per contract, if the stock runs all the way through the strikes: the width between the two strikes minus the credit you collected. The bought option is what caps it.",
  iv_vs_erv: "Implied volatility (what the market is charging) against expected realized volatility (what this stock is forecast to actually move). The first bigger than the second is the whole reason to sell.",
  delta_short: "The delta of the option you SELL — roughly the market's odds that it finishes in the money. 0.17 is about a 1-in-6 chance.",
  board_how: "Ranked by how rich each option is against what that stock itself realizes, not by how many dollars it pays. Same delta you always sell: this picks the names and the days, not the strike.",
  board_earn: "Earnings inside the option's life excludes a name here. That is the opposite of the Premium Edge scan, which seeks earnings out — because a trader who closes before the report harvests that premium, and one who holds to expiry underwrites it.",
};

const suNum = (v, d = 2) => (v == null || !isFinite(v) ? "—" : Number(v).toFixed(d));
const suPct = (v, d = 1) => (v == null || !isFinite(v) ? "—" : `${Number(v).toFixed(d)}%`);
const suMoney = (v, d = 2) => (v == null || !isFinite(v) ? "—" : `$${Number(v).toFixed(d)}`);
const suSigned = (v, d = 0) =>
  (v == null || !isFinite(v) ? "—" : `${v >= 0 ? "+" : "−"}$${Math.abs(v).toFixed(d)}`);
// House rule: dates read "September 18, 2026".
const suDate = (s) => {
  if (!s) return "—";
  const d = new Date(String(s).length <= 10 ? `${s}T12:00:00` : s);
  return Number.isNaN(d.getTime()) ? String(s)
    : d.toLocaleDateString("en-US", { month: "long", day: "numeric", year: "numeric" });
};
const suTime = (s) => {
  if (!s) return "—";
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? String(s)
    : d.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
};

const SU_CONF_TONE = { HIGH: "up", MODERATE: "warn", LOW: "down", WEAK: "down" };

function SuStat({ label, value, tip, tone }) {
  return (
    <div className="su-stat" title={tip}>
      <span className="su-stat-label">{label}</span>
      <span className={`su-stat-value ${tone || ""}`}>{value}</span>
    </div>
  );
}

// The measured evidence, as a table. This is the part that decides whether
// the strike may move nearer the money, so it is shown in full rather than
// summarised into a verdict.
function SuMeasured({ measured, floorPct }) {
  const rows = (measured && measured.rows) || [];
  if (!rows.length) {
    return (
      <div className="research-empty">
        {(measured && measured.reason)
          || "No measured history for how far this stock travels in this state."}
      </div>
    );
  }
  return (
    <div className="st-scroll">
      <table className="scan-table su-table">
        <thead>
          <tr>
            <th title="How far out of the money, as a percentage of the current price.">Distance</th>
            <th className="scan-num" title={SU_TIP.measured}>Reached it</th>
            <th className="scan-num" title={SU_TIP.baseline}>From any bar</th>
            <th className="scan-num" title="How much better this state is than the stock's ordinary behaviour, in percentage points.">Difference</th>
            <th className="scan-num" title="Share of windows in which price did NOT travel this far — the seller's win rate.">Kept</th>
            <th className="scan-num" title="The conservative lower bound of that keep rate. This is the number the strike is chosen on, never the point estimate.">Kept, low bound</th>
            <th className="scan-num" title="How many windows this rate is measured over.">Windows</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(r => {
            const meets = floorPct != null && r.distance_pct >= floorPct;
            return (
              <tr key={r.distance_pct} className={meets ? "su-row-meets" : ""}
                  title={meets ? "At or beyond the distance the evidence requires." : undefined}>
                <td className="scan-sym">{suPct(r.distance_pct)}</td>
                <td className="scan-num">{suPct(r.touch_pct)}</td>
                <td className="scan-num muted">{suPct(r.baseline_touch_pct)}</td>
                <td className={`scan-num ${(r.edge_points || 0) > 0 ? "up" : ""}`}>
                  {/* One decimal on every row: a column that reads
                      "+2.6 / +3 / +9.7" makes the reader stop and work out
                      whether the middle one is a different kind of number. */}
                  {r.edge_points == null ? "—"
                    : `${r.edge_points > 0 ? "+" : r.edge_points < 0 ? "−" : ""}`
                      + Math.abs(r.edge_points).toFixed(1)}
                </td>
                <td className="scan-num">{suPct(r.keep_pct)}</td>
                <td className="scan-num su-strong">{suPct(r.keep_pct_low)}</td>
                <td className="scan-num muted">{r.n}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function SuRecommendation({ rec, data }) {
  if (!rec) return null;
  if (!rec.ok) {
    return (
      <div className="su-refused">
        <b title={rec.negative_ev ? SU_TIP.negative_ev
                  : rec.vetoed ? SU_TIP.veto : SU_TIP.no_trade}>
          {rec.vetoed ? "Refused on market structure."
           : rec.negative_ev ? "No premium sale worth making here."
           : "No trade here."}
        </b>{" "}
        {rec.reason}
      </div>
    );
  }
  const conf = rec.confidence || {};
  const ceil = rec.ceiling || {};
  const raised = !!rec.band_raised;
  return (
    <React.Fragment>
      <div className="su-headline">
        <div className="su-action" title={SU_TIP.action}>
          <span className={`su-side su-side-${rec.side}`}>{rec.action}</span>
          <span className="su-strike"
                title="The strike price to sell.">{suNum(rec.strike, 2)}</span>
          <span className="su-delta" title="The market's own delta for this strike — its estimate of the chance it finishes in the money.">
            {suNum(Math.abs(rec.delta), 2)} delta
          </span>
        </div>
        <div className="su-expiry">
          <span title="The expiration this recommendation is for. Chosen as the richest tenor inside the selling window, never a fixed 30 days.">
            {suDate(rec.expiration)}
          </span>
          <span className="muted"> · {suNum(rec.dte, 0)} days</span>
        </div>
        <span className={`su-conf su-conf-${SU_CONF_TONE[conf.label] || "mut"}`}
              title={SU_TIP.confidence + (conf.reasons && conf.reasons.length
                ? " " + conf.reasons.join(" ") : "")}>
          {conf.label} confidence
        </span>
      </div>

      <div className={`su-band ${raised ? "su-band-raised" : ""}`}
           title={raised ? SU_TIP.raised : SU_TIP.notraised}>
        {raised ? (
          <React.Fragment>
            <b>The evidence supports selling nearer the money.</b>{" "}
            Any strike at least <b>{suPct(ceil.min_distance_pct)}</b> out qualifies —
            measured over {ceil.n} windows in this state, price stayed inside that
            distance {suPct(ceil.keep_pct_low, 0)} of the time on the conservative bound.
          </React.Fragment>
        ) : (
          <React.Fragment>
            <b>Conservative default strike.</b>{" "}
            {ceil.why || "No measured evidence supports selling nearer the money."}
          </React.Fragment>
        )}
      </div>

      <div className="su-stats">
        <SuStat label="Credit" value={suMoney(rec.credit)} tip={SU_TIP.credit} tone="up" />
        <SuStat label="Premium on collateral" value={suPct(rec.premium_pct_collateral, 2)}
                tip={SU_TIP.premium} />
        <SuStat label="Annualized" value={suPct(rec.annualized_pct, 0)} tip={SU_TIP.annual} />
        <SuStat label="Keeps it" value={suPct(rec.p_keep_model, 0)} tip={SU_TIP.keep}
                tone={rec.p_keep_model >= 80 ? "up" : ""} />
        <SuStat label="Expected value" value={suSigned(rec.ev_per_contract)}
                tip={SU_TIP.ev} tone={(rec.ev_per_contract || 0) > 0 ? "up" : "down"} />
        <SuStat label="Worst-5% loss" value={suMoney(rec.tail_loss_per_share)}
                tip={SU_TIP.tail} tone="down" />
        <SuStat label="Breakeven" value={suMoney(rec.breakeven)} tip={SU_TIP.breakeven} />
        <SuStat label="Collateral" value={suMoney(rec.collateral, 0)} tip={SU_TIP.collateral} />
      </div>

      <div className="su-cols">
        <div className="su-col">
          <span className="kicker"
                title="The factors supporting this trade, each traceable to the tab that computed it.">Why this trade</span>
          <ul className="su-list">
            {(rec.why || []).map((w, i) => <li key={i}>{w}</li>)}
          </ul>
        </div>
        <div className="su-col">
          <span className="kicker"
                title="The risks in this specific trade — not a generic disclaimer. An empty list here would itself be a warning sign.">What could go wrong</span>
          <ul className="su-list su-list-risk">
            {(rec.risks || []).map((w, i) => <li key={i}>{w}</li>)}
          </ul>
        </div>
      </div>
    </React.Fragment>
  );
}

function BestSetupCard({ apiFetch, ticker, onOpenTab }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const seq = useRef(0);
  const loadRef = useRef(null);
  const retry = useThrottleRetry(loadRef, ticker);

  const load = React.useCallback(async (force) => {
    const sym = String(ticker || "").trim().toUpperCase();
    if (!sym) return;
    const mine = ++seq.current;
    setBusy(true);
    try {
      const r = await apiFetch(`/api/setup?symbol=${encodeURIComponent(sym)}`
                               + (force ? "&force=1" : ""));
      const { d, err: pageErr, retryable } = await suReadJson(r);
      // A slow response for an older ticker must never paint over a newer
      // one — the same sequence guard the Patterns tab needed.
      if (mine !== seq.current) return;
      if (d == null) {
        setData(null);
        setErr(pageErr);
        retry.consider({ ok: false, retryable });
        return;
      }
      if (d.symbol && d.symbol !== sym) return;
      setData(d);
      setErr(d.ok === false && d.error ? d.error : null);
      retry.consider(d);
    } catch (e) {
      if (mine === seq.current) setErr(suHumanError(e));
    } finally {
      if (mine === seq.current) setBusy(false);
    }
  }, [apiFetch, ticker, retry.consider]);

  useEffect(() => { loadRef.current = load; }, [load]);
  useEffect(() => { setData(null); setErr(null); load(false); }, [load]);

  const rec = data && data.best;
  const alt = data && data.alternative;
  const cond = (data && data.conditioning) || {};
  const iv = (data && data.iv) || {};

  return (
    <div className="card su-card">
      <div className="card-head">
        <div>
          <span className="kicker">Best setup</span>
          <div className="card-title">
            {ticker ? `The strongest premium sale on ${ticker} right now` : "Best setup"}
          </div>
          <div className="card-sub">
            Every layer this app already computes — weekly range, streaks, swing
            maturity, premium, implied volatility, probability, liquidity and gamma
            exposure — combined into one recommendation, with the evidence behind it.
          </div>
        </div>
        <button className="research-run-btn" onClick={() => load(true)} disabled={busy}
                title="Re-read the chain and rebuild the recommendation now.">
          {busy ? "Reading…" : "Refresh"}
        </button>
      </div>

      {data && data.spot ? (
        <div className="st-status">
          <span className="st-status-label">{data.symbol}</span>
          <span className="st-status-sep" title="Last traded price.">
            {suMoney(data.spot)}
          </span>
          {data.as_of ? (
            <span className="st-status-sep" title="When this recommendation was built.">
              built {suTime(data.as_of)}
            </span>
          ) : null}
          {data.cached ? (
            <span className="st-status-sep" title="Served from the short-lived cache. Hit Refresh for a fresh read.">
              cached
            </span>
          ) : null}
          {data.earnings_in_days != null ? (
            <span className="st-status-sep"
                  title="Earnings inside the life of an option change everything the historical rates here were measured on.">
              earnings in {data.earnings_in_days} days
            </span>
          ) : null}
        </div>
      ) : null}

      {busy && !data ? (
        <div className="st-loading" aria-busy="true">
          <div className="skel skel-line" style={{ width: "38%" }} />
          <div className="skel skel-line" style={{ width: "90%" }} />
          <div className="skel skel-line" style={{ width: "76%" }} />
        </div>
      ) : null}

      {err ? (
        <SuRetryNote err={err} retryIn={retry.retryIn}
                     onRetry={() => { retry.cancel(); load(true); }} />
      ) : null}

      {data && data.ok === false && !err ? (
        // "Nothing here today" is an answer this card is supposed to give,
        // and it is a different thing from "something went wrong" or "no
        // data". A deliberate refusal is rendered as one — the reason
        // already names the contract that came closest and why it was
        // turned down. Only a genuine absence gets the quiet empty state.
        data.error ? (
          <div className="research-empty">{data.error}</div>
        ) : (
          <div className="su-refused">
            <b title={SU_TIP.no_trade_today}>No trade on {data.symbol} today.</b>{" "}
            {data.reason || "No recommendation could be built for this symbol."}
          </div>
        )
      ) : null}

      {rec ? <SuRecommendation rec={rec} data={data} /> : null}

      {data && data.ok ? (
        <div className="su-more">
          <button className="su-more-btn" onClick={() => setOpen(o => !o)}
                  aria-expanded={open}
                  title="The full evidence: which bars counted as this state, the measured travel rates, what each layer voted, and the volatility context.">
            {open ? "Hide the evidence" : "Show the evidence"}
          </button>
          {open ? (
            <div className="su-evidence">
              <div className="su-ev-block">
                <span className="kicker" title={SU_TIP.conditioning}>What counted as this state</span>
                <p className="su-note">
                  {cond.note}
                  {data.conditioned_bars ? ` ${data.conditioned_bars} past bars matched.` : ""}
                </p>
              </div>

              <div className="su-ev-block">
                <span className="kicker" title={SU_TIP.measured}>
                  How far this stock actually travels, over {suNum(data.dte, 0)} days
                </span>
                <SuMeasured
                  measured={(data.measured || {})[rec ? rec.side : "call"]}
                  floorPct={(rec && rec.ceiling && rec.ceiling.min_distance_pct) || null} />
              </div>

              <div className="su-ev-block">
                <span className="kicker">What each layer said</span>
                <ul className="su-list">
                  {((data.bias || {}).why || []).map((w, i) => <li key={i}>{w}</li>)}
                  {!((data.bias || {}).why || []).length ? (
                    <li className="muted">No layer reports this stock as stretched
                      in either direction right now.</li>
                  ) : null}
                </ul>
              </div>

              <div className="su-ev-block">
                <span className="kicker">Volatility context</span>
                <div className="su-stats su-stats-sm">
                  <SuStat label="Implied, 30 day"
                          value={iv.iv30 == null ? "—" : suPct(iv.iv30 * 100, 1)}
                          tip={SU_TIP.iv30} />
                  <SuStat label="Expected realized"
                          value={iv.erv30 == null ? "—" : suPct(iv.erv30 * 100, 1)}
                          tip={SU_TIP.erv} />
                  <SuStat label="Premium over realized"
                          value={iv.vrp_points == null ? "—" : suNum(iv.vrp_points, 1)}
                          tip={SU_TIP.vrp}
                          tone={(iv.vrp_points || 0) > 0 ? "up" : "down"} />
                  <SuStat label="Term shape" value={iv.term_shape || "—"}
                          tip="How implied volatility is priced across expirations." />
                </div>
              </div>

              {alt ? (
                <div className="su-ev-block">
                  <span className="kicker" title={SU_TIP.alt}>The other side</span>
                  {alt.ok ? (
                    <p className="su-note">
                      {alt.action} at {suNum(alt.strike, 2)} ({suNum(Math.abs(alt.delta), 2)} delta)
                      for {suMoney(alt.credit)} — {alt.confidence.label.toLowerCase()} confidence.
                      It was not chosen because the layers lean the other way or it scored lower.
                    </p>
                  ) : (
                    // A refused other side is a finding, not an absence. Dropping
                    // it would leave the reader assuming it was simply worse.
                    <p className="su-note">
                      The {alt.side === "call" ? "call" : "put"} side was refused
                      outright, not merely outscored. {alt.reason}
                    </p>
                  )}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

// ══════════════════════════════════════════════════════════════════════════
// THE BOARD — what is worth selling today, across the watchlist
// ══════════════════════════════════════════════════════════════════════════
//
// Endpoint: GET /api/setup_board
//
// This does NOT try to find a better strike. Measurement said the 15-22
// delta band already sits at the ~85% win rate it targets, so there is no
// gap there to harvest. What it does is pick the DAYS AND NAMES where the
// same strike is paying more than that stock's own history says the risk
// is worth — a selection claim, which the data does support.

// What the row IS, in the words a broker's order ticket uses. Before v5.27
// the board showed a strike, a delta and a credit and nothing else, so a
// row read the same whether it was a put spread, a call spread or a
// condor — Jerry: "I don't know if is a Call or a Put?" The side, the
// legs and the dollars now lead the row; the measurements behind the
// ranking follow it.
const SU_KIND_SHORT = {
  put_credit_spread: "Put spread", call_credit_spread: "Call spread",
  iron_condor: "Iron condor", cash_secured_put: "Put", covered_call: "Call",
};
const suKindSide = (kind) =>
  !kind ? "" : kind === "iron_condor" ? "both"
  : kind.indexOf("put") === 0 || kind === "cash_secured_put" ? "put"
  : kind.indexOf("call") === 0 || kind === "covered_call" ? "call" : "";
// Per contract, whole dollars: "$166", "$1,334". What a person sees on the
// order ticket and in the account, not a per-share decimal to multiply.
const suContract = (perShare) => (perShare == null || !isFinite(perShare) ? "—"
  : `$${Math.round(perShare * 100).toLocaleString("en-US")}`);
// "Oct 30 · 36 days". The full-date house rule is for sentences; a column
// someone scans wants the day and how far away it is.
const suExpiry = (s, dte) => {
  if (!s) return "—";
  const d = new Date(String(s).length <= 10 ? `${s}T12:00:00` : s);
  if (Number.isNaN(d.getTime())) return String(s);
  const day = d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  return dte == null || !isFinite(dte) ? day : `${day} · ${Math.round(dte)} days`;
};

function SuTrade({ r }) {
  const side = suKindSide(r.kind);
  const legs = r.legs || [];
  // Old scans carried only the short strike. Say what is known, not more.
  const fallback = r.strike == null || !(side === "put" || side === "call") ? []
    : [{ action: "sell", right: side, strike: r.strike }];
  const shown = legs.length ? legs : fallback;
  // One line per side: a condor reads as its put spread over its call spread.
  const lines = ["put", "call"].map(right => shown.filter(l => l.right === right))
                               .filter(ls => ls.length);
  return (
    <div className="su-trade">
      <span className={`su-kind su-kind-${side || "other"}`}
            title={(r.trade || "") + (r.kind === "iron_condor"
              ? " — a put spread below the price and a call spread above it, sold together."
              : side === "put" ? " — you want the stock to stay ABOVE the strike you sell."
              : side === "call" ? " — you want the stock to stay BELOW the strike you sell." : "")}>
        {SU_KIND_SHORT[r.kind] || r.trade || "Trade"}
      </span>
      {lines.map((ls, li) => (
        <span key={li} className="su-legs">
          {ls.map((l, i) => (
            <span key={i} className={`su-leg su-leg-${l.action}`}>
              {i ? " · " : ""}{l.action === "sell" ? "Sell" : "Buy"} {suNum(l.strike, l.strike % 1 ? 2 : 0)} {l.right}
            </span>
          ))}
          {li === 0 && r.delta != null
            ? <span className="su-bdelta" title={SU_TIP.delta_short}>{suNum(Math.abs(r.delta), 2)}Δ</span>
            : null}
        </span>
      ))}
    </div>
  );
}

// v5.36 — the board's report card, in real dollars: every past pick
// priced with Unusual Whales' daily history for its exact contracts.
function SuReportCard({ apiFetch, nonce }) {
  const [rc, setRc] = useState(null);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const r = await apiFetch("/api/uw/report_card");
        const { d } = await suReadJson(r);
        if (!cancelled && d && d.data) setRc(d.data);
      } catch (_) { /* the board stands on its own without it */ }
    })();
    return () => { cancelled = true; };
  }, [apiFetch, nonce]);
  if (!rc || (!rc.recorded && !rc.error)) return null;
  const money = (v) => `${v >= 0 ? "+" : "−"}$${Math.abs(Math.round(v)).toLocaleString()}`;
  return (
    <div className="su-rc" title={SU_TIP.report_card}>
      <div className="su-rc-head">
        <b>Report card</b>
        {rc.closed ? <span className={`su-rc-big ${rc.total_pnl >= 0 ? "up" : "down"}`}>
          {rc.wins}/{rc.closed} won · {money(rc.total_pnl)}</span> : null}
      </div>
      <p className="su-rc-text">{rc.text}</p>
      {(rc.recent || []).length ? (
        <>
          <button className="su-more-btn" onClick={() => setOpen(o => !o)}>
            {open ? "Hide the picks" : `Show the last ${rc.recent.length} picks`}
          </button>
          {open ? (
            <ul className="su-rc-list">
              {rc.recent.map((p, i) => (
                <li key={i}>
                  <span className={`su-rc-pnl ${p.pnl >= 0 ? "up" : "down"}`}>{money(p.pnl)}</span>
                  <span><b>{p.symbol}</b> {p.trade || ""} · {p.legs.map(l => `${l.action === "sell" ? "Sell" : "Buy"} ${l.strike} ${l.right}`).join(" · ")}</span>
                  <span className="su-rc-when">{p.final ? `expired ${p.expiry}` : `open, priced ${p.on}`}</span>
                </li>
              ))}
            </ul>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

function SuBoardRow({ r, onPick }) {
  const rich = r.richness;
  const tone = rich >= 80 ? "up" : rich >= 50 ? "" : "muted";
  // data-label: on a phone the header row is hidden and each cell names
  // itself, so a row reads as a small block rather than a table to scroll.
  return (
    <tr className="su-brow">
      <td className="su-c-sym">
        <button className="su-blink" onClick={() => onPick && onPick(r.symbol)}
                title={`Load ${r.symbol} in the Best Setup card above`}>
          {r.symbol}
        </button>
      </td>
      <td className="su-c-trade" title={SU_TIP.action}>
        <SuTrade r={r} />
        {/* v5.36 — an FDA date inside the option's life, or squeeze risk
            on a short call: said on the row, in words. */}
        {(r.warnings || []).map(w => (
          <div key={w.kind} className={`su-warn su-warn-${w.level}`} title={w.text}>⚠ {w.short || w.text}</div>
        ))}
      </td>
      <td className="su-c-exp" title={SU_TIP.expiry}>{suExpiry(r.expiration, r.dte)}</td>
      <td className="scan-num su-c-money up" data-label="You collect" title={SU_TIP.collect}>
        {suContract(r.credit)}
      </td>
      <td className="scan-num su-c-money" data-label="Most you can lose" title={SU_TIP.max_loss}>
        {suContract(r.max_loss)}
      </td>
      <td className="scan-num su-c-money" data-label="Return" title={SU_TIP.roc}>{suPct(r.roc_pct, 1)}</td>
      <td className={`scan-num su-c-why ${tone}`} data-label="Richness" title={r.richness_why}>
        {suNum(rich, 0)}
        <span className="su-bbasis" title={SU_TIP.rich_basis}>
          {r.richness_basis === "percentile" ? "pctl" : "ratio"}
        </span>
      </td>
      <td className="scan-num su-c-why" data-label="Over realized" title={SU_TIP.vrp}>
        {r.vrp_points == null ? "—"
          : `${r.vrp_points > 0 ? "+" : "−"}${Math.abs(r.vrp_points).toFixed(1)}`}
        <span className="su-bsub" title={SU_TIP.iv_vs_erv}>
          {suPct(r.iv30 * 100, 0)} vs {suPct(r.erv30 * 100, 0)}
        </span>
      </td>
      {/* v5.34 — Unusual Whales' own implied-vs-realized verdict, the
          second opinion the rows are ordered by. */}
      <td className="su-c-uw" data-label="UW check"
          title={r.uw_check && r.uw_check.text ? r.uw_check.text : SU_TIP.uw_check}>
        {r.uw_check && r.uw_check.state ? (
          <span className={`su-uw su-uw-${r.uw_check.state}`}>
            {r.uw_check.state === "rich" ? "RICH" : r.uw_check.state === "thin" ? "THIN" : "FAIR"}
          </span>
        ) : <span className="su-uw su-uw-none">—</span>}
      </td>
    </tr>
  );
}

function SellBoardCard({ apiFetch, onPickTicker }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(false);
  const [showSkipped, setShowSkipped] = useState(false);
  const seq = useRef(0);
  const loadRef = useRef(null);
  const retry = useThrottleRetry(loadRef, "board");

  const load = React.useCallback(async () => {
    const mine = ++seq.current;
    setBusy(true);
    try {
      const r = await apiFetch("/api/setup_board?limit=12");
      const { d, err: pageErr, retryable } = await suReadJson(r);
      if (mine !== seq.current) return;
      if (d == null) {
        setData(null);
        setErr(pageErr);
        retry.consider({ ok: false, retryable });
        return;
      }
      setData(d);
      setErr(d.ok === false && d.error ? d.error : null);
      retry.consider(d);
    } catch (e) {
      if (mine === seq.current) setErr(suHumanError(e));
    } finally {
      if (mine === seq.current) setBusy(false);
    }
  }, [apiFetch, retry.consider]);

  useEffect(() => { loadRef.current = load; }, [load]);
  useEffect(() => { load(); }, [load]);

  const rows = (data && data.rows) || [];
  const skipped = (data && data.skipped) || [];
  const uni = (data && data.universe) || null;
  // How old is the scan this board is built from? Anything past a calendar
  // day is not "today" in any sense a seller cares about.
  const ageMs = data && data.as_of
    ? Date.now() - new Date(data.as_of).getTime() : null;
  const stale = ageMs != null && isFinite(ageMs) && ageMs > 20 * 3600 * 1000;
  const staleWord = ageMs == null ? ""
    : ageMs > 72 * 3600 * 1000 ? `${Math.floor(ageMs / 86400000)} days old`
    : ageMs > 36 * 3600 * 1000 ? "from a couple of days ago"
    : "from yesterday or earlier";

  return (
    <div className="card su-card su-board">
      <div className="card-head">
        <div>
          <span className="kicker" title={SU_TIP.board}>Worth selling today</span>
          <h3 className="card-title">Where the premium is actually rich</h3>
          <p className="card-sub" title={SU_TIP.board_how}>
            Each row is one trade to place: what to sell, what to buy as
            protection, what you collect and the most you can lose. Dollars
            are per contract. Richest premium first{data && data.uw_checked
              ? ", and where Unusual Whales also calls it RICH, those lead" : ""}.
          </p>
        </div>
        <div className="toolbar">
          <button className="research-run-btn" onClick={load} disabled={busy}>
            {busy ? "Scanning…" : "Refresh"}
          </button>
        </div>
      </div>

      {stale ? (
        // A board titled "worth selling today" built from a scan that last
        // succeeded days ago is worse than an empty one: the prices are
        // wrong and nothing on screen says so. The scan board persists to
        // disk and reloads on restart, so this is exactly what a lapsed
        // broker connection looks like from here.
        <div className="su-refused" title={SU_TIP.stale}>
          <b>This scan is {staleWord}, not today&rsquo;s.</b>{" "}
          It last completed {suDate(data.as_of)} at {suTime(data.as_of)}.
          Prices and premiums below are from then. If the sidebar badge shows
          a Schwab problem, re-authorize under Manage — the scan cannot
          refresh without it.
        </div>
      ) : null}

      {busy && !data ? (
        <div className="st-loading" aria-busy="true">
          <div className="skel skel-line" style={{ width: "40%" }} />
          <div className="skel skel-line" style={{ width: "88%" }} />
        </div>
      ) : null}

      {err ? (
        <SuRetryNote err={err} retryIn={retry.retryIn}
                     onRetry={() => { retry.cancel(); load(); }} />
      ) : null}

      {data && !err && !rows.length ? (
        <div className="su-refused">
          <b>Nothing qualifies today.</b>{" "}
          Every name the scan measured was either paying no more than the
          stock actually realizes, carrying earnings inside the option&rsquo;s
          life, or failing a liquidity or expected-value check. Most days are
          like this; a board that always has something on it is not measuring
          anything.
        </div>
      ) : null}

      {rows.length ? (
        <div className="su-btable-wrap">
          <table className="scan-table su-btable">
            <thead>
              <tr>
                <th>Symbol</th>
                <th title={SU_TIP.action}>Trade</th>
                <th title={SU_TIP.expiry}>Expires</th>
                <th className="scan-num" title={SU_TIP.collect}>You collect</th>
                <th className="scan-num" title={SU_TIP.max_loss}>Most you can lose</th>
                <th className="scan-num" title={SU_TIP.roc}>Return</th>
                <th className="scan-num" title={SU_TIP.richness}>Richness</th>
                <th className="scan-num" title={SU_TIP.vrp}>Over realized</th>
                <th title={SU_TIP.uw_check}>UW check</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(r => (
                <SuBoardRow key={r.symbol} r={r} onPick={onPickTicker} />
              ))}
            </tbody>
          </table>
        </div>
      ) : null}

      {data ? <SuReportCard apiFetch={apiFetch} nonce={data.as_of} /> : null}

      {/* Below the trades, not above them: the rows are what a glance is
          for (v5.27). Why the list is short. "0 qualified" reads the same whether the
          market is quiet or something upstream broke, and those want
          completely different responses. */}
      {data && (data.refused_by || []).length ? (
        <p className="su-uni su-tally" title={SU_TIP.tally}>
          Refused: {(data.refused_by || [])
            .map(r => `${r.n} ${r.label}`).join(" · ")}
        </p>
      ) : null}

      {uni ? (
        <p className="su-uni" title={SU_TIP.universe}>
          {uni.ranked} names ranked · {data.measured || 0} had their option
          chain measured · {rows.length} qualified
          {uni.dropped && uni.dropped["earnings inside the option's life"]
            ? <span title={SU_TIP.board_earn}>
                {" "}· {uni.dropped["earnings inside the option's life"]} skipped
                for earnings inside the option&rsquo;s life
              </span>
            : null}
        </p>
      ) : null}

      {skipped.length ? (
        <div className="su-more">
          <button className="su-more-btn" aria-expanded={showSkipped}
                  title={SU_TIP.board_skip}
                  onClick={() => setShowSkipped(v => !v)}>
            {showSkipped ? "Hide" : "Show"} the {skipped.length} it refused
          </button>
          {showSkipped ? (
            <ul className="su-list su-list-risk su-bskip">
              {skipped.map(s => (
                <li key={s.symbol}>
                  <b>{s.symbol}</b> — {(s.why || []).join(" ")}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

// Chunk registration (house pattern — verify_frontend checks this).
Object.assign(window, { BestSetupCard: React.memo(BestSetupCard),
                        SellBoardCard: React.memo(SellBoardCard) });
