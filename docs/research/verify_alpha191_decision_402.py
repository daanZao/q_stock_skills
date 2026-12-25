#!/usr/bin/env python3
"""Offline verifier for the #402 Alpha191 formula-decision artifacts (stdlib only).

Usage:
    python3 docs/research/verify_alpha191_decision_402.py \
        docs/research/2026-12-25-alpha191-errata-decision.json \
        docs/research/2026-12-25-alpha191-errata-decision.csv

Checks AST round-trip under the frozen G-BOOL precedence, canonical aliases and
arity rules, definition_hash / formula_set_hash determinism, and CSV parity.
Does not implement or evaluate Alpha191 factor values.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
from pathlib import Path

FULLWIDTH = {
    "，": ",", "（": "(", "）": ")", "？": "?", "：": ":", "；": ";",
    "–": "-", "—": "-",
}
ALIAS_FUNC = {"SMEAN": "SMA", "MA": "MEAN", "DELAT": "DELTA"}
ALIAS_ID = {
    "VOL": "VOLUME", "L": "LOW", "HGIH": "HIGH",
    "BANCHMARKINDEXCLOSE": "BENCH_CLOSE", "BANCHMARKINDEXOPEN": "BENCH_OPEN",
    "MKE": "MKT",
}
ALIAS_BIN = {"=": "==", "&&": "&", "./": "/", ".*": "*"}
ALLOWED_IDS = {
    "OPEN", "HIGH", "LOW", "CLOSE", "VWAP", "VOLUME", "AMOUNT", "RET",
    "BENCH_CLOSE", "BENCH_OPEN", "MKT", "SMB", "HML", "SELF",
    "DTM", "DBM", "TR", "HD", "LD",
}
# Exact arities for every fixed-arity canonical operator. REGRESI is variadic.
FIXED_ARITY = {
    "ABS": (1,), "CORR": (3,), "COUNT": (2,), "COVIANCE": (3,),
    "DECAYLINEAR": (2,), "DELAY": (2,), "DELTA": (2,), "FILTER": (2,),
    "HIGHDAY": (2,), "LOG": (1,), "LOWDAY": (2,), "MAX": (2,), "MEAN": (2,),
    "MIN": (2,), "PROD": (2,), "RANK": (1,), "REGBETA": (3,),
    "SEQUENCE": (1,), "SIGN": (1,), "SMA": (3,), "STD": (2,), "SUM": (2,),
    "SUMIF": (3,), "TSMAX": (2,), "TSMIN": (2,), "TSRANK": (2,), "WMA": (2,),
}
PREC = {
    "?": 1, "||": 2, "&": 3, "==": 4, "!=": 4,
    "<": 5, "<=": 5, ">": 5, ">=": 5, "+": 6, "-": 6, "*": 7, "/": 7,
    "UN": 8, "^": 9, "ATOM": 10,
}
RIGHT_ASSOC = {"?", "^"}

TOKEN_RE = re.compile(
    r"\s+"
    r"|(?P<num>\d+\.\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?|\d+(?:[eE][+-]?\d+)?)"
    r"|(?P<id>[A-Za-z_][A-Za-z_0-9]*)"
    r"|(?P<op>\.\*|\. /|&&|\|\||<=|>=|==|!=|[+\-*/^<>?:(),=&])".replace(". /", "./"),
    re.X,
)


class ParseError(ValueError):
    pass


def normalize_number(text: str) -> str:
    value = float(text) if any(ch in text for ch in ".eE") else int(text)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        out = repr(value)
        if "e" in out.lower():
            # None of the frozen 191 AST numeric literals requires exponent notation.
            raise ParseError(f"non-integer literal requires exponent notation: {text} -> {out}")
        return out
    return str(value)


def tokenize(text: str, apply_errata_aliases: bool = True, apply_interface_aliases: bool = True):
    text = "".join(FULLWIDTH.get(ch, ch) for ch in text.strip().rstrip(";"))
    tokens, i = [], 0
    while i < len(text):
        m = TOKEN_RE.match(text, i)
        if not m:
            raise ParseError(f"unexpected character {text[i]!r} at offset {i}")
        i = m.end()
        kind = m.lastgroup
        if kind == "num":
            tokens.append(("num", normalize_number(m.group("num"))))
        elif kind == "id":
            word = m.group("id")
            if apply_errata_aliases and word == "OR":
                tokens.append(("op", "||"))
            elif apply_interface_aliases and word in ("BANCHMARKINDEXCLOSE", "BANCHMARKINDEXOPEN"):
                tokens.append(("id", ALIAS_ID[word]))
            elif apply_errata_aliases:
                tokens.append(("id", ALIAS_ID.get(word, word)))
            else:
                tokens.append(("id", word))
        elif kind == "op":
            op = ALIAS_BIN.get(m.group("op"), m.group("op")) if apply_errata_aliases else m.group("op")
            tokens.append(("op", op))
    tokens.append(("eof", ""))
    return tokens


class Parser:
    def __init__(self, text: str, apply_errata_aliases: bool = True, apply_interface_aliases: bool = True):
        self.apply_errata_aliases = apply_errata_aliases
        self.tokens = tokenize(text, apply_errata_aliases, apply_interface_aliases)
        self.pos = 0

    def peek(self):
        return self.tokens[self.pos]

    def next(self):
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def accept(self, kind: str, value: str | None = None):
        kind0, value0 = self.peek()
        if kind0 == kind and (value is None or value0 == value):
            self.pos += 1
            return value0
        return None

    def expect(self, kind: str, value: str | None = None):
        got = self.accept(kind, value)
        if got is None:
            raise ParseError(f"expected ({kind}, {value}), got {self.peek()}")
        return got

    def parse(self):
        expr = self.ternary()
        if self.peek()[0] != "eof":
            raise ParseError(f"trailing token {self.peek()}")
        return expr

    def ternary(self):
        cond = self.or_expr()
        if self.accept("op", "?"):
            if_true = self.expr()
            self.expect("op", ":")
            if_false = self.ternary()
            return ("tern", cond, if_true, if_false)
        return cond

    def expr(self):
        return self.ternary()

    def binary_loop(self, sub, ops):
        left = sub()
        while self.peek()[0] == "op" and self.peek()[1] in ops:
            op = self.next()[1]
            right = sub()
            left = ("bin", op, left, right)
        return left

    def or_expr(self):
        return self.binary_loop(self.and_expr, {"||"})

    def and_expr(self):
        return self.binary_loop(self.eq_expr, {"&"})

    def eq_expr(self):
        return self.binary_loop(self.rel_expr, {"==", "!="})

    def rel_expr(self):
        return self.binary_loop(self.add_expr, {"<", "<=", ">", ">="})

    def add_expr(self):
        return self.binary_loop(self.mul_expr, {"+", "-"})

    def mul_expr(self):
        return self.binary_loop(self.unary, {"*", "/"})

    def unary(self):
        if self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            op = self.next()[1]
            child = self.unary()
            return ("un", op, child)
        return self.power()

    def power(self):
        base = self.primary()
        if self.accept("op", "^"):
            exp = self.unary()
            return ("bin", "^", base, exp)
        return base

    def primary(self):
        kind, value = self.peek()
        if kind == "num":
            self.next()
            return ("num", value)
        if kind == "id":
            self.next()
            name = ALIAS_FUNC.get(value, value) if self.apply_errata_aliases else value
            if self.accept("op", "("):
                args = []
                if not self.accept("op", ")"):
                    while True:
                        args.append(self.expr())
                        if self.accept("op", ","):
                            continue
                        self.expect("op", ")")
                        break
                return ("call", name, tuple(args))
            return ("id", name)
        if self.accept("op", "("):
            node = self.expr()
            self.expect("op", ")")
            return node
        raise ParseError(f"unexpected token {self.peek()}")


def parse(text: str, apply_errata_aliases: bool = True, apply_interface_aliases: bool = True):
    return Parser(text, apply_errata_aliases, apply_interface_aliases).parse()


def node_prec(node) -> int:
    tag = node[0]
    if tag in ("num", "id", "call"):
        return PREC["ATOM"]
    if tag == "un":
        return PREC["UN"]
    if tag == "bin":
        return PREC[node[1]]
    if tag == "tern":
        return PREC["?"]
    raise ValueError(f"unknown node {node}")


def format_node(node) -> str:
    tag = node[0]
    if tag == "num":
        return node[1]
    if tag == "id":
        return node[1]
    if tag == "call":
        return f"{node[1]}({', '.join(format_node(a) for a in node[2])})"
    if tag == "un":
        child = node[2]
        text = format_node(child)
        if node_prec(child) < PREC["UN"] or (child[0] == "un"):
            text = f"({text})"
        return f"{node[1]}{text}"
    if tag == "tern":
        c, a, b = format_node(node[1]), format_node(node[2]), format_node(node[3])
        cs = c if node_prec(node[1]) > PREC["?"] else f"({c})"
        return f"{cs} ? {a} : {b}"
    if tag == "bin":
        op = node[1]
        pp = PREC[op]
        left_node, right_node = node[2], node[3]
        ls, rs = format_node(left_node), format_node(right_node)
        lp, rp = node_prec(left_node), node_prec(right_node)
        if lp < pp or (lp == pp and op in RIGHT_ASSOC) or (left_node[0] == "un" and op == "^"):
            ls = f"({ls})"
        if rp < pp or (rp == pp and op not in RIGHT_ASSOC):
            rs = f"({rs})"
        return f"{ls} {op} {rs}"
    raise ValueError(f"unknown node {node}")


def walk(node):
    yield node
    if node[0] == "call":
        for arg in node[2]:
            yield from walk(arg)
    elif node[0] in ("bin", "un") or node[0] == "tern":
        for child in node[1:]:
            if isinstance(child, tuple):
                yield from walk(child)


def sha256_tag(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def canonical_json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def verify(json_path: Path, csv_path: Path) -> dict:
    doc = json.loads(json_path.read_text(encoding="utf-8"))
    factors = doc["factors"]
    assert len(factors) == 191, f"expected 191 factors, got {len(factors)}"
    assert [f["num"] for f in factors] == list(range(1, 192)), "factor numbers must be 1..191 ordered"
    assert doc["version_contract"]["formula_version"] == "gtja191_v1"
    assert doc["version_contract"]["op_semantics_version"] == "ops_v1"

    benchmark_users, ff_users, self_users, filter_users = set(), set(), set(), set()
    for item in factors:
        num = item["num"]
        assert item["factor_id"] == f"Alpha{num}"
        expr = item["canonical_expr"]
        assert "BANCHMARKINDEX" not in expr and ";" not in expr
        ast = parse(expr)
        assert ast == parse(item["canonical_string"]), f"AST round-trip failed on Alpha{num}"
        assert format_node(ast) == item["canonical_string"], f"serializer mismatch on Alpha{num}"
        for node in walk(ast):
            if node[0] == "id":
                assert node[1] in ALLOWED_IDS, f"unexpected identifier {node[1]} in Alpha{num}"
                if node[1] in ("BENCH_CLOSE", "BENCH_OPEN"):
                    benchmark_users.add(num)
                if node[1] in ("MKT", "SMB", "HML"):
                    ff_users.add(num)
                if node[1] == "SELF":
                    self_users.add(num)
            elif node[0] == "call":
                name, args = node[1], node[2]
                if name in FIXED_ARITY:
                    assert len(args) in FIXED_ARITY[name], f"{name} arity {len(args)} in Alpha{num}"
                elif name == "REGRESI":
                    assert len(args) >= 3, f"REGRESI variadic arity too small: {len(args)}"
                else:
                    raise AssertionError(f"unregistered function {name} in Alpha{num}")
                if name == "FILTER":
                    filter_users.add(num)
        expected_def_hash = sha256_tag(item["canonical_string"].encode("utf-8"))
        assert item["definition_hash"] == expected_def_hash, f"definition_hash mismatch Alpha{num}"

    assert benchmark_users == {75, 149, 181, 182}, benchmark_users
    assert ff_users == {30}, ff_users
    assert self_users == {143}, self_users
    assert filter_users == {149}, filter_users

    payload = doc["formula_set_hash_payload"]
    expected_set_hash = sha256_tag(canonical_json_bytes(payload))
    assert doc["formula_set_hash"] == expected_set_hash, "formula_set_hash mismatch"
    # Registry invariance: payload must not bind mutable timestamps or input_data_version.
    payload_text = canonical_json_bytes(payload).decode("utf-8")
    assert "input_data_version" not in payload_text and "created_at" not in payload_text

    with csv_path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 191, f"CSV expected 191 rows, got {len(rows)}"
    by_id = {item["factor_id"]: item for item in factors}
    for row in rows:
        ref = by_id[row["factor_id"]]
        assert row["canonical_expr"] == ref["canonical_expr"]
        assert row["canonical_string"] == ref["canonical_string"]
        assert row["definition_hash"] == ref["definition_hash"]
        assert row["formula_version"] == "gtja191_v1"

    return {
        "factors_verified": len(factors),
        "csv_rows_verified": len(rows),
        "ast_roundtrip": "191/191 PASS",
        "arities_and_identifiers": "PASS",
        "definition_hashes": "191/191 PASS",
        "formula_version": doc["version_contract"]["formula_version"],
        "op_semantics_version": doc["version_contract"]["op_semantics_version"],
        "formula_set_hash": doc["formula_set_hash"],
        "json_sha256": sha256_tag(json_path.read_bytes()),
        "csv_sha256": sha256_tag(csv_path.read_bytes()),
    }


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(f"usage: {sys.argv[0]} DECISION.json DECISION.csv")
    result = verify(Path(sys.argv[1]), Path(sys.argv[2]))
    print(json.dumps(result, ensure_ascii=False, indent=2))
