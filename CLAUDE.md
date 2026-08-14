# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A local Codex Skill (see `SKILL.md` for the skill contract) that screens Chinese public mutual funds for manual purchase through Alipay. It fetches public data via AKShare (Eastmoney/天天基金, 同花顺), computes risk-adjusted metrics deterministically in Python, and writes a ranked report. Hard boundaries baked into the design: it never logs into Alipay, never places orders, and never fabricates numbers — data-source failures are reported as failures, not guessed around.

## Commands

```bash
# One-time setup: creates .venv, installs deps, runs tests, copies config.example.yaml → config.yaml
./setup.sh

# Run all tests (offline; network smoke tests auto-skip)
.venv/bin/python -m unittest discover -s tests -v

# Network smoke tests (interface-drift early warning; also on weekly CI cron)
FUND_PICKER_NETWORK_TESTS=1 .venv/bin/python -m unittest tests.test_network_smoke -v

# Run a single test
.venv/bin/python -m unittest tests.test_metrics.MetricsTest.test_drawdown_is_detected

# Run the screener (writes /tmp/alipay_fund_report.md and .json)
.venv/bin/python scripts/fund_picker.py --strategy core-index --risk medium --holding-years 5 --top 5

# Compare specific fund codes (skips universe filtering)
.venv/bin/python scripts/fund_picker.py --codes "000051,110020,161017" --top 3

# Force-refresh cached AKShare data
.venv/bin/python scripts/fund_picker.py --refresh ...
```

`install.sh` copies the skill to `~/.agents/skills/fund-copilot` (preserving the user's `config.yaml` and watchlist CSV across reinstalls), runs `setup.sh` there, and symlinks the install into `~/.claude/skills/` so Claude Code discovers it too — only relevant for skill installation, not development.

Note: `fund_picker.py` requires network access to AKShare data sources at runtime; `metrics.py` and its tests are pure and run offline.

**Thread-safety constraint**: akshare evaluates Eastmoney's pingzhongdata JS via mini-racer (V8), whose allocator is NOT thread-safe — concurrent first-time fetches crash the process with a native FATAL (observed, not theoretical). All cache-miss loads are serialized through `_AKSHARE_LOCK` in `cached_frame`, and 同花顺 enrichment runs sequentially. Never re-parallelize raw akshare calls.

## Architecture

Two modules under `scripts/`, deliberately split so the math is testable without network:

- **`metrics.py`** — pure NAV-series math, no I/O. `build_adjusted_nav(unit_frame, cum_frame)` reconstructs a dividend-adjusted total-return index (priority: Eastmoney 日增长率, which is dividend-adjusted — verified empirically — then Δ累计净值/prev 单位净值, then unit pct_change) and returns `(frame, stats)` with per-tier row counts so callers can flag partially-unadjusted series. `compute_metrics(nav_frame)` takes a `date`/`nav` DataFrame and returns a frozen `FundMetrics` dataclass (annualized return, max/current drawdown, volatility, Sharpe, Sortino, Calmar, positive-month ratio, evaluation-window start/length, etc.). Requires ≥60 valid NAV rows or raises. `holding_period_stats(nav_frame)` computes rolling 1/2/3/5-year win rates, median annualized, worst outcomes, and drawdown-recovery durations over full history; `suggest_holding_years` converts them into a "hold ≥N years" hint only when history exceeds the window by 3+ years (young bull-market-only funds get None, not a false promise). `dca_period_stats` mirrors this for monthly dollar-cost averaging (total-return convention, matching Alipay's 定投收益 display); `calendar_year_returns` yields per-year returns with the current year marked YTD.

- **`fund_picker.py`** — CLI pipeline, executed in stages:
  1. `validate_strategy_risk`: rejects structurally-empty combos (`--risk low` with `core-index`/`active`) up front.
  2. `load_universe`: fetch and merge three AKShare tables (rankings, fund names/types, daily purchase status). Columns are Chinese (`基金代码`, `基金简称`, `申购状态`, ...) and column presence is not guaranteed — code discovers columns by substring match and degrades gracefully.
  3. `filter_universe`: classify each fund into a bucket (`qdii`/`core-index`/`thematic-index`/`bond`/`active`/`other`) via keyword matching on name+type (QDII checked first; bond requires bond-like risk — 债券型/纯债/货币 — while 偏债混合/固收+ goes to `active`; 红利/低波/港股 strategy indices are thematic, not core), apply strategy/risk filters, exclude-keyword filters, and dedupe A/C share classes. **Explicit mode contract** (`--codes`/`--watchlist`): user-given codes are never silently filtered — QDII/lockup/暂停申购/A-C pairs all survive and get risk flags instead; codes absent from the rankings universe are recorded in `failures`.
  4. `add_preliminary_scores` + `diversify_preselect`: percentile-rank cheap ranking-table returns, then cap funds per tracked index (`preselect_per_index`) so one hot index can't flood the pool; preselect ~30 (60 for `low` risk; ≥40 in `best` mode via `preselect_best_mode` per-bucket quotas) before expensive NAV fetches.
  5. `evaluate_candidate` (thread pool): fetch 单位净值+累计净值 per fund (`navu_*`/`nav_*` caches), build adjusted NAV, call `compute_metrics`. Auto mode drops funds whose history doesn't cover the evaluation window (window comparability) into `failures`.
  6. `enrich_result` (before scoring): 同花顺 basic info → parsed `ongoing_fee` (管理费+托管费) and `share_size_yi`; auto mode drops funds below `size_floor_yi` (清盘 risk). Then targeted extras: 雪球 fee schedules (`feexq_*`, 72h floor) for C shares and explicit-mode A/C pairs (→ `ac_break_even_years` section in the report), and legulegu index-PE valuation (`pe_*`, 24h floor) for the indices in `VALUATION_SYMBOLS` (percentile over trailing 10y, min 5y, else silently absent).
  7. `final_score`: cross-sectional percentile scoring with risk-profile weights. Factors: annualized return, sharpe, max/current drawdown, volatility, positive-month ratio, ongoing fee (NaN→neutral). Sortino and the preliminary overlay were deliberately removed (collinear double-counting); displayed front-load fee is display-only. Then `build_risk_flags` per fund (needs `evaluation_years`, `size_flag_yi`, `size_floor_yi`). **best mode** (the default strategy) scores within each bucket separately — cross-bucket percentiles would rank bonds against equity — and forces `allow_qdii=True`.
  8. `render_report` + `select_top`: final ranking capped at `--max-per-index` per index token (auto mode only; token list = broad keywords + `OVERSEAS_INDEX_KEYWORDS`), Markdown to `--output`, JSON (via `json_safe`, NaN→null) to `--json-output`. best mode renders per-bucket sections (QDII up to 4, others 3) with per-category leaders and holding-period guidance instead of a single global ranking. Defaults: `/tmp/alipay_fund_report.{md,json}`.

**Scoring is relative, not absolute**: `percentile_score` ranks candidates against each other within the run, so scores are only comparable within one report.

**Caching**: all AKShare responses are pickled to `cache/*.pkl` with a TTL (`cache_ttl_hours`, default 8h; the daily purchase-status table is capped at 4h, 同花顺 basic-info floored at 24h; the NAV caches `nav_*`/`navu_*` use the TTL as-is). `--refresh` deletes the cache first.

**Config**: `DEFAULT_CONFIG` in `fund_picker.py` is deep-merged with `config.yaml` (falls back to `config.example.yaml`). The defaults and keyword lists are intentionally duplicated between `DEFAULT_CONFIG` and `config.example.yaml` — keep them in sync when changing either. Two guards against stale user configs: `load_config` unions the three filter keyword lists with the built-in defaults (user lists can add but not remove keywords), and core exclusions (lockup names, 二级债/转债 types) are additionally hardcoded as `LOCKUP_NAME_PATTERN`/`UNSAFE_BOND_*_PATTERN` in `fund_picker.py` — keep both mechanisms.

## Conventions and constraints

- `SKILL.md` frontmatter + body is the agent-facing contract (default parameters, mandatory report contents, risk boundaries). Behavior changes in `fund_picker.py` that affect defaults, output fields, or boundaries must be reflected there and in `README.md`.
- Fund codes are always normalized to 6-digit zero-padded strings via `normalize_code`; never compare raw code values.
- Data-source columns and values are Chinese strings; percent/fee fields arrive as strings like `"1.50%"` or `"--"` and go through `numeric_series`/`parse_fee`; 份额规模 strings go through `parse_share_size_yi`.
- All return/risk metrics are dividend-adjusted (复权). Never compute returns directly off 累计净值 ratios — that damps metrics by the fund-specific 单位净值/累计净值 factor and scrambles cross-fund rankings.
- Missing data policy: skip and record in `failures`, never impute. `json_safe` guarantees strict JSON (no NaN/Inf).
- Explicit-mode contract: user-supplied codes must never disappear silently — either evaluated (with flags) or listed in `failures` with a reason.
