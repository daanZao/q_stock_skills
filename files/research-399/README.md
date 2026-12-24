# #399 可复现探针脚本（research-399）

本目录只放脚本源码与锁版本清单，不含虚拟环境、数据文件或 Arrow/Parquet 临时文件。主报告见 `docs/research/2026-12-24-alphapurify-fit-probe.md`。

## 绝对纪律（必须遵守）

1. AlphaPurify 源码目录**只读**：用 `PYTHONPATH` 指向 checkout（默认 `/Users/noasasme/Documents/workspace/github/AlphaPurify`，分支 `qclocal`，HEAD `ca5aa85553f343f66b864b5ea0387ecaeff2b6c5`），**不要 `pip install -e`，不要在该目录下运行 python**。
2. 每个脚本首行已设 `sys.dont_write_bytecode = True`，命令仍须显式带 `PYTHONDONTWRITEBYTECODE=1` 双保险。
3. **必须在独立工作目录（如 scratch 下的空目录）中运行**，并设置 `PROBE_OUT` 指向 scratch 输出目录，避免临时文件落入任何仓库。
4. 探针全部使用**人造合成数据**（零证券上游请求、零 PG 读写），不调仓库 pytest，不改任何仓库 `pyproject.toml`/lock 文件。
5. 所有涉及 `FactorAnalyzer` 的脚本均带 `if __name__ == "__main__":` 保护（joblib `loky` 子进程需要重新导入模块），常规测试 `max_workers=1`；`probe_4` 额外对比 `max_workers=4` 冷启动成本。

## 环境准备（二选一，均已在 2026-12-24 实测通过全部 4 个脚本）

### 选项 A（推荐锁定组合：`polars==1.35.2`，`ics_dict` 原生无残留 null 行）

```bash
uv venv /path/to/scratch/ap-venv --python 3.11
uv pip install --python /path/to/scratch/ap-venv/bin/python -r requirements-lock-pl1.35.txt
```

也可只安装以下核心锁定版本（其余为传递依赖）：

```bash
uv pip install --python /path/to/scratch/ap-venv/bin/python \
  "pandas==2.2.3" "polars==1.35.2" "numpy==1.26.4" "scipy==1.14.1" "pyarrow==17.0.0" \
  "plotly==5.24.1" "scikit-learn==1.5.2" "joblib==1.4.2" "duckdb==1.1.3" "tqdm==4.67.1" "python-dateutil==2.9.0.post0"
```

### 选项 B（最新未锁依赖组合：`polars==2.2.0`, `pandas==3.1.2`, `numpy==2.4.6` 等）

按 `pyproject.toml` 不锁版本安装即可复现。注意 **Polars < 1.28（实测 1.25.2、1.27.1）会在 `FactorAnalyzer` 的 `is_in(...implode())` 直接崩溃**；而 Polars 2.2.0 的 `ics_dict` 会在首尾保留 `IC=None` 的日期行（数值本身与 1.35.2 完全一致）。**切勿使用未锁版本依赖上线。**

## 运行命令

```bash
mkdir -p /path/to/scratch/run-399 /path/to/scratch/out-399
cd /path/to/scratch/run-399
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH=/Users/noasasme/Documents/workspace/github/AlphaPurify
export AP_SRC=/Users/noasasme/Documents/workspace/github/AlphaPurify
export PROBE_OUT=/path/to/scratch/out-399
V=/path/to/scratch/ap-venv/bin/python

"$V" /path/to/files/research-399/probe_1_neutralize.py
"$V" /path/to/files/research-399/probe_2_t2_open_handcheck.py
"$V" /path/to/files/research-399/probe_3_syn_price.py
"$V" /path/to/files/research-399/probe_4_bugs_perf_ipc.py
"$V" /path/to/files/research-399/verify_minimal_fork_patches.py
```

每个脚本内置关键数值断言（如 `probe_2` 纯 Python 手算与 `returns_dict` 全部收益/费用/净值列 `max_abs_diff < 1e-12`、调仓日与换手非零日完全一致、IC 与手算 Spearman/Pearson 误差 `< 1e-12`），断言失败会以非零退出码退出。`probe_1`、`probe_3` 末尾打印 `[probe_X] ALL ASSERTIONS PASSED`；`probe_4` 是 bug 复现与基准测量脚本，输出所复现的异常字符串与计时/IPC 清理断言字段。

## 文件说明

- `probe_1_neutralize.py`：`multiOLS` 手算对拍、`X_cols` 与 `drop_first` 哑变量、`scale_X` 影响、NaN/None 丢行 vs 保留（行业 `None` 保留进参考组）、Polars 真 `NaN` + `scale_X=True` 全表清空触发 `pd.concat` 崩溃、返回行序（`pd` 输入 vs `pl` 输入）、共线/小截面/数值哑变量冲突，以及 `row_id` left-join 安全包装范式。
- `probe_2_t2_open_handcheck.py`：含可直接独立运行的 **15 行纯 Python 紧凑手算** `hand_sleeve_compact` 与完整含费用/换手模拟器 `hand_backtest`；逐行对拍 `returns_dict`、`ics_dict`、`ic_stats_panel`；`fac_shift ∈ {None,0,1,2}` 时间映射、相位平移、`all_dates` 缺口相位扰动、`fill_null(0.0)` 稀释精确 bp、调仓日缺行/缺因子分箱扭曲、Polars `NaN` 因子静默进最高分组。
- `probe_3_syn_price.py`：`syn_price`（P1/P2 两种基点约定 × `fac_shift ∈ {0,1}`）IC 精确对应关系、复利 vs 简单收益差、α=−100% 归零永久丢股、α<−100% 负净值导致多头组合出现负权重、缩放 α 的正负效应、纯 α 分层 vs 真实总收益分层差异与权重漂移隔离、numpy 直写报告因子收益复杂度、100% 胜率触发 `PL` 崩溃。
- `probe_4_bugs_perf_ipc.py`：`DataBase.save` `setup_logger` NameError 与 monkeypatch 后文件名/内容标的错配（`unique()` 与 `partition_by` `zip`）及 `append=False` 语义、`ResearchConfig` `[0]` 解包、100% 胜率 `PL` TypeError 与负净值 `Ann.Return=NaN`、四个子 sheet 与 `full_sheet` 返回值/`fig.show` 次数、`trace` 第二存活日负索引越界与 `calc_stats_for_trace` 双 `g` 权重和为 2 的现象、100 股×500 日 `run()` 耗时与 Arrow IPC 临时文件落点/正常及异常清理。
- `verify_minimal_fork_patches.py`：**不改原仓库**地验证报告 §7 的最小 fork 补丁白名单（F1～F4）：把 `$AP_SRC/alphapurify` 复制到临时目录、只改临时副本、导入副本后跑纯 Python 手算回归（确认收益/净值差仍为 `0.0`）、float/str 配置、三组全胜率 `PL` 场景、NaN 因子过滤与 `("W",)` 标签断言，最后自动 `rmtree` 清理临时副本（已在两套 venv 实测全部通过）。
- `requirements-lock-pl1.35.txt`：选项 A 实测环境的 `uv pip freeze` 完整输出。
