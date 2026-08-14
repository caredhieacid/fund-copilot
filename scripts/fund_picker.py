#!/usr/bin/env python3
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

import numpy as np
import pandas as pd
import yaml

try:
    import akshare as ak
except ImportError as exc:  # pragma: no cover - user-facing install guard
    raise SystemExit(
        "Missing dependency 'akshare'. Run ./setup.sh in the skill directory first."
    ) from exc

from metrics import (
    FundMetrics,
    build_adjusted_nav,
    calendar_year_returns,
    compute_metrics,
    dca_period_stats,
    holding_period_stats,
    suggest_holding_years,
)

SKILL_DIR = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = SKILL_DIR / "config.yaml"
EXAMPLE_CONFIG_PATH = SKILL_DIR / "config.example.yaml"
CACHE_DIR = SKILL_DIR / "cache"


# Structural safety patterns, deliberately hardcoded: deep_merge replaces config
# lists wholesale, so a stale user config.yaml (pre-upgrade keyword lists) must
# not be able to silently disable these core exclusions.
LOCKUP_NAME_PATTERN = "持有|封闭|定开|滚动"
UNSAFE_BOND_NAME_PATTERN = "转债|二级债|增强收益|混合债"
UNSAFE_BOND_TYPE_PATTERN = "转债|二级"

# Overseas index names: used for per-index diversity grouping only (never for
# broad-vs-thematic classification — QDII has its own bucket).
OVERSEAS_INDEX_KEYWORDS = [
    "纳斯达克100", "纳斯达克", "标普500", "标普", "道琼斯", "日经225", "日经",
    "恒生科技", "恒生", "德国", "法国", "印度", "越南", "东南亚", "亚太", "全球", "海外", "MSCI",
]

BUCKET_ORDER = ["core-index", "qdii", "bond", "thematic-index", "active", "other"]
BUCKET_LABELS = {
    "core-index": "A股宽基指数",
    "qdii": "QDII（海外）",
    "bond": "债券",
    "thematic-index": "策略/主题指数",
    "active": "主动权益",
    "other": "其他",
}
# PRIIPs-style category floors for the reference holding period (whole years).
BUCKET_MIN_HOLD = {
    "core-index": 3,
    "qdii": 5,
    "bond": 1,
    "thematic-index": 5,
    "active": 5,
    "other": 3,
}

# Funds whose latest NAV lags the freshest candidate by more than this many
# calendar days are not measured at the same date as their peers — the
# cross-sectional percentiles would silently compare different points in time.
MAX_NAV_LAG_DAYS = 7

# Broad indices with reliable PE history on legulegu (via ak.stock_index_pe_lg);
# valuation percentiles are only shown for these — never approximated for others.
VALUATION_SYMBOLS = {"沪深300", "上证50", "中证500", "中证1000", "中证800", "深证100"}

# Weekly-return correlation above this among displayed picks triggers a
# redundancy warning (same trade wearing different names).
CORRELATION_WARN_THRESHOLD = 0.85

DISCLAIMER_TEXT = (
    "本报告由开源工具对公开历史数据做确定性计算生成，仅供学习研究参考，不构成投资建议、"
    "收益承诺或买卖邀约；基金有风险，历史业绩不代表未来表现，请以基金合同、招募说明书和"
    "销售平台页面为准，必要时咨询持牌投资顾问。本项目与支付宝/蚂蚁集团、东方财富/天天基金、"
    "同花顺均无关联或背书关系。"
)

DEFAULT_CONFIG: dict[str, Any] = {
    "defaults": {
        "strategy": "best",
        "risk": "medium",
        "holding_years": 3,
        "top_n": 5,
        "preselect_count": 30,
        "min_history_years": 3,
        "risk_free_rate": 0.015,
        "allow_qdii": False,
        "allow_lockup": False,
        "allow_limited_purchase": True,
        "prefer_share_class": "auto",
        "cache_ttl_hours": 8,
        "workers": 3,
        "max_per_index": 1,
        "preselect_per_index": 3,
        "size_floor_yi": 0.5,
        "size_flag_yi": 2.0,
    },
    "filters": {
        "exclude_keywords": ["封闭", "定开", "持有", "滚动", "养老", "FOF", "REIT", "分级", "后端", "美元", "港币"],
        "theme_keywords": [
            "医药", "医疗", "新能源", "半导体", "芯片", "军工", "证券", "银行", "白酒", "消费",
            "有色", "煤炭", "房地产", "互联网", "人工智能", "机器人", "传媒", "游戏", "通信",
            "光伏", "电池", "化工", "油气", "黄金", "商品", "信息技术", "金融", "地产", "能源",
            "材料", "环保", "农业", "电力", "基建",
            # 策略指数与跨境敞口不按宽基核心参赛（支付宝将其归为行业指数/中高风险）
            "红利", "低波", "港股",
        ],
        "broad_index_keywords": [
            "沪深300", "中证A500", "中证500", "中证1000", "中证800", "上证50", "深证100",
            "创业板", "科创50", "国证2000", "全指", "红利",
        ],
    },
}


@dataclass
class CandidateResult:
    code: str
    name: str
    fund_type: str
    bucket: str
    purchase_status: str
    redemption_status: str
    displayed_fee: float | None
    preliminary_score: float
    metrics: FundMetrics
    final_score: float = 0.0
    manager: str = ""
    inception_date: str = ""
    management_fee: str = ""
    custody_fee: str = ""
    share_size: str = ""
    risk_flags: list[str] | None = None
    nav_source: str = "adjusted"
    ongoing_fee: float | None = None
    share_size_yi: float | None = None
    index_token: str = ""
    holding_stats: dict[str, Any] | None = None
    suggested_hold: int | None = None
    reference_hold: int = 0
    nav_lag_days: int = 0
    # full-history weekly adjusted NAV; not serialized, excluded from __eq__
    # (a Series in the auto-generated __eq__ raises "truth value is ambiguous")
    nav_weekly: pd.Series | None = field(default=None, compare=False, repr=False)
    year_returns: list[dict[str, Any]] | None = None
    fee_schedule: dict[str, Any] | None = None
    valuation: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "code": self.code,
            "name": self.name,
            "fund_type": self.fund_type,
            "bucket": self.bucket,
            "purchase_status": self.purchase_status,
            "redemption_status": self.redemption_status,
            "displayed_fee_pct": self.displayed_fee,
            "preliminary_score": self.preliminary_score,
            "final_score": self.final_score,
            "manager": self.manager,
            "inception_date": self.inception_date,
            "management_fee": self.management_fee,
            "custody_fee": self.custody_fee,
            "share_size": self.share_size,
            "risk_flags": self.risk_flags or [],
            "nav_source": self.nav_source,
            "ongoing_fee_pct": self.ongoing_fee,
            "share_size_yi": self.share_size_yi,
            "index_token": self.index_token,
            "suggested_hold_years": self.suggested_hold,
            "reference_hold_years": self.reference_hold,
            "nav_lag_days": self.nav_lag_days,
            "year_returns": self.year_returns or [],
            "fee_schedule": self.fee_schedule,
            "valuation": self.valuation,
        }
        payload.update(self.holding_stats or {})
        payload.update(self.metrics.to_dict())
        return payload


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(path: Path | None) -> dict[str, Any]:
    config = DEFAULT_CONFIG
    chosen = path or (DEFAULT_CONFIG_PATH if DEFAULT_CONFIG_PATH.exists() else EXAMPLE_CONFIG_PATH)
    if chosen.exists():
        with chosen.open("r", encoding="utf-8") as handle:
            loaded = yaml.safe_load(handle) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"Config root must be a mapping: {chosen}")
        config = deep_merge(DEFAULT_CONFIG, loaded)
        # Filter keyword lists are unioned with built-in defaults, not replaced:
        # a config.yaml written before an upgrade must not silently disable
        # newer keywords (deep_merge swaps lists wholesale).
        for key, default_list in DEFAULT_CONFIG["filters"].items():
            user_list = list(config["filters"].get(key) or [])
            config["filters"][key] = list(dict.fromkeys(user_list + list(default_list)))
    return config


def normalize_code(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits[-6:].zfill(6) if digits else ""


def numeric_series(series: pd.Series) -> pd.Series:
    cleaned = (
        series.astype(str)
        .str.replace("%", "", regex=False)
        .str.replace(",", "", regex=False)
        .replace({"--": np.nan, "nan": np.nan, "None": np.nan, "": np.nan})
    )
    return pd.to_numeric(cleaned, errors="coerce")


def parse_fee(value: Any) -> float | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    text = str(value).strip().replace("%", "")
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return float(match.group()) if match else None


def cache_path(key: str) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", key)
    if safe != key:
        # Sanitizing must stay injective: 上证50 and 创业板50 both collapse to
        # "_50", which would silently serve the wrong index's cached data.
        safe += "." + hashlib.md5(key.encode("utf-8")).hexdigest()[:8]
    return CACHE_DIR / f"{safe}.pkl"


# akshare evaluates Eastmoney's pingzhongdata JS via mini-racer (V8), whose
# allocator is not thread-safe: concurrent first-time fetches crash the process
# with a native FATAL. All cache-miss loads are serialized through this lock;
# cache hits stay lock-free.
_AKSHARE_LOCK = threading.Lock()


def cached_frame(key: str, ttl_hours: float, loader: Callable[[], pd.DataFrame]) -> pd.DataFrame:
    path = cache_path(key)
    if path.exists():
        age_hours = (time.time() - path.stat().st_mtime) / 3600
        if age_hours <= ttl_hours:
            try:
                return pd.read_pickle(path)
            except Exception:
                path.unlink(missing_ok=True)
    with _AKSHARE_LOCK:
        frame = loader()
    if not isinstance(frame, pd.DataFrame):
        raise TypeError(f"Loader {key!r} did not return a DataFrame")
    frame.to_pickle(path)
    return frame


def retry_call(fn: Callable[[], pd.DataFrame], *, attempts: int = 3, base_delay: float = 0.8) -> pd.DataFrame:
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as exc:  # network/data-source failures are expected occasionally
            last_error = exc
            if attempt < attempts:
                time.sleep(base_delay * attempt)
    assert last_error is not None
    raise last_error


def load_universe(ttl_hours: float) -> pd.DataFrame:
    rankings = cached_frame(
        "fund_open_fund_rank_all",
        ttl_hours,
        lambda: retry_call(lambda: ak.fund_open_fund_rank_em(symbol="全部")),
    )
    names = cached_frame(
        "fund_name_all",
        ttl_hours,
        lambda: retry_call(ak.fund_name_em),
    )
    daily = cached_frame(
        "fund_open_fund_daily",
        min(ttl_hours, 4),
        lambda: retry_call(ak.fund_open_fund_daily_em),
    )

    for frame in (rankings, names, daily):
        for col in frame.columns:
            if "基金代码" in str(col):
                frame[col] = frame[col].map(normalize_code)

    ranking_code = next((c for c in rankings.columns if "基金代码" in str(c)), None)
    name_code = next((c for c in names.columns if "基金代码" in str(c)), None)
    daily_code = next((c for c in daily.columns if "基金代码" in str(c)), None)
    if not ranking_code or not name_code:
        raise RuntimeError("AKShare response is missing fund code columns")

    names_keep = [name_code]
    for wanted in ("基金简称", "基金类型"):
        if wanted in names.columns:
            names_keep.append(wanted)
    merged = rankings.merge(names[names_keep], left_on=ranking_code, right_on=name_code, how="left", suffixes=("", "_basic"))
    merged["基金代码"] = merged[ranking_code].map(normalize_code)

    if "基金简称" not in merged.columns:
        possible_names = [c for c in merged.columns if "基金简称" in str(c)]
        if possible_names:
            merged["基金简称"] = merged[possible_names[0]]
    elif "基金简称_basic" in merged.columns:
        merged["基金简称"] = merged["基金简称"].fillna(merged["基金简称_basic"])

    if "基金类型" not in merged.columns:
        merged["基金类型"] = ""

    if daily_code:
        daily_cols = [daily_code]
        for col in ("申购状态", "赎回状态", "手续费"):
            if col in daily.columns:
                daily_cols.append(col)
        daily_subset = daily[daily_cols].drop_duplicates(subset=[daily_code], keep="last")
        merged = merged.merge(daily_subset, left_on="基金代码", right_on=daily_code, how="left", suffixes=("", "_daily"))

    return merged


def load_watchlist(path: Path) -> set[str]:
    if not path.exists():
        raise FileNotFoundError(path)
    if path.suffix.lower() in {".csv", ".tsv"}:
        sep = "\t" if path.suffix.lower() == ".tsv" else ","
        frame = pd.read_csv(path, dtype=str, sep=sep)
        named = next((c for c in frame.columns if str(c).strip().lower() in {"code", "fund_code", "基金代码"}), None)
        if named is None and re.fullmatch(r"\d{6}", str(frame.columns[0]).strip()):
            # headerless file: pandas swallowed the first code row as the header.
            # Require exactly 6 digits — a header like "top10" must not be
            # normalized into a bogus fund code.
            frame = pd.read_csv(path, dtype=str, sep=sep, header=None)
            named = frame.columns[0]
        code_col = named if named is not None else frame.columns[0]
        codes = {normalize_code(v) for v in frame[code_col].dropna()}
    else:
        codes = {normalize_code(line) for line in path.read_text(encoding="utf-8").splitlines()}
    return {code for code in codes if code}


def classify_bucket(name: str, fund_type: str, config: dict[str, Any]) -> str:
    text = f"{name} {fund_type}".upper()
    filters = config["filters"]
    broad = any(keyword.upper() in text for keyword in filters.get("broad_index_keywords", []))
    thematic = any(keyword.upper() in text for keyword in filters.get("theme_keywords", []))

    if "QDII" in text:
        return "qdii"
    # Bond bucket means bond-like risk: only 债券型 funds and money-market
    # products. 偏债混合/固收+ carry equity sleeves and belong to active.
    if "货币" in text or "同业存单" in text or "债券型" in fund_type or re.search(r"纯债|短债|中短债|长债", text):
        return "bond"
    if "指数" in text or "ETF" in text:
        return "core-index" if broad and not thematic else "thematic-index"
    if "股票" in text or "混合" in text:
        return "active"
    return "other"


def strategy_allowed(bucket: str, strategy: str) -> bool:
    mapping = {
        "core-index": {"core-index"},
        "bond": {"bond"},
        "active": {"active"},
        "balanced": {"core-index", "bond", "active"},
        "all": {"core-index", "thematic-index", "bond", "active", "qdii", "other"},
        "best": {"core-index", "thematic-index", "bond", "active", "qdii"},
    }
    return bucket in mapping.get(strategy, mapping["core-index"])


def normalize_base_name(name: str) -> str:
    text = str(name).strip()
    text = re.sub(r"\((?:人民币|场外|前端|后端)[^)]*\)", "", text)
    text = re.sub(r"(?:人民币|前端|后端)$", "", text)
    text = re.sub(r"(?:A|B|C|D|E|H|I|R|Y)$", "", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", "", text)


def share_suffix(name: str) -> str:
    suffix_match = re.search(r"([A-EHIRY])$", str(name).strip(), re.IGNORECASE)
    return suffix_match.group(1).upper() if suffix_match else "NONE"


def share_preference(name: str, holding_years: int, preference: str) -> int:
    suffix = share_suffix(name)
    if preference in {"A", "C"}:
        order = [preference, "NONE", "A" if preference == "C" else "C", "E", "B", "D", "H", "I", "R", "Y"]
    elif holding_years >= 1:
        order = ["A", "NONE", "C", "E", "B", "D", "H", "I", "R", "Y"]
    else:
        order = ["C", "E", "A", "NONE", "B", "D", "H", "I", "R", "Y"]
    return order.index(suffix) if suffix in order else len(order)


def extract_index_token(name: str, broad_keywords: Iterable[str]) -> str:
    """Longest broad-index keyword contained in the fund name, or ""."""
    text = str(name).upper()
    for keyword in sorted({str(k).upper() for k in broad_keywords if str(k).strip()}, key=len, reverse=True):
        if keyword in text:
            return keyword
    return ""


def parse_share_size_yi(text: Any) -> float | None:
    """Parse 份额规模 strings like '66.99亿份（2026-06-30）' into 亿份."""
    raw = str(text or "").replace(",", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*亿份", raw)
    if match:
        return float(match.group(1))
    match = re.search(r"(\d+(?:\.\d+)?)\s*万份", raw)
    if match:
        return float(match.group(1)) / 10000.0
    return None


def validate_strategy_risk(strategy: str, risk: str, explicit_mode: bool) -> str | None:
    if explicit_mode:
        return None
    if risk == "low" and strategy in {"core-index", "active"}:
        return (
            f"--risk low 目前只保留债券型基金，与 --strategy {strategy} 的组合必然为空。"
            "请改用 --strategy bond/balanced/all，或将风险档位调整为 medium。"
        )
    return None


def _parse_holding_bounds(cond: str) -> tuple[float, float | None] | None:
    """'365.0天<=持有期限<2.0年' → (365.0, 730.0) in days; upper bound None = open-ended.

    Returns None for non-holding rows. Raises ValueError when the condition
    contains numbers the unit regex did not capture (e.g. an unknown unit):
    a partially-parsed tier table silently corrupts the A/C break-even, so the
    whole schedule must be discarded instead.
    """
    if "持有期限" not in cond:
        return None
    matches = re.findall(r"(\d+(?:\.\d+)?)\s*(个月|月|天|年)", cond)
    all_numbers = re.findall(r"\d+(?:\.\d+)?", cond)
    if len(matches) != len(all_numbers) or not matches:
        raise ValueError(f"unparseable holding condition: {cond!r}")
    unit_days = {"天": 1.0, "月": 30.44, "个月": 30.44, "年": 365.0}
    to_days = lambda num, unit: float(num) * unit_days[unit]  # noqa: E731
    if len(matches) >= 2:
        return (to_days(*matches[0]), to_days(*matches[1]))
    value = to_days(*matches[0])
    if re.search(r"持有期限\s*<", cond):
        return (0.0, value)
    return (value, None)


def parse_fee_schedule(raw: pd.DataFrame) -> dict[str, Any] | None:
    """Parse 雪球 fund_individual_detail_info_xq fee table (费用类型/条件或名称/费用)."""
    if raw is None or raw.empty or len(raw.columns) < 3:
        return None
    kind_col, cond_col, fee_col = raw.columns[:3]
    schedule: dict[str, Any] = {"buy_tiers": [], "sell_tiers": [], "service_fee": None, "buy_fee": None}
    for _, row in raw.iterrows():
        kind, cond = str(row[kind_col]), str(row[cond_col])
        fee = pd.to_numeric(row[fee_col], errors="coerce")
        if not np.isfinite(fee):
            continue
        fee = float(fee)
        if "买入" in kind:
            schedule["buy_tiers"].append([cond, fee])
        elif "卖出" in kind:
            try:
                bounds = _parse_holding_bounds(cond)
            except ValueError:
                return None  # fail closed: a partial tier table is worse than none
            if bounds:
                schedule["sell_tiers"].append([bounds[0], bounds[1], fee])
        elif "销售服务" in cond:
            schedule["service_fee"] = fee
    # smallest-amount percentage tier; rows with fee >= 10 are fixed-yuan amounts
    percent_tiers = [fee for _, fee in schedule["buy_tiers"] if fee < 10]
    schedule["buy_fee"] = percent_tiers[0] if percent_tiers else None
    return schedule


def sell_fee_at(schedule: dict[str, Any], days: float) -> float:
    for low, high, fee in schedule.get("sell_tiers", []):
        if low <= days and (high is None or days < high):
            return fee
    return 0.0


def ac_break_even_years(
    a_schedule: dict[str, Any], c_schedule: dict[str, Any], *, discount: float = 0.1, max_years: float = 10.0
) -> float | None:
    """Smallest holding period at which the A share's total cost stops exceeding C's.

    Costs in % of principal: A = buy fee × discount + exit fee; C = service fee ×
    years + exit fee (management/custody fees are identical across share classes
    and cancel out). Returns None if fee data is missing or A never catches up.
    """
    if a_schedule.get("buy_fee") is None or c_schedule.get("service_fee") is None:
        return None
    step = 0.25
    t = step
    while t <= max_years:
        days = t * 365.0
        cost_a = a_schedule["buy_fee"] * discount + sell_fee_at(a_schedule, days)
        cost_c = (c_schedule.get("buy_fee") or 0.0) * discount + c_schedule["service_fee"] * t + sell_fee_at(c_schedule, days)
        if cost_a <= cost_c:
            return t
        t += step
    return None


def load_fee_schedule(code: str, ttl_hours: float) -> dict[str, Any] | None:
    try:
        raw = cached_frame(
            f"feexq_{code}",
            max(ttl_hours, 72),
            lambda: retry_call(lambda: ak.fund_individual_detail_info_xq(symbol=code), attempts=2),
        )
        return parse_fee_schedule(raw)
    except Exception:
        return None


def index_pe_percentile(frame: pd.DataFrame, *, years: int = 10, min_years: float = 5.0) -> dict[str, Any] | None:
    """Current TTM-PE percentile within the trailing window; None if history < min_years."""
    date_col = next((c for c in frame.columns if "日期" in str(c)), None)
    pe_col = next((c for c in frame.columns if str(c) == "滚动市盈率"), None)
    if date_col is None or pe_col is None:
        return None
    data = frame[[date_col, pe_col]].copy()
    data[date_col] = pd.to_datetime(data[date_col], errors="coerce")
    data[pe_col] = pd.to_numeric(data[pe_col], errors="coerce")
    data = data.dropna().sort_values(date_col)
    if data.empty:
        return None
    end = data[date_col].iloc[-1]
    window = data[data[date_col] >= end - pd.DateOffset(years=years)]
    span_years = (window[date_col].iloc[-1] - window[date_col].iloc[0]).days / 365.25
    if span_years < min_years:
        return None
    current = float(window[pe_col].iloc[-1])
    percentile = float((window[pe_col] <= current).mean())
    label = "偏低" if percentile < 0.30 else ("偏高" if percentile > 0.70 else "适中")
    return {
        "metric": "滚动市盈率",
        "pe": current,
        "percentile": percentile,
        "label": label,
        "window_years": round(span_years, 1),
    }


def load_index_valuation(symbol: str, ttl_hours: float) -> dict[str, Any] | None:
    try:
        raw = cached_frame(
            f"pe_{symbol}",
            max(ttl_hours, 24),
            lambda: retry_call(lambda: ak.stock_index_pe_lg(symbol=symbol), attempts=2),
        )
        return index_pe_percentile(raw)
    except Exception:
        return None


def valuation_symbol(result: "CandidateResult") -> str | None:
    if "创业板50" in result.name:
        return "创业板50"
    return result.index_token if result.index_token in VALUATION_SYMBOLS else None


def correlation_pairs(
    items: list["CandidateResult"], *, threshold: float = CORRELATION_WARN_THRESHOLD, years: int = 3, min_weeks: int = 52
) -> list[dict[str, Any]]:
    """High-correlation pairs among displayed picks — same trade, different names."""
    series: dict[str, pd.Series] = {}
    for item in items:
        if item.nav_weekly is None or len(item.nav_weekly) < 2:
            continue
        cutoff = item.nav_weekly.index[-1] - pd.DateOffset(years=years)
        returns = item.nav_weekly[item.nav_weekly.index >= cutoff].pct_change().dropna()
        if len(returns) >= min_weeks:
            series[item.code] = returns
    codes = [item.code for item in items if item.code in series]
    pairs: list[dict[str, Any]] = []
    for i in range(len(codes)):
        for j in range(i + 1, len(codes)):
            joined = pd.concat([series[codes[i]], series[codes[j]]], axis=1, join="inner").dropna()
            if len(joined) < min_weeks:
                continue
            corr = float(joined.iloc[:, 0].corr(joined.iloc[:, 1]))
            if np.isfinite(corr) and corr >= threshold:
                pairs.append({"code_a": codes[i], "code_b": codes[j], "corr": round(corr, 2)})
    return pairs


def reference_holding_years(result: "CandidateResult") -> int:
    """Category floor, stretched by the fund's own worst drawdown-recovery span."""
    floor_years = BUCKET_MIN_HOLD.get(result.bucket, 3)
    recovery_years = 0
    stats = result.holding_stats or {}
    if stats.get("max_underwater_days"):
        recovery_years = math.ceil(stats["max_underwater_days"] / 365.25)
    return max(floor_years, recovery_years, result.suggested_hold or 0)


def select_top(results: list["CandidateResult"], top_n: int, max_per_index: int) -> list["CandidateResult"]:
    """Pick the top N in score order, capping funds per tracked index (0 disables).

    When there are fewer distinct index groups than top_n, remaining slots are
    filled with the best cap-exceeding funds; the result is re-sorted so rank
    order stays monotonic in final_score.
    """
    if max_per_index <= 0:
        return results[:top_n]
    picked: list[CandidateResult] = []
    counts: dict[str, int] = {}
    for item in results:
        token = item.index_token
        if token and counts.get(token, 0) >= max_per_index:
            continue
        picked.append(item)
        if token:
            counts[token] = counts.get(token, 0) + 1
        if len(picked) >= top_n:
            break
    if len(picked) < top_n:
        for item in results:
            if len(picked) >= top_n:
                break
            if all(item is not chosen for chosen in picked):
                picked.append(item)
    picked.sort(key=lambda item: item.final_score, reverse=True)
    return picked


def preselect_best_mode(
    frame: pd.DataFrame, count: int, per_index: int, token_keywords: Iterable[str]
) -> pd.DataFrame:
    """Per-bucket preselect quotas so every category reaches the NAV stage."""
    shares = {"core-index": 0.25, "qdii": 0.20, "bond": 0.20, "thematic-index": 0.15, "active": 0.20}
    parts: list[pd.DataFrame] = []
    for bucket, share in shares.items():
        subset = frame[frame["bucket"] == bucket]
        if subset.empty:
            continue
        quota = max(3, int(round(count * share)))
        parts.append(diversify_preselect(subset, quota, per_index, token_keywords))
    if not parts:
        return frame.head(count)
    picked = pd.concat(parts)
    if len(picked) < count:
        rest = frame.loc[~frame.index.isin(picked.index)]
        picked = pd.concat([picked, rest.head(count - len(picked))])
    return picked


def diversify_preselect(
    frame: pd.DataFrame, count: int, per_index: int, broad_keywords: Iterable[str]
) -> pd.DataFrame:
    """Cap preselected rows per tracked index so one hot index cannot flood the pool."""
    if per_index <= 0 or "基金简称" not in frame.columns:
        return frame.head(count)
    tokens = frame["基金简称"].map(lambda n: extract_index_token(n, broad_keywords))
    picked_idx: list[Any] = []
    counts: dict[str, int] = {}
    for idx, token in tokens.items():
        if token and counts.get(token, 0) >= per_index:
            continue
        picked_idx.append(idx)
        if token:
            counts[token] = counts.get(token, 0) + 1
        if len(picked_idx) >= count:
            break
    if len(picked_idx) < count:
        chosen = set(picked_idx)
        for idx in frame.index:
            if idx not in chosen:
                picked_idx.append(idx)
                if len(picked_idx) >= count:
                    break
    return frame.loc[picked_idx]


def json_safe(value: Any) -> Any:
    """Convert numpy/pandas values and non-finite floats into strict JSON values."""
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    if value is pd.NA:
        return None
    return value


def filter_universe(
    frame: pd.DataFrame,
    *,
    strategy: str,
    risk: str,
    holding_years: int,
    allow_qdii: bool,
    allow_lockup: bool,
    allow_limited_purchase: bool,
    prefer_share_class: str,
    explicit_codes: set[str] | None,
    config: dict[str, Any],
) -> pd.DataFrame:
    result = frame.copy()
    result["基金代码"] = result["基金代码"].map(normalize_code)
    if "基金简称" not in result.columns:
        result["基金简称"] = ""
    if "基金类型" not in result.columns:
        result["基金类型"] = ""
    result["基金简称"] = result["基金简称"].fillna("").astype(str)
    result["基金类型"] = result["基金类型"].fillna("").astype(str)

    if explicit_codes:
        result = result[result["基金代码"].isin(explicit_codes)]

    result["bucket"] = [
        classify_bucket(name, fund_type, config)
        for name, fund_type in zip(result["基金简称"], result["基金类型"], strict=False)
    ]
    if not explicit_codes:
        result = result[result["bucket"].map(lambda b: strategy_allowed(b, strategy))]

    # Explicit codes are the user's own candidates: never silently filter them out.
    # Conditions like QDII/lockup/暂停申购 surface as risk flags instead.
    text = (result["基金简称"] + " " + result["基金类型"]).str.upper()
    if not allow_qdii and not explicit_codes:
        result = result[~text.str.contains("QDII", na=False)]
        text = (result["基金简称"] + " " + result["基金类型"]).str.upper()

    if not allow_lockup and not explicit_codes:
        exclude = config["filters"].get("exclude_keywords", [])
        pattern = "|".join(re.escape(str(k).upper()) for k in exclude if str(k).strip())
        if pattern:
            result = result[~text.str.contains(pattern, regex=True, na=False)]
        result = result[~result["基金简称"].str.contains(LOCKUP_NAME_PATTERN, regex=True, na=False)]

    if (strategy in {"bond", "best"} or risk == "low") and not explicit_codes:
        result = result[~result["基金简称"].str.contains(UNSAFE_BOND_NAME_PATTERN, regex=True, na=False)]
        # 二级债/转债基金往往名称不带标识，但类型列会写明（如“债券型-混合二级”）
        result = result[~result["基金类型"].str.contains(UNSAFE_BOND_TYPE_PATTERN, regex=True, na=False)]

    if risk == "low" and not explicit_codes:
        result = result[result["bucket"] == "bond"]
    elif risk == "medium" and not explicit_codes and strategy == "all":
        result = result[result["bucket"].isin({"core-index", "bond", "active"})]

    if "申购状态" in result.columns and not explicit_codes:
        status = result["申购状态"].fillna("").astype(str)
        if allow_limited_purchase:
            buyable = status.str.contains("开放申购|限大额|限额", regex=True, na=False) | status.eq("")
        else:
            buyable = status.str.contains("开放申购", regex=False, na=False) | status.eq("")
        result = result[buyable]

    for col in ["近6月", "近1年", "近2年", "近3年", "今年来", "成立来"]:
        if col in result.columns:
            result[col] = numeric_series(result[col])
    if "手续费" in result.columns:
        result["fee_num"] = result["手续费"].map(parse_fee)
    else:
        result["fee_num"] = np.nan

    # Require enough medium-term evidence when automatically screening.
    if not explicit_codes:
        if holding_years >= 3 and "近3年" in result.columns:
            result = result[result["近3年"].notna()]
        elif "近1年" in result.columns:
            result = result[result["近1年"].notna()]

    if prefer_share_class != "keep-all" and not explicit_codes:
        result["base_name"] = result["基金简称"].map(normalize_base_name)
        result["share_pref"] = result["基金简称"].map(
            lambda n: share_preference(n, holding_years, prefer_share_class)
        )
        result = result.sort_values(["base_name", "share_pref", "基金代码"]).drop_duplicates("base_name", keep="first")

    return result.reset_index(drop=True)


def percentile_score(series: pd.Series, *, higher_is_better: bool = True, na_fill: float | None = 0.25) -> pd.Series:
    """Percentile-rank a metric; NaN rows get na_fill (None = mean of observed ranks)."""
    values = pd.to_numeric(series, errors="coerce")
    if values.notna().sum() <= 1:
        return pd.Series(0.5, index=series.index)
    ranked = values.rank(pct=True, method="average")
    if not higher_is_better:
        ranked = 1.0 - ranked + (1.0 / max(values.notna().sum(), 1))
    if na_fill is None:
        # Ranks span [1/n, 1], so a constant 0.5 is bottom-of-range in small
        # pools; the observed mean is the genuinely neutral fill.
        na_fill = float(ranked.mean()) if ranked.notna().any() else 0.5
    return ranked.fillna(na_fill).clip(0.0, 1.0)


def add_preliminary_scores(frame: pd.DataFrame, risk: str) -> pd.DataFrame:
    result = frame.copy()
    weights_by_risk = {
        "low": {"近1年": 0.15, "近2年": 0.25, "近3年": 0.30, "fee_num": 0.10},
        "medium": {"近1年": 0.20, "近2年": 0.25, "近3年": 0.40, "fee_num": 0.15},
        "high": {"近6月": 0.10, "近1年": 0.25, "近2年": 0.25, "近3年": 0.30, "fee_num": 0.10},
    }
    weights = weights_by_risk.get(risk, weights_by_risk["medium"])
    score = pd.Series(0.0, index=result.index)
    total_weight = 0.0
    for col, weight in weights.items():
        if col not in result.columns:
            continue
        score += percentile_score(result[col], higher_is_better=(col != "fee_num")) * weight
        total_weight += weight
    if total_weight == 0:
        score[:] = 0.5
    else:
        score /= total_weight

    consistency_cols = [c for c in ("近1年", "近2年", "近3年") if c in result.columns]
    if consistency_cols:
        positive_ratio = (result[consistency_cols] > 0).mean(axis=1)
        # Low risk: consistency matters more than the raw-return level, so the
        # preselect funnel does not hand final scoring only the hottest funds.
        blend = 0.30 if risk == "low" else 0.10
        score = score * (1.0 - blend) + positive_ratio * blend

    result["preliminary_score"] = (score * 100).round(2)
    return result.sort_values("preliminary_score", ascending=False).reset_index(drop=True)


def extract_cum_frame(raw: pd.DataFrame) -> pd.DataFrame:
    date_col = next((c for c in raw.columns if "日期" in str(c) or "date" in str(c).lower()), None)
    cum_col = next((c for c in raw.columns if "累计净值" in str(c)), None)
    if cum_col is None:
        cum_col = next((c for c in raw.columns if "净值" in str(c)), None)
    if date_col is None or cum_col is None:
        raise ValueError(f"Unexpected cumulative NAV columns: {list(raw.columns)}")
    return raw[[date_col, cum_col]].rename(columns={date_col: "date", cum_col: "cum"})


def extract_unit_frame(raw: pd.DataFrame) -> pd.DataFrame:
    date_col = next((c for c in raw.columns if "日期" in str(c) or "date" in str(c).lower()), None)
    unit_col = next((c for c in raw.columns if "单位净值" in str(c)), None)
    growth_col = next((c for c in raw.columns if "日增长率" in str(c)), None)
    if date_col is None or unit_col is None:
        raise ValueError(f"Unexpected unit NAV columns: {list(raw.columns)}")
    columns = [date_col, unit_col] + ([growth_col] if growth_col else [])
    frame = raw[columns].rename(columns={date_col: "date", unit_col: "unit", growth_col: "growth"})
    if "growth" in frame.columns:
        # Eastmoney reports 日增长率 in percent; it is dividend-adjusted (verified empirically)
        frame["growth"] = pd.to_numeric(frame["growth"], errors="coerce") / 100.0
    return frame


def load_adjusted_nav(code: str, ttl_hours: float) -> tuple[pd.DataFrame, str]:
    """Fetch 单位净值 and 累计净值 series and build a dividend-adjusted growth index."""
    unit_frame: pd.DataFrame | None = None
    cum_frame: pd.DataFrame | None = None
    unit_error: Exception | None = None
    try:
        unit_raw = cached_frame(
            f"navu_{code}",
            ttl_hours,
            lambda: retry_call(lambda: ak.fund_open_fund_info_em(symbol=code, indicator="单位净值走势"), attempts=3),
        )
        unit_frame = extract_unit_frame(unit_raw)
    except Exception as exc:
        unit_error = exc
    try:
        cum_raw = cached_frame(
            f"nav_{code}",
            ttl_hours,
            lambda: retry_call(lambda: ak.fund_open_fund_info_em(symbol=code, indicator="累计净值走势"), attempts=3),
        )
        cum_frame = extract_cum_frame(cum_raw)
    except Exception:
        cum_frame = None

    if unit_frame is not None:
        adjusted, stats = build_adjusted_nav(unit_frame, cum_frame)
        if stats["unit_fallback_rows"] == 0:
            source = "adjusted"
        elif stats["growth_rows"] == 0 and stats["cum_fallback_rows"] == 0:
            source = "unit-only"
        else:
            # Some days fell through to the unadjusted unit ratio (missing
            # growth + cum gap): a dividend on such a day would look like a
            # crash, so the series must be flagged as approximate.
            source = "partial-adjusted"
        return adjusted, source
    if cum_frame is not None:
        # last resort: the old dividend-damped approximation — flagged downstream
        return cum_frame.rename(columns={"cum": "nav"}), "cumulative-fallback"
    assert unit_error is not None
    raise unit_error


def evaluate_candidate(row: pd.Series, *, evaluation_years: int, risk_free_rate: float, ttl_hours: float) -> CandidateResult:
    code = normalize_code(row["基金代码"])
    nav, nav_source = load_adjusted_nav(code, ttl_hours)
    metrics = compute_metrics(
        nav,
        evaluation_years=evaluation_years,
        risk_free_rate=risk_free_rate,
    )
    holding = holding_period_stats(nav)
    holding.update(dca_period_stats(nav))
    nav_series = nav.assign(date=pd.to_datetime(nav["date"])).set_index("date")["nav"]
    nav_weekly = nav_series.resample("W").last().dropna()
    return CandidateResult(
        code=code,
        name=str(row.get("基金简称", "")),
        fund_type=str(row.get("基金类型", "")),
        bucket=str(row.get("bucket", "other")),
        purchase_status=str(row.get("申购状态", "") or ""),
        redemption_status=str(row.get("赎回状态", "") or ""),
        displayed_fee=parse_fee(row.get("手续费")),
        preliminary_score=float(row.get("preliminary_score", 0.0)),
        metrics=metrics,
        nav_source=nav_source,
        holding_stats=holding,
        suggested_hold=suggest_holding_years(holding),
        nav_weekly=nav_weekly,
        year_returns=calendar_year_returns(nav),
    )


def final_score(
    results: list[CandidateResult],
    risk: str,
    *,
    evaluation_years: int,
    size_flag_yi: float,
    size_floor_yi: float = 0.5,
) -> None:
    if not results:
        return
    # Sortino is dropped as a scoring factor (rank-correlated with sharpe and
    # annualized_return, it double-counted the return signal); it is still
    # computed and reported. The preliminary-score overlay is gone for the same
    # reason — preselection already consumed it. Ongoing cost (管理费+托管费)
    # replaces the near-uniform displayed front-load fee: it is the factor that
    # actually differentiates funds tracking the same index.
    frame = pd.DataFrame(
        {
            "annualized_return": [r.metrics.annualized_return for r in results],
            "sharpe": [r.metrics.sharpe for r in results],
            "max_drawdown": [r.metrics.max_drawdown for r in results],
            "volatility": [r.metrics.volatility for r in results],
            "positive_month_ratio": [r.metrics.positive_month_ratio for r in results],
            "current_drawdown": [r.metrics.current_drawdown for r in results],
            "ongoing_fee": [r.ongoing_fee for r in results],
        }
    )
    # These weights are declared priors, NOT parameters fitted to history: with
    # ~30 funds and overlapping return windows, tuning them on past performance
    # is guaranteed overfitting. PRs that "optimize the weights on backtests"
    # will be rejected; see README 评分口径.
    weights_by_risk = {
        "low": {
            "annualized_return": 0.12,
            "sharpe": 0.12,
            "max_drawdown": 0.28,
            "volatility": 0.18,
            "positive_month_ratio": 0.15,
            "current_drawdown": 0.05,
            "ongoing_fee": 0.10,
        },
        "medium": {
            "annualized_return": 0.28,
            "sharpe": 0.17,
            "max_drawdown": 0.20,
            "volatility": 0.08,
            "positive_month_ratio": 0.10,
            "current_drawdown": 0.05,
            "ongoing_fee": 0.12,
        },
        "high": {
            "annualized_return": 0.38,
            "sharpe": 0.17,
            "max_drawdown": 0.12,
            "volatility": 0.05,
            "positive_month_ratio": 0.10,
            "current_drawdown": 0.06,
            "ongoing_fee": 0.12,
        },
    }
    weights = weights_by_risk.get(risk, weights_by_risk["medium"])
    lower_better = {"max_drawdown", "volatility", "current_drawdown", "ongoing_fee"}
    score = pd.Series(0.0, index=frame.index)
    for col, weight in weights.items():
        values = frame[col]
        if col in {"max_drawdown", "current_drawdown"}:
            values = values.abs()
        # Missing ongoing fee (enrich failure) should stay neutral, not punitive.
        na_fill = None if col == "ongoing_fee" else 0.25
        score += percentile_score(values, higher_is_better=(col not in lower_better), na_fill=na_fill) * weight
    for index, result in enumerate(results):
        result.final_score = round(float(score.iloc[index] * 100), 2)
        result.risk_flags = build_risk_flags(
            result,
            risk,
            evaluation_years=evaluation_years,
            size_flag_yi=size_flag_yi,
            size_floor_yi=size_floor_yi,
        )


def build_risk_flags(
    result: CandidateResult,
    risk: str,
    *,
    evaluation_years: int,
    size_flag_yi: float,
    size_floor_yi: float = 0.5,
) -> list[str]:
    m = result.metrics
    flags: list[str] = []
    name_type = f"{result.name} {result.fund_type}".upper()
    if not result.purchase_status:
        flags.append("未获取到当前申购状态，需在支付宝内核验")
    elif "暂停" in result.purchase_status:
        flags.append(f"当前申购状态为“{result.purchase_status}”，可能无法买入")
    elif "限" in result.purchase_status:
        flags.append(f"当前申购状态为“{result.purchase_status}”")
    if "QDII" in name_type:
        flags.append("QDII 基金：涉及海外市场、汇率与额度限制")
    if re.search(LOCKUP_NAME_PATTERN, result.name):
        flags.append("含锁定期/封闭运作安排，期间无法赎回")
    if "转债" in result.name or "转债" in result.fund_type:
        flags.append("转债类基金：波动接近权益类资产")
    elif "二级" in result.fund_type:
        flags.append("二级债基：含权益仓位，回撤大于纯债")
    elif result.bucket == "bond" and ("偏债" in result.fund_type or result.fund_type.startswith("混合")):
        flags.append("偏债混合（固收+）：含权益仓位，回撤可能大于纯债")
    if m.history_years < 3:
        flags.append("历史不足3年")
    if result.nav_lag_days > MAX_NAV_LAG_DAYS:
        flags.append(f"净值更新滞后 {result.nav_lag_days} 天，指标与其他候选的取数日不一致")
    if result.reference_hold and evaluation_years < result.reference_hold:
        flags.append(f"计划持有 {evaluation_years} 年短于该基金参考持有期 {result.reference_hold} 年")
    if m.window_years + 0.1 < evaluation_years:
        flags.append(
            f"评估窗口仅 {m.window_years:.1f} 年，短于请求的 {evaluation_years} 年，与其他候选不完全可比"
        )
    elif m.window_years - 0.5 > evaluation_years:
        flags.append(
            f"评估窗口 {m.window_years:.1f} 年，长于请求的 {evaluation_years} 年（近期净值发布稀疏），与其他候选不完全可比"
        )
    if result.nav_source != "adjusted":
        flags.append("分红复权数据不完整，指标为近似值")
    drawdown_threshold = {"low": -0.08, "medium": -0.25, "high": -0.40}.get(risk, -0.25)
    if m.max_drawdown < drawdown_threshold:
        flags.append(f"历史最大回撤较大（{m.max_drawdown:.1%}）")
    if m.current_drawdown < -0.10:
        flags.append(f"当前仍处于较深回撤（{m.current_drawdown:.1%}）")
    if np.isfinite(m.return_1y) and m.return_1y > 0.50:
        flags.append("近一年涨幅很高，存在追高风险")
    if result.share_size_yi is not None:
        if result.share_size_yi < size_floor_yi:
            flags.append(f"份额规模仅 {result.share_size_yi:.2f} 亿份，接近清盘线，清盘风险高")
        elif result.share_size_yi < size_flag_yi:
            flags.append(f"份额规模较小（{result.share_size_yi:.2f} 亿份），存在清盘/限购风险")
    else:
        flags.append("未获取到份额规模，无法核验清盘风险")
    if result.ongoing_fee is not None and result.ongoing_fee > 1.0:
        flags.append(f"持续费用较高（管理费+托管费约 {result.ongoing_fee:.2f}%/年）")
    if result.displayed_fee is not None and result.displayed_fee > 0.5:
        flags.append(f"展示申购费率较高（{result.displayed_fee:.2f}%，为东财优惠价，支付宝以页面为准）")
    if result.name.upper().endswith("C") and m.history_years >= 1:
        service = (result.fee_schedule or {}).get("service_fee")
        if service is not None:
            flags.append(f"C类销售服务费 {service:.2f}%/年，长期持有需与A类费用对比")
        else:
            flags.append("C类份额长期持有可能产生较高销售服务费，需与A类比较")
    return flags


def parse_basic_info(raw: pd.DataFrame) -> dict[str, str]:
    if raw.empty or len(raw.columns) < 2:
        return {}
    field_col = next((c for c in raw.columns if "字段" in str(c)), raw.columns[0])
    value_col = next((c for c in raw.columns if "值" in str(c)), raw.columns[1])
    return {
        str(row[field_col]).strip(): str(row[value_col]).strip()
        for _, row in raw[[field_col, value_col]].dropna(how="all").iterrows()
    }


def enrich_result(result: CandidateResult, ttl_hours: float) -> None:
    try:
        raw = cached_frame(
            f"basic_{result.code}",
            max(ttl_hours, 24),
            lambda: retry_call(lambda: ak.fund_info_ths(symbol=result.code), attempts=2),
        )
        info = parse_basic_info(raw)
    except Exception:
        return
    result.manager = info.get("基金经理", "")
    result.inception_date = info.get("成立日期", "")
    result.management_fee = info.get("管理费", "")
    result.custody_fee = info.get("托管费", "")
    result.share_size = info.get("份额规模", "")
    fee_parts = [parse_fee(result.management_fee), parse_fee(result.custody_fee)]
    known = [part for part in fee_parts if part is not None]
    result.ongoing_fee = float(sum(known)) if known else None
    result.share_size_yi = parse_share_size_yi(result.share_size)


def pct(value: float | None) -> str:
    if value is None or not np.isfinite(value):
        return "—"
    return f"{value:.2%}"


def num(value: float | None, digits: int = 2) -> str:
    if value is None or not np.isfinite(value):
        return "—"
    return f"{value:.{digits}f}"


def hold_rate_text(stats: dict[str, Any] | None, key: str) -> str:
    value = (stats or {}).get(key)
    if value is None or not np.isfinite(value):
        return "样本不足"
    return f"{value:.0%}"


def result_reason(result: CandidateResult) -> str:
    m = result.metrics
    parts = [
        f"年化{pct(m.annualized_return)}",
        f"最大回撤{pct(m.max_drawdown)}",
        f"夏普{num(m.sharpe)}",
        f"正收益月份{pct(m.positive_month_ratio)}",
    ]
    return "；".join(parts)


def render_report(
    results: list[CandidateResult],
    *,
    strategy: str,
    risk: str,
    holding_years: int,
    requested_top: int,
    explicit_mode: bool,
    failures: list[tuple[str, str]],
    max_per_index: int = 0,
) -> str:
    ordered = sorted(results, key=lambda item: item.final_score, reverse=True)
    best_mode = strategy == "best" and not explicit_mode
    picks_by_bucket: dict[str, list[CandidateResult]] = {}
    if best_mode:
        for bucket in BUCKET_ORDER:
            subset = [item for item in ordered if item.bucket == bucket]
            if subset:
                limit = 4 if bucket == "qdii" else 3
                picks_by_bucket[bucket] = select_top(subset, limit, max_per_index if max_per_index > 0 else 1)
        top = [item for picks in picks_by_bucket.values() for item in picks]
    else:
        top = select_top(ordered, requested_top, 0 if explicit_mode else max_per_index)
    data_as_of = max((item.metrics.as_of for item in results), default="—")
    generated_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    mode = "指定支付宝候选池" if explicit_mode else "公开公募基金自动初筛"
    lines = [
        "# 支付宝基金候选筛选报告",
        "",
        f"- 生成时间：{generated_at}",
        f"- 净值数据截止：{data_as_of}",
        f"- 模式：{mode}",
        f"- 策略：{strategy}",
        f"- 风险档位：{risk}",
        f"- 计划持有期：{holding_years} 年",
        "- 数据：AKShare 聚合的东方财富/天天基金与同花顺公开基金数据；收益/回撤等指标按分红复权口径计算",
    ]
    if not explicit_mode and max_per_index > 0:
        token_counts: dict[str, int] = {}
        for item in top:
            if item.index_token:
                token_counts[item.index_token] = token_counts.get(item.index_token, 0) + 1
        cap_note = (
            "；候选指数种类不足，已按评分补位，部分指数超出上限"
            if any(count > max_per_index for count in token_counts.values())
            else ""
        )
        lines.append(f"- 排名去同质化：同一指数最多保留 {max_per_index} 只{cap_note}（全部候选见 JSON 输出）")
    lines.extend(
        [
            "",
            "> 本报告只负责研究筛选，不登录支付宝、不下单。最终必须在支付宝内按基金代码核验是否可买、限额、费率和风险等级。",
            "",
        ]
    )

    if not top:
        lines.extend(["## 结果", "", "没有得到满足条件且净值数据完整的候选基金。"])
        append_failures(lines, failures)
        return "\n".join(lines) + "\n"

    if best_mode:
        lines.extend(["## 直接结论", ""])
        for bucket, picks in picks_by_bucket.items():
            leader = picks[0]
            lines.append(
                f"- **{BUCKET_LABELS[bucket]}首选：{leader.name}（{leader.code}）**，"
                f"类别内评分 {leader.final_score:.1f}/100；参考持有 ≥{leader.reference_hold} 年。"
            )
        lines.extend(
            [
                "",
                "> 跨类别的风险收益特征不同，评分仅在同类别内可比；先按资金用途和风险承受选类别，再看类别内排名。",
                "",
                "## 排名（按类别分组）",
                "",
                "| 类别 | 排名 | 基金代码 | 基金名称 | 综合分 | 近1年 | 近3年 | 评估期年化 | 最大回撤 | 年化波动 | 夏普 | 持续费/年 | 参考持有 | 申购状态 |",
                "|---|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
            ]
        )
        for bucket, picks in picks_by_bucket.items():
            for rank, item in enumerate(picks, start=1):
                m = item.metrics
                lines.append(
                    "| {label} | {rank} | {code} | {name} | {score:.1f} | {r1} | {r3} | {ann} | {mdd} | {vol} | {sharpe} | {ongoing} | {hold} | {status} |".format(
                        label=BUCKET_LABELS.get(item.bucket, item.bucket),
                        rank=rank,
                        code=item.code,
                        name=item.name.replace("|", "/"),
                        score=item.final_score,
                        r1=pct(m.return_1y),
                        r3=pct(m.return_3y),
                        ann=pct(m.annualized_return),
                        mdd=pct(m.max_drawdown),
                        vol=pct(m.volatility),
                        sharpe=num(m.sharpe),
                        ongoing=f"{item.ongoing_fee:.2f}%" if item.ongoing_fee is not None else "—",
                        hold=f"≥{item.reference_hold}年",
                        status=item.purchase_status or "待核验",
                    )
                )
    else:
        lines.extend(
            [
                "## 直接结论",
                "",
                f"**优先候选：{top[0].name}（{top[0].code}）**，综合评分 {top[0].final_score:.1f}/100。",
                "",
                f"核心依据：{result_reason(top[0])}。",
                "",
                "## 排名",
                "",
                "| 排名 | 基金代码 | 基金名称 | 类型 | 综合分 | 近1年 | 近3年 | 评估期年化 | 窗口 | 最大回撤 | 年化波动 | 夏普 | 正收益月份 | 持续费/年 | 参考持有 | 申购状态 |",
                "|---:|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
            ]
        )
        for rank, item in enumerate(top, start=1):
            m = item.metrics
            lines.append(
                "| {rank} | {code} | {name} | {kind} | {score:.1f} | {r1} | {r3} | {ann} | {window} | {mdd} | {vol} | {sharpe} | {pos} | {ongoing} | {hold} | {status} |".format(
                    rank=rank,
                    code=item.code,
                    name=item.name.replace("|", "/"),
                    kind=item.fund_type.replace("|", "/") or item.bucket,
                    score=item.final_score,
                    r1=pct(m.return_1y),
                    r3=pct(m.return_3y),
                    ann=pct(m.annualized_return),
                    window=f"{m.window_years:.1f}年",
                    mdd=pct(m.max_drawdown),
                    vol=pct(m.volatility),
                    sharpe=num(m.sharpe),
                    pos=pct(m.positive_month_ratio),
                    ongoing=f"{item.ongoing_fee:.2f}%" if item.ongoing_fee is not None else "—",
                    hold=f"≥{item.reference_hold}年",
                    status=item.purchase_status or "待核验",
                )
            )

    redundancy = correlation_pairs(top)
    if redundancy:
        name_by_code = {item.code: item.name for item in top}
        lines.extend(["", "## 相关性提示", ""])
        for pair in redundancy:
            lines.append(
                f"- {name_by_code[pair['code_a']]}（{pair['code_a']}）与 "
                f"{name_by_code[pair['code_b']]}（{pair['code_b']}）近3年周收益相关性 {pair['corr']:.2f}"
                "，历史走势高度同步，同时持有对分散风险帮助有限。"
            )

    if explicit_mode:
        ac_lines: list[str] = []
        by_base: dict[str, dict[str, CandidateResult]] = {}
        for item in results:
            by_base.setdefault(normalize_base_name(item.name), {})[share_suffix(item.name)] = item
        for base, members in by_base.items():
            a_item, c_item = members.get("A"), members.get("C")
            if not a_item or not c_item or not a_item.fee_schedule or not c_item.fee_schedule:
                continue
            a_fee = a_item.fee_schedule
            c_fee = c_item.fee_schedule
            breakeven_discount = ac_break_even_years(a_fee, c_fee, discount=0.1)
            breakeven_full = ac_break_even_years(a_fee, c_fee, discount=1.0)
            parts = [f"- {base}：A（{a_item.code}）申购费原价 {a_fee['buy_fee']:.2f}%" if a_fee.get("buy_fee") is not None else f"- {base}："]
            if c_fee.get("service_fee") is not None:
                parts.append(f"C（{c_item.code}）销售服务费 {c_fee['service_fee']:.2f}%/年")
            text = "；".join(parts)
            if breakeven_discount is not None:
                text += f"。按支付宝常见1折申购费估算，持有约 {breakeven_discount:.2g} 年以上 A 类更省"
                if breakeven_full is not None:
                    text += f"（申购费原价口径约 {breakeven_full:.2g} 年）"
                text += "。费率以支付宝页面为准。"
            ac_lines.append(text)
        if ac_lines:
            lines.extend(["", "## A/C 份额费用对比", ""])
            lines.extend(ac_lines)

    lines.extend(["", "## 逐只说明", ""])
    for rank, item in enumerate(top, start=1):
        m = item.metrics
        lines.append(f"### {rank}. {item.name}（{item.code}）")
        lines.append("")
        lines.append(f"- 评分：{item.final_score:.1f}/100；{result_reason(item)}。")
        lines.append(
            f"- 评估窗口：{item.metrics.window_start} → {item.metrics.as_of}（{item.metrics.window_years:.1f} 年）"
            + (f"；指数分组：{item.index_token}。" if item.index_token else "。")
        )
        hs = item.holding_stats or {}
        holding_line = (
            f"- 历史持有体验（样本 {hs.get('hold_history_years', 0):.1f} 年）：任意时点买入并持有1年，"
            f"正收益窗口占比 {hold_rate_text(hs, 'hold_1y_win_rate')}、3年 {hold_rate_text(hs, 'hold_3y_win_rate')}、"
            f"5年 {hold_rate_text(hs, 'hold_5y_win_rate')}"
        )
        worst_3y = hs.get("hold_3y_worst")
        worst_1y = hs.get("hold_1y_worst")
        if worst_3y is not None and np.isfinite(worst_3y):
            holding_line += f"；最差3年窗口 {worst_3y:.1%}"
        elif worst_1y is not None and np.isfinite(worst_1y):
            holding_line += f"；最差1年窗口 {worst_1y:.1%}"
        if hs.get("max_underwater_days") is not None:
            holding_line += f"；历史最长回本约 {hs['max_underwater_days'] / 30:.0f} 个月"
        if hs.get("current_underwater_days"):
            holding_line += f"；当前距前高 {hs['current_underwater_days']} 天"
        lines.append(holding_line + "。")
        lines.append(
            f"- 参考持有期：{item.reference_hold} 年以上（依据：基金类别下限与历史最长回本时长；历史不代表未来）。"
        )
        dca_bits = []
        for w in (1, 3, 5):
            rate = hs.get(f"dca_{w}y_win_rate")
            median = hs.get(f"dca_{w}y_median")
            if rate is not None and np.isfinite(rate) and median is not None and np.isfinite(median):
                dca_bits.append(f"{w}年 {rate:.0%}（中位总收益 {median:+.1%}）")
        if dca_bits:
            lines.append("- 定投历史窗口（每月定投，正收益占比）：" + "、".join(dca_bits) + "。")
        if item.year_returns:
            year_text = "｜".join(
                f"{row['year']}{'(YTD)' if row['ytd'] else ''} {row['return']:+.1%}" for row in item.year_returns
            )
            lines.append(f"- 分年度收益：{year_text}。")
        window_bits = [f"评估窗 {pct(m.annualized_return)}"]
        if np.isfinite(m.return_5y):
            window_bits.append(f"5年年化 {(1 + m.return_5y) ** (1 / 5) - 1:.2%}")
        history_years = hs.get("hold_history_years") or 0
        if history_years > 1 and item.nav_weekly is not None and len(item.nav_weekly) > 1:
            total_growth = float(item.nav_weekly.iloc[-1] / item.nav_weekly.iloc[0])
            window_bits.append(f"成立以来年化 {total_growth ** (1 / history_years) - 1:.2%}")
        lines.append("- 多窗口年化：" + "、".join(window_bits) + "。")
        if item.valuation:
            valuation = item.valuation
            lines.append(
                f"- 指数估值参考：{valuation['metric']} {valuation['pe']:.1f}，"
                f"处于近{valuation['window_years']:.0f}年 {valuation['percentile']:.0%} 分位（{valuation['label']}）"
                "——数据参考，非投资建议。"
            )
        if item.manager:
            lines.append(f"- 基金经理：{item.manager}；成立日期：{item.inception_date or '—'}；份额规模：{item.share_size or '—'}。")
        if item.management_fee or item.custody_fee:
            lines.append(
                f"- 管理费：{item.management_fee or '—'}；托管费：{item.custody_fee or '—'}；"
                f"东财展示申购费：{item.displayed_fee if item.displayed_fee is not None else '—'}%"
                "（第三方优惠价，支付宝折扣可能不同，以支付宝页面为准）。"
            )
        if item.risk_flags:
            lines.append("- 风险提示：" + "；".join(item.risk_flags) + "。")
        else:
            lines.append("- 风险提示：未触发预设硬性风险标记，但仍可能发生本金亏损。")
        lines.append("")

    lines.extend(
        [
            "## 支付宝内最后核验",
            "",
            "1. 在支付宝基金页面搜索**基金代码**，不要只按相似名称购买。",
            "2. 确认当前为开放申购，查看单日限额、最低买入金额和你的风险测评是否允许购买。",
            "3. 对比 A/C 类费用；持有期较长时不要只因为 C 类“0申购费”就默认选择 C 类。",
            "4. 检查基金名称是否新增了持有期、QDII、主题行业或其他限制；代码不同即视为不同产品。",
            "5. 不依据一次排名重仓，排名只反映历史数据，不代表未来收益。",
            "",
            "## 方法边界",
            "",
            "- 自动模式能筛公开公募基金，但无法读取你个人支付宝账户的实际上架范围、风险等级或专属费率。",
            "- 主动基金的现任经理任职分段业绩没有被完整校正，因此默认策略优先宽基指数；主动基金排名只能作为初筛。",
            "- 数据源可能延迟、缺失或临时失效。程序遇到缺失会跳过，不会编造结果。",
            "- “历史持有体验”“参考持有期”是对历史净值的滚动统计与类别经验下限，不构成对未来收益或保本的承诺。",
        ]
    )
    append_failures(lines, failures)
    lines.extend(["", "## 免责声明", "", DISCLAIMER_TEXT])
    return "\n".join(lines) + "\n"


def append_failures(lines: list[str], failures: list[tuple[str, str]]) -> None:
    if not failures:
        return
    lines.extend(["", "## 数据失败与剔除记录", ""])
    for code, error in failures[:20]:
        lines.append(f"- {code}: {error}")
    if len(failures) > 20:
        lines.append(f"- ……另有 {len(failures) - 20} 条记录，完整列表见 JSON 输出")


def write_outputs(
    args: argparse.Namespace,
    results: list[CandidateResult],
    *,
    explicit_mode: bool,
    explicit_codes: set[str],
    failures: list[tuple[str, str]],
) -> str:
    report = render_report(
        results,
        strategy=args.strategy,
        risk=args.risk,
        holding_years=args.holding_years,
        requested_top=args.top,
        explicit_mode=explicit_mode,
        failures=failures,
        max_per_index=args.max_per_index,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report, encoding="utf-8")

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "data_as_of": max((item.metrics.as_of for item in results), default=None),
        "strategy": args.strategy,
        "risk": args.risk,
        "holding_years": args.holding_years,
        "explicit_mode": explicit_mode,
        "requested_codes": sorted(explicit_codes) if explicit_mode else [],
        "results": [item.as_dict() for item in results],
        "failures": [{"code": code, "error": error} for code, error in failures],
        "disclaimer": DISCLAIMER_TEXT,
    }
    args.json_output.parent.mkdir(parents=True, exist_ok=True)
    args.json_output.write_text(
        json.dumps(json_safe(payload), ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    return report


def parse_codes(raw: str | None) -> set[str]:
    if not raw:
        return set()
    return {code for token in re.split(r"[,，\s]+", raw) if (code := normalize_code(token))}


def build_parser(config: dict[str, Any]) -> argparse.ArgumentParser:
    defaults = config["defaults"]
    parser = argparse.ArgumentParser(
        description="Screen and compare Chinese public mutual funds for manual purchase through Alipay.",
    )
    parser.add_argument(
        "--strategy",
        choices=["best", "core-index", "bond", "active", "balanced", "all"],
        default=defaults["strategy"],
        help="best = all categories incl. QDII, scored within category, grouped report.",
    )
    parser.add_argument("--risk", choices=["low", "medium", "high"], default=defaults["risk"])
    parser.add_argument("--holding-years", type=int, default=int(defaults["holding_years"]))
    parser.add_argument("--top", type=int, default=int(defaults["top_n"]))
    parser.add_argument("--preselect", type=int, default=int(defaults["preselect_count"]))
    parser.add_argument("--min-history-years", type=float, default=float(defaults["min_history_years"]))
    parser.add_argument("--risk-free-rate", type=float, default=float(defaults["risk_free_rate"]))
    parser.add_argument("--codes", help="Comma/space separated fund codes. Restricts analysis to these codes.")
    parser.add_argument("--watchlist", type=Path, help="CSV/TSV/text file containing Alipay candidate fund codes.")
    parser.add_argument("--allow-qdii", action="store_true", default=bool(defaults["allow_qdii"]))
    parser.add_argument("--allow-lockup", action="store_true", default=bool(defaults["allow_lockup"]))
    parser.add_argument(
        "--strict-open-purchase",
        action="store_true",
        default=not bool(defaults["allow_limited_purchase"]),
        help="Exclude limited-purchase funds; require explicit open purchase status.",
    )
    parser.add_argument("--prefer-share-class", choices=["auto", "A", "C", "keep-all"], default=defaults["prefer_share_class"])
    parser.add_argument(
        "--max-per-index",
        type=int,
        default=int(defaults.get("max_per_index", 1)),
        help="Auto mode: cap funds per tracked index in the final ranking (0 disables).",
    )
    parser.add_argument("--cache-ttl-hours", type=float, default=float(defaults["cache_ttl_hours"]))
    parser.add_argument("--workers", type=int, default=int(defaults["workers"]))
    parser.add_argument("--config", type=Path, help="Optional YAML config override.")
    parser.add_argument("--output", type=Path, default=Path("/tmp/alipay_fund_report.md"))
    parser.add_argument("--json-output", type=Path, default=Path("/tmp/alipay_fund_report.json"))
    parser.add_argument("--refresh", action="store_true", help="Delete cached data before running.")
    return parser


def main(argv: list[str] | None = None) -> int:
    preliminary_parser = argparse.ArgumentParser(add_help=False)
    preliminary_parser.add_argument("--config", type=Path)
    preliminary_args, _ = preliminary_parser.parse_known_args(argv)
    config = load_config(preliminary_args.config)
    parser = build_parser(config)
    args = parser.parse_args(argv)

    if args.holding_years <= 0 or args.top <= 0 or args.preselect <= 0:
        parser.error("holding-years, top, and preselect must be positive")

    explicit_codes = parse_codes(args.codes)
    if args.watchlist:
        explicit_codes |= load_watchlist(args.watchlist)
    explicit_mode = bool(explicit_codes)

    incompatible = validate_strategy_risk(args.strategy, args.risk, explicit_mode)
    if incompatible:
        parser.error(incompatible)

    # Cache deletion only after all argument validation has passed.
    if args.refresh and CACHE_DIR.exists():
        for path in CACHE_DIR.glob("*.pkl"):
            path.unlink(missing_ok=True)

    # best mode is the "recommend across everything buyable" mode: QDII competes
    # by design (暂停申购 rows are still excluded; 限大额 kept and flagged).
    allow_qdii = args.allow_qdii or args.strategy == "best"

    print("[1/4] Loading public fund universe and current purchase status...", file=sys.stderr)
    universe = load_universe(args.cache_ttl_hours)
    filtered = filter_universe(
        universe,
        strategy=args.strategy,
        risk=args.risk,
        holding_years=args.holding_years,
        allow_qdii=allow_qdii,
        allow_lockup=args.allow_lockup,
        allow_limited_purchase=not args.strict_open_purchase,
        prefer_share_class=args.prefer_share_class,
        explicit_codes=explicit_codes or None,
        config=config,
    )

    failures: list[tuple[str, str]] = []
    if explicit_mode:
        surviving = set(filtered["基金代码"])
        for code in sorted(explicit_codes - surviving):
            failures.append(
                (code, "不在东财开放式基金排行数据中（可能为货币基金、新发基金、已清盘或代码有误），未能评估")
            )
    if filtered.empty:
        for code, error in failures:
            print(f"[skip] {code}: {error}", file=sys.stderr)
        if explicit_mode and failures:
            # Still produce the reports so每个未能评估的代码有书面交代 (explicit-mode
            # contract: user codes never vanish silently).
            write_outputs(args, [], explicit_mode=explicit_mode, explicit_codes=explicit_codes, failures=failures)
        raise SystemExit("No candidate funds remain after filtering. Check codes or relax filters.")

    scored = add_preliminary_scores(filtered, args.risk)
    token_keywords = list(config["filters"].get("broad_index_keywords", [])) + OVERSEAS_INDEX_KEYWORDS
    per_index_preselect = int(config["defaults"].get("preselect_per_index", 3))
    if explicit_mode:
        selected = scored
    else:
        # Low risk needs a deeper pool: the return-led funnel would otherwise
        # hand final scoring only the hottest (riskiest) bond funds. best mode
        # needs room for five buckets.
        preselect_count = args.preselect
        if args.risk == "low":
            preselect_count = max(preselect_count, 60)
        if args.strategy == "best":
            preselect_count = max(preselect_count, 40)
        preselect_count = min(preselect_count, len(scored))
        if args.strategy == "best":
            selected = preselect_best_mode(scored, preselect_count, per_index_preselect, token_keywords)
        else:
            selected = diversify_preselect(scored, preselect_count, per_index_preselect, token_keywords)
    print(f"[2/4] Fetching NAV history for {len(selected)} candidates...", file=sys.stderr)

    evaluation_years = max(1, args.holding_years)
    results: list[CandidateResult] = []
    workers = max(1, min(args.workers, 6))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {
            executor.submit(
                evaluate_candidate,
                row,
                evaluation_years=evaluation_years,
                risk_free_rate=args.risk_free_rate,
                ttl_hours=args.cache_ttl_hours,
            ): normalize_code(row["基金代码"])
            for _, row in selected.iterrows()
        }
        for future in concurrent.futures.as_completed(future_map):
            code = future_map[future]
            try:
                result = future.result()
            except Exception as exc:
                failures.append((code, f"{type(exc).__name__}: {exc}"))
                continue
            if result.metrics.history_years + 1e-9 < args.min_history_years:
                failures.append((code, f"history {result.metrics.history_years:.2f}y < minimum {args.min_history_years:.2f}y"))
                continue
            if not explicit_mode and result.metrics.window_years + 0.1 < evaluation_years:
                failures.append(
                    (
                        code,
                        f"历史仅 {result.metrics.window_years:.2f} 年，短于 {evaluation_years} 年评估窗口，"
                        "为保证候选间窗口可比已跳过（缩短 --holding-years 可纳入）",
                    )
                )
                continue
            if not explicit_mode and result.metrics.window_years - 0.5 > evaluation_years:
                failures.append(
                    (
                        code,
                        f"近期净值发布稀疏，评估窗口 {result.metrics.window_years:.2f} 年长于 "
                        f"{evaluation_years} 年请求窗口，窗口不可比，已跳过",
                    )
                )
                continue
            results.append(result)

    if not results:
        raise SystemExit("All NAV requests failed or lacked sufficient history. See network/data source status.")

    # Stale-NAV guard: percentile ranking assumes every fund is measured at the
    # same date. Laggards are dropped in auto mode, kept-and-flagged in explicit.
    freshest = max(datetime.fromisoformat(r.metrics.as_of).date() for r in results)
    current: list[CandidateResult] = []
    for result in results:
        lag = (freshest - datetime.fromisoformat(result.metrics.as_of).date()).days
        result.nav_lag_days = lag
        if lag > MAX_NAV_LAG_DAYS and not explicit_mode:
            failures.append((result.code, f"净值更新滞后 {lag} 天（截止 {result.metrics.as_of}），与其他候选取数日不一致，已剔除"))
        else:
            current.append(result)
    results = current
    if not results:
        raise SystemExit("All candidates have stale NAV data. Check data sources or use --refresh.")

    print("[3/4] Enriching candidates (fees/size) and scoring risk-adjusted performance...", file=sys.stderr)
    # Enrichment precedes scoring: ongoing fees feed the score and the size
    # floor must apply before ranking, not after. Kept sequential — akshare's
    # THS fetcher runs JS via mini-racer, which is not thread-safe.
    for item in results:
        enrich_result(item, args.cache_ttl_hours)

    size_floor = float(config["defaults"].get("size_floor_yi", 0.5))
    if not explicit_mode and size_floor > 0:
        kept: list[CandidateResult] = []
        for result in results:
            if result.share_size_yi is not None and result.share_size_yi < size_floor:
                failures.append(
                    (result.code, f"份额规模 {result.share_size_yi:.2f} 亿份，低于 {size_floor:.1f} 亿份下限，清盘风险高，已剔除")
                )
            else:
                kept.append(result)
        results = kept
        if not results:
            raise SystemExit("All candidates fell below the fund-size floor. Relax size_floor_yi or check data.")

    for result in results:
        result.index_token = extract_index_token(result.name, token_keywords)
        result.reference_hold = reference_holding_years(result)

    # Real fee schedules (雪球): C shares always; in explicit mode also both
    # sides of any A/C pair so the report can compute a break-even period.
    suffix_by_base: dict[str, set[str]] = {}
    for result in results:
        suffix_by_base.setdefault(normalize_base_name(result.name), set()).add(share_suffix(result.name))
    pair_bases = {base for base, suffixes in suffix_by_base.items() if {"A", "C"} <= suffixes}
    for result in results:
        if share_suffix(result.name) == "C" or (explicit_mode and normalize_base_name(result.name) in pair_bases):
            result.fee_schedule = load_fee_schedule(result.code, args.cache_ttl_hours)

    # Index valuation context (legulegu PE percentile) for supported broad indices.
    symbols = {symbol for symbol in (valuation_symbol(result) for result in results) if symbol}
    valuations = {symbol: load_index_valuation(symbol, args.cache_ttl_hours) for symbol in symbols}
    for result in results:
        symbol = valuation_symbol(result)
        if symbol:
            result.valuation = valuations.get(symbol)

    size_flag = float(config["defaults"].get("size_flag_yi", 2.0))
    if args.strategy == "best" and not explicit_mode:
        # Cross-bucket percentiles would rank bonds against equity; score
        # within each bucket so scores are comparable inside a category.
        for bucket in {r.bucket for r in results}:
            group = [r for r in results if r.bucket == bucket]
            final_score(group, args.risk, evaluation_years=evaluation_years, size_flag_yi=size_flag, size_floor_yi=size_floor)
    else:
        final_score(results, args.risk, evaluation_years=evaluation_years, size_flag_yi=size_flag, size_floor_yi=size_floor)
    results.sort(key=lambda item: item.final_score, reverse=True)

    report = write_outputs(
        args, results, explicit_mode=explicit_mode, explicit_codes=explicit_codes, failures=failures
    )

    print("[4/4] Done.", file=sys.stderr)
    print(report)
    print(f"Markdown report: {args.output}", file=sys.stderr)
    print(f"JSON report: {args.json_output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
