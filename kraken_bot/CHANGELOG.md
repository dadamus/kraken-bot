# Changelog

## 2.15.1
- **A daily cycle cut off by a restart runs again.** `.last_run` was written before the cycle, so a
  restart in the middle left the day marked as done without a decision. The day now counts as done only when
  the cycle has ended; one cut off earlier starts again after the restart, at most 3 times a day.
- **Not once real orders may have gone out.** A live cycle notes in `.last_run` that it is about to trade. Cut off
  after that it is not repeated (it could open the same position twice); an alert asks to check Kraken instead.
- A cycle that fails on its own (e.g. no Anthropic credit) still waits for the next day. Deleting `.last_run`
  still runs today's cycle again.

## 2.15.0
- **A stop the model raises keeps `min_stop_atr` from the price.** Only a new stop had that distance; a
  raised one went wherever the model put it. On 2026-12-15 the model itself noted the BTC stop was "just
  under the price". A raised stop is now capped at `min_stop_atr` daily ATRs below the price (to leave at
  once the model has "sell"); a stop already tighter (e.g. break-even) stays.
- **Buffer off visible levels** (`stop_buffer_atr`, default 0.25, `0` = off). The model sets its stop just
  under a level it can see, where many other stops sit: the BTC stop at 40 750 (bought 2026-12-07 at
  44 625, 1.1 ATR) sold on 2026-12-15 at 07:51, 60 EUR above the day's low of 40 690, and BTC was at
  42 960 six hours later. The model's level now goes 0.25 ATR lower, and under a round number it sits
  within 0.1 ATR above. With today's settings (`min_stop_atr` 1.5) that stop would have been about 39 100 (1.5 ATR below the
  decision price of 44 263).
  Applies to new and raised stops, not to trailing or break-even ones. A wider stop means a smaller buy
  when `risk_per_trade_pct` is on.
- **The stop order on Kraken fires on the index price** (`stop_trigger`, default `index`, or `last`). A
  wick in Kraken's own book alone no longer sells; Kraken falls back to the last price while its index
  feeds are down. A resting order on the last price is replaced once after the update.

## 2.14.1
- **A transfer to the derivatives wallet is counted once.** Kraken books such a transfer as two ledger
  entries: on 2026-12-11 one 50 EUR transfer to the derivatives wallet showed up as two "transfer /
  spottofutures" entries of -50 EUR at the same moment, while the balance went down 50 once. The bot
  counted both, so the return reference (`start_eur`) and the "do nothing" benchmark dropped by 100 EUR
  instead of 50. The return in the panel was about 17 points too high, and the drawdown halt measured
  from a reference 50 EUR too low. An entry with the asset and amount of a move already counted, under the
  same ledger reference (`refid`, now kept with each record) or at the same moment, is skipped.
  A double count from before is repaired on the first sync after the update (the reference goes back up
  by 50 EUR, the log says so).

## 2.14.0
- **Break-even stop** (`breakeven_r`, default 1, `0` = off). Once the highest price since the purchase is
  1x the initial risk (the entry price minus the stop set at the buy) above the entry price, the stop moves
  to the entry price plus the sale's fee and slippage, and the stop order on Kraken follows. The trailing
  stop alone needs a 2-ATR rise before it reaches the entry price; with today's open BTC position (entry
  44 625, stop 40 750, ATR 3 439) break-even comes at 48 500 instead of about 51 500. Once per position,
  only when tighter than the stop, never at or above the current price; checked on every refresh like the
  trailing stop. The stop set at a buy is kept as `initial_stop` (a position from before 2.14.0 takes its
  current stop), and the model sees `stop_at_breakeven` in its portfolio. On by default: it acts on the
  open position as soon as the add-on is updated.

## 2.13.0
- **Stops by volatility, buys sized by risk** (both off by default). `min_stop_atr` sets how many daily ATRs
  a new stop keeps below the price at least (was always 1). `risk_per_trade_pct` caps a buy so that a fall
  to its stop costs at most that share of the equity, fees and slippage of the buy and the sale included: a
  wider stop means a smaller buy, and every stop costs about the same. Why: the fixed 8 % stop was 1.2-1.6
  ATR in late November and only about 1 ATR in December 2026 (BTC's daily range 7.9 %), so one ordinary day
  could sell the position. The other limits still apply and the smallest wins; `stop_loss_pct` remains the
  outer limit, so raise it (e.g. to 20) together with these. The decision log shows the risk of each buy
  ("risk at the stop 6.70 EUR (2.0% of equity)"), and the model sees both values in `buy_limits`.

## 2.12.0
- **A sale needs no minimum confidence.** `min_confidence` now gates buys only. A sale lowers the risk, and
  in the first month the threshold blocked nothing but sales: three BTC sell calls at 0.58-0.60 on
  2026-11-03/04 (BTC at 69 200-69 300 EUR), two days before the stop sold at 67 420. This acts on the real
  position: the model's "sell" now goes through at any confidence.
- **The model no longer sees `min_confidence`.** Shown the threshold, it put its confidence right on it: the
  one buy of the month came at exactly 0.65 (and 19 of 22 CFD opens at exactly that add-on's 0.55), so the
  gate only measured whether the model wanted to trade. Its confidence values are now its own; read them for
  a few weeks before changing the threshold.
- **Compact JSON in the request.** The data for the model is sent without indentation: the same content in
  fewer input tokens (about 32 000 a call before; on a sample of the data 39 % fewer characters). The model
  cost tile shows the effect.

## 2.11.4
- A transfer between the account's own wallets is no longer a loss or a profit. Kraken books moving EUR or
  coins to the derivatives wallet (or to staking) as a `transfer` (subtype `spottofutures`,
  `spotfromfutures`, ...), not as a withdrawal, and the bot only counted deposits and withdrawals: funding
  the derivatives wallet with 300 EUR would have shown up as a 300 EUR loss and could have hit the drawdown
  halt. Transfers now move the return reference like a deposit or withdrawal, appear in `cash_flows` with
  their `subtype` and in the log as "Transfer between wallets (spottofutures)". The ledger is read in one
  query for all entry types (was one per type); only deposits, withdrawals and transfers of EUR and the
  configured coins count. Not yet checked against a real transfer: look at the log line after the first one.

## 2.11.3
- Fresher US market data for the model: Nasdaq 100, S&P 500, VIX, the 10-year yield and the dollar index now
  come from Yahoo Finance's chart API (no key), FRED is only the fallback. FRED publishes its closes a day or
  more later: at the morning cycle of Tuesday 2026-11-24 its latest Nasdaq 100 close was Thursday's (-2.2 %),
  so the model saw neither Friday's -5.6 % nor Monday's +6.9 %, and Friday's VIX of 35.9 instead of Monday's
  26.6. Every series has `date` and `as_of_utc` (the time of its latest price; while a market is open the
  1-day change is the move so far). The dollar is now DXY (`usd_index_dxy`); when Yahoo fails, FRED's broad
  trade-weighted index comes as `usd_index_broad`, marked `source: "FRED"` like every fallback series.
- A fresh live buy no longer gets the manual entry price. Right after a market buy Kraken's trade history may
  not show it yet; its coins then looked like coins from outside the history and got the `entry_prices`
  option's price. With BTC at 65 617 there (coins sold on 2026-11-05) and the market at 55 000, the -8 %
  stop-loss from that price would have sold the new position on the next refresh, and no stop order was
  placed on Kraken. The bot now remembers its order (`pending_buy`) until the trade shows up in the history
  (at most 30 minutes) and until then takes the entry price from the history only.
- Forecasts are also scored against the base rate: next to the Brier against a coin flip (0.25) the
  evaluation shows how often the price actually rose (`up_rate_pct`) and the Brier of always forecasting that
  share (`brier_base_rate`, `skill_vs_base_rate_pct`) - in `--report`, the panel, Home Assistant, the
  dashboards in `dashboards/` and the model's own track record. Live until 2026-11-24: Brier 0.2264, 9 %
  better than a coin flip, but the price rose in only 21.6 % of the cases and always saying so would have
  scored 0.1695 (the model 34 % worse); its forecasts of 0.42 and 0.47 came true equally often.

## 2.11.2
- Panel: the price line on the pair charts runs on to the current price. Before, it ended at the last
  closed day, so a big move today (e.g. after a US release) was missing from the chart.
- The 🎯 condition no longer shows a cut-off fourth line under the three visible ones.

## 2.11.1
- Panel: the pair cards' charts line up again. The model's condition (🎯) is cut to three lines like its
  reasoning (click to read all of it), and a card's text block takes up the difference in height.

## 2.11.0
- Buying back after a sale: while the bot is out of a coin it sold in the last 30 days (by the model or a
  stop), the model sees the sale in `portfolio.positions` (`last_exit`: date, price, model / stop, and the
  current price versus the exit). Buying back above the exit means the sale lost money versus holding, so
  the prompt asks the model to look first for a confirmation at or below the exit price (a higher low, a
  failed breakdown back above the broken level) instead of only a level well above it. It is still told not
  to buy into a falling market. Before, it only saw sales from the last 7 days of calls and set e.g. "buy
  above 68 300" after a stop sale at 67 420.

## 2.10.1
- Fair comparison with doing nothing (live): the bot is now compared with simply keeping the coins and
  EUR the account held when the bot started, over the same period and with the same deposits and
  withdrawals. The panel tile "Bot vs holding" shows the difference in percentage points and in EUR.
  Before, the bot's result (since the live start, deposits included) was set against an equal split of all
  pairs since the first decision - a different period and coins the bot never held. That benchmark stays in
  the performance section, labelled "equal split".
- An existing live state rebuilds the starting holdings once from the Kraken trade history.
- Deposits and withdrawals are also added to the "keep" benchmark; Home Assistant gets `hold_return_pct`,
  `vs_hold_pp` and `vs_hold_eur` on `sensor.kraken_bot_return`.

## 2.10.0
- The model says what it is waiting for: with every call a concrete condition (`watch`, e.g. "buy if BTC
  holds above 68 500 for several hours") and optional price levels above / below the current price.
- Crossing such a level starts an extra cycle (within the usual limits: 3 h gap, 3 a day), in which the model
  checks with fresh data whether the confirmation came; it is not an order by itself. Switch off with
  `extra_cycles.watch_levels: false`.
- The panel shows the condition on the pair's card (🎯), the model's levels in the extra-cycle band and on the
  chart, and in the decision log. The log gets a `watch` column; the model sees its earlier conditions.

## 2.9.0
- Alerts to the phone (`home_assistant.notify`) when the bot needs attention: a failed model cycle (daily or
  extra, with the error), refreshes failing three times in a row (and when they work again), or a stop order
  that cannot be placed or checked on Kraken. At most every 6 hours per problem, with a "resolved" message.
- A failed extra cycle no longer fails the whole refresh: it is logged, alerted and not retried at once.
- Trailing stop: the stop follows the highest price since the purchase, `trailing_stop_atr` daily ATRs below
  it (default 2, `0` = off). Only raises the stop; the order on Kraken follows.

## 2.8.0
- The add-on's own dashboard: **Kraken bot** in the Home Assistant sidebar (ingress). Status, equity and
  the bot versus buy and hold, per pair the position, the stop (🛡️ when it rests on Kraken), the model's
  latest call and a chart with the forecast, the bot's trades and the extra-cycle band; the market and the
  macro calendar, performance and the decision log. Read-only, follows the add-on language and light /
  dark mode, nothing to install. Standalone Docker: `http://localhost:8099`.
- The cycle keeps what the model saw (sentiment, US markets, Coinbase premium, funding) for the panel.

## 2.7.0
- Live mode: the stop also rests on Kraken as a stop-loss order for the whole position, so it protects
  the position even when Home Assistant, the add-on or the internet is down. The bot places it, moves it
  when the stop or the position changes, cancels it before selling by itself and logs a fill as a stop
  row. Only its own orders (own `userref`) are touched. **Give the API key the Cancel & Close Orders
  permission.** Switch off with `"exchange_stops": false` in `risk`; not used in validation mode.
- With a stop resting on Kraken the bot's own 15-second check is the backup: it sells only when the price
  is more than 1% below the order's level. Take-profit stays with the bot.

## 2.6.0
- Stops are settled like the model's calls: the price 1, 3 and 7 days after every automatic stop /
  take-profit sale (lower = the stop saved money). In `--report`, the cycle log, the performance entity
  and the model's own track record.
- The forecast scores are split into daily and extra cycles; the decision log gets a `cycle` column
  (`daily`, `extra:stop`, `extra:move`, `guard`). Older rows count as daily.
- Model API cost: tokens and an estimate in USD (list prices of the model that answered) for every call,
  summed per month. New entity `sensor.kraken_bot_api_cost`; also in `--report` and the cycle log.
- The cycle count in the evaluation no longer includes stop sales.
- Dashboard: a model API cost tile, and in Performance the stop sales with the price after them, daily
  vs extra cycles and the model cost. Re-paste the dashboard after updating.

## 2.5.0
- More context for the model from outside crypto (free, no keys; a failing source is skipped):
  - `us_markets`: Nasdaq 100, S&P 500, VIX, the US 10-year yield and the broad dollar index from FRED,
    with 1/5/20-day changes,
  - `macro_calendar`: this week's high-impact US events (Fed, CPI, jobs...) with the time until them,
    from the ForexFactory feed; kept in the state and downloaded at most every 6 hours,
  - `coinbase_premium`: BTC on Coinbase versus Kraken in USD (now, 24 h average, last 6 hours).

## 2.4.0
- Extra model cycles between the daily ones, started by events instead of the clock: a stop /
  take-profit sale at least 3 hours ago, or a price move of at least 1.5 daily ATRs since the last cycle.
  At most 3 a day, at least 3 hours apart; the model is told why it is asked (`this_cycle`). Tune or
  switch off with `extra_cycles` in `config.json` (on by default).
- The model also gets the last 24 hourly candles per pair (`last_24_hours`), e.g. to see whether a broken
  level was reclaimed after a stop.
- The model's recent calls cover the last 7 days, not the last 7 cycles.

## 2.3.1
- Charts appear without waiting for the daily cycle: when a pair has no chart data yet, the
  refresh builds it from public Kraken candles and the model's latest call in the log (no model call,
  no orders).
- Docs: the ApexCharts card comes from Settings → Marketplace on Home Assistant 2026.11+.

## 2.3.0
- Dashboard: a price chart per pair (last 30 days) with the model's theoretical 3-day forecast - the path
  implied by `p_up_3d` and the current volatility, with a ±1σ band - plus the entry price and the stop.
  Needs the ApexCharts card from HACS; re-paste the dashboard after updating.
- New entities `sensor.kraken_bot_<pair>_forecast` (expected 3-day change in %), updated by the daily
  cycle; the charts appear after the first cycle on this version.

## 2.2.1
- Internal: the bot is split into the `krakenbot` package (one module per concern) and the
  messages moved to `locales/en.toml` / `pl.toml`. No change in behaviour, options or data files.

## 2.2.0
- Stops react within seconds: between refreshes the add-on checks the public price every
  `stop_check_seconds` (default 15) and sells as soon as a stop-loss / take-profit level is breached,
  instead of waiting up to `ha_refresh_minutes`. Set it to 0 for the old behaviour.

## 2.1.0
- Live mode: deposits and withdrawals are read from the Kraken ledger and move the return/drawdown
  reference point, so adding money no longer shows up as profit. Give the API key the
  **Query Ledger Entries** permission (otherwise the log only warns). Flows are tracked from the first
  sync after the update; adjust `start_eur` by hand for earlier ones.

## 2.0.0
- First public release: English by default, Polish as an option (`language`).
- Home Assistant entity IDs are now English: `sensor.kraken_bot_equity`, `_return`, `_free_eur`,
  `_decision`, `_performance` (plus one per pair). Re-paste the dashboard after updating.
- Installable from the GitHub repository; also runs standalone with Docker.
- First start creates a paper-mode `config.json` automatically.
