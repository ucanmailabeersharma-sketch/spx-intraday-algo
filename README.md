# SPX Intraday Algo

A liquidity-sweep strategy for SPX on the 5 minute chart. It comes in two versions that follow the same rules:

- **`pine/spx_sweep_strategy.pine`**: a TradingView `strategy()` you can backtest in the Strategy Tester
- **`spx_algo/`**: a Python backtester that runs on any 5m CSV

It only generates and backtests signals. It doesn't connect to a broker or place orders.

## The idea

Stop orders pile up just past swing highs and lows. When price wicks through one of those levels and the bar closes back on the other side, the breakout failed. The strategy fades that move, but only in the direction of the higher-timeframe trend.

## Rules

| | Long | Short |
|---|---|---|
| Setup | Wick below a swing-low pool, close back above it | Wick above a swing-high pool, close back below it |
| Trend filter | Close above the 15m EMA 50 | Close below the 15m EMA 50 |
| Stop | Below the sweep wick + 0.25 ATR | Above the sweep wick + 0.25 ATR |
| Target | 2R | 2R |

- **Pools:** pivots (8 bars left, 2 right). Swings within 0.25 ATR of each other merge into one pool. A pool dies once it's swept or after 300 bars.
- **Stop size:** clamped between 0.5 and 2.0 ATR (ATR 14).
- **Break-even:** the stop moves to entry once price goes 1R in your favor.
- **Trade windows (ET):** 9:45–11:30 and 14:00–15:30. No trades at the open or over lunch.
- **Daily limits:** at most 3 trades per day. Trading stops for the day after 2 losses.
- **Flat by 15:55 ET.** Nothing is held overnight.
- **Fills:** the signal comes on a bar's close and the entry fills at the next bar's open.

Every number above is an input you can change.

## TradingView

1. Open the Pine Editor, paste `pine/spx_sweep_strategy.pine`, and click **Add to chart**.
2. Use `SPX` on the **5m** chart. You need real-time or at least full historical data. The free 10-minute delay is fine for backtesting but not for trading live.
3. Open **Strategy Tester** to see win rate, profit factor and drawdown.

P&L is in **SPX points**, because qty 1 = $1 per point. Read "Net profit" as points, not dollars.

## Python

```bash
pip install -r requirements.txt
python -m spx_algo data/spx_5m.csv --out trades.csv
```

Options: `--no-trend`, `--tp 2.0`, `--be 1.0` (0 turns break-even off), `--max-trades 3`, `--min-touches 1`.

**Getting data:** on TradingView, open SPX 5m, then **⋯ → Export chart data**, and save the file into `data/`. The loader accepts unix `time` (TradingView's format) or ISO datetimes, and keeps regular hours only.

```python
from spx_algo import Params, backtest, load_csv, stats
trades = backtest(load_csv("data/spx_5m.csv"), Params(tp_r=1.5))
print(stats(trades))
```

Tests: `python -m unittest discover -s tests`

## Things to know

- **Not tested on real SPX data yet.** On random-walk data it comes out at about 0R per trade, which shows the code has no built-in bias. That says nothing about whether it has an edge. Backtest it on at least 6–12 months of SPX before risking money.
- **SPX points are not option P&L.** A 2R move in the index isn't 2R on a 0DTE option. Theta, delta and spreads change the math.
- **Python and TradingView can differ slightly.** When a bar hits both the stop and the target, Python assumes the stop hit first. TradingView estimates the order from the bar's shape. Pivot tie-breaking can also differ.
- **No volume.** SPX is an index, so nothing here uses volume.

Not financial advice.
