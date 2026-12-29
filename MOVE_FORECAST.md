# How far a stock should move

`move_forecast.py` · `data/move_forecast.json` · `move_forecast_fit.py` · v5.53

One forecast behind every seller's number: Weekly Sell's zones and assignment
odds, When to sell, Best Setup's touch odds, the Sell board, Premium Edge's
"is this premium rich" and the Investment tab's volatility block.

## What was wrong

- **Odds were counted, not sized.** Weekly Sell counted how often past weeks
  finished past a strike, calm and wild ones alike. When the stock was wild,
  the "15%" call was passed 32% of the time. When it was calm, 10%.
- **A report was in the wrong place.** Its jump stayed in the forecast for a
  month after (about 14% too high, just when premium is sold), and was missing
  from the odds in the week it was due ("15%" came true 27 to 30%).

## How

1. Days that traded on a report are taken out of the history.
2. The forecast is the average of the blend the app always used and a fit on
   how the stock moved over the last days, weeks and year, and on which way it
   has gone lately. A stock that has just fallen moves more, both ways.
3. Each past window is measured against what was expected at the time and
   replayed at the size expected now, for the sessions really left.
4. With a report before the expiry, this stock's own usual report move is
   added. With fewer than three on record, nothing is claimed.

Without report dates every engine keeps its old method, and Weekly Sell says so.

## Scores

Fitted on 69 stocks before July 2023. Scored on later dates and on 65 other
stocks. `study` in the data file has every row.

How often the stock finished past the "15%" put / call, five sessions out:

| When | Old | New |
|---|---|---|
| calm stock | 11% / 10% | 17% / 17% |
| usual | 16% / 15% | 16% / 16% |
| wild stock | 21% / 32% | 13% / 17% |
| report before expiry | 27% / 30% | 17% / 19% |

Over 1, 3 and 5 sessions, at 5, 15 and 25%, the average gap between claimed and
real went from 7.6 points to 1.4. The forecast itself misses by 8% less at five
sessions (14% less in the month after a report), on the loss used for
volatility forecasts. It also beat picking a "best model" per stock.

The old column is Weekly Sell's history side alone. The card also uses the
option market's odds and keeps the more careful of the two.

## Tried, and what it showed

- **Direction after a streak, a stretched week or a 52-week extreme**: a coin
  flip at 1, 5 and 21 sessions, in both halves of the data.
- **Best Setup's lean** (range, streak, swing), graded on its own rules: about
  2 points of odds over a month, nothing over a week. It used to overrule the
  better trade. Now it breaks near ties.
- **The index's own volatility** as an input: a little better past two weeks,
  no better inside one. Left out.
- **Spike** (same-day calls above a run) read the day from the wrong place and
  charged three to four times the real cost by the afternoon. Measured again by
  the hour: `SPIKE_FADE.md`.
- **Patterns.** Those found on data to June 2023 and labelled "reliable"
  claimed 61%. Over the next 3.5 years 44% came true, against 39% on any day.
  About a fifth of a pattern's edge lasts, whatever its label. The tab now says
  what to expect on that basis, ranks by it, and the label reads "held up so
  far".
- **Stretch.** Its odds held on later years: within 2 points for a day, within
  4 for a week, on the careful side for calls.
- **Recovery** already carried an honest test on unseen years. Left alone.

## Limits

The stocks are today's watchlist, so names that vanished are missing. Stretch
still counts the whole of the day in which its line was reached, so late in a
day it is more careful than it needs to be. Expected value is only as good as
the quotes: none of this could be checked against past option prices.
