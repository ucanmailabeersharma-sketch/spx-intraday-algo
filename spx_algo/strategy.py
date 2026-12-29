"""SPX intraday liquidity-sweep strategy, bar by bar.

Mirrors pine/spx_sweep_strategy.pine so you can backtest on any 5m CSV
(TradingView export, broker export, etc.) without TradingView.

Timing model (same as TradingView's default broker emulator):
  * Logic runs on each bar's close.
  * Entries fill at the next bar's open.
  * Stops/targets are checked inside the following bars. If a bar hits both,
    the stop is assumed first (conservative; TradingView may pick the target).
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict

import numpy as np
import pandas as pd

ET = "America/New_York"


@dataclass
class Params:
    # pools
    pivot_left: int = 8
    pivot_right: int = 2
    tol_mult: float = 0.25
    max_age: int = 300
    max_pools: int = 40
    min_touches: int = 1
    # filters
    use_trend: bool = True
    htf_minutes: int = 15
    htf_len: int = 50
    windows: tuple = ((9 * 60 + 45, 11 * 60 + 30), (14 * 60, 15 * 60 + 30))
    eod_minute: int = 15 * 60 + 50  # bar opening at 15:50 triggers flat at next open
    max_trades: int = 3
    max_losses: int = 2
    # risk
    atr_len: int = 14
    stop_buf: float = 0.25
    min_stop: float = 0.5
    max_stop: float = 2.0
    tp_r: float = 2.0
    use_be: bool = True
    be_r: float = 1.0


@dataclass
class Trade:
    side: int
    signal_time: pd.Timestamp
    entry_time: pd.Timestamp
    entry: float
    stop: float
    target: float
    risk: float
    ref: float = 0.0  # signal-bar close; stops/targets/BE are measured from it
    exit_time: pd.Timestamp | None = None
    exit: float | None = None
    reason: str = ""
    be_moved: bool = False

    @property
    def points(self) -> float:
        return (self.exit - self.entry) * self.side

    @property
    def r(self) -> float:
        return self.points / self.risk if self.risk else 0.0


# ---------------------------------------------------------------- data

def load_csv(path: str) -> pd.DataFrame:
    """Load 5m OHLC bars. Accepts TradingView exports (unix 'time') or ISO datetimes.
    Naive datetimes are treated as US/Eastern. Keeps regular hours only."""
    df = pd.read_csv(path)
    df.columns = [c.strip().lower() for c in df.columns]
    tcol = next((c for c in ("time", "datetime", "date", "timestamp") if c in df.columns), None)
    if tcol is None:
        raise ValueError("CSV needs a time/datetime/date/timestamp column")
    missing = {"open", "high", "low", "close"} - set(df.columns)
    if missing:
        raise ValueError(f"CSV missing columns: {sorted(missing)}")
    t = df[tcol]
    if pd.api.types.is_numeric_dtype(t):
        idx = pd.to_datetime(t, unit="s", utc=True)
    elif t.astype(str).str.contains(r"(?:[+-]\d\d:?\d\d|Z)$").any():
        idx = pd.to_datetime(t, utc=True)  # has offsets (EST/EDT mix is fine)
    else:
        idx = pd.to_datetime(t).dt.tz_localize(ET)
    idx = pd.DatetimeIndex(idx).tz_convert(ET)
    out = df[["open", "high", "low", "close"]].astype(float)
    out.index = idx
    out = out[~out.index.duplicated()].sort_index()
    mins = out.index.hour * 60 + out.index.minute
    return out[(mins >= 9 * 60 + 30) & (mins < 16 * 60)]


# ---------------------------------------------------------------- indicators

def rma(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    out[n - 1] = np.nanmean(x[:n])
    a = 1.0 / n
    for i in range(n, len(x)):
        out[i] = out[i - 1] + a * (x[i] - out[i - 1])
    return out


def atr(df: pd.DataFrame, n: int) -> np.ndarray:
    h, l, c = df["high"].values, df["low"].values, df["close"].values
    pc = np.roll(c, 1)
    tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    tr[0] = h[0] - l[0]
    return rma(tr, n)


def htf_ema(df: pd.DataFrame, minutes: int, n: int) -> np.ndarray:
    """EMA of the previous *completed* higher-timeframe bar (no lookahead)."""
    rule = f"{minutes}min"
    htf_close = df["close"].resample(rule, label="left", closed="left").last().dropna()
    ema_prev = htf_close.ewm(span=n, adjust=False).mean().shift(1)
    if len(htf_close) < n:
        ema_prev[:] = np.nan
    else:
        ema_prev.iloc[: n] = np.nan
    blocks = df.index.floor(rule)
    return ema_prev.reindex(blocks).values


# ---------------------------------------------------------------- backtest

def backtest(df: pd.DataFrame, p: Params | None = None) -> list[Trade]:
    p = p or Params()
    o, h, l, c = (df[k].values for k in ("open", "high", "low", "close"))
    times = df.index
    n = len(df)
    a = atr(df, p.atr_len)
    ema = htf_ema(df, p.htf_minutes, p.htf_len) if p.use_trend else np.full(n, np.nan)
    mins = times.hour * 60 + times.minute
    dates = times.date

    pools: list[dict] = []
    trades: list[Trade] = []
    pos: Trade | None = None
    pending: Trade | None = None
    pending_close = False
    trades_today = losses_today = 0
    L, R = p.pivot_left, p.pivot_right

    def close_pos(i, price, reason):
        nonlocal pos
        pos.exit_time, pos.exit, pos.reason = times[i], price, reason
        trades.append(pos)
        pos = None

    for i in range(n):
        closed_this_bar = []
        # --- fills at the open
        if pending_close and pos is not None:
            close_pos(i, o[i], "EOD")
            closed_this_bar.append(trades[-1])
        pending_close = False
        if pending is not None:
            pending.entry_time, pending.entry = times[i], o[i]
            pos, pending = pending, None

        # --- intrabar stop / target
        if pos is not None:
            s, tp = pos.stop, pos.target
            if pos.side == 1:
                if o[i] <= s:
                    close_pos(i, o[i], "stop gap")
                elif l[i] <= s:
                    close_pos(i, s, "BE" if pos.be_moved else "stop")
                elif h[i] >= tp:
                    close_pos(i, max(tp, o[i]), "target")
            else:
                if o[i] >= s:
                    close_pos(i, o[i], "stop gap")
                elif h[i] >= s:
                    close_pos(i, s, "BE" if pos.be_moved else "stop")
                elif l[i] <= tp:
                    close_pos(i, min(tp, o[i]), "target")
            if pos is None:
                closed_this_bar.append(trades[-1])

        # --- bar-close logic
        if i == 0 or dates[i] != dates[i - 1]:
            trades_today = losses_today = 0
        losses_today += sum(1 for t in closed_this_bar if t.points < 0)

        ai = a[i]
        if np.isnan(ai):
            continue
        tol = ai * p.tol_mult

        # pivots confirmed on this bar
        k = i - R
        if k - L >= 0:
            win_h = h[k - L: i + 1]
            win_l = l[k - L: i + 1]
            others_h = np.delete(win_h, L)
            others_l = np.delete(win_l, L)
            for lvl, is_high, ok in ((h[k], True, h[k] > others_h.max()),
                                     (l[k], False, l[k] < others_l.min())):
                if not ok:
                    continue
                m = next((pl for pl in pools if pl["high"] == is_high and abs(pl["lvl"] - lvl) <= tol), None)
                if m:
                    m["lvl"] = (m["lvl"] * m["touch"] + lvl) / (m["touch"] + 1)
                    m["touch"] += 1
                    m["bar"] = i
                else:
                    pools.append({"lvl": lvl, "high": is_high, "bar": i, "touch": 1})
                    if len(pools) > p.max_pools:
                        pools.pop(0)

        # sweeps
        long_sig = short_sig = False
        keep = []
        for pl in pools:
            kill = False
            if i - pl["bar"] > p.max_age:
                kill = True
            elif i > pl["bar"]:
                if pl["high"] and h[i] > pl["lvl"] + tol / 2:
                    if c[i] < pl["lvl"] and pl["touch"] >= p.min_touches:
                        short_sig = True
                    kill = True
                elif not pl["high"] and l[i] < pl["lvl"] - tol / 2:
                    if c[i] > pl["lvl"] and pl["touch"] >= p.min_touches:
                        long_sig = True
                    kill = True
            if not kill:
                keep.append(pl)
        pools = keep
        if long_sig and short_sig:
            long_sig = short_sig = False

        in_win = any(s <= mins[i] < e for s, e in p.windows)
        eod = mins[i] >= p.eod_minute
        can = trades_today < p.max_trades and losses_today < p.max_losses
        trend_long = not p.use_trend or (not np.isnan(ema[i]) and c[i] > ema[i])
        trend_short = not p.use_trend or (not np.isnan(ema[i]) and c[i] < ema[i])

        if pos is None and pending is None and in_win and can and not eod and i + 1 < n:
            side = 1 if (long_sig and trend_long) else -1 if (short_sig and trend_short) else 0
            if side:
                raw = c[i] - (l[i] - p.stop_buf * ai) if side == 1 else (h[i] + p.stop_buf * ai) - c[i]
                dist = max(p.min_stop * ai, min(p.max_stop * ai, raw))
                pending = Trade(side, times[i], times[i], c[i], c[i] - side * dist,
                                c[i] + side * dist * p.tp_r, dist, ref=c[i])
                trades_today += 1

        # break-even (effective next bar)
        if pos is not None and p.use_be and not pos.be_moved:
            move = (h[i] - pos.ref) if pos.side == 1 else (pos.ref - l[i])
            if move >= p.be_r * pos.risk:
                pos.stop = pos.ref
                pos.be_moved = True

        # end of day
        if pos is not None:
            if eod:
                pending_close = True
            elif i + 1 < n and dates[i + 1] != dates[i]:
                close_pos(i, c[i], "session end")  # early-close days
        if pending is not None and i + 1 < n and dates[i + 1] != dates[i]:
            pending = None
            trades_today -= 1

    if pos is not None:
        close_pos(n - 1, c[-1], "data end")
    return trades


# ---------------------------------------------------------------- stats

def stats(trades: list[Trade]) -> dict:
    if not trades:
        return {"trades": 0}
    pts = np.array([t.points for t in trades])
    rs = np.array([t.r for t in trades])
    eq = pts.cumsum()
    dd = (eq - np.maximum.accumulate(np.concatenate([[0], eq]))[1:]).min()
    wins, losses = pts[pts > 0], pts[pts < 0]
    return {
        "trades": len(trades),
        "win_rate": round(len(wins) / len(trades), 3),
        "total_points": round(pts.sum(), 2),
        "avg_points": round(pts.mean(), 2),
        "avg_R": round(rs.mean(), 3),
        "profit_factor": round(wins.sum() / -losses.sum(), 2) if len(losses) else float("inf"),
        "max_drawdown_points": round(dd, 2),
        "longs": int(sum(t.side == 1 for t in trades)),
        "shorts": int(sum(t.side == -1 for t in trades)),
    }


def trades_frame(trades: list[Trade]) -> pd.DataFrame:
    rows = []
    for t in trades:
        d = asdict(t)
        d["side"] = "long" if t.side == 1 else "short"
        d["points"], d["R"] = round(t.points, 2), round(t.r, 2)
        rows.append(d)
    return pd.DataFrame(rows)
