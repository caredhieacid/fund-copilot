from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any

import numpy as np
import pandas as pd

TRADING_DAYS = 252


@dataclass(frozen=True)
class FundMetrics:
    as_of: str
    history_years: float
    window_start: str
    window_years: float
    annualized_return: float
    return_1y: float
    return_3y: float
    return_5y: float
    volatility: float
    max_drawdown: float
    current_drawdown: float
    sharpe: float
    sortino: float
    calmar: float
    positive_month_ratio: float
    worst_month: float
    observations: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_adjusted_nav(
    unit_frame: pd.DataFrame,
    cum_frame: pd.DataFrame | None = None,
    *,
    date_col: str = "date",
    unit_col: str = "unit",
    growth_col: str = "growth",
    cum_col: str = "cum",
) -> pd.DataFrame:
    """Build a dividend-adjusted total-return index from Eastmoney NAV series.

    单位净值 alone understates returns of dividend-paying funds; 累计净值 adds
    dividends back arithmetically without compounding, so ratios of it are
    damped by the fund-specific factor 单位净值/累计净值. Daily return priority:
    reported 日增长率 (verified empirically to equal (unit+div)/prev_unit-1 on
    ex-dividend days, i.e. dividend-adjusted) → Δ累计净值/prev 单位净值 (exact on
    cash-dividend days) → plain unit pct_change. `growth` must be a decimal
    fraction, not percent. Returns (frame, stats): a date/nav frame whose nav is
    a cumulative growth index starting at 1.0 suitable for compute_metrics, and
    per-tier row counts so callers can tell how much of the series actually got
    dividend adjustment (unit_fallback_rows > 0 means possibly-unadjusted days).
    """
    if date_col not in unit_frame.columns or unit_col not in unit_frame.columns:
        raise ValueError(f"unit_frame must contain columns: {date_col!r}, {unit_col!r}")

    data = unit_frame.copy()
    data[date_col] = pd.to_datetime(data[date_col], errors="coerce")
    data[unit_col] = pd.to_numeric(data[unit_col], errors="coerce")
    if growth_col in data.columns:
        data[growth_col] = pd.to_numeric(data[growth_col], errors="coerce")
    else:
        data[growth_col] = np.nan
    data = data.dropna(subset=[date_col, unit_col])
    data = data[data[unit_col] > 0].drop_duplicates(subset=[date_col]).sort_values(date_col)
    if data.empty:
        raise ValueError("No valid unit NAV rows")
    data = data.reset_index(drop=True)

    if cum_frame is not None and not cum_frame.empty and cum_col in cum_frame.columns and date_col in cum_frame.columns:
        cum = cum_frame[[date_col, cum_col]].copy()
        cum[date_col] = pd.to_datetime(cum[date_col], errors="coerce")
        cum[cum_col] = pd.to_numeric(cum[cum_col], errors="coerce")
        cum = cum.dropna().drop_duplicates(subset=[date_col])
        data = data.merge(cum, on=date_col, how="left")
    else:
        data[cum_col] = np.nan

    prev_unit = data[unit_col].shift(1)
    growth = data[growth_col]
    fallback_cum = (data[cum_col] - data[cum_col].shift(1)) / prev_unit
    # A Δ累计/单位 ratio beyond ±50%/day is a scale artifact (份额折算), not a return.
    fallback_cum = fallback_cum.where(fallback_cum.abs() <= 0.5)
    fallback_unit = data[unit_col] / prev_unit - 1.0

    g_ok = np.isfinite(growth)
    c_ok = ~g_ok & np.isfinite(fallback_cum)
    returns = growth.where(g_ok, fallback_cum)
    returns = returns.where(g_ok | c_ok, fallback_unit)
    returns = returns.replace([np.inf, -np.inf], np.nan).fillna(0.0)
    returns.iloc[0] = 0.0
    nav = (1.0 + returns).cumprod()

    stats = {
        "rows": len(data),
        "growth_rows": int(g_ok.iloc[1:].sum()),
        "cum_fallback_rows": int(c_ok.iloc[1:].sum()),
        "unit_fallback_rows": int((~g_ok & ~c_ok).iloc[1:].sum()),
    }
    return pd.DataFrame({"date": data[date_col].to_numpy(), "nav": nav.to_numpy()}), stats


def holding_period_stats(
    nav_frame: pd.DataFrame,
    *,
    date_col: str = "date",
    nav_col: str = "nav",
    windows: tuple[int, ...] = (1, 2, 3, 5),
    min_samples: int = 30,
    max_gap_days: int = 15,
) -> dict[str, Any]:
    """Rolling holding-period outcomes over the fund's full history.

    For each window w: every trading day t with a quote on/near t + w years
    contributes one sample nav[t+w]/nav[t] - 1. Returns per-window win rate,
    median annualized return and worst total return, plus drawdown-recovery
    durations. Windows without min_samples valid samples yield NaN — history
    too short to say anything.
    """
    stats: dict[str, Any] = {}
    for w in windows:
        stats[f"hold_{w}y_win_rate"] = float("nan")
        stats[f"hold_{w}y_median_ann"] = float("nan")
        stats[f"hold_{w}y_worst"] = float("nan")
    stats["max_underwater_days"] = None
    stats["current_underwater_days"] = None
    stats["hold_history_years"] = 0.0

    data = nav_frame[[date_col, nav_col]].copy()
    data[date_col] = pd.to_datetime(data[date_col], errors="coerce")
    data[nav_col] = pd.to_numeric(data[nav_col], errors="coerce")
    data = data.dropna().drop_duplicates(subset=[date_col]).sort_values(date_col)
    data = data[data[nav_col] > 0]
    if len(data) < 2:
        return stats

    nav = data.set_index(date_col)[nav_col].astype(float)
    index = nav.index
    values = nav.to_numpy()
    stats["hold_history_years"] = float((index[-1] - index[0]).days / 365.25)

    for w in windows:
        targets = index + pd.DateOffset(years=w)
        pos = index.searchsorted(targets, side="left")
        valid = pos < len(index)
        if not valid.any():
            continue
        start_idx = np.flatnonzero(valid)
        end_idx = pos[valid]
        gap_ok = (index[end_idx] - targets[valid]).days <= max_gap_days
        start_idx, end_idx = start_idx[gap_ok], end_idx[gap_ok]
        if start_idx.size < min_samples:
            continue
        rets = values[end_idx] / values[start_idx] - 1.0
        stats[f"hold_{w}y_win_rate"] = float((rets > 0).mean())
        stats[f"hold_{w}y_median_ann"] = float(np.median((1.0 + rets) ** (1.0 / w) - 1.0))
        stats[f"hold_{w}y_worst"] = float(rets.min())

    running_max = np.maximum.accumulate(values)
    at_high = values >= running_max * (1.0 - 1e-12)
    high_dates = index[at_high]
    completed = int((high_dates[1:] - high_dates[:-1]).days.max()) if len(high_dates) >= 2 else 0
    current = int((index[-1] - high_dates[-1]).days)
    stats["max_underwater_days"] = max(completed, current)
    stats["current_underwater_days"] = current
    return stats


def dca_period_stats(
    nav_frame: pd.DataFrame,
    *,
    date_col: str = "date",
    nav_col: str = "nav",
    windows: tuple[int, ...] = (1, 2, 3, 5),
    min_starts: int = 24,
) -> dict[str, Any]:
    """Rolling dollar-cost-averaging outcomes: buy 1 unit at the first trading
    day of each month for w years, value the position the month after the last
    buy. Total (not annualized) return per window, matching how Alipay displays
    定投收益. Windows with fewer than min_starts start months yield NaN.
    """
    stats: dict[str, Any] = {}
    for w in windows:
        stats[f"dca_{w}y_win_rate"] = float("nan")
        stats[f"dca_{w}y_median"] = float("nan")
        stats[f"dca_{w}y_worst"] = float("nan")

    data = nav_frame[[date_col, nav_col]].copy()
    data[date_col] = pd.to_datetime(data[date_col], errors="coerce")
    data[nav_col] = pd.to_numeric(data[nav_col], errors="coerce")
    data = data.dropna().drop_duplicates(subset=[date_col]).sort_values(date_col)
    data = data[data[nav_col] > 0]
    if len(data) < 2:
        return stats

    monthly = data.set_index(date_col)[nav_col].astype(float).resample("MS").first().dropna()
    prices = monthly.to_numpy()
    total_months = len(prices)
    cum_inv = np.concatenate([[0.0], np.cumsum(1.0 / prices)])
    # Positions on the calendar-month grid: NAV gaps (suspension, 转型) drop
    # months, and a window spanning a gap would silently cover more calendar
    # time than advertised — such starts are masked out below.
    periods = monthly.index.to_period("M")
    month_pos = np.array([(p - periods[0]).n for p in periods])
    for w in windows:
        k = 12 * w
        if total_months - k < min_starts:
            continue
        starts = np.arange(0, total_months - k)
        contiguous = (month_pos[starts + k] - month_pos[starts]) == k
        starts = starts[contiguous]
        if starts.size < min_starts:
            continue
        units = cum_inv[starts + k] - cum_inv[starts]
        value = units * prices[starts + k]
        rets = value / k - 1.0
        stats[f"dca_{w}y_win_rate"] = float((rets > 0).mean())
        stats[f"dca_{w}y_median"] = float(np.median(rets))
        stats[f"dca_{w}y_worst"] = float(rets.min())
    return stats


def calendar_year_returns(
    nav_frame: pd.DataFrame,
    *,
    date_col: str = "date",
    nav_col: str = "nav",
    years: int = 6,
) -> list[dict[str, Any]]:
    """Per-calendar-year returns (last `years` entries; current year marked ytd)."""
    data = nav_frame[[date_col, nav_col]].copy()
    data[date_col] = pd.to_datetime(data[date_col], errors="coerce")
    data[nav_col] = pd.to_numeric(data[nav_col], errors="coerce")
    data = data.dropna().drop_duplicates(subset=[date_col]).sort_values(date_col)
    data = data[data[nav_col] > 0]
    if len(data) < 2:
        return []
    nav = data.set_index(date_col)[nav_col].astype(float)
    yearly = nav.resample("YE").last().dropna()
    rets = yearly.pct_change().dropna()
    rows = [{"year": int(idx.year), "return": float(value)} for idx, value in rets.items()]
    # pct_change drops the first year even when coverage is complete; keep it
    # (base = first quote) when the series starts in the first week of January.
    first_date = nav.index[0]
    if first_date.dayofyear <= 7 and len(yearly) >= 1 and yearly.index[0].year == first_date.year:
        first_return = float(yearly.iloc[0] / nav.iloc[0] - 1.0)
        rows.insert(0, {"year": int(first_date.year), "return": first_return})
    # YTD only when the final year is genuinely incomplete
    last_date = nav.index[-1]
    for row in rows:
        row["ytd"] = bool(row["year"] == last_date.year and last_date.dayofyear < 359)
    return rows[-years:]


def suggest_holding_years(
    stats: dict[str, Any],
    *,
    windows: tuple[int, ...] = (1, 2, 3, 5),
    threshold: float = 0.80,
    min_extra_history: float = 3.0,
) -> int | None:
    """Smallest window whose historical win rate clears the threshold, if any.

    A window only qualifies when history exceeds it by min_extra_history years:
    a 3-year-old fund's perfect 1-year win rate proves a bull run, not a
    holding rule, so young funds get no suggestion rather than a false one.
    """
    history = stats.get("hold_history_years") or 0.0
    for w in windows:
        if history < w + min_extra_history:
            continue
        rate = stats.get(f"hold_{w}y_win_rate")
        if rate is not None and np.isfinite(rate) and rate >= threshold:
            return w
    return None


def _period_return(nav: pd.Series, years: int) -> float:
    if nav.empty:
        return float("nan")
    end_date = nav.index[-1]
    cutoff = end_date - pd.DateOffset(years=years)
    eligible = nav.loc[nav.index <= cutoff]
    if eligible.empty:
        return float("nan")
    start_value = float(eligible.iloc[-1])
    end_value = float(nav.iloc[-1])
    if start_value <= 0:
        return float("nan")
    return end_value / start_value - 1.0


def compute_metrics(
    nav_frame: pd.DataFrame,
    *,
    date_col: str = "date",
    nav_col: str = "nav",
    evaluation_years: int = 3,
    risk_free_rate: float = 0.015,
) -> FundMetrics:
    if date_col not in nav_frame.columns or nav_col not in nav_frame.columns:
        raise ValueError(f"NAV data must contain columns: {date_col!r}, {nav_col!r}")

    data = nav_frame[[date_col, nav_col]].copy()
    data[date_col] = pd.to_datetime(data[date_col], errors="coerce")
    data[nav_col] = pd.to_numeric(data[nav_col], errors="coerce")
    data = data.dropna().drop_duplicates(subset=[date_col]).sort_values(date_col)
    data = data[data[nav_col] > 0]
    if len(data) < 60:
        raise ValueError("Insufficient NAV observations; need at least 60 valid rows")

    nav = data.set_index(date_col)[nav_col].astype(float)
    end_date = nav.index[-1]
    start_cutoff = end_date - pd.DateOffset(years=max(1, evaluation_years))
    trailing = nav.loc[nav.index >= start_cutoff]
    if len(trailing) < 60:
        trailing = nav

    daily_returns = trailing.pct_change().replace([np.inf, -np.inf], np.nan).dropna()
    days = max((trailing.index[-1] - trailing.index[0]).days, 1)
    history_years = (nav.index[-1] - nav.index[0]).days / 365.25
    window_start = trailing.index[0].date().isoformat()
    window_years = days / 365.25

    total_return = float(trailing.iloc[-1] / trailing.iloc[0] - 1.0)
    annualized_return = float((1.0 + total_return) ** (365.25 / days) - 1.0)

    volatility = float(daily_returns.std(ddof=1) * np.sqrt(TRADING_DAYS)) if len(daily_returns) > 1 else float("nan")
    rolling_peak = trailing.cummax()
    drawdowns = trailing / rolling_peak - 1.0
    max_drawdown = float(drawdowns.min())
    current_drawdown = float(drawdowns.iloc[-1])

    downside = daily_returns[daily_returns < 0]
    downside_vol = float(downside.std(ddof=1) * np.sqrt(TRADING_DAYS)) if len(downside) > 1 else float("nan")
    sharpe = float((annualized_return - risk_free_rate) / volatility) if volatility and np.isfinite(volatility) and volatility > 0 else float("nan")
    sortino = float((annualized_return - risk_free_rate) / downside_vol) if downside_vol and np.isfinite(downside_vol) and downside_vol > 0 else float("nan")
    calmar = float(annualized_return / abs(max_drawdown)) if max_drawdown < 0 else float("nan")

    monthly = trailing.resample("ME").last().pct_change().dropna()
    positive_month_ratio = float((monthly > 0).mean()) if not monthly.empty else float("nan")
    worst_month = float(monthly.min()) if not monthly.empty else float("nan")

    return FundMetrics(
        as_of=end_date.date().isoformat(),
        history_years=float(history_years),
        window_start=window_start,
        window_years=float(window_years),
        annualized_return=annualized_return,
        return_1y=_period_return(nav, 1),
        return_3y=_period_return(nav, 3),
        return_5y=_period_return(nav, 5),
        volatility=volatility,
        max_drawdown=max_drawdown,
        current_drawdown=current_drawdown,
        sharpe=sharpe,
        sortino=sortino,
        calmar=calmar,
        positive_month_ratio=positive_month_ratio,
        worst_month=worst_month,
        observations=int(len(nav)),
    )
