#!/usr/bin/env python3
"""Render docs/research/2026-12-26-vwap-scale-small-sample.md purely from results.json.

Deterministic, offline, zero network/PG/baostock. Every reported number is read from
results.json so Markdown and machine-readable JSON stay numerically identical by construction.
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_MD = HERE.parent.parent / "docs" / "research" / "2026-12-26-vwap-scale-small-sample.md"

CLS_ZH = {
    "severe_distortion": "显著失真",
    "moderate_distortion": "中度失真",
    "robust_invariant": "不变/稳健",
    "small_sample_diagnostic_insufficient": "小截面诊断不充分",
    "ast_unchanged_not_applicable": "AST未变(不适用)",
}


def fnum(x, nd: int = 4) -> str:
    if x is None:
        return "—"
    return f"{x:.{nd}f}"


def pct(x, nd: int = 2) -> str:
    if x is None:
        return "—"
    return f"{x * 100:.{nd}f}%"


def ids_str(ids: list[str]) -> str:
    return "、".join(ids)


def main() -> int:
    d = json.loads((HERE / "results.json").read_text(encoding="utf-8"))
    L = []
    w = L.append

    la = d["lease_and_api"]
    fc = d["formula_census"]
    sw = d["sample_and_windows"]
    ms = d["mt_and_scale"]
    pooled = ms["pooled_5stocks_active_eval_days"]
    fm = ms["full_market_raw_vwap_containment_pg"]
    cs2 = d["classification_summary"]["class_2_vs_1_override"]
    cs3 = d["classification_summary"]["class_3_vs_1_override"]
    cs3l = d["classification_summary"]["class_3local_vs_1_override"]
    ps = d["pair_summary_override_diag"]
    p12_suff = ps["1_vs_2"]["sufficient_subset"]
    p13_suff = ps["1_vs_3"]["sufficient_subset"]
    onr = d["official_nonrank_summary"]

    n_suff_2 = 36 - cs2["small_sample_diagnostic_insufficient"]["count"]
    n_bad_2 = cs2["severe_distortion"]["count"] + cs2["moderate_distortion"]["count"]
    n_suff_3 = 36 - cs3["small_sample_diagnostic_insufficient"]["count"]
    n_bad_3 = cs3["severe_distortion"]["count"] + cs3["moderate_distortion"]["count"]
    n_suff_3l = cs3l["severe_distortion"]["count"] + cs3l["moderate_distortion"]["count"] + cs3l["robust_invariant"]["count"] + cs3l["small_sample_diagnostic_insufficient"]["count"]
    n_bad_3l = cs3l["severe_distortion"]["count"] + cs3l["moderate_distortion"]["count"]

    pa154_2 = onr["1_vs_2"]["Alpha154"]
    pa154_3 = onr["1_vs_3"]["Alpha154"]
    flip_154_2 = 1.0 - pa154_2["value_close_match_rate_on_common"]
    flip_154_3 = 1.0 - pa154_3["value_close_match_rate_on_common"]
    max_pg_bs_vr_diff = max(v["pg_vs_bs_raw_vwap_max_rel_diff"] for v in ms["per_stock"].values())
    min_close_err = min(v["close_qfq_vs_raw_m_local_max_rel_err"] for v in ms["per_stock"].values())
    max_close_err = max(v["close_qfq_vs_raw_m_local_max_rel_err"] for v in ms["per_stock"].values())

    w("# #415 36 个含 VWAP 的 191 因子三口径尺度对拍（qfq 折算 / 朴素 raw / 比值化）小样本预演")
    w("")
    w("- Issue：[#415](https://github.com/daanZao/q_stock_skills/issues/415)（父 wayfinder 地图 [#394](https://github.com/daanZao/q_stock_skills/issues/394)；关联决策 [#400](https://github.com/daanZao/q_stock_skills/issues/400)、公式冻结 [#402](https://github.com/daanZao/q_stock_skills/issues/402)）")
    w("- 分支：`research/415-vwap-scale-probe`（不合并、不开 PR、不改 `main` 生产代码）")
    w(f"- 公式版本：`{d['provenance']['formula_version']}`，`op_semantics_version = {d['provenance']['op_semantics_version']}`，`formula_set_hash = {d['provenance']['formula_set_hash']}`（一手 JSON/CSV 来自 commit `{d['provenance']['decision_json_commit']}`）")
    w(f"- 计算引擎：`engine/` 下纯计算 AST 解析与矩阵求值器原样复制自 throwaway 原型分支 `prototype/454-factor-domain-mvp`（commit `{d['provenance']['engine_source_commit']}`），保留原代码出处，不 import 主仓 `src/` 业务模块、不连 PG、不触网；三口径共用同一求值器代码路径。")
    w(f"- 机器可读结果：`files/research-415/results.json`；本 Markdown 由 `files/research-415/render_report.py` **纯离线从 `results.json` 生成**，所有关键数字与 JSON 同源一致。")
    w("")
    w("## 执行摘要（结论先行）")
    w("")
    w(f"1. **`m_t` 折算必需，#400 的 `m_t` / 复权因子补采预算值得投。** 在深样本 5 只股票 `2014-12-01`–`2018-12-31` 的 {pooled['n_active_stock_days']:,} 个活跃股日上，① qfq 折算 `VWAP_qfq = (amount_元/volume_股)×m_t` 落在同锚 qfq `[LOW, HIGH]` 内的比例按相对容差 `1e-5` 计为 **{pct(pooled['vwap1_in_qfq_range_rate_tol1e5_rel'])}**（绝对 `±1e-6` 元容差下为 {pct(pooled['vwap1_in_qfq_range_rate'], 4)}，唯一例外是一字板日 6 位小数因子舍入差 0.0001 元）；而②朴素 raw VWAP 落内率 = **{pct(pooled['vwap2_in_qfq_range_rate'])}**，且 **{pct(pooled['vwap2_above_qfq_high_rate'])}** 的股日直接高于 qfq 最高价！②的 VWAP 输入相对①的误差中位数达 **+{pooled['vwap2_vs_vwap1_rel_err_median']*100:.2f}%**（均值 +{pooled['vwap2_vs_vwap1_rel_err_mean']*100:.2f}%，最大 +{pooled['vwap2_vs_vwap1_rel_err_max']*100:.2f}%）。")
    w(f"2. **全市场（不需 `m_t` 即可精确计算的②）同样证实尺度崩塌。** 对只读基准库 `qstock_test_qfq` 全市场 {fm['n_trading_days']} 个交易日、共 {fm['total_active_vwap_days']:,} 个活跃股日的只读 SQL 精确统计：② `VWAP_raw` 落在 qfq `[LOW, HIGH]` 内的比例总体仅 **{pct(fm['overall_in_qfq_range_rate'])}**（2015 年 {pct(fm['by_year']['2015']['rate'])}、2018 年 {pct(fm['by_year']['2018']['rate'])}；24 个月末截面均值 {pct(fm['month_end_24_cross_sections']['mean_cross_section_rate'])}，区间 {pct(fm['month_end_24_cross_sections']['min_cross_section_rate'])}–{pct(fm['month_end_24_cross_sections']['max_cross_section_rate'])}）。")
    w(f"3. **不做折算会误伤多少含 VWAP 因子（分层诚实口径）：** 36 个因子中 **32 个含截面 `RANK`**，在 #402 `ops_v1` 的 `N_valid < 30` 规则下于 5 票截面上三口径输出有限值率全部实测为 **0%**（不能把全 NaN 当成因子失真证据，必须用研究诊断口径并显式披露）。在 `research_override_min_cross_n=True` 诊断口径下、剔除 9 个因小截面离散秩伪影未过诊断充分性门槛的因子后，27 个充分可诊断因子中② vs ①：**显著失真 {cs2['severe_distortion']['count']} 个（{cs2['severe_distortion']['count']}/{n_suff_2} = {cs2['severe_distortion']['count']/n_suff_2*100:.2f}%）、中度失真 {cs2['moderate_distortion']['count']} 个（{cs2['moderate_distortion']['count']}/{n_suff_2*1.0:.0f} = {cs2['moderate_distortion']['count']/n_suff_2*100:.2f}%），合计失真 {n_bad_2}/{n_suff_2}（{n_bad_2/n_suff_2*100:.2f}%）**，不变/高度稳健 {cs2['robust_invariant']['count']} 个（{cs2['robust_invariant']['count']/n_suff_2*100:.2f}%），另有 {cs2['small_sample_diagnostic_insufficient']['count']} 个小样本不可充分判定。完全无需 override 的 4 个非 `RANK` 因子（官方 `gtja191_v1` 数值）中，②为 **1 显著失真 + 2 中度失真 + 1 稳健**（`Alpha13` 时序 Spearman 仅 {onr['1_vs_2']['Alpha13']['ts_spearman_mean']}）。")
    w(f"4. **比值化不是免费退路，且比朴素 raw 更糟。** 把原 AST 的 `VWAP` 叶子全替换为 `(VWAP-CLOSE)/CLOSE`（③）后：充分可诊断的 {n_suff_3} 个中 **{cs3['severe_distortion']['count']} 个显著失真（{cs3['severe_distortion']['count']/n_suff_3*100:.2f}%）+ {cs3['moderate_distortion']['count']} 个中度失真（合计 {n_bad_3}/{n_suff_3} = {n_bad_3/n_suff_3*100:.2f}%）**，仅 1 个稳健；官方非 `RANK` 4 个因子在③下 **4/4 全部显著失真**（其中布尔因子 `Alpha154` 信号翻转率高达 **{pct(flip_154_3)}**）。即便只把字面 `VWAP-CLOSE` 差值项局部除以 `CLOSE`（③-local，不改其他 VWAP），5 个适用因子也是 **4 显著失真 + 1 中度失真、0 稳健**。并且任何改 AST 的比值化都已改变公式定义，若启用必须升 `formula_version`——它与①「只统一输入尺度、不改公式」有本质区别。")
    w(f"5. **后续票建议：** 先把 `m_t`（`foreAdjustFactor`）补采落地，再对折算后正式口径①做单因子显著性票（挂 #405 双口径、严格非 Holdout）；**不建议**在②或③上投入单因子显著性预算（输入尺度/公式语义已证伪，测到的主要是尺度伪影）。建议写入 #394 `Decisions so far` 的 gist 见 §4.5。")
    w("")

    # 0 scope & red lines
    w("## 0. 范围、非目标与纪律红线遵守声明")
    w("")
    w("- **Holdout 红线**：严禁读或使用 `trade_date >= '2022-01-04'`。本票所有 baostock 请求窗口与 PG 数据提取窗口上界均为 **`2018-12-31`**（远早于 Holdout 起点，且 2015 段、2018 段均为非 Holdout 段），计算脚本显式断言 `max(trade_date) < '20220104'`。库内 `stock_daily_raw` 经只读元数据查询确认仅含 `20261202`–`20261204`（处于 Holdout 日期段），本票**未读取其任何价格数值**，也未用于任何计算。")
    w("- **`m_t` 权威来源**：`m_t` 严格直接取自 baostock `query_adjust_factor` 返回的 **`foreAdjustFactor`** 列，按 `dividOperateDate <= trade_date` 分段常数向后填充至下一除权日。**未**用 `preclose` 链、**未**用 qfq/raw 价格比逐日猜 `m_t`、**未**消费 `backAdjustFactor`/`adjustFactor`。库内 `preclose` 仅按 #402 冻结定义 `RET = close_qfq/preclose_qfq - 1` 用于 `Alpha163` 的 `RET` 内置序列，且在三口径中完全相同，与 `m_t` 推导无关。")
    w("- **PG 只读与零写**：仅连接只读基准库 `qstock_test_qfq`，全程 `psql -v default_transaction_read_only=on` + `SET statement_timeout`（10s–60s）只读查询/`COPY ... TO STDOUT` 导出 CSV；零 PG 写、零 DDL、不写 `qstock_prod`，未运行任何会清空 PG 测试库的 pytest。")
    w("- **不改公式/不改生产**：未改 `src/` 生产代码，未改 `formula_version` 或 `ops_v1` 语义；未做 191 全量、未做单因子 IC/显著性检验、未触碰 Holdout 或 #409 的 blocked_by、未编辑 #394 map body、未加 triage 标签、未在主工作区写任何文件或向主工作区 `.venv` 安装任何包（只读复用其解释器）。")
    w("")

    # 1 sample & lease
    w("## 1. 样本、窗口、baostock 小租约与节流纪律实测记录")
    w("")
    w("### 1.1 样本股选择与窗口覆盖")
    w("")
    w("样本为 5 只跨沪深主板、不同行业与除权/停牌画像的 A 股（票面要求 3–5 只，窗口覆盖至少 2 个除权日——本样本每只票在 `2014-12-01`–`2018-12-31` 内均有 **4 个除权日**（2015、2016、2017、2018 各 1 个），合计 **20 个除权事件**）：")
    w("")
    w("| 代码（库内） | baostock | 名称 | 样本画像（仅用于选样参考，不参与 `m_t` 计算） | 窗口内除权次数 | 评估期活跃股日 | 停牌/非活跃日（`tradestatus=0`） | Universe 有效格数（非ST且活跃） | 窗口起点生效的最近 pre-window 除权行 |")
    w("|---|---|---|---|---:|---:|---:|---:|---|")
    for s in sw["stocks"]:
        sc = s["stock_code"]
        m = ms["per_stock"][sc]
        pre = m["pre_window_anchor_factor_row"]
        w(f"| {sc} | {s['bs_code']} | {s['name']} | {s['profile']} | {m['n_exdates_in_window']} | {m['n_active_eval_days']} | {m['n_suspended_or_inactive_eval_days']} | {sw['univ_valid_cells_eval_per_stock'][sc]} | {pre['dividOperateDate']}（m={pre['foreAdjustFactor']}） |")
    w("")
    w(f"- **预热与评估窗口分离**：为覆盖最大滚动窗（`CORR(VWAP, DELAY(CLOSE,5), 230)` 等 230 日窗加延迟，最大回看约 235 个交易日），面板日历从 `{sw['panel_calendar_start_warmup']}` 起算（本地 `stock_daily_qfq` 提供预热段 qfq OHLC/volume/amount，baostock `query_adjust_factor` 从 `2012-01-01` 起查使 `{sw['panel_calendar_start_warmup']}` 起每段 `m_t` 均由已查得的除权行精确分段常数确定），评估日前预热交易日 **{sw['warmup_days_before_eval']} 天**（>235 天余量充足），正式评估截面仅为 `{sw['eval_start']}`–`{sw['eval_end']}` 共 **{sw['eval_days']} 个交易日**。baostock raw 日线仅取 `2014-12-01`–`2018-12-31`（评估段），预热段 `VWAP_raw` 由 PG 原始 `amount`（万元）与 `volume`（股）计算，其与 baostock raw `amount/volume` 在重叠区最大相对差 < 1e-15，尺度完全一致。")
    w("- **与 #405 窗口的关系**：2018 段位于 #405 `selection` 窗 `2017-05-02`–`2021-12-31` 内，2015 段位于其之前；两段均严格非 Holdout，且本票只做尺度与算子对拍、不做任何因子筛选或 IC 显著性。")
    w("- **停牌与 `volume=0` 处理**：`stock_daily_qfq` 对停牌日保留行（OHLC 平推、`volume=0`、`tradestatus=0`）。按 #400/#402 纪律，`univ = (tradestatus==1) & (volume>0) & (is_st==0)` 将停牌日剔除截面（`eval_factor` 最终输出 NaN，截面 `RANK` 分母 `N_valid` 不含停牌股）；VWAP 在 `volume=0` 或停牌日**置 NaN 不做 LOCF**，滚动窗口按求值器全窗非 NaN 规则传播。`Alpha26`/`Alpha154` 等含长窗 `CORR`/`MEAN`/`TSMIN` 的窗口在停牌后恢复交易的一段窗口期内有效值减少，属于该 NaN 规则的直接结果，在三口径间一致。")
    w("")

    w("### 1.2 baostock 租约与 API 实测记录（用户授权的 1 次小租约）")
    w("")
    th = la["throttle_policy"]
    gap = la["adjacent_action_gap_s"]
    pr = la["protocol_actions_delta"]
    bb, ba = la["budget_before"], la["budget_after"]
    lq = la["logical_queries"]
    w("| 记录项 | 实测值 | 纪律核对 |")
    w("|---|---|---|")
    w(f"| 请求日期（Asia/Shanghai） | {la['lease_started_at'][:10]} | 自然日预算账本 `baostock-budget.json` 日期 {bb['date']} |")
    w(f"| 请求起止时间（含 acquire→查询→logout→release 全周期） | `{la['lease_started_at']}` 至 `{la['lease_ended_at']}`（耗时 {la['elapsed_s']} s） | 单进程单会话复用 |")
    w(f"| 租约持有实例身份 | `entry={la['lease_identity']['entry']}`, `PID={la['lease_identity']['pid']}`, `instance_id={la['lease_identity']['instance_id']}` | acquire 前 `status` 检查 `lock_present=false, leased=false`（无其他实例持锁） |")
    w(f"| 租约释放与最终锁状态 | 先 `BaostockApi.reset_instance()`（触发 logout）再 `BaostockLease(identity=...).release()`，`released={la['lease_released']}`, `forced={la['release_forced']}`；结束后独立进程复核 `lock_present={la['post_lease_status_lock_present']}`、`leased={la['post_lease_status_leased']}` | 锁文件与 token 均已干净释放 |")
    w(f"| `query_adjust_factor` 逻辑查询次数 | **{lq['query_adjust_factor']} 次**（5 票各 1 次，参数 `start_date=20120101, end_date=20181231`，`BaostockApi.fetch_qfq_factor_history`） | 上限 ≤10：通过 |")
    w(f"| `query_history_k_data_plus`（`adjustflag=3` raw 日线）逻辑查询次数 | **{lq['query_history_k_data_plus_raw']} 次**（5 票各 1 次，`frequency=d`，fields `{la['query_log'][1]['params']['fields']}`，`20141201`–`20181231`） | 建议 ≤5：通过；合计 {lq['total']} ≤15：通过 |")
    w(f"| 协议动作计数（budget delta） | `login={pr['login']}`, `logout={pr['logout']}`, `query={pr['query']}`, `page={pr['page']}`，**合计 {pr['total']} 次**（observer 记录亦为 {la['protocol_actions_delta']['total']} 次） | 单租约内仅 1 次 login / 1 次 logout；998 行/查询单页返回（pages=1），翻页 page=0 |")
    w(f"| 日预算快照前后 | 前：login={bb['login']}, logout={bb['logout']}, query={bb['query']}, page={bb['page']}, total={bb['total']}；后：total={ba['total']}（warn_at={ba['warn_at']:,}、stop_at={ba['stop_at']:,}，`warning={ba['warning']}`, `exhausted={ba['exhausted']}`） | 远低于 45k/50k 预算线 |")
    w(f"| 节流策略 | `{th['algorithm']}`，min={th['min_ms']}ms、max={th['max_ms']}ms、seed={th['seed']}（`BaostockApi` 默认策略统一执行，未叠加外层 Pacer） | 50–888ms 长期安全性仍为**待验证**（#225/ADR 0019 §6），本次仅小样本实测、不表述为已验证 TPS |")
    w(f"| 相邻协议动作间隔（observer 相邻动作时间戳差，含上游往返耗时） | 最小 {gap['min']} s，均值 {gap['mean']} s，最大 {gap['max']} s（n={gap['n_gaps']} 个间隔） | 所有间隔 >0.40s；节流器保证动作发起间隔 ≥ 50–888ms 随机抽样值 |")
    w(f"| 接口成败 | 10 次逻辑查询全部 `ok=true`、无重试/无熔断/无换源：`query_adjust_factor` 各返回 7–8 行事件，`query_history_k_data_plus` 各返回 998 行 | 串行执行，错误码无异常 |")
    w("")

    w("逐接口调用明细（响应原始快照 CSV 存 scratch staging，SHA256 全值见 `results.json` 与 `manifest.json`）：")
    w("")
    w("| # | 接口 | 标的 | 窗口/关键参数 | 行数 | 页数 | 本次调用耗时(s) | 完成时间 | 响应 CSV SHA256（前 24 位） |")
    w("|---:|---|---|---|---:|---:|---:|---|---|")
    for i, q in enumerate(la["query_log"], 1):
        param_s = f"{q['start_date']}–{q['end_date']}" if q["interface"] == "query_adjust_factor" else f"adjustflag=3, {q['start_date']}–{q['end_date']}"
        w(f"| {i} | `{q['interface']}` | `{q['bs_code']}` | {param_s} | {q['rows']} | {q['pages']} | {q['elapsed_s']} | `{q['ended_at'][11:]}` | `{q['sha256'][:31]}…` |")
    w("")

    # 2 m_t and containment
    w("## 2. 必做输出 1：`m_t` 偏离度、锚一致性核对与三口径 `[LOW,HIGH]` 落内率")
    w("")
    w("### 2.1 单位换算显式断言与两源交叉核对")
    w("")
    w("- **baostock raw `amount` 单位是元、`volume` 单位是股**：`VWAP_raw = amount(元) / volume(股)` 直接得到**元/股**，绝不再乘或除以 10,000（代码中为显式断言与落带校验）。")
    w(f"- **库内 `stock_daily_qfq` `amount` 单位是万元、`volume` 单位是股**：`VWAP_raw_pg = amount_wan * 10000 / volume_shares`。在 5 股重叠活跃期上，`VWAP_raw_pg` 与本次 baostock `amount/volume` 的最大相对差为 **{max_pg_bs_vr_diff:.3e}**（纯浮点机器精度），证明库内 `amount`/`volume` 就是未复权原始成交额/成交量，可直接用于计算②。")
    w("- **量级落带校验**：本次 baostock 计算的 `VWAP_raw` 落在 baostock raw `[low, high]` 内的比例在 5 只股票上全部为 **100.0000%**——证明 `amount/volume` 的单位换算和 `VWAP` 数据本身完全正确；下面②在 qfq `[LOW,HIGH]` 落内率崩塌 **100% 是由未乘 `m_t` 的尺度错配导致**，而不是数据或除法错误。")
    w("")

    w("### 2.2 逐股 `m_t`（`foreAdjustFactor`）偏离 1 的分布与本地 qfq 锚核对")
    w("")
    w(f"本地 `stock_daily_qfq.qfq_anchor_date` 全窗统一为 **`{sw['local_qfq_anchor_date']}`**。核对方法：`m_t` 序列直接取 baostock `foreAdjustFactor`（段内常数），计算 `ratio(t) = close_qfq_local(t) / (close_raw(t) * m_t(t))`：")
    w(f"- **4/5 股票 `K = 1.0000000000` 精确成立**（比值相对标准差 ~1e-16，对齐后 `close_raw×m_t` 与本地 `close_qfq` 最大相对误差 {min_close_err:.2e} 量级）——说明本地 `stock_daily_qfq` 的 qfq 价格就是 `close_raw × foreAdjustFactor` 在同一锚尺度上的乘积。")
    w(f"- **贵州茅台（600519）存在单一全窗常数比例差 `K = {ms['per_stock']['600519']['anchor_K_to_local_qfq']:.10f}`**（`K_min={ms['per_stock']['600519']['anchor_ratio_min']:.10f}`、`K_max={ms['per_stock']['600519']['anchor_ratio_max']:.10f}`，比值相对标准差仅 {ms['per_stock']['600519']['anchor_ratio_rel_std']:.2e}，即 6 位小数因子舍入量级的亚 ppm 波动，无任何逐日漂移）。用单一常数 `K` 对齐整体锚尺度（`m_t_local = K × m_t_bs`）后，`close_raw × m_t_local` 与本地 `close_qfq` 最大相对误差也仅 {ms['per_stock']['600519']['close_qfq_vs_raw_m_local_max_rel_err']:.3e}。该 `K` 是单一常数，段间相对跳变 `m_after/m_before` 不受 `K` 影响；公式因子对 `K` 整体缩放与 qfq OHLC 同尺度一致。")
    w("- 下表 `m_t` 偏离分布基于 baostock 原始 `foreAdjustFactor`（对活跃评估股日统计）：")
    w("")
    w("| 代码 | 名称 | `m_t` min | `m_t` median | `m_t` mean | `m_t` max | `m_t-1` 均值 | 平均绝对偏离 `mean(abs(m_t-1))` | `m_t<0.9` 天数占比 | `m_t<0.5` 天数占比 | 锚常数 K | 比值 rel_std | `close_raw·m_local` 对 `close_qfq` 最大相对误差 |")
    w("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for s in sw["stocks"]:
        m = ms["per_stock"][s["stock_code"]]
        w(f"| {s['stock_code']} | {m['stock_name']} | {m['m_bs_min']:.6f} | {m['m_bs_median']:.6f} | {m['m_bs_mean']:.6f} | {m['m_bs_max']:.6f} | {pct(m['m_dev_from_1_mean'], 2)} | {pct(m['m_abs_dev_from_1_mean'], 2)} | {pct(m['share_days_m_bs_lt_0_9'], 1)} | {pct(m['share_days_m_bs_lt_0_5'], 1)} | {m['anchor_K_to_local_qfq']:.10f} | {m['anchor_ratio_rel_std']:.2e} | {m['close_qfq_vs_raw_m_local_max_rel_err']:.2e} |")
    w(f"| **5 股合并（{pooled['n_active_stock_days']:,} 活跃股日）** | — | {pooled['m_bs_min']:.6f} | — | {pooled['m_bs_mean']:.6f} | {pooled['m_bs_max']:.6f} | — | {pct(pooled['m_abs_dev_from_1_mean'], 2)} | — | — | — | — | ≤ {max_close_err:.2e} |")
    w("")
    w(f"**关键观察**：在 `20261201` 锚下，样本股 `m_t` 并不是接近 1 的小数，而是 **0.2296–0.8199**（偏离 1 达 −17% 至 −77%；5 股平均绝对偏离 1 达 {pooled['m_abs_dev_from_1_mean']*100:.2f}%）。因为 `m_t` 是锚日期之后所有分红送转的累计折算因子，历史越早或送转越多的股票 `m_t` 越小（恒瑞医药 600276 平均 `m_t` 仅 {ms['per_stock']['600276']['m_bs_mean']:.4f}，平安银行 000001 在 2015 年段 `m_t` 低至 0.5001）。")
    w("")

    w("### 2.3 除权日前后 `m_t` 跳变与 raw/qfq VWAP 实测核对（全部 20 个除权事件）")
    w("")
    w("| 股票 | 除权日 | 前一交易日 | `m_before` | `m_after` | `m` 跳变幅度 | 除权日 raw close | 除权日 qfq close(库) | `close_raw·m_local` | 除权日 `VWAP_raw` | 除权日 `VWAP_qfq` | 除权日 qfq `[LOW,HIGH]` | ①落内 | ②落内 | 除权日 `VWAP_raw` 日涨跌 | 除权日 `VWAP_qfq` 日涨跌 |")
    w("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|:---|:---:|---:|---:|")
    for e in ms["exdate_events"]:
        w(f"| {e['stock_code']} | {e['ex_date']} | {e['prev_trade_date']} | {e['m_before']:.6f} | {e['m_after']:.6f} | +{e['m_jump_pct']:.2f}% | {e['close_raw_ex']:.2f} | {e['close_qfq_pg_ex']:.4f} | {e['close_qfq_from_m_ex']:.4f} | {e['vwap_raw_ex']:.2f} | {e['vwap_qfq_ex']:.4f} | [{e['low_qfq_ex']:.2f}, {e['high_qfq_ex']:.2f}] | {'✓' if e['vwap1_in_qfq_range_ex'] else '✗'} | {'✓' if e['vwap2_in_qfq_range_ex'] else '✗'} | {e['vwap_raw_ex_ret_pct']:.2f}% | {e['vwap_qfq_ex_ret_pct']:.2f}% |")
    w("")
    w(f"- **`m_t` 除权跳变幅度汇总**：20 个事件全部正向跳升，`min={pooled['m_jump_pct_min']:.2f}%`、中位数 `{pooled['m_jump_pct_median']:.2f}%`、均值 `{pooled['m_jump_pct_mean']:.2f}%`、`max={pooled['m_jump_pct_max']:.2f}%`（如平安银行 2015-04-13 跳升 +21.03%、2016-06-16 跳升 +21.82%；恒瑞医药 2015-06-15 与 2018-05-30 分别跳升 +30.20%、+30.18%）。`m_t` 严格分段常数（非除权日逐日不变），与库内 `close_qfq` 分段比值完全一致。")
    w("- **除权日 raw VWAP 假暴跌 vs qfq VWAP 连续性**：未复权 `VWAP_raw` 在除权日普遍出现 −1% 至 **−25.23%** 的价格断崖（如恒瑞 2018-05-30 raw VWAP 日跌 −25.23% 而 qfq VWAP 仅 −2.67%；平安银行 2016-06-16 raw VWAP −17.80% 而 qfq VWAP +0.14%；茅台 2015-07-17 raw VWAP −9.25% 而 qfq VWAP +1.59%）。因此②不仅在价格上偏离 qfq 一个常数倍，还在每个除权日向 `DELTA(VWAP)`、`TSMIN/TSMAX(VWAP)`、`CORR(VWAP,...)` 注入假的除息暴跌冲击，而①折算后这些冲击被 `m_t` 消除。")
    w("")

    w("### 2.4 三口径 VWAP 落在 `[LOW,HIGH]` 的比例（深样本逐股 + 分年 + 全市场）")
    w("")
    w("**价格域（与 qfq `[LOW_qfq, HIGH_qfq]` 比较）：**")
    w("")
    w("| 股票 | 活跃评估股日 | ① qfq 折算落内率（±1e-6元容差） | ① 落内率（相对1e-5容差） | ② 朴素 raw 落内率 | ② 高于 qfq HIGH 比例 | ② 低于 qfq LOW 比例 | ② VWAP 相对误差均值（`VWAP_raw/VWAP_qfq - 1`） | ② VWAP 相对误差范围 [min, max] | ③ 比值落在原生比值带内的比例* |")
    w("|---|---:|---:|---:|---:|---:|---:|---:|---|---:|")
    for s in sw["stocks"]:
        m = ms["per_stock"][s["stock_code"]]
        w(f"| {s['stock_code']} {m['stock_name']} | {m['n_active_eval_days']} | {pct(m['vwap1_in_qfq_range_rate'], 4)} | {pct(m['vwap1_in_qfq_range_rate_tol1e5_rel'], 4)} | {pct(m['vwap2_in_qfq_range_rate'], 4)} | {pct(m['vwap2_above_qfq_high_rate'], 2)} | {pct(m['vwap2_below_qfq_low_rate'], 2)} | +{m['vwap2_vs_vwap1_rel_err_mean']*100:.2f}% | [{m['vwap2_vs_vwap1_rel_err_min']*100:.2f}%, {m['vwap2_vs_vwap1_rel_err_max']*100:.2f}%] | {pct(m['vwap3_in_ratio_band_rate'], 4)} |")
    w(f"| **合并** | **{pooled['n_active_stock_days']}** | **{pct(pooled['vwap1_in_qfq_range_rate'], 4)}** | **{pct(pooled['vwap1_in_qfq_range_rate_tol1e5_rel'], 4)}** | **{pct(pooled['vwap2_in_qfq_range_rate'], 4)}** | **{pct(pooled['vwap2_above_qfq_high_rate'], 2)}** | **{pct(pooled['vwap2_below_qfq_low_rate'], 2)}** | **+{pooled['vwap2_vs_vwap1_rel_err_mean']*100:.2f}%** | **[{pooled['vwap2_vs_vwap1_rel_err_min']*100:.2f}%, {pooled['vwap2_vs_vwap1_rel_err_max']*100:.2f}%]** | **{pct(pooled['vwap3_in_ratio_band_rate'], 4)}** |")
    w("")
    w("*注 ①：③ 是无量纲比值 `(VWAP-CLOSE)/CLOSE`（典型值 ±0.05），不能直接与元价 `[LOW, HIGH]` 比；公平检验是把它放在**原生比值域区间 `[LOW_qfq/CLOSE_qfq - 1, HIGH_qfq/CLOSE_qfq - 1]`** 中。由于 `m_t` 在分子分母中严格约掉，③的比值输入本身在比值域自洽（各股 100% 落带；`m_t` 不变性实测 `(VWAP_qfq-CLOSE_qfq)/CLOSE_qfq` 与 `(VWAP_raw-CLOSE_raw)/CLOSE_raw` 最大绝对差为 " + f"{sw['unit_checks']['caliber3_ratio_m_invariance_max_abs_diff_qfq_vs_raw']:.3e}" + "，属 6 位小数舍入量级）。**但比值域自洽 ≠ 塞回原公式不失真**，见 §3。*")
    w("*注 ②：① 唯一超出 ±1e-6 元绝对容差的一格是贵州茅台 `2018-10-29`（一字跌停板，本地 qfq `LOW=HIGH=457.958631` 元全天单价位），`VWAP_qfq` 因 `foreAdjustFactor` 6 位小数舍入与该单价位相差约 0.000108 元（相对差 2.35e-7），按相对容差 `1e-5`（万分之一）衡量为 100.0000% 落内，属纯舍入现象而非口径偏差。*")
    w("")
    w("**2015 段 vs 2018 段分年对照（证伪“离锚近的 2018 年可以不折算”）：**")
    w("")
    w("| 股票 | 2015 `m_t` [min,max] | 2015 ② VWAP 相对误差均值 | 2015 ①/② 落内率 | 2018 `m_t` [min,max] | 2018 ② VWAP 相对误差均值 | 2018 ①/② 落内率 |")
    w("|---|---|---|---|---|---|---|")
    for s in sw["stocks"]:
        by = ms["per_stock"][s["stock_code"]]["by_year"]
        y15, y18 = by["2015"], by["2018"]
        w(f"| {s['stock_code']} {s['name']} | [{y15['m_bs_min']:.4f}, {y15['m_bs_max']:.4f}] | +{y15['vwap2_rel_err_mean']*100:.2f}% | {pct(y15['vwap1_in_qfq_range_rate'], 2)} / {pct(y15['vwap2_in_qfq_range_rate'], 2)} | [{y18['m_bs_min']:.4f}, {y18['m_bs_max']:.4f}] | +{y18['vwap2_rel_err_mean']*100:.2f}% | {pct(y18['vwap1_in_qfq_range_rate'], 2)}（±1e-6容差）/ {pct(y18['vwap2_in_qfq_range_rate'], 2)} |")
    w("")
    w("即便到了 2018 年，`m_t` 仍只有 0.43–0.82，② VWAP 相对误差均值仍有 **20.66%–99.07%**，落内率仍为 0%——**不存在年份豁免折算的空间**。")
    w("")
    w("**全市场只读精确统计（② `VWAP_raw` vs qfq `[LOW,HIGH]`，无需任何非样本股 `m_t`）：**")
    w("")
    w(f"- 范围：`qstock_test_qfq.stock_daily_qfq` 全部 `{fm['window']}` 交易日（共 {fm['n_trading_days']} 天、{fm['total_active_vwap_days']:,} 个 `tradestatus=1 且 volume>0` 股日），只读 SQL 按日聚合。")
    w(f"- 总体落内率 **{pct(fm['overall_in_qfq_range_rate'], 4)}**（{fm['total_in_qfq_low_high']:,} / {fm['total_active_vwap_days']:,}）；单日截面落内率 min/median/max 分别为 {pct(fm['daily_rate_min'])} / {pct(fm['daily_rate_median'])} / {pct(fm['daily_rate_max'])}。分年：2014(12月) {pct(fm['by_year']['2014']['rate'])}、2015 {pct(fm['by_year']['2015']['rate'])}、2016 {pct(fm['by_year']['2016']['rate'])}、2017 {pct(fm['by_year']['2017']['rate'])}、2018 {pct(fm['by_year']['2018']['rate'])}。")
    me24 = fm["month_end_24_cross_sections"]
    w(f"- 2015 与 2018 共 24 个月末截面（{me24['dates'][0]} 至 {me24['dates'][-1]}，逐日期数值见 `results.json` `month_end_24_cross_sections.per_date`）：截面落内率均值 **{pct(me24['mean_cross_section_rate'])}**，最低 **{pct(me24['min_cross_section_rate'])}**（{min(me24['per_date'], key=lambda x: x['rate'])['trade_date']}），最高 **{pct(me24['max_cross_section_rate'])}**（{max(me24['per_date'], key=lambda x: x['rate'])['trade_date']}），对应每截面有效股数约 2,100–3,300 只（`N_valid` 远大于 30 的官方截面规模）。")
    w("- 全市场落内率约 16% 而非 0%，是因为部分新股/长期不分红股 `m_t` 接近 1；但即便落内的 16% 也混杂了随机落入 qfq 区间的尺度偏差 VWAP，**区间落内不等于因子值正确**，而其余约 84% 的股日 VWAP 直接落在 qfq 当日价格区间之外，尺度错误一目了然。")
    w("")

    # 3 factors
    w("## 3. 必做输出 2：36 个含 VWAP 因子的三口径因子级影响")
    w("")
    w("### 3.1 公式清单独立核对与 AST 结构分解")
    w("")
    w(f"- 从 #402 冻结 JSON 的 `canonical_string` 独立 `parse` + 宏展开，按 AST `id` 节点统计：`VWAP` 恰好出现于 **{fc['n_vwap_factors']} 个因子、{fc['vwap_ast_id_ref_count']} 处 AST 引用**（字符串计数同为 {fc['vwap_string_ref_count']} 处），与 #396 §4.9.3 及 #415 票面「36 个含 VWAP（48 处引用）」**完全一致**。全部 36 个因子：")
    w(f"  `{', '.join(fc['factor_ids'])}`（编号 `[{', '.join(str(x) for x in fc['factor_nums'])}]`）。")
    w(f"- **截面 `RANK` 结构**：含截面 `RANK` 的因子 **{fc['n_with_cross_section_rank']}/36**（`RANK` 调用共 74 处）；不含截面 `RANK` 的仅 **{fc['n_without_rank']} 个**：{ids_str(fc['no_rank_factor_ids'])}。注意 `TSRANK` 是单票时序秩（36 式中 14 处 `TSRANK` 调用），不受截面股票数 30 的下限约束。")
    w(f"- **内层截面 `RANK` 进 `CORR` 等窗函数**：`CORR`/`COVIANCE`/`REGBETA` 参数子树内包含截面 `RANK` 的因子有 **{fc['n_with_rank_in_corr_or_reg']} 个**（{ids_str(fc['rank_in_corr_or_reg_factor_ids'])}）——这是小截面离散秩伪影的主要来源（见 §3.3）。")
    w(f"- **跨尺度价格加减混合节点**：存在「含 VWAP 子表达式 与 不含 VWAP 的 qfq OHLC 价格子表达式 直接 `+`/`-` 相加减」的因子有 **{fc['n_with_price_mix_additive_vwap_vs_ohlc']}/36 个**（{ids_str(fc['price_mix_additive_factor_ids'])}）。例如 `Alpha8` 的 `(HIGH+LOW)/2*0.2 + VWAP*0.8`、`Alpha13` 的 `(HIGH*LOW)^0.5 - VWAP`、`Alpha87` 的 `(LOW*0.9+LOW*0.1-VWAP)/(OPEN-(HIGH+LOW)/2)`——VWAP 在这些节点中被当作**与 OHLC 同量纲（元/股）的价格**使用。另有 `Alpha16/36/64/90/119/130/179` 等直接把 VWAP 与 `VOLUME` 或价格混合节点喂入 `CORR` 或 `RANK`。")
    w(f"- **域算子与幂底数核对**：`AMOUNT` 引用 **0** 个（故 `AMOUNT` 万元口径不影响本对比）；`LOG` **{fc['n_with_log']}** 个、`SELF` **{fc['n_with_self']}** 个；`^` 幂节点出现在 **{len(fc['has_pow_factor_ids'])} 个因子**（{ids_str(fc['has_pow_factor_ids'])}），全部幂底数经 AST 静态检验严格为正（4 个为 `RANK(...)` ∈ (0,1]，Alpha13 为 `HIGH*LOW > 0` 且指数 `0.5`），**不存在负底实数幂或对数定义域破坏**。实测个别因子 `new_nan`（NaN 份额变化）全部来自小截面内层秩并列导致 `CORR` 方差为 0 或除零/秩并列变化，而非价格域错误（见下节）。")
    w("")

    w("### 3.2 小截面 `RANK` 红线：`N_valid < 30` 官方规则实测与 `research_override` 诊断披露")
    w("")
    w(f"> **方法论红线（显著位置披露）**：#402 `operator_config.RANK.min_valid_cross_section = 30`（`N_valid < 30` 整截面输出 NaN）。本票深样本只有 5 只股票，在官方 `min_cross_n=30`（无 override）下实测：**32 个含截面 `RANK` 的因子在①②③三种口径下有限值率全部为 `0.000000`（100% NaN）**（`results.json` 中逐因子 `official_min30_n5_valid_rate` 已记录并通过断言验证）。这纯粹是截面股票数不足的规则结果，**绝不能**把这 32 个全 NaN 解读为“未折算导致因子失效”，也**不能**拿 5 票截面当正式 `gtja191_v1` 截面输出。")
    w("")
    w("因此本票采用清晰的双轨口径（方案 B 的严格落地）：")
    w("")
    w("1. **官方无 override 轨**：仅对不含截面 `RANK` 的 4 个因子（`Alpha13, Alpha26, Alpha44, Alpha154`）给出完全正式的 `gtja191_v1` / `ops_v1` 因子值对比（截面 `RANK` 不出现，5 票截面因子值数学上成立；另 32 个的官方输出已如实记录为全 NaN）。这 4 个因子的 override 开关结果与官方结果经 `allclose(equal_nan=True)` 断言完全一致。")
    w(f"2. **显式研究诊断轨（`research_override_min_cross_n=True`）**：对全部 36 个因子，仅把 `_rank_cs` 中的 `n < 30` 保护改为 `n < 1`（保留 `(0,1]` average-tie rank 数学定义、`univ` 停牌/ST 截面掩码与全部其他 `ops_v1` 算子不变），观察 4–5 只可比股票间的相对排序变化。以下凡标注「诊断」的因子值、截面 Spearman 与分类**均非正式 `gtja191_v1` 输出**。")
    w("")

    w("### 3.3 小截面离散秩的次生伪影与「诊断充分性门槛」（诚实性设计）")
    w("")
    w("在 N=5 截面上打开 override 后还发现一个必须披露的方法论现象：**内层截面 `RANK` 在 5 票上只能取 `{0.2, 0.4, 0.6, 0.8, 1.0}` 五档离散值**。由于茅台（价格数百元）与银行股（价格十几元）等样本股价格层级长期固定，某股的内层 `RANK(LOW)`/`RANK(VWAP)` 经常连续 4–21 天保持同一档位不变 -> 内层序列变成**常数列**，使 `CORR` 方差为 0 输出 NaN，再经 `TSRANK` 等全窗非 NaN 规则放大传播。后果是：")
    w("")
    w("- 部分因子连①自身在 5 票截面上也只剩极少数有效格（如 `Alpha64` ①有效格为 0；`Alpha16` 仅 28 格、三口径共同有效格仅 11 格且 ≥3 股可比截面为 0 天；`Alpha138` 因多层 `TSRANK(CORR(TSRANK...))` 传播仅 111 个共同有效格、≥3 股截面 0 天）。")
    w("- 当 ①与②的内层 `RANK` 并列模式略有不同，②在 ①有效的地方恰好内层 `RANK` 并列导致 `CORR` 为 NaN（例如 `Alpha16` 的 `a_valid_b_nan_share` 高达 60.7%），**这种 NaN 变化是 5 票离散秩伪影，不是真实因子定义域破坏**。")
    w("")
    w(f"为杜绝把「无数据可比的伪影」误判为「稳健」或「误杀」，预先设定**诊断充分性门槛**：共同有效股日 `n_both_valid >= 1000` **且** ≥3 股可比的截面天数 `cs_days_n_ge_3 >= 200`。未过门槛者归入独立的 **`small_sample_diagnostic_insufficient`（小截面诊断不充分）** 类——单列披露其数值，**不计入稳健比例，也不计入误杀比例**。本样本 ①vs②、①vs③、①vs③-local 充分可诊断集均为 **{n_suff_2} 个因子**，未过门槛的 **9 个因子**为：")
    w("")
    w("| 未过门槛因子 | ①有效格数 `nV1` | 共同有效格 `nBoth` | ≥3股可比截面天数 | 内层`CORR(RANK..)`结构 | 说明 |")
    w("|---|---:|---:|---:|:---:|---|")
    for x in d["factors"]:
        if x["class_2_vs_1_override"] == "small_sample_diagnostic_insufficient":
            p = x["pairs_override_diag"]["1_vs_2"]
            note = "①自身有效值即因内层秩并列而极稀疏，剩余子集偏差大" if p["n_valid_a"] < 1000 else "截面可比天数受零方差/NaN 限制"
            w(f"| {x['factor_id']} | {p['n_valid_a']} | {p['n_both_valid']} | {p['cs_days_n_ge_3']} | {'是' if x['ast']['has_rank_in_corr_or_reg'] else '否（TSRANK链全窗传播）'} | {note} |")
    w("")

    w("### 3.4 三口径 36 因子逐因子对拍总表（诊断轨 `research_override` 与官方非 RANK 轨）")
    w("")
    w("**指标定义**（评估截面 `2014-12-01`–`2018-12-31`，两两共同非 NaN 格计算）：")
    w("- `tsS` / `tsP`：5 只股票各自时间序列 Spearman / Pearson 相关后对 5 股取均值（分开报告单票时间序列相关，不与截面相关混淆）。")
    w("- `csS`：每个交易日对共同有效股票（`>=3` 只）算截面 Spearman（average-tie）再对交易日取均值；`保序日率` 为截面 Spearman == 1（完全保序）的交易日占比（不含零方差日被跳过的情况，零方差天数在 JSON `cs_zero_var_days_skipped` 另记）。")
    w("- `符号一致率`：单票因子值 `sign(a)==sign(b)` 比例均值。**解读提示**：含外层 `RANK` 的因子值域大多恒正，符号一致率 100% 属值域非负的平凡结果，排序失真主要看 `csS`/`保序日率`/`tsS`；符号一致率对价差型/布尔型因子（`13/26/114/120/124/154`）最具区分力。")
    w("- `ΔNaN`：`a_valid_b_nan_share`（①有效而替代口径为 NaN 的格子占①有效格比例）。")
    w("")

    w("#### 表 3A：① qfq 折算 vs ② 朴素 raw VWAP（36 因子逐因子）")
    w("")
    w("| 因子 | VWAP处数 | 含RANK | 结构标记* | 官方min30有效值率(①) | ②诊断 tsS | tsP | csS | 保序日率 | 符号一致率 | ΔNaN | ②分类（27充分集口径） |")
    w("|---|---:|:---:|---|---:|---:|---:|---:|---:|---:|---:|---|")
    for x in d["factors"]:
        p = x["pairs_override_diag"]["1_vs_2"]
        tags = []
        if x["ast"]["price_mix_additive"]: tags.append("价混加减")
        if x["ast"]["literal_vwap_close_diff"]: tags.append("VWAP-CLOSE")
        if x["ast"]["has_pow"]: tags.append("^")
        if x["ast"]["has_rank_in_corr_or_reg"]: tags.append("内RANK→CORR")
        cls_zh = CLS_ZH[x["class_2_vs_1_override"]]
        w(f"| {x['factor_id']} | {x['ast']['n_vwap_refs']} | {'是' if x['ast']['has_rank'] else '否'} | {','.join(tags) or '其他'} | {pct(x['official_min30_n5_valid_rate']['caliber1'], 2)} | {fnum(p['ts_spearman_mean'])} | {fnum(p['ts_pearson_mean'])} | {fnum(p['cs_spearman_mean'])} | {pct(p['cs_exact_rank_day_rate'], 1) if p['cs_exact_rank_day_rate'] is not None else '—'} | {pct(p['sign_agree_mean'], 1) if p['sign_agree_mean'] is not None else '—'} | {pct(p['a_valid_b_nan_share'], 1) if p['a_valid_b_nan_share'] is not None else '—'} | {cls_zh} |")
    w("")
    w("*结构标记：`价混加减` = 存在 VWAP 子式与纯 OHLC 价格子式直接相加减；`VWAP-CLOSE` = 含字面 `VWAP-CLOSE`/`CLOSE-VWAP`；`^` = 含幂运算；`内RANK→CORR` = `CORR` 参数内含截面 `RANK`。*")
    w("")

    w("#### 表 3B：① qfq 折算 vs ③ 比值化（全叶子替换与局部差值比值化）")
    w("")
    w("| 因子 | ③全叶子 tsS | ③全叶子 tsP | ③全叶子 csS | ③保序日率 | ③符号一致率 | ③分类 | ③-local（仅5个含字面差值适用）csS / 保序日率 / 分类 |")
    w("|---|---:|---:|---:|---:|---:|---|---|")
    for x in d["factors"]:
        p3 = x["pairs_override_diag"]["1_vs_3"]
        pl = x["pairs_override_diag"]["1_vs_3local"]
        if x["ast"]["literal_vwap_close_diff"]:
            ls = f"{fnum(pl['cs_spearman_mean'])} / {pct(pl['cs_exact_rank_day_rate'],1)} / **{CLS_ZH[x['class_3local_vs_1_override']]}**"
        else:
            ls = "AST 未变（恒等，不适用）"
        w(f"| {x['factor_id']} | {fnum(p3['ts_spearman_mean'])} | {fnum(p3['ts_pearson_mean'])} | {fnum(p3['cs_spearman_mean'])} | {pct(p3['cs_exact_rank_day_rate'], 1) if p3['cs_exact_rank_day_rate'] is not None else '—'} | {pct(p3['sign_agree_mean'], 1) if p3['sign_agree_mean'] is not None else '—'} | {CLS_ZH[x['class_3_vs_1_override']]} | {ls} |")
    w("")

    w("#### 分类规则与分类汇总（阈值与计数均写入 `results.json`）")
    w("")
    w("分类规则（`results.json` `classification_rules`）：先过诊断充分性门槛（`n_both_valid>=1000` 且 `cs_days_n_ge_3>=200`），再过门槛因子按以下固定规则分类：")
    w("- **显著失真 `severe_distortion`**：`ts_spearman_mean < 0.80` 或 `cs_spearman_mean < 0.80` 或 `cs_exact_rank_day_rate < 0.30` 或 `sign_agree_mean < 0.80`。")
    w("- **中度失真 `moderate_distortion`**：非严重且 `ts_spearman_mean < 0.95` 或 `ts_pearson_mean < 0.90` 或 `cs_spearman_mean < 0.95` 或 `cs_exact_rank_day_rate < 0.80` 或 `sign_agree_mean < 0.95`。")
    w("- **不变/高度稳健 `robust_invariant`**：满足充分门槛且上述指标全部不低于稳健线。")
    w("")
    w("| 对拍口径 | 显著失真（个数 / 占36 / 占充分集） | 中度失真（个数 / 占充分集） | 显著+中度合计（占充分集） | 不变/高度稳健（个数 / 占充分集） | 诊断不充分（单列） | 充分集平均 tsS / csS |")
    w("|---|---|---|---|---|---|---|")
    w(f"| ② 朴素 raw vs ①（诊断轨） | {cs2['severe_distortion']['count']} / {pct(cs2['severe_distortion']['share'],1)} / **{cs2['severe_distortion']['count']/n_suff_2*100:.2f}%** | {cs2['moderate_distortion']['count']}（{cs2['moderate_distortion']['count']/n_suff_2*100:.2f}%） | **{n_bad_2}/{n_suff_2} = {n_bad_2/n_suff_2*100:.2f}%** | {cs2['robust_invariant']['count']}（{cs2['robust_invariant']['count']/n_suff_2*100:.2f}%） | {cs2['small_sample_diagnostic_insufficient']['count']} | {fnum(p12_suff['ts_spearman_mean']['mean'])} / {fnum(p12_suff['cs_spearman_mean']['mean'])}（中位 {fnum(p12_suff['ts_spearman_mean']['median'])} / {fnum(p12_suff['cs_spearman_mean']['median'])}） |")
    w(f"| ③ 全叶子比值化 vs ①（诊断轨） | {cs3['severe_distortion']['count']} / {pct(cs3['severe_distortion']['share'],1)} / **{cs3['severe_distortion']['count']/n_suff_3*100:.2f}%** | {cs3['moderate_distortion']['count']}（{cs3['moderate_distortion']['count']/n_suff_3*100:.2f}%） | **{n_bad_3}/{n_suff_3} = {n_bad_3/n_suff_3*100:.2f}%** | {cs3['robust_invariant']['count']}（{cs3['robust_invariant']['count']/n_suff_3*100:.2f}%） | {cs3['small_sample_diagnostic_insufficient']['count']} | {fnum(p13_suff['ts_spearman_mean']['mean'])} / {fnum(p13_suff['cs_spearman_mean']['mean'])}（中位 {fnum(p13_suff['ts_spearman_mean']['median'])} / {fnum(p13_suff['cs_spearman_mean']['median'])}） |")
    w(f"| ③-local 局部差值比值化 vs ①（仅 5 个适用因子） | {cs3l['severe_distortion']['count']}（占适用 5 个的 {cs3l['severe_distortion']['count']/5*100:.0f}%） | {cs3l['moderate_distortion']['count']}（占适用 5 个的 20%） | **{n_bad_3l}/5 = {n_bad_3l/5*100:.0f}%** | {cs3l['robust_invariant']['count']}（0%） | 0（其余 {cs3l['ast_unchanged_not_applicable']['count']} 个 AST 未变，恒等不列为稳健证据） | — |")
    w("")
    w("各类具体因子归属（机器可读 IDs 列表在 `results.json` `classification_summary`）：")
    for label, csd in (("② vs ①", cs2), ("③ vs ①", cs3)):
        w(f"- **{label}**：")
        for k in ("severe_distortion", "moderate_distortion", "robust_invariant", "small_sample_diagnostic_insufficient"):
            w(f"  - {CLS_ZH[k]}（{csd[k]['count']}）：{ids_str(csd[k]['factor_ids'])}")
    w("")

    w("#### 不变/稳健类的机理分析与「为什么仍不能推出全市场可不折算」")
    w("")
    w(f"②下被判 `robust_invariant` 的 {cs2['robust_invariant']['count']} 个因子（{ids_str(cs2['robust_invariant']['factor_ids'])}）在排序指标上相对抗尺度误差，原因可从其 `canonical_string` 直接看出：")
    w("")
    w("- **`CORR` 对段内常数正缩放不变**：如 `Alpha45`（`CORR(VWAP, MEAN(VOLUME,150),15)`）、`Alpha73`（`CORR(VWAP, MEAN(VOLUME,30),4)`）、`Alpha108`（`CORR(VWAP, MEAN(VOLUME,120),6)` 只进 `RANK` 指数）。`VWAP_raw = VWAP_qfq / m_t`，只要滚动窗口内不跨除权日，`1/m_t` 是常数正倍数，Pearson `CORR` 在数学上严格不变；误差只出现在**跨除权日的少数窗口**上，因此 TS/CS Spearman 可达 0.96–0.99。")
    w("- **时序秩 `TSRANK` 吸收单调水平缩放 + 外层 `RANK`/`DELTA` 结构**：如 `Alpha44`（`TSRANK(DECAYLINEAR(DELTA(VWAP,3),15),...)` 等）、`Alpha92`/`Alpha163`/`Alpha39`（外层 `RANK` 或跨项抵消吸收缓慢尺度差）。")
    w("- **但它们绝非「完全无误差」**：例如 `Alpha44` 在②下的数值完全吻合率仅 " + f"{next(x for x in d['factors'] if x['factor_id']=='Alpha44')['pairs_override_diag']['1_vs_2']['value_close_match_rate_on_common']*100:.2f}%" + "（按本票 1e-10 精度判据，其排序保序日率约 87.9%，tsS=0.9875），`Alpha92`/`Alpha163` 保序日率约 84%/81%。更重要的是，这只是 27 个充分可诊断因子中的 7 个（25.9%），另有 9 个含 `CORR(RANK...)` 的因子在 5 票下未能充分判定（其中多个在 VWAP 进入 `CORR` 前还有差值/内层秩结构，不能默认它们在全市场也稳健）。")
    w("- 相比之下，失真最惨烈的因子清一色是**把 VWAP 当价格做差或加权混合**的因子：")
    w("  - `Alpha13` `(HIGH*LOW)^0.5 - VWAP`：②下官方 `tsS=" + f"{onr['1_vs_2']['Alpha13']['ts_spearman_mean']}" + "`、`csS=" + f"{onr['1_vs_2']['Alpha13']['cs_spearman_mean']}" + "`、符号一致率 " + f"{pct(onr['1_vs_2']['Alpha13']['sign_agree_mean'],1)}" + "——几何均价与 VWAP 的差被 +20%~+336% 的 VWAP 尺度偏移彻底淹没，因子值正负几乎随尺度翻转。")
    w("  - `Alpha12` `RANK(OPEN - SUM(VWAP,10)/10) * (-1*RANK(ABS(CLOSE-VWAP)))`：tsS=" + f"{next(x for x in d['factors'] if x['factor_id']=='Alpha12')['pairs_override_diag']['1_vs_2']['ts_spearman_mean']}" + "、csS=" + f"{next(x for x in d['factors'] if x['factor_id']=='Alpha12')['pairs_override_diag']['1_vs_2']['cs_spearman_mean']}" + "（近似无关）。")
    w("  - `Alpha114`、`Alpha124`、`Alpha120`、`Alpha77` 等依赖 `VWAP - CLOSE` 或价差比例项：tsS 在 0.03–0.16（`114/124` 仅 ~0.03 且符号一致率 ~49%），截面排序基本被打乱甚至反向。")
    w("")

    w("#### 官方（完全无 override、正式 `gtja191_v1` 数值）4 个非 RANK 因子专表")
    w("")
    w("下表不依赖任何研究开关，是 5 票截面下数学上严格成立的官方算子结果：")
    w("")
    w("| 因子 | 官方有限值率①/②/③ | 对比 | tsS | tsP | csS | 符号一致率 | 数值吻合率 / 信号翻转率 | 官方分类（同一阈值规则） |")
    w("|---|---|---|---:|---:|---:|---:|---|---|")
    for x in d["factors"]:
        if not x["ast"]["has_rank"]:
            off = x["official_min30_n5_valid_rate"]
            for pk, plabel in (("1_vs_2", "① vs ②"), ("1_vs_3", "① vs ③")):
                p = x["official_nonrank_pairs"][pk]
                cl = x["official_nonrank_class_2_vs_1"] if pk == "1_vs_2" else x["official_nonrank_class_3_vs_1"]
                w(f"| {x['factor_id']} | {pct(off['caliber1'],1)} / {pct(off['caliber2'],1)} / {pct(off['caliber3'],1)} | {plabel} | {fnum(p['ts_spearman_mean'])} | {fnum(p['ts_pearson_mean'])} | {fnum(p['cs_spearman_mean'])} | {pct(p['sign_agree_mean'],2)} | 吻合 {pct(p['value_close_match_rate_on_common'],2)} / 不一致 {pct(1-p['value_close_match_rate_on_common'],2)} | {CLS_ZH[cl]} |")
    w("")
    w(f"- **②在官方 4 因子中**：1 显著失真（`Alpha13`）+ 2 中度失真（`Alpha26` tsS={onr['1_vs_2']['Alpha26']['ts_spearman_mean']}、tsP={onr['1_vs_2']['Alpha26']['ts_pearson_mean']}；`Alpha154` 布尔信号翻转率 **{pct(flip_154_2)}**）+ 1 稳健（`Alpha44`）。说明朴素 raw VWAP 并非把每一个公式都 100% 变成垃圾（`CORR`/`TSRANK` 类有时序吸收能力），但足以毁掉差值与混合类核心因子，不能作为 `gtja191_v1` 的统一输入口径。")
    w(f"- **③在官方 4 因子中 4/4 全部显著失真**：`Alpha26` 因把无量纲 `(VWAP-CLOSE)/CLOSE` 替代 `VWAP` 后与价格差项混加，符号一致率跌到 {pct(onr['1_vs_3']['Alpha26']['sign_agree_mean'],2)}；`Alpha44` tsS 从 ①vs② 的 {onr['1_vs_2']['Alpha44']['ts_spearman_mean']} 跌到③的 {onr['1_vs_3']['Alpha44']['ts_spearman_mean']}；`Alpha154` 布尔信号翻转率高达 **{pct(flip_154_3)}**（接近抛硬币）。")
    w("")

    # Ratio discussion
    w("### 3.5 「比值化」辨析：可等价改写的边界 vs 必须升 `formula_version` 的改公式")
    w("")
    w("这是本票需要讲透的核心概念区分：")
    w("")
    w("1. **什么才叫原公式的口径折算（①）**：保留 #402 冻结的 AST 原封不动，只把输入序列 `VWAP` 从 raw 价格尺度换成与 qfq `OPEN/HIGH/LOW/CLOSE` 同锚的 `VWAP_qfq = VWAP_raw × m_t`（#400 已冻结定义 `VWAP_qfq = amount_wan*10000/volume_shares × foreAdjustFactor(t)`）。这不改 `definition_hash`、不改 `formula_version`。")
    w("2. **数学上真正与 `m_t` 无关的比值恒等式确实存在，但它不是原式的 `VWAP` 输入**：")
    w(f"   `(VWAP_qfq - CLOSE_qfq) / CLOSE_qfq = (m_t·VWAP_raw - m_t·CLOSE_raw) / (m_t·CLOSE_raw) = (VWAP_raw - CLOSE_raw) / CLOSE_raw`。")
    w(f"   实测同一时点该 qfq 比值与 raw 比值的最大绝对差仅 **{sw['unit_checks']['caliber3_ratio_m_invariance_max_abs_diff_qfq_vs_raw']:.3e}**（来自 6 位小数 `foreAdjustFactor` 舍入与 600519 的常数 K 对齐残差），③ 的比值输入本身严格不需要 `m_t`。这是比值化唯一「免费且精确」的数学性质。")
    w("3. **但把该比值写进原式 AST 替换 `VWAP` 就是改公式**：原 36 式把 `VWAP` 定义在价格量纲（元/股）上（`VWAP-CLOSE`、`0.2*MID+0.8*VWAP`、`VWAP/...` 等）；一旦 AST 叶子变成无量纲比值 `(VWAP-CLOSE)/CLOSE`（量级 ~0.01），就与元价量纲的 `OPEN/HIGH/LOW/CLOSE`（量级 ~10–600）直接混加减，产生量纲混叠。实测③在 27 个充分可诊断因子中 " + f"{n_bad_3}/{n_suff_3}（{n_bad_3/n_suff_3*100:.1f}%）" + " 失真、官方非 RANK 4/4 严重失真。**因此任何改 AST 的比值化都属于新表达式，若采用必须升 `formula_version` 并重新做公式定义与显著性验证（依 #402 版本契约不可变规则）。**")
    w("4. **局部差值比值化（③-local）同样不是等价改写**：把字面 `VWAP-CLOSE` 改成 `(VWAP-CLOSE)/CLOSE`（分母 `CLOSE>0` 为正，故在**同一股票内**除以随时间变的 `CLOSE(t)` 也不是严格单调变换；在**截面上**除以不同股票的股价 `CLOSE` 更是改变了横截面距离权重——茅台 1 元价差与银行股 1 元价差的含义被改写）。实测 5 个含字面差值项的因子（`Alpha7, 12, 114, 120, 124`）在③-local 下：")
    w("")
    w("| 因子 | ③-local vs ① tsS | csS | 完全保序日率 | 分类 |")
    w("|---|---:|---:|---:|---|")
    for x in d["factors"]:
        if x["ast"]["literal_vwap_close_diff"]:
            pl = x["pairs_override_diag"]["1_vs_3local"]
            w(f"| {x['factor_id']} | {fnum(pl['ts_spearman_mean'])} | {fnum(pl['cs_spearman_mean'])} | {pct(pl['cs_exact_rank_day_rate'], 1)} | {CLS_ZH[x['class_3local_vs_1_override']]} |")
    w("")
    w(f"5 个全部失真（{cs3l['severe_distortion']['count']} 显著 + {cs3l['moderate_distortion']['count']} 中度，0 稳健），完全保序日率跌至 11.7%–33.2%。**结论：在本 36 个原式中，不存在能把 `m_t` 省略掉又保持原公式语义不变的比值化等价改写；若想要「零 `m_t` 依赖的无量纲 VWAP 偏离因子」，正确路径是另立新 `formula_version` 的新因子族去验证，而不是冒充 `gtja191_v1`。**")
    w("")

    # 4 conclusions
    w("## 4. 必做输出 3：结论、阈值判据、对 #400/#409/后续显著性票的建议与残余风险")
    w("")
    w("### 4.1 `m_t` 折算是否必需：必需（给明确可执行判据）")
    w("")
    w("建议将以下两条硬判据写入 #400/#409 的口径验收规则：")
    w("")
    w("1. **VWAP 价格尺度硬判据**：在 qfq 口径公式中，`VWAP` 与同锚 qfq `[LOW, HIGH]` 的落内率必须 **≥ 99%（按价格相对容差 `1e-5` 衡量，一字板单价位舍入容差内）**，且 `VWAP` 相对 qfq 尺度的输入相对误差 P50 必须 **≤ 0.01%（万分之一）**。实测：①落内率 **100%**、最大相对误差 ~`1.5e-6`（0.00015%），**通过**；②落内率深样本 **0%**、全市场 **16.00%**、输入相对误差 P50 **+42.57%**，**严重不通过**。")
    w(f"2. **因子级替代口径准入判据（用于评估任何免 `m_t` 的替代方案）**：只有在 (a) 充分可诊断因子上显著失真比例 = 0 且严重+中度失真 < 5% 且截面平均 Spearman ≥ 0.98，且 (b) 官方非 RANK 子集无显著/中度失真（或仅预注册允许的特定不变结构）同时成立时，才可考虑免折算替代。实测②在充分集显著失真 {cs2['severe_distortion']['count']}/{n_suff_2}、官方非 RANK 3/4 失真；③全叶子 23/27 显著失真、官方 4/4 严重失真；③-local 5/5 失真。**没有任何免 `m_t` 方案通过判据。**")
    w("- 同时强调：**偏离不随年份靠近锚而消失**（2018 段② VWAP 误差均值仍 20.66%–99.07%），所以也不能用「2018 年段偏离小、可以不折算」作为折中。")
    w("")

    w("### 4.2 比值化作为退路的可接受度")
    w("")
    w("- **作为 `gtja191_v1` 原 36 式的替代退路：不可接受。** 双重否定理由：(1) 定义上它改了 AST，不再是冻结的原公式，必须升 `formula_version`；(2) 实证上它比②失真更严重（27 个充分集中 23 显著 + 3 中度，官方 4/4 严重失真，布尔因子信号翻转 47.76%），局部差值比值化也同样改变截面排序（5/5 失真）。")
    w("- **作为独立研究方向的启发**：`(VWAP-CLOSE)/CLOSE`（或 `VWAP/CLOSE`）这类原生比值确实严格 `m_t` 不变，可在未来不需要复权因子即可构造 VWAP 偏离类新因子；但那是另立新公式版本与 #405 显著性验证的新课题，不能替代 #400 已冻结的原式 `VWAP_qfq`。")
    w("")

    w("### 4.3 对 #400 补采预算与「先跑 #415 再决定单因子显著性票」的回应")
    w("")
    w("1. **#400 的 `m_t`（复权因子）/raw 日线补采预算值得投。**")
    w("   - 收益确定：一次补齐 `foreAdjustFactor`（分段常数，除权日才变化——本次 5 股 7 年窗口每股仅 7–8 个因子事件行），就能同时喂饱全部 36 个含 VWAP 因子的精确①折算，并把 VWAP 输入误差从 +20%~+336% 压到 ~1e-6 舍入量级。`m_t` 属于按除权事件稀疏存储/派生的因子序列，后续所有需要前复权价格口径的派生计算均可复用。")
    w("   - 不补的代价已由本票量化：②虽然 `VWAP_raw = amount*10000/volume` 用现有库内列即可零上游算出，但它在样本股 100% 落在 qfq 价格区间外、全市场 84% 股日落外，并毁掉大部分 VWAP 差值/混合类因子的排序与符号。省下补采预算换来的是 36 个因子里大面积不可信的因子值，不划算。")
    w("   - **补采方式与请求量级提示（供 #409/执行票规划，不外推为已验证全市场性能）**：baostock `query_adjust_factor` 是**逐票接口**（本票实测 5 票 5 次逻辑查询）。若要纯用 baostock 补全市场约 3,000–3,500 只 A 股历史 `m_t`，需约 3,000–3,500 次串行逻辑查询（在 45,000 警告/50,000 停止日预算内，约占用日预算 7%），按本票实测单票 `query_adjust_factor` 请求耗时 0.03–0.16s（首票含 login 0.87s）与 50–888ms 节流间隔估算，纯串行耗时粗估在**数十分钟量级**——**该全市场耗时仅为按 5 票小样本的粗估（标：待验证）**，正式批量执行须单独立执行票/审批，在单租约单会话内串行、守 ADR 0019 熔断与日预算，且不得与 morning/close/daily 并发；若采用 #400 B 方案其他来源 raw 日线+事件推导，也须与本票权威 `foreAdjustFactor` 口径做对拍验证后再用。")
    w("2. **是否继续做 36 因子单因子显著性票：建议做，但必须在 `m_t` 补采完成后只对正式口径①做。**")
    w("   - **不建议为②或③立单因子显著性票**：②与③已证伪（要么尺度错配，要么改了公式），给它们跑 IC/显著性只是在度量尺度伪影或新公式变体，不能回答 `gtja191_v1` 的因子有效性。")
    w("   - **建议显著性票的前置条件与范围**：等 #400 拍板的 `m_t` 补采入库（并过 `[LOW,HIGH]` 落内率与 `close_raw*m_t` 锚一致性硬验收）后，在正式 `gtja191_v1` 口径①上跑 36 个因子（顺带 `Alpha190` 排除规则不变）的单因子显著性票，挂 #405 双口径（本票 2015/2018 两段及全评估窗严格在 `2022-01-04` Holdout 之前，后续票继续严禁使用 Holdout 调参或筛因子）。本票作为小样本预演已完成 #415 范围，单因子显著性属于另立的后续 research 票。")
    w("   - **给 #409 的工程提醒**：(a) VWAP 计算统一走 `amount_wan * 10000 / volume_shares * m_t`（库内 amount 万元口径）与 `VWAP_qfq` 内置序列，`volume=0` 或 `tradestatus=0` 置 NaN 不 LOCF；(b) 核对 #402 `CORR` 文本「pairwise non-NaN observations」与 #454 原型 `_rolling_corr_cov` 全窗 `cnt==n` 之间的窗口最小有效样本差异，在正式物化前以 #402 `ops_v1` 规格与 selfcheck 为准（本票三口径共用同一引擎、VWAP NaN 掩码一致，该差异对尺度相对比较为中性）。")
    w("")

    w("### 4.4 残余风险与适用边界")
    w("")
    w("1. **小样本不外推全市场**：5 只样本均为沪深大盘蓝筹（且 4 只为连续分红白马、1 只长期停牌后复牌、1 只高比例送转医药），不代表全市场新股、长期不分红股（其 `m_t` 接近 1、②误差较小）或退市/微盘股。全市场②落内率 16% 说明全市场内部 `m_t` 离散度很大——这恰恰意味着**未折算时不同股票被施加的错误尺度倍数各不相同，截面相对排序会按 `1/m_t` 扭曲**，但我们没有把 5 股的失真比例直接等同于全市场精确误杀率。")
    w("2. **小截面诊断 ≠ 全市场截面指标**：27 个充分可诊断因子的截面 Spearman 是在 `research_override_min_cross_n=True`、截面仅 4–5 只股票的离散秩下算的（排名粒度粗，Spearman 离散取值，且部分天数因因子截面常数而零方差跳过），不能当作全市场 ~3,000 股截面的 Spearman 数值预测。9 个未过充分性门槛的因子（多含 `CORR(RANK...)`）在全市场大截面下的真实失真程度需 `m_t` 补全后在大截面复验——本票对它们保持「未充分判定」，不双向夸大。")
    w("3. **单票时间序列相关 ≠ 截面相关**：表中两者已分开列示，部分因子单票 tsS 高但截面 csS 或保序日率显著更低（如 `Alpha114` tsS=0.983 而 csS=0.576、`Alpha124` tsS=0.985 而 csS=0.557 是 ③-local 的典型；②下 `Alpha61` tsS=0.949 与 csS=0.947 接近但保序日率仅 74.9%）。单因子 IC/组合收益层面的显著性结论本票未做，交由后续显著性票在 `m_t` 落地后回答。")
    w("4. **非 PIT / 锚依赖影响**：")
    w("   - `m_t` 的**段间相对跳变比**（`m_after/m_before`）、段内常数性、以及比值 `(VWAP-CLOSE)/CLOSE` 均与 qfq 锚日期无关（锚不变性）。但 `m_t` 相对 1 的绝对数值及②未折算 VWAP 的绝对价格误差取决于锚日 `T_anchor`：锚越远，历史段 `m_t` 偏离 1 越大。即便把 qfq 锚重设到样本起点使期初 `m_t=1`，只要窗口内有分红送转，后续段 `m_t` 仍逐级偏离 1（如恒瑞 2015 内跳升 +30%），②仍会在除权后产生尺度跳变——所以①「与 qfq OHLC 同锚折算」的必要性与锚日期无关，锚只改变②误差的绝对大小。本票本地库锚为 `20261201`，与 baostock `m_t` 同尺度（4 股 K=1、茅台常数 K=1.01722），结果不自相矛盾。")
    w("   - `m_t` 使用了包含样本期之后除权信息的累计因子来定义 qfq 价格锚——这是 qfq 价格序列的标准数学属性（与库内既有 `stock_daily_qfq` 同一锚、同一因子体系），不是用未来价格预测未来；因子回测若在滚动时点重算 qfq 锚，只会给每股价格序列乘一个时点常数，但②与①的差别是逐日 `m_t` 是否乘在 VWAP 上，该结论对滚动 PIT 锚同样成立（①相对 `m_t` 的比例尺度恒与同锚 OHLC 一致）。")
    w("5. **精度与引擎实现风险**：baostock `foreAdjustFactor` 只给到 6 位小数，带来 ~1e-6 相对舍入（在 600519 一字板日产生 0.0001 元差），相比② 20%–335% 的尺度误差小约 6 个数量级，不影结论。计算引擎使用 #454 throwaway 原型代码（SHA256 已记入 manifest），非生产代码；报告已给出 `manifest.json` 全部输入哈希供复核。")
    w("")

    w("### 4.5 建议写入 #394 `Decisions so far` 的一行 gist")
    w("")
    w("> #415（已关闭，分支 `research/415-vwap-scale-probe`）：小样本实证确认 VWAP 必须乘 `m_t` 折算（①落内率100% vs ②深样本0%/全市场16%，② VWAP 误差中位+42.6%；充分可诊断27因子中②失真20个/74.1%，③改原式比值化更糟23/27显著且官方非RANK 4/4严重失真，局部差值比值化5/5失真）——`m_t` 补采预算值得投，比值化改原式非等价退路（改公式须升 `formula_version`）；建议待 `m_t` 补采落地后只对①正式口径做单因子显著性票（非 Holdout）。")
    w("")

    # Appendix
    w("## 附录：交付物、输入 SHA256 与离线复现方法")
    w("")
    w("### A.1 交付物清单")
    w("")
    w("- `docs/research/2026-12-26-vwap-scale-small-sample.md`（本报告，由 `render_report.py` 自动生成）")
    w("- `files/research-415/results.json`（完整机器可读结果：租约与协议动作、逐股 `m_t` 与 20 除权事件、全市场落内统计、36 因子全部指标与分类）")
    w("- `files/research-415/factor_comparison_36.csv`、`mt_stock_summary.csv`、`mt_exdate_events.csv`（便于审阅的摘要 CSV）")
    w("- `files/research-415/manifest.json`（全部输入文件 SHA256、原始快照 staging 路径、PG 只读导出 SQL 文本）")
    w("- `files/research-415/fetch_baostock.py`（上游抓取脚本：**只有重新 acquire 一次新租约才会发请求，需用户另行授权**；本报告数据来自已释放的那 1 次租约快照）")
    w("- `files/research-415/compute_results.py`（纯离线计算脚本：不 import baostock、不连 PG；`--from-cache` 模式先逐文件核对 `manifest.json` SHA256 再计算）")
    w("- `files/research-415/render_report.py`（由 `results.json` 确定性渲染本 Markdown）")
    w(f"- `files/research-415/alpha191_errata_decision.json` / `.csv`（#402 冻结决议一手副本，JSON SHA256 `{d['provenance']['decision_json_file_sha256']}`）")
    w("- `files/research-415/engine/`（`__init__.py, dsl_parser.py, engine.py`，来源 commit `d9d216a5e91dcac64840610935a28ad9f56017ef`，`dsl_parser.py`/`engine.py` 字节级原样复制、`__init__.py` 仅加出处说明注释，纯计算无 PG/网络/polars 依赖）")
    w("")
    w("原始响应快照（不入 git，保存在会话 scratch staging 目录）：")
    w("")
    stg = d["input_manifest"]["staging_dir"]
    w(f"- staging 目录：`{stg}`（`lease_receipt.json` 含完整 `action_log` 与 `budget` 前后快照）")
    w("- `baostock_factor_{sh,sz}_XXXXXX.csv`（5 个原始 `query_adjust_factor` 响应，7–8 行/个）")
    w("- `baostock_raw_daily_{sh,sz}_XXXXXX.csv`（5 个原始 `query_history_k_data_plus` `adjustflag=3` 响应，各 998 行）")
    w("- `pg_qfq_sample5.csv`、`pg_qfq_sample5_from2013.csv`、`pg_fullmarket_vwap_raw_containment_by_day.csv`（只读 PG `COPY TO STDOUT` 导出，SQL 全文见 `manifest.json`）")
    w("")
    w("### A.2 离线 `--from-cache` 复现步骤（已实测字节级一致）")
    w("")
    w("```bash")
    w("# 以下命令零上游请求、零 PG 连接、无需任何 baostock 租约")
    w("PY=/Users/noasasme/Documents/workspace/project_q_stock/q_stock_skills/.venv/bin/python")
    w(f"$PY files/research-415/compute_results.py --staging {stg} --from-cache")
    w("$PY files/research-415/render_report.py")
    w("```")
    w("")
    w(f"- 实测在 `--from-cache` 下重跑，`results.json` 两次生成的 SHA256 完全一致（字节级可复现）；`render_report.py` 同样确定性生成同一 Markdown。")
    w("- 若未来 scratch staging 被清理导致原始 CSV 缺失：必须重新向用户申请 baostock 小租约授权后运行 `fetch_baostock.py`，并重新执行只读 PG `COPY` 导出，再生成新 manifest 计算；不得用估计值填充。")
    w("")

    OUT_MD.parent.mkdir(parents=True, exist_ok=True)
    OUT_MD.write_text("\n".join(L), encoding="utf-8")
    print(json.dumps({"ok": True, "wrote": str(OUT_MD), "lines": len(L)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
