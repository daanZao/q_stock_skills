"""GTJA191 DSL 递归下降解析器、canonical 序列化器与 AST 工具（Spec #459 §3.2–3.3）。

AST 用不可变 tuple 表示，与 #402 参考解析器节点形状一致：
- `("num", "<规范化十进制文本>")`
- `("id", "<大写标识符>")`
- `("call", "<函数名>", (arg1, ...))`
- `("un", "+" | "-", child)`
- `("bin", op, left, right)`
- `("tern", cond, true_branch, false_branch)`

严禁 Python `eval` / `exec`；优先级与右结合规则严格按 #402 `G-BOOL`：
`?:` < `||` < `&` < `==`/`!=` < 比较 < `+ -` < `* /` < 一元正负 < `^`（右结合）。
"""
from __future__ import annotations

import unicodedata
from collections.abc import Iterator, Mapping
from typing import Any

AstNode = tuple[Any, ...]

FULLWIDTH_EXTRA = {
    "–": "-", "—": "-", "−": "-",
}

ALIAS_FUNC = {"SMEAN": "SMA", "MA": "MEAN", "DELAT": "DELTA"}
ALIAS_ID = {
    "VOL": "VOLUME", "L": "LOW", "HGIH": "HIGH",
    "BANCHMARKINDEXCLOSE": "BENCH_CLOSE", "BANCHMARKINDEXOPEN": "BENCH_OPEN",
    "MKE": "MKT",
}
ALIAS_BIN = {"=": "==", "&&": "&", "./": "/", ".*": "*"}

ALLOWED_IDS = frozenset({
    "OPEN", "HIGH", "LOW", "CLOSE", "VWAP", "VOLUME", "AMOUNT", "RET",
    "BENCH_CLOSE", "BENCH_OPEN", "MKT", "SMB", "HML", "SELF",
    "DTM", "DBM", "TR", "HD", "LD",
})

FIXED_ARITY: dict[str, tuple[int, ...]] = {
    "ABS": (1,), "CORR": (3,), "COUNT": (2,), "COVIANCE": (3,),
    "DECAYLINEAR": (2,), "DELAY": (2,), "DELTA": (2,), "FILTER": (2,),
    "HIGHDAY": (2,), "LOG": (1,), "LOWDAY": (2,), "MAX": (2,), "MEAN": (2,),
    "MIN": (2,), "PROD": (2,), "RANK": (1,), "REGBETA": (3,),
    "SEQUENCE": (1,), "SIGN": (1,), "SMA": (3,), "STD": (2,), "SUM": (2,),
    "SUMIF": (3,), "TSMAX": (2,), "TSMIN": (2,), "TSRANK": (2,), "WMA": (2,),
}
VARIADIC_FUNCTIONS = frozenset({"REGRESI"})
IMPORT_ONLY_FUNCTIONS = frozenset({"SUMAC"})

PREC: dict[Any, int] = {
    "?": 1, "||": 2, "&": 3, "==": 4, "!=": 4,
    "<": 5, "<=": 5, ">": 5, ">=": 5, "+": 6, "-": 6, "*": 7, "/": 7,
    "UN": 8, "^": 9, "ATOM": 10,
}
RIGHT_ASSOC = frozenset({"?", "^"})

# 数字 token 正则等价字符集
_NUM_START = set("0123456789.")


class ParseError(ValueError):
    """公式语法、标识符或元数（arity）不合法。"""


def normalize_number(text: str) -> str:
    value: int | float = float(text) if any(ch in text for ch in ".eE") else int(text)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return repr(value)
    return str(value)


def _is_number_token(text: str) -> bool:
    try:
        float(text)
        return any(ch in text for ch in _NUM_START)
    except ValueError:
        return False


class _Tokenizer:
    def __init__(self, text: str, apply_aliases: bool) -> None:
        cleaned = unicodedata.normalize("NFKC", text.strip().rstrip(";"))
        self.tokens: list[tuple[str, str]] = []
        i = 0
        n = len(cleaned)
        apply_id_alias = apply_aliases
        while i < n:
            ch = cleaned[i]
            if ch.isspace():
                i += 1
                continue
            # 双字符运算符优先
            two = cleaned[i : i + 2]
            if two in {"<=", ">=", "==", "!=", "&&", "||", ".*", "./"}:
                op = ALIAS_BIN.get(two, two) if apply_aliases else two
                self.tokens.append(("op", op))
                i += 2
                continue
            if ch in "+-*/^<>?:(),=&":
                op = ALIAS_BIN.get(ch, ch) if apply_aliases else ch
                self.tokens.append(("op", op))
                i += 1
                continue
            if ch.isdigit() or (ch == "." and i + 1 < n and cleaned[i + 1].isdigit()):
                j = i + 1
                while j < n and cleaned[j] in "0123456789.eE":
                    # 允许科学计数法符号紧跟 e/E
                    if cleaned[j] in "eE" and j + 1 < n and cleaned[j + 1] in "+-":
                        j += 2
                    else:
                        j += 1
                raw_num = cleaned[i:j]
                if not _is_number_token(raw_num):
                    raise ParseError(f"非法数字字面量 {raw_num!r} 于偏移 {i}")
                self.tokens.append(("num", normalize_number(raw_num)))
                i = j
                continue
            if ch.isalpha() or ch == "_":
                j = i + 1
                while j < n and (cleaned[j].isalnum() or cleaned[j] == "_"):
                    j += 1
                word = cleaned[i:j]
                if apply_id_alias and word == "OR":
                    self.tokens.append(("op", "||"))
                elif apply_id_alias and word in ALIAS_ID:
                    self.tokens.append(("id", ALIAS_ID[word]))
                else:
                    self.tokens.append(("id", word))
                i = j
                continue
            raise ParseError(f"未识别字符 {ch!r} 于偏移 {i}")
        self.tokens.append(("eof", ""))


class _Parser:
    def __init__(self, text: str, apply_aliases: bool) -> None:
        self.tokens = _Tokenizer(text, apply_aliases).tokens
        self.pos = 0
        self.apply_aliases = apply_aliases

    def peek(self) -> tuple[str, str]:
        return self.tokens[self.pos]

    def next(self) -> tuple[str, str]:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def accept(self, kind: str, value: str | None = None) -> str | None:
        kind0, value0 = self.peek()
        if kind0 == kind and (value is None or value0 == value):
            self.pos += 1
            return value0
        return None

    def expect(self, kind: str, value: str | None = None) -> str:
        got = self.accept(kind, value)
        if got is None:
            raise ParseError(f"期望 ({kind}, {value})，实得 {self.peek()}")
        return got

    def parse(self) -> AstNode:
        expr = self.ternary()
        if self.peek()[0] != "eof":
            raise ParseError(f"多余未消费 token {self.peek()}")
        return expr

    def ternary(self) -> AstNode:
        cond = self.or_expr()
        if self.accept("op", "?"):
            if_true = self.ternary()
            self.expect("op", ":")
            if_false = self.ternary()
            return ("tern", cond, if_true, if_false)
        return cond

    def _binary_loop(self, sub: Any, ops: set[str]) -> AstNode:
        left = sub()
        while self.peek()[0] == "op" and self.peek()[1] in ops:
            op = self.next()[1]
            right = sub()
            left = ("bin", op, left, right)
        return left

    def or_expr(self) -> AstNode:
        return self._binary_loop(self.and_expr, {"||"})

    def and_expr(self) -> AstNode:
        return self._binary_loop(self.eq_expr, {"&"})

    def eq_expr(self) -> AstNode:
        return self._binary_loop(self.rel_expr, {"==", "!="})

    def rel_expr(self) -> AstNode:
        return self._binary_loop(self.add_expr, {"<", "<=", ">", ">="})

    def add_expr(self) -> AstNode:
        return self._binary_loop(self.mul_expr, {"+", "-"})

    def mul_expr(self) -> AstNode:
        return self._binary_loop(self.unary, {"*", "/"})

    def unary(self) -> AstNode:
        if self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            op = self.next()[1]
            return ("un", op, self.unary())
        return self.power()

    def power(self) -> AstNode:
        base = self.primary()
        if self.accept("op", "^"):
            exp = self.unary()
            return ("bin", "^", base, exp)
        return base

    def primary(self) -> AstNode:
        kind, value = self.peek()
        if kind == "num":
            self.next()
            return ("num", value)
        if kind == "id":
            self.next()
            raw_name = value
            name = ALIAS_FUNC.get(value, value) if self.apply_aliases else value
            if self.accept("op", "("):
                args: list[AstNode] = []
                if not self.accept("op", ")"):
                    while True:
                        args.append(self.ternary())
                        if self.accept("op", ","):
                            continue
                        self.expect("op", ")")
                        break
                if self.apply_aliases and raw_name == "SMEAN" and len(args) == 2:
                    # 旧别名 SMEAN(A, n) 补默认 m=1 -> SMA(A, n, 1)
                    args.append(("num", "1"))
                return ("call", name, tuple(args))
            return ("id", name)
        if self.accept("op", "("):
            node = self.ternary()
            self.expect("op", ")")
            return node
        raise ParseError(f"意外 token {self.peek()}")


def _is_int_literal(node: AstNode) -> bool:
    if node[0] != "num":
        return False
    try:
        v = float(node[1])
    except ValueError:
        return False
    return v.is_integer()


def _validate_ast(ast: AstNode, allow_import_forms: bool) -> None:
    tag = ast[0]
    if tag == "num":
        if not isinstance(ast[1], str) or not _is_number_token(ast[1]):
            raise ParseError(f"非法 num 节点 {ast!r}")
        return
    if tag == "id":
        if not isinstance(ast[1], str) or not ast[1] or ast[1] == "SEQUENCE":
            raise ParseError(f"非法标识符或裸用 SEQUENCE: {ast[1]!r}")
        return
    if tag == "un":
        if ast[1] not in ("+", "-"):
            raise ParseError(f"非法一元算子 {ast[1]!r}")
        _validate_ast(ast[2], allow_import_forms)
        return
    if tag == "bin":
        if ast[1] not in {"+", "-", "*", "/", "^", "<", "<=", ">", ">=", "==", "!=", "&", "||"}:
            raise ParseError(f"非法二元算子 {ast[1]!r}")
        _validate_ast(ast[2], allow_import_forms)
        _validate_ast(ast[3], allow_import_forms)
        return
    if tag == "tern":
        for child in ast[1:]:
            _validate_ast(child, allow_import_forms)
        return
    if tag == "call":
        name, args = ast[1], ast[2]
        if not isinstance(args, tuple):
            raise ParseError(f"call args 必须为 tuple: {ast!r}")
        if name in FIXED_ARITY:
            arities = FIXED_ARITY[name]
            if allow_import_forms and name == "REGBETA" and len(args) == 2:
                pass
            elif len(args) not in arities:
                raise ParseError(f"{name} 元数错误：期望 {arities}，实得 {len(args)}")
        elif name in VARIADIC_FUNCTIONS:
            if len(args) < 3 or not _is_int_literal(args[-1]) or int(args[-1][1]) <= 0:
                raise ParseError(f"{name} 需要 REGRESI(Y, X1..Xk, 正整数n) 签名，实得 {len(args)} 参")
        elif name in IMPORT_ONLY_FUNCTIONS and allow_import_forms:
            if len(args) not in (1, 2):
                raise ParseError(f"SUMAC 导入形式参数错误: {len(args)}")
        else:
            raise ParseError(f"未知函数 {name!r}")
        for a in args:
            _validate_ast(a, allow_import_forms)
        if name == "SEQUENCE" and not _is_int_literal(args[0]):
            raise ParseError("SEQUENCE(n) 的 n 必须为正整数字面量")
        return
    raise ParseError(f"未知 AST 节点标签 {tag!r}")


def parse_formula(text: str, *, apply_aliases: bool = True) -> AstNode:
    """解析公式字符串（默认归一冻结别名），并做 AST 标识符与元数校验。"""
    if not isinstance(text, str) or not text.strip():
        raise ParseError("公式字符串为空")
    ast = _Parser(text, apply_aliases).parse()
    _validate_ast(ast, allow_import_forms=apply_aliases)
    return ast


def _node_prec(node: AstNode) -> int:
    tag = node[0]
    if tag in ("num", "id", "call"):
        return PREC["ATOM"]
    if tag == "un":
        return PREC["UN"]
    if tag == "bin":
        return PREC[node[1]]
    if tag == "tern":
        return PREC["?"]
    raise ValueError(f"未知 AST 节点 {node!r}")


def canonical_expr(ast: AstNode) -> str:
    """确定性 canonical 序列化（只按优先级/结合性加括号，不做代数交换）。"""
    tag = ast[0]
    if tag == "num" or tag == "id":
        return str(ast[1])
    if tag == "call":
        return f"{ast[1]}({', '.join(canonical_expr(a) for a in ast[2])})"
    if tag == "un":
        child = ast[2]
        text = canonical_expr(child)
        if _node_prec(child) < PREC["UN"] or child[0] == "un":
            text = f"({text})"
        return f"{ast[1]}{text}"
    if tag == "tern":
        c, a, b = canonical_expr(ast[1]), canonical_expr(ast[2]), canonical_expr(ast[3])
        cs = c if _node_prec(ast[1]) > PREC["?"] else f"({c})"
        return f"{cs} ? {a} : {b}"
    if tag == "bin":
        op = ast[1]
        pp = PREC[op]
        left_node, right_node = ast[2], ast[3]
        ls, rs = canonical_expr(left_node), canonical_expr(right_node)
        lp, rp = _node_prec(left_node), _node_prec(right_node)
        if lp < pp or (lp == pp and op in RIGHT_ASSOC) or (left_node[0] == "un" and op == "^"):
            ls = f"({ls})"
        if rp < pp or (rp == pp and op not in RIGHT_ASSOC):
            rs = f"({rs})"
        return f"{ls} {op} {rs}"
    raise ValueError(f"未知 AST 节点 {ast!r}")


def _replace_children(ast: AstNode, fn: Any) -> AstNode:
    tag = ast[0]
    if tag in ("num", "id"):
        return ast
    if tag == "call":
        return ("call", ast[1], tuple(fn(a) for a in ast[2]))
    if tag == "un":
        return ("un", ast[1], fn(ast[2]))
    if tag == "bin":
        return ("bin", ast[1], fn(ast[2]), fn(ast[3]))
    if tag == "tern":
        return ("tern", fn(ast[1]), fn(ast[2]), fn(ast[3]))
    raise ValueError(f"未知节点 {ast!r}")


def _map_ast(ast: AstNode, fn: Any) -> AstNode:
    return fn(_replace_children(ast, lambda child: _map_ast(child, fn)))


def normalize_import_expr(text: str, *, default_window: int | None = None) -> AstNode:
    """PDF 导入兼容归一：滚动 MAX/MIN 转 TSMAX/TSMIN、SUMAC 转 SUM、补 REGBETA 省略 n。"""
    tree = parse_formula(text)

    def _norm(node: AstNode) -> AstNode:
        if node[0] != "call":
            return node
        name, args = node[1], node[2]
        # MAX(x,0)/MAX(0,x)/双常数 保持二元极值；序列第一参配整数 k>=2 第二参才转滚动窗
        if (
            name in ("MAX", "MIN")
            and len(args) == 2
            and args[0][0] != "num"
            and _is_int_literal(args[1])
            and int(args[1][1]) >= 2
        ):
            return ("call", "TSMAX" if name == "MAX" else "TSMIN", args)
        if name == "SUMAC":
            if len(args) == 2:
                return ("call", "SUM", args)
            if len(args) == 1 and default_window is not None and default_window >= 1:
                return ("call", "SUM", (args[0], ("num", str(int(default_window)))))
            raise ParseError("SUMAC 省略窗口时必须提供 default_window")
        if name == "REGBETA" and len(args) == 2:
            x_ast = args[1]
            if x_ast[0] == "call" and x_ast[1] == "SEQUENCE":
                return ("call", "REGBETA", (args[0], x_ast, x_ast[2][0]))
            raise ParseError("REGBETA 省略 n 仅支持第二参为 SEQUENCE(n) 的导入形式")
        return node

    out = _map_ast(tree, _norm)
    _validate_ast(out, allow_import_forms=False)
    return out


def parse_macro_definitions(macro_definitions: Mapping[str, str]) -> dict[str, AstNode]:
    return {k: parse_formula(v) for k, v in macro_definitions.items()}


def expand_macros(ast: AstNode, macro_definitions: Mapping[str, str] | Mapping[str, AstNode]) -> AstNode:
    """展开 `DTM/DBM/TR/HD/LD` 宏为底层 AST（`SELF`/`RET` 非宏，保持原标识符）。"""
    parsed_nodes: dict[str, AstNode] = {}
    for k, v in macro_definitions.items():
        parsed_nodes[k] = parse_formula(v) if isinstance(v, str) else v

    def _expand(node: AstNode) -> AstNode:
        if node[0] == "id" and node[1] in parsed_nodes:
            return expand_macros(parsed_nodes[node[1]], parsed_nodes)
        return _replace_children(node, _expand)

    return _expand(ast)


def iter_nodes(ast: AstNode) -> Iterator[AstNode]:
    yield ast
    tag = ast[0]
    if tag == "call":
        for arg in ast[2]:
            yield from iter_nodes(arg)
    elif tag == "un":
        yield from iter_nodes(ast[2])
    elif tag == "bin":
        yield from iter_nodes(ast[2])
        yield from iter_nodes(ast[3])
    elif tag == "tern":
        yield from iter_nodes(ast[1])
        yield from iter_nodes(ast[2])
        yield from iter_nodes(ast[3])


def contains_function_call(ast: AstNode, name: str) -> bool:
    return any(n[0] == "call" and n[1] == name for n in iter_nodes(ast))


def has_identifier(ast: AstNode, name: str) -> bool:
    return any(n[0] == "id" and n[1] == name for n in iter_nodes(ast))


def _int_lit(node: AstNode) -> int:
    if not _is_int_literal(node) or int(float(node[1])) <= 0:
        raise ParseError(f"窗口参数必须为正整数字面量: {node!r}")
    return int(node[1])


def lookback_slots(ast: AstNode) -> int:
    """结构最大回看交易日偏移（调用前须已展开宏；与 §3.5 L_max=252 一致）。"""
    tag = ast[0]
    if tag in ("num", "id"):
        return 0
    if tag == "un":
        return lookback_slots(ast[2])
    if tag == "bin":
        return max(lookback_slots(ast[2]), lookback_slots(ast[3]))
    if tag == "tern":
        return max(lookback_slots(ast[1]), lookback_slots(ast[2]), lookback_slots(ast[3]))
    name, args = ast[1], ast[2]
    if name in ("DELAY", "DELTA"):
        return lookback_slots(args[0]) + _int_lit(args[1])
    if name == "SMA":
        return lookback_slots(args[0])
    if name in ("SUM", "MEAN", "STD", "TSMAX", "TSMIN", "PROD", "COUNT", "WMA", "DECAYLINEAR", "TSRANK", "HIGHDAY", "LOWDAY"):
        return lookback_slots(args[0]) + _int_lit(args[1]) - 1
    if name == "SUMIF":
        return max(lookback_slots(args[0]), lookback_slots(args[2])) + _int_lit(args[1]) - 1
    if name in ("CORR", "COVIANCE"):
        return max(lookback_slots(args[0]), lookback_slots(args[1])) + _int_lit(args[2]) - 1
    if name in ("REGBETA", "REGRESI"):
        n = _int_lit(args[-1])
        if name == "REGBETA" and args[1][0] == "call" and args[1][1] == "SEQUENCE":
            return lookback_slots(args[0]) + n - 1
        return max(lookback_slots(a) for a in args[:-1]) + n - 1
    if name == "FILTER":
        return max(lookback_slots(args[0]), lookback_slots(args[1]))
    return max((lookback_slots(a) for a in args), default=0)
