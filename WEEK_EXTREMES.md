# This week's high and low

`week_extremes.py` · `data/week_extremes.json` · `week_extremes_fit.py` · v5.52

The Weekly returns chart drew one line at the middle of the last weekly highs
(and one for the lows). Day of week counted which day they had landed on.
Neither knew what the week had already done, how wild the stock is now, how
much of the week is left, or that a report is due.

## What it answers

From wherever the week stands, for the high and for the low:

- the chance it is already in;
- where it should end (the middle case), and the prices passed 1 time in 5 and
  1 time in 10;
- the chance it lands on each day of this week, beside what is usual.

From the closing bell of the last session it is about the next week.

## How

What is left of the week is a reach up and a reach down from the price now.
Both are measured in units of what this stock should travel in the time left.

1. **How wild it is now.** Each day's gap and range, averaged with half-lives
   of 3, 10 and 60 days. Days that traded on a report are left out.
2. **How much time is left.** Sessions, and the hour while the market is open.
   A half day is stretched to a full one. The first hour uses up about a third
   of a day's range.
3. **How wild today is** against a usual day.
4. **A report still ahead** adds the size of this stock's own last eight
   report moves, leaning on the ordinary stock's until it has several. Once
   the report is out, 0.6 of that size is left at the open and 0.2 an hour on.

The shape of the reaches is counted from real weeks, not assumed.

## How it was tested

Fitted on 69 stocks, weeks before July 2023 (hourly tables: weeks before
January 15, 2026). Scored on the weeks after that, and on stocks it never saw.
The scorecard is in `data/week_extremes.json` under `study`, and a test holds
it to within five points (seven on fewer than 1,000 cases).

| It said "already in" | It was, from the close | During the day | On a report day |
|---|---|---|---|
| 25% | 25% | 24% | 21% |
| 55% | 54% | 53% | 57% |
| 75% | 74% | 74% | 74% |
| 85% | 84% | 84% | 86% |

Average miss of the final weekly high, in units of the stock's usual week
(19,398 full weeks since July 2023). The lows are the same story:

| | Before Monday | After Mon | After Tue | After Wed | After Thu |
|---|---|---|---|---|---|
| The dashed line | .547 | .547 | .547 | .547 | .547 |
| The line, or the high so far if above it | .547 | .497 | .428 | .337 | .253 |
| This | .516 | .400 | .294 | .182 | .080 |

Two sessions in, it missed by less than the line on every one of the 135
stocks with enough history, by about a third in the middle case.

A line meant to be passed 1 week in 10 (the 90th percentile of the last 15
weekly highs) was passed 35% of the time with a report ahead and 25% when the
stock was running hot. This was passed 11% and 9%.

## What did not work, and is not used

- **The favourite day.** The day a stock's high landed on most in its last 15
  weeks held the next one 24.7% of the time. That day holds 24.5% for any
  stock. The usual week has its high on Friday (29%) or Monday (25%) and its
  low on Monday (33%) or Friday (25%).
- Momentum, last week's move, the position in the range, the VIX.
- **A better resting price.** Orders at the dashed line, at this forecast, or
  at a line moved every day all ended about the same distance from the week's
  top (about 2.8% in the middle case) at the same average price. The forecast
  says how much room is left. It does not find the top.

## Limits

- The universe is today's watchlist, so names that have vanished are missing.
- Hourly history reaches back two years only.
- Report dates come from Yahoo. When they cannot be read the card says so.
- With Schwab down the price and today's range come from Yahoo. With neither,
  while the market is open, there is no forecast.
- A bad history (a missing day, a split not in yet, under 60 days) gets a
  reason, not a number.

## Running the study again

    python3 week_extremes_fit.py --data DIR --fetch
