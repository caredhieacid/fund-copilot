from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from metrics import (  # noqa: E402
    build_adjusted_nav,
    calendar_year_returns,
    compute_metrics,
    dca_period_stats,
    holding_period_stats,
    suggest_holding_years,
)


class MetricsTest(unittest.TestCase):
    def test_monotonic_nav_has_positive_return_and_no_drawdown(self) -> None:
        dates = pd.bdate_range("2021-01-01", periods=900)
        nav = 1.0 * (1.0003 ** np.arange(len(dates)))
        metrics = compute_metrics(pd.DataFrame({"date": dates, "nav": nav}), evaluation_years=3)
        self.assertGreater(metrics.annualized_return, 0)
        self.assertAlmostEqual(metrics.max_drawdown, 0.0, places=10)
        self.assertGreater(metrics.positive_month_ratio, 0.9)

    def test_drawdown_is_detected(self) -> None:
        dates = pd.bdate_range("2020-01-01", periods=1000)
        nav = np.linspace(1.0, 2.0, len(dates))
        nav[500:650] *= np.linspace(1.0, 0.6, 150)
        metrics = compute_metrics(pd.DataFrame({"date": dates, "nav": nav}), evaluation_years=5)
        self.assertLess(metrics.max_drawdown, -0.25)
        self.assertGreater(metrics.observations, 900)

    def test_window_fields_reflect_trailing_slice(self) -> None:
        dates = pd.bdate_range("2018-01-01", periods=2000)
        nav = 1.0 * (1.0002 ** np.arange(len(dates)))
        metrics = compute_metrics(pd.DataFrame({"date": dates, "nav": nav}), evaluation_years=3)
        self.assertGreater(metrics.history_years, 6.0)
        self.assertAlmostEqual(metrics.window_years, 3.0, delta=0.1)
        self.assertGreater(metrics.window_start, "2020-12-01")

    def test_young_fund_window_is_its_own_history(self) -> None:
        dates = pd.bdate_range("2024-06-01", periods=300)
        nav = 1.0 * (1.0002 ** np.arange(len(dates)))
        metrics = compute_metrics(pd.DataFrame({"date": dates, "nav": nav}), evaluation_years=5)
        self.assertLess(metrics.window_years, 2.0)
        self.assertAlmostEqual(metrics.window_years, metrics.history_years, delta=0.05)


class HoldingPeriodTest(unittest.TestCase):
    def test_monotonic_fund_wins_every_window(self) -> None:
        dates = pd.bdate_range("2018-01-01", periods=2200)  # ~8.5 years
        nav = 1.0 * (1.0003 ** np.arange(len(dates)))
        stats = holding_period_stats(pd.DataFrame({"date": dates, "nav": nav}))
        self.assertEqual(stats["hold_1y_win_rate"], 1.0)
        self.assertEqual(stats["hold_5y_win_rate"], 1.0)
        self.assertGreater(stats["hold_3y_median_ann"], 0.05)
        self.assertEqual(stats["current_underwater_days"], 0)
        self.assertEqual(suggest_holding_years(stats), 1)

    def test_crash_lowers_short_window_win_rate_and_sets_recovery(self) -> None:
        dates = pd.bdate_range("2016-01-01", periods=2600)  # ~10 years
        nav = 1.0 * (1.0004 ** np.arange(len(dates)))
        nav[1000:1300] *= np.linspace(1.0, 0.65, 300)  # deep drawdown, then resumes growth
        stats = holding_period_stats(pd.DataFrame({"date": dates, "nav": nav}))
        self.assertLess(stats["hold_1y_win_rate"], 1.0)
        self.assertLess(stats["hold_1y_worst"], -0.2)
        self.assertGreater(stats["max_underwater_days"], 300)
        self.assertGreater(stats["hold_history_years"], 9.0)
        suggested = suggest_holding_years(stats)
        self.assertIsNotNone(suggested)
        self.assertGreaterEqual(suggested, 1)

    def test_short_history_yields_nan_not_fabrication(self) -> None:
        dates = pd.bdate_range("2025-01-01", periods=300)
        nav = 1.0 * (1.0003 ** np.arange(len(dates)))
        stats = holding_period_stats(pd.DataFrame({"date": dates, "nav": nav}))
        self.assertTrue(np.isnan(stats["hold_3y_win_rate"]))
        self.assertTrue(np.isnan(stats["hold_5y_win_rate"]))
        self.assertIsNone(suggest_holding_years({"hold_1y_win_rate": float("nan")}))

    def test_young_bull_market_fund_gets_no_holding_suggestion(self) -> None:
        # ~3 years of pure uptrend: 1y win rate is 100%, but that proves a bull
        # run, not a holding rule — the suggestion must stay empty.
        dates = pd.bdate_range("2023-08-01", periods=760)
        nav = 1.0 * (1.0005 ** np.arange(len(dates)))
        stats = holding_period_stats(pd.DataFrame({"date": dates, "nav": nav}))
        self.assertEqual(stats["hold_1y_win_rate"], 1.0)
        self.assertIsNone(suggest_holding_years(stats))


class DcaAndCalendarTest(unittest.TestCase):
    def test_monotonic_fund_dca_always_wins_but_lags_lump_sum(self) -> None:
        dates = pd.bdate_range("2018-01-01", periods=2200)
        nav = 1.0 * (1.0004 ** np.arange(len(dates)))
        frame = pd.DataFrame({"date": dates, "nav": nav})
        stats = dca_period_stats(frame)
        self.assertEqual(stats["dca_3y_win_rate"], 1.0)
        # in a straight rally, later buys cost more: DCA must trail lump sum
        hold = holding_period_stats(frame)
        self.assertLess(stats["dca_3y_median"], (1 + hold["hold_3y_median_ann"]) ** 3 - 1)

    def test_v_shape_favors_dca_over_lump_sum(self) -> None:
        # crash then full recovery: lump sum at the start round-trips to ~0,
        # DCA accumulates cheap units in the trough and ends positive
        dates = pd.bdate_range("2020-01-01", periods=900)
        down = np.linspace(1.0, 0.5, 378)
        up = np.linspace(0.5, 1.0, 378)
        flat = np.full(144, 1.0)
        nav = np.concatenate([down, up, flat])
        stats = dca_period_stats(pd.DataFrame({"date": dates, "nav": nav}), min_starts=1)
        self.assertGreater(stats["dca_3y_worst"], 0.15)

    def test_nav_gap_windows_are_masked_not_stretched(self) -> None:
        # 8-month quote gap: windows spanning it would cover 20 calendar months
        # while labeled 1-year DCA — they must be excluded, not stretched
        dates = pd.bdate_range("2016-01-01", periods=2400)
        nav = 1.0 * (1.0004 ** np.arange(len(dates)))
        frame = pd.DataFrame({"date": dates, "nav": nav})
        gap = (frame["date"] >= "2018-03-01") & (frame["date"] < "2018-11-01")
        gapped = frame[~gap]
        full_stats = dca_period_stats(frame)
        gap_stats = dca_period_stats(gapped)
        self.assertTrue(np.isfinite(gap_stats["dca_1y_win_rate"]))
        # monotonic series: every legitimate window wins in both variants
        self.assertEqual(full_stats["dca_1y_win_rate"], 1.0)
        self.assertEqual(gap_stats["dca_1y_win_rate"], 1.0)

    def test_short_history_dca_is_nan(self) -> None:
        dates = pd.bdate_range("2025-01-01", periods=260)
        nav = 1.0 * (1.0003 ** np.arange(len(dates)))
        stats = dca_period_stats(pd.DataFrame({"date": dates, "nav": nav}))
        self.assertTrue(np.isnan(stats["dca_1y_win_rate"]))

    def test_calendar_year_returns_marks_ytd(self) -> None:
        dates = pd.bdate_range("2022-01-01", periods=1200)
        nav = 1.0 * (1.0003 ** np.arange(len(dates)))
        rows = calendar_year_returns(pd.DataFrame({"date": dates, "nav": nav}))
        self.assertGreaterEqual(len(rows), 3)
        self.assertTrue(rows[-1]["ytd"])
        self.assertTrue(all(not row["ytd"] for row in rows[:-1]))
        self.assertTrue(all(row["return"] > 0 for row in rows))


class AdjustedNavTest(unittest.TestCase):
    def _dividend_series(self) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Fund earning +0.1%/day paying a 0.05/share dividend on day 100.

        单位净值 drops by the dividend on the ex-date; 累计净值 keeps adding it back.
        """
        dates = pd.bdate_range("2023-01-02", periods=200)
        unit = np.empty(len(dates))
        cum = np.empty(len(dates))
        unit[0] = cum[0] = 1.0
        for i in range(1, len(dates)):
            grown = unit[i - 1] * 1.001
            if i == 100:
                unit[i] = grown - 0.05
                cum[i] = cum[i - 1] + (grown - unit[i - 1])
            else:
                unit[i] = grown
                cum[i] = cum[i - 1] + (unit[i] - unit[i - 1])
        unit_frame = pd.DataFrame({"date": dates, "unit": unit})
        cum_frame = pd.DataFrame({"date": dates, "cum": cum})
        return unit_frame, cum_frame

    def test_dividend_day_is_continuous_via_cum_fallback(self) -> None:
        unit_frame, cum_frame = self._dividend_series()
        adjusted, stats = build_adjusted_nav(unit_frame, cum_frame)
        returns = adjusted["nav"].pct_change().dropna()
        # every day earns ~0.1%; the ex-dividend day must not show a crash
        self.assertGreater(float(returns.min()), 0.0009)
        self.assertLess(float(returns.max()), 0.0011)
        expected_total = 1.001 ** (len(unit_frame) - 1)
        self.assertAlmostEqual(float(adjusted["nav"].iloc[-1]), expected_total, delta=1e-6)
        self.assertEqual(stats["unit_fallback_rows"], 0)

    def test_growth_column_takes_priority(self) -> None:
        unit_frame, cum_frame = self._dividend_series()
        unit_frame = unit_frame.copy()
        unit_frame["growth"] = 0.002  # authoritative reported daily growth
        adjusted, stats = build_adjusted_nav(unit_frame, cum_frame)
        self.assertAlmostEqual(
            float(adjusted["nav"].iloc[-1]), 1.002 ** (len(unit_frame) - 1), delta=1e-6
        )
        self.assertEqual(stats["growth_rows"], len(unit_frame) - 1)

    def test_unit_only_fallback_matches_unit_ratio(self) -> None:
        dates = pd.bdate_range("2023-01-02", periods=100)
        unit = 1.0 * (1.001 ** np.arange(len(dates)))
        adjusted, stats = build_adjusted_nav(pd.DataFrame({"date": dates, "unit": unit}))
        self.assertAlmostEqual(float(adjusted["nav"].iloc[-1]), float(unit[-1] / unit[0]), delta=1e-9)
        self.assertEqual(stats["unit_fallback_rows"], len(dates) - 1)

    def test_adjusted_nav_beats_naive_cum_ratio_for_payers(self) -> None:
        unit_frame, cum_frame = self._dividend_series()
        adjusted, _ = build_adjusted_nav(unit_frame, cum_frame)
        adjusted_total = float(adjusted["nav"].iloc[-1]) - 1.0
        naive_cum_total = float(cum_frame["cum"].iloc[-1] / cum_frame["cum"].iloc[0]) - 1.0
        self.assertGreater(adjusted_total, naive_cum_total)

    def test_cum_gap_on_dividend_day_is_counted_as_unit_fallback(self) -> None:
        unit_frame, cum_frame = self._dividend_series()
        # drop the ex-dividend date from the cum series: that day has no growth
        # and no usable Δ累计, so it must be counted as an unadjusted row
        cum_frame = cum_frame.drop(index=100).reset_index(drop=True)
        _, stats = build_adjusted_nav(unit_frame, cum_frame)
        self.assertGreater(stats["unit_fallback_rows"], 0)


if __name__ == "__main__":
    unittest.main()
