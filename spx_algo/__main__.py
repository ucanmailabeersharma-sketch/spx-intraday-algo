"""CLI: python -m spx_algo data/spx_5m.csv [--out trades.csv] [--no-trend] [--tp 2.0] ..."""
import argparse
import json

from .strategy import Params, backtest, load_csv, stats, trades_frame


def main():
    ap = argparse.ArgumentParser(description="Backtest the SPX intraday liquidity-sweep strategy on 5m bars")
    ap.add_argument("csv", help="5m OHLC CSV (TradingView export works)")
    ap.add_argument("--out", help="write trades to this CSV")
    ap.add_argument("--no-trend", action="store_true", help="disable the HTF EMA trend filter")
    ap.add_argument("--tp", type=float, default=Params.tp_r, help="target in R")
    ap.add_argument("--be", type=float, default=Params.be_r, help="break-even trigger in R (0 = off)")
    ap.add_argument("--max-trades", type=int, default=Params.max_trades)
    ap.add_argument("--min-touches", type=int, default=Params.min_touches)
    a = ap.parse_args()

    p = Params(use_trend=not a.no_trend, tp_r=a.tp, use_be=a.be > 0, be_r=a.be or 1.0,
               max_trades=a.max_trades, min_touches=a.min_touches)
    df = load_csv(a.csv)
    trades = backtest(df, p)
    print(f"Bars: {len(df)}  ({df.index[0]} to {df.index[-1]})")
    print(json.dumps(stats(trades), indent=2))
    if a.out:
        trades_frame(trades).to_csv(a.out, index=False)
        print(f"Trades written to {a.out}")


if __name__ == "__main__":
    main()
