"""Opt-in network smoke tests: detect AKShare/Eastmoney interface drift.

These are the project's early-warning system — data-source schema changes are
the most likely way this tool silently breaks. Run manually or on CI cron:

    FUND_PICKER_NETWORK_TESTS=1 .venv/bin/python -m unittest tests.test_network_smoke -v

Never enabled in the default offline test run.
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

import numpy as np

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

NETWORK = os.environ.get("FUND_PICKER_NETWORK_TESTS") == "1"


@unittest.skipUnless(NETWORK, "set FUND_PICKER_NETWORK_TESTS=1 to run network smoke tests")
class NetworkSmokeTest(unittest.TestCase):
    def test_nav_interfaces_still_parse_and_adjust(self) -> None:
        import fund_picker as fp
        from metrics import compute_metrics

        nav, source = fp.load_adjusted_nav("110020", 8)
        self.assertEqual(source, "adjusted")
        metrics = compute_metrics(nav, evaluation_years=3)
        self.assertGreater(metrics.history_years, 10)
        self.assertTrue(np.isfinite(metrics.annualized_return))
        self.assertTrue(np.isfinite(metrics.max_drawdown))

    def test_dividend_fund_has_no_crash_artifacts(self) -> None:
        # 110008 pays large dividends; unadjusted series would show ~-3% fake
        # drops on ex-dividend days for this low-volatility bond fund.
        import fund_picker as fp

        nav, source = fp.load_adjusted_nav("110008", 8)
        self.assertEqual(source, "adjusted")
        daily = nav["nav"].pct_change().dropna()
        self.assertGreater(float(daily.min()), -0.05)

    def test_rank_table_schema(self) -> None:
        import akshare as ak

        frame = ak.fund_open_fund_rank_em(symbol="全部")
        self.assertTrue(any("基金代码" in str(c) for c in frame.columns))
        self.assertTrue(any("近1年" in str(c) for c in frame.columns))
        self.assertGreater(len(frame), 5000)

    def test_ths_info_and_xq_fee_schedule(self) -> None:
        import akshare as ak

        import fund_picker as fp

        info = fp.parse_basic_info(ak.fund_info_ths(symbol="110020"))
        self.assertIn("管理费", info)
        self.assertIsNotNone(fp.parse_fee(info.get("管理费")))
        self.assertIsNotNone(fp.parse_share_size_yi(info.get("份额规模")))
        schedule = fp.parse_fee_schedule(ak.fund_individual_detail_info_xq(symbol="007339"))
        self.assertIsNotNone(schedule)
        self.assertIsNotNone(schedule["service_fee"])

    def test_index_pe_interface(self) -> None:
        import akshare as ak

        import fund_picker as fp

        valuation = fp.index_pe_percentile(ak.stock_index_pe_lg(symbol="沪深300"))
        self.assertIsNotNone(valuation)
        self.assertTrue(0.0 <= valuation["percentile"] <= 1.0)


if __name__ == "__main__":
    unittest.main()
