# Sold into strength — today's runs, priced (v4.82, measured again in v5.53)

A stock has run hard today. Its same-day calls are briefly rich. Is a strike
above where it is now worth selling?

`spike_evidence.py` · `spike_scan.py` · `spike_left_fit.py` ·
`data/spike_left.json` · `tab-spike.jsx` · `GET /api/spike*` · top of the Trade tab

---

## 1. What decides the trade

**Credit minus what such a call has cost its seller at the bell.** Not a
probability, which cannot price a sale; not a score, which cannot be checked
against a fill. The credit is the **bid**, the only price a resting sell order
is promised.

## 2. How the cost is measured

74,835 readings from 139 stocks, 2024 to 2026, on hourly bars: every time a
stock stood at least one normal day's move up, seen at the open and at each
hour, what it did **from that price** to the bell. Three things matter:

- **How much of the session is left.** At noon a stock up 2 sigma still moves
  about 0.6 sigma. With half an hour left, about 0.25.
- **How big the run is.** A stock up 5 sigma has roughly 1.3 times as far to go
  as one up 2.
- **Whether it reported.** A report day has about a third more still to come.

The unit is the stock's own 20-day daily sigma, so one table serves a quiet
stock and a wild one.

## 3. What was wrong before

The old tables came from daily bars and began at a level the session had only
*touched*. Read at noon they said 26% for a strike half a sigma above the
price. It was 15%. By late afternoon, 26% against 7%. The cost was three to
four times too high, so good sales were being refused. And a stock trading on
its own report was priced like any other.

## 4. Scores, on data the fit had not seen

How often the stock closed above the strike, claimed / real:

| Strike above the price | 2026 | Stocks left out |
|---|---|---|
| 0.25 sigma, ordinary run | 25% / 24% | 24% / 25% |
| 0.5 sigma, ordinary run | 13% / 11% | 11% / 12% |
| 0.5 sigma, report day | 24% / 24% | 23% / 25% |
| 0.5 sigma, run of 5+ | 27% / 23% | 26% / 32% |

**The weak spot is the biggest runs.** On the stocks left out, they cost about
twice the average expected. Those are the few that squeeze. So for a run of 3
sigma or more, and on a report day, the cost charged is half as much again as
the average. That covers most of the gap, not all.

The clock takes the bell from `market_calendar`, so a 1:00 PM close is a
shorter day and not a normal one half over. When report dates do not load the
stock is priced as if it had reported.

## 5. The funnel

| Stage | Cost | What it does |
|---|---|---|
| 1 | free | Ranks the board by today's move **in the stock's own sigma** |
| 2 | one bounded chain call per name | Same-day expiries only, every call above the current price |
| 3 | free | Prices each strike against the measured record and ranks by edge |

The worker starts on the first read and dies when the market shuts or nobody
is looking, so an eager board costs nothing idle. It refreshes every two
minutes while open — same-day premium decays by the minute.

## 5a. What stage 1 is allowed to spend

**The move comes from a live quote, not the board** (v5.16). The watchlist
board is rebuilt at 9 AM and 6 PM, so its `last` and `change` are hours old
by mid-morning — a run that started after the rebuild was invisible to this
board until the evening. Stage 1 now reads one quote call per hundred names
every pass and falls back to the board only for a name a call cannot answer;
the payload reports `quotes_live`.

The watchlist is 1,289 names and several hundred of them are green on an
ordinary day. Judging a move in sigma needs the stock's volatility, and the
first version fetched daily bars for every green name to get it — hundreds
of broker calls against a shared 110-a-minute budget, every morning, before
knowing whether any of them was a candidate. It would have worked and
starved the rest of the app doing it.

Volatility moves slowly, so it is cached per symbol for four days and
persisted to disk across restarts. A pass answers every name it already
knows for free, then spends bars on at most `cold_fetches_per_pass` (40) of
the ones it does not — biggest movers first, so the cache warms on the names
most likely to matter. The payload reports how many are still warming.

## 6. Refusals

- **Takeover and merger spikes are never listed.** That is the one move that
  does not come back.
- No real bid, spread past the limit, or thin open interest.
- An underlying too thin to manage the position in.
- A credit that does not clear the measured settlement by the configured
  floor — which is most strikes, most days.

Every refusal keeps its reason and is shown on the card.

## 7. Limitations, stated plainly

- **The record is drawn from names that still exist**, which omits the spikes
  that were acquired and never came back. That is the tail that hurts a call
  seller, and why takeover headlines are refused outright.
- Two and a half years of hourly bars, one kind of market. The biggest runs are
  the fewest on record.
- It is not checked against past option prices or your own fills.

## 8. Endpoints

`GET /api/spike?top=` · `/api/spike/detail?symbol=` · `/api/spike/status` ·
`/api/spike/config`. Every floor lives in `thresholds.json` under `spike`.

## 9. Tests

`test_spike_evidence.py` · `test_spike_scan.py` · `test_market_calendar.py` ·
`test_spike_ui.js` · HTTP smoke. A further strike is never more likely nor more
expensive, touch is never rarer than close, less time is never more risk, and
the shipped scores on unseen data are held to 6 points.
