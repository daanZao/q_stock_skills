"""因子域纯常量与 canonical JSON 哈希工具（无 IO、无第三方依赖）。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

INDUSTRY_39: list[str] = [
    "110000", "210000", "220000", "230000", "240000", "250000", "260000", "270000", "280000",
    "310000", "320000", "330000", "340000", "350000", "360000", "370000",
    "410000", "420000", "430000", "440000", "450000", "460000", "470000", "480000", "490000",
    "510000", "610000", "620000", "630000", "640000", "650000",
    "710000", "720000", "730000", "740000", "750000", "760000", "770000", "UNKNOWN",
]
STYLE_9: list[str] = [
    "Beta", "Momentum", "Size", "Earnings_Yield", "Volatility", "Growth", "Value", "Leverage", "Liquidity",
]

GTJA191_FORMULA_SET_HASH = "sha256:9c7ff72b8d09c61914092e32750ae2f732138dbcc35fbf0cd5519a8b9eae9682"
FROZEN_OPERATOR_CONFIG_CANONICAL_SHA256 = "5e09a2e259a079c1ca46f706137a284ab25785dca06ca5c2b5fc818ba60859f4"
FROZEN_RECURSION_CONFIG_CANONICAL_SHA256 = "31e34be6ad888ac83c7c4696d7193b7169a5292a782365960043755a18128b70"

FORMULA_VERSION = "gtja191_v1"
OP_SEMANTICS_VERSION = "ops_v1"
PRICE_SCALE_POLICY_VERSION = "input_base_400_v1"
RISK_MODEL_AVAIL = "cne5_avail_report14_v1"
RISK_MODEL_FULL = "cne5_full_official_v1"
UNIVERSE_RULE_VERSION = "hs_a_non_st_bj_excl_pit_sw_v1"

DEV_REPRO_WINDOW = {"start": "2012-01-04", "end": "2017-04-28"}
SELECTION_WINDOW = {"start": "2017-05-02", "end": "2021-12-31"}
HOLDOUT_START = "2022-01-04"
HOLDOUT_END = "2026-12-25"

# 含精确 AST 函数节点 `DELTA(` 的 27 个因子（Spec C6/§3.4，非字符串子串匹配 DELAY）。
DELTA_FACTOR_NUMS: frozenset[int] = frozenset(
    {
        1, 2, 6, 7, 8, 17, 25, 35, 38, 39, 41, 44, 45, 61, 85, 87, 92, 98, 104,
        125, 131, 136, 138, 142, 156, 157, 180,
    }
)
# Alpha 因子全局结构最大预热偏移 L_max = 252（含 t 共 253 根 bar，锚定 2010-12-22）。
MAX_LOOKBACK_L = 252

SCHEMA_FILES: dict[str, str] = {
    "manifest": "factor-set-manifest-v1.schema.json",
    "strategy_params": "strategy-params-v1.schema.json",
    "gate_snapshot": "local-screen-abs-ir-gate-snapshot-v1.schema.json",
    "metrics": "factor-research-report-v2.schema.json",
}


def canonical_bytes(obj: Any) -> bytes:
    return json.dumps(
        obj,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def canonical_sha256_hex(obj: Any) -> str:
    return hashlib.sha256(canonical_bytes(obj)).hexdigest()


def canonical_sha256(obj: Any) -> str:
    return "sha256:" + canonical_sha256_hex(obj)

ENGINE_VERSION = "ops_v1_compute_factors_v1"
