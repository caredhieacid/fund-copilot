<div align="center">

# 🏦 fund-copilot

**让 AI Agent 用公开数据和确定性算法，替你从两万只公募基金里筛出值得看的那几只。**

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/tests-offline%20%2B%20weekly%20smoke-brightgreen.svg)](.github/workflows/)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-orange.svg)](#-贡献)
<!-- 建仓后替换为真实 CI 徽章：https://github.com/caredhieacid/fund-copilot/actions/workflows/test.yml/badge.svg -->

Codex / Claude Code 双端 Agent Skill · 分红复权 · 类别内相对评分 · 历史持有体验 · 不登录 · 不下单 · 不预测

**Agent 负责筛，支付宝负责买，你负责最后确认。**

</div>

---

## ✨ 它做什么

- 🏆 **五大类别各出最优**（默认 `best` 模式）：A股宽基、策略/主题指数、QDII（海外）、债券、主动权益分组推荐，评分只在同类别内可比——不会拿债基和纳指硬比。
- 📐 **分红复权口径**：收益/回撤/波动全部基于复权净值（东财日增长率优先，经真实分红基金实证校验）。用累计净值直接算会怎样？某老债基的真实总收益 275%，旧口径只算出 165%。
- ⏳ **"能拿多久"用数据回答**：任意时点买入持有 1/3/5 年的历史正收益窗口占比、最差窗口、最长回本时长、每月定投视角，合成一个**参考持有期**；牛市里成立的新基金不给虚假的持有建议。
- 🔗 **相关性提示**：五只推荐如果本质是同一个 AI beta，报告会直接点破"同涨同跌，分散有限"。
- 💸 **真实费率**：管理费+托管费入评分（同指数基金的真正差异项）；A/C 份额用真实费率阶梯算盈亏平衡（"持有约 2 年以上 A 类更省"），C 类销售服务费给真实数字。
- 🌡️ **指数估值参考**：7 大宽基指数的滚动市盈率历史分位（偏低/适中/偏高，标注口径与窗口）。
- 🧹 **去同质化与门槛**：同一指数最多保留 1 只；份额规模逼近清盘线的直接剔除；锁定期/二级债/转债在低风险场景硬性排除（不依赖配置文件新旧）。
- 🛡️ **诚实到底**：数据缺失记入"失败与剔除记录"而不是编造；净值滞后的候选不参与排名；你显式给出的基金代码**永不静默消失**。
- 📷 **截图导入自选池**：把支付宝自选页截图丢给 agent，自动提取代码维护你的候选池（只取代码和名称，个人持仓文件永不入 git）。

## 🚫 它刻意不做什么

不登录支付宝、不读取账户、不自动交易；不做回测引擎、不做收益预测、不用 ML 猜涨跌；不加动量因子（A 股基金短期反转，方向是错的）；评分权重是声明的先验，**不对历史做参数拟合**；不承诺任何收益。

> *English TL;DR: a local, deterministic agent skill that screens Chinese mutual funds from public data (AKShare) for manual purchase through Alipay — dividend-adjusted metrics, within-category percentile ranking, holding-period & DCA analytics, real fee schedules, honest failure reporting. It never logs in, never trades, never predicts. Docs in Chinese; code and comments in English.*

## 🚀 快速开始

```bash
git clone https://github.com/caredhieacid/fund-copilot.git
cd fund-copilot
./install.sh
```

安装会同时注册到 **Codex**（`~/.agents/skills`）和 **Claude Code**（`~/.claude/skills` 符号链接），共用同一份虚拟环境、缓存和配置；重装/升级不会覆盖你的 `config.yaml` 和自选池。

然后在 Codex 里（`/skills` 未出现请重启）：

```text
$fund-copilot 推荐目前值得看的基金，各类别都给，直接说结论。
```

或在 Claude Code 里：

```text
/fund-copilot 推荐目前值得看的基金，各类别都给，直接说结论。
```

更多问法：

```text
选3只适合长期定投的宽基指数基金，中等风险，准备持有5年
选3只稳健债基，低风险，持有2年以上
比较 000051、110020、007339，告诉我首选，顺便算下A/C哪个划算
这是我支付宝自选的截图，加进 watchlist.csv 然后只从里面选
```

## 🔍 它怎么选

```text
全市场公募排行（东财，2万+只）
   │  关键词过滤：锁定期/养老/FOF/二级债……（核心排除硬编码，不怕配置过期）
   │  分类：A股宽基 / 策略主题 / QDII / 债券 / 主动（偏债混合按含权益处理）
   ▼
预选池（按类别配额 + 每指数上限，防单一热门指数刷屏）
   │  拉取单位净值+累计净值 → 重建分红复权收益序列（串行抓取，缓存 8h）
   │  剔除：历史不足评估窗口 / 净值滞后 / 规模逼近清盘线
   ▼
同花顺费率与规模 + 雪球费率阶梯 + 乐咕指数估值
   ▼
类别内百分位评分（年化/夏普/回撤/波动/正收益月份/持续费率——权重为声明先验）
   ▼
报告：各类别首选 + 历史持有体验 + 参考持有期 + 相关性提示 + 风险标记 + 失败记录
```

## 📊 报告长什么样

```markdown
## 直接结论
- **A股宽基指数首选：×××ETF联接A（0×××××）**，类别内评分 66.9/100；参考持有 ≥3 年。
- **债券首选：×××债券A（0×××××）**，类别内评分 86.1/100；参考持有 ≥4 年。
  ...

### ×××债券A（0×××××）
- 历史持有体验（样本 13.4 年）：任意时点买入并持有1年，正收益窗口占比 84%、3年 98%、
  5年 100%；最差3年窗口 -8.3%；历史最长回本约 38 个月。
- 定投历史窗口（每月定投，正收益占比）：1年 78%（中位总收益 +2.1%）、3年 95%（+9.8%）。
- 参考持有期：4 年以上（依据：基金类别下限与历史最长回本时长；历史不代表未来）。
- 风险提示：……

### ×××沪深300指数A（0×××××）
- 指数估值参考：滚动市盈率 13.7，处于近10年 42% 分位（适中）——数据参考，非投资建议。
- 相关性提示（报告级）：与另一只推荐近3年周收益相关性 0.98，历史走势高度同步……
```

同时输出结构化 JSON（严格无 NaN），方便二次处理。

## ⚙️ 参数

| 参数 | 说明 |
|---|---|
| `--strategy best\|core-index\|bond\|active\|balanced\|all` | 默认 `best`：跨类别含 QDII 分组推荐，评分只在同类别内可比 |
| `--risk low\|medium\|high` | `low` 只保留债基，需配 `--strategy bond/balanced/all` |
| `--holding-years N` | 评估窗口；自动模式只保留历史覆盖完整窗口的基金 |
| `--codes 000051,110020` | 显式比较模式：给定代码永不静默过滤，未能评估的列入失败记录 |
| `--watchlist path.csv` | 只从你的支付宝候选池里选（带表头或纯代码列表均可） |
| `--top N` / `--max-per-index N` | 输出数量 / 每指数上限（0 关闭）。`best` 模式下版面固定为每类别 3 只（QDII 4 只），`--top` 不生效，`--max-per-index` 在类别内生效 |
| `--refresh` | 强制刷新缓存 |
| `--allow-qdii` / `--allow-lockup` / `--strict-open-purchase` | 边界开关 |

手动运行：

```bash
.venv/bin/python scripts/fund_picker.py --strategy best --risk medium --holding-years 3 --top 5
```

报告默认写入 `/tmp/alipay_fund_report.md` 和 `.json`。

## 🧭 评分口径

- 评分是**同一次运行内、同类别内的相对百分位**：不同报告之间、不同类别之间的分数不可比。
- 各风险档位的因子权重是**声明的先验**（见 `final_score` 内注释），不是也不会用历史数据拟合的参数——30 只基金 + 重叠收益窗口上做优化必然过拟合，**权重调优类 PR 不予接受**。`scripts/rank_persistence.py` 提供事后的秩相关描述性检查，仅作健康监测，永不作为调参目标。
- 已知数据偏差如实披露、不做修正：东财排行只含存续基金（幸存者偏差，影响绝对水平不影响组内相对排名）；QDII 净值存在 T+2 滞后（净值滞后守卫会剔除取数日不一致的候选）。

## 📡 数据来源与使用政策

- 数据来自东方财富/天天基金、同花顺、雪球、乐咕乐股等公开页面，经 [AKShare](https://github.com/akfamily/akshare) 聚合获取；数据版权归原网站所有。
- 本仓库**不包含、不分发任何抓取数据**：`cache/` 永不入库，个人自选池 `watchlist.csv` 与 `config.yaml` 已被 .gitignore 排除。
- 本地缓存 TTL（默认 8 小时；申购状态 4 小时、费率 72 小时）用于降低对数据源的请求频率；请勿改造为高频抓取或商业数据转售。
- 接口失效时程序如实报告失败，不降级编造。每周一次的 [network-smoke CI](.github/workflows/smoke.yml) 监测数据源接口漂移。

## ❓ FAQ

**Q：怎么保证推荐的基金支付宝里一定能买？**
公开数据读不到你个人账户的上架范围。最准的做法是维护自选池：把支付宝里确认过的代码填进 `watchlist.csv`（或直接丢自选页截图给 agent），之后只在池内滚动比较。自动模式的结果必须在支付宝按**基金代码**核验。

**Q：为什么报告里的申购费和支付宝不一样？**
报告展示的是东财第三方优惠价，支付宝常见 1 折但以其页面为准。长期持有成本看"持续费/年"（管理费+托管费），A/C 抉择看报告的盈亏平衡估算。

**Q：为什么没有动量/热门榜因子？**
A 股基金收益短期呈反转而非动量，追近期热榜方向是错的。报告反而会给"近一年涨幅很高，存在追高风险"标记。

**Q：主动基金的排名可信吗？**
仅作初筛。基金经理更换、风格漂移未做任职期切分校正，报告会随附提示。

## 🗺️ 路线图

见 [CHANGELOG.md](CHANGELOG.md) 的 Unreleased 部分。

## 🤝 贡献

欢迎 PR，特别是：数据源接口适配、新的诚实性检查、文档与测试。请注意：

- 离线单元测试必须全绿（`python -m unittest discover -s tests`）；单测**永不联网**，网络冒烟测试走 `FUND_PICKER_NETWORK_TESTS=1` 开关。
- 不接受：评分权重历史调优、动量因子、收益预测、回测引擎、绕过风险标记/免责输出的改动。
- 新增指标必须通过 `json_safe`（严格 JSON，无 NaN）并在 SKILL.md/README 同步行为契约。

## 🙏 致谢

- [AKShare](https://github.com/akfamily/akshare) —— 公开财经数据接口聚合
- 东方财富/天天基金、同花顺、雪球、乐咕乐股 —— 公开数据来源（与本项目无关联或背书）

## ⚠️ 免责声明

本项目为免费开源软件工具，输出是对公开历史数据的确定性计算结果，仅供学习研究参考，**不构成投资建议、收益承诺或买卖邀约**；作者与贡献者不是证券投资咨询机构，不对任何投资决策及其后果负责。基金有风险，历史业绩不代表未来表现；请以基金合同、招募说明书和销售平台（支付宝）页面信息为准，必要时咨询持牌投资顾问。本项目与支付宝/蚂蚁集团、东方财富/天天基金、同花顺、雪球等均无关联或背书关系；数据版权归原网站所有，请勿用于商业数据转售或高频抓取。
