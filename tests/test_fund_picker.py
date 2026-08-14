from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import fund_picker as fp  # noqa: E402

BROAD = fp.DEFAULT_CONFIG["filters"]["broad_index_keywords"]


def make_universe() -> pd.DataFrame:
    rows = [
        # code, name, type, status, 近1年, 近3年, fee
        ("000001", "华夏沪深300ETF联接A", "指数型-股票", "开放申购", 15.0, 28.0, "0.12%"),
        ("000002", "华夏沪深300ETF联接C", "指数型-股票", "开放申购", 14.8, 27.5, "0.00%"),
        ("000003", "易方达中证500ETF联接A", "指数型-股票", "开放申购", 12.0, 20.0, "0.12%"),
        ("000004", "南方中证500信息技术联接A", "指数型-股票", "开放申购", 30.0, 40.0, "0.12%"),
        ("000005", "广发纳斯达克100ETF联接A(QDII)", "QDII-指数", "开放申购", 25.0, 60.0, "0.12%"),
        ("000006", "永赢稳健增利18个月持有混合A", "混合型-偏债", "开放申购", 6.0, 12.0, "0.08%"),
        ("000007", "博时转债增强债券A", "债券型-可转债", "开放申购", 18.0, 22.0, "0.08%"),
        ("000008", "招商产业债券A", "债券型-长债", "暂停申购", 4.5, 13.0, "0.08%"),
        ("000009", "天弘创业板ETF联接A", "指数型-股票", "开放申购", 35.0, 30.0, "0.12%"),
        ("000010", "华安创业板50ETF联接A", "指数型-股票", "开放申购", 36.0, 31.0, "0.12%"),
        ("000011", "南方创业板ETF联接A", "指数型-股票", "开放申购", 34.0, 29.0, "0.12%"),
        ("000012", "易方达创业板ETF联接A", "指数型-股票", "开放申购", 33.0, 28.5, "0.12%"),
        ("000013", "淳厚添益债券A", "债券型-混合二级", "开放申购", 12.0, 30.0, "0.08%"),
        ("000014", "招商双债增强债券A", "债券型-长债", "开放申购", 4.0, 12.5, "0.08%"),
    ]
    return pd.DataFrame(
        rows, columns=["基金代码", "基金简称", "基金类型", "申购状态", "近1年", "近3年", "手续费"]
    )


class ClassifyTest(unittest.TestCase):
    def test_broad_index_stays_core(self) -> None:
        self.assertEqual(fp.classify_bucket("华夏沪深300ETF联接A", "指数型-股票", fp.DEFAULT_CONFIG), "core-index")

    def test_compound_sector_name_is_thematic(self) -> None:
        # 中证500信息技术 contains a broad token but is a sector index
        self.assertEqual(
            fp.classify_bucket("南方中证500信息技术联接A", "指数型-股票", fp.DEFAULT_CONFIG), "thematic-index"
        )

    def test_quanzhi_sector_is_thematic(self) -> None:
        self.assertEqual(
            fp.classify_bucket("广发全指金融地产联接A", "指数型-股票", fp.DEFAULT_CONFIG), "thematic-index"
        )

    def test_bond_bucket_requires_bond_like_risk(self) -> None:
        # 偏债混合/固收+ carries equity risk → active, not bond
        self.assertEqual(fp.classify_bucket("永赢鑫欣混合A", "混合型-偏债", fp.DEFAULT_CONFIG), "active")
        self.assertEqual(fp.classify_bucket("招商产业债券A", "债券型-长债", fp.DEFAULT_CONFIG), "bond")
        self.assertEqual(fp.classify_bucket("天弘余额宝货币", "货币型", fp.DEFAULT_CONFIG), "bond")

    def test_qdii_gets_its_own_bucket(self) -> None:
        self.assertEqual(
            fp.classify_bucket("广发纳斯达克100ETF联接A(QDII)", "QDII-指数", fp.DEFAULT_CONFIG), "qdii"
        )
        self.assertTrue(fp.strategy_allowed("qdii", "best"))
        self.assertTrue(fp.strategy_allowed("qdii", "all"))
        self.assertFalse(fp.strategy_allowed("qdii", "core-index"))

    def test_best_mode_preselect_covers_buckets(self) -> None:
        frame = fp.add_preliminary_scores(
            fp.filter_universe(
                make_universe(),
                strategy="best",
                risk="medium",
                holding_years=3,
                allow_qdii=True,
                allow_lockup=False,
                allow_limited_purchase=True,
                prefer_share_class="auto",
                explicit_codes=None,
                config=fp.DEFAULT_CONFIG,
            ),
            "medium",
        )
        picked = fp.preselect_best_mode(frame, 10, 3, BROAD + fp.OVERSEAS_INDEX_KEYWORDS)
        buckets = {fp.classify_bucket(n, t, fp.DEFAULT_CONFIG) for n, t in zip(picked["基金简称"], picked["基金类型"])}
        self.assertIn("core-index", buckets)
        self.assertIn("qdii", buckets)
        self.assertIn("bond", buckets)

    def test_smart_beta_and_hk_are_not_core(self) -> None:
        # 红利/低波/港股通 are strategy or cross-border indices, not broad core
        self.assertEqual(
            fp.classify_bucket("摩根标普港股通低波红利指数A", "指数型-股票", fp.DEFAULT_CONFIG), "thematic-index"
        )
        self.assertEqual(
            fp.classify_bucket("华宝标普中国A股红利机会ETF联接C", "指数型-股票", fp.DEFAULT_CONFIG), "thematic-index"
        )


class HelperTest(unittest.TestCase):
    def test_extract_index_token_longest_match(self) -> None:
        self.assertEqual(fp.extract_index_token("华夏沪深300ETF联接A", BROAD), "沪深300")
        self.assertEqual(fp.extract_index_token("易方达蓝筹精选混合", BROAD), "")

    def test_parse_share_size_yi(self) -> None:
        self.assertAlmostEqual(fp.parse_share_size_yi("66.99亿份（2026-06-30）"), 66.99)
        self.assertAlmostEqual(fp.parse_share_size_yi("3800.00万份"), 0.38)
        self.assertIsNone(fp.parse_share_size_yi("--"))
        self.assertIsNone(fp.parse_share_size_yi(None))

    def test_percentile_na_fill_none_uses_observed_mean(self) -> None:
        scores = fp.percentile_score(pd.Series([0.15, 0.60, None]), higher_is_better=False, na_fill=None)
        # NaN must land mid-range of observed ranks, not tie the worst fund
        self.assertGreater(float(scores.iloc[2]), 0.5)
        self.assertLess(float(scores.iloc[2]), 1.0)

    def test_stale_config_lists_are_unioned_not_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text(
                "filters:\n  exclude_keywords:\n    - 封闭\n    - 持有期\n", encoding="utf-8"
            )
            config = fp.load_config(path)
            self.assertIn("持有", config["filters"]["exclude_keywords"])
            self.assertIn("持有期", config["filters"]["exclude_keywords"])
            self.assertIn("信息技术", config["filters"]["theme_keywords"])

    def test_validate_strategy_risk(self) -> None:
        self.assertIsNotNone(fp.validate_strategy_risk("core-index", "low", False))
        self.assertIsNotNone(fp.validate_strategy_risk("active", "low", False))
        self.assertIsNone(fp.validate_strategy_risk("bond", "low", False))
        self.assertIsNone(fp.validate_strategy_risk("core-index", "medium", False))
        self.assertIsNone(fp.validate_strategy_risk("core-index", "low", True))


class WatchlistTest(unittest.TestCase):
    def test_headerless_csv_keeps_first_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wl.csv"
            path.write_text("000051\n110020\n161017\n", encoding="utf-8")
            self.assertEqual(fp.load_watchlist(path), {"000051", "110020", "161017"})

    def test_headered_csv_still_works(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wl.csv"
            path.write_text("code,note\n000051,hs300\n110020,\n", encoding="utf-8")
            self.assertEqual(fp.load_watchlist(path), {"000051", "110020"})

    def test_digit_bearing_header_is_not_mistaken_for_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wl.csv"
            path.write_text("top10\n000051\n110020\n", encoding="utf-8")
            # "top10" must be treated as a header, not normalized into 000010
            self.assertEqual(fp.load_watchlist(path), {"000051", "110020"})

    def test_plain_text_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wl.txt"
            path.write_text("000051\n110020\n", encoding="utf-8")
            self.assertEqual(fp.load_watchlist(path), {"000051", "110020"})


class FilterUniverseTest(unittest.TestCase):
    def _filter(self, *, explicit: set[str] | None, strategy: str = "core-index", risk: str = "medium") -> pd.DataFrame:
        return fp.filter_universe(
            make_universe(),
            strategy=strategy,
            risk=risk,
            holding_years=3,
            allow_qdii=False,
            allow_lockup=False,
            allow_limited_purchase=True,
            prefer_share_class="auto",
            explicit_codes=explicit,
            config=fp.DEFAULT_CONFIG,
        )

    def test_explicit_mode_keeps_everything_user_asked_for(self) -> None:
        requested = {"000001", "000002", "000005", "000006", "000007", "000008"}
        result = self._filter(explicit=requested)
        # QDII, lockup, 转债, 暂停申购, and the A/C pair must all survive
        self.assertEqual(set(result["基金代码"]), requested)

    def test_auto_mode_excludes_qdii_and_lockup(self) -> None:
        result = self._filter(explicit=None, strategy="all")
        codes = set(result["基金代码"])
        self.assertNotIn("000005", codes)  # QDII
        self.assertNotIn("000006", codes)  # 18个月持有

    def test_auto_mode_dedupes_share_classes(self) -> None:
        result = self._filter(explicit=None)
        codes = set(result["基金代码"])
        self.assertIn("000001", codes)
        self.assertNotIn("000002", codes)  # C share deduped in favor of A

    def test_low_risk_bond_drops_convertible(self) -> None:
        result = self._filter(explicit=None, strategy="bond", risk="low")
        codes = set(result["基金代码"])
        self.assertNotIn("000007", codes)  # 转债 excluded even without 可转债 in name
        self.assertNotIn("000008", codes)  # 暂停申购 excluded in auto mode
        self.assertNotIn("000013", codes)  # 二级债: type says 混合二级 even though name doesn't
        self.assertIn("000014", codes)  # plain long-duration bond survives

    def test_stale_config_cannot_disable_lockup_exclusion(self) -> None:
        # A pre-upgrade config.yaml replaces exclude_keywords wholesale (deep_merge
        # semantics); the hardcoded lockup pattern must still catch 持有 funds.
        stale = fp.deep_merge(
            fp.DEFAULT_CONFIG,
            {"filters": {"exclude_keywords": ["封闭", "定开", "持有期", "养老"]}},
        )
        result = fp.filter_universe(
            make_universe(),
            strategy="bond",
            risk="low",
            holding_years=2,
            allow_qdii=False,
            allow_lockup=False,
            allow_limited_purchase=True,
            prefer_share_class="auto",
            explicit_codes=None,
            config=stale,
        )
        self.assertNotIn("000006", set(result["基金代码"]))  # 18个月持有


def make_fee_frame(rows: list[tuple[str, str, float]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["费用类型", "条件或名称", "费用"])


A_FEE_ROWS = [
    ("买入规则", "0.0万<买入金额<100.0万", 1.20),
    ("买入规则", "1000.0万<=买入金额", 1000.00),
    ("卖出规则", "0.0天<持有期限<7.0天", 1.50),
    ("卖出规则", "7.0天<=持有期限<365.0天", 0.50),
    ("卖出规则", "365.0天<=持有期限<2.0年", 0.25),
    ("卖出规则", "2.0年<=持有期限", 0.00),
    ("其他费用", "基金管理费", 0.15),
]
C_FEE_ROWS = [
    ("买入规则", "0.0万<买入金额", 0.00),
    ("卖出规则", "0.0天<持有期限<7.0天", 1.50),
    ("卖出规则", "7.0天<=持有期限", 0.00),
    ("其他费用", "销售服务费", 0.20),
]


class CachePathTest(unittest.TestCase):
    def test_chinese_keys_stay_injective(self) -> None:
        # 上证50 and 创业板50 both sanitize to "_50" — the digest suffix must
        # keep them apart or valuation caches serve the wrong index
        self.assertNotEqual(fp.cache_path("pe_上证50"), fp.cache_path("pe_创业板50"))
        # pure-ASCII keys keep their historical filenames (no cache invalidation)
        self.assertEqual(fp.cache_path("nav_110020").name, "nav_110020.pkl")


class FeeScheduleTest(unittest.TestCase):
    def test_parse_fee_schedule(self) -> None:
        a = fp.parse_fee_schedule(make_fee_frame(A_FEE_ROWS))
        self.assertAlmostEqual(a["buy_fee"], 1.20)  # fixed-yuan 1000.00 row ignored
        self.assertIsNone(a["service_fee"])
        self.assertAlmostEqual(fp.sell_fee_at(a, 100), 0.50)
        self.assertAlmostEqual(fp.sell_fee_at(a, 400), 0.25)
        self.assertAlmostEqual(fp.sell_fee_at(a, 900), 0.00)
        c = fp.parse_fee_schedule(make_fee_frame(C_FEE_ROWS))
        self.assertAlmostEqual(c["service_fee"], 0.20)
        self.assertAlmostEqual(fp.sell_fee_at(c, 100), 0.00)

    def test_month_denominated_tiers_parse(self) -> None:
        rows = [
            ("卖出规则", "0.0天<持有期限<7.0天", 1.50),
            ("卖出规则", "7天<=持有期限<6个月", 0.50),
            ("卖出规则", "6个月<=持有期限", 0.00),
            ("其他费用", "销售服务费", 0.20),
        ]
        schedule = fp.parse_fee_schedule(make_fee_frame(rows))
        self.assertIsNotNone(schedule)
        self.assertAlmostEqual(fp.sell_fee_at(schedule, 30), 0.50)
        self.assertAlmostEqual(fp.sell_fee_at(schedule, 200), 0.00)

    def test_unparseable_tier_fails_closed(self) -> None:
        rows = [
            ("卖出规则", "0.0天<持有期限<2周", 1.50),  # unknown unit 周
            ("其他费用", "销售服务费", 0.20),
        ]
        self.assertIsNone(fp.parse_fee_schedule(make_fee_frame(rows)))

    def test_open_ended_tier_uses_none_not_inf(self) -> None:
        a = fp.parse_fee_schedule(make_fee_frame(A_FEE_ROWS))
        self.assertIsNone(a["sell_tiers"][-1][1])  # JSON-safe open upper bound
        self.assertAlmostEqual(fp.sell_fee_at(a, 10000), 0.00)

    def test_ac_break_even(self) -> None:
        a = fp.parse_fee_schedule(make_fee_frame(A_FEE_ROWS))
        c = fp.parse_fee_schedule(make_fee_frame(C_FEE_ROWS))
        # 1折申购费 0.12%: A 赎回费在2年后归零，此时 C 已付 0.4% 服务费 → 2 年反超
        self.assertAlmostEqual(fp.ac_break_even_years(a, c, discount=0.1), 2.0)
        # 原价 1.2% 申购费需要 6 年服务费才追平
        self.assertAlmostEqual(fp.ac_break_even_years(a, c, discount=1.0), 6.0)
        self.assertIsNone(fp.ac_break_even_years({"buy_fee": None}, c))


class ValuationTest(unittest.TestCase):
    def test_pe_percentile_top_of_range(self) -> None:
        dates = pd.bdate_range("2014-01-01", periods=2800)
        frame = pd.DataFrame({"日期": dates, "滚动市盈率": np.linspace(10, 20, len(dates))})
        result = fp.index_pe_percentile(frame)
        self.assertEqual(result["label"], "偏高")
        self.assertGreater(result["percentile"], 0.95)
        self.assertGreaterEqual(result["window_years"], 5)

    def test_short_history_returns_none(self) -> None:
        dates = pd.bdate_range("2023-01-01", periods=700)
        frame = pd.DataFrame({"日期": dates, "滚动市盈率": np.linspace(10, 20, len(dates))})
        self.assertIsNone(fp.index_pe_percentile(frame))


class CorrelationTest(unittest.TestCase):
    def _candidate(self, code: str, weekly_returns: np.ndarray) -> fp.CandidateResult:
        dates = pd.date_range("2022-01-02", periods=len(weekly_returns) + 1, freq="W")
        nav = np.concatenate([[1.0], np.cumprod(1.0 + weekly_returns)])
        metrics = fp.FundMetrics(
            as_of="2026-08-12", history_years=4.0, window_start="2023-08-12", window_years=3.0,
            annualized_return=0.08, return_1y=0.1, return_3y=0.2, return_5y=float("nan"),
            volatility=0.15, max_drawdown=-0.1, current_drawdown=0.0, sharpe=0.4, sortino=0.5,
            calmar=0.8, positive_month_ratio=0.6, worst_month=-0.05, observations=1000,
        )
        item = fp.CandidateResult(
            code=code, name=f"fund{code}", fund_type="指数型-股票", bucket="core-index",
            purchase_status="开放申购", redemption_status="开放赎回", displayed_fee=0.1,
            preliminary_score=50.0, metrics=metrics,
        )
        item.nav_weekly = pd.Series(nav, index=dates)
        return item

    def test_identical_series_flagged_uncorrelated_not(self) -> None:
        base = np.resize(np.array([0.01, -0.005, 0.008, -0.002]), 200)
        anti = -base
        items = [
            self._candidate("000001", base),
            self._candidate("000002", base * 1.01),  # near-clone
            self._candidate("000003", anti),
        ]
        pairs = fp.correlation_pairs(items)
        self.assertEqual(len(pairs), 1)
        self.assertEqual({pairs[0]["code_a"], pairs[0]["code_b"]}, {"000001", "000002"})
        self.assertGreater(pairs[0]["corr"], 0.95)


class DiversityTest(unittest.TestCase):
    def test_preselect_caps_per_index(self) -> None:
        frame = fp.add_preliminary_scores(
            fp.filter_universe(
                make_universe(),
                strategy="core-index",
                risk="medium",
                holding_years=3,
                allow_qdii=False,
                allow_lockup=False,
                allow_limited_purchase=True,
                prefer_share_class="auto",
                explicit_codes=None,
                config=fp.DEFAULT_CONFIG,
            ),
            "medium",
        )
        picked = fp.diversify_preselect(frame, 4, 2, BROAD)
        tokens = [fp.extract_index_token(n, BROAD) for n in picked["基金简称"]]
        self.assertLessEqual(tokens.count("创业板"), 2)

    def test_select_top_one_per_index(self) -> None:
        def cand(code: str, name: str, score: float) -> fp.CandidateResult:
            metrics = fp.FundMetrics(
                as_of="2026-08-12", history_years=6.0, window_start="2023-08-12", window_years=3.0,
                annualized_return=0.08, return_1y=0.15, return_3y=0.28, return_5y=0.4,
                volatility=0.17, max_drawdown=-0.16, current_drawdown=-0.02, sharpe=0.4,
                sortino=0.5, calmar=0.5, positive_month_ratio=0.58, worst_month=-0.08, observations=1500,
            )
            item = fp.CandidateResult(
                code=code, name=name, fund_type="指数型-股票", bucket="core-index",
                purchase_status="开放申购", redemption_status="开放赎回", displayed_fee=0.12,
                preliminary_score=90.0, metrics=metrics,
            )
            item.final_score = score
            item.index_token = fp.extract_index_token(name, BROAD)
            return item

        ranked = [
            cand("000010", "华安创业板50ETF联接A", 90.0),
            cand("000009", "天弘创业板ETF联接A", 88.0),
            cand("000001", "华夏沪深300ETF联接A", 80.0),
            cand("000003", "易方达中证500ETF联接A", 75.0),
        ]
        top = fp.select_top(ranked, 3, 1)
        self.assertEqual([item.code for item in top], ["000010", "000001", "000003"])
        # cap disabled → plain head
        self.assertEqual([item.code for item in fp.select_top(ranked, 3, 0)], ["000010", "000009", "000001"])
        # fill path: only 2 distinct indices for top 3 → cap relaxed, but rank
        # order must stay monotonic in final_score
        two_indices = [item for item in ranked if item.code != "000003"]
        filled = fp.select_top(two_indices, 3, 1)
        self.assertEqual([item.code for item in filled], ["000010", "000009", "000001"])
        scores = [item.final_score for item in filled]
        self.assertEqual(scores, sorted(scores, reverse=True))


if __name__ == "__main__":
    unittest.main()
