# Jerry's Setup — Options Trading Dashboard

A live options trading dashboard that pulls data from Yahoo Finance, scores 26 strategies, visualizes vol skew + GEX + payoff curves, and runs a multi-ticker scanner across your watchlist.

## Quick start (local)

```
pip install -r requirements.txt
python options_dashboard.py --serve --port 8765
```

Open http://localhost:8765/ in a browser. The page calls `/api/ticker?symbol=...` which the same Python process answers.

## Architecture

**Backend.** `options_dashboard.py` is still the HTTP entry point — stdlib `http.server`, every `/api/*` route — but it is no longer where the work happens. Most features now live in their own Python modules that it imports and wires: `gap_engine.py` / `gap_scan.py`, `invest_engine.py` / `invest_scan.py` / `fair_value.py` / `peers.py`, `korea_lead_engine.py` / `korea_lead.py` / `korea_research*.py` / `korea_capture.py`, `strat_states.py` / `gex_engine.py` / `market_state.py`, `backtest.py`, `patterns.py`, and others. The consistent split is a pure engine (mathematics, no I/O, no clock) beside a stateful module that owns fetching, caching and disk. Market data comes from Schwab first where a real quote is needed, with Yahoo as a fallback. Tunables live in `thresholds.json`, overridable key by key from `<data_dir>/thresholds.json`, and the effective config is hashed onto the results it produced.

**Frontend.** The layout is a PERMANENT FRAME with one scrolling hole in it: `.shell` is a viewport-height three-row grid — the ten market charts and the grouped section bar on top, the two bottom feeds and the version line underneath, the four high/low rails fixed in the margins — and `.main` is the only element that scrolls. That is why the charts and feeds are on every destination rather than merely rendered somewhere in an 11,000-pixel document. See `UI_FRAME.md`. React source in `.jsx`, compiled by `node build_frontend.js` — there is no Babel in the browser. That script compiles the JSX to readable committed `.js`, minifies everything through esbuild into `dist/`, pre-compresses each asset to a `.gz` sibling, and stamps content hashes so a changed file gets a new URL. Several heavy tabs — Gap Scan, Investment, Backtest, Patterns and others — are lazy chunks that are not `<script>` tags in `index.html` at all; `LazyTab` injects them the first time that tab is opened. `config.js` is deliberately left unminified; the server adds the API key to it as it serves it, from Railway's `API_KEY` (v5.49). Run the build after any `.jsx` change; deploy machines never run node.

**Korea Lead** is not a tab. It is a quantitative layer that renders at the top of Gap Scan, with its own research endpoints behind it (`/api/korea_lead`, `/api/korea_research/*`, `/api/korea_forward/*`) and a background thread that archives point-in-time Korean state and a pre-open prediction record each session.

**Deployment.** Railway starts the Python server from `Procfile`; it serves both the API and the built frontend out of `dist/`.

## Deploy to your phone

See `DEPLOY.md` for the full walkthrough. Short version:

1. Push to a private GitHub repo
2. Deploy to Railway (auto-detects Python, runs from Procfile). It serves the
   page and the API from one address; `config.js` keeps `apiBase` empty for
   that reason. The live setup is Railway behind Cloudflare Access on its own
   domain (OPERATIONS.md). A static copy on Vercel (`vercel.json`, the
   original setup) cannot reach the API and is not used.
3. Set `API_KEY` on Railway (the server hands it to the page through `config.js`; nothing to edit)
4. Add the dashboard's address to your iPhone home screen

## Files

| File | Purpose |
|------|---------|
| `options_dashboard.py` | HTTP entry point; wires the feature modules listed under Architecture |
| `build_frontend.js` | Compiles JSX, minifies to `dist/`, pre-compresses, stamps versions |
| `requirements.txt` | Python dependencies (Railway reads this) |
| `Procfile` | How Railway starts the server |
| `vercel.json` | Tells Vercel this is pure static |
| `config.js` | Frontend runtime config (API base; the server adds the key from `API_KEY`) |
| `index.html` | Entry point, loads everything |
| `app.jsx` | Main React app |
| `charts.jsx` | All SVG chart components |
| `strategies.jsx` | 26 strategies + payoff math + reference docs |
| `tooltips.jsx` | Glossary popovers |
| `tweaks-panel.jsx` | Theme + layout settings drawer |
| `data.js` | What `/api/ticker` last answered for each symbol, and small date and statistics helpers (no demo prices since v5.51) |
| `styles.css` | All styles, including mobile-friendly breakpoints |
| `strat_states.py` | Candle-state engine (1 / 2U / 2D / 3) and calendar bucketing — pure |
| `gex_engine.py` | Gamma exposure by strike and the Black-Scholes flip profile — pure |
| `market_state.py` | Live layer for the Sectors and Market Context tabs |
| `tab-strat.jsx` | Sectors, Market Context and Gamma Exposure (one lazy chunk) |
| `setup_engine.py` | Best Setup: the decision layer — delta ceiling, gamma modifier, scoring — pure |
| `setup_scan.py` | Best Setup: gathers the layers, measures how far the stock actually travels |
| `tab-setup.jsx` | The Best Setup card on the Trade tab (lazy chunk) |
| `CANDLE_STATES.md` | How the candle states, sectors and gamma exposure work |
| `setup_board.py` | Worth selling today: ranks the watchlist by how rich the premium is — pure |
| `BEST_SETUP.md` | How the one recommendation is built, and what it refuses to do |
| `sp_probability.py` | Short premium: P0 / P(touch) / P(profit) / early targets / tail at the contract's horizon — pure |
| `sp_evidence.py` | Short premium: each stock's measured breach history, shrunk toward peers and the universe — pure |
| `sp_engine.py` | Short premium: six gates in order, Sell Quality, modes, objectives, the plain-English defence — pure |
| `sell_scan.py` | Best Sales Today: rides the Premium Edge chain pass, keeps the board, records every row shown |
| `sp_forward.py` | Best Sales Today: grades recorded rows after expiry and builds the calibration tables |
| `tab-sell.jsx` | The Best Sales Today card at the top of the Trade tab (lazy chunk) |
| `SHORT_PREMIUM.md` | The short-premium engine: gates, probabilities, validation results, the honest ledger |
| `spike_evidence.py` | Sold into strength: what a stock does after it has already run, in its own sigma — pure |
| `spike_scan.py` | Sold into strength: today's runs, same-day chains, ranked by credit minus measured settlement |
| `market_calendar.py` | Which days the market actually trades — holidays, 1:00 PM half days, observed dates — computed, not listed; pure |
| `hf_registry.py` | Named Fund Watch: who is watched, under which EDGAR identities, READABLE or OPAQUE — pure |
| `hf_sources.py` | Named Fund Watch: EDGAR 13F tables, cover pages, 13F-NT successors, structured 13D XML, daily index, CUSIP→symbol, feeds — evidence rows with two dates |
| `hf_watch.py` | Named Fund Watch: per-manager record, quarter diff, UNKNOWN rule, lazy refresh, watchlist overlay |
| `hf_pulse.py` | Hedge Fund Pulse: the weekly questions answered — streaks, 2/4/8/12-week persistence, percentiles, crowding, confidence by evidence class — pure |
| `hf_scan.py` | Hedge Fund Pulse: gathers CFTC Leveraged Funds, FINRA short interest and short volume, ETF flows, sector tide, Form PF and the prime-broker headlines; stores one reading and every report revision a week, forever |
| `hf_press.py` | The prime-broker channel: turns wire headlines quoting Goldman, Morgan Stanley and JPMorgan into evidence rows, and refuses the return stories, the foreign books and the headlines that cite no bank — pure |
| `hf_grade.py` | The outcome grader: what the market did over the 1, 2, 4 and 8 weeks after each reading, with base rates, Wilson intervals and episode counts — records what followed, never claims positioning predicts returns — pure |
| `hf_replay.py` | Recomputes the four weekly answers for past weeks from the data as it stood then, calling the board's own verdict functions — a question is replayed only when every input that decides it today was public that week — pure |
| `hf_names.py` | Which stocks the readable books agree on, from the watched managers' own filings — an opaque book is never counted as a view, a put is never counted as ownership, and it says "among their ten largest" rather than "most owned" — pure |
| `hf_alert.py` | Decides which board changes deserve a notification — on a change never a state, never the same event twice, the first run primes and stays silent, and an anonymous alert can never name a fund — pure |
| `hf_report.py` | The weekly report: the Pulse, the Named Fund Watch and the press assembled into one stored document, with conflicts printed and a compare-with-week-N diff — pure |
| `tab-spike.jsx` | The Sold Into Strength card near the top of the Trade tab (lazy chunk) |
| `week_extremes.py` | This week's high and low: the chance each is already in, where it should end, the prices reached 1 time in 5 and 1 in 10, which day it lands on, and its record on the stock — pure |
| `week_extremes_fit.py` | The study behind it (offline): fits `data/week_extremes.json` and scores it on unseen years and stocks |
| `move_forecast.py` | How far a stock should move over the next sessions, report days left out: the one forecast behind strike odds, sell zones and rich premium (`MOVE_FORECAST.md`) — pure |
| `move_forecast_fit.py` | The study behind it (offline): fits `data/move_forecast.json` and scores it on unseen years and stocks |
| `spike_left_fit.py` | The study behind Spike's odds (offline): how far a stock that has run still goes, by the hour; writes `data/spike_left.json` |
| `stretch_evidence.py` | At the line: what a stock does AFTER it reaches its usual weekly or daily high/low — first-crossing events, outcomes measured from the crossing bar on, both sides, pooled in sigma when thin — pure |
| `stretch_scan.py` | At the line: the watchman. Free stage 1 off the board, one bounded chain per crossed name, READY/CROSSED with reasons, one alert per symbol/side/expiry remembered across restarts, runs whether or not the tab is open |
| `tab-stretch.jsx` | The At the line board at the top of the Trade tab, and the "After it reaches the line" card on Analyze (lazy chunk) |
| `WEEK_EXTREMES.md` | This week's high and low: how the forecast works, how it was tested, what did not work and was left out |
| `STRETCH.md` | What was measured about waiting for the line (it is a coin flip whether the week closes back inside it), the like-for-like check against selling Monday, what was taken from the outside brief and what was left out |
| `tab-hedge.jsx` | Hedge Funds tab: the Pulse (aggregate), the Named Fund Watch (per manager) and the Weekly Report, the first two kept apart on purpose (lazy chunk) |
| `SPIKE_FADE.md` | What was measured about spikes, why sigma is the ruler, and what the feature refuses |
| `HEDGE_FUND_INTEL.md` | Hedge fund intelligence: source audit (verified September 6, 2026), what updates daily/weekly/quarterly, evidence classes, and the three-phase design |
| `UI_FRAME.md` | The permanent frame: what was measured, where things mount and why, and the feature-preservation checklist |
| `test_ui_frame.js` | Guards for the frame — the page cannot scroll, ten charts at every width, the navigation groups partition the thirty destinations |
| `test_frame_render.py` | The frame stays inside the viewport with a production-sized news tape — the check that would have caught the track-inflation defect |
| `test_page_truth.py` | The page shows what the server said or nothing: no made-up quotes, no symbol's numbers under another's name, no saved position that takes the page down (v5.51) |
| `assets/app-logo.png` | Brand logo |

## Environment variables (production)

Set on Railway:

- `API_KEY` — required header value for all `/api/*` requests. Empty = no auth (don't use in prod).
- `ALLOWED_ORIGIN` — CORS origin allowed. Set to your Vercel URL.
- `PORT` — Railway sets this automatically.
- `GEX_DEV_FIXTURES` — set to `1` to serve a clearly-labelled synthetic option
  chain on the Gamma Exposure tab when the broker has none. **Off by default,
  and it should stay off in production** — see `CANDLE_STATES.md`.

## Updating

```
git add .
git commit -m "what changed"
git push
```

Both Railway and Vercel auto-redeploy.

## Unusual Whales (optional)

Add your UW API key to `~/.jerry-dashboard/.env`:
```
UW_API_KEY=your_token_here
```

Then `jerry restart`. The sidebar will show a blue UW pill with current minute quota when connected. Endpoints exposed: `/api/uw/health`, `/api/uw/flow_alerts?symbol=XYZ`, `/api/uw/option_chains?symbol=XYZ`, `/api/uw/greek_exposure?symbol=XYZ`, `/api/uw/net_premium?symbol=XYZ`, `/api/uw/market_tide`, `/api/uw/sector_flow`. Caching and rate-limit aware throttling are handled in `unusual_whales_client.py`.
