# THROWAWAY PROTOTYPE — #407 LP 组合优化与不可成交规则原型

**本目录是一次性粗糙原型（#407 `wayfinder:prototype · HITL`），不进 main、不作为正式产品代码。**

- 分支：`prototype/407-lp-cost-mvp`（从 `origin/main` 切出，独立 worktree 构建，不开 PR、不合并）。
- 复用来源：#454 已验证模块（commit `d9d216a5e91dcac64840610935a28ad9f56017ef`）的 `panel.py`、`dsl_parser.py`、`engine.py`、`store.py` 与 `data/alpha191_errata_decision.json`（已把 `panel.py` 补暴露 `preclose`/`turnover_rate`，全部只读加载冻结输入快照并校验 SHA256）；`L_primary` 取自 #396 报告 commit `1660f6e` 附录 A（`data/l_primary_191.json`）。
- 模块职责：
  - `styles_proxy.py`：本地 4 风格代理载荷（`prototype_local_4style_eqz_v1`，非 9 风格 CNE5-avail）。
  - `signals.py`：确定性 30 个短窗无争议因子子集（`prototype_alpha_short30_v1`）+ 39 行业/4 风格 `lstsq` `zresid` 残差 + 逐日 `d=2` next-open-to-next-open 联合因子收益 + 严格 `T=250` 完备窗 `E(ε)`。
  - `lp_model.py`：买卖腿分离 LP（`λ_b=λ_s=λ_opt/2`）、行业 38 行相对带与风格 4 行中心带（`d_S`）、`b_leg/s_leg` 变量上下界不可成交编码、无解三子问题归因、事后手工改权重基线。
  - `engine_lp.py`：相位锚 `2012-01-04`、信号 t 收盘 → `t+1` 开盘成交；精确股数/现金账本（扣费从成交腿实扣，现金闭合误差 <1e-12）；`report_sim`/`tradable_sim` 与无解保持原仓 / 分层放宽臂。
  - `selfcheck_lp.py`：静态隔离 AST 扫描、`Fraction` 罚恒等式、bounds 行为、账本守恒自检。
  - `run_prototype.py` / `report_lp.py`：34 个情景实跑、原子发布工件、Run Manifest/SHA256 receipt、独立 Parquet 重算核验、自包含 HTML（内联 SVG，无外网依赖）。

## 复跑命令

```bash
uv venv <scratch>/venv-407 --python 3.11
uv pip install --python <scratch>/venv-407/bin/python numpy==1.26.4 polars==1.35.2 pyarrow==17.0.0 scipy==1.14.1

cd <本 worktree 根目录>
PYTHONDONTWRITEBYTECODE=1 <scratch>/venv-407/bin/python -m prototypes.factor_lp_mvp.selfcheck_lp

PYTHONDONTWRITEBYTECODE=1 <scratch>/venv-407/bin/python -m prototypes.factor_lp_mvp.run_prototype \
  --input-snapshot /Users/noasasme/.pi-desktop/scratch/008eecbc-bc03-4fe1-bdff-0580a241b286/factor-454-store/inputs/e0603fb22a094b99 \
  --store-dir <仓库外的 store 根目录>
```

边界承诺：0 外部证券请求、0 PG 连接与写入（不装/不 import `psycopg2`）、绝不触碰 `>=2022-01-04` Holdout、不写 `conclusions`/`collection_log`。代理基准权重 `b`、4 风格代理载荷、30 因子简化信号均非正式终稿口径（报告头部大字披露）。
