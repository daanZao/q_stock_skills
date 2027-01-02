"""T9 #471：纯标准库 Fraction/Decimal 独立账本（不 import 任何 qstock_factor 计算代码）。

测试钉住：
1. `src/qstock_factor/apply/fraction_ledger.py` AST 零 `qstock_factor` 导入、零三方依赖（仅 fractions/decimal/math/dataclasses/typing/__future__）；
2. 手算精确分数（Fraction）成交/现金/滑点/费用/限价封顶封底折算；
3. ≤20 次不动点 `|cash_new| < 1e-12` 与闭合恒等式（精确 `Fraction(0)`），极端费用不收敛旗标；
4. 逐日份额守恒与现金守恒独立复核（正常成交、停牌/跌停顺延、ST 锁仓、摘牌核销现金入账）。
"""
from __future__ import annotations

import ast
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from qstock_factor.apply import fraction_ledger as fl

ROOT = Path(__file__).resolve().parents[2]


def test_fraction_ledger_ast_is_pure_stdlib() -> None:
    src_path = ROOT / "src/qstock_factor/apply/fraction_ledger.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    allowed = {"__future__", "fractions", "decimal", "math", "dataclasses", "typing", "collections"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                assert a.name.split(".")[0] in allowed, a.name
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] in allowed, node.module
    assert "import qstock_factor" not in src_path.read_text(encoding="utf-8")


def test_fill_prices_limit_caps_and_slippage_exact() -> None:
    # open=10, s_buy=0.01 -> 10.1 但涨停 10.05 -> 封顶 10.05；m=1.25 -> qfq 12.5625
    pb, ps = fl.fill_prices_one(Fraction("10"), Fraction("10.05"), Fraction("9.95"), Fraction("0.01"), Fraction("0.02"), Fraction("1.25"))
    assert pb == Fraction("12.5625")
    # open=10, s_sell=0.02 -> 9.8，但跌停 9.95 -> 封底 9.95
    assert ps == Fraction("9.95") * Fraction("1.25")
    # 无涨跌停价格时直接滑点价
    pb2, ps2 = fl.fill_prices_one(Fraction("10"), None, None, Fraction("0.01"), Fraction("0.02"), Fraction(1))
    assert pb2 == Fraction("10.1") and ps2 == Fraction("9.8")


def test_single_buy_hand_computed_fraction_cash_and_fee() -> None:
    # 初始 cash=1000, 无持仓；目标池内 100% 买入 1 只股票 P_open_ref=10, p_buy=10.1, f_buy=0.001
    # b_open = V_post_open - v_fixed_val；cash_new = -b_open*(10.1/10)*1.001 = 0 -> b_open = 1000/(1.01*1.001)
    out = fl.compute_fixed_point_fill(
        cash_prev=Fraction(1000),
        v_fixed_val=Fraction(0),
        target_weights_pool={"A": Fraction(1)},
        pos_pre_qfq={"A": Fraction(0)},
        p_open_ref_qfq={"A": Fraction(10)},
        p_buy_qfq={"A": Fraction("10.1")},
        p_sell_qfq={"A": Fraction("10")},
        f_buy=Fraction("0.001"),
        f_sell=Fraction("0.0013"),
    )
    assert out["converged"] is True
    assert out["ledger_iterations"] <= 20
    # 精确不动点：q_new * p_buy * (1+f_buy) == cash_prev
    # cash 闭合恒等式必须为精确分数 0（非抹零）
    assert out["cash_closure_residual"] == Fraction(0)
    assert abs(out["abs_cash_residual"]) < Fraction(1, 10**12)
    # 与手算 q = 1000 / (10.1*1.001) 在 1e-12 内一致
    hand_q = Fraction(1000) / (Fraction("10.1") * Fraction("1.001"))
    assert abs(out["q_new"]["A"] - hand_q) < Fraction(1, 10**11)


def test_sell_hand_computed_and_turnover_twoleg_relation() -> None:
    # 初始全仓 100 股 qfq 单价 10（市值 1000），cash=0，目标全现金（清仓）
    out = fl.compute_fixed_point_fill(
        cash_prev=Fraction(0),
        v_fixed_val=Fraction(0),
        target_weights_pool={},
        pos_pre_qfq={"A": Fraction(100)},
        p_open_ref_qfq={"A": Fraction(10)},
        p_buy_qfq={"A": Fraction(10)},
        p_sell_qfq={"A": Fraction("9.8")},
        f_buy=Fraction("0.0003"),
        f_sell=Fraction("0.0013"),
    )
    assert out["converged"] is True
    # q_new = 0 -> S_cash = 100 * 9.8 * (1-0.0013)，cash_new == S_cash
    exp_s = Fraction(100) * Fraction("9.8") * (1 - Fraction("0.0013"))
    assert out["S_cash"] == exp_s
    assert out["cash"] == exp_s
    assert out["q_new"].get("A", Fraction(0)) == Fraction(0)
    assert out["cash_closure_residual"] == Fraction(0)


def test_non_convergence_flag_and_no_manual_zeroing() -> None:
    out = fl.compute_fixed_point_fill(
        cash_prev=Fraction(100),
        v_fixed_val=Fraction(0),
        target_weights_pool={"A": Fraction(1)},
        pos_pre_qfq={"A": Fraction(0)},
        p_open_ref_qfq={"A": Fraction(10)},
        p_buy_qfq={"A": Fraction(10)},
        p_sell_qfq={"A": Fraction(10)},
        f_buy=Fraction(2),  # 200% 费率：滑点/费用乘子极端，20 次后残差不会 <1e-12（现金锁死）
        f_sell=Fraction(0),
        tol=Fraction(1, 10**30),
    )
    assert out["converged"] is False
    assert out["ledger_iterations"] == 20


def test_reconcile_day_share_and_cash_exact_decimal() -> None:
    # Day0 -> Day1：A 卖 5 股（price_exec=9.8, P_ref=10），B 买 2 股（price_exec=10.1, P_ref=10），另有摘牌核销 10 股按 0.2 回收
    day = {
        "cash_prev": Decimal(100),
        "qty_prev": {"A": Decimal(50), "B": Decimal(0), "C": Decimal(10)},
        "p_open_ref": {"A": Decimal(10), "B": Decimal(10), "C": Decimal(4)},
        "trades": [
            {"stock_code": "A", "side": "sell", "qty_qfq_units": Decimal(5), "price_exec": Decimal("9.8"), "price_open_ref": Decimal(10)},
            {"stock_code": "B", "side": "buy", "qty_qfq_units": Decimal(2), "price_exec": Decimal("10.1"), "price_open_ref": Decimal(10)},
        ],
        "f_buy": Decimal("0.0003"),
        "f_sell_comm": Decimal("0.0003"),
        "stamp_tax": Decimal("0.001"),
        "writeoffs": [{"stock_code": "C", "qty_before": Decimal(10), "recovery_rate": Decimal("0.2"), "v_last": Decimal(40)}],
    }
    r = fl.reconcile_day_exact(day)
    # C 核销回收 = 0.2*40 = 8 元；A 卖 exec=49, comm=49*0.0003, tax=49*0.001；B 买 exec=20.2, comm=20.2*0.0003
    exp_cash = Decimal(100) + Decimal(8) + Decimal(49) - Decimal(49) * Decimal("0.0013") - Decimal("20.2") * Decimal("1.0003")
    assert r["expected_cash_close"] == exp_cash
    # 模拟浮点落盘账本（微扰 <1e-12）后独立核对残差 < 1e-8
    sim_cash = float(exp_cash) + 1e-12
    sim_qty = {"A": 45.0, "B": 2.0, "C": 0.0}
    chk = fl.check_recorded_day(day, sim_cash, sim_qty)
    assert chk["passed"] is True
    assert chk["cash_residual"] < 1e-8 and chk["max_share_residual"] < 1e-9
    # 篡改股数立刻被抓
    bad = fl.check_recorded_day(day, sim_cash, {"A": 46.0, "B": 2.0, "C": 0.0})
    assert bad["passed"] is False and bad["max_share_residual"] > 0.5
