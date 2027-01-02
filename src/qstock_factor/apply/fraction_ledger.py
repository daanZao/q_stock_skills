"""纯 Python 标准库（`fractions.Fraction` / `decimal.Decimal`）独立滑点-费率不动点账本与逐日复核。

设计铁律（T9 #471 / Spec §5.5）：
- 本模块**只导入标准库**，不导入 `qstock_factor` 的任何计算模块，不依赖 numpy/pandas/PG/网络；
- 用于回测引擎同进程之外的独立交叉核验（`audit.py` 与验收测试直接调用），与生产浮点账本代码路径相互独立；
- 定账不做非零残差手工抹零：`cash` 直接取迭代给出的 `cash_new`，账本闭合残差以精确 `Fraction` 报告。
"""
from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from fractions import Fraction
from typing import Any

FractionLike = Fraction | Decimal | int | float | str


def _frac(x: FractionLike) -> Fraction:
    if isinstance(x, Fraction):
        return x
    if isinstance(x, Decimal):
        return Fraction(x)
    return Fraction(Decimal(str(x)))


def _dec(x: Any) -> Decimal:
    if isinstance(x, Decimal):
        return x
    if isinstance(x, Fraction):
        return Decimal(x.numerator) / Decimal(x.denominator)
    return Decimal(str(x))


def fill_prices_one(
    open_raw: FractionLike,
    limit_up_raw: FractionLike | None,
    limit_down_raw: FractionLike | None,
    s_buy: FractionLike,
    s_sell: FractionLike,
    m_common: FractionLike,
) -> tuple[Fraction, Fraction]:
    """按 Spec §5.5 计算单只股票 qfq 尺度买入/卖出成交价（含涨停封顶、跌停封底与复权乘数折算）。"""
    o = _frac(open_raw)
    sb = _frac(s_buy)
    ss = _frac(s_sell)
    m = _frac(m_common)
    pb_raw = o * (1 + sb)
    if limit_up_raw is not None:
        lup = _frac(limit_up_raw)
        if lup > 0:
            pb_raw = min(pb_raw, lup)
    ps_raw = o * (1 - ss)
    if limit_down_raw is not None:
        ldn = _frac(limit_down_raw)
        if ldn > 0:
            ps_raw = max(ps_raw, ldn)
    return pb_raw * m, ps_raw * m


def compute_fixed_point_fill(
    *,
    cash_prev: FractionLike,
    v_fixed_val: FractionLike,
    target_weights_pool: Mapping[str, FractionLike],
    pos_pre_qfq: Mapping[str, FractionLike],
    p_open_ref_qfq: Mapping[str, FractionLike],
    p_buy_qfq: Mapping[str, FractionLike],
    p_sell_qfq: Mapping[str, FractionLike],
    f_buy: FractionLike,
    f_sell: FractionLike,
    tol: FractionLike = Fraction(1, 10**12),
    max_iter: int = 20,
) -> dict[str, Any]:
    """Spec §5.5 精确不动点成交账本（全程 `Fraction` 精确运算）。

    返回 `converged` 与整数 `ledger_iterations`、`abs_cash_residual`（`|cash_new|`）、
    定账 `q_new`（qfq 尺度数量）、`cash`（等于 `cash_new`，不抹零）、`cash_closure_residual`
    （精确 `Fraction(0)`）及买卖腿名义值、纯费用与滑点拖累分解。
    """
    cash0 = _frac(cash_prev)
    vf = _frac(v_fixed_val)
    fb = _frac(f_buy)
    fs = _frac(f_sell)
    tol_f = _frac(tol)
    codes = sorted(set(target_weights_pool) | set(pos_pre_qfq) | set(p_open_ref_qfq))
    # 仅纳入有目标权重或现有持仓的池内代码（价格必须非空且为正）
    codes = [c for c in codes if c in p_open_ref_qfq and _frac(p_open_ref_qfq[c]) > 0]
    wv = {c: _frac(target_weights_pool.get(c, 0)) for c in codes}
    sum_wv = sum(wv.values(), Fraction(0))
    var_share = {c: (wv[c] / sum_wv if sum_wv > 0 else Fraction(0)) for c in codes}

    v_cur = {c: _frac(pos_pre_qfq.get(c, 0)) * _frac(p_open_ref_qfq[c]) for c in codes}
    v_pre = cash0 + vf + sum(v_cur.values(), Fraction(0))

    v_guess = v_pre
    v_final = v_pre
    converged = False
    it_done = 0
    last_resid = abs(Fraction(0))

    def _leg_values(v_budget: Fraction) -> tuple[dict[str, Fraction], dict[str, Fraction], dict[str, Fraction], dict[str, Fraction], Fraction, Fraction]:
        budget_for_var = max(Fraction(0), v_budget - vf)
        vd = {c: budget_for_var * var_share[c] for c in codes}
        dvv = {c: vd[c] - v_cur[c] for c in codes}
        bo = {c: max(dvv[c], Fraction(0)) for c in codes}
        so = {c: max(-dvv[c], Fraction(0)) for c in codes}
        bc = sum((bo[c] * _frac(p_buy_qfq[c]) / _frac(p_open_ref_qfq[c]) * (1 + fb) for c in codes), Fraction(0))
        sc = sum((so[c] * _frac(p_sell_qfq[c]) / _frac(p_open_ref_qfq[c]) * (1 - fs) for c in codes), Fraction(0))
        return vd, dvv, bo, so, bc, sc

    for it in range(1, int(max_iter) + 1):
        it_done = it
        _, _, _, _, bc, sc = _leg_values(v_guess)
        cash_candidate = cash0 + sc - bc
        v_next = cash_candidate + sum(_leg_values(v_guess)[0].values(), Fraction(0)) + vf
        # 等价于 Spec |cash_new| < 1e-12（池内 sum_wv>0 时恒等），同时兼容 sum_wv==0 纯锁定分支
        # sum_wv > 0 时 v_next - v_guess 与 cash_candidate 恒等；sum_wv == 0 纯锁定分支对应 |V_next - V_old|
        resid = abs(v_next - v_guess)
        last_resid = resid
        v_final = v_guess
        if resid < tol_f:
            converged = True
            break
        v_guess = v_next

    # Spec §5.5 步骤 3：用最终收敛 V_post_open 重算一次 v_des / dv 并定账（cash = cash_new，不手工抹零）
    v_des, dv, b_open, s_open, b_cash, s_cash = _leg_values(v_final)
    cash = cash0 + s_cash - b_cash
    cash_new = cash
    q_new = {c: v_des[c] / _frac(p_open_ref_qfq[c]) for c in codes}
    pos_val_open = sum(q_new[c] * _frac(p_open_ref_qfq[c]) for c in codes)
    v_post_open = cash + pos_val_open + vf
    # 独立守恒核对：用每股数量变动 q_new - pos_pre 与单股净成交价重算现金流水，交叉核对聚合现金 cash
    cash_ind = cash0
    for c in codes:
        dq_c = q_new[c] - _frac(pos_pre_qfq.get(c, 0))
        pref_c = _frac(p_open_ref_qfq[c])
        if dq_c > 0:
            cash_ind -= (dq_c * pref_c) * (_frac(p_buy_qfq[c]) / pref_c) * (1 + fb)
        elif dq_c < 0:
            cash_ind += (-dq_c * pref_c) * (_frac(p_sell_qfq[c]) / pref_c) * (1 - fs)
    closure_residual = cash - cash_ind

    f_cash = Fraction(0)
    slip_cost = Fraction(0)
    for c in codes:
        dq = q_new[c] - _frac(pos_pre_qfq.get(c, 0))
        p_ref = _frac(p_open_ref_qfq[c])
        if dq > 0:
            f_cash += dq * _frac(p_buy_qfq[c]) * fb
            slip_cost += dq * (_frac(p_buy_qfq[c]) - p_ref)
        elif dq < 0:
            q_sell = -dq
            f_cash += q_sell * _frac(p_sell_qfq[c]) * fs
            slip_cost += q_sell * (p_ref - _frac(p_sell_qfq[c]))

    return {
        "converged": converged,
        "ledger_iterations": it_done,
        "abs_cash_residual": last_resid,
        "cash_unallocated": abs(cash_new),
        "cash_closure_residual": closure_residual,
        "cash": cash,
        "cash_new": cash_new,
        "v_pre": v_pre,
        "v_post_open": v_post_open,
        "v_fixed_val": vf,
        "q_new": q_new,
        "v_des": v_des,
        "dv": dv,
        "b_open": b_open,
        "s_open": s_open,
        "B_cash": b_cash,
        "S_cash": s_cash,
        "F_cash": f_cash,
        "slippage_cost_total": slip_cost,
        "sum_wv": sum_wv,
    }


def reconcile_day_exact(day: Mapping[str, Any]) -> dict[str, Any]:
    """用 `Decimal` 逐笔独立重算单日收盘现金与收盘持仓数量（份额守恒 + 现金守恒 + 核销入账）。"""
    cash = _dec(day["cash_prev"])
    qty_prev = {str(k): _dec(v) for k, v in dict(day.get("qty_prev") or {}).items()}
    qty_close = dict(qty_prev)
    f_buy = _dec(day.get("f_buy", 0))
    f_sell_comm = _dec(day.get("f_sell_comm", 0))
    stamp_tax = _dec(day.get("stamp_tax", 0))

    writeoff_loss_total = Decimal(0)
    cash_recovered_total = Decimal(0)
    for w in day.get("writeoffs") or []:
        code = str(w["stock_code"])
        q_before = _dec(w["qty_before"])
        # 核销前该股必须仍持有相同数量
        if qty_close.get(code, Decimal(0)) != q_before:
            raise ValueError(f"writeoff qty_before mismatch for {code}: {qty_close.get(code)} != {q_before}")
        v_last = _dec(w["v_last"])
        rr = _dec(w["recovery_rate"])
        c_rec = rr * v_last
        cash += c_rec
        cash_recovered_total += c_rec
        writeoff_loss_total += v_last - c_rec
        qty_close[code] = Decimal(0)

    trade_details: list[dict[str, Any]] = []
    fee_total_all = Decimal(0)
    slippage_total_all = Decimal(0)
    for t in day.get("trades") or []:
        code = str(t["stock_code"])
        side = str(t["side"])
        q = _dec(t["qty_qfq_units"])
        p_exec = _dec(t["price_exec"])
        p_ref = _dec(t["price_open_ref"])
        exec_notional = q * p_exec
        ref_notional = q * p_ref
        if side == "buy":
            comm = exec_notional * f_buy
            tax = Decimal(0)
            fee_tot = comm
            cash -= exec_notional + fee_tot
            qty_close[code] = qty_close.get(code, Decimal(0)) + q
            slip = exec_notional - ref_notional
        elif side == "sell":
            comm = exec_notional * f_sell_comm
            tax = exec_notional * stamp_tax
            fee_tot = comm + tax
            cash += exec_notional - fee_tot
            qty_close[code] = qty_close.get(code, Decimal(0)) - q
            slip = ref_notional - exec_notional
        else:
            raise ValueError(f"unknown trade side: {side}")
        fee_total_all += fee_tot
        slippage_total_all += slip
        trade_details.append({
            "stock_code": code,
            "side": side,
            "expected_commission": comm,
            "expected_stamp_tax": tax,
            "expected_fee_total": fee_tot,
            "expected_notional_ref": ref_notional,
            "expected_exec_notional": exec_notional,
            "expected_slippage_cost": slip,
            "delta_qty": q if side == "buy" else -q,
        })

    return {
        "expected_cash_close": cash,
        "expected_qty_close": {k: v for k, v in qty_close.items() if v != 0},
        "cash_recovered_total": cash_recovered_total,
        "writeoff_loss_total": writeoff_loss_total,
        "fee_total": fee_total_all,
        "slippage_cost_total": slippage_total_all,
        "trade_details": trade_details,
    }


def check_recorded_day(
    day: Mapping[str, Any],
    recorded_cash_close: Decimal | float | str,
    recorded_qty_close: Mapping[str, Decimal | float | str],
    *,
    tol_cash: Decimal = Decimal("1e-8"),
    tol_share: Decimal = Decimal("1e-9"),
) -> dict[str, Any]:
    """将落盘账本的当日收盘现金/股数与 `reconcile_day_exact` 独立重算结果对账（残差 `< 1e-8` 元）。"""
    exp = reconcile_day_exact(day)
    cash_res = abs(_dec(recorded_cash_close) - exp["expected_cash_close"])
    all_codes = set(exp["expected_qty_close"]) | {str(k) for k in recorded_qty_close}
    max_share_res = Decimal(0)
    for c in all_codes:
        e_q = exp["expected_qty_close"].get(c, Decimal(0))
        r_q = _dec(recorded_qty_close.get(c, 0))
        d = abs(r_q - e_q)
        max_share_res = max(max_share_res, d)

    max_fee_res = Decimal(0)
    max_slip_res = Decimal(0)
    for rec_t, exp_t in zip(day.get("trades") or [], exp["trade_details"], strict=True):
        if "commission" in rec_t and rec_t["commission"] is not None:
            max_fee_res = max(max_fee_res, abs(_dec(rec_t["commission"]) - exp_t["expected_commission"]))
        if "stamp_tax" in rec_t and rec_t["stamp_tax"] is not None:
            max_fee_res = max(max_fee_res, abs(_dec(rec_t["stamp_tax"]) - exp_t["expected_stamp_tax"]))
        if "fee_total" in rec_t and rec_t["fee_total"] is not None:
            max_fee_res = max(max_fee_res, abs(_dec(rec_t["fee_total"]) - exp_t["expected_fee_total"]))
        if "slippage_cost" in rec_t and rec_t["slippage_cost"] is not None:
            max_slip_res = max(max_slip_res, abs(_dec(rec_t["slippage_cost"]) - exp_t["expected_slippage_cost"]))

    passed = bool(cash_res < tol_cash and max_share_res < tol_share and max_fee_res < tol_cash and max_slip_res < tol_cash)
    return {
        "passed": passed,
        "cash_residual": float(cash_res),
        "max_share_residual": float(max_share_res),
        "max_fee_residual": float(max_fee_res),
        "max_slippage_residual": float(max_slip_res),
        "expected_cash_close": float(exp["expected_cash_close"]),
    }
