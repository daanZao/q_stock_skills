"""`gtja191_v1` 不可变公式注册表与冻结哈希校验（Spec #459 §3.3，ADR 0041）。"""
from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from .. import constants, resources
from .ast_parser import (
    ALLOWED_IDS,
    AstNode,
    canonical_expr,
    contains_function_call,
    expand_macros,
    has_identifier,
    iter_nodes,
    lookback_slots,
    parse_formula,
)


class RegistryValidationError(ValueError):
    """冻结公式/哈希不一致或 `formula_version` 绑定冲突。"""


@dataclass(frozen=True, slots=True)
class FormulaDefinition:
    factor_id: str
    num: int
    canonical_string: str
    definition_hash: str
    ast: AstNode
    expanded_ast: AstNode
    lookback: int


class FormulaRegistry:
    """加载即全量核验 191 规范式、`definition_hash`、`formula_set_hash` 与 AST 往返的只读注册表。"""

    def __init__(
        self,
        *,
        canonical_doc: Mapping[str, Any] | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        canon = resources.load_canonical_formulas() if canonical_doc is None else dict(canonical_doc)
        pay = resources.load_formula_set_payload() if payload is None else dict(payload)

        # 1. formula_set_hash 对 10 键载荷 canonical JSON SHA 重算相等
        recomputed_set_hash = constants.canonical_sha256(pay)
        if recomputed_set_hash != constants.GTJA191_FORMULA_SET_HASH:
            raise RegistryValidationError(
                f"formula_set_hash 重算不符：{recomputed_set_hash} != {constants.GTJA191_FORMULA_SET_HASH}"
            )
        if pay.get("op_semantics_version") != constants.OP_SEMANTICS_VERSION:
            raise RegistryValidationError("formula_set_payload op_semantics_version 必须为 ops_v1")
        if canon.get("formula_version") != constants.FORMULA_VERSION:
            raise RegistryValidationError("canonical 文档 formula_version 必须为 gtja191_v1")
        if canon.get("formula_set_hash") != recomputed_set_hash:
            raise RegistryValidationError("canonical 文档 formula_set_hash 与 payload 不符")

        macro_defs = pay.get("macro_definitions")
        op_cfg = pay.get("operator_config")
        if not isinstance(macro_defs, dict) or not isinstance(op_cfg, dict):
            raise RegistryValidationError("payload 缺 macro_definitions / operator_config")
        frozen_cfg = resources.load_frozen_config()
        if op_cfg != frozen_cfg.get("operator_config"):
            raise RegistryValidationError("payload operator_config 与 frozen_config 不一致")

        rows = canon.get("factors")
        payload_defs = pay.get("factor_definitions")
        if not isinstance(rows, list) or not isinstance(payload_defs, list):
            raise RegistryValidationError("factors / factor_definitions 必须为列表")
        if len(rows) != 191 or len(payload_defs) != 191 or canon.get("count") != 191:
            raise RegistryValidationError("gtja191_v1 必须恰含 191 条因子定义")

        payload_by_id = {}
        for pd in payload_defs:
            fid = pd["factor_id"]
            if fid in payload_by_id:
                raise RegistryValidationError(f"payload 因子重复: {fid}")
            payload_by_id[fid] = pd["definition_hash"]

        items: list[FormulaDefinition] = []
        seen_nums: set[int] = set()
        for row, pd in zip(rows, payload_defs):
            fid = row.get("factor_id")
            num = row.get("num")
            if not isinstance(fid, str) or fid != f"Alpha{num}" or not isinstance(num, int) or not (1 <= num <= 191):
                raise RegistryValidationError(f"非法 factor_id/num: {fid!r}/{num!r}")
            if num in seen_nums or fid not in payload_by_id:
                raise RegistryValidationError(f"因子编号重复或 payload 顺序异常: {fid}")
            expected_num = len(items) + 1
            if num != expected_num or pd.get("factor_id") != fid:
                raise RegistryValidationError(f"因子顺序非数字升序 1..191: 位置 {expected_num} 实得 {fid}")
            seen_nums.add(num)

            text = row.get("canonical_string")
            if not isinstance(text, str):
                raise RegistryValidationError(f"{fid} canonical_string 缺失")
            actual_def_hash = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
            if row.get("definition_hash") != actual_def_hash or pd["definition_hash"] != actual_def_hash:
                raise RegistryValidationError(f"{fid} definition_hash 与 canonical_string 重算不符")
            try:
                ast = parse_formula(text)
            except Exception as exc:
                raise RegistryValidationError(f"{fid} AST 解析失败: {exc}") from exc
            if canonical_expr(ast) != text:
                raise RegistryValidationError(f"{fid} canonical 往返不一致")
            bad_ids = {n[1] for n in iter_nodes(ast) if n[0] == "id"} - ALLOWED_IDS
            if bad_ids:
                raise RegistryValidationError(f"{fid} 含非冻结内置标识符: {sorted(bad_ids)}")
            expanded = expand_macros(ast, macro_defs)
            items.append(
                FormulaDefinition(
                    factor_id=fid,
                    num=num,
                    canonical_string=text,
                    definition_hash=actual_def_hash,
                    ast=ast,
                    expanded_ast=expanded,
                    lookback=lookback_slots(expanded),
                )
            )

        self._items: tuple[FormulaDefinition, ...] = tuple(items)
        self._by_num: dict[int, FormulaDefinition] = {f.num: f for f in self._items}
        self._by_id: dict[str, FormulaDefinition] = {f.factor_id: f for f in self._items}
        self.formula_version: str = constants.FORMULA_VERSION
        self.formula_set_hash: str = recomputed_set_hash
        self.op_semantics_version: str = constants.OP_SEMANTICS_VERSION

        self.delta_factor_nums: frozenset[int] = frozenset(
            f.num for f in self._items if contains_function_call(f.expanded_ast, "DELTA")
        )
        self.self_factor_nums: frozenset[int] = frozenset(
            f.num for f in self._items if has_identifier(f.expanded_ast, "SELF")
        )
        self.filter_factor_nums: frozenset[int] = frozenset(
            f.num for f in self._items if contains_function_call(f.expanded_ast, "FILTER")
        )
        max_lookback = max(f.lookback for f in self._items)
        if max_lookback != constants.MAX_LOOKBACK_L:
            raise RegistryValidationError(f"结构 L_max 必须为 252，实测 {max_lookback}")

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[FormulaDefinition]:
        return iter(self._items)

    def __contains__(self, factor_id: object) -> bool:
        return factor_id in self._by_id

    @property
    def factor_ids(self) -> tuple[str, ...]:
        return tuple(f.factor_id for f in self._items)

    def by_num(self, num: int) -> FormulaDefinition:
        return self._by_num[int(num)]

    def by_id(self, factor_id: str) -> FormulaDefinition:
        try:
            return self._by_id[factor_id]
        except KeyError as exc:
            raise RegistryValidationError(f"因子不在 gtja191_v1 注册表: {factor_id}") from exc

    def resolve(self, key: str | int) -> FormulaDefinition:
        return self.by_num(key) if isinstance(key, int) else self.by_id(str(key))


_DEFAULT_REGISTRY: FormulaRegistry | None = None


def default_formula_registry() -> FormulaRegistry:
    """进程内共享的默认已校验注册表实例（首次调用时全量哈希与 AST 往返核验）。"""
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = FormulaRegistry()
    return _DEFAULT_REGISTRY


def assert_version_hash_binding(
    known: Mapping[str, str],
    formula_version: str,
    formula_set_hash: str,
) -> None:
    """强制 `formula_version ↔ formula_set_hash` 不可变绑定（同标签不同哈希即拒绝）。"""
    bound = known.get(formula_version)
    if bound is not None and bound != formula_set_hash:
        raise RegistryValidationError(
            f"formula_version={formula_version} 已绑定 {bound}，拒绝映射到 {formula_set_hash}"
        )
