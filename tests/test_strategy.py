import os
import tempfile
import unittest

import numpy as np
import pandas as pd

from spx_algo import Params, backtest, load_csv, stats

ET = "America/New_York"


def day(date="2026-12-01", base=7000.0, warmup=False):
    """One regular session of flat 5m bars: high = base+1, low = base-1."""
    idx = pd.date_range(f"{date} 09:30", f"{date} 15:55", freq="5min", tz=ET)
    df = pd.DataFrame({"open": base, "high": base + 1, "low": base - 1, "close": base}, index=idx)
    if warmup:  # prior flat session so ATR is ready at the open
        df = pd.concat([day("2026-11-30", base), df])
    return df


def bar(df, hhmm, **kw):
    t = df.index[df.index.strftime("%H:%M") == hhmm][-1]
    for k, v in kw.items():
        df.loc[t, k] = v


def sweep_setup(df, pivot="10:00", sweep="10:30"):
    bar(df, pivot, low=6995)            # swing low, confirmed 2 bars later
    bar(df, sweep, low=6993, close=6998)  # wick below, close back above


NO_TREND = Params(use_trend=False)


class TestSweep(unittest.TestCase):
    def test_long_on_sweep_and_target(self):
        df = day(warmup=True)
        sweep_setup(df)
        # rally after entry
        after = df.index[df.index > df.index[df.index.strftime("%H:%M") == "10:35"][-1]]
        df.loc[after, ["open", "high", "low", "close"]] = [[7010, 7030, 7009, 7025]] * len(after)
        t = backtest(df, NO_TREND)
        self.assertGreaterEqual(len(t), 1)
        first = t[0]
        self.assertEqual(first.side, 1)
        self.assertEqual(first.entry_time.strftime("%H:%M"), "10:35")  # next bar open
        self.assertEqual(first.reason, "target")
        self.assertGreater(first.points, 0)

    def test_stop_loss(self):
        df = day(warmup=True)
        sweep_setup(df)
        bar(df, "10:45", low=6980, close=6985)
        t = backtest(df, NO_TREND)
        self.assertEqual(t[0].reason, "stop")
        self.assertAlmostEqual(t[0].exit, t[0].stop)
        self.assertLess(t[0].points, 0)

    def test_no_trade_outside_window(self):
        df = day(warmup=True)
        sweep_setup(df, pivot="12:00", sweep="12:30")
        self.assertEqual(backtest(df, NO_TREND), [])

    def test_eod_flat(self):
        df = day(warmup=True)
        sweep_setup(df, pivot="14:00", sweep="14:30")
        t = backtest(df, NO_TREND)
        self.assertEqual(len(t), 1)
        self.assertEqual(t[0].reason, "EOD")
        self.assertEqual(t[0].exit_time.strftime("%H:%M"), "15:55")

    def test_break_even(self):
        df = day(warmup=True)
        sweep_setup(df)
        # go up ~1R but not 2R, then fall back through entry
        bar(df, "10:40", high=7006, close=7003)
        bar(df, "10:50", low=6990, close=6992)
        t = backtest(df, NO_TREND)
        self.assertTrue(t[0].be_moved)
        self.assertEqual(t[0].reason, "BE")

    def test_trend_filter_blocks_counter_trend(self):
        # 4 days of steady decline, then a long sweep on day 5: trend filter should block it
        days = []
        price = 7400.0
        for d in ["2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"]:
            x = day(d, price)
            steps = np.linspace(0, -60, len(x))
            for col in ["open", "high", "low", "close"]:
                x[col] = x[col] + steps
            days.append(x)
            price -= 60
        last = day("2026-11-30", price)
        sweep_setup_shift = price - 7000
        bar(last, "10:00", low=6995 + sweep_setup_shift)
        bar(last, "10:30", low=6993 + sweep_setup_shift, close=6998 + sweep_setup_shift)
        df = pd.concat(days + [last])
        on = [t for t in backtest(df, Params()) if t.signal_time.date().isoformat() == "2026-11-30"]
        off = [t for t in backtest(df, NO_TREND) if t.signal_time.date().isoformat() == "2026-11-30"]
        self.assertEqual(on, [])
        self.assertGreaterEqual(len(off), 1)


class TestIO(unittest.TestCase):
    def test_load_tradingview_unix_csv(self):
        df = day()
        out = df.copy()
        out.insert(0, "time", ((df.index - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta("1s")))
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.csv")
            out.to_csv(p, index=False)
            got = load_csv(p)
        self.assertEqual(len(got), len(df))
        self.assertEqual(got.index[0].strftime("%H:%M"), "09:30")

    def test_random_walk_smoke(self):
        rng = np.random.default_rng(7)
        frames = []
        px = 7000.0
        for d in pd.bdate_range("2026-10-01", periods=40):
            x = day(d.date().isoformat(), px)
            steps = rng.normal(0, 3, len(x)).cumsum()
            c = px + steps
            o = np.concatenate([[px], c[:-1]])
            x["open"], x["close"] = o, c
            x["high"] = np.maximum(o, c) + rng.uniform(0, 3, len(x))
            x["low"] = np.minimum(o, c) - rng.uniform(0, 3, len(x))
            frames.append(x)
            px = c[-1]
        trades = backtest(pd.concat(frames))
        s = stats(trades)
        self.assertIn("trades", s)
        for t in trades:
            self.assertIsNotNone(t.exit)
            self.assertEqual(t.entry_time.date(), t.exit_time.date())  # never held overnight
        per_day = pd.Series([t.signal_time.date() for t in trades]).value_counts()
        self.assertTrue((per_day <= Params().max_trades).all())


if __name__ == "__main__":
    unittest.main()
