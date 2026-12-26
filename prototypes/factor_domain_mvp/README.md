# THROWAWAY PROTOTYPE (#454) — 独立因子域最小可运行切片

> **一次性原型，不是正式产品代码，不合 main、不开 PR。** 用于回答一个问题：#406 拍板的「外部冻结输入快照 → 因子域自管不可变 Parquet 因子值库 → 残差化与因子研究 → 可读 HTML 报告与历史信号工件」闭环能否在本机真实数据上零上游、零 PG 写、零 Holdout 触碰地跑通并给出可解读的第一批数字。

## 目录与边界
- `export_input_snapshot.py`：**数据获取侧模拟**（唯一连 PG 的脚本，`default_transaction_read_only=on`），只导出 `2012-01-04`–`2017-04-28`（`dev_repro` 内），写 Parquet + SHA256 manifest 到 `--store-dir/inputs/`。
- `engine.py` / `dsl_parser.py` / `panel.py` / `store.py` / `research.py` / `report_html.py` / `cli.py`：**因子域原型核心**（不 import `psycopg2`、`qstock_cli`、`qstock_mcp`，不发上游请求）。
- `data/alpha191_errata_decision.json`：#402 冻结决议 JSON（commit `1e8eb25` 原样复制）。

## 一键复跑（独立 scratch venv，不污染仓库 `.venv`）
```bash
# 0) 隔离 venv（Python 3.11）
uv venv /tmp/venv-factor-454 --python 3.11
uv pip install --python /tmp/venv-factor-454/bin/python numpy==1.26.4 polars==1.35.2 pyarrow==17.0.0 psycopg2-binary

# 1) 只读导出输入快照（窗口硬编码 20120104–20170428）
/tmp/venv-factor-454/bin/python -m prototypes.factor_domain_mvp.export_input_snapshot --store-dir /tmp/factor-store-454

# 2) 自检与因子物化（VWAP 36 个 + Alpha30 显式排除，计算 154 个）
/tmp/venv-factor-454/bin/python -m prototypes.factor_domain_mvp.selfcheck
/tmp/venv-factor-454/bin/python -m prototypes.factor_domain_mvp.cli materialize \
  --input-snapshot /tmp/factor-store-454/inputs/<input_snapshot_id> --store-dir /tmp/factor-store-454

# 3) 研究并生成单文件自包含 HTML 报告（加 --run-ap --ap-python <隔离AP解释器> 可跑 AP 辅助桥）
/tmp/venv-factor-454/bin/python -m prototypes.factor_domain_mvp.cli research \
  --input-snapshot /tmp/factor-store-454/inputs/<input_snapshot_id> \
  --snapshot <snapshot_id> --store-dir /tmp/factor-store-454

# 4) 历史已收盘回放信号与 inspect
/tmp/venv-factor-454/bin/python -m prototypes.factor_domain_mvp.cli apply --mode signal --report-run <research_run_id> --store-dir /tmp/factor-store-454
/tmp/venv-factor-454/bin/python -m prototypes.factor_domain_mvp.cli inspect --store-dir /tmp/factor-store-454
```

## 原型与正式 Spec 契约差异（阅读数字前必看）
| 项 | 本原型 | 正式拍板契约（#400/#401/#402/#405/#406） |
|---|---|---|
| 输入窗口 | `stock_daily_qfq` 2012-01-04–2017-04-28（本地起点即 2012） | 含 2010-12-22 起窗前 raw staging 与 `m_t` 精确口径 |
| VWAP / Alpha30 | 36 个 VWAP 因子与 Alpha30 显式排除（缺失不填 0） | B 补采 `m_t` 与 FF3 staging 就绪后全集 191 `report191` |
| Universe | 6 位沪深 A（0/6 前缀）、非 ST、非停牌、非 pending/空锚 | 同原则 + 完整退市股补采池与正式 Universe 版本治理 |
| 风险残差 | 39 行业 + 本地 4 风格（Beta/Momentum/Volatility/Liquidity），等权均值 z-score，标 `prototype_local_4style_v1` | 39 行业 + 9 大风格 `cne5_avail_report14_v1`（含市值加权均值与 Tushare PIT 财报） |
| 联合 IC | 样本内筛选 Top-20（`in_sample_selection=true`），lookback 为 5 日抽样网格上的 48 槽 | 非样本内筛选 `report191` / 候选集，逐日因果 T=250 严格窗口 |
| 应用层 | 只出历史信号日 Top-N 打分与候选名单（无 LP） | LP 组合优化 + `strategy_params_v1` + `report_sim`/`tradable_sim`（归 #407/#408） |
| PG / conclusions / collection_log | 全部零写入 | 首版全部零写入 |
