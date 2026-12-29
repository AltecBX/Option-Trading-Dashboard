# Implementation Log — production upgrade

Working baseline: `main` @ 989b51d (classic v3.63 + HANDOFF_AUDIT.md).

## Phase 1 — Verified baseline (before any change)

- **Python tests:** all 9 suites pass (`test_earnings_scan`, `test_strategy_math`,
  `test_reprice`, `test_iv_history`, `test_v115_storage`, `test_v116_push`,
  `test_v117_broker`, `test_failure_modes`, `test_http_smoke`). Two of them
  require pandas/numpy (installed into the work env; production has them via
  yfinance).
- **JS tests:** `test_recommendation` 30/30, `test_journal` 26/26, `test_weather` 24/24.
- **verify_frontend.js:** Layer 1 + Layer 2 PASS.
- **Artifact sync:** rebuild (`build_frontend.js` + `build_next.js`) produced a
  0-file git diff → committed `.js` matches `.jsx` sources.
- **Asset sizes (bytes, uncompressed):** app-cards.js 1,013,587 · styles.css
  430,907 · app.js 423,340 · charts.js 101,049 · strategies.js 69,743 ·
  next-app.js 34,897 · tweaks-panel.js 19,342 · tooltips.js 15,096 · data.js
  13,604 · app-lib.js 11,056 · recommendation.js 9,897 · journal.js 4,184 ·
  weather.js 3,410 · config.js 902. **Total JS+CSS 2,116,117 B (~2.0 MB).**
- **Initial requests from index.html:** 16 `<script>`/stylesheet tags
  (12 local scripts + styles.css + React, ReactDOM, lightweight-charts from unpkg)
  plus Google Fonts.
- **Static cache headers (measured):** `Cache-Control: no-store, no-cache,
  must-revalidate` + `Pragma: no-cache` on every static asset; **no gzip** on
  static files (only JSON endpoints gzip). Repeat visits re-download ~2 MB.
- **Static exposure (measured):** `/options_dashboard.py`, `/storage.py`,
  `/Procfile` all served HTTP 200 — whole CWD is exposed.
- **/api/ticker size:** not measurable in this sandbox (upstream providers
  blocked → HTTP 500 fallback path exercised instead). Endpoint already
  gzips >1 KB bodies and carries ETag; last-good cache serves stale on error.
- **Console/runtime:** verify harness reports single mount, no errors; prior
  Playwright runs this session showed no JS errors on Trade/Treasuries/EarnOps.
- **Production frontend:** classic (`index.html`). Evidence: Procfile boots the
  classic server root; every release v3.47→v3.63 targets classic; `/next`
  frozen at 4.0.5-next with no commits since; deployed domain serves classic.

## Phase 2 — Static asset pipeline + deployment security (v3.64 groundwork)

- **Build (`build_frontend.js` v2.0):** three stages — (1) JSX→readable .js as
  before (verify harness unchanged); (2) esbuild-minify all 11 served scripts +
  styles.css into `dist/*.min.*` with pre-compressed `.gz` siblings; (3) read
  APP_VERSION from app.jsx and stamp every `?v=` in index.html + point local
  tags at dist. **Version bumps are now: edit APP_VERSION, run build.** Node
  toolchain declared in new `package.json` (dev-only; deploy machines never
  run node — dist/ is committed).
- **Sizes:** raw 2,046K → minified 1,305K → **gzip transfer 313K** (app-cards
  985K→630K→167K; app 413K→225K→55K; styles 412K→316K→49K).
- **Server static layer (options_dashboard.py):** replaced the
  SimpleHTTPRequestHandler whole-directory fallthrough with an explicit
  allowlist (`_serve_static`/`_send_file`): HTML no-cache; config.js no-cache;
  `dist/*` + `assets/*` → `public, max-age=31536000, immutable`, served
  pre-gzipped; everything else 404 (all .py/.jsx/.md/json state/Procfile/.git
  denied). `do_HEAD` routed through the same allowlist (the inherited handler
  leaked any file's existence/size). Blanket `end_headers` no-store removed;
  responses without an explicit policy still default to no-store.
- **CORS:** default is now **no ACAO header** (same-origin only). ALLOWED_ORIGIN
  env enables a specific origin. `*` on a public bind is refused at startup.
- **Startup gate (`check_deploy_security`):** non-loopback bind without API_KEY
  exits with a clear error (override: DANGEROUSLY_DISABLE_AUTH=1). Loopback dev
  unaffected.
- **Tests:** new `test_security.py` — 20 tests: allowlist serving, immutable+gzip
  headers, python/state/git/traversal/HEAD denial, auth on/off, CORS default
  and configured, startup gate matrix. All pass. `test_http_smoke` OK,
  verify_frontend PASS.
- **Measured after:** `/dist/app.min.js` → 200, immutable, gzip 56,494 B
  (was 423,340 B no-store); `/` → no-cache; `/options_dashboard.py` → 404
  (was 200).

## Phase 3 — Options-math contract (v3.64)

- **One canonical Black-Scholes (`metrics.py` v2.0):** documented contract
  (T = days/365, sigma decimal, theta $/calendar-day, vega $/vol-point,
  explicit `r` + continuous dividend `q`, exact erf CDF). `option_reprice.py`
  and `backtest.py` now delegate — the audit's 4 divergent copies are 1
  implementation + 1 fixture-matched JS mirror.
- **Live risk-free rate:** `metrics.risk_free_rate()` → (rate, source);
  wired to `treasury.risk_free_3m_cached()` (peek-only — pricing never
  blocks on network). Unavailable → labeled `fallback constant 4.00%
  (live curve unavailable)`, never a silent constant. backtest's default
  rate resolves through it.
- **Expected-move vocabulary:** `/api/expected_move` now returns `method`
  ("atm_straddle" | "one_sigma_iv"), `method_label`, and BOTH measures
  (`straddle_dollars/pct`, `one_sigma_dollars/pct`). ExpectedMoveCard
  displays the method actually used plus a "Straddle vs 1σ" comparison
  row; no more silent substitution.
- **Iron-fly POP fixed (`juice.py`):** `2·Φ(credit/x)−1` now divides by the
  true 1σ (S·σ·√T) instead of the ATM straddle (≈1.25σ) — the old formula
  understated POP ~8–10 pts. Every juice strategy POP carries `pop_basis`
  ("delta" | "one_sigma") and the UI labels each ("POP (delta est.)" /
  "POP (1σ est.)") with P(ITM)-vs-P(touch) tooltips. Juice `iv_rank` now
  carries `iv_rank_src` ("iv_history" | "hv_proxy").
- **One shared rank:** `metrics.rank_and_percentile` replaces three
  divergent copies (storage `_iv_history_compute_rank`, ivrank
  `_vol_metrics`, options_dashboard inline HV rank) + the inline
  hv-percentile in build_expected_move. Payloads carry sample size
  (`volRankN`, `rank_n`, `iv_rank_days`).
- **HV-proxy labeling:** scanner tab/card renamed "HV Rank (IV rank proxy)",
  sidebar pill "HV rank" with n and a proxy-explainer tooltip; true IV rank
  (stored IV30 history) keeps the name "IV rank" and now shows its n.
- **Modeled backtests:** structured `result.modeled` block (assumptions
  incl. BS-on-HV20 premiums, spread/commission model, next-bar fills) +
  prominent MODELED badge on the results header.
- **Beta verified:** Treasuries UI labels Pearson correlation as
  "Correlation vs Δ10y" and the rate-sense "β per +10bp" is a genuine
  regression slope (cov/var, `treasury.py:1230`) with n + t-stat +
  confidence — audit flag #5 was fixed by the v3.60–62 rebuild; verified,
  no change needed.
- **Cross-language fixtures:** `fixtures/options_math.json` (435 cases,
  generated from metrics.py by `fixtures/generate_math_fixtures.py`);
  `test_math_contract.py` (21 tests: fixtures, cross-module identity,
  parity, conventions via finite differences, normalize_iv/rank/1σ edges,
  rate plumbing, juice POP); `test_strategy_fixtures.js` (17 checks: JS
  engine matches the same fixtures, worst |Δprice| 1.3e-4 on a $1025
  underlying, payoff identities, break-even dedupe fix).
- **Tests:** all suites green — 11 Python suites OK (test_failure_modes
  8/9: the 1 failure is `/api/ticker?symbol=AAPL` 500 because Yahoo is
  unreachable from this sandbox — reproduced as a curl TLS reset inside
  yfinance, not a code path), JS 97/97, verify_frontend Layers 1+2 PASS,
  rebuilt dist stamped v3.64.

## Phase 4 — Frontend performance (v3.64)

- **Lazy tab chunks:** Treasuries (1,359 lines), Earnings Ops, Pattern
  Discovery and Backtest Lab split out of app-cards.jsx into
  `tab-*.jsx` → `dist/tab-*.min.js`, loaded by a new `loadChunk`/`LazyTab`
  layer (app-lib.jsx) on first tab activation, cached for the session,
  version-locked to the app bundle's `?v=`, skeleton loading state +
  retry-able failure card, existing CardErrorBoundaries preserved.
  **Measured (Chromium):** initial load fetches 0 chunks; each chunk
  fetched exactly once on first open, no refetch on revisit; no JS
  errors. app-cards.min.js 632K→496K (gz 168K→133K); 38K gz now
  on-demand. Build + verify harness extended to compile/lint/load the
  chunks in their real (post-load) order.
- **Sidebar sliders:** new memoized `SliderTuner` (app.jsx) — weeks /
  target-delta / buffer sliders keep value LOCAL during drag and commit
  on release (+250ms debounce fallback). Dragging no longer re-renders
  the whole App per tick.
- **/api/ticker:** now always fetched at weeks=52; the weeks slider
  slices client-side (rows are newest-first; data.js buildWeekly already
  sliced). **Measured (Chromium):** slider dragged through 4 values →
  0 additional /api/ticker requests (was 1 full ~payload refetch per
  commit). Bonus: all weeks settings share one browser-LRU and one
  server-TTL cache entry per symbol. Existing AbortController stale-
  ticker cancellation + ETag/gzip verified in place.
- **sharedJson v2:** stale-while-revalidate (serve ≤4×TTL-old data
  instantly, refresh in background), refresh skipped while the tab is
  hidden, 300-entry LRU bound. `/api/watchlist_table` confirmed to flow
  through one shared source (6 consumers, network-coalesced).
- **Bounded boards:** shared `useBoundedList` (top-150 + "show more/all"
  + honest shown-count) applied to the three ~600-row scanner boards
  (Analyst, HV Rank, Trend). Watchlist table already had 120-row
  incremental windowing (kept). Range scan already capped (kept).
- **Tests:** JS 97/97, verify Layers 1+2 PASS, security+math 41/41 OK.

## Phase 5 — Duplication removal + fork decision (v3.64)

- **Rails 4 → 1:** LeftRail52W / LeftRailDailyHigh / RightRail52WLow /
  RightRailDailyLow (four ~110-line near-clones) replaced by ONE
  parameterized `ExtremeRail` + a `RAIL_CFG` table. All DOM classes
  unchanged (existing CSS untouched); shared logic (owned-highlight,
  live-quote overlay, viewport measure, seamless scroll) exists once.
- **Honest strategy economics (`economicBounds`):** `pnlBounds` is now
  documented as VISUAL (chart-axis) only; new `OptionStrats.economicBounds`
  derives the true tail behavior — net call+stock slope > 0 → max profit
  unbounded; < 0 → max loss unbounded; downside always finite (scanned to
  S=0, so a CSP shows its real strike−credit worst case).
  **Real bugs fixed:** (1) the P/L card's "Max profit" could show a
  window-edge dollar figure for unlimited-upside strategies (pnlBounds
  over a finite window is never Infinity — the "unlimited" branch was
  dead); (2) the Position-sizing card sized undefined-risk structures to
  the window-edge loss AND multiplied the per-contract loss by 100 again
  (legs carry qty=±100, so pnlAt is already per-contract) — contracts
  were ~100× understated; (3) "/sh" labels on per-contract values → now
  "/ contract" everywhere in the P/L + custom-builder cards.
  12 new fixture tests (long call, CSP, short strangle, covered call,
  iron condor) in test_strategy_fixtures.js (now 27 checks).
- **`/next` fork removed:** next-app.jsx, next-app.js, next.html,
  next.css, build_next.js deleted (production is classic — P1 evidence;
  the server route was already gone in P2 and test_security proves
  non-allowlisted files 404). No references remained.
- **Breakpoint ladder:** 22 scattered media-query values normalized to a
  documented 6-step scale (1100 / 900-mobile-mode / 760 / 620 / 520 /
  380) via EXPANSION-only merges (640/680/700/720→760, 800→900,
  560/600→620, 480→520) + documented specials (1080/1081 pair, wide-
  desktop 1200-1400, ultra-wide min-1601/2080, 950px landscape,
  reduced-motion). **Measured (Chromium):** zero horizontal overflow at
  1200/900/760/750/700/620/520/390px, mobile chrome engages ≤900,
  no JS errors.
- **Tests:** JS 107/107 (30+26+24+27), verify PASS, security+math 41 OK,
  http smoke 50/50.

## Phases 6–9 — Cohesion, mobile, CI, schedules (v3.64)

- **Opportunity ribbon (P6):** one compact line under the context bar —
  the strongest current setup from each ALREADY-CACHED scanner board
  (watchlist flow edge · HV rank · earnings ops · range location). Pure
  reads only: juice/radar deliberately excluded because their GET
  endpoints start background scan workers. Each chip shows the SOURCE
  scanner's own number (no synthetic blend), the tooltip spells out the
  inputs, boards >20 min old are labeled "Nm old", demo earnings data
  never qualifies, and an explicit "no current setups / scanners idle"
  state renders when nothing clears threshold. Chip click → the source
  tab. Verified in Chromium: chips + stale label + thresholds + tab
  navigation, no JS errors; horizontally scrollable on phones.
- **Earnings cross-links (P6):** Market Calendar and the Earnings-vol-
  crush card now link straight to the Earnings Ops scanner ("Earnings
  Ops →"); Earnings Ops rows already open Analyze — the earnings surfaces
  now navigate into each other instead of dead-ending.
- **Mobile (P7):** verified at 390/520/620/700/750/760/900px — zero
  horizontal overflow, fixed bottom bar, drawer nav, ribbon scrolls
  horizontally; initial JS on phones reduced by the P4 lazy chunks
  (4 heavy tabs load only when opened).
- **CI (P8):** `.github/workflows/ci.yml` — py_compile all modules;
  rebuild + `git diff --exit-code` artifact-sync gate (deploys never run
  node, so drift = broken deploy); verify harness; JS tests (incl. the
  cross-language BS fixture match); the full deterministic Python battery
  with `JERRY_NO_NET=1` (skips the single test needing live Yahoo). No
  paid keys anywhere.
- **Maintained schedules (P9):** CPI/FOMC tables moved into
  `treasury.MACRO_SCHEDULE` with explicit `valid_through`/`updated` and a
  `schedule_status()` gate. When expired: `_events()` nulls the dates and
  flags `needs_update` (never recycles stale dates), the Fed card gets
  `schedule_note`, and the UI (events card, overview minis, fed chip)
  shows "Schedule requires update". New `test_schedules.py` (7 tests)
  FAILS when the schedule is expired or within 21 days of expiry — the
  repo nags before the UI ever degrades — plus structure/coverage checks
  and frozen-clock expiry-behavior tests.
- **Tests:** unittest 48 OK (math/security/schedules) · py runners
  123/123 · JS 107/107 · verify PASS.

# Backtest v2 (BACKTEST_UPGRADE.md)

## B1 — Options lifecycle engine

- **`bt_options.py`** — the single leg-based simulator: 9 structures
  (short_put/CC/strangle/IC/credit spreads/iron fly/long legs; wheel and
  rolls as linked chains), strike-by-delta solver, management rules
  (profit-take % of credit, stop ×credit, DTE exit, roll-at-DTE),
  assignment model (American intrinsic floor — found+fixed the European
  deep-ITM negative-extrinsic artifact; deep-ITM early exercise; ex-div
  call assignment; expiry settlement + pin-risk flag; trader exits
  checked before overnight assignment), per-leg spread f(mid, DTE,
  moneyness) + commissions/fees, portfolio simulator with broker-formula
  buying power, one-position-per-symbol continuous entry, and a DAILY
  mark-to-model equity curve (open-position pain included — v1 counted
  only realized P/L).
- **Grammar v2** (backtest.py): structure names, "take profit at 50% of
  credit", "stop at 2x credit", "exit/roll at 21 dte", "wings at 5
  delta", "skip/only earnings week" (real per-symbol earnings dates via
  load_earnings_history — replaces the old "can't test earnings"
  rejection). Span-based number-ownership so "exit at 21 dte" can't
  overwrite the structure's 45 DTE (found+fixed), and "short strangle"
  no longer trips the legacy long-puts conversion.
- **Routing**: structure strategies → `_run_structure_portfolio`
  (liquidity gate, earnings filter with loud-skip when dates missing,
  IV series = HV20×1.1 floored at 8% — degenerate-vol delta-targeting
  guard added after a fixture caught 0-IV selling ITM puts as "30Δ"),
  daily curve swapped into the result, new metrics (assignments, avg
  return on BP), structured modeled-assumptions block.
- **UI**: premium-selling presets first in the examples row; trade table
  renders structure trades (credit, legs tooltip, ×contracts); Avg-ret-
  on-BP and Assignments tiles.
- **Tests**: test_bt_options.py — 28 tests (builders, every management
  path, assignment incl. ex-div, defined-risk bounds, roll/wheel chains,
  BP + max-position gating, mark-to-model curve identity, grammar → end-
  to-end runs on a stubbed client, earnings filter, legacy path intact).
  Full battery green: 69 unittest + runners + JS 107 + smoke 50/50.

## B2 — IV realism + self-building real-quote layer

- **`bt_iv.py`** — layered, LABELED IV model replacing flat HV20×1.1:
  0.6·HV20+0.4·HV60 base × per-symbol IV/HV ratio (CALIBRATED from the
  app's own stored daily IV30 snapshots when ≥20 matched obs — clamped
  0.8–2.0 — else 1.10 "assumed") × VIX-percentile regime scaler
  (0.85–1.20, flat 1.0 + labeled when Yahoo is out) × earnings ramp
  (+35% into known report dates over the final 7 days, crush after),
  floored 8%. Result carries per-symbol calibration provenance.
- **Premium-sensitivity harness** (unique vs every named platform): each
  options run repeats at 0.85×/1.15× IV; result carries the P/L band +
  a verdict ("edge survives the full band" / "edge FLIPS SIGN at the
  pessimistic assumption — that's a premium assumption, not an edge").
- **`chain_store.py`** — EOD chain snapshots: every chain the app fetches
  (juice/ticker/EM — recorder hooked at the schwab_client choke point,
  once per symbol per day, ≤75 DTE, ±30% strikes, 500-day retention,
  atomic). Engine precedence: entry fills use REAL bid/ask when a
  same-day snapshot exists (leg snapped to the real listed strike,
  collision-guarded); trades labeled real_quote/mixed/modeled; result
  reports real-fill %. Accuracy compounds with normal app use.
- **Wiring**: providers injected (iv_history_fn, vix_fn cached 6h,
  earnings_fn); modeled-assumptions block now states the layered model +
  provenance. UI: PREMIUM SENSITIVITY verdict band + real-fill line.
- **Tests**: test_bt_iv (11 — calibration recovery/clamping, VIX
  percentile mapping, ramp shape + crush, floor, warm-up honesty),
  test_chain_store (8 — round-trip, throttle, DTE/strike lookup, wrong-
  day rejection, engine precedence real/model/collision). CI extended.
  Battery: 88 unittest OK + JS 107 + smoke 50/50.

## B3 — Validation suite

- **`bt_validate.py`** (pure, seeded, no network):
  · `monte_carlo` — 10k-path trade-order bootstrap → maxDD/final-equity
    P5/P50/P95 + risk-of-ruin at the tested sizing (deterministic seed).
  · `walk_forward` — rolling IS/OOS folds over an injected runner, WFE +
    per-fold table + verdicts ("consistent" / "weaker" / "does NOT hold
    out of sample — likely curve-fit").
  · `psr`/`deflated_sharpe` — Bailey & López de Prado: observed Sharpe
    vs the expected best-of-N-trials hurdle. Tests PIN the honest
    behavior: a 3.0 Sharpe over 3 years clears a best-of-50 hurdle, the
    SAME Sharpe over 1 year does not (estimator noise).
  · `plateau_score` — parameter-grid 3×3-neighborhood robustness;
    recommends the ROBUST cell, not the lucky peak.
  · `regime_matrix` + `vol_terciles` — trend × VIX-tercile cells with a
    ">70% of the edge in one regime" concentration warning.
  · `sharpe_from_curve` — Sharpe/Sortino/CAGR + skew/kurtosis off the
    daily mark-to-model curve.
- **Routing integration** — every structure run now automatically gets:
  Sharpe/Sortino/CAGR in metrics, Monte Carlo, 4-fold walk-forward
  (re-running the real portfolio per fold, real-quote precedence
  preserved), regime matrix (when VIX data present), benchmarks (SPY
  buy-and-hold same window, T-bill carry at the labeled live/fallback
  rate, vs strategy return), and Deflated Sharpe (n_trials=1 baseline;
  when the opt-in `rules["optimize"]` grid runs — delta × DTE × PT,
  capped 48 combos — DSR uses the true trial count and trial-Sharpe
  variance, plus plateau scoring of the grid).
- **Tests**: test_bt_validate (17) incl. WF consistent-vs-curve-fit,
  seeded-MC determinism + ruin detection, DSR trial penalty, plateau vs
  lone-peak. End-to-end smoke: full payload (MC/WF/DSR/optimizer/
  benchmarks/sensitivity) on the stub client. CI extended.
  Battery: 112 unittest OK + JS 107 + smoke 50/50.

## B4 — Tear sheet, scorecard, trade replay, A/B (tab-backtest chunk)

- **Validation scorecard** — chip row of REAL statistics (no blended
  score): sample size, walk-forward WFE + OOS-positive folds, Monte
  Carlo P95 drawdown + risk-of-ruin, Deflated Sharpe, premium-band
  sign-survival, regime concentration, real-fill share. Tooltips carry
  the full meaning of each number.
- **Tear sheet** — drawdown underlay beneath the equity curve (mark-to-
  model, open pain included), monthly-returns heatmap, per-trade P/L
  histogram with zero-line, MAE/MFE scatter from each trade's daily
  marks (labeled daily-resolution), breakdown tables (by exit reason,
  by symbol, trend×vol regime cells with the concentration warning,
  walk-forward fold table, benchmarks strip, optimizer grid with
  ★robust vs ·peak rows).
- **Trade replay** — click any structure trade → its full lifecycle:
  daily open-P/L path (labeled MODELED marks) with event dots
  (open/profit-take/stop/roll/assigned/expired), legs with real-fill •
  markers, BP, prev/next stepping.
- **A/B comparison** — pin a run's headline metrics, run a variation,
  get a per-metric delta table (direction-aware coloring).
- **Verified in Chromium** against a REAL engine payload (37-trade CSP
  run with full validation fields): 5 scorecard chips, 17 monthly
  cells, 12 histogram bars, 37 MAE/MFE dots, 4 breakdown tables,
  replay open/step, A/B pin — zero JS errors. All inside the lazy
  tab-backtest chunk (no initial-load cost).

## B5 — Research → live trading plan + adherence loop

- **`bt_plans.py`** — plan objects persisted to /data: the tested rules
  as a human ENTRY CHECKLIST (grammar conditions → plain English),
  Monte-Carlo-derived sizing guidance (scale so MC P95 drawdown ≤15% of
  the account), the validation evidence snapshot (WF/DSR/sensitivity
  verdicts, n, win rate, DD), and a PERMANENT not-automation statement.
  Adherence: journal trades carrying `plan_id` are split from off-plan
  trades with per-plan n/win-rate/P&L (and the honest note when
  off-plan beats plan).
- **Endpoints**: GET /api/plans (plans + adherence), POST /api/plans
  (create from a completed result), POST /api/plans/status
  (archive/reactivate). Journal tagging rides the existing
  /api/trade_journal (extra `plan_id` field).
- **UI (tab-backtest chunk)**: "deploy as plan →" on any completed
  result; LIVE TRADING PLANS panel — checklist, evidence chips,
  suggested allocation, LIVE adherence line, log-trade-against-plan
  form, archive/reactivate; the not-automation line rendered on every
  plan card.
- **Verified**: full API round-trip on the real handler (create →
  checklist derived → journal trade tagged → adherence 220.0 computed →
  archive) + Chromium render (checklist, chips, adherence, log form,
  zero JS errors). test_bt_plans (4 tests: checklist derivation, MC
  sizing, persistence round-trip, adherence math). CI extended.
- **Backtest v2 final battery: 116 unittest + smoke 50/50 + JS 107 +
  verify both layers — all green.**

# v3.65 — Credit Risk monitor (the honest no-Bloomberg CDS view)

- **Reality stated up front**: single-name CDS quotes are OTC dealer data
  (S&P Global/Bloomberg/ICE) — no free source exists; nothing is faked.
- **`credit_risk.py`**: Merton structural model — bisection solver for
  (asset value, asset vol) from market cap + rolling HV60 + KMV default
  point (short + ½·long-term debt; 75% of total when split unavailable);
  5Y model spread in bps, distance-to-default, risk-neutral PD; DAILY
  series over the past year; crash-put skew gauge (25Δ risk reversal +
  annualized ~20%-OTM put cost) from live chains; honest interpretations
  incl. the negligible-leverage case (NVDA: model ≈ 0 → watch skew +
  sector indices instead).
- **Endpoint** `/api/credit_risk?symbol=` — Merton series (Schwab bars +
  yfinance balance sheet, hourly cache), live skew, and REAL traded ICE
  BofA IG/BBB/HY OAS via FRED (verified live from the sandbox: HY 284
  bps +10/1m, IG 81, BBB 100 as of 2026-07-28). Every component labels
  itself unavailable rather than estimating.
- **CreditRiskCard** (Analyze tab): big model-spread number + 1y trend
  chart + DD/PD/leverage + LIVE CREDIT FEAR (options) + REAL TRADED
  CREDIT strip with 1-month deltas + permanent model-not-quote note.
  Browser-verified, zero JS errors.
- **Tests**: test_credit_risk (14) — solver roundtrip against the Merton
  call formula, realistic-regime monotonicity (with the extreme-leverage
  vol-compensation effect documented), joint price-drop+vol-spike
  widening, NVDA-style negligible-debt → ~0 bps, KMV default point,
  widening series direction, skew-gauge math. CI extended. APP_VERSION
  3.65. Battery: 83 unittest slice + smoke 50/50 + JS 107 + verify PASS.

# v3.66 — Options Playbook (best/worst performers × premium richness)

- **The ask, encoded literally**: "buy calls and buy puts, or sell calls
  and sell puts — it just depends where the premiums are." One board now
  answers it per name: strong + cheap premium → BUY CALLS · weak + cheap
  → BUY PUTS · strong + rich → SELL PUTS · weak + rich → SELL CALLS
  (defined-risk call credit spread first — naked calls flagged as
  unlimited risk).
- **`trend.py`**: rows now carry realized returns over 1w/1m/3m/6m/~1y
  (`_returns`, strict windows — a short history yields None, never a
  shrunk window relabeled; ~1y uses the full downloaded year when ≥240
  bars). This makes "best/worst performing stocks" a direct sort.
- **`playbook.py`** (new): PURE JOIN of three already-cached boards —
  Trend (direction/strength/returns) × HV-Rank (premium rich vs cheap,
  the documented realized-vol proxy for IV rank) × watchlist table
  (sector, market cap, earnings dates). Never fetches, never starts a
  worker, never fabricates: names missing from either scanner are
  excluded AND counted (`excluded`), enrichment fields stay None when
  absent. Quadrant at HV-rank 50; conviction = 60% trend strength + 40%
  premium edge (|rank−50|×2) — transparent, both inputs shown per row.
  Context flags: earnings ≤9d (event premium/vol crush), vol
  expanding/contracting worded per SIDE (tailwind for buyers vs "early
  for sellers"), overbought/oversold, 52wk high/low.
- **Endpoints**: `/api/playbook` (pure read, ETag incl. scan progress) +
  `/api/playbook/scan` (explicit trigger for BOTH source scans — they
  serialize on HEAVY_SCAN_LOCK).
- **PlaybookCard** — new first sub-tab Discover › Playbook: best/worst
  performer strips over a selectable window (1w/1m/3m/6m/~1y), four
  quadrant boxes with conviction chips, filters (play, min conviction,
  earnings ≤9d hide/only, search), full table with play pills + flag
  chips, row click → Trade tab for the real chain/IV/premiums. Honest
  proxy note pinned on the card. Opportunity ribbon gained a PLAYBOOK
  chip (top conviction ≥70, earnings-soon excluded) — still pure-read.
- **Tests**: test_playbook (12) — the 4-cell quadrant matrix, rank-50
  boundary, conviction bounds/monotonicity, join exclusion counts,
  watchlist enrichment + earnings flag, side-dependent vol-trend
  wording, empty-source guidance, sources passthrough, malformed-row
  skipping, strict return-window math. CI + smoke extended
  (`/api/playbook` → 51/51). APP_VERSION 3.66.
- **Browser-verified** (real Chromium, real bundles, payload generated
  through the real `assemble()`): desktop + 390px — 4 quadrant boxes,
  2 perf strips, 16 rows, 16 play pills, 7 earnings flags, ribbon chip
  "PLAYBOOK UNH SELL CALLS 77", zero JS errors, zero horizontal
  overflow; phone table stacks into cards.
- **Battery: 142 unittest + smoke 51/51 + JS 107 + verify both layers —
  all green.**

# v3.67 — Priced for Perfection (pre-earnings module)

- **The question**: how much future success is already in the price, and
  can the stock fall even on strong results? NOT a company-quality score.
- **`perfection.py`** (pure, versioned MODEL v1.0): 7 weighted components
  (hurdle 25 / valuation 20 / expectations 15 / reactions 15 / momentum
  10 / crowding 10 / conversion 5), bands 0-24/25-49/50-69/70-84/85-100,
  reverse DCF (bisection, roundtrip-tested) for implied revenue CAGR +
  required FCF margin with configurable horizon/discount/terminal/margin,
  winsorized own-history percentiles, documented anchors where no
  distribution exists, missing components renormalize (contributions
  reconcile exactly; sub-40%-coverage components excluded, not shown
  thin), confidence High/Medium/Low/Insufficient from weighted coverage −
  freshness penalties (<50% → NO composite shown), whisper pathway with
  source-confidence weighting (full/half/excluded) — no legitimate free
  whisper source exists so the slot ships EMPTY and a separately-labeled
  MARKET-IMPLIED HURDLE (reverse-valuation derivation) is shown instead,
  "Consensus is not the hurdle" warning (≥3 conditions), 6-scenario
  matrix from the stock's own event analogs (ranges only with ≥4 samples,
  median±1.5·MAD), explanation layer (top-3 up / top-2 down from real
  signals), Good-News Saturation from stored beat/fade data, deep
  sanitize pass (json allow_nan=False contract).
- **`perfection_data.py`**: adapters over EXISTING providers only —
  yfinance (info, quarterly/annual statements with aligned-TTM windows
  that skip the provider's partial newest column, earnings_dates with
  report-clock AMC/BMO detection, eps_trend/eps_revisions/estimates,
  get_shares_full, recommendations/upgrades) + Schwab (live quote, chain:
  earnings-expiry straddle implied move, 25Δ skew, OI walls, 5%-OTM put
  cost) + stored IV history (percentile) + watchlist board (sector
  peers). Per-group TTL caches; every fetch guarded → data_issues, never
  fabricated. Trailing EV/S & P/E percentile series rebuilt from daily
  price × actual share count ÷ quarterly filings (labeled approximation).
  Point-in-time: append-only pre-earnings snapshots
  (data/perfection/SYM.jsonl, one/day); per-event vs-implied comparisons
  ONLY from own stored snapshots (accumulate forward, never backfilled).
  Reactions use session-correct cutoffs (BMO=same day, AMC=next trading
  day) on split-safe auto-adjusted closes, relative to SPY + sector ETF.
- **`/api/perfection?symbol=&horizon=&discount=&terminal=&margin_target=`**
  (assumptions clamped server-side). JERRY_NO_NET guard.
- **PerfectionCard** (Analyze tab, above Credit Risk): score badge +
  classification + confidence + coverage + Unprotected-Long-Risk label +
  countdown + AMC/BMO + as-of + snapshot dot; one-sentence summary; "Why
  this score?" expander (top factors + formula + reconciliation ✓);
  warning/saturation banners; 7 expandable component rows (score bar,
  effective vs base weight, contribution) with full detail grids,
  signals, sources+timestamps; execution-hurdle detail has the
  assumptions editor (re-solve server-side) + sensitivity + What-Must-Go-
  Right checklist; whisper box states "No reliable whisper estimate
  available" + market-implied hurdle; reaction detail shows the 10-event
  table with fade/miss highlighting; options & expected-move panel
  (explicitly OUTSIDE the score); scenario matrix; limitations expander;
  disclaimer. Mobile: single-column KV grids, compact component rows.
- **Tests**: test_perfection (34) — composite/reconciliation/renorm,
  confidence bands incl. Insufficient→no score, freshness penalties,
  reverse-DCF roundtrips + monotonicity + guards, percentiles/winsorize,
  whisper full/half/excluded + multi-source + never-fabricated, reaction
  classification/saturation/<8 events/scenario analogs+range gating,
  warning conditions, NaN/inf/zero-div hygiene (allow_nan=False), BMO/AMC
  reaction-day rule, snapshot future-leak protection, options panel
  outside the score. CI + smoke extended (52/52).
- **Live validation (sandbox, real data)**: `validate_perfection.py AMD
  SNDK` — AMD 53.9 Elevated (High conf, 100% coverage; EV/S 71st pctile,
  +132%/90d expansion, revisions +6.2%/30d, 5 of 9 beats faded →
  saturation; price implies 57.2%/yr vs consensus 58.8% blend — hurdle
  moderate); SNDK 37.6 Moderate (High conf; price implies LESS than the
  memory-boom consensus). Values are data-determined, nothing hardcoded;
  structural checks (reconciliation, weight sums, no-fabricated-whisper,
  sources present) all pass. Bugs found & fixed by live validation: tz
  clash in share-history alignment, single-year consensus growth →
  FY0/FY1 geometric blend, provider's partial newest quarterly column →
  aligned TTM windows, FCF row fallback for spin-offs.
- **Browser-verified** (real Chromium, real bundles, real AMD payload):
  desktop + 390px — header/meta complete, why-box, saturation banner, 7
  components, assumptions editor, whisper honesty box + market-implied
  hurdle, 10-event reaction table (5 fades highlighted), options panel,
  6-row scenario matrix, zero JS errors, zero horizontal overflow.
- **Battery: 176 unittest + 8 runner suites + smoke 52/52 + JS 107 +
  verify both layers — all green.** APP_VERSION 3.67.

# v3.68 — Whisper/expectation source adapters (Priced for Perfection)

- **Extends** the v3.67 whisper slot with real source adapters. The model,
  scoring and UI were NOT rebuilt — the confidence-weighted whisper input
  the model already accepted is now fed by live providers.
- **`whisper_sources.py`** (new): adapters + aggregation.
  - **Earnings Whispers** — the public, unauthenticated JSON its own pages
    call, discovered by reading the site's `cal.js`/`stocks.js` bundles:
    `/api/getstocksdata/{SYM}` (pre-event whisper, consensus EPS,
    consensus revenue, next earnings date, release-time slot→BMO/DMT/AMC,
    confirm flag) and `/api/epsdetails/{SYM}` (last reported event: actual
    vs estimate vs the whisper that stood, high/low estimate range) — the
    latter is POST-EVENT history only, never offered as an upcoming
    whisper. 6h cache, ≥2s/domain rate limit, 2 retries with backoff on
    timeouts/5xx only (4xx never retries), strict ticker/shape validation,
    whisper-vs-provider-consensus sanity check (garbage discarded WITH a
    visible validation note), HTML-instead-of-JSON → `layout_changed`.
  - **WhisperNumber** — TLS does not verify from this deploy and the data
    sits behind registration. We do NOT disable verification and do NOT
    automate a logged-in session (credentialed scraping of subscription
    data). Adapter attempts a plain public read, reports
    `unreachable`/`no_public_data`; quick link + manual entry is the path.
  - **Seeking Alpha** — public endpoints answer with a PerimeterX
    challenge (403). No bot-detection evasion is attempted; reports
    `blocked`. Its consensus/calendar content is already covered by the
    app's yfinance estimates. A `consensus_only` parse path exists and is
    tested should access ever become legitimate.
- **Aggregation**: every value labeled by KIND — `provider_whisper` /
  `community_estimate` / `consensus_only` / `user_supplied`. Multiple
  sources → median + range + count (never a silent pick). Confidence
  ladder: fresh provider whisper → high; stale provider or user entry
  WITH a source URL → medium; unattributed user entry → low; dispersion
  >10% caps at medium, >20% → low. Conflict handling: when a provider's
  consensus diverges >15% from the app's published consensus, the
  divergence is surfaced AND the headline gap switches to same-provider
  pairs so numbers are never mixed across vintages (`gap_basis` shipped).
- **Point-in-time**: snapshots appended once per source per UTC day to
  `data/whisper/snaps/{SYM}.jsonl`; `whisper_for_event` only accepts
  snapshots dated STRICTLY BEFORE the event and collected FOR it — a
  post-earnings revision can never become "what was expected". Manual
  entries bind to the upcoming event at entry time and are excluded from
  events that already happened.
- **Endpoints**: `GET /api/whisper?symbol=` (per-source values, statuses,
  quick links, manual entries, conflicts) and `POST /api/whisper/manual`
  (source attribution + at least one value required). Both JERRY_NO_NET-safe.
- **UI**: `PfWhisperSources` inside the expectations component —
  per-source table (kind badge, whisper/consensus EPS, consensus revenue,
  earnings date+session+confirmed, as-of, clickable source URL), live
  per-provider status chips with plain-English tooltips, conflict banner
  with the gap basis, quick-open links for all three, and the
  source-attributed manual entry form (posts + refetches with a
  cache-busted key).
- **BUG FOUND BY LIVE DATA & FIXED**: composite bands are declared with
  INTEGER bounds (0-24, 25-49, 50-69, …) but scores are fractional — CSCO
  scored 69.4 and fell between "50-69" and "70-84", displaying as **Low**
  when it was Elevated. `_band_of` now treats each band as [lo, hi+1);
  regression tests sweep all 1001 tenths for both the composite and ULR
  ladders and assert label monotonicity.
- **Tests**: `test_whisper_sources` (29) on SAVED FIXTURES captured from
  the real provider (`fixtures/ew_*.json`) — whisper present, whisper
  absent but consensus present, session mapping, 204/HTML/wrong-ticker
  layout changes, sanity-check rejection, 5xx retry vs 4xx no-retry,
  cache hit, last-event history, SA blocked + consensus-only path, WN
  unreachable/no-public-data/public-parse, manual roundtrip + validation +
  event binding, post-event exclusion, snapshot leakage guard, once-per-
  day snapshots, collect() confidence ladder, conflict basis switch,
  dispersion capping, no-net guard, JSON safety, and an end-to-end model
  integration asserting the collected whisper gets full weight and fires
  the warning. CI + smoke extended (54/54).
- **Live verification**: CSCO (reports in 4d) — Earnings Whispers $1.20 vs
  consensus $1.17 = **+2.7% gap, high confidence**, "Consensus is NOT the
  hurdle" FIRED citing it; AMD (87d out) — no whisper published yet, panel
  says so honestly while still collecting consensus + calendar. Browser-
  verified desktop + 390px: source table, kind badges, three status chips,
  three quick links, working manual form, zero JS errors, zero overflow.
- **Battery: 207 unittest + 8 runner suites + smoke 54/54 + JS 107 +
  verify both layers — all green.** APP_VERSION 3.68.

# v3.69 — Priced for Perfection: larger, more readable type

- **Why**: the card was hard to read on the dark theme — most of its type
  sat at 9-12.5px, well below the app's body size.
- **Every one of the 56 `font-size` declarations** in the card's CSS
  (v3.67 model card + v3.68 whisper panel) raised by exactly 2px. Score
  badge 30→32, summary 13.5→15.5, component rows 12.5→14.5, KV grids
  12→14, whisper/source table 11.5→13.5, kind badges 8.5→10.5, status
  chips 10→12, scenario table 12→14, sources/disclaimer 10.5→12.5, mobile
  score 24→26.
- **Layout adjusted to fit the larger type** (no clipping): component-row
  fixed columns widened at all three breakpoints (42/56/52/20 → 50/64/62/24
  desktop, and proportionally on tablet/phone), assumption inputs 58→66px,
  KV grid min column 230→260px.
- **Card header**: `.kicker` 13px, `.card-title` 20px (18px on phones).
  These required `!important` ONLY to clear the app-wide mobile clamps
  (`.kicker`/`.card-title` at 10px/16px !important) — scoped to `.pf-card`
  so no other card in the app changed. Documented inline.
- **Verified in DARK theme** (the reported context), desktop 1700px and
  phone 390px: every computed size confirmed at its new value, no element
  spills the card, no page-level horizontal overflow, zero JS errors.
- **Pre-existing issue observed, NOT introduced and NOT fixed here**: at
  ~1500px viewport widths the profit-calculator drawer (`.pcalc-panel`,
  outside this card) sits off-canvas and creates page horizontal overflow —
  measured 460px on the v3.68 build vs 443px on this one, so this change
  slightly reduced it. Flagged for a separate fix.
- Battery: 207 unittest + smoke 54/54 + JS 107 + verify both layers — all
  green. APP_VERSION 3.69.

# v3.70 — column tooltips, Earnings Calendar load feedback, Simply Wall St link

## 1. Column tooltips (Priced for Perfection)
- Every column header in the card's three tables now explains itself:
  events table (Date, Session, EPS est→act, Surprise, **1d, 5d, vs SPY**),
  expectation-sources table (Source, Type, Whisper EPS, Consensus EPS,
  Consensus rev, Earnings, As of), scenario matrix (Scenario, Bar cleared,
  Risk, Compression, Historical analog). Each says what the number IS and
  how to read it (e.g. 1d = last close BEFORE the announcement → close of
  the first session that could trade on it; vs SPY = that move minus the
  index's same-day move).
- **App-wide sweep NOT done and deliberately not faked**: 189 bare `<th>`
  remain across app.jsx (37), app-cards.jsx (48), tab-treasuries (90),
  tab-backtest (12), tab-earnops (2) — 107 distinct labels. A shared
  label→text glossary was considered and REJECTED: identical labels mean
  different things per table ("1D" is a stock reaction here, a yield change
  in bps in Treasuries), so a global map would ship confidently wrong
  tooltips. Correct coverage needs per-table context; flagged for a
  dedicated pass, tab by tab.

## 2. Earnings Calendar populate time
- **Real bug fixed**: `_bulk_earnings_map` docstring claimed "cached 15
  min" but NO `@_ttl_memoize` decorator was ever applied — every cache miss
  re-paginated the whole upstream feed (up to 40 sequential requests, 100
  names each). Now `@_ttl_memoize(30 * 60)`; scheduled earnings dates
  barely move intraday, and the caller keeps its own 10-min cache for the
  fresher enrichment layer.
- **Honest first-load UI**: while the first fetch is in flight the card
  showed empty rails reading "No watchlist names report today." / "No
  earnings this week." and a grid of "—" — i.e. it looked broken. Now a
  spinner banner explains what is being fetched, the rails say "Loading…",
  and the day columns show shimmer skeletons. A manual ↻ refresh keeps the
  existing rows on screen instead of blanking back to skeletons
  (`firstLoad = loadingE && !earn`). Reduced-motion safe.

## 3. Simply Wall St in the Sites row
- **`site_links.py`** (new) builds the deep link. Their URLs are
  `/stocks/{country}/{sector}/{exchange}-{ticker}/{name}` and only the
  `{exchange}-{ticker}` segment is derivable from a ticker, so: country +
  exchange from an EXCHANGE_MAP over the yfinance exchange code; sector
  from SWS_SECTOR keyed on **industry first** (NVDA's segment is
  "semiconductors" = its industry, while SNDK's is "tech" = closer to its
  sector), then sector, then "tech"; company slug from the name with legal
  suffixes and dangling connectors stripped ("JPMorgan Chase & Co." →
  jpmorgan-chase, "Nestlé S.A." → nestle via dotted-initialism collapsing).
- `GET /api/site_link?site=simplywallst&symbol=` — resolves from the 12h
  cached profile. When the exchange or company name is missing it returns
  NO url plus the reason, rather than guessing a company slug.
- UI: a "Simply Wall St ↗" entry on the Sites row (desktop) and in the
  mobile sections sheet, following the global ticker. **External, not
  embedded** — simplywall.st refuses third-party framing and non-browser
  traffic, so an iframe panel would render a blank box; the tooltip says so.
- **Limitation stated in-module**: simplywall.st blocks this deployment
  entirely (403 to requests, connection reset even from real Chromium), so
  the slug scheme could not be verified end-to-end — only reproduced from
  the two known-good URLs. `verified: false` ships in the payload.
- **Live validation**: driving the resolver with REAL yfinance profiles
  reproduces both reference URLs EXACTLY (NVDA → /us/semiconductors/
  nasdaq-nvda/nvidia, SNDK → /us/tech/nasdaq-sndk/sandisk).
- Tests: `test_site_links` (19) pins both reference URLs as exact matches,
  plus slugify/sector/exchange/missing-data/URL-shape cases.

- Battery: 226 unittest + smoke 55/55 + JS 107 + verify both layers — all
  green. Browser-verified in dark theme. APP_VERSION 3.70.

# v3.71 — app-wide column tooltip sweep

- Completes the sweep deferred in v3.70. **169 column tooltips added**
  across every remaining table in the app, written per table rather than
  from a shared glossary (the v3.70 note stands: "1D" means a stock
  reaction in one table and a basis-point yield change in another, so a
  global label→text map would have shipped confidently wrong text).
- Coverage by file: app.jsx 34/37 titled, app-cards.jsx 109/121,
  tab-treasuries.jsx 85/90, tab-backtest.jsx 12/12, tab-earnops.jsx 4/4.
- Tables covered: earnings implied-vs-realized ladder; weekly cycle
  backtest; the full option chain (bid/ask/IV/delta/theta/vol/OI on both
  sides, plus the CALLS/STRIKE/PUTS group headers and the leg +/− buttons);
  swing projected targets; most-similar past moves; swing history up and
  down legs; Options Playbook; weekly range-location scan; breadth stock
  lists; Treasury yield curve, curve spreads, inflation expectations, CPI
  release reactions (all 13 columns incl. each ETF proxy), Treasury ETFs,
  auctions (bid-to-cover, indirect/direct/dealer takedown, read), Fed
  implied path, COT positioning, rate-sensitivity scan, and all five
  overview strips; backtest regime + trade blotter; earnings-ops board.
- **20 headers deliberately left untitled and verified as intentional**:
  12 empty spacer cells (nothing to explain), 5 already covered by the
  existing `<Term>` glossary component (adding `title` too would fire two
  tooltips at once), and 3 dynamic headers that already build their own
  title. Two of those dynamic ones were UPGRADED from placeholder text —
  the breadth list's `title="Sort"` now describes each column, and the
  earnings-ops Ticker/Price/MCap headers gained real descriptions instead
  of the "Sort by X" fallback.
- Applied by a verifying script (scratchpad `apply_tips.py`): every
  insertion is matched to its expected header label first and the run
  aborts on any mismatch, so no tooltip can land on the wrong column.
- Verified: build + both verify layers pass; rendered audit shows Earnings
  Ops 16/16 and Trade 19/22 titled (the 3 being the option chain's empty
  spacers); tooltip strings confirmed present in the minified
  dist/app.min.js, dist/tab-treasuries.min.js and dist/tab-backtest.min.js.
  The Treasuries tab could not be rendered in this sandbox (its data
  endpoints use yfinance's curl_cffi TLS path, which this environment
  blocks) — its coverage is confirmed by static analysis plus the
  artifact check.
- Battery: 226 unittest + 8 runner suites + smoke 55/55 + JS 107 + verify
  both layers — all green. APP_VERSION 3.71.

# v3.72 — fix: Simply Wall St link permanently greyed out

- **Root cause**: the resolver depended on yfinance `.info`, which calls
  Yahoo's `quoteSummary` endpoint. That endpoint now answers **401
  "Invalid Crumb"** without a session crumb, so `.info` returned nothing,
  the company name and listing exchange were both missing, and the
  endpoint correctly refused to guess a URL — leaving the chip disabled
  forever. Reproduced exactly against the real server:
  `{"url": null, "reason": "missing listing exchange and company name"}`.
- **Fix — layered light sources**, `_symbol_listing()` (12h cached):
  1. Yahoo **chart** `meta` → company + fullExchangeName (cheap, reliable)
  2. Yahoo **search** → sector + industry + company + exchange — the only
     light endpoint that carries sector/industry; verified 200 while
     quoteSummary 401s
  3. `.info` last, to fill any remaining gap
  4. the watchlist board row (no network) for sector/industry
- **`site_links.merge_profile()`** (new, pure + tested) combines those
  sources FIELD BY FIELD, taking the first non-empty value for each, so a
  single dead upstream can never blank the whole link. It records which
  source supplied each field and ships that as `derived.field_sources`.
- **UI: never a dead chip.** The disabled state is gone; when a lookup
  comes back empty the chip stays clickable, shows a ⟳ mark, and CLICKING
  RETRIES the resolution (cache-busted) and opens the page on success.
  Tooltip states the reason and says "click to retry".
- **Verified live**: NVDA → /us/semiconductors/nasdaq-nvda/nvidia (exact
  reference match restored), SNDK → /us/tech/nasdaq-sndk/sandisk (exact),
  plus JPM → banks, XOM → energy, AMD → semiconductors, CSCO → tech.
  Rendered check: chip at full opacity, correct href, ↗ mark, no
  "unresolved" class, zero JS errors.
- Tests: +4 in test_site_links (23 total) covering field-level fallback,
  the exact regression (an all-None source must not win any field), URL
  build from merged sources, and junk/None source handling. Also moved the
  `__main__` guard to the end of the file so a direct
  `python3 test_site_links.py` run executes every class.
- Battery: 230 unittest + smoke 55/55 + JS 107 + verify both layers — all
  green. APP_VERSION 3.72.

# v3.73 — Simply Wall St as a real in-app Sites panel (no more new tab)

## Investigation first — two independent blockers, both measured
- Direct iframe: simplywall.st app pages send `X-Frame-Options: SAMEORIGIN`
  (the homepage does not; `/stocks` and `/markets/us` do).
- Server-side reverse proxy: every `/stocks/*` path answers **403 with a
  Cloudflare managed JS challenge** ("Just a moment…", `__cf_chl`,
  `challenges.cloudflare.com`) — 5/5 consecutive attempts, with full browser
  headers, a warmed session carrying `__cf_bm`, and across every variant
  tried: `/health`, `/past`, `/amp-v2`, bare `{exchange}-{ticker}`,
  `/quote/…`, `/stock-quotes/…`, category pages, `api.simplywall.st`, and
  the sitemap targets. `robots.txt` also disallows `/api/*`. So no
  server-side retrieval, HTML rewriting or asset proxying can work without
  auto-solving the challenge — bot-detection circumvention, not built.

## The solution the architecture already had
The app ships a **Site Helper extension** whose `declarativeNetRequest`
rules strip `x-frame-options`/`content-security-policy` on SUB-FRAME
responses — that is how TradingView and Unusual Whales already embed.
Applied to simplywall.st this solves both blockers at once: the header
rule removes the frame block, and the Cloudflare challenge is irrelevant
because the frame is fetched by the USER'S OWN BROWSER with their normal
cookies, exactly as a normal tab.

- **`finviz-helper` → v2.8**: rules.json rule 4 (simplywall.st sub-frames),
  host_permissions, `sws-sync.js` content script, third-party-cookie
  exception so the site session + Cloudflare clearance cookie survive in
  the frame, and simplywall.st added to the watched-cookie list.
  Deliberately NOT added to REWRITE_DOMAINS (the SameSite rewrite is the
  path that once broke TradingView logins). README + zip rebuilt.
- **`sws-sync.js`**: reads the ticker from
  `/stocks/{country}/{sector}/{exchange}-{ticker}/{name}` and posts
  `jth-sws-ticker` up to the dashboard — the same two-way sync contract as
  uw-sync.js. Regex verified against 8 real URL shapes.
- **`SWSTPanel`**: same card, toolbar, sizing, Follow toggle, ↺/Reload,
  quick links and hint line as the UW panel. `swst` joins the `EXT` map so
  it renders in the Sites row and the mobile sheet next to the other three.
- **External link REMOVED**: `SwsLink`/`SwsSheetLink` deleted; zero
  `target="_blank"` links to simplywall.st remain (asserted in the browser).

## Robustness fixes found by testing
- **Stale-frame guard**: a failed re-resolve used to leave the PREVIOUS
  company on screen while the header showed a different ticker. The panel
  now tracks `srcSym`, dims the frame (`.sws-stale`), says "Showing X —
  still switching to Y", and surfaces resolve errors even when an old frame
  exists. One automatic retry on transient failure.
- **Resolver latency**: the endpoint no longer calls the slow, rate-limited
  `.info` when the light Yahoo endpoints already supplied company +
  exchange + sector. Resolution went from timing out to ~1s cold and ~1ms
  cached (12h server cache).
- **ETFs handled**: SPY is detected as an ETF and returns no deep link with
  a clear reason (Simply Wall St's `/stocks/` space is listed companies),
  and the panel offers Retry / Browse stocks instead.

## Verification
- Resolver, all 10 requested tickers: NVDA, SNDK, AAPL, TSLA, AMD, MSFT,
  META, AMZN, PLTR all resolve to their correct company page; SPY returns
  the ETF notice.
- Browser, desktop 1700px AND mobile 390px: **9/10 correct on both**
  (SPY = the ETF notice, by design), clicking through all ten tickers in
  sequence; zero `target="_blank"` simplywall links; zero JS errors.
- A first pass showed the frame lagging; instrumenting proved the
  `/api/site_link` requests were issued but got no response — head-of-line
  blocking on the browser's 6-connection pool, saturated by this sandbox's
  crippled yfinance endpoints (curl on the same server answered in 1ms).
  With the other endpoints stubbed the panel tracked every ticker
  correctly, confirming the panel logic — and the stale-guard above means
  even a slow resolve can never show the wrong company as if it were right.
- Battery: 230 unittest + smoke 55/55 + JS 107 + verify both layers.
  APP_VERSION 3.73.

## What the user must do once
Install/refresh the Site Helper (v2.8) — the same one-time step Finviz,
TradingView and Unusual Whales already require. Without it the frame is
blocked by simplywall.st's X-Frame-Options, exactly as it would be for the
other three.

## v3.73a — helper download link on the Simply Wall St panel
The panel told users it needed Site Helper v2.8 but offered no way to get
it (Finviz/TV/UW panels all carry the link). Added a gate on the panel:
when the stamped helper version is < 2.8 it explains why the frame is
blocked, shows the detected version, and links `/finviz-helper.zip`
(served by the dashboard, 200 / 17,645 bytes / application/zip) with the
unzip-and-reload instruction. It clears itself the moment the extension
announces v2.8 — no page reload.

First attempt called `FINVIZ.helperVersion()`, which does not exist
(`helperVersion` lives on TVIEW) — the CardErrorBoundary caught it and the
tab rendered "FINVIZ.helperVersion is not a function". Rather than couple
Simply Wall St to TradingView's config, SWST got its own `helperVersion()`.
Verified desktop 1500px + mobile 390px: no crash, link present and
downloadable, notice clears on v2.8, zero JS errors. Also corrected the
stale "Site Helper v2.7" chip tooltip to v2.8.

## v3.73b — the helper download was unreachable for anyone already set up
Reported: "I don't see Download helper anywhere on this app." Not a deploy
lag — a real pre-existing gap. Every link to /finviz-helper.zip was gated:
- the Finviz setup card renders ONLY in the `else` branch of `if (helper)`,
  i.e. only when no helper is detected at all;
- the TradingView block is inside its helper-missing/outdated branch;
- the per-panel "update helper" chips fire only below 2.1 / 1.4 / 2.3.
So a user already running v2.7 passed every gate and saw NO download link
anywhere in the UI — there was no way to obtain a newer helper from the app.

Added `HelperDownloadChip`: always present in the Sites row (and the mobile
tab sheet), never version-gated. Shows the installed version, turns warning-
coloured with "→ 2.8" when behind, and carries the unzip + ↻-reload
instructions in its tooltip. Verified desktop 1500px and mobile 390px at
three states — no helper ("⤓ Helper — → 2.8", stale), v2.7 ("⤓ Helper v2.7
→ 2.8", stale) and v2.8 ("⤓ Helper v2.8", not stale) — exactly one visible
chip per viewport, zero JS errors.

(A first test run reported the version always as "—" and a JS error; that
was the harness setting `document.documentElement.dataset` in an init script
before the document element existed, not the app.)

## v3.73c — AMZN 404: stop guessing, start learning
Reported: AMZN showed Simply Wall St's "Something went wrong / page was not
found". The embed itself was fine — the derived URL was wrong.

Only the `{exchange}-{ticker}` segment of a Simply Wall St URL is derivable
from a symbol. The country, sector and company-name segments are THEIR
slugs, and `simplywallst_url()` has always returned `verified: False`
because their pages cannot be fetched server-side to check a guess
(Cloudflare). AMZN is where the guess broke.

Two changes:
1. `slugify()` now collapses a dot INSIDE a word instead of treating it as a
   separator: "Amazon.com, Inc." → `amazoncom` (was `amazon-com`). Also
   fixes Booking.com, Salesforce.com. Still a derivation, not a verification.
2. The real fix — the panel LEARNS. `sws-sync.js` (helper v2.9) now reports
   `location.pathname` alongside the symbol, so whatever page you actually
   land on becomes the remembered address for that ticker
   (`jerry_sws_paths_v1` in localStorage, bounded to 400 entries, company
   root only — tab suffixes like /health are stripped). A learned path beats
   the derived one and needs no server call at all. This is the only channel
   that can see the truth: the frame runs in the user's browser, which
   Cloudflare lets through.
   - "Find {TICKER}" chip opens Simply Wall St's browse page so a wrong guess
     is one click from recovery — and the frame then teaches the app.
   - "✓ learned" chip shows when a path was learned, with the stored path in
     its tooltip; clicking forgets it and reverts to the derived link.

Verified: frame reports real path → stored + "✓ learned" appears; on reload
the learned path is used with ZERO /api/site_link calls; clicking "✓ learned"
clears the store and falls back to the derived URL. Zero JS errors.
23 site-link tests + 64 unittest + 27 JS + both verify layers.

NOTE: I cannot confirm AMZN's true slug from here — Cloudflare blocks every
server-side fetch of their stock pages. `amazoncom` is a better derivation,
not a verified fact. The learning mechanism is what makes it not matter.

## v3.73d / helper v3.0 — the framed Simply Wall St login didn't stick
Reported: AMZN now resolves correctly, but signing in with Google inside the
frame works and then the page asks to log in again on scroll.

Cause, and it was my omission. The helper has THREE cookie mechanisms and I
only gave Simply Wall St the first:
  1. third-party cookie exception (contentSettings)  — SWS had it
  2. SameSite=None rewrite                            — SWS did NOT
  3. cookie-header fallback for browsers that strip
     frame cookies entirely (Comet/Brave)             — SWS did NOT
Their session cookie is SameSite-restricted, so the browser refused to send
it from inside the frame: the login succeeded, and every subsequent request
arrived anonymous. I had left SWS out of (2) out of caution after the
TradingView incident, but TV is the special case (surgical allow-list); the
blanket rewrite is exactly what makes finviz and unusualwhales logins work.

helper v3.0: simplywall.st joins REWRITE_DOMAINS, gets cookie rule id 9004,
and is added to the webRequest watch + reload channel. Its Cloudflare cookies
are explicitly NOT rewritten — SKIP_COOKIE already excludes cf_clearance /
__cf* / _cfuvid, which are what let the page load at all.

VERSION TRAP: helper versions are compared with parseFloat, so "2.10" reads
as 2.1 — BELOW 2.9. 2.9 is therefore followed by 3.0, not 2.10.

New permanent test `test_helper_cookies.js` (wired into npm test) runs the
REAL background.js in a vm against a stub extension API and asserts both
directions for every embedded site: session cookies ARE rewritten, anti-abuse
and Cloudflare cookies are NOT, partitioned and already-cross-site copies are
skipped, TradingView keeps its allow-list and stays out of REWRITE_DOMAINS,
every site has both mechanisms, and rule ids are unique. 25 assertions.

HONEST LIMIT: I cannot verify the end-to-end Google login myself — it needs a
Simply Wall St account in a real browser with the extension loaded, and
Cloudflare blocks server-side access. The cookie rules are unit-tested; the
login flow needs your confirmation.

## v3.74 — the real reason none of v3.73a/b/c/d ever reached the browser
Reported three times: "I don't see the Helper chip." It was merged, CI-green
and deployed each time. The cause was cache busting, not deployment.

`build_frontend.js` stamped every asset URL with APP_VERSION:
`dist/app-cards.min.js?v=3.73`. v3.73, v3.73a, v3.73b, v3.73c and v3.73d ALL
carried APP_VERSION "3.73", so the URL never changed and every browser kept
serving the bundle it cached on the FIRST v3.73 deploy. The user got the
Simply Wall St tab (shipped in v3.73) and none of the follow-ups — and no
amount of merging or redeploying could ever have reached them.

Fixed at the root: the `?v=` marker is now an 8-char sha1 of each built
file's own bytes. Change a file → only that file's URL changes; change
nothing → URLs are stable, so the build stays idempotent and warm caches are
not needlessly thrown away. A release no longer depends on remembering to
bump a version string. Verified: hashes differ per file, a real source edit
busts only that file, a comment-only edit correctly busts nothing (identical
minified bytes), and two consecutive builds produce byte-identical HTML.

Also fixed, found while testing: the helper chip's LABEL hard-coded "→ 2.8"
while `LATEST` was a separate constant, so every version bump changed the
tooltip and left the visible text stale — the exact same class of bug as the
cache-buster (two sources of truth for one value). LATEST is now a single
string used by both, and a string rather than a number because `3.0` as a
Number renders as "3".

Verified the chip renders alongside the earnings chip — both use
`margin-left: auto` in the same flex row, which I had never tested together:
no overlap at 1980px or 1180px, correct order, same row. APP_VERSION -> 3.74.

## v3.74a — the panel advertised the wrong helper version
With v3.74 deployed the chip finally appeared, and it exposed that the
panel's banner still read "needs Site Helper v2.8+ ... Download helper v2.8"
while the zip it links to is v3.0. A user on v2.7 was told to install 2.8 —
which renders the frame but does NOT fix the login, the thing they were
actually trying to do.

- Two named thresholds instead of one: SWS_NEED_VER (2.8, renders at all) and
  SWS_LOGIN_VER (3.0, login persists). The banner now shows the honest state
  for each: below 2.8 "needed to render here AND to keep you logged in";
  between 2.8 and 3.0 an explicit "the page renders, but a login here will
  NOT stick — their session cookie is SameSite-restricted and the browser
  won't send it from inside a frame until v3.0". It clears at 3.0.
- The download link and label read from one SWS_LATEST string.
- Version LABELS now use SWST.helperVersionLabel() — the raw dataset string —
  because helperVersion() parses to a Number for comparison and "3.0" as a
  Number renders as "3" (the chip read "⤓ Helper v3").

Verified at v2.7 / v2.9 / v3.0: correct notice for each, link reads
"Download helper v3.0", chip reads "⤓ Helper v2.7 → 3.0" and "⤓ Helper v3.0",
notice absent at 3.0, zero JS errors.

## v3.75 / helper v3.1 — Storage Access, and a diagnosis you can click
v3.0 shipped and the login still did not stick. Then I asked the user to
hand-run a console snippet in a specific DevTools frame context, which was an
unreasonable thing to ask — diagnosing my own feature is not their job.

Why v3.0 was not enough: SameSite=None makes a cookie ELIGIBLE to be sent
cross-site, but Chrome blocks third-party cookies by default, so the frame is
handed a partitioned jar and the cookie is dropped anyway. The helper tries to
grant an exception via chrome.contentSettings.cookies, which is deprecated in
current Chrome — it then logs "relying on SameSite upgrade only" and does
nothing. That is the exact state a modern Chrome user lands in.

1. STORAGE ACCESS (the fix candidate). sws-sync.js now calls
   document.requestStorageAccess() on the first click/keydown in the frame —
   the standards-blessed way for embedded content to get its own first-party
   cookies. v2.5 shipped this app-wide and v2.7 removed it because it reloaded
   the frame on EVERY click, losing unsaved TradingView work. This cannot
   repeat that: simplywall.st only, `asked` set BEFORE the async call so rapid
   clicks can't double-fire, at most one reload ever (sessionStorage guard),
   and no reload at all when access was already granted.
2. DIAGNOSE LOGIN (the data). A button in the panel asks the frame what it can
   actually see and renders the answer with a Copy button. Key and cookie
   NAMES only — never values, never page content — and the frame only answers
   a request from a dashboard origin. It distinguishes the two candidate
   causes: no cookies + no keys = partitioned/blocked storage; storage access
   granted but login still dropping = the token lives somewhere the grant
   doesn't cover (partitioned localStorage), which no extension can fix.
   A helper older than 3.1 cannot answer, and the panel says exactly that
   rather than showing an empty result.

Verified end-to-end in a browser against the REAL sws-sync.js served into the
frame: the diagnostic round-trips and renders a verdict + JSON + Copy; with no
script in the frame the panel shows the "helper too old" guidance. Zero JS
errors on both paths. 27 JS + 25 helper-cookie + 64 unittest + verify layers.

STILL UNVERIFIED BY ME: whether the login now persists. That needs a real
browser, the extension loaded, and a Simply Wall St account — Cloudflare
blocks server-side access. The diagnostic exists so the next round is driven
by data from the user's browser instead of another guess.

## v3.76 / helper v3.2 — compare the frame against a real tab
The v3.1 diagnostic came back with real data from the user's browser:
  storageAccess: true
  cookies:  _hjSessionUser_44113, _hjSession_44113, IR_PI, IR_40071
  localStorage: unleash:repository:sessionId, REACT_QUERY_OFFLINE_CACHE,
                snowplowOutQueue_..., portfolios, unleash:repository:repo,
                _gcl_ls, portfolio
Readings: the Storage Access grant WORKED, so that is no longer the blocker.
Every visible cookie is a third-party tracker (Hotjar, Impact Radius) — no
Simply Wall St session cookie, though an httpOnly one would be invisible here
so that is not conclusive. localStorage holds Simply Wall St's own app state
but no auth key, which is consistent with a partitioned, anonymous session.

Consistent with — not proof of. The frame cannot know what it is MISSING
without something to compare against, so v3.2 supplies it: a normal
simplywall.st tab records the NAMES of its keys and cookies into extension
storage (names only, local, never transmitted), and the diagnostic reply now
carries that snapshot plus a computed diff. The panel turns the diff into one
of four plain-English verdicts:
  - no snapshot yet      -> tells the user to open a normal signed-in tab first
  - localStorage missing -> partitioned storage; NO extension can fix it
  - cookies missing      -> cookie delivery; the helper CAN act on it
  - nothing missing      -> not isolation; likely an httpOnly cookie refused
                            on the request itself
Verified all four in a browser using the user's real key names: each renders
its own distinct verdict, zero JS errors. 27 JS + 25 helper-cookie + 64
unittest + both verify layers.

This is deliberately a diagnostic release, not a seventh blind fix. Six
attempts have each been a plausible theory that turned out incomplete; the
next change should be driven by which of the four verdicts comes back.

## v3.77 / helper v3.3 — the comparison never got a baseline
Second diagnostic came back with `topTab: null` and `missingVsTopTab: null`,
so no verdict could be computed. The reply DID carry those two fields, which
only exist in v3.2's script — so the helper was current and the snapshot
simply never got written.

v3.2 snapshotted only on `load` + a 6s timer. That misses the common cases: a
simplywall.st tab already open before the update, or a sign-in minutes after
load. It could report "no snapshot yet" indefinitely.

- The snapshot now also fires on focus, visibilitychange, pagehide and every
  30s while visible. Re-snapshotting costs a few key names and always
  overwrites with the latest view.
- When there is still no snapshot, the panel now says so plainly AND offers
  an "Open a normal tab to compare" button, instead of only instructing.

New permanent test `test_helper_swssync.js` (in npm test), running the REAL
content script under a fake DOM — 13 assertions covering the parts with the
widest blast radius, since this script also runs in the user's ordinary
simplywall.st tabs:
  - top-level tabs write a snapshot of cookie/localStorage/sessionStorage
    NAMES, and re-snapshot on focus and on visibilitychange
  - NO cookie value and NO localStorage value ever reaches storage (the
    privacy claim this feature rests on, asserted directly)
  - a top-level tab never posts to a parent
  - a framed tab answers a dashboard request with the snapshot AND a correct
    diff (the verdict is only as good as this diff)
  - a request from a foreign origin is ignored

## v3.78 / helper v3.4 — audit the real cookie jar; stop staging comparisons
Third diagnostic again returned topTab: null. Two lessons:

1. I could not tell WHICH helper version produced any of these replies — the
   payload never carried it. Every conclusion about "you must be on vX" was
   therefore unfounded. The reply now includes `helperVersion` from
   chrome.runtime.getManifest().
2. The whole comparison approach was the hard way round. document.cookie
   inside the frame can only see NON-httpOnly cookies, and a session cookie is
   almost always httpOnly — so every in-frame check so far was structurally
   blind to the one cookie that decides this, and asking the user to stage a
   normal-tab comparison was working around my own blind spot.

The background worker holds the "cookies" permission and can enumerate the
real jar for simplywall.st, httpOnly included, with no tab choreography at
all. v3.4 adds a `jth-sws-cookie-audit` message returning METADATA ONLY —
name, sameSite, secure/httpOnly/session/partitioned flags, and an authish
heuristic — never a single value. The panel reads it first and gives a direct
verdict:
  - no auth-ish cookie exists      -> the session lives in localStorage;
                                      partitioned per top-level site; NOT
                                      fixable by any extension
  - auth cookie, none SameSite=None-> withheld from the frame; sign in again
                                      so the helper's rewrite applies
  - auth cookie partitioned        -> the frame holds an isolated copy
  - auth cookie cross-site-ready   -> not storage isolation; the app is
                                      rejecting the session for another reason
Verified all four render distinctly in a browser, zero JS errors. The
normal-tab comparison is kept as a fallback but is no longer the primary path.

## v3.79 / helper v3.5 — root cause found: Simply Wall St has no login cookie
The v3.4 cookie audit answered it. The user's browser holds exactly THREE
cookies for .simplywall.st while they are demonstrably signed in in a normal
Chrome tab (screenshot: account menu, "Jerry Pena"):
  _hjSessionUser_44113   Hotjar analytics
  _hjSession_44113       Hotjar analytics
  __cf_bm                Cloudflare bot management (httpOnly)
There is NO Simply Wall St session cookie anywhere in the jar. Their session
is kept in localStorage, and Chrome partitions localStorage per top-level
site, so the copy inside the frame is a different, empty one.

THAT is why Finviz, TradingView and Unusual Whales stay signed in and this
does not: all three authenticate with COOKIES, which the helper rewrites to
SameSite=None. Simply Wall St has no cookie to rewrite, and an extension
cannot un-partition localStorage. Every fix from v3.0 onward was aimed at a
cookie that does not exist.

BUG FOUND IN MY OWN VERDICT LOGIC: the authish heuristic matched
"_hjSessionUser_44113" on sess/user, so crossSiteReady was 2 and the panel
would have reported "the login cookie looks correctly set for framing" — the
exact opposite of the truth, for the one user whose data proved otherwise.
Added a NOT_AUTH deny-list (_hj, _ga, _gcl, IR_, __cf, datadome, snowplow,
sentry, ...) that runs before the auth match, and locked BOTH patterns down
with 13 cases in test_helper_cookies.js using the user's real cookie names.
Under the fixed rule their jar yields zero auth cookies and the correct
verdict renders.

The panel now states the cause plainly, says explicitly why the other three
sites behave differently, and gives the only lever that exists — it is a
BROWSER setting, not an app one:
  chrome://flags/#third-party-storage-partitioning -> Disabled -> relaunch
  (or the ThirdPartyStoragePartitioningBlockedForOrigins managed policy)
with the honest caveats that it is a global privacy trade-off and that newer
Chrome builds may have removed the flag.

40 helper-cookie + 13 sws-sync + 27 JS + 64 unittest + both verify layers.

## v3.80 / helper v3.6 — mirror the session; the login works
I had called this unfixable. That was wrong, and the user was right to push.

The reasoning I skipped: Chrome partitions localStorage between the top-level
simplywall.st tab and the framed one — but the EXTENSION has content scripts in
both, and both are the SAME ORIGIN. Partitioning stops the page from reaching
across; it does not stop an extension that is already inside both. The session
can be read in the normal tab and written into the frame. The precedent was
already in this codebase: v2.6 mirrors cookies for Comet/Brave.

Implementation:
  - Normal tabs export localStorage entries to chrome.storage.local.swsSession
    (values), alongside the existing names-only swsTopSnapshot (diagnostics).
  - The framed script applies them at document_start, so on a normal load the
    app boots already signed in — no reload, no logged-out flash. If the keys
    land after the app read storage, it reloads ONCE (sessionStorage-guarded,
    cannot loop).
  - Refreshed every 20s and on focus, so a token refresh or a later sign-in
    propagates without another reload.
  - Sign-out propagates: keys the mirror wrote that the source no longer has
    are removed; keys the frame created itself are never touched.
  - Never mirrored: analytics/telemetry/caches (REACT_QUERY_OFFLINE_CACHE,
    snowplow*, _hj*, _ga*, IR_*, sentry, ...), any value >256 KB, >2 MB total.

PRIVACY BOUNDARY, now explicit and tested. Two stores with different
contracts: swsTopSnapshot is names-only and is what gets reported to the page;
swsSession holds values and must never leave extension storage. The diagnostic
reply carries the mirror's SHAPE (key names + timestamp) and never a value —
asserted directly with a token named SUPERSECRET that must not appear in the
postMessage payload.

test_helper_swssync.js now 29 assertions: what is and is not mirrored, size
caps, adoption into the frame, logout propagation, frame-owned keys left
alone, no-mirror-means-no-writes, foreign origins ignored, and the two privacy
assertions above. 40 helper-cookie + 27 JS + 64 unittest + verify layers.

The user's normal tab is the SOURCE and must be signed in — stated in the
panel and the README.

## v3.81 / helper v3.7 — the version number was a lie for nine releases
User reported the login still failing, and the screenshot showed the banner
saying "(you have v2.7)" while their own earlier diagnostic had returned
helperVersion 3.4 straight from the manifest. Both cannot be true.

announce.js hard-coded `const VERSION = "2.7"` and was never updated when the
manifest went 2.8 -> 3.6. That value is what sets
document.documentElement.dataset.finvizHelperVersion, which drives the helper
chip AND the Simply Wall St banner. So from v2.8 onward BOTH always claimed
v2.7, regardless of what was installed. Every "you have vX, update to vY"
message I sent was reasoning from a number that was never read from the
extension — and I told the user their helper was current based on it.

This is the FIFTH instance of the same defect class in this one feature:
APP_VERSION not bumped (cache-buster), the chip label hard-coding "2.8", the
banner text hard-coding "v2.8", the authish heuristic hard-coding assumptions
about names, and now this. Every one was a literal drifting from its source of
truth. announce.js now reads chrome.runtime.getManifest().version, and
test_helper_swssync.js fails if a version literal reappears there or if the
panel's LATEST / SWS_LATEST drift from the shipped manifest.

Also fixed, and likely why the v3.6 mirror did nothing: it sourced the session
from the normal tab's CONTENT SCRIPT, and Chrome does not inject content
scripts into tabs that were already open when an extension updates. A user who
updates the helper with their simplywall.st tab already open gets an empty
mirror and no indication why — which also explains three rounds of
`topTab: null`. v3.7 pulls the session on demand via chrome.scripting from any
open simplywall.st tab, so injection timing is irrelevant. Adds "scripting"
and "tabs" permissions, used only to read localStorage from the user's own
simplywall.st tab.

The diagnostic now also lists IndexedDB database names in the frame — if the
session is neither a cookie nor a localStorage key, that is where it is, and
the mirror would need extending to reach it.

33 sws-sync + 40 helper-cookie + 27 JS + 64 unittest + verify layers.

## v3.82 — the panel now names the remaining gap itself
User confirmed helper 3.7 installed (chrome://extensions shows 3.7) while the
dashboard still read "you have v2.7". That is expected and I should have said
it upfront: announce.js is a content script that runs at PAGE LOAD. Reloading
the extension orphans the running copy; the corrected one does not execute
until the dashboard tab is refreshed. The banner now says so explicitly.

Substantively: one fact is still missing after all these rounds — whether the
user's NORMAL tab holds a session key in localStorage at all. Every diagnostic
so far read the FRAME (signed out, so of course no auth key) and topTab was
always null. v3.7's on-demand pull finally reads the normal tab, so the panel
can now answer it without another guess from me:
  - pulled keys include an auth-looking name -> mirrored; if still signed out
    the app read storage before the key landed, so Reload
  - pulled keys exist but NONE is auth-looking -> the session is in IndexedDB,
    not localStorage, and mirroring localStorage cannot reach it. That is a
    different mechanism, and the panel says so rather than implying a tweak
    would do it.
The auth-name test deliberately excludes the app's own non-auth keys
(unleash, portfolios, react-query, analytics) so `portfolios` cannot be
mistaken for a session.

Deliberately NOT building IndexedDB mirroring speculatively: it is a large
piece of work (enumerate DBs, read stores, write into the frame's partition
via scripting frameIds) and would be wasted if the session is a localStorage
key the pull now reaches. One Diagnose click decides it. Building on an
unverified assumption is exactly what cost the previous rounds.

## v3.83 / helper v3.8 — the session cookie was INVISIBLE, not absent
The v3.7 diagnostic finally compared the frame against the normal tab, and
`missingVsTopTab` settled it:
  cookies missing in the frame: auth, PHPSESSID, _sws_uid, _sws_suid,
    _sws_ses.1740, _sws_id.1740, _sws_imsessid, _sws_flagsessid, ...
  localStorage missing: []   <- the v3.6/3.7 mirror worked perfectly
So Simply Wall St DOES use cookie auth, the localStorage mirror was solving a
problem that did not exist, and my "no session cookie exists" conclusion was
wrong.

WHY THE AUDIT LIED. chrome.cookies only surfaces cookies the extension holds
host permission for, and a cookie WITHOUT the Secure flag belongs to the
http:// origin. host_permissions listed only https://simplywall.st/*, so
cookies.getAll returned 8 of ~30 cookies — and every one of those 8 had
secure:true, which was the tell sitting in the data the whole time. The
session cookies are not Secure, so they were invisible to:
  - the SameSite=None rewrite (never applied -> browser never sent them to
    the frame -> frame permanently signed out), and
  - the cookie audit built on the same call, which then reported "this site
    has no login cookie" and sent me down the localStorage/IndexedDB path for
    four releases.

FIX: host_permissions += http://simplywall.st/* (+ subdomains), and a new
getAllCookiesFor() that queries by URL over BOTH schemes as well as by domain
and merges, used by the sweep and the audit. The existing rewrite then covers
auth/PHPSESSID/_sws_* and upgrades them to Secure, which SameSite=None
requires anyway.

Tests: manifest must cover both schemes for embedded sites; the lookup must
exist, query http, and be used by both the sweep and the audit. 46
helper-cookie + 33 sws-sync + 27 JS + 64 unittest + verify layers.

The localStorage mirror is kept — it is harmless, it demonstrably works, and
it covers any future non-cookie state — but it was never the fix.

## v3.84 / helper v3.9 — remove the localStorage mirror
Confirmed working by the user after v3.8. The v3.6/3.7 localStorage mirror was
built on the wrong diagnosis and is now dead weight: the login is a cookie, and
`missingVsTopTab.localStorage` was empty, i.e. the mirror was already copying
everything correctly and it never mattered.

Removed at the user's request:
  - normal tabs no longer export localStorage VALUES (swsSession is gone)
  - the frame no longer adopts anything into the site's storage
  - the adopt-then-reload path and its sessionStorage guard are gone
  - the panel's mirror status UI is gone
Kept: the names-only snapshot, the cookie audit, and the frame-vs-tab
comparison — that comparison is what identified the missing auth/PHPSESSID/
_sws_* cookies, so it earns its place.

CLEANUP FOR EXISTING USERS: anyone who ran 3.6/3.7 has mirrored values sitting
in the embedded frame's storage. On first load the frame now removes exactly
the keys the mirror recorded writing (leaving keys the frame created itself),
drops the marker, and the background worker deletes the stored copy from
extension storage. Removing a feature that wrote data is not finished until
that data is gone.

Tests inverted rather than deleted — they now assert the opposite invariant:
no cookie value and no storage value is ever written to disk, no swsSession
store is created, the frame adopts nothing even if an old store exists, and
the cleanup removes mirrored keys and the marker while leaving frame-owned
keys. The diagnostic reply must contain no mirror section and must still carry
missingVsTopTab.

"scripting"/"tabs" are kept but narrowed to NAMES only. Reading the tab
directly is what made the comparison reliable — content scripts are not
injected into tabs already open at update time, which is what produced three
rounds of topTab: null.

29 sws-sync + 46 helper-cookie + 27 JS + 64 unittest + verify layers.

## Fix: test_whisper_sources expired on 2026-08-12 and blocked CI
The v3.9 PR went red on a test that has nothing to do with it:
  test_user_entry_merges_and_dispersion_caps_confidence
  AssertionError: 1 != 2   (source_count)
It failed locally too, and had passed on every PR up to #265 — because it only
became false today.

The provider fixtures are REAL captures, so their event dates are fixed: the
SE fixture reports on 2026-08-11. The test files a manual whisper entry
against that date, and whisper_sources.py:425 correctly refuses an entry whose
`asof` is LATER than the event it claims to describe — a whisper filed after
the earnings release is not a whisper for that release. Once the wall clock
passed 2026-08-11, the entry was dropped and source_count fell from 2 to 1.

Production logic is right; the test was standing in the wrong time. Fixed by
pinning whisper_sources' clock (Base.pin_clock, default 2026-08-01) in the
tests that file manual entries, rather than by editing an authentic captured
fixture or loosening the assertion.

Verified date-proof, not just green today: re-ran the module with the clock
forced to 2027-12-31 — long past every fixture date — and all 29 pass. The
comment in the test records why, so the next person does not "fix" it by
relaxing the assertion.

# v3.85 — reliability sweep: kill the bug classes this codebase has proven it has

Instead of speculative "improvements", this release hunts the defect classes
with a track record here and builds guards so they cannot recur.

## 1. Time bombs (the class that fired on 2026-08-12)
A grep found ~60 hard-coded future dates across the test suite; any of them
can become false purely by time passing, failing on an innocent PR months
later. Rather than audit them by eye, `test_time_travel.py` re-runs the WHOLE
suite with the clock shifted +400 days (freezegun). First run found:
  - test_manual_roundtrip_and_event_binding — second whisper time bomb
    (would have fired 2026-11-03). Pinned like the first.
  - test_schedules' expiry alarm — correctly excluded: that one is a DATA
    FRESHNESS DEADLINE whose whole purpose is to fail when the calendar runs
    out; the normal suite enforces it against the real date.
CI now runs the time-travel check on every push, so a test that only passes
because of what today is fails ON THE PR THAT INTRODUCES IT.

## 2. The macro schedule (the alarm the time-travel run surfaced)
  - Added the eight 2027 FOMC decision days from the Federal Reserve's own
    calendar. The parser was validated by reproducing the 2026 list already
    in treasury.py byte-for-byte from the same page before being trusted for
    2027. BLS blocks automated access (403), so 2027 CPI dates are NOT added
    — inventing CPI dates in a trading app is worse than the alarm firing.
  - schedule_status() now reports per-series coverage ("cpi ends 2026-12-10,
    fomc ends 2027-12-08"), which series need refreshing, and
    declared_beyond_data — the hand-maintained valid_through literal claiming
    coverage the real dates don't back (the same literal-drift class again).
  - test_schedules now: names the exhausted series in its failure message,
    fails if valid_through outruns the data, and checks every series is
    chronological, duplicate-free and parseable.

## 3. Version-literal drift (five prior instances)
The frontend now has exactly ONE helper-version constant, HELPER_LATEST in
app-lib.jsx. The ⤓ Helper chip, the SWS panel and the cookie-setup chip all
read it. The cookie-setup chip alone had THREE different versions in one
block (gate 2.7, tooltip "v2.8", label "v2.7" — telling the user to update to
a version nine releases old). test_helper_swssync asserts HELPER_LATEST
equals the shipped manifest AND that no local version literal reappears in
app-cards.jsx.

## Checked and deliberately left alone
  - setInterval leaks in useEffect blocks: none found (every effect clears
    what it starts).
  - 322 `except Exception` blocks in options_dashboard.py: predominantly
    deliberate per-card resilience (one provider failing must not take down
    the dashboard). Mass-rewriting them would be high-risk churn with no
    per-line test coverage — exactly how bugs get introduced. Not touched.

Honesty note: "bug free" is not a promise anyone can make. What this adds is
that two entire defect classes with a track record here — expiring tests and
drifting version literals — are now caught mechanically by CI rather than by
a user hitting them.

## v3.86 — options-math accuracy + slow-provider latency
Two requested follow-ups. Both started by MEASURING rather than assuming.

### 1. The greeks were fed library defaults, not the app's own data
`_bs_*` supported a dividend yield `q` and a rate `r`, but NO production call
site supplied either — only the fixture generator did. So every option was
priced as if the stock paid no dividend, at a hardcoded 4.5% rate, even though
the app already knows the live 3-month Treasury rate AND computes each symbol's
dividend yield for the sidebar.

Measured, at 90 DTE / 30% IV, on the strike this app labels "0.20 delta":
    AAPL 0.5% yield -> 0.195   (-2.4%)
    JPM  2.1%       -> 0.187   (-6.4%)
    KO   3.1%       -> 0.182   (-8.8%)
    O    5.5%       -> 0.171  (-14.5%)
    VZ   6.2%       -> 0.168  (-16.1%)
Precisely the income names a covered-call / cash-secured-put book is built
from. Fixed at all 12 greek call sites plus `_strike_for_delta` itself (which
took `r` but had no `q` at all) and the backtest leg builder, so a backtested
"0.20 delta" strike is the strike the app would really pick.

`_dividend_yield_cached()` reads ONLY the warm .info cache and returns 0.0 on a
miss — never fetching, because it runs inside the option-chain hot path and
.info is the slowest upstream call there is. It also bounds the yield at 50%:
the same yfinance format flip that once read AAPL's 0.35% as 35% must never
reach the pricer as a 3500% yield.

### 2. Nothing validated the math against outside ground truth
test_math_contract is thorough about self-consistency — but its fixtures are
generated by the code under test, so a shared wrong formula passes everything.
New test_math_reference.py pins the numbers three independent ways:
  - Hull's published example (S=42 K=40 r=10% sigma=20% T=0.5 -> 4.76 / 0.81)
  - Monte Carlo, a completely different algorithm, which independently
    confirms the dividend term
  - Finite differences, so delta/gamma/vega/theta are checked against the
    DEFINITION of the derivative rather than the hand-derived formula
All pass. The formulas were already right; what was wrong was the inputs — and
a source-level guard now fails the build if any greek call site goes back to
the defaults. That guard immediately caught one site I had missed.

### 3. One slow provider could stall the whole page
The server speaks HTTP/1.1 keep-alive and a browser opens ~6 connections per
host, so slow requests stall everything behind them — the mechanism measured
during the Simply Wall St work, where /api/site_link requests were issued and
never answered. `_ticker_info` released its lock BEFORE the network call, so N
concurrent cold requests for one symbol made N identical slow calls (verified:
8 concurrent callers -> 8 upstream calls). It is now coalesced to one shared
fetch with a 4s deadline; on timeout the caller gets {} (every caller already
handled that) while the fetch completes in the background, so the next request
is instant instead of repeating the stall.

### 4. CI could silently skip a whole test file
The Python step listed test modules BY HAND, so a new suite could sit in the
repo, green locally, never executed in CI — exactly the class of bug this
session keeps finding. Replaced with `unittest discover`. That alone took CI
from 230 to 280 executed tests.

Also fixed in my own new tests, both found by the time-travel runner: shared
state between latency tests (a background fetch from one test could warm the
next test's cache) and durations measured with time.time() instead of
time.monotonic(). test_provider_latency is exempt from the time-travel run —
its 12h TTL arithmetic straddles the faked-clock boundary, which tests
freezegun rather than the app; the reason is recorded in SKIP_MODULES.

## v3.87 — Earnings Whispers weekly calendar, live from @eWhispers on X
The Earnings Ops tab now opens with the weekly Earnings Whispers calendar —
the "#earnings for the week of …" image post — detected automatically each
week, no URL editing ever.

### Detection is multi-signal, and selection is BY WEEK, never by recency
A broad X API search (`from:eWhispers earnings has:images -is:retweet
-is:reply`) feeds a scorer: weekly-calendar phrase, a parsed "week of" date,
match against the current trading week, cashtag count, and a penalty for
daily-reporters wording. Accepted posts are stored under the week they
ANNOUNCE, so the daily posts and charts the account also publishes — always
newer — can never displace the current week's calendar, and next week's
calendar takes over exactly when the weekend rolls the relevant week
forward (Sat/Sun → coming Monday). Verified against the REAL example post
(2085726194914242793), whose text and publish date were captured live
through X's official oEmbed endpoint into fixtures.

### Every layer has a fallback, so the card never breaks
current verified post → last verified post from the on-disk cache (labeled
"previous week") → a manually pasted post URL (validated to @eWhispers only,
hydrated credential-free via official oEmbed: text, week, tickers) → a clean
labeled empty state. Display mirrors the same ladder: native <img> from the
API's media metadata (pbs.twimg.com only — anything else is dropped), else
the official X embed (created by widgets.js's createTweet — no third-party
HTML ever injected), else a plain link. Broken-image onError falls through
automatically.

### The terminal look, not a social-media card
The calendar image gets the card's full width at its real aspect ratio with
a click-to-enlarge lightbox (Esc closes). Cashtags from the post text become
ticker chips wired to the app's existing global ticker (switchTicker →
Analyze) — structured data only, no OCR. Week navigation appears only when
history exists (small window, pruned to 8 weeks).

### Server-side cost discipline
`/api/ewhispers/weekly` is a cache-only read; a stale cache kicks ONE
coalesced background check (≥4h apart — browsers never fan out to X), and
credentials stay server-side (`X_BEARER_TOKEN`; responses carry a boolean).
Without credentials the card says so and the manual path works end to end.
JERRY_NO_NET=1 disables all network, matching the suite convention.

Tests: test_ewhispers.py (38) — week math incl. weekend rollover and the
spec's own Wednesday example, wording variants, year inference across
Dec/Jan, scorer vs the real fixture + decoys, rate-limit/garbage-payload
survival, URL validation (rejects non-eWhispers, http, lookalike hosts),
oEmbed hydration from the real capture, persistence across restart, token
never in a response. Suite: 318 Python + JS + time-travel green; Playwright
QA (desktop 1440px + mobile 390px): 25/25 — including "a newer unrelated
post does not replace the weekly calendar" and chip → global ticker. Found
and fixed in QA: `.card-head > div` forces flex-column, which stacked the
card's header buttons vertically (scoped row override).

## v3.88 — the full-size calendar image, with NO X API key
Jerry: "I would never have an X API key… I would like to see the Image take
up the space, not the post." Both fixed.

The manual-URL path now hydrates through cdn.syndication.twimg.com/
tweet-result — the public, unauthenticated JSON feed the OFFICIAL X embed
widget itself renders from (verified live against the real post: it returns
the full text, the publish time, and the direct pbs.twimg.com media URL at
3840×2160). So pasting the weekly post link now produces the same large
native image the credentialed path shows — the 550px tweet card is only the
last-resort fallback if that feed ever changes shape (tombstones, foreign
authors and off-CDN media are all rejected; oEmbed remains the text
fallback). A post saved by v3.87 upgrades itself in the background on the
next card load — no re-saving.

Also: the card image area widened to 1280px, and the lightbox now loads the
4096px original variant — the point of enlarging a calendar is reading the
small print. DEPLOY.md now says out loud that the key is optional and not
worth paying for.

Tests: 43 in test_ewhispers.py (five new: real syndication capture →
image/dimensions/week, fallback to oEmbed when the feed is down, foreign
author rejected, deleted-post tombstone, off-CDN media dropped, and the
v3.87 self-upgrade). Full suite 323 + JS + time-travel green.

## v3.89 — the calendar image is served by the app itself
Jerry still saw the tweet card after v3.88. Two ways that can happen, both
now closed:

1. The v3.87→v3.88 self-upgrade runs in the background, and if the image
   feed hiccups it used to wait 24h to retry — with no way to force it,
   because Refresh needed an API key to do anything. Now: Refresh without
   credentials force-re-hydrates the manual post (one click fixes a stuck
   embed), the automatic retry window is 2h, and when the embed fallback IS
   shown the card says WHY ("calendar image unavailable (x image feed
   unreachable)") instead of failing silently.
2. Ad-blockers commonly kill pbs.twimg.com in the browser, which tripped
   the img onError → embed fallback even when the server had the image.
   The card now loads the image from THIS app: /api/ewhispers/image
   downloads it from X's CDN once, keeps it on disk, and serves it from
   then on (magic-byte sniffed, 12MB cap, atomic write, single-flight; the
   frontend fetches it as a blob through apiFetch so the API-key gate
   holds). The browser never talks to X at all — nothing to block, and the
   same big image is never pulled from X twice. Direct URL and embed remain
   as fallbacks two and three.

Tests: 50 in test_ewhispers.py (+7: proxy paths in the payload, download-
once-then-disk incl. offline reads, separate full-size cache, path-traversal
and bad-size refusals, failed-upstream-not-cached-then-recovers, forced
credential-free re-hydrate, unforced still declines). Full suite green.

### v3.89 addendum — the bug the browser QA caught
apiFetch's GET dedupe reads every response body as TEXT and rebuilds a
Response from the string — fine for the JSON it was built for, fatal for
binary: the proxied JPEG came out mangled, the <img> failed to decode, and
the card fell back to the embed. The image fetch now passes noCache (raw
fetch path; the endpoint's Cache-Control keeps repeat loads cached). The
final QA run served the REAL calendar (288KB, fetched once through the
app's cache) end to end: 25/25 desktop + mobile.

## v3.90 — mobile sweep: every tab driven at phone size
Jerry: "make sure this and everything else is mobile friendly." Method, not
vibes: Playwright drove all 21 tabs at 390×844 (iPhone UA, touch), measured
page-level horizontal scroll and per-element clipping at three scroll stops
per tab, and screenshotted everything for eyeballing.

Result: the shell (bottom bar, tab strip, drawers), the boards, the
calendars and the new Earnings Whispers card were already clean — zero
page-level horizontal scroll anywhere, no JS errors. TWO real defects
found, both fixed:

1. The Weekly Option Selling Setup card was 528px wide on a 390px phone —
   title, NOW marker and right-hand numbers clipped. Root cause: the phone
   reset for `.wos-dayctx { white-space: normal }` at the 1100px breakpoint
   was OUT-CASCADED by an unconditional nowrap declared later in the file
   (same specificity — media queries add none), and a bare `fr` grid track
   inflates to min-content, dragging every zone of the card with it. Fixed
   by making nowrap a min-width rule and flooring the card's grid tracks
   with minmax(0, …) so no future child can widen the card again.
2. The calendar lightbox fit the image to screen width — unreadable on a
   phone. Tap now magnifies (260vw, pan both axes; desktop: natural pixel
   size), tap again fits, × / Esc / backdrop close. A failed full-res load
   falls back to the already-shown image (onError guard) instead of
   blanking — caught in QA when the full variant wasn't cached yet.

Verified: magnify/pan/restore/close on the phone viewport with the REAL
calendar; the fixed setup card re-probed (zero elements wider than the
viewport, was 12); full EW card QA still 25/25; suite 330 green.

## v3.91 — Prior High Recovery scanner (backtested on 10y × 1,283 stocks)
Jerry's spec: find stocks that made a significant high, corrected, and are
now turning back up — BEFORE they reach the prior high — modeled, scored,
ranked and backtested; "let the historical evidence determine the final
rules instead of hardcoding my initial assumptions."

New: `recovery.py` (detector + scan board + probability serving),
`recovery_fit.py` (the offline historical study), `recovery_model.json`
(the fitted artifact, versioned in the repo), `tab-recovery.jsx` (Recovery
tab: scanner table with presets/filters, expansion detail, research view),
chart levels in `TVPriceChart` (prior high / correction low / higher low /
bounce high / invalidation lifted onto the Trade chart), `test_recovery.py`
(38 tests incl. the lookahead-invariance proof).

Design decisions worth remembering:
- ONE detection implementation (`_eval_at` against causal precomputed
  series). `detect_setup(bars)` describes the last bar; the backtest replays
  history through `iter_days`, and a test asserts both paths are
  byte-identical on every bar — that IS the no-lookahead guarantee.
- The probability model is fit OFFLINE on real data (Yahoo v8 chart API,
  10y daily, 1,283 watchlist symbols → 41,923 spaced signals) and shipped
  as a static artifact. The app never re-crunches years of history; it
  looks up empirical decile tables with sample sizes attached. No model /
  small bucket / out-of-population stage → "insufficient historical data",
  never an invented number.
- Chronological protocol: train ≤2021, validation 2022–23 (hyperparams +
  feature pruning), test 2024+ touched once: AUC 0.775, Brier 0.161 vs
  0.194 base rate. Deciles 1→10 monotone 1%→59%. Top-3-decile hit rate
  beats each year's base rate in all 10 years including 2022.
- Feature pruning DROPPED break10, raw RSI, MACD-improving, relative
  volume, SPY-regime and pre-high trend — no out-of-sample value once
  structure (distance, recovery ratio, ATR, bounce-break) is accounted for.
- Survivorship disclosed everywhere: universe = today's watchlist.

## v3.92 — sector tags on the Recovery board
Jerry: "put the symbol tag so I can quickly see if it's a group in a
sector that's moving to the upside." Each row now carries a compact sector
tag (Tech ▲ / Energy ▼ — arrow = that sector's ETF ±1%+ over 20 sessions),
and a sector strip above the table shows every sector's setup count + ETF
momentum (e.g. "Tech 146 +4.0%"), biggest cluster first; clicking a chip
filters the board to that sector. ETF trends are computed during the scan
from the sector ETF closes the worker already fetched (no new downloads)
and persist with the board. Sector column is sortable so clusters group
visually. 370 tests green (3 new); browser QA 30/30 desktop + mobile.

## v3.93 — YOUR tags, not sectors, on the Recovery board
Jerry: "I wanted the Tag. Sector is too broad." The group column and the
chip strip now use the watchlist tag each stock carries (from the Manage
tab's CSV import — Jerry's own narrow groups). A tag group's momentum has
no ETF, so it's measured from the group itself: median 5/20-session move
across ALL scanned members of the tag (≥2 members required so one stock
can't be a "group"), computed from bars the scan already downloads.
Untagged stocks show a muted sector abbreviation as fallback; a watchlist
with no tags at all falls back to the v3.92 sector strip with a hint that
tags come from the CSV. Persisted with the board. 372 tests green
(2 new); QA 30/30 with a simulated-tag board (chip filter → exact rows).

## v3.94 — Jerry's examples validated + an evidence-tested new signal
Jerry restated the goal and named live examples (DELL, TEVA, NVDA, STLD,
LITE, AAOI, COHR). Engine read on real bars: DELL = breakout (trip done,
correctly dropped), TEVA/NVDA = approaching with 1.6%/5.3% left (recovery
real, upside gone — the discriminator working), STLD/LITE/COHR = confirmed
in the sweet spot. AAOI excluded by the 60% max-depth gate — and the data
backs the gate: 3,211 historical 60-80% collapses reclaimed their high
only 9.5% of the time in 60 days (median best bounce +22% though — that's
a bounce trade, not this trade).

Signal audit: 11 candidates tested one at a time on validation AUC
(up/down volume, higher-low count, sector RS, VIX, MACD/RSI crosses, gap,
recovery speed, correction velocity, ATR expansion, distance-in-ATRs).
ONE adopted: distance-in-ATRs (how many normal days of range to the
target). Refit: test AUC 0.7753 → 0.7794; pruning now also drops
days-since-low + significance (absorbed). Engine additionally computes
updown_vol + hl_count — shown in the expansion for context, deliberately
NOT in the model (no measurable lift). 373 tests green; QA 30/30.

## v3.95 — Recovery table headers centered on their columns
Jerry (from the live app): TAG's header sat all the way right, STAGE's all
the way left — headers were inheriting the numeric right-align. Every
column (header + cells) is now centered except Ticker, which stays
left-aligned as the row anchor; the expansion detail row is pinned back to
left so the explanation text doesn't center. Verified with computed-style
probes (th/td both "center", detail td "left") + screenshot.

## v3.96 — swing chart mobile cleanup + Down on by default
Jerry (from his phone): the Patterns swing chart was messy on mobile and
he wants Down swings visible on open. Three changes:
1. The OHLC readout + now/median/aggr/inval legend floated OVER the
   candles and covered a third of a phone plot — on ≤760px they now sit in
   normal flow above the chart, full-width, smaller; chart height 360px.
2. Down toggle defaults ON everywhere; % labels default OFF on phones
   (they collide at that width once both directions draw — the Labels
   toggle re-enables).
3. Explicit touch config on the swing chart AND the main TVPriceChart:
   pinch zooms, horizontal drag pans, but vertTouchDrag:false leaves
   vertical swipes to the PAGE — previously the chart trapped the scroll.
Verified at 390×844 with real BE swing data (fixture from cached bars):
Down on, labels off, overlay static, 360px chart, no page h-scroll, no JS
errors.

## v3.97 — native-feeling pinch zoom on the charts
Jerry: LWC's built-in pinch "automatically zooms in all the way, and then
it's hard to zoom back out". Root cause: the library's pinch is coarse —
not proportional to finger spread. Replaced it: built-in pinch disabled,
new attachTouchZoom (charts.jsx, exported on window) drives the visible
logical range directly — zoom tracks finger spread exactly 1:1 (span ×
d0/d), anchored at the pinch midpoint, span clamped to [7 bars, 1.5×
data] so it can never slam shut. Double-tap returns to the home view
(6-month view on the swing chart, fit-content on the price chart).
Wired into SwingChart + TVPriceChart. One-finger: horizontal drag pans,
vertical swipe scrolls the PAGE (untouched by the handler — verified via
defaultPrevented probe). Proved with synthesized TouchEvents in Chromium:
span 100 → 66.7 → 50 → 125 exactly proportional, floor holds at 7 after
repeated extreme pinches, double-tap fires, page scroll free.

## v3.98 — five workflow asks in one release
1. SWING CHART: 2 years of data (520 bars) instead of 1 — zoom out for more
   patterns. Same Schwab-first cached path (the 2y gate was hard-coded to
   1y; without extending it, period=2y would have fallen into a fresh
   yfinance download — slower, not deeper). Bonus fix found on the way:
   load_daily rows never carried volume, so the swing chart's volume
   histogram and rel-vol chips were silently zero on the fast path.
2. MARKET CALENDAR: server-side stale-while-revalidate with a disk mirror
   (<data>/market_calendar.json). The tab now renders instantly from the
   last built calendar — even right after a redeploy — and a background
   thread rebuilds when it's older than 15 min (earnings) / 30 min
   (economic). A day-old calendar is fine; it looks 4-5 weeks out.
3. FLOW: Market flow dashboard expanded by default. localStorage key bumped
   .v1→.v2 because the old key auto-wrote "0" on first mount — every
   existing device would have stayed collapsed forever.
4+5. SCAN ALL: /api/scan_all — server-side sequential orchestrator over the
   board scanners (movers → weekly range → trend → HV rank → analyst),
   one at a time, each waiting for the previous, with per-scan freshness
   TTLs (movers 10m, price scans 6h, analyst 20h) so fresh boards are
   SKIPPED — strictly fewer provider calls than clicking each button.
   Discover gets a "Scan all" button in the screener subnav; Scanners gets
   a "Scan everything" strip that also chains the per-symbol scanners
   (EMA pullback → open-to-low → momentum → richness → best-setup →
   implied-move; UW ones skipped when disconnected) one at a time — never
   more than one request in flight. Single-ticker tools (earnings ladder,
   walk-forward) stay manual. Board cards now resume polling on mount when
   a scan is in flight, so Scan-all progress shows live.
   Bugs caught by the new tests: a self-deadlock in the busy guard
   (scanall_status() under the non-reentrant lock) and a response key
   collision ("started" boolean vs timestamp — now started_at).
   382 tests green (9 new in test_scanall.py).

## v4.50 — The Patterns tab answers WHERE it reverses, WHEN, and WHAT FOLLOWS

The swing card's question changes from "how far does this stock normally
run?" to "given the swing in progress has ALREADY travelled X%, where did
swings that reached X% actually end, how many more days did they take from
this exact depth, and what did the opposite swing afterward look like?"

`swing_projection.py` (pure, stdlib + the house Wilson interval) computes
that from the zigzag pivots swings.py already finds. The comparison set is
a SURVIVAL population — every completed same-direction swing whose extreme
reached at least the current one's — deliberately not a "similar size"
window, which would exclude the swings that kept going and understate
remaining risk exactly when the knife is still falling. Walk-forward
validation on 14 symbols / ~800 events before wiring: 28% lower median
reversal-size error than the unconditional rhythm (9.37 → 6.79 points),
p25–p75 band coverage 47.8% against the ~50% ideal. Trend regime, 20-day
range position and velocity were each tested as additional cohort filters
and each REJECTED (no error improvement, worse coverage); they render as
context only. A circularity caught on real data: at 12% zigzag sensitivity
every confirmed counter-swing is ≥12% by definition, so touch levels at or
under the sensitivity are dropped and the floor is disclosed rather than
shown as impressive 100%s.

The card now leads with a deterministic plain-English summary and three
blocks — Current swing / Historical bottom-or-top (the conditional zone in
dollars, remaining move and days from per-swing remainders at the same
depth, the bottomed-within-another-X% ladder) / After the reversal (the
next swing's size, dollar targets anchored at the median zone, touch rates
with Wilson bounds and random-day baselines, 20-day reclaim) — plus a
what-if race entered the day each historical swing first reached the
current depth, same-bar ambiguity counted against the trade. The chart
gains a Zones toggle (band edges, median, follow-on target in the legend);
the score-derived "three paths" card is retired — it manufactured path
probabilities from continuation/exhaustion scores, the exact confusion the
empirical block replaces. The swing card moves above Pattern Discovery;
history deepens to 10 years (card) and 5 years (watchlist scan), and every
scanned row carries rz_* zone fields feeding a sortable bounce/pullback
Reversal scan section. Tunables live in thresholds.json under
swing_projection with the validation evidence in the doc keys.

Also fixed: the invest-scan chain-capture tests inherited the runner's
calendar and went red on a real Saturday (capture correctly refuses
non-trading days; the tests now pin a trading Wednesday) — the same
failure class the time-travel CI step exists for, from the other
direction. 2,452 Python tests green (47 new), 176 node guards (the
swing-paths guard replaced by a reversal-block guard), 123/123 HTTP smoke,
46/46 browser checks at 1400px and 390px, suite green 400 days forward.

## v4.51 — The Patterns tab corrections: the display filter stops defining the population

An independent review of v4.50 found four statistical faults and a product
one. All five are fixed, each measured over 16 symbols × 10 years of daily
bars (~5,000 walk-forward events) rather than argued.

**The 15% floor is out of the cohort.** `min_move_pct` hides small swings
from the TABLES; it was also gating the survival population, so a 13%
decline was excluded from the comparison set of a 12% decline. That deleted
precisely the swings that ENDED shallow and pushed every projected zone
deeper. At 12% sensitivity it was throwing away 19% of all completed legs
(the 12–15% band); at 8% sensitivity, 51%. Removing it cut early-stage
reversal-size error 13% at Standard and 43% at Sensitive, and moved p25–p75
band coverage from 36% / 22% to about 46% against the 50% ideal. It is
inert once a swing passes 15%, which is why the fault was invisible on deep
swings. The remaining floor is structural — a zigzag only turns after a
counter-move of the sensitivity setting, so no completed leg is smaller
than it — and the payload says so in words.

**Status comes from the running extreme, against the UNCONDITIONAL band.**
APPROACHING / IN ZONE / BOUNCING (FADING) OFF ZONE / BEYOND TYPICAL ZONE /
BEYOND HISTORY, decided by three yes/no questions with no invented
confirmation threshold — the band is the yardstick. The band had to be the
unconditional one: every member of the survival cohort ended at or beyond
the current depth, so its shallow quartile sits at or past the extreme BY
CONSTRUCTION and "in the zone" could never have fired — the same dead-state
trap as the beyond-the-median flag removed in v4.50. Both bands now render,
labelled for what they are.

**Probabilities are fixed-horizon or they are not comparable.** The
lifetime touch ladder is retired (a confirmed swing exceeds the sensitivity
by definition, so every level under it scored 100%). In its place: X% within
N trading days, measured from the reversal bar's CLOSE, beside the identical
question asked of every ordinary bar. Pooled: after confirmed bottoms
82.9% / 71.9% / 59.5% for +5%/5d, +10%/10d, +15%/20d against baselines of
27.6% / 18.1% / 17.5% (n=772). Conditional on the turn having happened, and
labelled that way — the what-if is the version that starts where a trade
would actually have to be entered.

**Targets are paired, not multiplied.** Each cohort episode contributes its
own (final depth, follow-on move) pair projected from today's swing origin;
the target band is the distribution of those projections. Honest finding:
the rank correlation between depth and next move is about zero (−0.02), so
the median target moves ~1% — what the change fixes is the BAND, which was
mixing a fixed depth with a variable move.

**Historical entries stop inventing fills.** Where the market gapped through
the crossing level overnight — roughly a third of crossings — the entry is
the session open, in both the remaining-move measurement and the what-if
race. Episodes whose follow-on leg carries a split or an incredible print
are dropped rather than raced through prices the engine does not trust.

**Earnings are tagged in three places, not one:** between the crossing and
the final extreme (new — the case that teaches a zone that an extra 25% gap
was ordinary), at the reversal, and inside the follow-on swing. Depth comes
from SEC 10-Q/10-K filing dates for everything older than the ~4 years the
earnings calendar covers; a filing date is a window, not a report date, and
is treated and labelled as one.

**Stage labels with evidence behind them.** EARLY IN THE MOVE / AT ITS
NORMAL SIZE / BEYOND ITS NORMAL SIZE, at 100% and 125% of the stock's own
median swing. From the staged run (conditional vs unconditional MAE): 25%
of median 6.11 vs 5.98, 50% 5.87 vs 5.83, 75% 5.59 vs 4.58, 100% 6.40 vs
8.08, 125% 8.70 vs 13.76. Conditioning is worth nothing before a move
reaches its normal size and worth a fifth to a third of the error after it.
Descriptive only — nothing on the panel is scaled by them.

**The tab is reordered around how it is used:** projection, chart, what-if,
historical swing tables — with the decision banner, scores, odds, target
ladder and trade plan moved behind a collapsed "More details" (kept, not
deleted, including the rejected range-position and regime readings). The
scan is now organised by reversal status — already reacting, then in the
zone, then approaching — with adequate samples ahead of thin ones and
distance breaking the tie, ranked by a comparator chain over named fields
rather than any composite score.

Nothing new was added that testing did not support: the regime, range-
position and velocity filters stay rejected and were not retested until
they passed; no indicator, similarity engine or model was introduced.
2,498 Python tests green (93 in the projection suite), 176 node guards
(69 in the reversal-UI guard), 43/43 browser checks at 1500px and 390px.

## v4.52 — What "already reacting" can and cannot mean

Jerry noticed that the bounce scan's page one was full of names that had
barely ticked up off a shallow decline, while a deep, well-sampled name sat
a hundred rows down. He was right about the mechanism, and measuring it
changed what the fix should be.

**The asymmetry is structural.** BOUNCING (FADING) OFF ZONE requires price
to travel back OUT of the typical band. From an extreme that merely grazed
the near edge that is a 1% move; from one sitting deep inside the band it is
a very large one. So the reaction states can realistically only fire near
the shallow edge: across 1,197 scanned watchlist symbols the median reacting
row had penetrated 14% of its band against 46% for a row still IN ZONE, and
43% of reacting rows were under 10% penetration.

**The obvious fix makes the list worse.** Four alternative orderings were
measured over the 434 active down-swings against the what-if edge
(target-first minus stop-first from today's depth — the only outcome-like
criterion the ordering itself does not use): shipped +1pp; deepest-first
within status −2pp; reacting and in-zone merged then deepest-first −4pp;
penetration-banded 0pp with the median cohort collapsing from 24 names to
10. Deeper penetration selects the swings that simply kept falling.
Promoting by stage or by sample size was flat to worse too. **The default
order is therefore unchanged** — status, then adequate sample, then distance
to the median, exactly as specified.

**What does work is a filter, not a sort.** `band_penetration_pct` (0% at
the near edge, 100% at the far one, like the 20-day range position) is now a
visible, sortable "Into zone" column, and the scan gains a stage filter that
hides swings the walk-forward run says the conditional projection cannot yet
read. It uses the already-validated 100%-of-median boundary rather than a
new threshold, and it restricts the list instead of silently promoting rows:
removing the 286 early-stage down-swings moves a deep, well-sampled name
from about #106 to #19 — because 286 rows the engine cannot speak to are
gone, not because it now claims to predict better. Off by default; the scan
never hides a row unless asked.

99 Python tests in the projection suite (6 new), 78 node guards (9 new),
17/17 browser checks at 1600px and 390px.

## v4.53 — A scan button where the scan is read, and a legend off the candles

**The reversal scan gets its own `Scan now`.** It reads the shared watchlist
board, so it had no way to refill itself — the only trigger lived on another
tab. The button fires the same `/api/watchlist_table/scan`, polls until the
server reports the scan finished, disables itself with live progress while
it runs, and prints when the board was last filled plus the 9 AM / 6 PM ET
auto-refresh. Its tooltip says plainly that this is the SAME full watchlist
scan (minutes, every tracked symbol) and that it refreshes the six other
cards reading that board — a per-tab refresh button that quietly costs
minutes and moves other screens would be worse than no button.

**The chart legend moved out of the crosshair overlay.** It had grown to
eleven entries and two lines, and floating that over the plot put an opaque
band across the price action it describes. It now renders as a block above
the canvas; the one-line OHLC readout stays floating, where it belongs next
to the cursor. This also revived the legend's own tooltips, which had been
unreachable inside a `pointer-events: none` layer since they were added.

2,504 Python tests green, 176 node guards (87 in the reversal-UI guard,
9 new), 21/21 browser checks at 1600px and 390px.

## v4.54 — A swing means something different on Coca-Cola than on Coinbase

Jerry looked at a Mastercard chart and said it had no down line, and that
every chart should get its own algorithm because not every stock falls 30%
and rallies 25%. He was right, and measuring it made the size of the problem
plain.

**One threshold could not mean one thing.** At the fixed 12% setting the
watchlist segmented into anything from 2.6 swings a year (KO) to 38 (COIN).
Quiet names got single "swings" spanning more than a year — MA's longest leg
was 531 days, PG's 452 — and their comparison sets starved: KO's live
projection stood on ONE comparable episode, JNJ's on four. Worse, the
threshold rather than the stock was setting the answer, because every leg is
at least the threshold by construction: at 12% the "typical swing" came out
17–22% for a utility and for a rocket alike.

**The threshold now scales to the stock's own travel** — k × the median
absolute 20-day move, clamped, with the three sensitivity settings as
multipliers on both k and the clamps. k = 2.5 arrives from two independent
directions: solving per symbol for a comparable number of swings a year
gives a threshold/travel ratio with median 2.48 and correlation **0.987**
across 22 symbols, and the walk-forward sweep over 32 symbols preferred 2.5
on days-coverage (50.2% against the 50% ideal). MA resolves to 10.2%, KO to
6.7%, COIN to a capped 18.0%.

**The display filter was half the bug.** Fixed at 15% it hid 28 of KO's 33
completed declines, which is literally why a quiet chart could look as
though it had no down legs. It now scales at 1.25× the threshold — the ratio
the app's own 12%/15% defaults already implied. MA's six-month view goes
from one long red line to two.

**What this does NOT do, measured rather than assumed:** it does not make
the projection more accurate. Band coverage 45.2% fixed versus 44.9%
adaptive; error relative to the swing being projected 27.0% versus 26.9%;
days-coverage 49.9% versus 50.2%. Absolute MAE in percentage points *looks*
much better (5.88 → 4.30) and that number is worthless — a smaller threshold
makes smaller swings and shrinks the error for free, which is why only
scale-free measures are quoted. What changes is whether there is a sample to
stand on: the median live cohort goes 17 → 24, and symbols projecting from
fewer than six episodes go from 5 in 32 to none.

The card now states which threshold it used, the travel it was scaled to,
whether the cap bound, and what the tables are hiding. An explicit `pct=`
still wins and is labelled as explicit; too little history falls back to the
legacy fixed setting and says so.

Also fixed, found by the browser harness rather than by reading: changing
ticker and sensitivity within a moment of each other left two requests in
flight, and the older one could land last and paint the wrong symbol's
swings. Only the newest request may write now.

2,504 Python tests green (115 in the projection suite, 17 new), 176 node
guards (96 in the reversal-UI guard, 9 new), 14/14 browser checks across a
quiet, a normal and a wild stock at 1600px and 390px.

## v4.55 — The zigzag draws every leg, so the line never breaks

Jerry wanted the chart's line to always alternate up, down, up — and said
not to do it if it disturbed the algorithm. It does not, and the reason is
worth writing down: the connector was being drawn from the swing TABLES,
which hide legs under min_move_pct so they stay readable. Wherever a run of
small legs sat under that filter the line simply stopped, and a high
connected to nothing.

The payload now carries `zigzag_legs`: every leg the zigzag actually found,
including the unfinished one, each flagged `major` (big enough for the
tables) or not. The chart draws its connectors from that list — solid for
major legs, dotted for the small ones that keep the shape continuous, dashed
for the leg still in progress. Markers and labels still come from the
tables, so a table-row click still highlights its own leg and the chart does
not fill with labels.

It is presentation only, and there is a test that says so rather than a
comment: changing min_move_pct moves the `major` flags and nothing else —
same leg count, same dates, same percentages — and the projection's zone is
byte-identical across the change. The engine module never mentions the list
at all, which is also asserted.

2,526 Python tests green (121 in the projection suite, 6 new), 176 node
guards (102 in the reversal-UI guard, 6 new).

## v4.56 — Candle states: Sectors, Market Context, Gamma Exposure

Three new dashboards, built on two new pure engines and one live layer.
Nothing here introduces a second architecture: the states are computed
inside the watchlist scan that already downloads the bars, the sector list
comes from the board column that already carries it, the option chain comes
through the Schwab client that already normalizes gamma and open interest,
and all three tabs ship as one lazy chunk.

**What a state is.** Every bar classified against the bar before it on the
same timeframe, from two highs and two lows: inside (1), directional up
(2U), directional down (2D), outside (3). Nothing in the code says a 2U is
bullish, because whether it is depends on the timeframe above it and the
engine cannot see context it was not given.

Two conventions are pinned by test rather than by comment. Taking out an
extreme means EXCEEDING it, so every comparison is strict and a bar that
matches the prior high exactly is inside — the alternative puts a 3 on every
flat, thin day. And weekly through yearly candles are CALENDAR buckets, not
rolling windows; a rolling five-day high would make the weekly state churn
daily. Weeks are ISO weeks, which is the only numbering that does not split
the week containing January 1st into two and invent a one-day weekly bar
every January.

**Stored extremes, not stored states.** The scan writes each symbol's
current and prior high/low on all five timeframes — about twenty numbers —
and the live layer re-reads them against a batched quote. A stored STATE is
wrong the moment price makes a new high; stored extremes never are. The
merge is max/min, so it is idempotent. `get_board()` keeps them off the wire
by default: roughly a megabyte of JSON that only `market_state` can use.

**Live means the regular session, and only once it has begun.** Schwab's
quote carries the regular-session high and low, which are stale or zero
pre-market, and a hundred shares through yesterday's high at 7 AM is not a
2U. Before the open the states are the settled ones from the last close and
every payload says which it is showing.

Two things the tests caught that reading did not. The calendar date is the
wrong session key twice a week: bucketing by it on a Sunday opens a daily
candle in a Sunday bucket, finds it empty, and blanks the whole dashboard
all weekend. And the first version of the rollover blanked a state whenever
a new period began without a live quote — which is every weekend, every
pre-market, and any morning the scan is a day behind. It now rolls only when
there is a quote to open the new candle with, and otherwise shows the last
settled candle labelled with its own date.

**Gamma exposure states its model on screen.** Dealer positioning is not
published by anyone, so every GEX figure is open interest times gamma times
an assumption about who is on which side. Calls positive, puts negative —
the standard convention, and the one the existing SPY gamma read already
used, so the two agree by construction. Figures are dollars of dealer delta
per 1% move, which is what makes a $6 stock and a $600 stock comparable. The
convention string travels with the payload and is rendered, so a screenshot
cannot lose it.

The flip level re-computes each contract's Black-Scholes gamma across a grid
of hypothetical spot prices rather than cumulatively summing today's
per-strike figures — the cheap version holds gamma fixed at the one thing
that moves. Contracts without an implied volatility or a usable expiration
cannot be re-priced, so they leave the profile (not the per-strike totals)
and the covered share of open interest is reported beside the answer. No
crossing inside the grid is reported as no crossing, not extrapolated.

Development fixtures for the chain are OFF unless `GEX_DEV_FIXTURES=1`. This
dashboard places real trades, and a synthetic chain that appears whenever
the broker token happens to be expired is a trap no badge fully defuses.

**The market map** is a squarified treemap — the naive ordering produces
slivers whose relative size nobody can read, which defeats the only thing a
treemap is for. Forty names per sector are drawn and what was dropped is
counted on screen.

Three defects the browser harness found that no static check could: the
constituent list destructured `useBoundedList` as an object when it returns
a pair, which threw at render; a segmented control dropped straight into a
card head rendered as a vertical strip, because `.card-head > div` stacks
its children; and at 390px the five-option sort control was clipped with its
last option unreachable. All three now have guards.

2,647 Python tests green (121 new across three suites), 288 node guards (112
in the new candle-state guard), 85/85 browser checks at 1600px and 390px
against the real engines.

## v4.56a — The Korea tempdir flake: a thread that started on import

An intermittent failure that had surfaced twice, in two different tests,
under two different names:

    OSError: [Errno 39] Directory not empty: 'korea'
    OSError: [Errno 39] Directory not empty: 'bars'

Both times it landed during a `TemporaryDirectory` teardown in a test that
had nothing to do with whatever was writing. Twice I looked at it, guessed
at the mechanism, and left it alone because it was not reproducible on
demand. The guesses were wrong. What settled it was measuring instead:
running the suite under a hook that dumps `threading.enumerate()` at exit.
One thread was still alive — `korea-capture`.

The chain, once seen, is short. `options_dashboard.py` called
`korea_capture.start()` at MODULE SCOPE, so importing that module started a
daemon thread that fetched Korean market data and wrote bar caches under
`korea_lead._DATA_DIR`. Any test that imports the dashboard — the HTTP
smoke tests, the security tests — started it, and it then ran for the rest
of the process. Meanwhile every Korea test points `_DATA_DIR` at its own
`TemporaryDirectory`. The thread wrote a bar file into one while `rmtree`
was deleting it.

Two things were wrong, and both are fixed.

The loop now starts in `serve()`, beside every other background worker.
The original comment said it started at import "rather than lazily on first
request because the whole point is to record mornings nobody was watching"
— that intent is untouched, because the server is what runs around the
clock. Only importers stop getting a thread. Verified both ways: importing
the module now spawns nothing, and `/api/korea_forward/status` still reports
`running: true` under `--serve`.

And `korea_lead.configure()` with no arguments now resets `_DATA_DIR` too.
Every Korea test registers a bare `configure()` as its cleanup, right beside
the tempdir cleanup and correctly ordered to run first — but it reset every
provider and every memo and left the path pointing at the directory about to
be deleted. Resetting a provider but not the path it writes to is a
half-reset, and a half-reset only ever shows up as an intermittent failure
somewhere else. Every reader of `_DATA_DIR` already guards on falsy and
`None` is the module's own initial value, so this returns it to a state the
code was already written for.

Five guards, and the thing that makes them worth having is that all five
FAIL against the old code — including one that reproduces the actual bug
deterministically: reset the module, write a bar, and assert the old
directory is still empty. It was not; it contained `_KS11.json`.

2,652 Python tests green across four consecutive full runs, and no thread
survives the suite.

## v4.57 — Three fixes from the first real look at v4.56

**SPY and QQQ returned no gamma at all.** Asking Schwab for a chain with no
date filter returns EVERY listed expiration. On a single-name stock that is a
handful; on SPY it is sixty-odd expirations of dailies, weeklies, monthlies
and LEAPS, and at the wide strike count gamma needs that is tens of thousands
of contracts. `SchwabClient._get` allows fifteen seconds and then returns
None, so the tab reported — accurately and uselessly — that no chain was
available, for the two symbols anyone opens it for first. MU worked, which is
what made it look like a symbol problem rather than a size problem.

The chain is now fetched in two bounded steps: one narrow-ladder call to
enumerate the expirations, then one call for only the expirations being
measured, bounded by a date range Schwab filters server-side. Neither grows
with how many expirations the underlying lists. The multi-expiration option
is capped at the nearest eight and the dropdown says so rather than promising
"all", because summing every SPY expiration is the unbounded call again under
another name.

The same unbounded fetch is why the header's SPY gamma read had been showing
a dash. Fixed the same way.

**Gamma Exposure now follows the app's ticker.** It was taking the ticker as
initial state only, so changing the symbol anywhere else left the tab behind.

**The market map was purple and teal.** The colour is built by mixing --up or
--down toward a neutral by the size of the move, and the mix target was
--bg-3 — the panel behind the map. --bg-3 is a navy at hue ~228 with real
chroma, so in oklch a green at 152 interpolated toward it came out teal and a
red at 25 came out purple.

The first fix was wrong too, and the browser caught it: mixing toward
oklch(L 0 0) still rotated the hue, because a hue of 0 is not a powerless
hue — it is the red direction. Measured on screen, a +3.6% gainer rendered at
125 degrees, a +1.7% gainer at 81, and a +0.3% gainer at 30. Green, then
yellow-green, then orange.

It now mixes in sRGB toward an equal-channel grey, which cannot rotate a hue
by construction: mixing (r,g,b) with (k,k,k) scales every channel difference
by the same factor, and hue is a function of those differences alone. Measured
after: 148 degrees for every gainer and 1 degree for every loser, identical in
both themes and holding on sub-1% moves.

**And most of the map was blank.** Forty names across eleven sectors in a
520-pixel-tall map averages about 34 pixels square, which is under every label
threshold — so the map rendered as a field of unlabelled blocks and read as
missing data rather than as small holdings. The height is now derived from how
many rectangles have to fit, labels are sized to their rectangle instead of
being switched off below a fixed width, and how many names per sector is the
reader's choice. 230 of 242 rectangles carry their ticker now.

2,652 Python tests, 129 UI guards (13 new), 82/82 browser checks, and a new
12-check colour harness that measures rendered hue in both themes.

## v4.58 — Best Setup

One card at the top of the Trade tab that combines every layer already in the
app — weekly range, streaks, swing maturity, premium, implied volatility,
probability, liquidity, gamma exposure — into a single recommendation: side,
expiration, strike, delta, credit, the reasoning and the specific risks.

The delta is not predetermined. It is solved for.

**The circularity that had to go first.** The first version mapped a measured
keep rate to an implied delta of (1 − keep). That returns (1 − target) no
matter what the data says — it looks like analysis and computes nothing. The
engine now solves for a DISTANCE instead: the measurement says price stayed
inside 8.1% of spot 85% of the time over 181 windows, and the market
independently quotes whatever delta it likes at 8.1% out. The gap between
those two numbers is the only honest edge here, and it is only an edge
because they come from different places.

Everything else is a refusal rule. Widening needs 30+ windows and a 5-point
edge over the unconditional baseline; sizing is on the Wilson lower bound,
never the point estimate; a driftless lognormal at ExpectedRV has to agree
about the same distance before the band opens; the hard cap is 0.45 on any
evidence. Gamma exposure can shrink a trade or veto it, never open one.

Four defects surfaced only by running the thing against real data. Every one
of them passed the unit tests first.

**Model probabilities were off by a factor of a hundred.** premium_edge
returns p_itm_model as a fraction — 0.0627 means 6.27%. The engine read it as
a percentage, so a 6% chance of assignment rendered as a 99.9% keep rate and
the card said "finishes in the money about 0% of the time". The unit tests
missed it because the fixture wrote percentages too: a fixture speaking a
different dialect from the producer it stands in for tests nothing. Fixed at
the boundary, fixture corrected, and the unit contract pinned.

**Both conditioning branches were dead.** watchlist_table emits the strings
"up" and "down"; the engine compared them against 1 and -1, which is silently
false. The swing branch read a key called cohort_bar_index that no producer
has ever written. The symptom was not a crash — it was 44 of 44 symbols
reporting "nothing about today is unusual", which reads like a calm market.
After the fix, 22 of 44. swing_projection now exports cross_bar_index, the
bar at which each past swing had come as far as this one has, so there is one
definition of "this deep" rather than two.

**Gathering evidence could make the answer worse.** A measured floor of 8.1%
that the market happened to quote at 14.8 delta rejected every strike on the
ladder — including the 18-delta one the default rule would have taken without
complaint. The reward for having 181 windows of history was no trade at all.
Evidence may now only ADD candidates: a contract the default band accepts
stays eligible whatever the measurement found.

**An opposing gamma reading collapsed the band to a sliver.** Scaling only
the ceiling of 0.15–0.22 leaves 0.15–0.176, a window 2.6 delta points wide
that a real chain steps straight over, so the card returned "no contract"
instead of a safer one. Both edges move now — an opposing reading means sell
further out, not sell nothing.

And one thing the browser found that no test would have: the card was
recommending trades with negative expected value. Sell a put, MODERATE
CONFIDENCE, expected value −$20. A high probability of keeping the credit is
not the same thing as a profitable trade, and letting the confidence badge
carry that news still puts a recommendation on screen. Those are refused by
name now, with the contract that came closest and by how much it fell short.
A no-trade day is a finding and renders as one.

2,740 Python tests (88 for this feature), 54 UI guards, 26 browser checks
against the real engine on real Nasdaq history, and Layer 1 + Layer 2 of
verify_frontend green.

## v4.59 — Worth selling today

A board on the Trade tab that ranks the watchlist by how rich each option
is against what that stock itself realizes, and says which names to skip
and why.

This is what came out of asking whether the Best Setup card actually makes
money. It does not, in the way it was designed to.

**The measured-distance rule is inert, and the arithmetic says it must be.**
Backtested point-in-time over 597 entries it fired zero times in the useful
direction. The rule demands 85% at the Wilson LOWER bound; with the ~45-70
windows conditioning actually produces, clearing that bound needs a 95%
point estimate, and a 95%-keep distance sits further out than a 15-delta
strike. Lowering the bar does not help: at a 65% bar it still pointed
further out 41 times out of 50.

The deeper reason is that an 85% win rate over 30 days IS the 15-22 delta
band — measured realized keep at 18.5 delta is 83-85%. The rule and the
default agree with each other, so there was never a gap between them to
harvest. More premium at that horizon means a lower win rate, which is a
risk-appetite decision and needs no measurement to make.

**And the earlier "there is edge at every delta" reading was mostly an
artefact.** Strikes were placed using a modelled IV at 1.10x trailing
realized. At 1.00x the edge at 15 delta is -0.1 points; at 1.30x it is
+4.8. The constant was doing the work. The model also has no skew at all,
which cuts against the same conclusion. That analysis cannot settle the
delta question, and the app's own recorded IV30 is the only thing that
will — the Backtest tab reports `modeled` until ~60 days accumulate.

So the board makes the narrower claim the data supports: pick the names and
the days, not the strike. Earnings inside the option's life EXCLUDES here,
which is the opposite sign to the Premium Edge scan's +30 bonus, because a
seller who holds to expiry underwrites the report rather than harvesting
it. Ranking prefers where today's premium sits in that stock's own history
and falls back to the raw ratio — labelled RATIO, not PCTL — when too few
readings exist for a percentile.

It measures nothing itself: the rows come from the Premium Edge scan that
already computes them, because re-deriving would cost a chain fetch per
symbol to reach the same numbers.

2,782 Python tests (37 new), 67 UI guards (13 new), 19 browser checks
against the real module, and Layer 1 + Layer 2 of verify_frontend green.

## v4.60 — A broker problem is not a symbol problem

Two bugs behind one screenshot: every symbol reporting "No option chain
came back for this symbol" while the sidebar sat on YFINANCE FALLBACK.

**The message was blaming the wrong thing.** A failed chain fetch and a
symbol with no listed options are indistinguishable from inside analyze,
and the difference decides whether the fix is re-authorizing or picking a
different stock. Schwab refresh tokens last seven days, so an expired
sign-in is the ordinary case rather than a surprise. The engine now asks
the client for its status and reports THAT — missing credentials, never
authorized, rejected, expired, or expiring within the day — and only says
"no chain came back for X" when the broker is genuinely connected.

**And the widening fallback was an unbounded fetch, which was mine.** The
v4.59 fix added a broad re-fetch so a refusal could name what a symbol does
list. It passed `to_date` without `expiration` — and `get_option_chain`
ignores `to_date` unless `expiration` is set, so it asked for EVERY
expiration. That is precisely the unbounded request v4.57 removed
elsewhere: on a heavily-optioned name it runs into the 15-second timeout
and returns None. So a broker problem became a fifteen-second hang followed
by a message blaming the symbol. Both dates are passed now, and a test
walks every chain call this module makes and fails on any that omits one.

The fallback badge also says why now. "Schwab configured but last call fell
back to yfinance" is true and useless; it reads the same whether the
sign-in expired an hour ago or a request timed out once. It now names the
reason, warns while the sign-in is still valid but inside its last day, and
changes the badge itself to "Schwab sign-in expired" when that is what
happened — because a quiet grey fallback pill is not how a dead broker
connection should look.

2,787 Python tests (5 new), 72 UI guards (5 new). Each fix was re-broken
deliberately to confirm the new guards fail against the shipped code.

## v4.61 — The pinned @eWhispers post is the answer

The Earnings Ops tab was showing last week's calendar photo.

The detector searched @eWhispers' recent posts and scored fifty candidates
on wording, images, parsed week and cashtag count. When this week's post
failed to clear the bar it fell back to the most recent verified week —
last week's — behind a small grey PREVIOUS WEEK pill with the reason hidden
in a tooltip.

Jerry pointed out the invariant that removes all of the guesswork: they PIN
the current week's calendar, and repin each weekend. So the pinned post
answers "which post covers this week" by construction. It is now the
primary source — one user lookup for the pinned id, one tweet fetch for the
media — with the scored search kept as the fallback for when nothing is
pinned or the lookup fails.

Being pinned is evidence, not proof, so the post is still scored: a pinned
promo does not become the week's calendar. But a wording change that
defeats the week parser no longer throws the post away — it is attributed
to the current week and the card says the week was assumed rather than
read.

Both the search and the pinned lookup now go through one payload parser, so
they cannot drift apart, and it handles the single-object `data` the tweet
endpoint returns as well as the list the search returns.

The last-week state also stops hiding. An old calendar looks exactly like a
current one, so it now says so in the open — what week it is, why this week
is missing, and whether the fix is Refresh or an API key — instead of a
grey pill with the explanation on hover.

2,794 Python tests (7 new), 7 browser checks against the rendered tab.

## v4.62 — No API key is not no calendar

v4.61 made the pinned @eWhispers post the primary source, which was the
right fix and could not run: this deployment has no X_BEARER_TOKEN, and
`trigger_refresh` returned early on a missing key before any detection of
any kind happened. The card served last week's calendar indefinitely, and
the only remedy was pasting the post link by hand every week.

The pinned post is reachable without credentials. X's public
profile-timeline feed — the sibling of the per-post feed this module has
used for the manual URL all along — leads with the pinned post, and the
per-post feed hydrates it into full text plus the full-resolution image.
Neither needs a key.

The discovery step is deliberately shape-blind. Rather than walk a JSON
tree X can restructure without notice, it pulls every numeric id out of the
response and lets the already-verified per-post feed decide what each one
is. Each candidate is then scored by the same rules the API path uses, so a
promo, a reply, or one of their far more frequent DAILY posts cannot become
the weekly card. The first post announcing the current week wins; the
pinned post is normally that post, and scoring means it does not have to be.

Two dead ends worth recording so nobody retries them. The `eps.sh/cal` link
printed on the calendar itself redirects to earningswhispers.com/cal, whose
only images are `ogcal.png` and `cardcal.png` — both still showing the week
of **August 14, 2023**. Static Open Graph placeholders, not the live
calendar. And the CDN variants of the timeline feed answer 200 with an
empty body.

The credential gate in `trigger_refresh` was the actual blocker and is
gone. Three existing tests asserted the old contract — "no credentials
means no attempt" — which is precisely the behaviour that caused this; they
now assert that a keyless check still runs.

Honest limit: the discovery endpoint rate-limits this sandbox's shared IP,
so it could not be exercised end to end here. It fails safe — no ids found
means the previous behaviour, unchanged — and everything downstream of it
is verified, including a real fetch that returned the genuine 3840x2160
calendar with no key.

2,801 Python tests (11 new). Both fixes were re-broken deliberately to
confirm the new guards fail against the shipped code.

## v4.63 — Four symbols, four different failures

Every symbol tried came back with an error, and no two errors were the
same. Three separate bugs behind them.

**The chain fetch was too big for a real name.** v4.61 asked Schwab for the
whole 7-60 day selling window at sixty strikes. On something like AAPL that
is a dozen or more expirations — roughly fourteen hundred contracts — which
runs past the client's fifteen-second timeout and returns None. The caller
cannot tell that from "this symbol has no options", so the card blamed AAPL
and GOOGL for a payload-size problem.

It now does what the Gamma Exposure tab settled on in v4.57: one cheap call
at ten strikes to list the expirations, then a bounded fetch of a
contiguous block of four inside the window. Contiguous matters — the fetch
is a date RANGE and the server fills a range with everything between the
ends, so four dates SPREAD across the window still request the whole
window. That mistake was in the first version of this fix and the tests
caught it.

**"Only 0 daily bars on file" was said about TSLA.** Zero is what a failed
or throttled request returns, not a fact about Tesla. It now reports the
request failing, or the broker's own status when that is the cause, and
keeps "this symbol is too new" for the case where the history really is
short.

**And a 400-bar gate refused SNDK outright** at 383 bars — a recent
spin-off with a perfectly good conservative trade available. That floor was
sized for the measured widening, which has its own much higher bar
(MIN_MEASURED_N) and refuses on its own. The floor for producing ANY
recommendation is now 260, about a year, which is what the volatility
forecast and the weekly range actually need.

The guard on unbounded fetches also had to be corrected rather than kept:
it demanded every chain call carry both dates, which forbids the cheap
index call that makes this work at all. The real invariant is that no call
may be unbounded in BOTH dimensions — dates or a narrow ladder, never
neither.

2,810 Python tests. All four bugs were re-broken deliberately to confirm
the new guards fail against the shipped code.

## v4.80 — Best Sales Today: one short-premium engine, graded

The user's highest priority is selling options, and the question behind
it is narrow: which option has the strongest evidence of expiring
worthless while still paying for the risk. Four surfaces answered parts of
it with four probabilities and no memory of what they had claimed. The
audit (five code readers plus a primary-source research brief) found the
defects that mattered before anything new was built: a config key
(`PARK20`) that silently zeroed a third of the volatility forecast, a chain
fetch that asked Schwab for every expiration when a date was missing, a
setup horizon counted in calendar days and used as bars, Wilson intervals
on overlapping windows as if they were independent, a liquidity penalty
where a gate was needed, an "unknown" gamma factor that narrowed the band,
a breach model with a hard-coded 30% sigma, and retryable failures cached
as answers. All fixed with guards (`test_v477_seller_defects`, 13 of 18
fail against the shipped code).

Then one engine. `sp_probability` separates P0, P(touch), P(profit), the
early-target odds and the tail, each at the contract's own horizon, with
the distribution, the tail correction and the touch model chosen by
walk-forward on ten years of a hundred names and the losers written down.
`sp_evidence` measures each stock's own breach history under fixed states
and shrinks it toward peers and the universe, reporting how much is its
own. `sp_engine` runs six gates in order and refuses out loud, scores what
survives, orders it by a stated objective per mode, and writes the defence
of number one in plain English. `sell_scan` rides the Premium Edge chain
pass — one fetch, both engines — and records every row it shows.
`sp_forward` grades those rows after expiry from daily bars and builds the
calibration tables; profit is labeled MODELED and early targets
UNAVAILABLE because there is no option price history to measure them on.

The ranking objectives were backtested with the real engine on modeled
premiums over measured paths. Balanced's objective — expected value per
unit of tail — was the only one that won both halves; it stays the
default. The dense 2020 pass is the finding to remember: contracts opened
in the six weeks before the crash claimed 92% and delivered 40% in every
mode, and the only defense was Conservative refusing 77% of those dates.
NO TRADE is a first-class answer on the card for that reason.

The card sits at the top of the Trade tab: four modes, thirty-six sortable
columns each with a tooltip, the expanded row with the Sell Quality
breakdown, the gates, the profit targets and the risk pathway, WHY OTHER
STOCKS FAILED grouped by gate, the funnel, and the calibration panel that
says ACCRUING until something has been graded. Every date is spelled out.
Screenshots on desktop and a 400-pixel phone showed no console errors;
the phone stack shows the sixteen decision fields and the detail wraps.

SHORT_PREMIUM.md carries the architecture, the validation tables, the
honest ledger and the limitations. 2,941 Python tests before the new
modules; the new suites add 97, plus 83 source guards in
`test_sell_ui.js` and ten routes in the HTTP smoke.

## v4.81 — a short strike is not a contract, and yesterday is not today

Clicking the Rank header on the live board changed the arrow and appeared
to add duplicate rows. Two separate faults were behind that screenshot,
and the second was the dangerous one.

A row was keyed by symbol, strategy, expiration and short strike. On the
board that produced the report, three TSLA put credit spreads shared a
short strike of 357.5 and differed only in which wing was bought, and two
AAPL iron condors shared a put wing. Same key, different trades. React
reconciles a keyed list by key, so re-sorting a list whose keys collide
leaves stale rows mounted — the duplicates appeared on the click, which is
why the sort looked like it was adding rows. The same collision merged the
risk-pathway map, so an expanded row could show another contract's plan.
`sp_engine.contract_id` is now the single identity, both wings and both
call strikes included, and every row, pathway, detail payload and
forward-test record carries it.

The board also persists to disk and reloads on restart, and nothing
dropped a symbol evaluated on an earlier day. That is why the same
screenshot showed options EXPIRING THAT DAY labeled "1 day": they had been
evaluated the evening before, with the previous session's spot and quotes,
under a header stamped with the newest scan time. Anything not evaluated
today on the exchange clock, or older than twelve hours, is now dropped
and counted rather than ranked, and the card says how many names went. A
contract at or past its expiration is never offered.

Timestamps were naive, so a UTC container told a reader in New York that a
board built at 6:39 their time was built at 10:39, and the age beside it
could render negative. The scanner runs on the exchange clock now and
every stamp carries its offset.

Verified in a real browser against the running server: nine rows, six of
which share a short strike with another, stayed nine across six clicks of
the Rank header, sorted correctly, with no console errors. 21 guards in
`test_v481_board_identity` (19 fail against v4.80) and 10 more in
`test_sell_ui.js`.

## v4.82 — sold into strength

The ask was speed: find the stocks that have run hard, find the same-day
calls that briefly pay too much for selling above them, and rank the ones
where the premium beats the real risk — before the volatility premium
collapses. The research changed the shape of it twice before any code was
written.

First, percent is the wrong ruler. A 3.6% day on a stock running at 81%
annualised volatility is an ordinary session; a 16.4% day on a 51%-vol name
is a 4.7-sigma event. Two trades that looked alike in percentage terms were
opposite in risk, and the strike that looked further away was the closer
one. Everything is measured in the stock's own daily sigma now, and that
normalisation was tested before it was trusted: across volatility quartiles
and price bands, the probability of closing a sigma beyond a three-sigma
move sits in a 20.6-22.1% band, so one table serves every name.

Second, the premise needed correcting. A stock that runs hard really does
almost never finish at its high — 6.8% at four sigma, 5.1% at five, and
54% of two-sigma gap-ups close below their own open. But the level on the
screen is frequently not the high yet: a strike a quarter-sigma above a
four-sigma run is touched 83% of the time. The seller is not paid for a
reversal, which is common; the seller is paid for the run being over. That
is a function of how much session is left, and it is why the same IOT
45.50 call at its real $1.15 bid prices at -$12 a contract at 10:00 and
+$70 at 15:15.

So the board ranks on credit minus measured settlement — dollars per
contract, with no volatility model anywhere in the verdict — and the
session fraction scales the measured tables down from the upper bound they
represent. That scaling is MEASURED from minute bars where they exist and
MODELED from the clock where they do not, and the card says which on
screen because it is the largest approximation in the feature.

Takeover and merger spikes are refused outright rather than ranked. That is
the one move that does not come back, and it is also the move that quietly
leaves a survivorship hole in any history measured on names that still
exist — a limitation the card discloses rather than hides.

The worker is lazy, starting on the first read and dying when the market
shuts or nobody is watching. One bounded chain call per name that actually
ran. 127 guards across the two Python modules and the card, and the render
was checked in a real browser at desktop and phone width with no console
errors.

## v4.84 — the app did not know what a holiday was

Found while checking a calendar, not while reading code: the next session
was going to be Labor Day, and nothing in the app knew that. Every
"is the market open?" test in the repo was the same three lines —

```python
if now.weekday() >= 5:
    return False
return _dtime(9, 30) <= now.time() < _dtime(16, 0)
```

— written three separate times, in `intraday.py`, in `juice.py`, and in
`intraday_option_store.py`. It is right about 240 days a year and wrong
about the other ten. On a holiday the scanners would wake, sweep, and call
the broker all day for a market that was not trading, and every board would
look live while showing nothing real.

The quieter half of the bug is the one that costs money. Nine days a year
the bell is at 1:00 PM, not 4:00. `spike_scan.elapsed_fraction()` measured
the day against a hardcoded 16:00, so at 12:30 on the Friday after
Thanksgiving it reported 46% of the session gone when the true figure is
86%. Sold Into Strength is priced almost entirely on how much of the day is
left: that error tells Jerry there is three times more risk ahead than there
is, and buries the best sales of the year under a settlement estimate that
assumes three hours that do not exist. `juice._dte_days` divided by 6.5
hours for the same reason.

`market_calendar.py` is now the single answer. Rules are **computed, not
listed** — nth-weekday, last-weekday, observed-date shifts, and the
Gregorian Easter algorithm for Good Friday — so the calendar does not expire
at the end of a hardcoded year, which is the failure mode a table would
have. The only thing that cannot be derived is an unscheduled closure (a
state funeral, Hurricane Sandy), so those stay an explicit dated set.

Three edge cases the obvious implementation gets wrong, all guarded:

- **New Year's Day on a Saturday takes no day at all.** Every other fixed
  holiday shifts back to Friday; this one does not, and the NYSE simply
  trades December 31.
- **Memorial Day is the last Monday of May, and May has 31 days.** The first
  cut of `_last_weekday` started its walk at the 28th and returned May 24,
  2027 instead of May 31. The published-calendar test caught it — which is
  the reason those tests compare against the NYSE's own list rather than
  against the module's output.
- **July 3 is a half day only when July 4 is itself a weekday.** In 2026 the
  Fourth falls on a Saturday, so July 3 is the full closure, not a 1:00 bell.

Wired into all four callers, each keeping its own window: the option
collector still starts five minutes early and runs five past, it just does
it around the right bell. `session_profile()` now skips holidays and half
days when it builds the shape of a normal session — a 3.5-hour day poured
into a 6.5-hour mould would have claimed the afternoon was dead.

The board says which day it is in words. A closed market names the holiday
and gives the next session ("The market is closed — Labor Day. ... Next
session is September 8, 2026"), so a holiday never reads as a broken
scanner, and a short session is flagged on the status line with a tooltip
explaining why it matters more here than anywhere else on the dashboard.

35 new guards (27 calendar, 7 spike clock, 8 card), checked against the
NYSE's published 2024-2027 closures rather than against the code.

## v4.85 — Hedge Funds, phase 1: Named Fund Watch

The first of three phases from HEDGE_FUND_INTEL.md. This one answers, for
each of thirty-two watched managers: what does the SEC record prove, the
date it was true, the date the public could see it, and what has been
filed or said since. Between filings the answer is UNKNOWN, rendered in
that word with the number of days, and no industry-wide trend ever softens
it — the trend block exists under its own heading, in its own evidence
class, and the code that builds a fund's block never sees it.

Three things the build turned up that the design had not fully anticipated:

- **A manager is not a CIK, and the filings say so themselves.** Pershing
  Square's old entity filed a 13F-NT for June 30, 2026, and the notice's
  own "other managers" block names Pershing Square Inc. as the filer that
  reports the book. The watch reads that block and follows it. The trap on
  the other side: a HOLDINGS report also lists "other managers" — the
  entities whose positions it includes — and the new Pershing filer lists
  the old one there. Read naively, the successor points back at its
  predecessor. Only a NOTICE can name a successor; a test pins it.
- **A 13G is not activity.** The first pass counted every SCHEDULE 13G
  filed after quarter end as "FILED SINCE," which made every card say it.
  A 13G is a passive holder's quarterly notice describing a quarter end,
  usually the one the 13F already covers; its filing date is not a date
  anything happened. A 13D is filed within five business days of a
  transaction, so its date is an event date. Only the second kind moves
  the state, and multi-strategy managers who file hundreds of 13Gs a
  quarter now read UNKNOWN like everyone else.
- **A 13F names securities by CUSIP, not ticker.** The one free, official
  list that pairs the two is the SEC's fails-to-deliver file — 13,255 pairs
  in the August 2026 half, every one of Pershing's fifteen among them. It
  is refreshed twice a month and is what turns a line into a clickable
  symbol. Split lines (the same security listed twice across sub-managers,
  which Pershing does for Howard Hughes) are summed before the diff, so a
  split never reads as a new position.

The turnover class does the honest work. A READABLE book (Pershing,
Elliott, Appaloosa, Duquesne) gets the quarter-on-quarter diff by shares —
value moves with price when nothing was traded. An OPAQUE book (Citadel,
Millennium, Two Sigma, Renaissance, D. E. Shaw, Point72, Balyasny) gets
counts only and a stated refusal: its 13F is thousands of hedged,
fast-turnover lines whose top entries are index options, and listing them
as decisions would be fiction. Scion is CEASED — the last filing is on the
card for the record, and Michael Burry's Substack is read as statements,
which are claims and are rendered as "wrote:", never as positions.

Every fact stored carries one of the five evidence classes and two dates.
`hf_sources.evidence()` raises rather than build an anonymous row that
names a fund, and the store refuses to write a record containing one.

Verified live before shipping: Pershing followed to CIK 2026053 with 15
positions (13 new versus March 31, top ten 90.3% of value), Elliott's
Triple Flag 13D/A at 64.7% of class, Scion CEASED with the September 3 and
4 Substack posts. 45 Python guards on captured filings, 30 more on the
offline pipeline, 50 source guards on the card and routes.

**Follow-up, same day.** The first production read of all thirty-two
managers (32 of 32, no errors, 13,255 CUSIPs mapped, Citadel's
restatement caught by the sweep) exposed one thing the offline tests could
not: the Unusual Whales cross-check compared raw row counts, and every
card read CONFLICT. EDGAR lists Berkshire as 89 lines across subsidiaries
where Unusual Whales dedupes to 30 tickers — a counting difference, not a
disagreement. The check now compares WHICH names are largest: seven of
the ten biggest positions by value in common is agreement, fewer is a
conflict, and too few mapped names to compare is inconclusive rather than
a conflict. Four more guards.

## v4.86 — Hedge Funds, phase 2: the Pulse

The other layer. Phase 1 answered "what has this manager filed"; this
answers "what is the whole universe doing", from sources that are official
and anonymous. `hf_pulse.py` is pure math and `hf_scan.py` gathers and
remembers. The two layers meet in exactly one place: `hf_scan.headline()`
produces one sentence, `options_dashboard.py` injects it into `hf_watch` as
`trend_fn`, and `hf_watch` does not import `hf_scan` at all.

Four weekly questions, each answered separately because a net figure hides
both legs: overall exposure, leverage, the long book, the short book. The
inputs are CFTC Traders in Financial Futures (the only weekly, official,
hedge-fund-specific positioning data that exists), FINRA short interest and
daily short volume, sector ETF creations, the Unusual Whales sector tide,
and Form PF leverage from the Treasury's Office of Financial Research.

Six things the live data taught that the design had not:

- **FINRA caps days-to-cover at 1000, and 4,133 of the 22,482 rows in the
  August 14, 2026 report sit at the cap.** They are OTC foreign ordinaries
  with almost no volume, where the ratio is arithmetic rather than a trade.
  With floors on volume and shares short the crowded-shorts list is names
  like NFE and OCGN; without them it is entirely untradeable tickers.
- **Net position, gross position and one-sidedness are not three
  independent measures.** One-sidedness is |net| ÷ gross, so whenever gross
  is steady a rising net drags one-sidedness up with it and the same fact
  votes twice. Crowded now needs LEAN and SIZE — two different facts.
- **A series with no spread has no percentile.** Counting ties put a
  perfectly flat history at the 100th percentile and flagged every quiet
  market as crowded, which is the opposite of what the number means.
- **The sector futures contracts differ in size by more than tenfold**, so
  ranking sectors by raw contracts put Financials on top every week
  regardless of what happened. Each sector's move is now divided by its own
  contract's typical weekly move.
- **The OFR host gzips its JSON whatever Accept-Encoding asks for**, and
  urllib does not decompress. Sniffing the magic bytes is the only reliable
  test; the Content-Encoding header is not always set.
- **Only seven of the eleven sectors have a leveraged-fund futures
  contract.** Technology, Materials, Real Estate and Consumer Discretionary
  are read from flows and short interest alone, and every sector row says
  how many inputs it had.

Confidence counts independent evidence classes and is not a probability.
One source, however official, is LOW. Two classes agreeing is MODERATE.
Disagreement makes the verdict MIXED and both sides are printed. Every
reading is stored under its ISO week forever, so "what changed from last
week" is a comparison against a record rather than a claim.

First production reading, week 2026-W36, CFTC as of September 1, 2026:
exposure REDUCING, leverage RISING, longs ADDING, shorts MIXED; Utilities
bought at 1.6× its typical weekly move, Energy sold; Health Care
de-crowding; crowded shorts NFE 28.6 days to cover, NTST 27.9, SVRA 27.1,
OCGN 23.9. 48 pure-math guards, 31 on the offline pipeline, 25 more on the
card.

**Follow-up, same day.** The first reading populated every source but one:
the Unusual Whales client unwraps the JSON envelope and hands the tide rows
back as a bare list, while the raw endpoint returns `{data, date}`. The
gather assumed the second shape and raised `'list' object has no attribute
'get'`, which the board correctly reported as a source being unavailable
rather than silently dropping it. Both shapes are read now, and guarded.
Eleven sectors gained the input they were missing and seven of them moved
from LOW to MODERATE confidence.

## v4.87 — Hedge Funds, phase 3: the weekly report

The two layers assembled into one document a week, kept forever, plus the
prime-broker channel that Phase 2 had wired and left empty.

**`hf_press.py` — the banks, read strictly.** Goldman Sachs, Morgan Stanley
and JPMorgan tell their prime brokerage clients each week what hedge funds
did. That research is not public; the wires quote it, and Reuters runs the
quotes as its "HEDGE FLOW" series. The parser was written against 319 real
headlines captured on September 6, 2026, and 303 of them are rejected. The
traps are all real:

- **A bank named as the subject is not a source.** "JPMorgan Chase & Co.
  Shares Purchased by Smith Group Asset Management" names a bank and a
  purchase and has nothing to do with hedge fund positioning. A bank counts
  only where the sentence cites it — "Goldman says", "JPMorgan data shows".
- **Performance is not positioning.** "Hedge funds suffered their worst
  month against the S&P 500 in twenty years" is a fact about returns. Any
  return word rejects the item, which loses a few genuine headlines and is
  the cheaper mistake.
- **A foreign book is not the American one.** "Hedge funds cut Asia tech
  holdings" is true and is not evidence about the market this board
  measures. It stays visible and does not count.
- **A rotation headline has no direction.** "Hedge funds ditch tech and buy
  essentials" was read as BUYING with the sector Technology on the first
  pass — precisely backwards. Both directions in one question now yield no
  direction at all.
- **A squeeze is not adding shorts.** "Hedge funds squeezed from short bets"
  means forced out of them; counting the words "short bets" read it the
  wrong way round.
- **Five outlets carrying one Goldman note is one note.** Quotes are
  deduplicated by bank, question and direction, and the count of how widely
  a claim travelled is reported separately. This is the same lesson the
  crowding fix taught: the same fact must not vote twice.

The period is never invented. Headlines say "last week" or "for a fourth
consecutive week", none of which is machine-readable, so `as_of` stays empty
and only the publication date is ever claimed. A surviving quote enters a
verdict at half weight and cannot create one.

**`hf_report.py` — the document.** Pure: dictionaries in, a dictionary out,
no clock, so any week rebuilds identically from stored inputs. It measures
nothing. Every figure in it was computed by the Pulse, the Named Fund Watch
or the press channel and is carried across with its date and its evidence
class. Sections follow the brief exactly: the summary, the four
conclusions with their inputs, 2/4/8/12-week trends, sectors bought and
sold, crowding and de-crowding, named-fund activity, major new filings,
watchlist changes, conflicts, and what the report cannot tell you.

Two distinctions the code holds:

- **"Nothing to compare against" is not "nothing changed."** Without a
  prior stored report the section says so, rather than showing empty lists
  that read as agreement.
- **Disagreement survives assembly.** Conflicts get their own section, are
  never collapsed by default, and carry the warning colour — a hidden
  disagreement between sources reads to a person as agreement.

**The store.** Reports live in `hf/reports/<week>.json`. A rebuild inside
the same week APPENDS a revision rather than overwriting: the board is a
measurement where the latest read wins, but a report records what was known
when it was written, so an older build stays true about its own moment. A
rebuild diffs against the previous WEEK, never against its own earlier
revision. The compare view reuses the same diff as "what changed", so the
two can never disagree.

`hf_scan` does not import `hf_watch` any more than `hf_watch` imports
`hf_scan`: the fund payload is injected as `funds_fn` from
`options_dashboard.py`, the same way the aggregate sentence is injected the
other way.

The browser render check earned its place again. Every static layer passed
while the sector table drew a dash in its confidence and streak columns:
the report had flattened those two fields to scalars and the shared
component reads them as objects. It also meant a stored report lost the
inputs behind each sector, so a week read back later would show a verdict
with nothing behind it. The rows are carried whole now.

45 report guards, 50 press guards, 18 more on the store and the press
channel in the scan suite, 25 more source guards on the card and routes,
six new routes in the HTTP smoke.

## v4.88 — Hedge Funds, phase 4: has any of this mattered?

Phase 4 was four optional items. Every one was checked before anything was
written, and two of the four were declined on the evidence.

**Form SHO** is still not published: three SEC data-library paths returned
404 and the markets-data page lists no short-sale data set. The design's
"switched off until it exists" stands with a second dated check behind it.

**The SSGA fallback** is reachable — a real 23 KB spreadsheet, after a
redirect to another host — and was declined anyway. It needs an xlsx reader
the app does not have, and Unusual Whales already serves the same ETF flows
and answered healthy that day on 291 of its 40,000 daily calls. A new
dependency for a redundant fallback is a cost with no return.

**X statements** are wired and dormant. The token's presence cannot be read
from outside a deployment, so the channel is gated: with no bearer token
`x_statements` returns an empty list and the fund cards are unchanged, which
is the state of most deployments. A post joins the card as a STATEMENT — a
claim, never a position — and `/api/hf/config` reports whether the channel
is live.

**The outcome grader** is the real work. Every limitation section since
Phase 2 has carried the line "nothing here is calibrated against outcomes
yet." That line is now false.

The insight that made it possible: **crowding is computed from the CFTC
series and nothing else.** Truncating that series so week W is the newest
row reproduces exactly what the board would have said in week W, with
nothing that arrived later. So three years can be graded even though the
board has stored exactly one week. The four weekly verdicts cannot be
reconstructed — they need short interest, flows and the options tide, none
kept historically — so they are graded only from stored readings, and the
panel says so.

The first reconstruction: 1,303 market-weeks across 194 weeks, 2021-W21 to
2026-W36, of which 51 were crowded.

What the grader refuses to do matters more than what it does:

- **It never scores a verdict right or wrong.** "Hedge funds reduced
  exposure" is a fact about positioning and implies nothing about the market
  next week. Scoring it as a forecast would put a claim in the board's
  mouth. The four questions get a distribution of forward returns beside the
  distribution across all weeks, and no hit rate. A test asserts the words
  "correct", "hit", "accuracy" and "score" appear nowhere in that block.
- **The base rate is always the same market.** A sector that fell all year
  would otherwise make crowding look predictive. With the base rate beside
  it the lift is exactly zero, and a test pins that case.
- **VIX is not graded at all.** Its listed funds roll a futures curve, so an
  eight-week return measures the roll rather than the index.

**A random-walk control earned its keep.** Grading the real 1,303-week
history against random prices produced an eight-week crowded reversal share
whose 95% interval excluded the base rate — a finding, on data containing
nothing. The cause is real: crowded weeks arrive in runs and their forward
windows overlap, so a Wilson interval, which assumes independent draws, is
optimistic. The 51 crowded weeks are only 23 episodes; Financials alone is
15 weeks in 4 episodes. The episode count now travels beside every share and
the limitations say plainly that the intervals are optimistic and why.

**Two bugs the first backfill run caught.** The window was built as
`{**market, "series": series[i:]}`, which left the market's original `as_of`
untouched, so 204 reconstructed rows all landed in the same week. And taking
the minimum series depth across all twelve markets cut the S&P's 170 weeks
down to the 69 the Communication Services contract has; each market is now
reconstructed as deep as its own history allows.

39 grader guards, 12 more in the scan suite on the backfill and the close
provider, 17 more source guards, two new routes in the HTTP smoke, and a
browser render of the panel on desktop and phone.

### v4.88 follow-up — two findings on the grader merge, both mine

**A handle could smuggle a query.** The watchlist stored a free-form
`x_query` beside `x_handle`, and the handle was interpolated into it
unvalidated. A handle of `BillAckman OR from:someone_else` produced the
search `from%3ABillAckman+OR+from%3Asomeone_else+…` — printed from the code
path to be sure — and a second account's posts came back filed under the
first manager's own words. A STATEMENT is the strongest thing this board
says about a person, and a watchlist string could forge one.

The free-form query is gone from the data model. `x_handle` must match
`^[A-Za-z0-9_]{1,15}$`, which is X's own handle grammar and admits no
space, colon or `OR`; `hf_sources.x_query_for` composes the search from it
and returns `None` for anything else. `hf_registry.validate` rejects a bad
handle and rejects an `x_query` key outright rather than ignoring it, so an
old watchlist fails loudly instead of quietly dropping a field its author
believed was doing something. The browser editor applies the same rule.

**A failed grade build retried without limit.** The previous fix stopped an
empty result being stored as a finished card. But not storing it left it
stale, and the panel polls every twenty seconds while a build runs, so a
provider outage turned into a continuous loop of full reconstructions. A
failed build now stamps `grades_retry_at` an hour out and staleness returns
false until it passes:

    after a failed build:  stale? False   retry_at 2026-09-07T13:00:00+00:00
    two hours later:       stale? True

The wait is the `hedge.grade.retry_hours` knob and `/api/hf/grades/status`
reports it as `retry_after`. `grades_now()` still builds on demand — the
cooldown holds back the automatic retry, not a person asking for one.

Two guards that had been asserting the old behaviour were updated with the
code, not around it: a scan test that pinned "always stale after a failure",
and two frontend guards still looking for `x_query`.

**One week graded four times.** Verifying the live grader after the merge
turned up a third instance of the session's recurring pattern — a value
correct where it was computed, wrong where it was reused.
`n_crowded_weeks_graded` summed the four per-horizon counts, so a week old
enough for every horizon to reach it counted four times: the status route
read 127 where 33 distinct weeks had been graded. It is now the union of
what the horizons graded, with `n_crowded_weeks` (51) beside it, since "33
graded" means nothing without "out of 51 crowded, from 1,303 reconstructed".
The sum double-counts and no single horizon is a superset — the shorter ones
grade recent weeks the eight-week horizon cannot reach yet — so neither the
sum nor the maximum was available as a shortcut. The field is diagnostics
only and was never rendered, but it was wrong where it was read.
`HF_GRADE_VERSION` 1.0.1.

**Live after all three fixes.** 1,303 reconstructed market-weeks
(2021-W21 → 2026-W36), 51 crowded, 11 markets graded and VIX excluded by
name. Per-horizon episodes 16 / 16 / 16 / 15. Crowding reversed 76% at eight
weeks against a 60% base on 29 graded weeks in 15 episodes, and the
limitations say in words that the interval is optimistic because those
weeks are not independent draws. `x_statements` false — no bearer token on
this deployment — and no `x_query` anywhere in the funds payload.

**And why it survived a live check.** `/api/hf/grades/status` reported the
running module's version rather than the stored card's, so after the deploy
it said 1.0.1 while serving a card built under 1.0.0 whose count still meant
the old thing. Both status routes now report the version of the document
they describe, with `code_version` beside it. `/api/hf/report/status` had
the same shape and got the same fix. The panels were never affected — they
read the card and report endpoints, which carry the stored document's own
version.

One of the three tests written for this was wrong in the way I have been
wrong all session: the grade fixture produces no crowded weeks, so
asserting `graded <= crowded <= market_weeks` compared 0 to 0 to 0 and
passed while carrying nothing. It now injects known counts and pins the
route's pass-through, and dropping the field from the route was confirmed
to fail it.

## v4.89 — Hedge Funds, phase 5A: the four answers, recomputed

Phase 4 shipped a grader that priced 1,303 market-weeks of crowding and
exactly **one** week of the four weekly answers, and the design said the
four could never be reconstructed because they need short interest, flows
and the tide, none of which the board kept.

That was too pessimistic, and checking rather than assuming settled it.
FINRA serves consolidated short interest per settlement back past 2022 and
daily short-volume files over the same span; the OFR carries Form PF
leverage as 53 quarterly points from 2013; and while the sector-ETF endpoint
the board reads daily has no date parameter, `/api/etfs/{ticker}/in-outflow`
takes `start_date` and `end_date`.

**Which answers need what — measured, not assumed.** Removing each optional
input and counting what the verdict was built from gives exposure 5 -> 4,
leverage 3 -> 3, longs 3 -> 3, shorts 5 -> 3. Form PF never enters the
leverage verdict; it is carried as context beside it. So leverage and longs
are decided by the futures report alone and replay to the full depth of the
CFTC series with no other source at all, which is why this delivers a real
record even where every optional history fails.

**The rule.** A question is recomputed for a week only when every input that
decides it today was public that week. Rebuilt from fewer inputs it is a
different answer wearing the same name, and grading it would say nothing
about the answers the board actually publishes. Three things enforce it: a
`REQUIRES` table per question; a refusal of half-filled windows, because the
flat band is drawn from the spread of the input's own history and three
sessions hand `build_verdict` a different band than twenty; and a refusal of
a partial ETF universe, since the live board sums every fund its daily
endpoint returns and summing whichever ones answered is a different total.

The replay calls `hf_pulse.exposure`, `leverage` and `longs_and_shorts` — the
board's own functions. A copy would drift the first time either changed and
would then be grading a board that does not exist; a test asserts the verdict
maths appears nowhere in `hf_replay.py`.

**It reproduces the live board exactly.** Replaying the current week and
comparing against the deployment: leverage RISING/RISING, longs
ADDING/ADDING, 3 inputs each. The first real run replayed 158 weeks,
2023-W35 to 2026-W36, with varied answers rather than one repeated verdict —
leverage 77 RISING / 70 FALLING / 11 MIXED, longs 80 ADDING / 65 REDUCING /
13 MIXED.

**A week-key bug it uncovered in the shipped grader.** The board stamps a
snapshot with the calendar week it ran in; the CFTC report it read is dated
the Tuesday before. Live: board week 2026-W37, `cftc_as_of` 2026-09-01, which
is 2026-W36. Crowding has always been filed under the data week, the stored
verdicts under the build week — so inside one grade card the two layers were
priced from weeks a week apart. Invisible with one stored reading; with 158
replayed weeks beside it, every week would have been mis-priced. `data_week()`
now keys a reading by the data it describes, and a stored week always beats a
replayed one for the same week.

**The daily files are read once and thrown away.** Each FINRA short-volume
file is megabytes and yields one number the verdict reads, so the numbers are
cached one per session and the files are not. The walk is bounded per build
and resumes rather than restarts, so `shorts` reaches further back every week
and the panel reports the depth reached rather than one it has not.

Two of my own fixtures were wrong before the code was: a settlement published
July 27 is not in hand in a week that closed July 26, and the module was right
to refuse it.

hf_replay 36 · hf_scan 92 (23 new) · hf_grade 44 · hf_report 71 · hf_press 53 ·
hf_watch 28 · hf_registry 18 · hf_sources 32 · hf_pulse 48 · UI 153 ·
smoke 156/157 · render check clean on desktop and phone, every header
tooltipped, no ISO week on screen.

## v4.89 — Hedge Funds, phase 5B: the names behind the crowd

The board could say Financials was crowded without naming a stock on the
long side. The short side already named them — `hf_pulse.crowded_shorts`
lists the most crowded single-name shorts out of FINRA, anonymously. This is
the long side, out of the watched managers' own 13Fs, and so attributable.

Four rules keep it honest. An **OPAQUE book is not a view**: multi-strategy
and quant filings show hedging and index exposure, the fund cards already
refuse to read them as conviction, and counting them in a consensus would be
that fiction at scale — in the render fixture Citadel held the largest
position in the sample and was correctly absent from every row. A **put is
not ownership**: puts are listed apart rather than folded in backwards, and
calls are counted but flagged. It **counts what it can see**: only ten
positions per manager are stored, so every label says "among their ten
largest" and never "most owned". And **managers file for different
quarters**, so each row carries a span rather than one date.

The denominator travels with the count — how many were counted, how many
left out as not readable, how many not read yet — because eleven out of
eleven is not eleven out of thirty-two.

`hf_watch.positions()` is kept out of `snapshot()`: that payload goes to the
browser on every load and thirty-two books of position rows would dominate
it. It reaches `hf_scan` through an injected `positions_fn`, so `hf_scan`
still never imports `hf_watch`.

The render check earned its keep twice, both times on my own harness rather
than the product: a server left running from a previous run kept the port
and served stale records, which looked exactly like a counting bug; and a
fixture gave an unmapped name only one holder, which is correctly below the
two-manager floor. Once both were fixed it passed clean on desktop and
phone — opaque manager absent from every row, the put outside the holdings
table, spans spelled out, no ISO date on screen, no header without a
tooltip, zero console errors.

hf_names 30 · hf_scan 97 (5 more) · UI 166.

**A Phase 5A card that did not survive a restart.** `configure` loaded the
stored board, report and grades, and not the stored replay, so every deploy
ignored a card on disk that takes minutes to rebuild and rebuilt it. Found
by checking the live board after the merge: `available: false, refreshing:
true` with a good card sitting in the data directory. The grader never
noticed because `replayed_readings` falls back to the file — the expensive
path was covered and the cheap one was not, which is why the hole survived
review and tests. `_load_replay()` now sits beside the three loaders it was
modelled on, and removing it again fails two of the four new guards.

## v4.90 — Hedge Funds, phase 6: it reaches out

The board stops being only a page you visit. `hf_alert.py` decides what is
worth a notification; the app's existing push (ntfy, already configured on
the deployment) delivers it.

The module is mostly rules about NOT sending, because a board that pushes
too often is a board whose notifications get muted. It fires on a change and
never on a state, comparing against the state at the last alert rather than
last week's board. It never sends the same event twice, keying on the event
rather than the moment it was noticed. The first run records what it finds
and stays silent, so switching alerts on does not deliver a backlog — and
everything seen is remembered whether or not it was sent, so a held alert
never arrives later dressed as new. A quiet week sends nothing and the panel
says that is correct. The batch is checked against the attribution rule and
refused entirely if an anonymous row ever carried a fund name. Dates are
spelled out with their lag: "Filed September 4, 2026 — 3 days ago", and one
day reads as "yesterday".

**Two bugs the render check caught, both mine, both about claiming something
had happened when it had not.** The panel said push was set up when it was
not, because the sender is a lambda that exists either way — and worse,
alerts were recorded as delivered when nothing had gone anywhere, which
would have consumed the events that should have fired once push was on.
`push_ready()` now asks instead of inferring and a sender reports whether it
actually delivered. And `push_ready_fn=_push_configured` named a function
defined 1,600 lines further down the file in a block that runs at import, so
the wiring raised, the try caught it, and every hedge route answered 503.
One line in the server log said exactly that.

hf_alert 37 · hf_scan 120 (23 more) · UI 182 · render check clean on desktop
and phone, every header tooltipped, no ISO date, no console errors.

## v4.91 — the render checks move into the repo, and find two things

Migration step 3 from the architecture audit, taken first because it protects
every step after it.

`verify_frontend.js` loads every file and mounts the app, but it never runs a
component's render body. Six real defects have lived in that gap — the panel
that was blank because `apiFetch` returns a `Response` nobody unwrapped, the
sector table of dashes, the caveat that rendered only in the empty branch,
the alerts panel that said push was configured when it was not, the
import-time `NameError` that took every hedge route to 503. Each was caught
by a browser harness that lived in a scratchpad and ran when I remembered.

`test_hf_render.py` is that harness, in the repo. It boots the real server on
a free port against a store seeded from the same offline fixtures the rest of
the suite uses, draws the tab in Chromium, and asserts seven things: the
Pulse panel and its sections draw; an OPAQUE book never reaches a consensus
row; every header carries a tooltip; no ISO date reaches the screen; the
weekly report draws; it draws on a phone without scrolling sideways; and no
JavaScript error occurs. React and React-DOM are served from
`fixtures/vendor`, **verified byte-identical to the SRI hashes pinned in
`index.html`** — so the browser runs exactly what production runs and CI
never depends on a CDN being up. Without Playwright or Chromium it SKIPS
rather than fails; CI installs both, which is what turns the skip into a
check.

**It failed on its first run, twice, on rules that have been standing since
Phase 1.**

*Nine headers carried no tooltip* — "What changed since last week", the
Sector, Market, Symbol and Name columns, and the four question columns in the
history table. Fixed, along with the ones the Pulse panel does not reach:
Form, Lines, Notes, Manager, Filed as. Four new tooltips were written for
them; every `<th>`, `<h4>` and `<h5>` on the tab now carries one.

*An ISO week reached the screen.* `hfWeekLabel` — which turns `2026-W36`
into "Week of August 31, 2026" — existed and was used in exactly one place
out of thirteen. The other twelve printed the record key: the Pulse header,
the report header, both history tables, the compare panel's heading, status
line, column headers and mobile row labels, and both week pickers. All now go
through the label.

Two smaller things the same run surfaced. The seed built an EMPTY board under
CI's `JERRY_NO_NET=1`, which every content check would have passed — the flag
is now lifted for the seed (the fake transport is the offline guarantee) and
restored immediately, with the server still getting `JERRY_NO_NET=1` in its
own environment, and a new assertion fails if no reading reaches the panel.
And the `test_hf_ui.js` guard for this rule pinned the label's exact wording,
so it broke when the wording changed while the rule was still kept; it now
checks the wiring instead.

`test_time_travel.py` skips this module: the server runs in a separate
process, so a shifted clock never reaches the code under test and the run
would spend two minutes of browser time proving nothing.


## v4.91 — the raw observation log, and a stamp on every stored document

Migration steps 4 and 5.

**Step 4 — `hf_obs.py`.** Everything durable in the hedge layer was DERIVED.
`hf/pulse/{week}.json` is a finished board, and the numbers that produced it
were thrown away the moment it was written. That has a measured cost: a
change to how confidence is computed cannot be applied to history because
there is nothing left to recompute it from; `hf_replay` exists only to work
around that and only reaches back where a provider keeps an archive of its
own; and `gather_shvol_history` re-downloads FINRA daily files the board
already read and discarded.

So: one JSON object per line, appended, never edited, in monthly files under
`hf/obs/YYYY-MM.jsonl`. Every line carries both dates (`as_of` — what it
describes; `public_on` — when it could first be read), its evidence class,
its units, the engine that wrote it, and a `schema` stamp. The attribution
rule is enforced at the point of record: an anonymous class that names a fund
RAISES rather than writing a line, because a bad line in an append-only log
cannot be taken back. There is no zero-fill — a provider that returned
nothing writes a HEALTH line saying so, which is a different fact from a
reading of zero.

A build now writes ~72 lines against the offline fixtures: five CFTC figures
per market (both legs and open interest as well as net and gross, because a
net that did not move can hide two legs that did), market-wide and per-sector
short interest, the short share of volume, both Form PF series, ETF creations
per sector, sector tide, each prime-broker claim, and one health line per
provider per attempt. `gather()` now returns `_health` beside `_failed`: the
same attempt in a shape a query can use, which is what step 6 will read.

Nothing reads the log yet. That is deliberate — it changes no answer on the
page, and the daily pulse and source-health views are only worth building on
a record that already has depth. Writing it can never cost a build: the
append is wrapped, and a board that was gathered and answered is worth
keeping even if the disk refused the record of it.

**Step 5 — the stamps.** Seven kinds of document are persisted here and they
carried between one and zero version stamps each. `hf_report.normalize`
exists because an older stored shape had to be reinterpreted, and it detects
the version by the PRESENCE OF A FIELD rather than by a stamp — its own
comment says so.

Every writer now stamps `doc`, `doc_schema`, `doc_engine` and `created_at`;
every reader now checks. An UNSTAMPED document is accepted, because every
file on disk today is unstamped and refusing it would throw away history to
enforce a rule about the future. A document stamped with a schema this build
does not know is REFUSED rather than reinterpreted — that is the case where
guessing has actually gone wrong.

24 new guards in `test_hf_obs.py`. Mutating the two load-bearing lines — the
append call and the accept check — fails five of them.

## v4.92 — reading the log back, and four things the audit asked for

Migration steps 6, 7, 8, 9, 10 and 11.

**Step 6 — `hf_health.py`, source health as a query.** There was no
per-provider record of last success, last failure, expected cadence or
staleness. `gather()` collected free-text failure strings and the board
showed them as "sources that had nothing this week" — which reads the same
whether a provider is down, has never been configured, or genuinely had
nothing new to say. The third is a NORMAL, frequent answer for a source that
publishes twice a month.

Five states, and the distinctions are the point. WORKING: it answered and its
newest reading is current for how often it publishes. STALE: it answers, but
keeps handing back the same old period — the failure that is invisible unless
both dates are compared. NOT ANSWERING, with how long since it last did. NOT
CONFIGURED: no key, which is a decision rather than a fault and must never be
reported as a breakage. NOT CHECKED, which is not "fine".

Every cadence in the table is the provider's own published schedule with its
source in a comment, not a guess, and the grace period is what separates "has
not published yet" from "has stopped publishing" — a report due Friday is not
late on Friday morning. The module is PURE: it is handed records and a moment.
It is a query over the log rather than a structure kept beside it, because a
parallel structure has to be updated in the same places the readings are
written, and the failure mode of that is a health panel that is confidently
out of date.

`gather()` also now marks the two Unusual Whales channels AUTH_MISSING rather
than UNAVAILABLE when no key is configured.

**Step 9 — the day-by-day record.** Two of the board's inputs move every day
and were only ever seen at the moment a weekly build happened to look. `daily()`
reads them back out of the log — one point per date a reading DESCRIBES, not
per time it was read, because a source read twice in a day said the same thing
twice and counting it twice would invent a trend. A prime-broker claim carries
no `as_of` by design ("last week" names no day) and is kept out of a day view
rather than given an invented date. Every answer states its own depth: "the
record is less than two days old", "reaches back 6 days, not 14". The log
began on the deploy that shipped it, and a short history there is a young
record rather than a broken one.

**Step 7 — the alert layer gets its own clock.** `check_alerts` had exactly
one caller: the pulse worker, gated by a twelve-hour staleness check. The
EDGAR sweep runs every six hours, so a SCHEDULE 13D already in hand could wait
half a day for a clock it has nothing to do with — a mismatch of clocks, not a
tuning problem. `alerts_check()` is now the public entry point; `hf_watch`
calls it through an injected `after_sweep_fn` (never an import — that
dependency stays one-way), and `/api/hf/alerts/check` makes it look on demand.
A listener that throws cannot mark a successful sweep as failed.

**Step 8 — "independent" becomes "corroborating".** Independence is a
statistical claim the code does not establish: ETF creations, the short-volume
share, the CFTC futures position and a Goldman note can all be four views of
the SAME liquidation. What the count measures is how many separate KINDS of
evidence point the same way, which is real and useful and is not independence.
The maths is untouched — a guard proves LOW / MODERATE / HIGH still fall where
they did, and that a supporting input still cannot create a verdict alone.

**Steps 10 and 11 — one small file for two problems.** The board is a
measurement and the latest read wins, so a week was overwritten roughly
fourteen times and only the last survived: a Monday reading that reversed by
Thursday left no trace. And `history()` opened every stored week's full 62.8 KB
board to keep five fields — `build_grades` calls `history(400)`, so a mature
store meant parsing ~25 MB to extract a couple of thousand values, on every
grade build.

`hf/pulse/index.jsonl` answers both: one appended line per BUILD with exactly
the fields a summary needs. Every revision is kept because nothing is ever
rewritten, and reading it is one small file instead of four hundred large ones.
The full boards stay exactly where they were, in the shape every existing
reader expects. `revisions(week)` is the new view. A store written before the
index falls back to the old scan for the weeks it does not cover, and
`/api/hf/pulse/reindex` fills it in. The index rows carry their own schema
stamp and are checked where they are read.

**Not done, and why.** Step 13 (calibrated confidence) needs steps 4 and 9 to
have run for a while — the log is one deploy old, and calibrating on it today
would be a confident number computed from nothing. Step 14 (splitting
`tab-hedge.jsx`) the audit explicitly recommends against at 2,025 lines; the
threshold it set was ~3,000.

**Step 12 — `hf_routes.py`.** `options_dashboard.py` is 12,000 lines and its
request handler is one long `if parsed.path == ...` chain. The hedge layer had
grown to thirty-four branches inside it, so a change to a hedge route meant
editing the file that also serves the chart, the journal, the scanner and the
broker. A blast-radius problem, not a load one.

The split is deliberately shallow. `hf_routes.handle(section, qs)` answers one
question — what body and status — and knows nothing about HTTP; a guard asserts
that `self.`, `_send_json`, `no_store` and `send_header` appear nowhere in it.
The handler keeps the socket, headers, cache directive and log line, and is now
nine lines where it was 143. Nine engine modules that were imported into the
dashboard only so the handler could reach them are gone from it.

The routes can now be tested by calling a function, and `test_hf_obs` does:
eighteen sections answer with a document and a 200, an undeclared section is a
404 rather than a crash, and a route that needs an argument says so rather than
guessing.

## v4.92a — the health panel could never report STALE

Found by looking at the live board an hour after the merge, not by a test.

`/api/hf/health` came back "7 of 7 sources are working" with **no newest date
on any row**. `source_health()` passed `metric=OBS.HEALTH` to the log query, so
`hf_health.assess` received only the "did it answer?" lines and none of the
readings. `newest_as_of` was therefore always None, and — the part that
matters — so was `hours_since_data`, which is what the staleness comparison
gates on:

```python
if stale_after and age is not None and age > stale_after:
```

With `age` permanently None, **the STALE branch was unreachable in
production**. The one state the module exists for — "it answers every time,
but the period it hands back stopped moving" — could not be reached, while the
panel said everything was fine. That is precisely the silent degradation the
audit's finding B6 was about, reintroduced by the code written to fix it.

The pure module was correct. The wiring around it threw half the record away.
Seven of this project's bugs now share that shape: a value right where it was
computed, wrong where it was reused, across a boundary.

The unit tests passed because they call `HL.assess` directly and hand it both
kinds of line. Two new guards go through `SC.source_health()` instead — one
asserts every row carries a newest date and a computable age, the other
freezes a source's `as_of` in the past and requires STALE to come back out of
the real wiring. Both fail against the old query.

## v4.92b — four different things stop pretending to be one

The Sold Into Strength board refused all fourteen of Tuesday's candidates with
the same sentence: **"no chain or no bars"**. That one message covered four
situations, two of them completely ordinary and two of them faults:

| What happened | Ordinary? |
|---|---|
| This stock has no option expiring in the window | **Yes** — most stocks list options only on Fridays |
| The chain was read and priced, no call sits above the price | **Yes** |
| The options feed did not answer, or raised | No — a fault |
| Price history is missing, failed, or was never wired up | No — a fault |

And the headline said *"Names have run, but no same-day call on them clears the
floors"* whatever had happened — including when the true answer was "it is
Tuesday" or "the data never arrived".

This is the same blindness the architecture audit's B6 named on the hedge side
and that v4.92a had just fixed there: **a source that returns nothing is
indistinguishable from a quiet market**. The log already records an earlier
round of it on this same board (v3.x, "no chain came back for X when the
broker is genuinely connected"). It keeps coming back because collapsing an
empty answer and a failed one into `if not x` is the shortest thing to write.

Now:

- `get_option_chain` returning `None` means the provider **did not answer** —
  a stock with no option in the window comes back as a chain with no
  expirations in it, which is a different branch with a different sentence.
  `_chain_expiries` reads both payload shapes (the Schwab normalizer fills
  `expirations`; other providers fill only `chains`) so an empty answer always
  means empty, never "arrived in the other shape".
- `_bars_with_reason` splits the three causes behind a bare `None`: not wired
  up, raised, or answered with nothing.
- A new `expiry` gate carries the ordinary case, worded as the calendar rather
  than a failure, with the date spelled out — *"no options on this name expire
  on September 9, 2026"*.
- `_why_nothing` picks the headline: a data fault **leads**, because it is the
  only one that means something is wrong; otherwise the calendar, the floors,
  or "nothing ran", each in its own words.

Both tooltips now explain the difference where the reader hovers.

Sixteen new guards. Three of them fail if the collapsed message is put back,
and the JS guards pin the RULE — the reasons are separated, the fault leads —
rather than any sentence, so rewording stays free.

Two things the tests taught me while writing them, both worth keeping:
`configure()` ASSIGNS every global, so calling it twice to change one knob
silently wipes the board getter — the test helper now takes everything in one
call. And a name with no bars at all never becomes a candidate, so the case
that actually reaches the refusal is a CACHED sigma with the bars provider
failing later; the test models that rather than the impossible one.

## v4.92c — the health panel's first false alarm was its own threshold

Checking the live board the morning after v4.92a shipped: the STALE branch now
reaches, which is what the fix was for — and the first thing it said was
**"Answering, but out of date: Form PF leverage, via the Treasury's OFR."**

It was wrong, and it was wrong in my model rather than in the data.

Verified before blaming anything: the OFR fetch succeeded (health line OK) and
returned March 31 as the newest `as_of` across all five of its series. So the
provider is working and genuinely has nothing newer. Form PF is quarterly AND
reaches the OFR about five months later, so on September 9 a March 31 reading
was **162 days old and completely current** — and it legitimately ages to ~244
days before the June 30 quarter lands in late November.

The threshold was `every_hours + grace_hours` = 91 + 61 = **152 days**. That
number conflated two quantities that are not the same thing:

| | answers |
|---|---|
| `every_hours` | how often a NEW reading arrives — the period it covers |
| `lag_hours` | how far BEHIND that period a reading already is when it arrives |
| `grace_hours` | how much later than that before it is worth saying |

I had folded part of the publication lag into the grace. That works while the
lag is small relative to the period (CFTC: 3 days against 7) and fails badly
where the lag dwarfs it (Form PF: 150 days against 91).

`lag_hours` is now its own declared number for every source, and staleness is
`every + lag + grace`:

| source | period | lag | grace | stale after |
|---|---|---|---|---|
| CFTC Traders in Financial Futures | 7d | 3d | 3d | 13d |
| FINRA short interest | 15d | 12d | 7d | 34d |
| FINRA daily short volume | 1d | 1d | 4d | 6d |
| Form PF via the OFR | 91d | 150d | 30d | 271d |
| Sector ETF creations | 1d | 1d | 4d | 6d |
| Sector options tide | 1d | 1d | 4d | 6d |
| Prime broker notes | 7d | 1d | 7d | 15d |

Every live reading now sits inside its window, Form PF at 162 days against 271.

Three new guards: a source months behind BY DESIGN is not stale (at 162 days
and again at the 244-day worst case), a Form PF reading two years old still IS
stale so the wider window has not swallowed a real freeze, and every source
must declare a lag apart from its grace. Dropping the lag term again fails the
first.

**A false alarm on a working source is not a small bug in a health panel.** It
is the failure that teaches a reader to stop looking at it — the same reason
the panel refuses to say "fine" about a source it has never checked.

## v5.00 — an upgrade is worth the most in the first minutes, and the feed was a day behind

On the morning of 2026-09-11 D.A. Davidson raised its PLTR target to $250.
The stock moved pre-market on it. At 8:19 AM ET the "Recent analyst updates"
table on the Analyze tab still ended with the firm's 8/04 row ($175 → $200).
The only per-firm feed was Yahoo's `upgrades_downgrades`, fetched once per
ticker, cached for 30 minutes, and Yahoo had not posted the note. Unusual
Whales and TipRanks both had it.

Three things were wrong at once, and one fix does not cover them:

| where | before | now |
|---|---|---|
| the per-stock card | Yahoo only, 30-minute cache, fetched once | Unusual Whales row first, Yahoo fills in; the card re-asks every 2 minutes |
| the Watchlist analyst board | one 600-ticker Yahoo sweep at 8 AM | plus one market-wide UW call every 2 minutes, 4 AM to 8 PM ET, folded into the same board |
| the push | the 8 AM summary | a new upgrade, downgrade, initiation or target change on a watchlist name, once, within two minutes |

**Merging, not replacing.** Yahoo still knows things UW does not: the prior
rating on an upgrade, the firm's own rating wording ("Outperform" rather than
"buy"), and the prior target. `merge_history` keeps one row per (day, firm)
across the two feeds — "DA Davidson", "D.A. Davidson" and "D.A. Davidson &
Co" are one firm — with the UW row as the base and Yahoo's fields filled in.
Where the feeds disagree about the action, the one that saw the rating move
outranks the one that only saw the target move.

**The prior target is derived, and says so.** UW rows carry the new target
only. The prior is the same firm's next-older note on the same ticker (the
board's rows when the tape window has none), labelled `prior_target_source`.
Deutsche Bank's $200 can never become D.A. Davidson's prior. When there is no
earlier note the prior is blank, not a guess: a figure on a trading screen is
read as a quote.

**The sweep must not wipe the fast lane.** The 8 AM sweep used to assign the
board outright. A row that printed at 10:40 and reached the board at 10:42 is
exactly the row Yahoo has not caught up to, and the next sweep read Yahoo.
Now the sweep merges, and a guard runs the real `_scan_worker` against a
board the fast lane populated to prove the row survives — and that when Yahoo
does catch up the board still has one row for it, with the minute it printed.

**The clock is New York's.** UW stamps rows in UTC; a note at 02:30 UTC on
the 12th printed at 10:30 PM on the 11th and belongs to the 11th. Rows now
carry `time_et`, and the card's date column shows it — the difference between
a row and a trade.

**Honest about what this fixes.** UW's own stamp on the D.A. Davidson note is
11:28 AM ET, so even this leg would not have shown it at 8:19 that day;
TipRanks had it at roughly 4:50 AM. TipRanks is not wired in (no API key in
the stack). The fast lane is the best available leg, not a guarantee of
first print.

27 guards in `test_analyst_uw.py`, every fixture row shaped like a row the
live UW endpoint returned on 2026-09-13.

## v5.01 — Focus: the frame gives the tool the screen

Jerry: "Make this comfortable to view and navigate all day long. I still feel
like it has a lot to go to be comparable to a Bloomberg or a Koyfin."

Measured first, at 1900×1200 with the harness's production-sized stubs:

| band | height |
|---|---|
| app bar | 34 |
| regime line + ten charts (5×2) | 15 + 178 |
| context strip (gamma · catalysts · rotation) | 50 |
| opportunities ribbon | 28 |
| four navigation rows | 100 |
| **frame before the workspace** | **449** |
| workspace | 649 of 1200 |

Everything in that frame earns a glance. None of it earns half the window
for eight hours. Bloomberg and Koyfin both keep the permanent header to one
strip and give the rest to whatever you are working in.

**Focus** is an opt-in, remembered switch (the ⊟ button in the app bar, or
`F`). With it on, the ten instruments become one row of ten numbers with
their day change, the context strip folds, and the posture card keeps its
verdict and score and folds its lists. Nothing leaves the app; the full
frame is one keypress away.

| | default | focus |
|---|---|---|
| frame before the workspace | 449 | 251 |
| workspace at 1200 tall | 649 | 847 |

The default is untouched and the guard measures it first: focus must be off
on a fresh browser, and must gain the workspace at least 140px — measured
198, the floor in the gap.

**Empty daily rails.** On a screen wide enough for the four rails, the two
DAILY rails are empty for the whole of pre-market — the hours this
dashboard is read hardest — and each held 190px to say "No names at the
daily high yet". Empty, they are now a 30px label on its side, and the
frame between them takes the width back (at 2560 wide: 1772 → 2092). The
rail reopens the moment a name touches its high. The 52-week rails are
untouched: they are rarely empty and never on a schedule.

The component reports its emptiness as a class on `<body>`; the CSS does
the width arithmetic beside the full-rail arithmetic it mirrors, because
the frame is not the rail's to size.

Both guards run in the browser (`test_frame_render.py`); nine more pin the
rules (`test_ui_frame.js`).

Review caught four holes the same day, all fixed before merge: a rail was
"empty" before its feed had answered (every load collapsed both rails and
snapped the frame open a second later); the Focus button showed from 901 to
1080px where none of its rules applied; ten tiles across at 1081px were 65px
each with the price clipped (five columns in two compact rows below 1601px
now); and Ctrl+F toggled focus on the way to the browser's Find. Guards for
each, plus a third browser measurement at 1300×1000.

## v5.02 — four ways a note could print and never reach Jerry

Review of the fast lane (v5.00) found four, all in the path between a note
printing and a push arriving:

1. **The scheduler stopped polling while it waited for the 8 AM sweep.** The
   loop that runs the fast lane also waits — up to fifteen minutes, in
   fifteen-second sleeps — for the morning sweep to finish before pushing
   the summary. No two-minute polls ran inside that wait: 8:00 to 8:15, the
   quarter hour before the open. The wait now ticks the fast lane.
2. **A firm that acted twice in a day showed only the first note.** Rows
   are keyed by (ticker, firm, day); a 9:31 target and an 11:10 revision
   collided and the later one was dropped. A later fast-lane row that
   changes the target or the action now replaces the earlier one on the
   board and is pushed as its own note.
3. **The D.A. Davidson case scored as a reiteration.** UW calls a target
   revision "maintained"; the class becomes a target change only when the
   prior is known. The firm's earlier note was five weeks old — outside the
   two-day tape and outside the board, which keeps only recent rows — so
   the row had no prior, scored as a reiteration, and was never pushed.
   For watchlist names the fast lane now asks UW for that ticker's own
   history (capped per poll; the client caches it two minutes) and takes
   the prior the client derives across it.
4. **A failed push was marked sent forever.** The production sender
   swallowed provider errors and returned nothing, so the key went into
   the pushed set regardless. The sender now returns whether a provider
   accepted the note, and only True marks it sent; every fast-lane row on
   the board is a candidate on every poll, so the retry happens.

Six guards in `test_analyst_uw.py`, including one that reads the
scheduler's source to prove the wait loop ticks.

## v5.03 — one row of navigation, and a floor under the type

Jerry: "Do the single-row navigation and the contrast pass too."

**One row.** Four navigation rows (Workspace, Scan, Research, Connected)
were 100px of the workspace column on every destination. Now one row of
29px: the four group names on the left, the OPEN group's tools on the
right. The open group follows the active tab, so the tools beside you are
always the ones next to where you are; clicking another group name shows
its tools without leaving the page, and a dot on the group you are actually
in says where home is. Nothing is behind a menu — any tool is at most two
clicks from any page — and `[` / `]` still cycle every tab in order. The
workspace at 1900×1200 grows 649 → 720 (and with Focus on, 847 → 918).

A guard that had pinned the sidebar's gain as "at least 60px" was pinning
the four-row shape; it now asks for the bar's own height, whatever that is.

**The type floor.** "Contrast pass" turned out to be the wrong name: every
tier already cleared AA on every surface (guarded since v4.9x). What
strained was SIZE. A probe listing every visible text element under 10.5px
band by band found eight- and nine-pixel uppercase mono captions in the
posture card (`LIVE` at 8.5px, `IV RANK` at 9), the context strip, the
ribbon, the sidebar and the card chrome. On a desktop nothing with its own
text is under 10px now, and the captions read all day are 10.5. Phones keep
their sizes: their floors were measured separately and a bigger caption
there costs a stock card its row. The block is the last in the stylesheet
on purpose — the first draft sat before `.secnav-lbl` and lost to it.

The two quiet colour tiers are lifted a notch too (dark `--fg-3` 0.70 →
0.73, `--fg-4` 0.65 → 0.68); the ladder and AA guards still pass.

Guards: the navigation is ≤44px with four group names and the open group's
tools; nothing a person reads in the frame is under 10px (the failure
lists the offenders by band, class and size).

## v5.04 — the type floor on the phone

Jerry: "Now do the same type floor on the phone."

Measured first, the same way: the probe at 440×956 on the Trade and
Watchlist tabs listed the desktop's classes again (on a phone the market
band mounts in the workspace, and the sidebar is a drawer that still
renders) plus two of the phone's own — the tile's points-change
(`.mko-pts`, 9.5px) and the "Jump to" label (`.secnav-lbl-sm`, 9.5px).

The desktop gate came off the floor block and the two joined it. Before
that was allowed to stand, every phone floor in `test_frame_render.py`
ran again with the new sizes: the Watchlist still opens on its stocks,
the filter row is still two lines, the landscape phone still has no
sidebar, the jump picker still opens — 20/20. A phone guard now mirrors
the desktop one: nothing with its own text under 10px, chart tick labels
inside `<svg>` excepted (axis annotations, not captions).

`UI_FRAME.md` §15 said "phones keep their sizes on purpose"; that was the
cautious order of operations, not a verdict, and it is corrected there.

## v5.10 — which strike is worth selling

Jerry, on the weekly selling panel: "Those Worst Low ($429.95) and Best
High ($762.00) are extreme. For weekly option selling, they feel extreme.
Come up with a better formula or algorithm to have better targets. Don't
just say 20 delta out." Plus: the day-of-week line was cut off, the
open-interest chart had calls and puts mirrored the wrong way round, and
the busiest strikes could only be found by scrolling the bars.

### What was wrong with the old targets

Two numbers, both bad for the job. The lookback's **worst weekly low** and
**best weekly high** are the two most extreme things the stock ever did —
a crash and a melt-up. On DELL they were −18.0% and +45.4%: $429.95 and
$762.00 against a $569.84 price. Nothing is sold off levels like that. A
**0.20 delta** rule has the opposite failure: one number from one model,
blind to what this particular stock does, blind to whether the strike can
be filled, and blind to whether the premium is worth the risk at all.

### The engine — `weekly_sell.py`

Four steps, all reproducible from their inputs.

1. **Horizon.** Risk is measured over the **trading sessions between now
   and the expiry on screen**, not a calendar week. A Monday sale of a
   Friday option carries five sessions; a Thursday sale carries two.
   Holidays are counted out through the existing market calendar.

2. **What this stock actually does.** Every k-session window in the daily
   history is replayed: worst travel down, worst travel up, and where it
   **closed**. On DELL that is 255 matched 5-session windows. Touching a
   level and finishing beyond it are kept apart on purpose — the first is
   the scare, the second is what assigns you.

3. **What the market is charging.** The same band from the chain's own
   implied volatility at the same odds. The engine keeps whichever leg is
   more cautious, each side independently, and the panel says which one it
   used.

4. **Which strike pays for the risk.** Every strike on the live chain is
   scored, led by **expected value on that real distribution**: the credit,
   minus the average loss across every window that finished through the
   strike, per dollar of collateral, annualized. Income, assignment odds,
   fill quality and the cushion against the market's own priced move
   follow. Liquidity is a hard gate as well as a score, because a strike
   that cannot be filled is not a trade.

A strike qualifies only when **both** assignment reads clear 15% — this
stock's own history and the option market's implied odds — and both are
printed beside the strike, so a refusal always names a number the reader
can see. When nothing clears, the panel says so and shows the best strike
at the looser 25% line, labelled as the compromise.

On the live DELL chain for 09/18: sell zone **below $519.79 / above
$629.39** (against the old $429.95 / $762.00), put **$520** at $3.92 —
assigned 9% on history, 14% on the market's own odds, 54% a year on the
cash, +35% a year after the losses — and call **$630** whose edge is
**−87% a year**: DELL ran through it too often for the premium to pay for
the upside given up. That is a real answer the old panel could not give.

### Three calibrations the build changed

- A **10% touch floor** excluded every DELL strike. Assignment, not
  touching, is what costs money, so the gate moved to where price
  **closed**.
- A **percentage-only spread gate** threw away the cheap far-OTM strikes
  the engine wants. A two-cent market on a ten-cent option is a normal
  fill, so the gate is the wider of the percentage and an absolute
  tolerance.
- A **nickel** minimum credit is a real trade on a $12 stock and a
  rounding error on a $600 one. The credit must also clear 0.10% of the
  collateral, and an income term now breaks ties that expected value
  alone cannot — without it the ranking drifted to the safest, emptiest,
  most worthless strike on the board.

### The rest

- The **day-of-week line** was `nowrap` above 1100px while living in one
  column of a three-column card, so "weekly HIGH already in: 100%" ran off
  the end. It wraps now, and its labels are shorter.
- The **open-interest chart** draws calls left and puts right, the way
  every option chain is laid out, with the strikes down the middle.
- A strip above the chart names the **heaviest open interest and heaviest
  volume** on each side, so "where is the action" needs no scrolling.
- One **plain-English sentence** carries the whole recommendation without
  a hover, and the strike Jerry picked himself is measured on exactly the
  same numbers beside the engine's.

Guards: 65 in `test_weekly_sell.py` (the percentile means what it says, a
touch band is wider than a finish band, expected value re-added by hand on
three windows, every gate fires, a relaxed pick is never presented as a
clean one), seven render checks that drive the real engine through the
real panel, and thirteen static checks in `test_ui_frame.js`.

## v5.11 — one way into the shortcuts, and a clock that leads with the market

Three small things Jerry asked for, all in the top app bar.

**Two controls for one sheet.** The bar's "?" and the status line's
"Shortcuts" both called `setHelpOpen(true)`. The "?" is gone; the status
line keeps it, where it already sits beside Search, and the `?` key still
opens the sheet from anywhere.

**The market state leads, and closed is red.** The clock read
`date · time · state`, with the state last and grey. Grey reads as
"nothing to report", and whether the market is shut is the one thing on
that bar you act on. It now reads `● Markets Closed │ Sun SEP 13, 3:08:24
PM ET`: state first, dot and label sharing one colour — red shut, green
during the regular session, amber either side of it. The green tell moved
off the time and onto the state pill, which is the thing it was
describing; `.ab-time` had no markup left and was removed with it. The
row's `align-items` went from `baseline` to `center`, or the dot and the
new divider would have sat below the text's centre line.

**The date lost its year.** "Sun, September 13, 2026 3:08:24 PM ET" spent
the width on its least useful part. It is "Sun SEP 13, 3:08:24 PM ET" now
— built from `formatToParts` so the month is short and capitalised
without depending on a locale's spelling. The seconds stay, because the
clock beside the Schwab badge has them and two clocks that disagree are
worse than one.

Guards: nine static checks in `test_ui_frame.js` (163 total) and three
render checks that read the drawn bar — the children in order, the label
and the dot agreeing on a colour, a shut market carrying the red class,
the date matching `Sun SEP 13, 3:08:24 PM ET` with no year in it, and no
"?" left in the bar's icon row.

## v5.12 — four corrections, one of them a card that stopped short

**One signal in the clock.** v5.11 coloured the dot *and* the label. Jerry:
"Keep the label light grey, only the dot red. Make the dot 1pt larger."
Two ways of saying one thing is one too many, so the label is back to
`--fg-2` and the dot is 8px, because it is now the whole signal. Green
during the regular session, amber either side, red shut — all on the dot.

**A sun at 11:15 PM.** The pill's glyph only ever read the weather code,
so a clear night drew a sun. Open-Meteo sends `is_day`; the request asks
for it now and the three glyphs with a sun in them swap after dark: clear
and mostly-clear become a moon, partly-cloudy drops to a cloud. Rain, snow
and storms look the same at midnight, so they are untouched. A response
without the field falls back to the hour the API itself reported —
`timezone=auto` makes that hour local to the place on screen, not to the
browser — and an unreadable stamp returns null rather than a guess.

**"This week" was shaded like an earnings week.** Every past earnings week
gets an amber column. So did the week in progress, which is the one column
that is *not* an earnings week. It now has its own token, `--now`, a blue
deliberately outside the three hues already spoken for: green is up, red is
down, amber is earnings. The legend swatch moved with it.

**The returns card stopped ~200px short of its own bottom.** Measured
before touching anything: the Weekly Returns History card was 665px tall
with its chart ending at 468 — **197px of dead card** — while the Day of
Week card beside it ran to 646 of 665. That is the empty space Jerry saw.

What fills it is the four things fifteen weeks of OHLC say that the bars
themselves do not, chosen to avoid repeating the median row above the chart
or the weekday card beside it:

- **Weeks closed green**, with the current run. Grind or chop.
- **Typical week range**, with the widest and tightest. The room a strike
  has to survive, which is not the distance to where price closed.
- **Range trend** — the last four weeks' average range against every week
  before them. Widening ranges breach strikes that used to be safe.
  Under eight weeks there is no "before", and the tile says so.
- **Weekend gap** — Monday's open against Friday's close. The move a
  position takes before you can do anything about it. `open_return` is 0
  by construction in Monday-open mode, so the tile detects that and shows
  the widest week instead of a row of zeros dressed up as a finding.

Under them, a strip of one bar per week — range by height, close direction
by colour, average as a dashed line. The bars above are positioned by
*return*, which makes comparing *spans* across weeks hard; this isolates
the span. Every number comes from the same `rows` the chart draws, so the
recap cannot disagree with the bars above it.

After: 19px of dead card, against 38 in its neighbour. On a phone the
tiles fall to 2×2, nothing clips, nothing is under the 10px floor.

Guards: 175 static checks, four new render checks — the dead space at the
bottom of that card, "this week" and "earnings week" holding different
colours in the legend, the recap's four tiles and its strip, and the phone
laying it out without sideways scroll — and 40 in `test_weather.js`.
Three v5.11 clock guards were rewritten rather than deleted: they pinned
the old rule that the label carried the colour, and the rule changed.

## v5.31 — the pre-market lists read the newest trade

Jerry, with the Live Scanner's Pre-market gainers list at 8:55 AM: "Why is
this stale. It should have the realtime on it. And the percentage should
be dynamic as well." The list had AKAM at $133.91, +21.28%. His sidebar
had it live at $126.37, +14.45%.

Both figures are measured from the same base, AKAM's close of $110.41, so
the price was the stale part. The two paths read different fields:
- **The broker client** picks the regular quote's price or the extended
  one by trade time, whichever printed last. The sidebar uses that.
- **The scanner's pre-market lists** read Schwab's extended price
  unconditionally, and that field held an older print. The newest
  pre-market trade was in the regular quote.

The fix:
- **`schwab_client`** now passes both prints' times on every quote
  (`regular_trade_ms`, `extended_trade_ms`). Before, it kept only the
  chosen one's.
- **`live_scan._premarket_print()`** picks the newer print, as the client
  does, plus one rule a pre-market list needs: the trade must be from
  after 4:00 this morning. A print from last night's after-hours is not a
  pre-market move, and a name that has not traded yet today stays off the
  list. The volume comes from the same print's side. Grading and the
  5-minute ticks use the same price.
- **Pre-market sweeps run every 30 seconds, not 60,** the same as the
  session, so the numbers move while he watches. That costs about 5 more
  broker calls a minute.

Codex (#418), two findings on the first draft, each reproduced as a failing
test first:
- **A crash on a tie.** When both blocks carried the same time, the
  comparison went on to compare volumes, and a missing one raised
  mid-sweep. The pick is now by time only.
- **The lists would have gone intraday after the bell.** A regular trade
  after 9:30 is also "after 4:00", so the pre-market lists would have
  tracked intraday prices all day. Eligible prints are now bounded to 4:00
  until the bell, and the sweep keeps each name's last pre-market print for
  after the open.

Guards:
- Four tests replay his AKAM case: the newer regular print wins over an
  old extended one; a newer extended print still wins; nothing traded
  today means off the list; sweeps every 30 seconds. Three were red before
  the fix.
- A contract test drives the real `SchwabClient.get_quotes` with a
  Schwab-shaped response and asserts both times survive. It was red on the
  old client (`KeyError: 'regular_trade_ms'`).

## v5.30 — the Live Scanner on a phone

Jerry: "Optimize the Live Scanner for my phone too."

Measured first, at his iPhone 16 Pro Max (440x956):
- **The workspace is 408px tall,** and the first alert started 216px down
  it.
- **Each alert was 119px tall,** so about one and a half fit.
- **The ranked lists were 2,167px down,** stacked under the whole feed:
  unreachable in practice.

At 375 only one alert showed at all.

Changes, all phone-only (desktop is unchanged):
- **The header is one row:** "● Live · 7s ago", the sound icon, Check and
  Setups. The kicker and title are dropped, since the nav already says
  "Live Scanner". The alert count moved onto the switch below it.
- **An Alerts | Lists switch** replaces the stacked columns. The lists are
  one tap away, and their ten buttons are one sideways-scrolling row
  instead of four rows.
- **An alert is three short lines:**
  1. ▲/▼, symbol, setup, price and move;
  2. the reason;
  3. time, volume and the setup's record, in small type.

  The LONG/SHORT word gives way to the arrow and the coloured stripe.

After: the header is 38px, the first alert starts 145px down, each alert is
86px, and three fit on his phone. The lists start 145px down after one tap.

Also, at every width: **Check a stock lists fired and live setups first**,
then ones a condition stopped, then idle ones dimmed. The answer is no
longer under eleven "Trigger is not live" rows.

Codex (#417) pointed out that the first draft sorted on the raw trigger.
A switched-off setup, or a pre-market one during the session, whose trigger
happened to read live would jump above the setups that actually explain
things. Each check row now carries one `status` from the server, decided by
eligibility first: fired, live, live_blocked, blocked, idle, session or
off. The screen sorts and colours on that. Proven red first (the old rows
had no status at all).

Caught on the way: `.lv-side` names both the lists column (a section) and
each alert's ▲/▼ badge (a span). The first draft's rule hiding the column
also hid every arrow, and the screenshot showed it. The rule now names the
section, and a static guard keeps it that way.

Guards:
- `test_the_live_scanner_reads_at_a_glance` now asserts at 440:
  - the first alert starts within 160px;
  - an alert is at most 100px tall;
  - the header is at most 50px;
  - one tap on Lists shows the lists within 160px, with the buttons on
    one row and the feed hidden.

  The v5.29 screen measured 216, 119 and 2,167px against those limits.
- The check order is asserted too.
- Two static guards in `test_ui_frame.js`.

## v5.29 — the Live Scanner

Jerry, with three screenshots of an open-source day-trading scanner ("Edge
Scanner": a live alert feed, ranked gainers/losers/volume lists, a setup
editor, a "stock check"): "I would love to add this idea to my app but
make it 100x better."

The original streams 1-minute bars for the 300 most liquid symbols over a
broker WebSocket and leaves the judgement to the user. This version is
built on what the app already has: batch Schwab quotes, the watchlist
board, the push channel and the market calendar. That makes it cheap to
run and lets it cover Jerry's whole watchlist.

### The engine: `live_scan.py`

- **One batch quote per 300 names.** A sweep runs every 30 seconds while
  the market is open and every 60 before it. That is about 5 calls a
  minute for the full ~1,300-name watchlist, against the app's 110-a-minute
  budget. There is no streaming socket and no per-symbol bar fetch.
- **Everything is derived from those quotes plus the board:**
  - the day's high and low, and the gap from yesterday's close;
  - pre-market price and volume;
  - relative volume against the 20-day average, on a U-shaped intraday
    volume curve, so 9:45 is not "3x volume" by arithmetic;
  - 5- and 15-minute moves, and breakouts measured against the previous
    half hour's 5-minute volume, from the scanner's own ticks;
  - yesterday's high and low, from the scanner's own end-of-day record;
  - the 52-week range, from the board.
- **15 triggers:**
  - new high / new low of day;
  - breakout / breakdown on volume;
  - gap up holding / fading, gap down recovering / extending;
  - above yesterday's high / below yesterday's low;
  - new 52-week high / low;
  - fast 5-minute move;
  - volume surge;
  - pre-market mover.

  Each one has its own knobs.
- **Setups are data** (`setups.json`): a trigger, its knobs, six
  conditions (price, average volume, market cap, relative volume, day
  move), a cooldown, and push-to-phone. Validation clamps every number,
  refuses unknown triggers by name, and **refuses a save with nothing
  valid in it**. The first draft wiped every setup when handed a bad list;
  the route smoke caught it.
- **Pushes are capped at 12 an hour** across all setups.

### What makes it better than a feed

1. **Every alert is a sentence:** "Broke above yesterday's high of
   $212.40 on 3.1x normal volume", not a code.
2. **Every alert is graded.** The scanner keeps watching the stock and
   records the move in the alert's direction at 15, 30 and 60 minutes,
   plus the best and worst excursion along the way. Each setup therefore
   carries its own measured record: "followed through 58% of 212, +0.21%
   after 30 minutes", over the last 20 sessions. A setup that does not
   work shows it.
3. **Setup Check** answers "why didn't NVDA alert?". It shows each setup,
   whether its trigger is live, and exactly which condition stopped it, in
   words.
4. **A restart does not re-fire a once-a-day alert.** What already fired
   is rebuilt from the day's alert log.

### The screen: `tab-live.jsx`, Scan › Live Scanner

- **Status line:** live / pre-market / closed, when prices were last
  checked, how many names were quoted, and alerts today.
- **The feed:** filters for All / Long / Short and by setup, with the
  newest alert on top. Each alert shows its side, the symbol (tap to open
  it on Trade), the setup, price, day move, relative volume, the reason,
  and the setup's record.
- **The lists:** gainers, losers, most active, volume surge, 5-minute
  movers, gap up, gap down, and the three pre-market lists, which lead
  before the bell. Names under $5 or 500K shares a day are left out.
- **Setups editor, Check a stock, and an optional beep** for new alerts
  only (off until turned on; remembered per browser).
- **It polls only while the tab is showing,** and on a phone it stacks
  with every row fitting the screen.

Found and fixed while testing:
- **History length.** The breakout reads the last 5 minutes against the
  30 before. The first draft kept exactly 35 minutes of ticks, so the
  oldest was always just gone and the trigger could never fire. It now
  keeps 45, with a guard pinning the arithmetic.
- **"5-minute" moves.** A move is only called 5-minute when the scanner
  has a price from about 5 minutes ago. After a gap in sweeps, a
  10-minute move had been reported as a 5-minute one. Proven red.
- **The bell.** Pre-market ticks are cleared at the open, so the extended
  tape is never mixed into the session's windows.

Codex review (#416), three findings, each proven red first and fixed:
- **Pre-market alerts were graded on the wrong price.** Before the bell
  the regular price is cleared, so a pre-market alert went ungraded until
  9:30 and then every horizon got the opening price. That would have
  corrupted the setup's advertised record. It is now graded on the
  pre-market tape until there is a regular price.
- **A restart mid-session lost yesterday's range.** Today's periodic
  record replaced yesterday's in the one file, so the prior-day setups
  went dark after any deploy. Yesterday now rides along inside today's
  record.
- **The ranking lists defaulted to Gainers before the bell.** The screen
  mounts before the first answer says it is pre-market, so the remembered
  default was the empty regular Gainers list. The default now follows the
  session until the viewer picks a list.

Not in this release:
- **Free-floating, saved window layouts.** The app's layout is fixed and
  phone-first.
- **Replay of a past session.**
- **VWAP triggers.** VWAP needs minute bars, which cost one call per
  symbol.

Guards:
- `test_live_scan.py`: 24 tests with fake quotes and a fake clock. They
  cover every trigger family, conditions, cooldown, once-a-day, restart,
  the prior-day record, pre-market, grading in both directions, rankings,
  setup validation, the wipe refusal, the push cap and the gap-in-sweeps
  rule.
- `test_the_live_scanner_reads_at_a_glance` renders the screen from the
  real engine's output at 1440 and 440, and drives the setups editor and
  Setup Check.
- Six static guards in `test_ui_frame.js`.
- The three routes are in the HTTP smoke test.

## v5.28 — the "best" trade is ranked, not just first

**Jerry: the Worth-selling-today board will now show more call spreads and
iron condors.** Until now it showed a put credit spread on nearly every
row. That was not because put spreads were the best trade. It was because
of the order the code built them in.

In premium-only mode `premium_edge.select_structures` builds its three
defined-risk trades in a fixed order: the put credit spread, then the call
credit spread, then the iron condor. It then set `best` to
`structures[0]`, with no sort in between. The docstring says "Ranking = EV
per unit of tail risk, liquidity-gated". The single-option intents
(covered calls, cash-secured puts) did rank within their side, but
premium-only never ranked across its three structures. So `best` was the
put spread whenever one could be built. `edge_scan` copies `best` into
the scan row, and the board is built from those rows.

- **`best_structure()` picks the winner on the stated objective.** It
  ranks liquid trades before illiquid ones, then the most EV per unit of
  tail risk.
  - Spreads and condors don't store EV per tail. They store its two parts,
    so `_per_tail()` computes `ev_per_share / es5_per_share`, the same
    formula single options use.
  - When the tail is too small to divide by, it falls back to EV / 10,
    as `rank()` always has. For single options the key is identical to
    `rank()`, so covered-call and cash-secured-put picks do not move.
- **`structures` keeps its build order.** The Premium Edge tab lists every
  structure in that order. Only `best` changed.
- **Checked what depended on put-first.** The only consumer of `best` is
  `edge_scan.analyze_symbol`. No test relied on the order.
- **Every structure now stores `ev_per_tail`,** via the same
  `_ev_per_tail()` single options use (Codex, #415). Before this, spreads
  and condors never carried it, so the scan's edge score fell back to raw
  EV and showed it under the "EV/tail-risk" label: 0.149 where the ratio
  was 3.48 on the test chain. **So Premium Edge scores for spreads and
  condors will move, mostly up.** That input is capped at 1.0 and weighs
  14 points; it now measures what its label says.

**Guards, in `test_premium_edge.py`:**
- A chain with rich upside calls (negative skew) must pick the call side
  or the condor. Proven red on the old code, where it picked the put
  spread.
- A chain with rich downside puts still picks the put side.
- The listed order is unchanged.
- Liquidity outranks value.
- The winner carries the ratio it won on. Proven red on the pre-fix
  engine, where the spread's `ev_per_tail` was None.

## v5.27 — Worth selling today says what the trade is

Jerry, on a row reading "GOOGL · 46 ratio · +6.1 · 33% · 27% · 305.00
0.17Δ · $1.66 · 12.40% · October 30, 2026": "what does this mean? I
don't know if is a Call or a Put? ... I need to see it and glance through
it and understand it really quick."

The row could not tell him. The board is built from the Premium Edge
scan in its premium-only mode, which only ever picks defined-risk
structures: a put credit spread, a call credit spread or an iron condor.
The scan row carried the short strike and nothing else, so the card
showed half a spread and neither side. His GOOGL row was a 305/290 put
credit spread. The 12.40% is $1.66 over the $13.34 at risk on a $15-wide
spread.

- **The whole trade reaches the board.** `edge_scan` now writes
  `best_long_strike`, the condor's four strikes and `best_max_loss` on
  each row. `setup_board.legs()` turns them into orders, sells first
  (`[{action, right, strike}]`), and names the kind in words. It never
  guesses: an unknown kind, or a condor missing a wing, gives no legs
  rather than an invented put.
- **The row leads with the trade.** A PUT SPREAD, CALL SPREAD or IRON
  CONDOR badge comes first, in a different colour for each side, then the
  legs as orders ("Sell 305 put · Buy 290 put"), the expiry as "Oct 30 ·
  36 days", and then **You collect** / **Most you can lose** / **Return**,
  in whole dollars per contract. The measurements behind the ranking come
  last. Implied against expected realized is now one small line under
  "Over realized" instead of two columns.
- **On a phone each row is a small block** that fits the screen: symbol
  and expiry, the trade, then the three numbers, each naming itself.
  There is no table to scroll sideways. This needed `!important` over the
  v4.59 rule that gave this table a 620px floor on a narrow screen.
- **The explanation comes after the trades.** The "Refused: …" and
  "N names ranked …" lines moved below the table. The intro line says what
  a row is in one sentence, and the ranking method moved to its tooltip.
- **Scans from before this release** carry only the short strike. Those
  rows still show the kind badge and the sold leg ("Sell 305 put"), and
  pick up the bought leg on the next scan.

Guards:
- `test_the_board_says_which_side_and_both_legs` renders a board built by
  the real `setup_board.build` at 1440 and at 440, with one put spread,
  one call spread and one condor. It checks each row's badge, legs,
  dollars and colours, that the expiry stays on one line on desktop, and
  that nothing runs off the phone's screen. Proven red on the v5.26 card.
- Unit tests for `legs()` on every kind and for its refusal to guess.
- An `edge_scan` test that the scan row carries the best structure's
  every leg.
- Four static checks in `test_setup_ui.js`.

## v5.26 — every destination on a phone

Jerry: "Optimize the rest of the tabs for my phone too."

Measured first rather than guessed: one page driven through all thirty
destinations at his iPhone 16 Pro Max (440x956, 62/34 insets), then again
at 390 and 375, recording per destination the sideways scroll, anything
past the right edge that is not inside a deliberate scroller, text under
10px, text boxes under 16px and buttons under 28px.

What it found, and what changed (all in one `@media (max-width: 900px)`
block in `styles.css`, placed after every base rule and before the type
floor):

- **Text boxes under 16px on ten destinations.** iPhone zooms the page into
  any field smaller than that the moment it is tapped, and stays zoomed.
  Every text box, select and textarea is 16px on a phone now, and
  `text-size-adjust` is pinned so rotating the phone does not re-inflate
  the type.
- **Buttons 12 to 27px tall** on most destinations — the Both/Calls/Puts and
  horizon segments, filter chips, window pickers. Every workspace button has
  a 32px floor, in width as well as height — Codex (#413) pointed out that
  the ✕ buttons on calculator rows were still 22px wide. Three classes are
  exempt because they are links written into a sentence (`.fri-link`,
  `.su-blink`, `.sl-link`).
- **Text under 10px** on Analyze (35 labels), Earnings Ops, Gap, Scanners and
  Friday — the last one mine, from v5.25, because the phone font guard only
  ever looked at Trade. The first draft raised each label the sweep named,
  and the full render run then found "REAL TRADED CREDIT" at 9px on
  Analyze: it only draws once the FRED spreads load, so the sweep's walk had
  never seen it. A walk sees only what its data draws — the Friday card
  lesson again. So the phone floor is now every selector in the stylesheet
  that sets a size under 10px (137 of them), read from the file itself, and
  a static guard re-reads the file and fails if a new one is added without
  joining the list (proven red with a planted 8px rule).
- **Sideways scroll on smaller phones.** Analyze was 43px wider than a 390
  screen before this release; the 16px rule would have pushed the backtest
  form 77px further. Every cause was the same thing: a grid column written
  `1fr`, which is `minmax(auto, 1fr)` and will not shrink below its
  content. The layout rows, the analyst stat grid, the backtest form and
  the day-of-week extremes grid are bounded at zero now, and the option
  chain legend wraps.

Result: clean at 440, 390 and 375 on all thirty destinations. The only
things still under 28px are links inside sentences and TradingView's
attribution logo.

Guard: `test_every_destination_is_usable_on_a_phone` in the render suite
walks every group and every tool at 375x812. The destinations are read off
the page, not listed in the test, so a tab added later is measured without
anyone remembering to add it — the way the Friday card slipped through in
v5.25. It fails if a destination renders nothing, scrolls sideways, puts
anything past the edge, shows text under 10px, a text box under 16px or a
button under 30px either way, and it requires at least 25 destinations reached so an
empty walk cannot pass. Only a sideways SCROLLER excuses something past
the edge; a `hidden` or `clip` ancestor does not, because what it cuts off
cannot be reached at all (Codex, #413). Proven red on v5.25's stylesheet, where it lists
30 problems across 17 destinations. Three static guards in
`test_ui_frame.js` pin the rules it depends on.

### And the render suite stopped asking Yahoo

The v5.25 Friday phone test went red on this PR, in CI and locally, and
it went red on `main` too, with no code changed. The render server is
started with `JERRY_NO_NET=1`, but that flag was a promise each module
kept for itself, and `/api/ticker` had never checked it. Every symbol
load in the suite went to Yahoo. When Yahoo rate-limited the machine, the
page grew a 100px "slow down" banner, every card moved down, and "the
first tool starts 373px down" failed.

- **`no_net.py`** now makes the flag hold for the whole process:
  - It refuses Python socket connections to anything but this machine.
  - It also refuses the address a proxy variable names, even on loopback.
    A sandbox's egress proxy usually listens on 127.0.0.1, and urllib and
    requests route everything through it.
  - It guards curl_cffi's session `request` separately. yfinance uses
    curl_cffi, which does its networking in C and never touches Python's
    sockets.
  - `main()` installs it before serving. It is not installed at import,
    because test files import the module and clear the flag for the tests
    that need it.
- **The harness serves the page's fonts from `fixtures/vendor/fonts`.**
  They are Google Fonts' latin and latin-ext faces, under the OFL. Text is
  measured in the real typefaces without a download.
- **The harness refuses every other off-machine request.** Logos and
  widgets fall back exactly as they do with no signal.
- **The harness answers `/api/ticker` with the suite's deterministic
  payload.** It already existed: a seeded price path and a real engine
  plan, keyed to whichever symbol was asked for. Before, the answer was
  whatever Yahoo said that minute.
- **The default price stub is $100 when that payload is on screen, to
  match its spot.** A 123.45 quote against a chain built around $100 put
  the skew chart's "spot" label off its own strike axis. The new all-tabs
  phone test caught that the first time it saw a populated Trade tab.
- **Guards:**
  - `test_no_net.py` runs each way out (raw socket, urllib, requests,
    curl_cffi and yfinance) in a child process whose proxy is a listener
    the test owns. Each must be refused, and the listener must see no
    connection.
  - It checks that loopback still works, and that with the flag unset
    nothing is touched.
  - A static check requires `main()` to install the guard.
  - The render harness refuses to run against a server whose log lacks
    the guard's startup line.
  - Proven red twice: once without the proxy check, where urllib reached
    the proxy, and once without the install, where the static check fails.

## v5.25 — the card the Friday tab forgot, and the tab on a phone

Jerry, with a screenshot of a card headed "FRIDAY 0DTE · OPTIMAL STOPPING"
still sitting on Trade: "Wouldn't this go under Friday too? If so, why I'm
I catching these mistakes."

Yes it would, and the answer to the second question is that v5.24's tab was
assembled from the cards I already had in mind, not from a search of the
codebase for everything that names Friday or 0DTE. `TimingCard` names both
in its own kicker and I never looked.

So the search is now a guard that runs every time the suite does. It reads
`app.jsx`, `app-cards.jsx`, `timing.jsx` and every `tab-*.jsx`, finds each
card whose own kicker or title says Friday or 0DTE, resolves the component
it belongs to, and fails unless that component is mounted inside a
`tab="friday"` panel. Proven by reverting the move: it fails with
`TimingCard — Friday 0DTE · optimal stopping`, which is exactly the
sentence that should have appeared a release ago. A second assertion
requires the sweep to have found at least two, so an empty search can never
pass as a clean one.

The boundary it draws is deliberately narrow: a card has to name Friday or
0DTE ITSELF. "This week's setup" and "Is premium expensive this week?" are
about the weekly expiry too, but they are the per-symbol panels that sit
with the chart on Trade, and dragging them here would empty the screen he
actually trades from.

### The tab on a phone

Measured at 440×956 first: the head card alone was 352px of a 520px
workspace, its three facts stacked 2+1 behind a 132px minimum width, and At
the line — the tool the tab exists for — started below the fold. That is
the v5.17 mistake repeated, where the market band stood in front of the
first tool.

The sub-line goes on phones (it says in a sentence what the three facts say
in three words) and the pills lose their width floor, so they sit three
across. Head card 352px → 223px, the first tool now starts 239px in. Both
notes stay: one of them is the reason a trade would be wrong, and a phone
is not a reason to stop saying so.

### A sideways swipe that had been there all along

The phone guard kept measuring a different overflow each run: 182px, then
0, then 166. The loading bar is the cause. Its fill is 30% wide and
animates to `translateX(400%)` — past its own right edge — and nothing
clipped it, so while ANYTHING was loading the workspace's scrollWidth grew
and the phone could be swiped sideways. How far depended on where in the
1.1s loop you looked, which is why it had never been pinned down. One
`overflow: hidden`, and the guard is now identical three runs running.

### Which Friday, asked twice, answered differently

Codex on the PR: the head card and the timing card's expiry picker now sit
on the same tab and were computing Friday two different ways, so outside
Eastern the header could name one Friday above a picker defaulted to
another — and Watch would send the expiry the header said had gone.

The picker's own version was worse than the finding. It read the BROWSER's
weekday and hour, then serialised through `toISOString()`, which is UTC.
From 8pm Eastern the UTC date is already tomorrow, so it answered SATURDAY
— in Eastern, on a correctly set clock, for anyone opening the app in the
evening. Jerry trades pre-market and evenings.

One definition now (`etNextFridayISO` in app-lib): the Eastern weekday and
hour, rolling after the 4pm close, with the day arithmetic done in UTC on
the Eastern Y/M/D so no zone can drag it across a midnight. The picker
calls it and the head card derives both its date and its day count from the
same call, so there is nothing left for the two to disagree about.

Guard: the same five instants asked in New York, Los Angeles and Tokyo,
including Thursday 9pm Eastern. Red on the old version with
`'2026-09-25' != '2026-09-26'` — the Saturday.

Guards: the sweep (proven red by reverting the move), two static on the
phone trim, one render at 440×956 that pins the head card's height, the
first tool's position, three facts on one row uncut, both warnings alive
and no sideways scroll.

## v5.24 — a bigger top bar, headers that line up, and a Friday tab

Three from Jerry in one message.

### "Make everything 1pt larger in the first screenshot"

The desktop app bar. Text and the furniture sized to sit beside it, so
nothing is left a point out of proportion: brand 13.5 → 14.5, search 12.5
→ 13.5 with its icon 14 → 15, the clock 11.5 → 12.5, the round buttons
24 → 26px at 13 → 14, the logo 21 → 22. The bar itself went 34 → 36px,
because 34 was cut to the old brand and keeping it would have clipped the
larger type rather than shown it; the two short-screen variants took the
same +2 so a laptop keeps its trim and still fits.

The ⌘K hint needed a second edit. Raising it in the app-bar block changed
nothing on screen, because a rule 1,100 lines later pinned a group of small
labels — `.pc-kicker, … , .ab-kbd` — to 10.5px and won on source order. It
has left that group.

### "The results are not lining up with the header"

They did not, and in 130 header cells across six tab files. The house
spelling for a numeric HEADER is `scan-th-num`; those were written
`scan-num`, the spelling for a numeric CELL. `.scan-num` does say
`text-align: right` and loses anyway: `.scan-table th` is a class AND an
element, which outranks a lone class. So the header sat hard left above
numbers hard right — on a column as wide as PREMIUM OVER REALIZED, half a
card apart.

Teaching the cell spelling to work on a header (`.scan-table th.scan-num`)
fixes every one of them in one rule and leaves the 110 that already say
`scan-th-num` untouched. Editing 130 call sites would have been the same
result with 130 chances to mistype.

### "Its own Tab called Friday … under Workspace"

"Anything that has to do with selling Friday options or 0DTE on Friday's."
It sits next to Trade in Workspace and holds three cards:

* a head card that answers WHEN — which Friday the weeklies expire, how far
  out it is, and whether today is the day they are 0DTE. Nothing answered
  that before, and his whole routine hangs on it. Eastern calendar, not the
  browser's; after Friday's close it rolls to next week's. It says Friday,
  not "the expiry", because it does not know the exchange's holidays and
  should not imply it does;
* At the line, whose weekly side IS this tab's subject. Mounted here as
  well as on Trade, deliberately: it is a snapshot of a scan that already
  runs in the background, so a second mount costs a snapshot fetch and no
  scanning;
* the 0DTE board, which MOVED. It was its own destination ("0DTE Juice")
  and 0DTE is exactly what this tab is for, so keeping both would have been
  two doors to one room. Anyone whose last destination was that one lands
  on Friday rather than silently back on Trade.

### Three from Codex, all right

**The tab promised Friday for a board that does not read Friday.** The
premium board takes `min(exps)` over every expiry within three days
(`juice.py`) with no weekday test, so on a Tuesday it quotes Wednesday —
under a head card that said "everything on this tab is about the option
that dies at Friday's close". Two ways out: filter the board, or stop
claiming. Filtering would have bent a board the whole app shares to suit
one tab's framing, so the tab says what the board actually shows: on
Friday it notes the two coincide, and on any other day it says, in the
warning colour, that the board is reading the nearest expiry and that is
not Friday's yet.

**A saved tab order still named the old id.** The loader kept the ids it
knew and appended the rest, so `juice` was dropped as unknown and `friday`
arrived LAST — the one destination this release is about, at the end of
Workspace, for everyone who has ever dragged a tab. It takes the old one's
place now. The default order hid this completely; the guard stubs
`/api/prefs` with a saved order, which is the only case that has the bug.

**A link pointed at a destination that no longer exists.** The Finviz
panel's Juice badge said "See the 0DTE Juice tab for structures". It says
Friday.

### And a test of mine that only passed while the market was shut

The full render run went red on the v5.20 chips test, on code that had not
changed: `'+100.0%' != '+146.9%'`. That test gave every symbol the same
stub quote and relied on two of its chips NOT being polled — which is true
only outside market hours. It was written on a Saturday and failed on the
Monday.

The stub now prices each symbol, and the two chips that test the stored
close are quoted at exactly that close, so they read the same number
whether or not a quote was polled. The one that tests the live price is the
open symbol, whose quote is fetched on every symbol change whatever the
hour. The 400-days-forward run could not have caught this: it moves the
date, and the dependency was on the clock's time of day.

Guards: five static on the app bar (including the one that catches the
small-label rule holding the hint back), one on the alignment rule, four on
the Friday destination; two render tests — the alignment one asks the LIVE
stylesheet whether a numeric header and its numbers agree, since the defect
was a cascade question and a probe taken before the question existed cannot
answer it, and the Friday one opens the tab and reads the three facts off
the card. Both proven red. The render harness now hands tests the page as
well as the geometry probe.

## v5.23 — the numbers ride in the footer (temporary)

Jerry, a third identical screenshot: "Is clearly staying the same. Why the
space on the bottom?" Measured: content ends at y=850 in all three, with
105px below, to the pixel, across v5.20, v5.21 and v5.22.

The honest answer is that two causes fit his screenshot and I cannot tell
them apart from here:

* the page area is ~894 tall rather than 956, and the band below it is
  outside the viewport — unreachable, and the 34px reserved inside for the
  home indicator is waste to reclaim;
* the page area IS 956, and the device reports a bottom inset near 105
  rather than 34, so the frame reserves all of it — in which case
  956 − 105 = 851 is exactly where his content stops, and the fix is to
  cap that reserve.

The second fits his number to within a pixel, which is suggestive, not
proof. Both are one measurement away from being settled, and v5.22 already
built the page that measures it — but asking him to go and open it is
friction he should not have to spend to get his own bug fixed. He is
already sending screenshots of the dashboard, so the numbers go where the
screenshots already point: the footer, beside the version, tiny and dim.

`screen height · window height · visible height · top/bottom insets`. Here
that reads `956·956·956·62/34`. Whatever it reads on his phone names the
cause.

This is evidence, not information, and it leaves with the bug.

## v5.22 — a screen check, because the fix changed nothing

Jerry, on v5.21, with a second screenshot: "What changed?"

Nothing, and the pixels say so exactly: content from y=75 to y=850 and 105
pixels of background below it, identical to the v5.20 shot to the pixel.
The rule did ship — `dist/styles.min.css` carries
`.shell{position:fixed;inset:0;height:auto!important}` inside the 900px
block, and his footer reads v5.21.

So a fixed box gives the same height there as `100dvh` did, which means
the LAYOUT VIEWPORT itself is short and the band below it is painted only
because a page's background covers the whole canvas, viewport or not.
Nothing can be laid out in it.

Two readings of his screenshot fit its top equally well:

* the viewport starts at y=0 and is ~894 tall, with the island inset
  reported as 62 — the 62px top padding is needed, and the bottom 34px
  reserved for a home indicator that is already outside the viewport is
  waste that can be reclaimed;
* the viewport starts at y=62 and is full height, with the inset reported
  as 0 — in which case reclaiming that 34px would put the action bar under
  the home indicator, which is the v5.18 complaint all over again.

They need opposite changes, and this sandbox reports 956/956/956 for
`vh`/`dvh`/`lvh` however the insets are emulated, so it cannot choose
between them. Guessing a third time is not a plan.

`/viewport` is a plain page — no build step, no data, no React, since the
app's own layout is the thing in question — that prints what the device
actually gives a page: screen, `innerHeight`, visual viewport and its
offset, `clientHeight`, all three viewport units, the four insets, and
whether it is running from the home screen. It draws a magenta outline at
the viewport's edges, so one screenshot shows where the viewport ends and
the unreachable part of the screen begins.

A phone has no address bar, so the version in the status line is the way
in: it is a link now, and tapping it opens the check INSIDE the
home-screen app, which is the only place its numbers mean anything.

Guard: the smoke suite asks for the page and checks it renders (it had to
learn that one route answers HTML rather than JSON).

## v5.21 — the phone frame is the screen, measured as a fixed box

Jerry, with a screenshot of an iPhone 16 Pro Max on the home screen: "Now
you have all this space empty on the bottom. I'm using a iPhone 16 Pro Max
phone. Optimize for it."

Measured off the screenshot rather than guessed: it is exactly 440x956 CSS
pixels, app content runs from y=75 to y=850, and every pixel of the last
105 is `--bg` (14,16,19) — the app's own background, not browser chrome,
so the page owns that band and simply is not filling it.

The same page in this sandbox at 440x956 with his insets (62 top, 34
bottom) puts the frame at 0..956 and the action bar at 874..922, with the
34px home indicator below it. His top edge matches to the pixel — content
at 75 against 76 here — so the top inset is being honoured and the notch
handling from v5.18 is right. Only the HEIGHT is short, by about the same
62px as the inset.

That is iOS in standalone: `100dvh` measures the screen MINUS the
status-bar inset while the page still paints from y=0, so a shell sized in
dvh stops an inset above the bottom edge. The sandbox cannot reproduce it
(here `100dvh`, `innerHeight` and `body` are all 956), which is why three
rounds of phone work never saw it.

On phones the frame is now `position: fixed; inset: 0` with `height: auto`.
A fixed box is laid out against the layout viewport, which `viewport-fit=
cover` makes the whole screen, and it cannot overshoot that viewport — so
where dvh was already right nothing moves, and where it came up short the
frame now reaches the bottom. That "cannot be worse" property is the whole
reason for choosing it over adding the inset back by hand, which would
overshoot and clip the bar the day iOS fixes dvh. The recovered height
goes to the workspace, which is the `1fr` row.

Guards: a render test at 440x956 with his insets that requires the frame
to be a fixed box covering the viewport, the action bar to stay clear of
the home indicator and the workspace to keep its height — the position is
the part that goes red on a revert, since the sandbox cannot show the
shortfall itself; one static guard on the rule. The v5.18 inset guard was
rewritten to match the fact rather than the old rule's exact shape.

## v5.20 — one CI run per push, not two

Jerry, on a pair of GitHub emails: "Why do I keep getting these emails".
Two per failure, and their subjects said why — "Run failed: CI -
claude/…" beside "PR run failed: CI - v5.20: …", the same commit. CI
triggered on `push: ["**"]` AND on `pull_request`, so a push to a branch
with a PR open ran the same tests twice in parallel, and GitHub mails the
repo owner once per failed run. The two could not even cancel each other:
the concurrency group keys on `github.ref`, which is `refs/heads/<branch>`
for one and `refs/pull/<n>/merge` for the other.

`push` is `main` only now. Branch work is proven by the `pull_request`
run and `main` by its own push run, so nothing that ships is unproven.
The trade, written into the workflow: a branch pushed with no PR open
gets no CI until one is opened, with `workflow_dispatch` there to run it
by hand.

## v5.20 — the watchlist chips carry their year to date

Jerry, straight after the ticker card's YTD line: "Now make the YTD show
on the watchlist chips too."

Same reading, same anchor: the live price against last year's final close.
It sits beside the symbol rather than under it, so a chip is still one
line and the row wraps the way it always did — three to a row in the phone
drawer.

The anchor moved out of `options_dashboard` into `ytd.py`, so the card and
the chips share one definition rather than two that can drift. The module
also answers for a handful of symbols at once (`bases`), and that is the
part worth care: a base only changes when the year does, so it is cached
per symbol per day and persisted, and a warm sidebar costs no fetch at
all. Three cases are deliberately different from one another — a symbol
whose bars do not reach last year is a MISS and is remembered as one (it
will not be asked again today); a provider that answers with nothing is a
FAILURE and is retried (caching it would hide the chip until tomorrow); a
provider that throws is neither an outage nor fatal for the symbols beside
it. The route (`/api/ytd_base`) hands back the base and the latest close
and never a percentage of its own: the division happens in the browser
against the live quote, which is what makes the chips move with the market.
The close is the fallback for a chip whose symbol nothing is polling —
outside market hours, that is all of them.

Codex, on the PR, found two more, both right. The browser MERGED each
answer into what it already had, so a symbol the server leaves out (no
base, or the fetch failed) kept its old base — and on the first refresh of
a new year that old base is last year's, so the chip would report all of
last year as this year's move. What was asked for is replaced now, not
merged. And a cold sidebar fetched its ten histories one after another
inside a foreground request, so the latencies added up and one slow name
held every chip blank; they overlap now, five at a time.

Writing the guard for that second one turned up a third, mine: the first
cut used `ThreadPoolExecutor.map`, which hands results back in the order
they were ASKED for. The fetches overlapped, but a finished symbol still
queued behind the slow one and nothing reached the cache until the last
one landed — the exact thing the parallel fetch exists to stop. It is
`as_completed` now, and the test that caught it watches a fast symbol
reach the cache while a slow one is still blocked.

And one of my own guards was itself date-dependent, which CI caught and
this machine could not: `test_the_default_year_is_this_one` built its bars
from `datetime.now().year` while the module answered from a clock the
class below it had left pinned. Those agree on any ordinary day. Under the
suite's 400-days-forward run they do not, and it went red there — which is
exactly what that run is for. The clock is pinned in the test now, and
both classes hand the module's global state back the way they found it.
(The local run had been silently inert: `test_time_travel.py` skips
without freezegun, and freezegun was not installed here. It is now.)

Guards: thirteen unit tests on `bases` (the cache holds, a miss is not
re-fetched, a failure is, a new day refetches, the cache survives a
restart, the symbol cap, duplicates, an unwired host, a throwing provider,
the fetches overlap within their bound, each result lands as it arrives)
on top of the six on the anchor; a render test where each chip proves a
different path — two read their stored close (+100.0%, -50.0%), the open
symbol reads the live quote instead of its deliberately-wrong stored close
(+0.0%, not +709.7%), and a symbol with no base keeps its bare symbol
(red before: no numbers at all); five static guards; two smoke routes.

## v5.19 — the P/E line is one line, and YTD sits under it

Jerry, from his phone, on the sidebar: "The P/E 153.1 · Fwd 76.5 should
always be on 1 line. Also I want to put the YTD % underneath this."

The line lived in the price column beside the logo. In the phone drawer
that column is about 120px wide and "P/E 153.1 · Fwd 76.5" in 11px mono
needs about 136px, so the forward number dropped to a second line. Nowrap
alone would have clipped it instead. Both lines are a full-width block
under the ticker row now (`.sb-ratios`): the ratios, then YTD.

YTD is the live price against last year's final close. The payload
carries the base (`current.ytd_base`, from `ytd_base(daily)`: the last bar
dated before January 1 of the latest bar's year — the same day the
watchlist board's YTD column measures from), and the sidebar does the
division on the live quote, so the number moves with the price. The year
is the clock's (Eastern), not the latest bar's — Codex on the PR: on
January 1, before the first new-year bar prints, the bar's year would
anchor two year-ends back and call all of last year YTD. No base
(bars stop short of last year) means no line, not a wrong one.

Guards: five unit tests on the anchor (last year's final close, not this
year's first; short bars, empty rows, a zero close give nothing; the year
is the latest bar's); a render test at 390, 440 and 1440px that requires
the exact P/E text on one unclipped line and the YTD text computed from
the harness's stubbed live quote (red before: no YTD line); three static
guards.

## v5.18 — the phone's action bar was under the home indicator

Jerry, from his iPhone, on v5.17: "But the bottom is still cut off." The
bar with TABS · SEARCH · the quote · TOP showed its top half and lost the
rest below the screen edge — and looking back, his v5.16 screenshot had
the same cut.

Playwright at 440×956 had shown the bar whole every time, because a plain
Chromium viewport has no notch. An iPhone in home-screen mode
(`viewport-fit=cover`, translucent status bar) reports its notch and home
indicator as safe-area insets — about 59px top and 34px bottom — and two
rules read them at once. The ≤760px block (from the notch era, when the
page scrolled) padded the **body** by the insets; the frame block sizes the
**shell** to `100dvh`, the whole screen. So the shell began 59px down,
ended 59px past the bottom, and `body { overflow: hidden }` cut it there.
Chromium can emulate exactly those insets (`Emulation.setSafeAreaInsetsOverride`),
and with them the bug reproduces to the pixel: shell bottom 1015 on a
956px screen, bar 933–981.

The fix is where the insets live. The body padding is gone; the shell's
phone padding is `calc(8px + env(safe-area-inset-top))` and the bottom
inset was already frame-bottom padding. Measured after, same insets: shell
0–956, header at 73 (clear of the notch), bar 874–922 with the 34px
indicator room below it. Without insets, and at 375×667 and 320×568,
nothing moved.

Codex, on the PR: the upright rule lives under `max-width: 900px`, and a
phone on its side is 956px wide — its own branch — where the short-viewport
block also reset the footer to `padding: 2px 12px 0`, dropping the bottom
inset. Correct, apart from the action bar: it does not exist in landscape.
Measured with the insets a phone on its side reports (59 each side, 21
below): the app bar began 24px in, under the notch, and the status line sat
inside the indicator's 21px. The landscape branch now carries the side
insets on the shell and the bottom one on the footer, and the short-viewport
footer rule keeps `env(safe-area-inset-bottom)`. After: app bar from 69px,
status line ending 21px above the edge; an 844×390 phone (≤900px, short)
keeps its bar 21px up too.

Guards: a render test that emulates the iPhone insets and requires body
padding 0, shell within the screen, the bar above the indicator and the
header below the notch (red on v5.17: shell 59px past the edge); a second
for the phone on its side (red before: app bar at 24px); two static guards
on the two rules.

## v5.17 — the phone gets the desktop's navigation, and the tool comes first

Jerry, from his phone, with a screenshot of ten tiles and the Ask AI panel:
"I can't do anything on my mobile phone. Please optimize it so I use it
like I use it on my desktop."

Measured at 440×956 before: the section bar was `display: none` (since
v4.92; the bottom bar's Tabs picker stood in for it — one tap away and
invisible), and on Trade the market band and the four high/low lists sat
in the workspace ahead of the tool, so At the line began about 700px down
a 457px box. A person who did not know the picker existed saw ten charts
and a panel of chips, and nothing to tap.

Three changes, all presentation:

- **The same grouped bar as the desktop, compact.** The four groups on one
  line, the open group's tools on the next, swipeable; 72px. Tapping
  Analyze on the phone does what it does on the desktop. The picker stays
  for search. The `display: none !important` rule that hid it is gone.
- **Trade's band folds into one line** — "MARKET posture · gamma ·
  opportunities · highs & lows ›" — and opens in place with everything
  still mounted and live. The first tool now begins **~130px** into the
  workspace instead of ~700.
- **Focus on the phone, and on by default there.** The desktop's switch,
  as a header button (⊟): the ten tiles become four columns of numbers
  (frame 345px → 208px, workspace 381px → 518px), every label whole. The
  first cut left it off by default and CI said no: the 72px bar had taken
  the height the phone Watchlist needed to show its first stock (24px of
  it left, on CI's taller fonts, against a 64px floor). Ten charts at
  272px on a 956px screen are the thing charging the tool; as numbers
  they are 135px. So on a phone the numbers are the default and one tap
  brings the charts back, remembered either way. The desktop default is
  unchanged. The header's Ask AI button goes — Ask AI is on the bar now —
  which is the room the Focus button and the quote needed.

**Codex, first round on #404** (P2 ×2, both correct, both at the smallest
supported width): at 320px the fifth header control pushed the quote
under the buttons, and four focus columns clipped six of ten labels. Below
360px the weather pill keeps its icon and drops its number, the buttons
give up four pixels, and focus labels wrap to two lines instead of
clipping. The first cut of that fix opened a new media block inside the
phone block, which handed half the phone rules to 360px-and-under phones
only — the 440px phone got the old carousel back. Measured before it
shipped; the block now sits after the phone block, and the guards run at
320 as well as 440.

Guards: two render tests (the bar is visible with its groups and tools,
the first tool is on the first screen net of the harness's offline banner,
the fold is folded, focus is on by default on a phone and a remembered
"off" brings the charts back; focus never clips a label at 440 or 320 and
the header quote never overflows), three source guards; the landscape,
Watchlist and ten-pixel-floor tests still hold.

## v5.16 — At the line: the watching is done for you, both sides, whole watchlist

Jerry's ask, in his words: "if a stock averages a high of 10% from Friday
close, I wait until it gets there and I normally sell a call for 15-20%
delta from that stock price… I do the same thing in reverse for puts… I
also want to make this an automated process, so I don't have to put each
stock manually." Plus: is 10% the right number, is 15-20 delta the right
strike, and what patterns is he not seeing. An outside brief (GPT) was
supplied alongside; STRETCH.md §4 says what was kept from it and what was
left out.

**Measured first** (43 liquid names, three years of daily bars). The line
is the stock's own median weekly high or low from last week's close — the
dashed line the Analyze chart already draws — so "10%" becomes a number per
stock, per horizon. After the line is crossed, the week closed back inside
it **47%** of the time for calls and **51%** for puts: a coin flip, not the
edge the workflow assumes. The further travel after a crossing runs a
little *ahead* of a random walk. The like-for-like check (same 20-delta rule,
sold Monday versus sold after the line) shows the line entry buys a strike
**half again further from where the week started** (+7.7% vs +5.1% for
calls) at a finished-through rate slightly *higher* (24.5% vs 21.4%), in
half the weeks. That is the honest shape of the trade: not a safer strike,
a further one, when you get it.

**Built**: `stretch_evidence.py` (first-crossing events at a sigma grid on
two horizons and two sides, outcomes measured only from the crossing bar
on, sessions-left buckets, pooled in sigma when a name is thin);
`stretch_scan.py` (free stage 1 off the board, the week's anchor learned
for nothing on Monday from the board's own previous close and remembered,
one bounded chain call per crossed name, every strike in the 0.08–0.50
delta range priced by `weekly_sell.evaluate_strike` against the comparable
crossings, READY needs a contract, CROSSED says why, one push per
symbol/side/expiry persisted across restarts, prediction log, background
loop from server start); `tab-stretch.jsx` (the board at the top of Trade
with Calls/Puts/Both and week/day filters, the ladder on expand, and the
"After it reaches the line" card on Analyze); a plain `?symbol=&tab=` deep
link so the push opens Analyze on the name.

Deliberately not built: walk-forward validation splits, regime and sector
features, intraday timing claims, a six-state machine, latency
instrumentation. The crossing bar is charged in full and the card says so.

**Codex, first round** — five findings, all correct, all fixed before
merge. (P1) Stage 1 read the watchlist board's `last` and `change`, which
are rebuilt at 9 AM and 6 PM: by mid-morning every crossing since was
invisible. It now reads live quotes, a hundred names a call, and falls back
to the board only for names a call cannot answer, counting them. (P1) The
takeover gate was wired to the headline-only helper, which cannot see a
merger; it is wired to the filing-aware `_gap_catalyst`, cached ten minutes
a name. (P1) The pool was one flat list per cell with no provenance, so a
name's own crossings were counted again as "pooled" beside its own — ten
plus the same ten made twenty and turned THIN into READY — and every
recompute appended another copy. The pool is now kept under each name's
symbol, replaced on recompute, and the name being priced is excluded.
(P2) The prediction ledger was written only on a push; it is written on
the first READY regardless. (P2) The alert key carried the horizon, so on a
Friday the day and the week — the same contract — would have pushed twice;
the key is symbol, side and expiry.

**Jerry, on a chain with bid 0 / ask 4.90 on every put below the price:**
"This is not liquid. How can I sell a 20% delta put if there is nobody
there to fill my order. Please ignore stocks like this." Worse than
illiquid: the reused strike engine reads a zero-bid strike's ask as its
credit, so that chain would have priced a $4.90 sale nobody would take.
Now a strike without a real bid, a fillable spread and open interest is
never priced, and a name with fewer than three such strikes among the sellable ones
(out of the money, in the delta range) at the expiry is refused as "options too thin to trade" and skipped for five
days, remembered on disk, so no chain call is spent on it again.

**"Also fix Sold into strength so it uses live quotes too."** Same
finding, same fix: `spike_scan.stage1` now reads one quote call per hundred
names every pass and falls back to the board only where a call cannot
answer. Two guards in `test_spike_scan.py`.

**Jerry, on the first live morning:** "I still don't know what this mean.
What does -12.3% mean? what does -2.3% mean? Why do I have a slash under
Since? Is this is what you call Simple?" No. The row was codes: `-12.3% ·
2.73σ`, `-2.3% · rec -14%`, a State column, a dash where a time should be
because a CROSSED name never had a READY time. The board now reads in
words: **Down 12.3% this week · usual low −2.3% · Fri Sep 18 · 160 put ·
$2.15 · ends past strike 25% · based on 412 similar weeks, borrowed · ready
since 10:45 AM**. The table holds READY rows only, newest first. A name
that crossed and found nothing is a sentence under it — "JBHT — down 12.3%
this week (usual low −2.3%) — no put worth selling: options too thin to
trade … · since 11:36 AM" — with the reason, not a row of dashes. Sigma,
the record and the strike's distance from the anchor moved into the
click-to-open detail.

Guards: 20 evidence, 37 scanner, 80 source. Each proven red: the
first-crossing test fails if outcomes are taken from the week's start; the
put test fails if the call numbers are sign-flipped; the alert test fails if
the memory is not persisted; the render suite still holds with the new
Analyze card in the frame.

## v5.15 — and the chart that threw on every frame while the market was open

Found while verifying the labels below, not by looking for it: the full
render suite passed 39/39 at 11:00 UTC and came back with ten failures at
15:30, on identical code. CI said the same thing, on `main`. Every failure
was one assertion — `pageerror: Value is null`, thrown from inside
lightweight-charts at paint time with no application frame in the stack.

The library's assert is `f(t(n, s))` in its Candlestick renderer: **give me
the bar at this index**. Not a null FIELD — a bar the series cannot find. A
series is indexed by time and those times must be strictly ascending, and
this one had two bars dated the same day.

Why: the app appends a live bar for today and asks whether the series
already ends with today, by projecting the last bar's date into New York. A
daily bar's date is a CALENDAR date — mock bars are built at local midnight,
live ones hydrated from a bare `YYYY-MM-DD` — and midnight projected into
New York is the previous evening. The test never matched. Today's live bar
was appended beside today's real one, every frame threw, and the price chart
never drew.

**It exists only while the market is open**, because that is when a bar for
today exists at all. The same shape as the `isCompleteBar` defect: green at
7am, red at 9:31.

And it is the same root cause as v5.13, one layer down. That entry says "the
daily bars ship an explicit offset" — an assumption, not a measurement, and
wrong. `new Date(d.date)` was left in `hydrateDaily` on the strength of it.

Two layers:

- **`dateKey` reads the date the Date holds** (local components) instead of
  projecting a calendar date into a timezone. The duplicate is not built.
- **`ascendingByTime` at the chart boundary**, on every series that draws
  bars, at all three call sites. A repeat keeps the later point — the live
  bar is the newer truth about that day — and a step backwards is dropped.
  Same discipline as `isCompleteBar`: upstream should not send it, and the
  boundary makes sure it cannot take the page down when it does.

The guard puts the duplicate in the data rather than waiting for the bell:
`MockData.buildDaily` is wrapped so today appears twice AND a bar steps
backwards mid-series, which a guard watching only the newest row would sail
past. Proven red with the boundary filter removed, and proven separately
that the boundary alone holds the page up with the root cause restored —
each half masks the other, so both carry static guards too.

Guards: 187 static, 42 render.

## v5.15 — the dashed lines now say what they are worth

Jerry, on the weekly returns chart: "Whats the dash lines for the green and
red mean? I know the dotted line is the Highest and Lowest of that period of
time." Then: "How do I know the value?"

He was right about the dotted pair, and right that the dashed ones were
unreadable. Five lines cross that chart:

| Line | What it is | Labelled before |
|---|---|---|
| green dotted | best high any week reached | yes, bold on the axis |
| red dotted | worst low any week reached | yes, bold on the axis |
| green dashed | **median** weekly high | no |
| red dashed | **median** weekly low | no |
| grey dashed | **median** weekly close | no |

The three medians have been drawn since the first version of this chart and
never carried a number. Their values do exist on screen — the behaviour
summary card directly above prints Median high / Median low / Median close —
but nothing in either place says the card is describing those lines, so the
only way to connect them was to already know.

Each dashed line now carries its value in the same gutter the extremes use,
in its own colour. **Weight is the distinction: bold is the record, normal
is the typical.** The generic axis ticks already stepped aside for the two
extreme labels; they step aside for the medians now too, and a median whose
line sits within 11px of a label already placed is skipped rather than
stacked on top of it. One legend entry, "Typical week", names the dashed
family, with the full explanation in its tooltip.

Measured after, on the render fixture:

```
+19.8%  bold    best high
 +9.2%  normal  median high
 +0.4%  normal  median close
-10.0%  normal  median low
-17.0%  bold    worst low
  -20%  normal  surviving generic tick
closest pair 23px apart · legend still 1 row, 14px
```

### A label that is dropped is a line that lies

Codex, on the first cut (P2, correct): the collision rule SKIPPED a median
whose line sat within 11px of a label already placed. The line is still
drawn, so the chart would show a dashed line with no number while the new
legend tooltip promised every value was on the axis. A week that closes on
its low is enough to trigger it — the median close lands on the median low.

A colliding label is moved now, never removed: `placeGutterLabels` steps it
just past the label it hit, in the direction it was already heading, and
keeps it inside the plot. The generic ticks step aside from where a label
ENDED UP rather than from the line it belongs to.

Guards: 185 static, 41 render. The render guards read the drawn labels back
out of the gutter: one fails on a median that is not named or any two
labels closer than 11px, the other forces the collision by setting every
week's close to the median low and fails if the two equal medians are not
both printed and separated. Proven red — the first by removing the labels
(`3 not greater than or equal to 5 : only 3 labelled values in the gutter`),
the second by restoring the dropping behaviour (`3 != 2 : a median label was
dropped instead of moved: +9.2%, -10.0%`).

## v5.14 — the bar reads as two halves, and a tenor stops being a sentence

Three asks, all about reading speed.

**The divider between the groups and the tools.** The navigation is four
group names on the left and the open group's tools on the right, and the
line between them was one pixel of `--line` — the same hairline that edges
a card — sitting 21px tall inside a 23px row. Measured on both desktop
widths: a 1px rule and 19px of total air. It is now **2px of `--line-2`**,
stretched to the full height of the row, with 14px of padding on the group
side and a 14px grid gap on the other. Measured after: 2px,
`oklch(0.37 0.014 250)`, 23px tall against 22px group buttons, **30px** of
air across it — and the row is still 23px, so none of this cost workspace
height.

**The group names are a point larger.** `.tab-grp` 10.5px → **11.5px**.
They are the four words on the screen that get read most often and they
were sitting on the type floor, at the same size as a caption nobody reads
twice.

**A tenor is a number.** The covered-call simulator's policy column is the
widest thing in its table and the first thing read on every row, and it
opened with "Thirty to forty-five days" — nine syllables to say 30-45.
`TENORS` now labels them `30-45 days` and `14-21 days`; `Weekly` was
already short. Nothing else changed: the labels are display strings, the
keys (`MONTHLY`, `BIWEEKLY`) are what the simulator runs on.

Guards: 181 static, 39 render, 47 covered-call. The three new ones were
each proven red with the change reverted — the divider guard reads the
computed border width, colour and height off the live element rather than
matching a string in the stylesheet, so a rule that is overridden later
still fails it.

## v5.13 — every week label was a day early

Codex, third round on the weekly charts (P2, correct, and the most
consequential of the three). `new Date("2026-09-07")` is midnight **UTC**,
which is the previous day anywhere west of Greenwich. The server sends
`week_start` as a bare `YYYY-MM-DD` Monday; `data.js` hydrated it with the
Date constructor; `toLocaleDateString` then formatted it in the browser's
own zone. In New York every Monday rendered as the Sunday before it.

Confirmed against the deployed site with the browser placed in New York:

```
axis labels : May 31, Jun 21, Jul 12, Aug 2, Aug 23     (Sundays)
the truth   : Jun 1,  Jun 22, Jul 13, Aug 3, Aug 24     (Mondays)
week_start  : "Sun Sep 06 2026"  for the row dated 2026-09-07
```

This was visible on Jerry's own screenshot from the start — his axis read
May 31 where the sandbox's read Jun 1 — and it was put down to a data
refresh rather than chased. It predates all of this week's work: the
constructor call in `hydrateRows` is old, and it affected the returns
chart's axis, the recap strip, and both tooltips.

**A calendar date with no time in it is a local calendar date.** `parseDay`
in `data.js` now parses a bare `YYYY-MM-DD` by its components, into local
midnight, and anything carrying a time (the daily bars ship an explicit
offset) is an instant and left alone. It is exported so the charts'
defensive path uses the same rule rather than falling back to the
constructor and quietly reintroducing the off-by-a-day it exists to
survive.

### Why nothing caught it

Playwright runs in **UTC** unless told otherwise, so every render check in
this repo was blind to an entire class of bug — and the wrong dates still
looked like plausible dates, so review would not catch it either. The new
guard puts the browser in `America/New_York` on purpose and asserts every
drawn week label is one of the Mondays **the payload actually contains**,
built from the fixture rather than a hardcoded year. Off by one in either
direction lands outside that set.

Proven red on the shipped code before the fix:

```
AssertionError: 'May 25' not found in {... 'May 26' ...}
  : week label 'May 25' is not one of the Mondays the server sent
```

### And the strip did not line up

Jerry, on the range strip shipped in v5.12: "The newly bars you made don't
line up with the above chart." Correct, and measurable: the strip carried
its own x geometry — no axis padding, and one fewer slot because it has no
NOW column — so its bars sat **59px left** of the chart's at one end and
**72px right** at the other, drifting across the card.

Two SVGs stacked in one card are read as ONE picture, so week i has to sit
at the same x in both. The grid is defined once now (`WEEK_VB_W`,
`WEEK_PAD_L`, `WEEK_PAD_R`, `weekSlot`, `weekX`) and both derive from it,
including the `+1` slot that the chart fills with NOW and the strip leaves
empty — a week still running has no finished range to show. Measured after:
every bar within **0px** of its week's close marker.

The guard measures drawn pixels, not constants: it pairs each close ring
with each range bar and fails if any pair is more than 1.5px apart. Proven
red by restoring the strip's own geometry (62.3px).

Guards: 180 static, 38 render. Three rounds of review on this feature: the
first finding was wrong but exposed a comparator that only worked by
accident, the second was right about an incomplete fix, and this one was a
real bug on screen for who knows how long.

## v5.32 — the lists say which group each stock is in

Jerry, with a screenshot of Pre-market gainers: "Since we have the empty
space between Price and Percentage, lets put the Tag of the stock. This way
if I see the same tag in the list, I can quickly see what sector is doing
what."

- **Where the label comes from.** His own watchlist tag (the CSV he imports
  in Manage) when the stock has one, else a short sector name ("Tech",
  "Health", "Materials"…), else a dash. That is the order the Recovery
  board already uses. `live_scan` now carries `tag` and `sector` onto
  every list row, from the watchlist row the sweep already had.
- **Repeats stand out without reading.** A group that appears more than
  once on the list gets a coloured chip, one colour per group, and six
  hues that avoid green and red because those mean up and down. A group
  that appears once stays plain grey text. A summary above the table
  ("Semis 4 · AI 2") names the clusters; tapping one shows only those
  rows, and tapping it again brings the whole list back. Each row keeps its
  original rank number while filtered.
- **The Day column is gone where it repeated itself.** On Gainers, Losers
  and the two pre-market % lists, the ranked number *is* the day's change,
  so the table showed +17.05% and +17.1% side by side. That duplicate
  column was the empty space; it is dropped only where it duplicates. Most
  active, Volume surge, the 5-minute movers and Gap up/down keep it.
- **Phone.** The summary is one row that scrolls sideways. The Lists view
  still starts within 160px of the top, now measured to the summary,
  which is the first thing in the lists.

Tests: `Rankings.test_every_row_carries_its_group` (red before the engine
change). The render test's `_lists_show_the_group` covers both widths:
header order, each row's label against the engine's rows, colour only
for repeats, one colour per group, the summary chip, and filter on/off.
On the phone it checks the table doesn't run off the screen and the chip
isn't squeezed. It was red on the old screen. Two new static guards.

Codex on #419, both right and both fixed:
- The summary showed five chips, but six groups can be coloured. The
  sixth group was coloured with no chip to tap. It now shows
  `LV_GROUP_COLOURS` chips.
- A filter survived its group dropping to one row on a later poll. The
  chip disappeared and the list stayed filtered, with no way back except
  switching lists. The filter now applies only while its group is still
  shared. Two static guards cover this; both fail on the old code.

## v5.33 — the Big Money Map (what the Unusual Whales upgrade unlocked)

Jerry upgraded Unusual Whales to API Basic ($750/yr) and asked: "figure
out how to use my App for this features I may not have coded in my App
that can help me."

**What the app already read from UW:** flow alerts (Flow Score, the flow
feed, strike flow), net premium, market tide, sector ETFs, spike, stock
state, sector tide, 13F institutions, ETF in/outflow, OHLC, analyst
ratings.

**What it never read, checked against UW's published OpenAPI spec**
(api.unusualwhales.com/api/openapi, fetched for this change, so every
path and field is UW's own and none is guessed):

| Section | Endpoint | What it tells a premium seller |
|---|---|---|
| Gamma levels | `/api/stock/{t}/gex-levels` | Call wall (resistance), put wall (support), magnet, gamma flip |
| Max pain | `/api/stock/{t}/max-pain` | Nearest expiry that hasn't passed |
| Dark pool | `/api/darkpool/{t}/price-levels` | The three prices with the most off-exchange shares |
| Premium | `/api/stock/{t}/volatility/variance-risk-premium` | 30-day implied vs 21-day realized: rich / fair / thin |
| Opened overnight | `/api/stock/{t}/oi-change` | Biggest OI gains, and whether they printed at the ask or the bid |
| Insiders | `/api/insider/transactions` | Open-market buys (P) and sells (S) over 90 days, and how many sells were 10b5-1 |
| Congress | `/api/congress/recent-trades` | Trades over 6 months |

`money_map.py` turns them into one dict of plain sentences. The UW client
is passed in, every call is guarded, and a section that can't be
answered is listed in `missing` (shown as "Not available right now…")
instead of raising. Route: `/api/uw/money_map?symbol=&price=`. Cache
times: gamma levels 60s, max pain 15 min, dark pool 5 min; OI, filings
and implied vs realized 1 hour (they settle once a day). One card open
costs seven calls a minute at most, well inside 80,000 a day.

**The card** (Flow tab, under Flow Score): a Calm tape / Wild tape line
from the gamma flip. Then a ladder of the levels, highest first, with
"Price now" in its place among them, each row's distance and meaning.
Then the seller lines ("Selling puts: the put wall at $X is 3.2% below…").
Then the verdict on premium (RICH / FAIR / THIN). Then what opened
overnight, marked ▲ Bullish / ▼ Bearish. Then insiders and Congress.
On a phone each row's meaning drops under its price.

Rules worth knowing:
- Form 144 is a notice of intent, not a trade, so it is skipped, as are
  awards and exercises. Only P and S count.
- "Bullish" on an opened contract means calls bought at the ask or puts
  sold at the bid (1.5x the other side). Anything closer is Mixed.
- A position opened mostly inside multi-leg trades says so, since one leg
  of a spread says little alone.

Tests: `test_money_map.py` (19): every payload has the shape of UW's own
spec example. They cover:
- level order and distance, max pain choosing the nearest live expiry,
  and the top three dark pool prices;
- the regime on both sides of the flip, and the seller lines;
- no advice without a price;
- rich, fair and thin premium;
- what opened overnight, including spreads and OCC symbols with a dot;
- insider filters (144, awards, 90 days) and the pre-planned count;
- Congress's 6-month window;
- a failing endpoint listed rather than raised;
- the client's paths, cache times and query params.

A render test on desktop and phone (`test_the_big_money_map_reads_at_a_glance`)
checks the ladder order with "Price now" in place, the regime, the seller
lines, the premium verdict, what opened, and the insider and Congress
sentences, with nothing running off the card. Three static guards cover
the card too.

Codex on #420, right and fixed: after a good load, a failed refresh set
`error` but the note only showed when there was no map. The card kept
showing old gamma levels as if they were current. A failed refresh now
shows a warning line above the map naming the error and the time of the
answer still on screen. A static guard covers it and fails on the old
code.

## v5.34 — three more things the Unusual Whales plan unlocked

Jerry, on the three follow-ups offered with the Big Money Map: "Do all 3".

### 1. Worth Selling Today gets a second opinion
Every row on the board already passed the board's own gates and is
ranked by its own measure of richness: implied volatility against this
app's forecast of realized. UW measures the same idea from another
angle: 30-day implied against the 21 trading days the stock actually
moved (`/volatility/variance-risk-premium`). `money_map.premium_checks`
asks for every qualifier in parallel inside a 12-second budget.
`setup_board.second_opinion` then orders the rows: UW RICH first, FAIR
or no answer next, THIN last (the two measurements disagree). Inside
each tier the board's own order is kept. The route builds every
qualifier and cuts to the limit after reordering, so a UW-rich name just
under the cut can rise into it. Each row shows a RICH / FAIR / THIN
badge (the phone block labels it "UW check"). Without UW the board is
unchanged.

### 2. Insider & Congress (new page, Scan group)
`smart_buyers.py`, route `/api/uw/buyers`:
- **Insiders:** open-market purchases only (code P, Form 4, common
  stock) over 30 days, grouped by stock. Ranked by how many different
  people bought, then dollars. Tags: "N insiders" at 3+ (a cluster),
  "Boss bought" (CEO/CFO/president/chair), "★ Watchlist". Form 144
  notices, awards and $0 rows are skipped.
- **Congress:** purchases over 60 days, grouped by stock, listed stocks
  only (six-letter fund codes dropped). The page says disclosures can be
  45 days late and in ranges.
- **Both:** stocks on both lists, shown first.

A "★ My watchlist" filter narrows to names Jerry follows. The feed
refreshes every 15 minutes while the page is showing, matching the
server's 15-minute cache (it was an hour in v5.33).

### 3. Live Scanner: gamma flip and dark pool alerts
Two new triggers:
- `gamma_flip_cross` fires both ways and says what the new side means.
- `dark_pool_level` fires when the price crosses one of the day's three
  busiest dark pool prices with at least 100K shares, naming the shares.

Both default setups require 1.0x relative volume, with cooldowns of 30
and 20 minutes. Levels can't be fetched for 1,000 names every 30
seconds, so `refresh_levels` fetches them for the stocks in play: the
ranked lists (5-minute movers, volume surge, gainers, losers, most
active) take turns, up to 40 names. Each name is refetched after 10
minutes, 6 per pass, and only while the market is open. That comes to
about 8 UW calls a minute at steady state.

A setups.json saved before this release gets the two new setups once,
switched on. The offer is remembered in `offered.json`, so deleting one
sticks. Setup Check explains a missing level ("No Unusual Whales levels
for this stock yet…").

### Tests
- `test_setup_board`: the second opinion's order, no UW leaves the board
  untouched, and the route cuts after reordering.
- `test_money_map`: `premium_checks` (a failure is None, a slow answer
  doesn't hold the board); `live_levels`; the server wiring.
- `test_smart_buyers` (9): clusters count people not filings, the
  filters, the watchlist, Congress's window, both lists, never raises,
  the published query params.
- `test_live_scan` (+7): the flip both ways, a dark pool crossing naming
  its shares, a thin level ignored, Setup Check without levels, the
  refresh timer and budget, new setups offered once.

These fail without the change. Render tests:
- the board's order and badges at desktop and phone;
- the new page's lists, tags, the Congress switch and the watchlist
  filter, with nothing off a phone screen.

Static guards cover the new destination, now 32.

Codex on #421, both right and fixed:
- **Deleting a new setup on a fresh install didn't stick.** A fresh install
  returned the defaults without writing `offered.json`, so after the first
  save the list read as pre-v5.34 and the deleted setup came back.
  `save_setups` now records every current trigger as offered.
- **The buying feeds read one page.** One call returns 500 insider rows
  or 200 congressional ones, and a busy month holds more, so clusters
  could be undercounted. `fetch_insiders` now reads pages 0, 1, 2… until
  a short page (cap 8 = 4,000 rows). `fetch_congress` pages back by UW's
  `date` parameter (on or before the oldest trade seen), dropping repeats
  at the seam, until the window is covered, a page brings nothing new,
  or the cap of 6 is hit. Hitting a cap, or a later page failing, keeps
  what arrived and sets `partial`, and the page says some stocks may be
  missing.

Tests for both fail on the old code.

## v5.36 — the rest of the Unusual Whales plan

Jerry: "What else can my Unusual Whales plan do for me", then "Do all" to
the eight things offered. Every path and field is from UW's published
OpenAPI spec (api.unusualwhales.com/api/openapi). Every new call goes
through the client's cache, and a section UW doesn't answer is named,
never guessed.

**Warnings before selling**
1. **FDA dates** (`/api/market/fda-calendar`).
   - Worth Selling Today makes one market-wide call over 75 days
     (`money_map.board_risks`). A row whose stock has an undecided FDA
     catalyst starting on or before its expiry gets a red "⚠ FDA …" line
     and moves below the clean rows (`setup_board.attach_risks`, stable).
   - The Big Money Map lists the next 180 days' events at the top.
   - A vague target ("Q4") counts from the start of its range.
2. **Squeeze risk** (`/api/shorts/{t}/interest-float/v2`, FINRA).
   - HIGH at 20%+ of the float short or 7+ days to cover; elevated at
     10% / 4 days.
   - Only trades with a short call are asked (call spread, condor,
     covered call). HIGH sinks the row; elevated warns in place.
   - The map shows it for any stock.
3. **Earnings, expected vs actual** (`/api/earnings/{t}`).
   - Over the last 8 reports: the average move options expected against
     the average next-day move.
   - UNDERPRICED at 15%+ over, OVERPRICED at 15%+ under, FAIR otherwise.

**Better strikes**
4. **Open interest by strike** (`/api/stock/{t}/oi-per-strike`): the two
   biggest call-OI strikes above the price and put-OI strikes below join
   the map's ladder. A new **Friday walls** card on the Friday screen shows
   those walls with max pain, the magnet and the call/put walls around
   the price.
5. **Seasonality** (`/api/seasonality/{t}/monthly`): this month's record
   ("up 8 of the last 10 years, average +3.2%, worst −7.3%"), plus next
   month from the 22nd.

**The report card**
6. **Report card in real dollars** (`report_card.py`,
   `/api/option-contract/{id}/historic`, rows under `chains`, so the
   client now peels a per-endpoint key).
   - Every Worth Selling Today pick is written down the first day it
     appears, and only from a scan dated today.
   - Each leg is then priced from its exact contract's daily history:
     NBBO mid, else the last trade, on expiry day for a finished trade,
     today for an open one.
   - Credit minus buy-back, ×100, is the profit or loss per contract if
     held to expiry.
   - Finished grades are kept and never refetched. Missing history stays
     ungraded. Up to 40 contract histories per pass, fetched in parallel
     outside the file lock.
   - The board shows "Report card: 19/23 won · +$1,240" with the last 12
     picks.

**Market-wide scans**
7–8. **Options Hotlist** (new Scan destination, now 33), `hotlist.py`:
   - The screener ordered by premium, each contract tagged BOUGHT or SOLD
     (60% at the ask or the bid) with ▲/▼ lean, volume against open
     interest, sweeps and spreads.
   - UW's volatility-anomaly screen: `short_vol` as "Expensive options"
     (a seller's shortlist) and `long_vol` as "Cheap options".
   - The spec doesn't list the anomaly rows' fields, so the reader takes
     a symbol and whichever of the common score and volatility names are
     present, and says nothing it doesn't have.
   - A watchlist filter; refreshes every 2 minutes while showing.

Tests:
- `test_money_map` (+9): FDA windows and decided events, squeeze levels,
  earnings expected vs actual, OI walls, seasonality, the map carrying
  them, board risks with one FDA call and short calls only.
- `test_setup_board` (+2): warned rows sink and say why.
- `test_report_card` (11, new): OCC symbols, pick-once, a finished pick
  priced at expiry and kept, an open one marked to market, missing
  history ungraded, not graded on its pick day, the fetch budget, all
  four condor legs, the server wiring.
- `test_hotlist` (6, new).
- Render tests on desktop and phone:
  - the board's squeeze warning and report card;
  - the map's warnings leading the card, with earnings, seasonality and
    OI on the ladder;
  - the Friday walls;
  - the Options Hotlist.
- Static guards cover the new destination and the Friday card.

Codex on #423, all three right and fixed:
- **The Friday walls added every expiry together.** `oi_per_strike` sums
  all expiries, so a monthly or LEAPS strike could show as a Friday pin.
  The walls now come from `/api/uw/friday_walls`, built from that one
  expiry's contracts (`/api/stock/{t}/option-contracts?expiry=`, new
  client call) and that expiry's own max pain; if there is none, there is
  no max pain row. The card says when no options expire that Friday. The
  map's ladder keeps the every-expiry OI, now labelled as such.
- **The Friday walls kept the first price they saw.** A card mounted
  before the quote kept requesting without one. It now reads the latest
  price through a ref and refetches when the first price lands.
- **The report card's budget starved newer picks.** Open picks kept
  taking the same 40 fetches every pass, so newer ones were never priced.
  Each pick tried is now stamped, and a pass starts with the ones tried
  longest ago.

The tests for these fail on the old code.

## trigger_sell.py — WHEN to sell the week's call (engine only, not on screen yet)

Jerry asked to formalize his weekly call-selling trigger system as a
module beside `weekly_sell.py` (where) and `stretch_evidence.py` (what
happens after). It is pure stdlib plus `weekly_sell` and `metrics`.

- **Weeks.** `friday_weeks` measures each Monday-to-Friday week from the
  prior week's last close. It records the high and the Friday close as
  fractions, the weekday the high printed, the sessions left after it,
  per-day highs (so the first tap of ANY level can be found), and the
  median of the last 8 weekly closes. Partial weeks and the first,
  anchorless week are dropped.
- **Clean weeks.** `weekly_high_moves` drops any week containing an
  earnings date.
- **Wick.** `wick_score` is the median of (high − close). `rank_tickers`
  sorts a watchlist by it and keeps thin names at the bottom with a reason.
- **Trigger.** `calibrate` puts it at the 70th percentile of clean weekly
  highs, scaled by sqrt(iv_now/iv_median) clamped to [0.70, 1.50]. Under
  12 clean weeks it returns ok=False with the reason.
- **After the tap.** `after_trigger_stats` gives the hit rate, P(Friday
  close > trigger), the median and p90 finish, and terciles by extension.
  `deep_retrace_proven` is true only when the high-extension tercile
  retraced harder than the low one, with 3+ weeks in each.
- **Adaptive delta.** The policy points are 0.30 at extension ≤ 0, 0.50 at
  1, and 0.70 at 1.5, then +0.10 per unit up to 0.85. Above 0.50 is
  allowed only when `deep_retrace_proven`; otherwise the delta is capped at
  the money, and `decide` says why.
- **Strike and EV.** `delta_strike` bisects `metrics._bs_delta`.
  `ev_short_call` uses `weekly_sell.evaluate_strike`'s arithmetic, and a
  test pins the two together.
- **`decide`.**
  - p_hit counts only weeks first tapped on or after today's weekday, so a
    Wednesday decision is not credited with Monday taps.
  - The sessions at the tap are the median left after the first tap,
    plus the tap day itself.
  - EV(wait) − EV(now) is split into theta decay, strike uplift and delta
    uplift (they sum exactly to the credit difference), plus a
    risk-and-miss remainder that closes the EV gap.
  - Theta dominates when its loss exceeds the two uplifts.
    `theta_history` from the caller flags `trigger_too_far` two weeks
    running.
  - "wait" needs EV(wait) > EV(now) + 10% × |EV(now)|; "skip" when both
    are ≤ 0. A tap already on screen returns "sell_at_trigger".
- **Handing back.** `retime_at_trigger` returns the spot and sessions for
  re-running `weekly_sell.build_plan` at the tap.

Tests: `test_trigger_sell.py` (23), covering the five asked for:
- a 9% Wednesday spike fading to +2% gives a 9% trigger, P(finish >
  trigger) = 0, and "wait";
- quarterly earnings spikes are excluded;
- under 12 clean weeks gives ok=False;
- the spiky fade ranks above the grind;
- extension > 1.5 gives a delta ≥ 0.70.

Plus week construction, the percentile, the IV clamp, the delta inversion,
EV parity with `weekly_sell`, legs summing, the delta cap, Monday-tap
crediting, theta two weeks running, skip, and retiming.

Codex on #424, all five right and fixed (the tests fail on the old code):
- **The anchor must be a real end-of-week close.** A gap that cut the
  prior week short (Thursday and Friday missing) anchored the next week to
  Wednesday. Now the prior week's last bar must be its final session.
  Friday, or Thursday when Friday is a holiday: a Good Friday test guards
  that side.
- **A tap earlier this week counts.** If any of this week's highs in the
  bars reached the trigger, or `tapped=True` is passed, it is a tap, even
  after a pullback. The answer is "sell_at_trigger", priced at the current
  spot with the sessions actually left, and `tap.first_seen` says when.
- **A tapped skip no longer says "sell".** It says the tap has lost money
  on this stock's own trigger weeks.
- **The fallback is a later sale.** Its horizon is min(2, sessions after
  today): two from Monday to Wednesday, one on Thursday, none on Friday. A
  Friday decision can no longer "wait" for a fallback that can't happen.
- **No Monday sale (`NO_MONDAY_SALE`).** On Monday a "sell_now" becomes
  "wait" with `monday_rule` set and the numbers kept. A Monday TAP still
  sells: that is the system working, not the flat Monday sale it replaces.

## trigger_sell v2 — regime-conditional triggers

Jerry: the static 70th-percentile trigger goes dead after big weeks and
sells too early after crashes. COHR's 12.5% hit only 16% of the time the
week after a +11.6% week, whose real wick top was 9.25%. LITE off a −8.6%
week ran to a 21.5% wick top. His regime table (per ticker:
`unconditional_trigger`, `prior_week_edges`, and `conditional[]` with
trigger70/trigger50/prior_lo/prior_hi per quintile of last week's
Friday-to-Friday close) now picks the trigger.

- **`regime_trigger` / `regime_info`.** The quintile comes from the
  edges. A value on an edge falls in the lower quintile; outliers clamp to
  1 or 5; four interior cut points also work. It returns that quintile's
  trigger70. A ticker with no quintiles uses its `unconditional_trigger`,
  and one not in the table returns None (callers keep the v1 percentile).
  Units are read per ticker (percent points or fractions), and the table
  may be a map, a `{"tickers": ...}` wrapper, a list, or a single entry.
- **`friday_weeks`** records each week's `prior_week_pct`, the regime it
  started in.
- **`calibrate(..., regime_table, prior_week_close_pct, ticker)`.** The
  regime's trigger70 replaces the percentile. The IV scaling, earnings
  exclusion and MIN_WEEKS refusal are unchanged; the result carries
  `trigger_source` and `regime`.
- **`decide(..., ticker, regime_table)`.**
  - It reads last week's close from the bars.
  - From that ONE quintile it takes the trigger price, the extension's
    wick spread, the odds of a tap, the sessions left after one, and the
    shortfall pool. Those fall back to all weeks below MIN_REGIME_WEEKS
    (6), and `regime.basis` says so.
  - The earned-delta guardrail is evaluated inside the quintile only and
    never falls back. Its reason names the quintile and last week's move.
- **`quintile_sessions_left`**: median sessions after the first tap, over
  that quintile's weeks only.
- **`expected_weekly_premium`** = P(high ≥ trigger | quintile) × the BS
  price of the adaptive-delta call at the trigger, using the quintile's
  sessions left. **`optimize_percentile`** grid-searches 0.30–0.90 per
  regime. The objective is premium only, as specified, so it leans low;
  `decide` still charges assignment.
- **Theta history is now per regime.** `decide` returns `history_record`
  {week, ticker, quintile, trigger_pct, theta_dominant, theta_decay,
  uplift} for the app to persist. `trigger_too_far` needs the most recent
  record in the SAME quintile to have been theta-dominant. v1 booleans
  still work.

Everything existing is unchanged without a table: all 29 v1 tests pass.
20 new tests: (b)–(f) on synthetic tapes and a synthetic table in the real
table's shape, plus units/shapes, the calibration contract, quintile
sessions, the premium formula, thin quintiles and like-for-like theta.
(a) and the real (c) read the real table from `$JERRY_REGIME_TABLE` or
`data/conditional_triggers.json`. Jerry's table (as of 2026-10-03, two
years, 39 tickers) is now committed there and they pass on it: LITE after
+15% → 14.54%, LITE after −9% → 21.49%, COHR after +12% → 9.25%.
49 tests, none skipped.

Codex on #425, each fix proven red first (7 new tests, 56 in all):
- **Last week's move must be last week's.** It is read only from the
  final-session closes of two back-to-back weeks, and in `decide` the
  later one must be the week just before today's. A missing week (a
  two-week move) or one cut short on Wednesday gives no move: no regime,
  and the past week is left out of every quintile.
- **A table with no `prior_week_edges`** takes its cut points from the
  quintiles' own `prior_lo`/`prior_hi`, and the past weeks are sorted by
  those same cut points, not by fresh ones from the weeks.
- **`python test_trigger_sell.py`** ran only the first 29 tests: the
  `unittest.main()` guard now sits at the end of the file.

## v5.37 — the When to sell card

Jerry: "add the When to sell card". `trigger_sell.decide` now has a face
on the ticker page (Analyze), right under the weekly option selling setup.

- **`when_to_sell.py`** feeds `decide` what the ticker payload already
  loads (a year of daily bars, the live price, the chain's at-the-money
  IV, past and next earnings) plus Jerry's regime table
  (`data/conditional_triggers.json`, re-read when the file changes). The
  answer rides on the payload as `whenToSell`. Never fatal.
- **The week it decides for.** This week's expiry (Friday, or Thursday
  before a holiday Friday). On a weekend it shows Monday's plan for the
  coming week, from Friday's close, with the Monday rule applied.
- **Theta two weeks running** needs last week's answer: one
  `history_record` per ticker per week is kept in
  `<data dir>/trigger_sell/history.json` (12 weeks; the last look of a
  week replaces earlier ones, and this week's own record is never read
  back as "last week"). Weekend previews keep nothing.
- **No chain IV** falls back to realized volatility, and the card says so.
- **The card**: the verdict (Wait for the trigger / Sell now / Sell the
  tap now / Skip this week), the trigger price and how far the live price
  has to go, which row of the table last week's move picked (and the
  normal trigger), then the two choices side by side, priced per
  contract: strike, credit, odds of a tap, and the average result on past
  weeks. Notes for the Monday rule, a trigger set too far, and a delta
  held at the money. Stacks on a phone.
- **A trigger no past week reached** used to leave `decide` with no answer
  ("not enough forward windows"). The tap's odds are zero there, so the
  wait is now priced as the Thursday fallback alone and the decision is
  still made.

Tests: `test_when_to_sell.py` (15: weekend and holiday days, ATM IV, the
weekly records, the committed table, the card on the synthetic regime
tape, no table, no chain, never raises; mutation-checked), one new
`test_trigger_sell` test (proven red), and three render tests (verdict and
trigger on screen from the real engine on DELL with the real table,
side by side on a desktop and stacked with nothing clipped on a phone, a
missing answer says so).

Codex on #426, each proven red first:
- **This week's plan is priced with this week's chain.** The page's chain
  is for the expiry on screen, which is next Friday's on a Friday or any
  later one Jerry picks; its IV is another tenor's. When that expiry is
  not this week's, `when_to_sell.build` fetches this week's chain
  (`chain_fn`, the dashboard's `load_option_chain` for that date, used
  only when the expiry it returns is the one asked for), and falls back
  to realized volatility, said on the card, when it cannot.
- **The card says why its trigger was chosen, correctly.** A stock in the
  table whose last week could not be read was called "not in your
  table". `regime.why` now names the case (regime, no_quintiles,
  no_last_week, not_in_table, no_table) and the card words each one.

Jerry's updated regime table (same date and format) adds 14 stocks: AMAT,
AMD, ARM, COIN, GEV, INTC, LRCX, MDB, MRVL, NOW, NVDA, ORCL, SNOW, VLO
(53 in all; the 39 already there are unchanged).

## v5.38 — When to sell on the Live Scanner

Jerry: "Add When to sell to the Live Scanner too."

- **Every stock in the regime table gets this week's trigger**
  (`when_to_sell.weekly_trigger`: the card's trigger without the option
  pricing, from the same year of bars). The scanner works them out a few
  per loop pass (`refresh_sell`, 8 a pass), once a week, in every phase,
  so on a weekend the list already shows Monday's plan. A stock whose
  trigger cannot be set is retried after 30 minutes and listed as such.
  Table stocks that are not on the watchlist board are quoted too.
- **A new setup, "When to sell: trigger tapped"** (`sell_trigger_tap`):
  fires when the price is at or above the week's trigger, a gap over it
  included, once a week per stock: the tap date is kept on disk
  (`sell-taps-<week>.json`), so a restart does not alert Tuesday's tap
  again on Wednesday. It pushes to the phone and no price, volume or size
  condition stands in its way. Its side is SHORT, so the scanner's
  30-minute grading measures what the system bets on: the pullback after
  the tap. Saved setup lists are offered it once, like the v5.34 setups.
- **The When to sell list** rides on `/api/live` as `sell`: tapped first,
  then within 2%, then the rest by distance. On a wide screen it heads the
  side column above the lists; on a phone it is a third view
  ("Alerts | Lists | When to sell (n tapped)"). A tap on a stock opens
  its When to sell card on Analyze.
- `trigger_sell.last_week_move_pct` is the one place last week's move is
  read, for the card and the scanner alike.

Tests: `test_live_scan.WhenToSell` (10: weekly setting, the weekend week,
the tap with its sentence and push, once a week across a restart, a gap
over, a stock off the board, last week's trigger never reused, failures
retried; mutation-checked), `test_when_to_sell.WeeklyTrigger` (3: the
scanner's trigger is the card's), the offered-once tests, and a render
test on desktop and phone from the real engine.

Codex on #427, each proven red first:
- **A touch between two sweeps is a tap.** The scanner samples every 30
  seconds, so a stock that traded through the trigger and back in between
  was never alerted. The tap now also reads the session's high from the
  quote; the alert says "Touched ... Today's high was $X; it is $Y now."
- **"N of M names" counts the table stocks** added to the quote list, so
  the status line can no longer say more names were quoted than exist.

## v5.39 — Debt & rates

Jerry: "Is there a way to add the debt each company has? The tech market
has been selling off because interest rates are going higher. The
companies with the highest debt are selling off. The smart money has been
shorting these companies because they have tools to see it, like the
Bloomberg terminal. I'd like to do the same."

- **`debt_risk.py`** (pure). The screen numbers from the Yahoo profile the
  watchlist scan already downloads (no new request per stock): total
  debt, cash, net debt, EBITDA, free cash flow, debt / market value, net
  debt / EBITDA, short % of float and the change in shares short against a
  month earlier. A foreign filer's debt is kept in its own currency
  (Novo Nordisk reports in kroner) and never set against a dollar market
  value. `assess` gives High / Elevated / Low with the reasons in words:
  points for net debt at 2.5x / 4x a year of EBITDA (or no EBITDA at all),
  debt at 25% / 50% of market value, burning cash while in debt (heavier
  at 10% of the debt a year), and only when there is debt to worry about,
  10%+ of the float short and shorts up 10%+ in a month. Net cash is Low.
- **The rate move**: the stock's average move per +0.10% in the 10-year
  Treasury yield (FRED DGS10), the slope of daily returns on daily yield
  changes over the last 126 trading days. Measured first on Jerry's 53
  table stocks: -6% (OKLO) to +1.5% (VLO), median -2.3%, mostly how jumpy
  a stock is; net of the market it is only loosely tied to debt (-0.18).
  So it is a column to sort, and the rating comes from the balance sheet.
- **Watchlist**: the scan reads the yield once per scan and rates every
  row. A new "Debt & rates" preset (Debt risk, Debt, Debt/EBITDA,
  Debt/Cap, FCF, Short %, Short change, Rate move), the reasons on hover,
  Debt risk sorting by its score.
- **Analyze: the Debt & rates card** (`/api/debt?symbol=`, 30-minute
  cache): the same numbers, plus from the company's own SEC filings when
  its debt comes due (next 12 months, years 2 to 5, after; annual reports
  only, where the tags mean the same thing for every filer), the interest
  it paid over the last four quarters (the tag reported most recently
  wins; a figure stale against the balance sheet is dropped), its interest
  cover and the average rate it pays. Warnings for a quarter or more of
  the debt due within two years and for interest paid from an operating
  loss. The 10-year yield and its move in the last month head the card.
  A stock off the watchlist is worked out on the spot.

Real data, October 2026: CoreWeave High (net debt 12x EBITDA, debt 142% of
its value, -$9.1B free cash flow, 19% short, 51% of scheduled debt due in
two years, operating loss against a $1.6B interest bill); Oracle High
($169B debt, 3.8x, 43% of its value, -$46B free cash flow); Apple Low.

Tests: `test_debt_risk.py` (27: units, currencies, every scoring rule,
the rate move, the schedule from annual reports only with restatements,
interest by the latest tag and its staleness, the card and its warnings,
the scan wiring; mutation-checked) and two render tests (the card on
desktop and phone from the real engine; the watchlist preset, its
reasons and its sort).

Codex on #428, each proven red first:
- **The 10-year history is read whole.** treasury caches a FRED series by
  its id alone, so asking for 13 months left its three-year correlation
  reader short for the cache's half hour. `debt_risk.ten_year_series`
  asks for the default history and slices it here.
- **Unknown cash is not zero cash.** A profile with debt but no cash
  balance now has no net debt (and so no debt/EBITDA points) rather than
  net debt equal to all of its debt.
- **A market value recovered from fast_info counts.** The debt fields are
  worked out after the watchlist's market-cap fallback.

## v5.40 — Short-interest trend alerts for high-debt stocks

Jerry: "Add short interest trend alerts for high debt stocks."

- **`short_trend.py`.** FINRA's official short-interest report (every US
  stock, settled on the 15th and the last business day, public about eight
  business days later), read through the app's existing
  `hf_sources.finra_short_interest`. The last six reports (about three
  months) are kept on disk for every symbol, so a stock added to the
  watchlist later already has its history; a report not yet published is
  tried again on the next check.
- **The alert**, on a stock the Debt & rates screen rates High or
  Elevated with at least 2% of its float short (FINRA's short shares over
  Yahoo's float): short interest up 10% or more in the newest report (a
  jump), or up three reports in a row by 15% or more over the run (a
  build). Report-to-report swings of 10-20% are ordinary on Jerry's 53
  table stocks, hence both rules. The sentence names the debt level, the
  change, the shares, the float share, days to cover, the run, and the
  first debt reason.
- **Delivery.** Checked every three hours; a new report waits for the
  watchlist to have its debt ratings, then raises its alerts once, keeps
  them 120 days, and sends ONE push naming the stocks when the report is
  fresh (published within a week). `/api/short_trend` serves the alerts
  and, with `?symbol=`, a stock's trend.
- **On screen.** The watchlist's Debt & rates view gains a "Shorts piling
  in" strip with the newest report's alerts (a tap opens the stock) and a
  Short trend column ("▲3 +26%" = three rising reports, +26% over them),
  which replaces Yahoo's month-on-month change in that view (both remain
  columns). The Debt & rates card shows the last six reports as bars, the
  rising ones marked, with the live alert above them.
- `debt_risk.screen_fields` now also carries `float_shares`.

Tests: `test_short_trend.py` (14: the trend, every rule, the sentence,
once per report, a restart, waiting for the scan, an unpublished report,
a stale report not pushed, the kept window, the watchlist and card
fields, no sources; mutation-checked) and the render tests extended (the
strip, the column, the card's reports and alert).

## v5.41 — Shorted high-debt stocks on the Live Scanner

Jerry: "Show high debt stocks being shorted on Live Scanner."

- **`short_trend.shorted_debt`**: every watchlist stock rated High or
  Elevated on Debt risk with at least 5% of its float short (FINRA's newest
  report over Yahoo's float, or Yahoo's own figure without a FINRA row),
  plus any stock with a shorts-piling-in alert on the newest report.
  Alerted first, then High before Elevated, then the most shorted; at most
  40. Today's price move comes from the scanner's newest sweep
  (`live_scan.prices`), the board's otherwise.
- **`/api/live`** carries it as `short_debt`, rebuilt at most once a minute
  (the screen polls every ten seconds).
- **On screen**: a "Shorted high-debt stocks" section under When to sell
  in the side column (Today's move, Debt rating, Short % with days to
  cover, the FINRA trend, "piling in" marked); on a phone a fourth view,
  "Shorted (n)", with the When to sell button shortened to "Sell (n)" so
  the four stay on one line at 390px. A tap opens the stock's Debt &
  rates card on Analyze.

Tests: `test_short_trend.ShortedDebt` (3: who is on it and in what order,
the profile fallback without FINRA reports, the cap; filters
mutation-checked) and a render test at 1440, 440 and 390px from the real
engine.

## v5.42 — A push when a shorted high-debt stock drops

Jerry: "Add a push alert when a shorted high-debt stock drops."

- **A Live Scanner setup, "Shorted high-debt stock dropping"**
  (`shorted_debt_drop`): a stock on the Shorted high-debt list (v5.41) down
  at least 3% on the day (the setting, 1-20%, in Setups). Once a day per
  stock, pushes to the phone, no price/volume/size condition (the list
  chose the stocks). SHORT side, so the scanner's grading measures whether
  it kept falling. Saved setup lists are offered it once.
- The sentence: "Down 3.2% today at $96.80: a High-debt stock with 15.2%
  of its float short, shorts +14% in the latest report. Net debt is 12.1x
  a year of operating profit (EBITDA)."
- The list is read from `short_trend.shorted_debt` every five minutes
  (`refresh_shorted`, before each sweep); a failed read keeps the list it
  had.
- "an Elevated-debt stock", not "a": fixed here and in v5.40's alert text.

Tests: `test_live_scan.ShortedDebtDrop` (5: fires once with its reason
and push, off-list stocks never fire, the run of rising reports named,
the threshold as a setting, the five-minute read kept on failure;
mutation-checked), the offered-once tests, and the article in
`test_short_trend`.

## v5.43 — A push when a shorted high-debt stock breaks a new low

Jerry: "Add a push when a shorted high-debt stock breaks a new low."

- **A Live Scanner setup, "Shorted high-debt stock at a new low"**
  (`shorted_debt_new_low`): a stock on the Shorted high-debt list trades
  below its lowest close of the last year (the board's 52-week low). A new
  52-week low rather than a low of the day: the day's low moves with every
  dip, a year's low is the breakdown. Fires on the crossing, so a stock
  already below at the scanner's first look is not news; once a day per
  stock; pushes to the phone; no other condition; SHORT side for grading.
  Saved setup lists are offered it once.
- The sentence shares the drop alert's description of the stock
  (`_shorted_context`): "New 52-week low at $94.80, under the $95.00 low of
  the last year: a High-debt stock with 15.2% of its float short, shorts
  +14% in the latest report. Net debt is ..."
- The Shorted section's note names both pushes.

Tests: `test_live_scan.ShortedDebtNewLow` (3: the break fires once with
its reason and push, a stock already below at the first look does not,
off the list or without a range never; mutation-checked) and the
offered-once tests.

Codex on #428, second review, all three right and fixed (the tests fail on
the old code):

- **A report counted as pushed only once the push went out.** The report
  was marked "told" before the push; a push that failed (or no phone set
  up) meant Jerry never heard about it. Now `check` raises the alerts once
  and a separate `pushed` list records only a delivery the push service
  confirmed, so a failed push is tried again on the next check (while the
  report is still fresh).
- **The board is read only when its scan is finished.** A scan still
  running (or never run) has stocks missing their debt rating, so a report
  read then would skip them for good. `check` now waits for a board that
  is not scanning and has a last scan.
- **The day's low, not the last price.** The scanner looks every 30
  seconds; a stock can dip under the line and come back between looks.
  The drop and new-low setups now use the quote's low of the day, so a
  touch between looks still fires, and the sentence says so ("Touched a
  new 52-week low of $94.70 (today's low) ... it is $95.80 now", "Fell
  3.4% today (low $96.60) and is down 1.5% at $98.50").

Tests: `test_short_trend.Codex428b` (3) and
`test_live_scan.ShortedDipsBetweenSweeps` (2), all red on the old code.

Codex on #428, third review, all three right and fixed (the tests fail on
the old code):

- **A new FINRA report waits for the ones before it.** On a fresh store,
  if the newest report downloaded but an older one failed, the newest was
  judged on a gap (BUILD's three rises looked like two) and never judged
  again. `check` now waits while an earlier kept report is missing (or the
  schedule can't be read), for up to HISTORY_WAIT_DAYS (3) after the
  report went public, then judges it with what is on file, still in time
  for the push.
- **The shorted list is built from a finished scan.** The watchlist
  publishes its board after every chunk, so mid-scan the Live Scanner's
  five-minute read took half a list and its stocks could miss a push.
  `short_trend.finished_rows` keeps the last finished board's rows for use
  while a scan runs; the scanner's read answers None (keep your list) when
  no finished board has been seen, and the on-screen list falls back to
  what the board has.
- **The Debt card's off-watchlist path recovers the market value first.**
  `debt_risk.ticker_fields` reads the Yahoo profile and, when it has no
  market value, fast_info's, before working anything out, as the scan does.

Tests: `test_short_trend.Codex428c` (3), `test_short_trend.FinishedRows`
(3), `test_live_scan.ShortedDebtDrop.test_no_answer_mid_scan_keeps_the_list`
and `test_debt_risk.Codex428c` (3).

Codex on #428, fourth review, both right and fixed (the tests fail on the
old code):

- **A FINRA report cut short is not kept as the whole.** The reader stops
  at a failed page and returns the pages before it; the alerts kept that
  as the full report, for months. `finra_short_interest(...,
  complete_only=True)` returns None on a failed page (or pages running out
  with more to come), so the report is not kept and is fetched again next
  check; a 204 is still "not published". The board's other readers
  (hf_scan) are unchanged.
- **The Live Scanner quotes the finished board too.** Its universe read
  the half-filled board mid-scan, so a shorted stock in a later chunk was
  not quoted, and one that broke its low before its first quote would
  never alert. `_scanner_board_rows` uses `short_trend.finished_rows`, as
  the shorted list does.

Tests: `test_hf_scan.Providers.test_a_failed_later_page_is_not_the_whole_report`
and `test_short_trend.Codex428d` (3).

Codex on #428, fifth review, all three right and fixed (the tests fail on
the old code):

- **The board a scan started from, kept by the watchlist itself.**
  `short_trend.finished_rows` only knew a board it had seen finished, so
  after a restart during the 9 AM scan it fell back to the half-filled
  board. It is replaced by `watchlist_table.settled_rows()`: a scan keeps
  the board it started from (the saved one at boot) until a scan finishes,
  and keeps it through a scan that fails part way. The scanner's quotes,
  its Shorted list, the on-screen list and the FINRA report check all read
  it (the check still waits out a running scan).
- **A maturity schedule with gaps is not a refinancing wall.** A year the
  annual report does not tag was counted as zero, so a partly tagged
  schedule could show most of its debt due within two years. The
  two-year figure now needs both years, the share needs all six
  (`complete`), and the card leaves out what it does not have.
- **The Live Scanner retries a failed push.** An alert is recorded as
  fired for the day when raised, and the push answered `{"ok": False}`
  was dropped. A failed send (not "no phone set up") is now tried again
  once a minute for ten minutes, saying "(sent N min late)" when it is;
  this covers every setup, the new drop and new-low ones included.

Tests: `test_watchlist_settled` (3, the real scan worker with a fake
download), `test_short_trend.SettledBoard`, `test_debt_risk.Codex428e`
(4) and `test_live_scan.PushRetry` (4).

Codex on #428, sixth review, all three right and fixed (the tests fail on
the old code):

- **The board's own field for the day's move.** The Shorted list fell
  back to `change_pct` on the watchlist row, which keeps it as `change`;
  the test's fixture had the same wrong name. Before the scanner's first
  quote (or after a failed quote) the list now shows the board's move.
- **A finished scan that lost a chunk.** A failed download is swallowed
  per chunk and the scan still finishes, so the board held for
  `settled_rows()` was dropped with those stocks missing. Now a finished
  scan that lost any requested stock (a chunk, or one on its own) keeps a
  held board of its rows plus the last good row for each lost stock; one
  that got every stock holds nothing. The table itself is unchanged.
- **Push retries after the close.** The loop sweeps only before and
  during the session, so a retry due after 4 PM never ran. The loop's
  pass is now `_tick`, which retries in every other phase too and wakes
  each minute while a retry is waiting.

Tests: `test_watchlist_settled` (3 more), `test_short_trend.ShortedDebt`
(fixture corrected), `test_live_scan.PushRetry.test_retries_go_on_after_the_close`.

Codex on #428, seventh review, both right and fixed (the tests fail on
the old code):

- **The held board is saved.** Rows a lossy scan filled in lived only in
  memory; the saved file had the table's rows, so a restart dropped them.
  `_persist` now saves the held board too (without the bulk) and
  `_load_persisted` restores it; a clean scan saves none. A restart in the
  middle of a scan now also gets back the board the scan started from.
- **SEC figures are dollars.** The card read interest and the maturity
  schedule in the filings' USD while the debt is in the company's own
  reporting currency, so a foreign filer's average rate divided one by
  the other, and the card labelled the filing amounts in the local
  currency. The card now says `filing_ccy: "USD"`, has no average rate
  when the two differ, and labels the filing amounts in dollars.

Tests: `test_debt_risk.Codex428f` (3) and
`test_watchlist_settled.test_the_held_board_survives_a_restart`.

Codex on #428, eighth review, right and fixed (the test fails on the old
code): **no debt is no debt risk.** With `totalDebt: 0` and no cash figure,
net debt is unknown, so the net-cash shortcut did not apply and a
loss-making, cash-burning, heavily shorted company scored its way to
High. `assess` now rates reported debt of zero or less Low ("No debt
reported.") before any points. Test: `test_debt_risk.Codex428g` (2).

Codex on #428, ninth review, all three right and fixed (the tests fail on
the old code):

- **A report of zero shares short counts.** `trend` dropped zero readings,
  so a stock whose shorts all covered still showed the report before as
  current, its old jump included. Zero is now a point (the change is
  -100%); a rise from zero has no percentage, so it is neither a jump nor
  the start of a build.
- **Interest from a tag with a full year.** The newest interest tag won
  before its trailing year was worked out; a company that switched tags a
  quarter or two ago had no year on the new one, and the card showed no
  interest at all. Each tag's trailing year is worked out first and the
  newest valid one wins.
- **An old debt schedule is not current.** A company that stopped tagging
  its maturity schedule kept showing the last one it filed, years old.
  `maturities(..., as_of=)` drops a schedule more than 400 days older than
  the latest balance sheet, as the interest figure already did.

Tests: `test_short_trend.Codex428h` (2) and `test_debt_risk.Codex428i` (3).

Codex on #428, tenth review, both right and fixed (the tests fail on the
old code):

- **A push owed to the phone survives a restart.** The retry queue lived
  in memory; the alert itself is saved and does not fire again, so a
  redeploy inside the ten-minute window lost the push. The queue is now
  saved (`push-retry.json`) on every change and read back by `configure`.
- **Staleness is dated by the latest balance sheet.** The card dated its
  interest and schedule checks by the latest long-term-debt fact; a
  company that repaid that debt stops tagging it, so its last schedule
  never aged out. The date is now the latest of total assets, equity and
  long-term debt.

Tests: `test_live_scan.PushRetry.test_a_restart_does_not_lose_a_waiting_push`
and `test_debt_risk.Codex428j`.

CI on #428: the 400-days-ahead step went red on
`test_bt_options.TestEndToEnd.test_csp_managed_end_to_end` (3 trades, not
more than 3). Not this PR's: it fails the same way on main from about 399
days ahead; main's last run (Oct 3) was just inside the line. The test's
bars are fixed-date fixtures (400 days from 2026-01-02) while "last 1
year" is measured back from the real clock, so the window held less of
them every day. The class now pins the backtest's clock to the day after
the last bar (as the time-travel step asks: pin the clock, don't loosen
the assertion); it passes today, 400 and 800 days ahead, and
`test_time_travel.py 400` is green.

## v5.44 — 2Y / 5Y / 10Y on the Trade chart

Jerry: "add 2Y/5Y/10Y" (with the market-cap charting plan, whose value
shows over years, not the 250 days the chart stopped at).

- **Three more range buttons** after 30D/60D/120D/250D. The dashboard
  payload still carries a year of bars; a long range asks
  `/api/daily_history?symbol=&years=2|5|10` once (kept ten minutes on the
  server). It is the same `load_daily` rows (split-adjusted, warmed-up
  MA/MACD), asked for in calendar days so the Yahoo fallback, which counts
  calendar days, covers the whole span too, then trimmed to exactly N
  years. Today's live candle is laid on it the same way (`withTodayBar`,
  pulled out of the `daily` memo). Until it arrives, and if it cannot, the
  chart shows the year it has and says so; a stock listed more recently
  says where its history starts.
- **10 years fit.** lightweight-charts' 0.5px minimum bar spacing fits about
  six years of daily bars on a desktop chart: `minBarSpacing: 0.1`.
- **Zoom survives the quote poll.** The chart called `fitContent` whenever
  its bars changed, and the app hands it a new slice on every render — the
  15-second quote poll among them — so any zoom or pan was thrown away
  within seconds. It now fits only when the window changes (ticker, range,
  first or last bar).

Tests: `test_daily_history` (4: exactly N years, the fields, cached per
range, only 2/5/10 and real symbols), the smoke test's new endpoints, and
two browser tests in `test_frame_render` (10Y spans ten years and a
re-render keeps a zoom — red on the old fit; 2Y; 250D asks nothing; the
buttons fit a 390px phone; a failed load says so).

## v5.45 — Shares outstanding over time (market cap, step 1)

Jerry: a Price | Market cap toggle on every chart, from historical shares
outstanding, "as accurate as possible", never today's share count for the
past and never an estimate presented as filed data. Evaluated first (data
sources, accuracy, limits), then step 1: the share-count history.

- **`share_history.py`**: every count a company filed on the cover page of
  a 10-Q or 10-K ("X shares outstanding as of [date]",
  dei:EntityCommonStockSharesOutstanding).
  - One class of stock: from SEC Company Facts, which the app already
    caches. No extra downloads.
  - Several classes (Meta A/B, Alphabet A/B/C, Strategy, CoreWeave):
    Company Facts drops per-class counts, so each filing's XBRL instance is
    read (index.json, then the instance, first 1.5MB: the cover sits at the
    top) and the classes added. A filing never changes, so what it said is
    kept for good, including "nothing here". A company whose summary count
    turns out to be one class of several (the newest cover says so) is read
    the same way.
  - Berkshire: Class A converts into 1,500 B by charter, so the classes are
    weighted (`CLASS_WEIGHTS`).
  - Only the share-class dimension counts; a co-registrant's count
    (LegalEntityAxis) is another company's shares.
  - Split basis: prices are split-adjusted, so each count is multiplied by
    the splits after its date (yfinance split ratios, now also returned by
    `_gap_actions`). A count dated in the days just before a split may
    already be on the new basis; there the factor that agrees with its
    neighbours wins.
  - Checks: today's count against Yahoo's market cap (warned beyond 3%, in
    words: "shares issued since that report"); a jump that looks like a
    split the prices were not adjusted for; a 5x+ jump; a count too old to
    stand for today; big real moves listed (Plug's 66% issues).
  - Not supported, with the reason: ETFs/funds (no SEC count), foreign
    filers (yearly counts of home shares, ADR ratio not in SEC data).
  - `shares_on(history, day)`: the last count on or before a day, with its
    age; a gap (None) before the first count or past 200 days.
    `market_cap_bars` for the chart step.
- **`/api/share_history?symbol=`**: cached 12 hours (10 minutes when a
  filing could not be read), built in the background; "building" while a
  multi-class company's filings are read the first time.

Checked on real data: AAPL, NVDA, TSLA, PLUG, META, GOOGL, CRWV and BRK-B
match Yahoo's market cap today within 0.2%; Strategy is 10.2% short of it,
explained (shares issued since its July report); market cap through all
eight splits in the window (AAPL 2014/2020, NVDA 2021/2024, TSLA 2020/2022,
GOOGL 2022, MSTR 2024) moves exactly as the price did that day. TSM and SPY
come back unsupported with the reason.

Tests: `test_share_history` (32; every rule above broken in turn fails a
test: the split factor, the near-split choice, the co-registrant filter,
adding classes, the age limit, the one-class re-read, class weights,
first-filed wins, covers kept).

Codex on #430:

- **Right, fixed:** SEC unreachable is not "unsupported". Company Facts
  returned None both for a ticker SEC has nothing for and for a fetch that
  failed, and the history cached "unsupported" for 12 hours either way.
  `fundamentals.last_fetch_failed` now tells the two apart (a 404 is
  nothing there), the server's `_shist_facts` raises on the second, and
  the history answers "unavailable", partial: retried in ten minutes,
  never kept on disk.
- **Right, fixed:** a newest-cover probe that could not be read was taken
  as proof the company has one class. It now counts as an unread filing,
  so the history is partial and checked again soon.
- **Not a bug:** "the yfinance fallback serves raw prices with jumps at
  splits". `history(auto_adjust=False)` returns OHLC already split-adjusted
  (only "Adj Close" also takes out dividends): AAPL closed $124.81 on
  2020-08-28, its $499.23 pre-split price on the post-split basis, and
  NVDA $83.04 on 2024-05-01. The market-cap continuity check across eight
  splits used exactly these closes.

Tests: `test_share_history.Codex430` (2) and `LastFetchFailed`, red first.

Codex on #430, second review, both right and fixed (the tests fail on the
old code):

- **Berkshire before 2010.** Class B alone split 50-for-1 on 2010-01-21,
  and the A-to-B conversion went from 30 to 1,500 with it. The fixed 1,500
  weight plus the split factor over-counted Class A 50x for any earlier
  cover (2009: 79.4B B-equivalent shares instead of 2.27B). The class
  ratios are now dated (`CLASS_WEIGHTS` per effective date): 30 before the
  split, in the B shares of the day, which the split then carries onto
  today's basis; BRK-A takes 1/30 and 1/1,500 likewise. The live history
  starts in 2011, so today's numbers are unchanged.
- **A CIK lookup that could not be made.** With SEC's ticker map
  unreachable, `cik_for` returned None and Company Facts reported nothing
  failed, so the ticker was cached "unsupported" for 12 hours. The map's
  state (`sec_filings.ticker_map_ready`) now decides: no map is "could not
  ask" (`last_fetch_failed`), a map without the ticker is "nothing there".

Tests: `test_share_history.Codex430b` and `TickerMapDown`.

Codex on #430, third review, right and fixed (the test fails on the old
code): **a week-old ticker map whose refresh fails.** `cik_for` returned
None for every ticker when the refresh timed out, though last week's map
still had them, and `ticker_map_ready` read the stale map as proof of
absence. A failed refresh now keeps the old map answering for the tickers
it has, and marks the map not ready (`_TICKERS_FAILED`), so a ticker it
lacks is "could not ask", retried soon. Test:
`test_share_history.StaleTickerMap`.

Found by the full runs, fixed:

- **The Trade card was 11px too wide on a 375px phone.** Seven range
  buttons at the phone's 44px tap size are wider than the screen and the
  button group never wrapped; it wraps now (`.seg.chart-range`).
  `test_every_destination_is_usable_on_a_phone` caught it.
- **Two share-history tests under the 400-days-ahead clock.** The shifted
  clock reaches only the calling thread, so the background build stamped
  its cache with the real time and the next read found it 400 days old.
  share_history's cache stamps go through one `_clock()`, which the tests
  pin; `test_time_travel.py 400` is green.
- The fetch-error tests now use a throwaway cache directory: the suite
  imports the dashboard, which points fundamentals at the app's own cache,
  and one test's fake facts were being read back by the next run.

Codex on #430, fourth review, both right and fixed (the tests fail on the
old code):

- **No split history is not "no splits".** `_gap_actions` swallowed a
  failed Yahoo lookup (a throttle is common) and cached the empty answer
  for a day; the share history then left pre-split counts on their old
  basis and cached it as good. `_gap_actions` now says `ok`, keeps a
  failed answer ten minutes instead of a day, and the server's
  `_shist_splits` raises on one, so the history answers "unavailable"
  (retried soon, not kept on disk) rather than a broken series.
- **SEC switched off is "could not ask".** With SEC access off and nothing
  cached, Company Facts returned None with no error recorded, and the
  ticker was cached "unsupported". `_shist_facts` checks
  `fundamentals.available()` as well.

Tests: `test_share_history.Codex430c` (2), `test_daily_history.GapActions`
(2).

Codex on #430, fifth review, right and fixed (the test fails on the old
code): **last good facts after a failed refresh.** Company Facts returns
its expired disk copy when a refresh fails; the history was built from it
as good and kept 12 hours, so a filing that came out meanwhile stayed
missing long after SEC was back. `_shist_facts` marks those facts
`_stale`, and the history uses them but is partial (retried in ten
minutes) and says which day's copy it is from. Test:
`test_share_history.Codex430d`.

Codex on #430, sixth review, right and fixed (the tests fail on the old
code): **a failed refresh keeps the last good history.** When a 12-hour
refresh hit SEC or Yahoo down, the "unavailable" answer (or an "error"
from a crash) was stored over the good series. Now a refresh that cannot
be done keeps serving the last good history, marked partial (retried in
ten minutes) with one line saying the refresh failed; an "error" is
partial too, so it is retried in minutes, not hours. Test:
`test_share_history.Codex430e`.

Codex on #430, seventh review, right and fixed (the tests fail on the old
code): **an empty download is a failed one.** yfinance answers a failed
history download with an empty frame rather than an error, so `t.splits`
came back empty and `_gap_actions` called that "ok, never split". It now
reads the full daily history itself with `raise_errors=True` (the same
download `t.splits` made, Stock Splits and Dividends columns), and an
empty frame is a failure: a real ticker always has prices. Checked live:
NVDA's 2007/2021/2024 splits and 56 dividends, KO's 1992/1996/2012 splits.
Tests: `test_daily_history.GapActions` (4).

## v5.46 — Price | Mkt cap on the Trade chart (market cap, step 2)

Jerry: "Convert them, start step 2" (strike and level lines are moved to
market-cap terms rather than hidden).

- **The switch.** `Price | Mkt cap` next to Candles/Area/OHLC on the daily
  Trade chart, remembered with the other chart settings. The share counts
  (`/api/share_history`) are asked only once market cap is picked, once
  per ticker, and again every 4 seconds while a company's filings are
  still being read for the first time.
- **The bars** (`market_cap.js`, plain functions with their own node
  tests): each day's open, high, low and close times the count that
  company filed for that day (the last one reported on or before it, up to
  200 days old). A day with no count keeps its place on the axis and its
  volume, with no candle: the time scale is the price chart's, so a zoom
  carries across the switch, and an empty stretch says plainly where there
  is no count. Before the first count the chart says where market cap
  starts.
- **The axis** reads $2.95T / $820.4B / $950.2M; labels at or below zero
  (the strip and volume area) are blank.
- **MA50 / MA200 / EMA21** are worked out on the market cap, over unbroken
  stretches of bars (a day with no count ends one rather than being
  averaged across).
- **Strike and level lines** (now, suggested call/put, expected range, EM
  band, Recovery levels) are what the company is worth at that price with
  the count that applies today, and the label keeps the price: "call
  $225.00" at $5.42T. With no current count they are hidden, and the chart
  says so.
- **Shares outstanding strip** under the candles: a step line with a dot on
  the day each filing's count begins, so buybacks and dilution show.
- **Readout** above the chart, for the bar under the cursor (the newest
  otherwise): "Oct 21, 2026 · Market cap $5.35T = $221.97 × 24.10B shares
  · shares as of Aug 21, 2026 (10-Q)". The history's own warnings sit
  under "About these share counts".
- **The price check.** Prices adjusted for dividends read low in the past,
  and so would every market cap drawn from them; nothing in Schwab's
  documentation says whether its daily history is. So the share history
  now carries one close a month from Yahoo's `auto_adjust=False` history
  (split-adjusted, not dividend-adjusted, from the download `_gap_actions`
  already makes), and the chart compares its own closes before it draws.
  More than a tenth of the months apart by over 1% (and over a rounding
  cent) and it draws the price instead, saying how far apart and where:
  "They look adjusted for dividends, or for a split the share counts
  aren't on yet". The newest week and today's live bar are not compared.
  A history kept from before (no closes) is rebuilt (`SCHEMA`).
- **Not drawn, with the reason:** ETFs and funds, foreign filers, a
  company whose filings are still being read, SEC unreachable, prices
  that fail the check, a range with no counts at all, or the chart library
  not loaded.

Found while checking step 2 on real data, both fixed in the share history:

- **Reports SEC's Company Facts missed.** Coca-Cola's 10-Q of Jul 29,
  2026 was not in Company Facts in October, and nor were Pentair's,
  Bloom's, Principal's or Incyte's from that week: 5 of 36 companies
  sampled. The history now also reads the company's own SEC filing list
  (`sec_filings.filings`, cached 15 minutes) and reads the cover of every
  10-Q/10-K Company Facts lacks. A list that could not be had is said, and
  the history retried in ten minutes. Checked live: all five now end on
  their July count (KO Jul 27, 2026, 4.30B, matching Yahoo).
- **A filing's units error.** Pentair's 10-Q for Apr 2, 2011 filed
  146,546,358,546 shares between two quarters of about 146.5 million. A
  count that jumps 5x or more and comes straight back, with the counts
  either side agreeing, is left out (`rejected`) and said; those days use
  the count before it. A real jump that stays (Pentair's 2012 merger
  doubled it) is kept, and the newest count, with nothing after it, is
  kept and flagged as before.

Checked on real data through the app (Yahoo prices, as in this sandbox):
KO $398.8B and NVDA $5.35T today, both on Yahoo's market cap; the strike
lines sit at the current value; SPY says it has no SEC share counts.

Tests: `test_market_cap.js` (50, now 53: formats, the count each day uses, bars,
the check catching dividend-adjusted prices and another split basis but
not one bad print or a rounded penny price, every reason the chart draws
the price), `test_share_history.PriceCheck` (5), `FilingList` (3),
`FilingErrors` (3), `test_daily_history.GapActions` (+2: one close a month,
the first real one), and two browser tests in `test_frame_render`: market
cap drawn bar for bar from price × count, the zoom kept across the switch,
the call line converted with its price in the label, the strip and its
dots, the readout and hover, back to price exactly as it was, a failed
price check drawing the price; and on a 390px phone, "building" then
"unsupported" said, nothing off screen, nothing asked again.

Codex on #431, both right and fixed (the tests fail on the old code):

- **A filing dot at the window's edge.** The chart is handed the visible
  slice of the bars, and the strip marked a count's start wherever the
  count changed from the bar before, so the slice's first bar always got a
  dot, though its count was filed weeks earlier (every 30/60/120-day
  view). `capBars` now marks `cap.starts` on the whole series, the first
  bar of the series only when the count is dated that very day, and the
  chart draws a dot only there. Tests: `test_market_cap.js` (+3) and the
  browser test `test_a_filing_dot_is_where_its_count_begins` (a 10-year
  window opening part-way through a count).
- **The filing list when Company Facts has no reports at all.** It was
  asked only when Company Facts listed some 10-Q/10-K, so a company that
  listed months ago, with only its S-1's facts there, was "no quarterly or
  annual reports" for 12 hours though its first 10-Q was on file. It is
  now asked whenever there are facts; no reports and no list is
  "unavailable", retried in minutes; a foreign filer is still unsupported.
  Tests: `test_share_history.Codex431` (3).

Codex on #431, second review, both right and fixed (the browser tests fail
on the old code):

- **A partial share history was kept for good.** The server answers
  "partial" (a filing list or the price check could not be had) and
  retries in ten minutes, but the page took any "ok" as final, so a page
  left open on one ticker never asked again. It now asks again in ten
  minutes while the answer is partial (or unavailable), and stops once it
  is whole. Test: `test_a_partial_share_history_is_asked_again`.
- **Averages from the window, not the series.** The chart is handed the
  visible window, and MA50/MA200/EMA21 were worked out on it: MA200 was
  missing from the default 120-day chart, MA50 from 30 days, and every
  average started late at the left edge. This was true in price mode
  before v5.46 too. The chart now gets the whole series as well
  (`full`), works the averages out on it (a running sum), and draws the
  window's part. Test: `test_averages_are_worked_out_before_the_window_is_cut`
  (MA200 on a 120-day price chart, and the market cap's MA50 warm at the
  10-year window's first bar).

## v5.47 — Mkt cap on the 1-minute chart and the Patterns swing chart (market cap, step 3)

Jerry: "Merge it when it's green, then start step 3."

- **One setting.** Price | Mkt cap is now one choice for every stock chart:
  the Trade chart's Daily and 1-Min views share the switch, and the
  Patterns tab's swing chart has the same two buttons and follows it.
  Flip it on either and both change; it is remembered with the other chart
  settings. The share counts load once market cap is picked, on any tab.
- **1-minute chart.** Every price on it (the bars, VWAP and its ±1σ/±2σ
  bands, the level lines) is times the count that applies today (the one
  the daily bars' newest day uses, after the same price check against
  Yahoo's unadjusted closes, so a split the counts aren't on yet still
  stops it). One count stands for the whole session, so the shape is the
  price's; the axis (a decimal more: a session moves a percent or two,
  $4.255T), the level labels ("PDH $223.25") and a line above ("11:29 AM ET
  · Market cap $4.24T = $220.60 × 19.22B shares · shares as of …") say
  what the company was worth. No current count: it says so and shows price.
- **Patterns swing chart** (the Lightweight Charts one; the licensed
  TradingView library is not in the repo). Candles are each day's price ×
  that day's count, with the same gaps, check and notes as the Trade
  chart. A swing's two ends are each at their own day's count, so a leg
  from a 2019 low to a 2020 high is the company's value at both; the level
  lines (now, median/aggressive targets, invalidation, reversal zones,
  running extreme, next target) are at today's count. The legend gives
  both ("now $125.14 · $1.87T"), the OHLC readout reads in $T/$B, a line
  above gives the sum for the bar under the cursor, and the shares strip
  runs under the candles. Switching keeps the zoom.
- Shared in `charts.jsx`: `capPriceFormat`, `addShareStrip`, `CapNotes`
  (what a chart says above itself), used by all three charts.
  `MarketCap.capAt(hist, day, price)` for a single price on a day.

Tests: `test_market_cap.js` (+4: `capAt`, the extra decimal), and two
browser tests in `test_frame_render`: the swing chart's candles, a leg's
two ends at their own counts, the "now" line at today's, the legend, the
strip, the readout, the shared setting, and back to price; and the
1-minute chart's bars, VWAP and level lines times today's count, the label
keeping the price, the readout and kicker, and back to price.

Codex on #432, both right and fixed (the test fails on the old code):

- **A range in the swing legend gave only prices.** The zones ("top zone",
  "usual tops") were drawn in market cap but listed as "$139.11–$139.50";
  they now read "$139.11–$139.50 · $2.08T–$2.08T", like the single levels.
- **Level entries without level lines.** With no current share count the
  chart hides the now/target/zone lines and says so, but the legend still
  listed them. It now lists only the unfinished swing's caption then.

Test: `test_the_swing_legend_says_what_the_lines_say`.

Codex on #432, second review: **"reset the hovered OHLC when changing
units"**, checked and not a bug. A readout kept from a hovered bar would read
its prices as market caps after the switch, but the switch redraws the
candles, and the chart clears its crosshair when its data is set: the
readout falls back to the newest bar, in the new units. Checked both ways
a switch can follow a hover: a phone tap on a bar then a tap on Mkt cap,
and a mouse resting on a bar while the switch is pressed from the
keyboard. Test (a guard, not a fix): `test_the_swing_readout_is_redone_when_the_units_change`.

CI on #432: the job's 20-minute limit was reached mid-suite with no test
failed. The last green run already took 19m13s (Python tests 16.5 minutes,
the 400-day run two), and the market-cap browser tests add about a minute;
on top of that, npm install took 7 minutes instead of 4 seconds that time.
`timeout-minutes` is 30 now: it is there to stop a hung job, not to time a
healthy one.

## v5.48 — The credit monitor's past market caps from filed share counts

Jerry: "Fix the credit monitor's today-share-count shortcut next."

The Merton model spread (Credit Risk card) is worked out each day from the
market cap. That was each day's close × TODAY's share count (Yahoo's
`sharesOutstanding`), so a company that has issued shares since looked
less levered a year ago than it was, and one that has bought back looked
more levered.

- **Each day's own count.** `merton_series` takes the share count as a
  function of the day; the endpoint passes the count the company filed for
  that day (`share_history.shares_on`, SEC 10-Q/10-K cover pages, on
  today's split basis). A day with no filed count (before the first one, or
  past a count over 200 days old) is left out, never given today's count.
- **The same price check as the charts**, now on the server too
  (`share_history.price_basis`, the rule `market_cap.js` applies): prices
  that disagree with Yahoo's unadjusted monthly closes (dividend-adjusted,
  or on a split basis the counts aren't on yet) are not multiplied.
- **No filed history** (a foreign filer, an ETF, SEC unreachable, prices
  that fail the check, filings still being read): only TODAY's spread is
  shown, from Yahoo's current count, and the card says why in a line under
  it (`history_note`). The history is asked again in two minutes while the
  share counts are still being read or partial, not in an hour.
- The notes and the leverage tooltip say which count was used ("today
  14.59B, as of Jul 17, 2026 (10-Q)").

What it changes, on real data (Yahoo prices, the newest filed count
standing for today's, round debt figures): Plug Power a year ago, before
the shares it has issued since, was 66.8% levered and 1,489 bps, not
54.3% and 1,393 bps; AT&T, which has bought back shares, was 36.8% not
38.5%; Apple barely moves; today's value is unchanged everywhere.

Still an approximation, and still labeled: the default point (debt) is
the most recent quarterly balance sheet for every day.

Tests: `test_credit_risk.TestFiledShareCounts` (2) and
`TestBuildUsesFiledCounts` (4: the history on filed counts, today only
without them, prices on another basis, asked again soon while being read),
`test_share_history.PriceBasis` (5); all red first.

Codex on #433, both right and fixed (the tests fail on the old code):

- **A partial share history was shown as whole.** When a filing could not
  be read (or the filing list or price check could not be had), the
  counts it had were used without a word, though the unread filing may
  hold a count that changed. The card now says the history is incomplete
  and why, in the share history's own words; the counts it has are still
  the filed ones.
- **Retried every two minutes for nothing.** A partial or failed share
  history is itself retried in ten minutes (`PARTIAL_TTL_S`), so the
  credit monitor rebuilt from Schwab, Yahoo and FRED every two minutes
  and got the same answer. It now waits as long as the share history
  does; two minutes is kept for a company whose filings are still being
  read, which finishes in about a minute.

Tests: `TestBuildUsesFiledCounts` (+2).

Codex on #433, second review, right and fixed (the tests fail on the old
code): **the card did not ask again when the server could answer.** It
polls every 10 minutes (through a 5-minute shared cache), so "past model
spreads appear in a few minutes" took up to 20. The answer now carries
`merton.retry_after_s` (the time left until the credit cache gives way,
while a history is being read or partial), and the card asks again then,
past its cache. Tests: `test_credit_risk` (+1) and the browser test
`test_the_credit_card_asks_again_when_told` (being read, then whole:
exactly two asks).

Codex on #433, third review, right and fixed (the tests fail on the old
code): **a partial history near its rebuild waited ten more minutes.** A
partial share history another caller has held for most of its ten
minutes is about to be rebuilt, but the credit monitor started a fresh ten
minutes on it. `share_history.expires_in(symbol)` says how long the kept
history has left, and the credit monitor (and so the card's
`retry_after_s`) waits that long, plus a few seconds, at least fifteen.
Tests: `test_share_history.ExpiresIn` (3), `test_credit_risk` (+1).

Codex on #433, fourth review, right and fixed (the test fails on the old
code): **the card's poll put its own retry off.** With "ask again in
600s", the card's 10-minute poll came first, got the cached copy (with
the old `retry_after_s`), and rescheduled the retry another 600s on, so a
partial history could stay up 20 minutes. Now a fresh answer decides; the
poll's cached copy only starts a retry when none is pending, never moves a
due one. Test: `test_the_credit_cards_poll_does_not_push_back_its_retry`.

Codex on #433, fifth review, both right and fixed (the tests fail on the
old code):
- **A card opened again waited the whole retry again.** Switch to another
  symbol and back, and the card opened on the cached partial answer,
  minutes old, and waited its full `retry_after_s` from then. Now
  `sharedJsonAge` says how old the copy is, and the card waits only what is
  left. Browser test:
  `test_the_credit_card_reopened_on_a_cached_answer_waits_only_what_is_left`.
- **"Balance-sheet debt unavailable" when it was the share counts.** With
  no filed count recent enough for any day (and no current count from
  Yahoo), the series was empty and the card blamed the debt. It now says
  "no filed share count covers these days". Test:
  `test_no_count_for_these_days_is_not_called_missing_debt`.

Codex on #433, sixth review, right and fixed (the test fails on the old
code): **a series that stopped weeks ago showed its last point as today's
spread.** With the newest filed count over 200 days old and no current
count from Yahoo, the history ends early, and its last point became the
headline, the stats and "Model 5Y spread ≈ …". Now the newest point is the
current spread only if it is the newest bar's. Otherwise there is no
headline, and the line says "No current model spread: the newest, N bps,
is from <date>." Test: `test_a_series_that_stops_early_has_no_current_spread`.

Codex on #433, seventh review, right and fixed (the test fails on the old
code): **a recent listing was told its share counts were missing.** With
counts and debt but under 61 days of prices, the 60-day volatility never
warms up and the series is empty; the card blamed the share counts. The
reason now says which is short: "not enough price history yet: the model
needs 60 trading days of volatility", "no filed share count covers these
days" (checked day by day), or "the model could not be solved for these
days". Test: `test_a_recent_listing_is_short_of_prices_not_counts`.


## v5.49 — Each day's debt, one split basis, RSI and CONE on the Trade chart, the back door, the phone band

Jerry: "Then fix the debt shortcut too. Do everything else suggested as
well and give me the end result."

Everything left from the market-cap work, in one release:
- the credit monitor's debt from each day's balance sheet;
- its prices from Yahoo when Schwab is down;
- Priced for Perfection's split bug and its net debt;
- RSI and CONE on the TradingView Trade chart;
- the Railway back door;
- the phone's bottom band.

### Each day's debt from the balance sheet it had

The credit monitor's default point (short-term debt plus half the
long-term, the KMV convention) was one number for every day: Yahoo's
latest balance sheet. That was its *annual* balance sheet
(`Ticker.balance_sheet`), not the latest quarter as the card's note said.
Nvidia's long-term debt read $7.5B against $32.4B on its July 10-Q, and a
year ago it was measured against today's debt.

- **fundamentals.py:**
  - `balance_history(facts, names)`: each metric's dated series, through
    `instant_pick` (the concept every other reader uses).
  - `balance_on(history, day)`: the last value dated on or before a day.
    None before the first one, or when it is over 200 days old (the reach
    of a filed share count).
  - `stale_metrics(history, day)`: metrics reported in the last two years
    whose last value is now too old to stand for the day.
- **credit_risk.merton_series** takes the default point as a function of
  the day, the way it takes the share count. A day with neither is left out.
- **`_credit_debt`** (options_dashboard.py): the SEC history when it is
  current. Otherwise Yahoo's latest, for every day, with a note on the card
  saying so. Two companies measured this way: Plug Power's borrowings tags
  stop in 2024 while its filings go on, and Ford tags none in the standard
  fields. The card's tooltip says which source and which balance sheet.
- **Measured** (SEC, latest vs a year ago):
  - AT&T long-term $150.1B vs $128.1B.
  - Nvidia $32.4B vs $8.5B.
  - Apple $71.3B vs $78.3B.
  - Plug Power and Ford fall back to Yahoo.

### The credit monitor's prices when Schwab is down

`build_credit_risk` read Schwab's price history and nothing else. With
Schwab down the model had no history at all ("missing price history"). It
now uses `load_daily` (Schwab, then Yahoo), as the charts do.

### Priced for Perfection: one split basis, and each day's net debt

`_valuation_history` multiplied Yahoo's split-adjusted closes
(`auto_adjust=False`) by `get_shares_full`, whose counts are as reported.
Before a ten-for-one split they read a tenth of today's, so Nvidia's
market cap, and its EV/sales, read ten times low before June 2024. Its
3-year percentile and 180-day expansion were built on that cliff.

- **Share counts:**
  - First choice is the share count filed for each day (`share_history`,
    after its price check).
  - Otherwise Yahoo's counts, put on today's split basis by
    `_split_adjusted`. The counts up to each split's step are multiplied
    by its ratio.
  - The step is looked for in the month before the split, not only at it:
    Yahoo dates Nvidia's first 24.6B count June 8, two days before the
    June 10 split.
  - With no step, the counts are already adjusted and left alone.
  - Measured on Nvidia: 24.9B in July 2021 and 24.6B in May 2024 (both
    splits); before, 0.62B and 2.46B.
- **Caching:** a share history still being read is asked again in ten
  minutes, not kept a day.
- **Net debt:** taken per day from the SEC balance sheets when current.
  Otherwise Yahoo's latest is held, as before. The note says which.

Tests:
- `test_fundamentals.TestBalanceHistory` (4).
- `test_credit_risk`:
  - `TestFiledDebt` (4);
  - `test_each_day_takes_its_own_debt`;
  - `test_without_schwab_the_prices_come_from_yahoo`.
- `test_valuation_history.py` (new, 8), covering:
  - the split step;
  - a new-basis count just before the split;
  - counts already adjusted;
  - filed counts first;
  - a history still being read;
  - net debt per day and the stale fallback.

All red on the old code, except the guard for counts already adjusted.

### RSI and CONE on the Trade chart (TradingView), price and market cap

The RSI and CONE toggles only ever reached the SVG `PriceChart`, the
fallback for when the chart library does not load. On the chart Jerry
actually sees (`TVPriceChart`) they did nothing.

- **One copy of the math.** `rsiWilder(closes)` (RSI14, Wilder's
  smoothing), `rsiColor(last)` (red over 70, green under 30) and
  `coneBand(spot, iv, tDays, k)` (spot × e^(±k·IV/√252·√t)) are now shared
  helpers in charts.jsx; the SVG chart uses them too, so the two charts
  cannot drift.
- **RSI.** RSI14 on a scale of its own (`"rsi"`, fixed 0–100), in a band
  under the volume, with dashed 70 and 30 guides and a "RSI 14 58.4" label
  on the axis. The chart grows from 460 to 575px (340 to 425 on a phone)
  and every other scale (candles, volume, share strip) keeps to the top 80%
  (`withRsiRoom`), so the candles keep their height, as the SVG chart grows
  its RSI pane. Worked out like the averages: on the whole series, in
  unbroken stretches, then cut to the window, so it is warm at the window's
  first bar. In market cap it is the market cap's RSI (a day with no share
  count ends a stretch), and the legend says so.
- **Cone.** ±1σ (solid) and ±2σ (dashed) from the current price over the
  weekdays to the expiry, counted from today in New York (on a weekend
  the last bar is Friday's; the first cut counted from it), with the
  suggested strikes' average IV and `FRONT_DTE`, the same inputs the SVG
  cone used. Axis labels "+1σ $101.91" at each end. In market cap the cone
  is × today's share count (`cap.levelShares`), and hidden without one,
  like the strike lines. Turning it on fits the chart so the cone's end is
  in view; turning it off fits back. The cone has its own colour
  (`CONE_COLOR`, teal): the theme accent is an `oklch()` colour the chart
  library cannot parse (it threw "Cannot parse color").
- `el.__parts()` now has `rsi`, `rsiLines` and `cone` for the tests; the
  averages stay in `series`.

Tests (browser, test_frame_render.py), each failing on the old code:
- `test_the_trade_chart_draws_rsi_and_the_cone`: RSI 0–100, warm at the
  window's first bar on 120D, 70/30 guides, the chart grows, the RSI band
  sits under the volume; four cone lines from the last bar into the future,
  in view, log-symmetric, 2σ = 2 × 1σ, widening with √t; both off puts the
  chart back.
- `test_rsi_and_the_cone_in_market_cap`: the RSI equals Wilder over each
  unbroken stretch of market caps, and differs from the price's RSI; the
  cone is the price cone × the latest share count, point for point.
- `test_no_cone_in_market_cap_without_a_current_count`: no current count,
  no cone; the RSI stays.

### The Railway back door is shut (when ORIGIN_SECRET is set)

Cloudflare Access guards `dashboard.jerrytrade.com`, but the
`*.up.railway.app` address served the page, and `config.js` with the API
key in it, to anyone who asked it directly (OPERATIONS.md's open item,
measured against the live deployment).

- **Origin check.** With the Railway variable `ORIGIN_SECRET` set, the app
  answers only requests carrying that value in `X-Origin-Secret`, which a
  Cloudflare Transform Rule adds to the traffic it forwards (after Access
  has let it in). Anything else gets a bare `403 forbidden: origin check
  failed`: no page, no `config.js`, no API, for every method. It's checked
  in `DashboardHandler.parse_request`, before any route. The compare is
  constant-time (`hmac.compare_digest`). Comma-separated values are all
  accepted, so the secret can be rotated without a gap. There is no
  exemption by client address: behind Railway's proxy every request comes
  from the proxy, and a forwarded-for header is whatever the sender wrote.
  Unset, nothing changes.
- **`/healthz`.** `GET`/`HEAD` on exactly this path answers `ok` and nothing
  else, for a Railway health check, which cannot carry the secret. None is
  configured today.
- **The key out of the repo.** `config.js` had the API key committed in a
  public repo. The committed file now holds `apiKey: ""`. When `API_KEY` is
  set, the server appends it as it serves `config.js` (`json.dumps`, so it
  is a JS string whatever it contains). Rotating the key is now one change
  on Railway (SECURITY_NOTES.md, "Rotating `API_KEY`").
- **The watchman names it.** A 403 carrying the app's own refusal is
  reported as `ORIGIN SECRET` (the rule and the variable don't match), not
  as Access rejecting the service token.
- **The start says so.** Railway's log shows `Origin check: ON,
  X-Origin-Secret required` or `off (ORIGIN_SECRET not set)`. The secret is
  never printed.
- **Runbook.** OPERATIONS.md, "Closing the Railway back door": the steps in
  order (Cloudflare rule first, Railway variable second), how to check, how
  to back out, and rotating without a gap. The 526 runbook's step 6 now
  accepts the app's 403 as proof the certificate works. Access's own
  signed token (`Cf-Access-Jwt-Assertion`) is not checked: that needs RSA
  verification against keys downloaded from Cloudflare. Left for later,
  and said so.

Tests (red on the old code):
- `test_security.TestOriginSecret` (9): unset changes nothing; without the
  header every path, including `config.js`, gets a bare 403; a wrong or
  partial secret is refused; the right one is served; every method is
  checked; the API key still applies behind it; two values while rotating;
  `/healthz` answers `ok` and only on that exact path, for GET and HEAD.
- `test_security.TestConfigKeyFromTheEnvironment` (4): the repo holds no
  key; unset serves the file; set puts the key in, as node reads it back;
  a key with quotes stays one string.
- `test_monitor_uptime` (+1): the app's 403 is named `ORIGIN SECRET`.

The browser, smoke and failure-mode harnesses drop `ORIGIN_SECRET` from
the server's environment, as they already do `API_KEY`.

### The phone's bottom band, fixed for both readings

Jerry's iPhone 16 Pro Max, from the home screen, kept 105px of empty
background under the frame (v5.21 to v5.23). Two causes fit his screenshot
and the sandbox cannot tell them apart, so the fix is right under either:

* **The phone reports a bottom inset near 105, not 34**, and the frame kept
  all of it clear: 956 - 105 = 851, where his content stopped, to the pixel.
  The room kept clear at the bottom is now capped at 34px, the home
  indicator on a Face ID iPhone, which is all a bottom inset is for.
* **The window is ~894 tall on a 956 screen** and starts at the top of it,
  so the home indicator is already below the window and the 34px kept for
  it inside the window is an empty band. When the app runs from the home
  screen, the island's top inset is reported (so the window starts at the
  top), and the window falls short of the screen by more than 40px, that
  34px is given back and the frame runs to the bottom of the window.

Every rule that reserved `env(safe-area-inset-bottom)` (the frame's footer
in all three phone shapes, the bottom sheets, the old fixed action bar) now
reads one variable, `--sab` in styles.css:
`max(0px, min(env(safe-area-inset-bottom), 34px) - var(--vp-short))`.
`--vp-short` is set by app.jsx, in the same effect as the footer's screen
check, on load, resize and orientation change only. It stays 0 in Safari
(the window is short because of the browser's own bars), when no top inset
is reported (the window may start lower and end at the bottom edge, where
the home indicator is), and on the desktop.

If it is the second reading, the frame now ends at the bottom of the
window, but the ~62px of screen below the window is still outside it, and
nothing can be laid out there safely: drawing past the window risks putting
the action bar where it cannot be seen or tapped, the v5.18 complaint. That
part would be the next step, and only once the footer numbers confirm it.

The screen check stays in the footer, with two new marks: `sa` when the
app runs from the home screen, and `−N` when the window is N px short and
the reserve has been given back.

**What to look at on the phone:** open the app from the home screen and
read the small numbers beside the version at the bottom.
* `956·956·956·62/105·sa`: it was the inset. The band should be gone,
  leaving only the home indicator's strip.
* `956·894·894·62/34·sa·−62`: it was the short window. The band should be
  about 62px instead of 105, with the action bar at the bottom of the
  window.
* Anything else: send a screenshot of those numbers.

Tests (the first two fail on the old code):
- `test_a_reported_bottom_inset_past_the_home_indicator_is_capped`: 440x956
  with insets 62/105: at most 34px kept clear, the frame ends within 4px of
  956 - 34, nothing under the home indicator, and the footer still shows 105.
- `test_a_short_home_screen_window_takes_back_the_reserve`: a home-screen
  app (`navigator.standalone`), a 440x956 screen, an 894 window, insets
  62/34: no reserve, the frame ends within 4px of the window's bottom, and
  the footer says `sa`.
- `test_the_reserve_stays_where_the_home_indicator_may_be_inside_the_window`
  (guards, green before and after): Safari with a short window, a home-screen
  window with no top inset, and a full-height home-screen window all keep
  34px; the desktop keeps none.
- `test_ui_frame.js`: the v5.18 static guard now reads `var(--sab)`, and a
  new one pins the variable's formula and that no padding reads the raw
  inset any more.

Codex on #434, two findings:
- **The key with a stray space** (right, fixed; the test fails on the old
  code). `config.js` handed the page the trimmed `API_KEY`, while the
  API compared against the untrimmed one. A Railway variable with a
  trailing space or newline would have locked the page out of its own API.
  `_check_api_key` now trims both sides, as `config.js` does, and compares
  in constant time. Test:
  `test_the_key_the_page_gets_is_the_key_the_api_takes`.
- **"The Vercel frontend gets no key"** (not the live setup, so no code
  change). Railway serves the page and the API from one address through
  the Cloudflare domain. `config.js` on main already kept `apiBase` empty
  for that reason, so a static copy on Vercel could not reach the API
  before this change either. What was wrong is the README's quick-start,
  which still said to deploy the page to Vercel. It now describes the
  setup in use.

## v5.50 — The Earnings Whispers calendar again finds the new week by itself

Jerry, Saturday 2026-11-07: the card showed the week of September 28.
"This should always show the latest earnings post. It should be showing the
latest Pinned post."

**Why it stuck.**
- Without a paid X key, the card finds the pinned post through X's public
  profile timeline (`syndication.twitter.com/srv/timeline-profile`).
- X now answers that with `429 Rate limit exceeded` to anyone not signed in.
  Measured today, on the first request.
- So no new week was ever found. The card fell back to the last calendar it
  had (one pasted by hand in September) and labelled it "LAST WEEK" six
  weeks later.
- X's per-post feed still answers. It does not help: it needs the post's
  number, and the profile is what says which post is pinned.

**StockTwits.**
- Earnings Whispers' official StockTwits account (`eWhispers`, marked
  official) posts the same weekly calendar picture: "#earnings for the week
  of November 9, 2026" went out at 14:09 UTC on Friday, the X post at 14:14.
- StockTwits serves an account's posts through a public API with no key
  (`api.stocktwits.com/api/2/streams/user/eWhispers.json`).
- `_stocktwits_weekly` reads it, after the X lookups, and puts every post
  through the same `score_post` rules as an X post. In today's feed the daily
  "#earnings before the open on Monday…" list scores below the bar; the two
  weekly calendars (November 2 and 9) do not.
- **What the card shows:**
  - The picture is StockTwits' `default.webp`: the full 3840×2160 at about
    270 KB. "large" is only 1280px.
  - Enlarging opens the lossless PNG.
  - Both come through the dashboard's own image cache, like X's.
  - "View on X" opens the @eWhispers profile, where this calendar is the
    pinned post.
  - A "VIA STOCKTWITS ↗" pill links to the post and says why.
  - No X embed is attempted for a StockTwits post.
- **A post found on X itself is never replaced:** pinned, search, timeline
  or pasted. It carries the X link.
- StockTwits allows five cashtags a post, so its ticker chips are the first
  five names. The picture has them all.

**The newest calendar on Friday.**
- Earnings Whispers posts next week's calendar on Friday morning and pins it.
- From then on the card shows it, with a "NEXT WEEK" pill. This week's is
  one click away (‹ or Current week).
- Monday to Thursday, nothing changes. Saturday and Sunday already rolled
  forward to the coming week.

**An old calendar says how old.** The card called a six-week-old calendar
"last week's". The answer now carries `weeks_old`:
- the pill reads "6 WEEKS OLD";
- the banner reads "This calendar is 6 weeks old, not this week's."

Live check (this sandbox, 2026-11-07):
- The X timeline answers `rate_limited`.
- StockTwits gives the weeks of November 2 and 9.
- The card shows "Week of November 9, 2026", the same picture as the
  pinned X post.
- Through the dashboard the card picture is 90 KB at 1280px. That measured
  StockTwits' "large", so the card now uses the 3840px "default" (about
  270 KB). The enlarged PNG is 1.4 MB.

Tests (the new ones fail on the old code except the two guards):
- **`test_ewhispers`:**
  - `TestStockTwitsWhenXIsClosed` (5). It uses a real capture of the
    StockTwits feed, trimmed (`fixtures/stocktwits_ewhispers.json`).
  - `TestTheLatestCalendarIsShown` (3).
- **Browser:**
  - `test_the_earnings_calendar_from_stocktwits`
  - `test_an_old_earnings_calendar_says_how_old`

Codex on #435, right and fixed (the test fails on the old code): **with
an X key, a StockTwits find stopped the X search.** If the pinned lookup
came up empty, StockTwits' copy of this week's calendar ended the refresh
before the search that can bring back the X post itself. With a key, the
search now still runs. An X post, whether from search or the public
timeline, always replaces StockTwits' copy of the same week, because it
carries the X link. Test:
`TestWithAKeyXSearchStillRuns.test_search_runs_and_the_x_post_replaces_stocktwits`.

## v5.51 — The whole app audited: what was wrong, and what it shows now

Jerry: "fix the runbook and alarm. And fix anything else that might be wrong
with the app." Seven areas were read end to end. Each bug below was
reproduced before it was fixed, and its test fails on the old code.

**The alarm and the runbook (the December 26 outage, Cloudflare error 526).**
- The site was down because Railway's certificate had expired while
  Cloudflare was on Full (strict). It could not renew: Cloudflare Access
  answered the renewal's own check path with the login page.
- `OPERATIONS.md` said "keep Full (strict)". It now says **Full**, and gives
  the clicks that open `/.well-known/acme-challenge/*` and `/healthz`.
- The GitHub watchman had never been set up, so it said nothing. It works
  without a secret now, and says when it is only half on.
- The app also checks its own front door and pushes to the phone
  (`front_door.py`). The push card says whether that alarm is on.
- Reminders no longer stop after twelve failed runs. A certificate that is
  going to expire is a warning once a day, so it cannot hide an outage.

**The clock and the calendar.**
- The server runs on UTC and about fifty places read its date as New York's:
  from 7 or 8 PM Eastern it was already tomorrow. It keeps New York time now.
- Weekly options expire on Thursday when that Friday is a holiday. The app
  offered Friday, January 1. One rule for it: `market_calendar.weekly_expiry`.
- A week counts in the statistics once its last session is over
  (`week_finished`). It counted from Tuesday morning.
- No readings, scans or pushes on a market holiday. Half days close at 1 PM.
- 2027's inflation and jobs report dates come from the BLS schedule. The
  economic calendar is US only.

**Prices.**
- The six default stocks (AAPL, TSLA, NVDA, SPY, MSFT, META) had made-up
  prices in `data.js`, drawn as live whenever a load failed. They are gone.
- Today's daily bar closes at the bell, not at the after-hours print.
- With no live price, the page uses the last daily close.
- The watchlist board shows a real 35% day; it had kept the old price.

**Options.**
- A strike with no bid was priced at its ask or an old trade, and could win.
  No bid is no credit now.
- Same-week sales are judged on the sessions left. Monday to Friday counted
  as 2.8 sessions, so options sold too cheap showed a profit.
- "When to sell" priced the call at up to four times what the chain charges.
- An iron condor has to pass on both sides, not only the put side.
- A condor's touch odds are "at most" (≤): its two sides are added, and one
  week can touch both.
- Schwab's -999 ("could not compute") was read as a volatility of -999%.
- Worth Selling Today refuses names marked dangerous, and any report that
  falls inside the option it picked.
- IV rank compares 30-day volatility with 30-day volatility. The front
  week's number went into the history, and was ranked against it.
- Earnings vol crush works again, and is read from option prices.
- Recorded sales are graded once, on the close that settles them.

**Earnings.**
- One measure of how far a report moved the stock, used by all three places
  that show it. For Meta they said 7.8%, 1.7% and 0.6%.
- The ladder is called **Earnings move ladder**. Its "sellers won" was the
  stock's own volatility and never an option price, so it says USUAL or
  BIGGER instead.
- The earnings card compares a quarter with its own estimate. It had used
  the next quarter's: Nike "+11%", Micron "−7%", neither real.
- Earnings Opportunities prices an option that is still alive at the report,
  and shows the reaction day's move, not today's.

**Company numbers.**
- Debt and cash are read off one balance sheet at a time. Oracle came out
  with $25B of net cash; it has about $100B of net debt.
- A company whose borrowings can't be told is N/A, not zero.

**Scanners.**
- Premium Edge and the Gap Scanner read the watchlist board again; they asked
  for a field it does not have, so nothing was ranked.
- Gap Scanner, Range Scanner, Best Setup, Sold Into Strength, Reversal Radar
  and the pattern watches no longer count an unfinished day or week as a
  finished one, or a refused call as "nothing happened".
- A bearish pattern had its target, stop and invalid price on the wrong side.

**Alerts and research.**
- One analyst note is one push, and one the service refused is tried again.
- **Ask AI turned ">" into "≤" without a word.** It reads such words now, and
  says so when it can't. An alert saved before this may hold the turned rule:
  read its line again.
- A 13D raises the hedge-fund alert again (EDGAR renamed the form in
  December 2024), names the right company, and comes with the tab closed.
- "Palantir joins the S&P 500, replacing Etsy" no longer tags Etsy as joining.
- An amended insider filing is not a second trade.
- Korea Lead scores its Fridays too.

**What you save.**
- Two saves at once no longer lose one, a damaged file is kept aside, and a
  save that failed says so.
- Every saved position can be read, from whichever screen it came. One kind
  left the page blank on every reload.
- An open tab no longer writes its old watchlist over the one saved on the
  phone.
- The Schwab sign-in survives a restart, and counts its seven days from the
  sign-in. The import reads options and ETFs; it had dropped every option.
- A closed position reaches the trade journal, which is what the win rate
  counts. Nothing ever did.

**More company numbers.**
- Splits are applied by the date of each filing (Netflix's ten for one), and
  market cap uses the newest share count on file.
- A figure a company stopped reporting is N/A, not its last value from years
  ago. Return on equity counts common shareholders only.
- When SEC's data does not have a company's last report yet (Citi, Duke,
  NextEra), it says so and gives no rating.
- A restatement, late report or reverse split is found again; the check never
  looked at a single filing.
- Insurance brokers are not valued as insurers, nor property managers as
  property trusts.
- Low confidence lowers the buy zone, as the page always said it did.
- When even a company's slow years beat the 40% growth limit, bear, base and
  bull were one case weighed three times (NVIDIA: "55.6% a year"). Its
  expected return is N/A, with the reason, and no option is ranked by it.
- Treasuries: inflation "over a year" is twelve months again (October 2025 was
  never published, so it was thirteen), and last year's curve is not today's.

**Backtests and flow.**
- A stop fills at the open when the stock gaps through it. Covered calls count
  the shares, the cash and the dividends. Most results come out lower.
- Unusual Whales flow reads the fields the service really sends, and a failed
  call says so instead of showing an empty list.
- "When to sell" starts the next week at the closing bell.

**The page.**
- One stock that did not load hid every tab. Now only the tabs built from it
  wait, and the Schwab sign-in stays on Manage.
- An answer that arrives after you moved to another stock is dropped.
- Refresh, auto refresh and Scan ask again; they often redrew the saved copy.
- Text on the green buttons was near-black: forty styles asked for colours
  that do not exist. A check now fails on any such name.
- Blue was the 200-day average on the chart and the 21-day in its legend.
- "]" changed the expiration and the tab at once. Shift with the bracket moves
  the expiration.
- A roll lands on a real expiry, including holiday weeks.
- The Flow tab says why it is empty.
- Monday to Friday is four days, not five. Yearly yields on the Trade tab were
  up to a fifth too small.
- The probability cone was a fifth too wide.
- On a computer set to Pacific time, Friday's option was read as Saturday's, and
  a position added by hand was saved that way.
- "By buffer" used a strike that does not exist, at $0, when the chain had none
  that far out. It uses the nearest real one and says so.
- An unknown earnings date is not "Clean", and an economic calendar that did
  not load is not "No major catalysts today".
- A backtest the server lost in a restart ends with a message, not a spinner
  for ever.
- Korea's session is the stock market's date, not the currency's.
- A missing delta or bid stays missing. The Trade tab filled in 0.20.

**Live check.** The app was run here against real SEC, Yahoo and Treasury data
and walked tab by tab, as a desktop and as a phone, light and dark: no page
errors, nothing wider than the screen. Not checked live: Schwab and Unusual
Whales, which need keys that only the server has. Their field names come from
their own documentation.

## v5.52 — This week's high and low: how much room is left

Jerry, on Weekly returns history and Day of week: "make it 10x better. Keep it
very simple yet much more powerful under the hood."

- **A new card** says in one line whether the week's high and low are in, with
  the chance of each, the likely end, and the prices passed 1 time in 5 and 1
  in 10. It moves with the price and the clock (`/api/week_extremes`, every 30
  seconds on screen).
- **Weekly returns history** draws this week as a bar like the others, with
  the room it still has on each side. It was a single dot.
- **Day of week** shows the chance this week's high and low land on each day,
  beside what is usual. The old counts are in the table below. "Highs cluster
  Friday" is gone: a stock's favourite day does not repeat.
- **Sell timing** (the premium curve) takes its target day from the same
  forecast.
- **The engine** (`week_extremes.py`) is measured on ten years of daily and
  two of hourly prices, and graded on years and stocks it never saw. The card
  shows its record on the stock in view, good or bad. `WEEK_EXTREMES.md` has
  the method, the scores, and what was tried and left out.
- It does not find the exact top. Orders at its prices filled no closer to it
  than a fixed line did, and the card says so.

## v5.53 — One better forecast behind every strike

Jerry: "increase and check all my math ... simpler, but the calculation behind
it much more sophisticated."

- **Every seller's number was graded** on 134 stocks and ten years. Weekly
  Sell's "15%" call was passed 32% of the time when the stock was wild and 30%
  with a report due. It is now 17% and 19% (`MOVE_FORECAST.md`).
- **One forecast** (`move_forecast.py`) now feeds Weekly Sell, When to sell,
  Best Setup, the Sell board, Premium Edge and the Investment tab. Report days
  are taken out of the past and put back when one is ahead.
- **Best Setup** no longer lets "it is stretched, fade it" overrule a better
  trade. The lean breaks near ties, which is what it was measured to be worth.
- **The Sell board's event mode** priced a sale through a report without the
  report's move. It adds it, and refuses when past report moves are not known.
- **Spike** is measured from the price now, by the hour, on hourly bars. It
  had charged three to four times the real cost by the afternoon and did not
  notice a report day. A safety margin covers the biggest runs. Three confusing
  columns are gone.
- **Patterns** says what to expect, not what the past flattered. Its "reliable"
  ones claimed 61% and 44% came true. It would now have said 43%.
- On a phone, stacked tables no longer push their right-hand numbers off the
  screen, and a pattern's sentence is no longer one letter wide.
- Without report dates each engine keeps its old method and Weekly Sell says so.
