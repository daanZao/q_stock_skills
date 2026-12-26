#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Standalone stdlib-only reproduction of Table 6 structural lookback L for Alpha191.
Usage:
  python3 standalone_L.py formulas.json
where formulas.json is a JSON object {"1": "formula string", ..., "191": "..."} (strings from Table 6 with line wraps joined).
Prints JSON list of {"num", "L_primary", "L_sma_minperiods_n", "L_ret_from_close", "L_sma_conv_1e-4"} and verifies count=191.
"""
import json, math, re, sys

class ParseError(Exception):
    pass

SIG = {
    'RANK': (1, 1),
    'MAX': (2, 2),
    'MIN': (2, 2),
    'STD': (2, 2),
    'CORR': (3, 3),
    'DELTA': (2, 2),
    'LOG': (1, 1),
    'SUM': (2, 2),
    'ABS': (1, 1),
    'MEAN': (2, 2),
    'TSRANK': (2, 2),
    'SIGN': (1, 1),
    'COVIANCE': (3, 3),
    'DELAY': (2, 2),
    'TSMIN': (2, 2),
    'TSMAX': (2, 2),
    'PROD': (2, 2),
    'COUNT': (2, 2),
    'REGBETA': (3, 3),
    'REGRESI': (3, 3),
    'SMA': (3, 3),
    'SUMIF': (3, 3),
    'WMA': (2, 2),
    'DECAYLINEAR': (2, 2),
    'FILTER': (2, 2),
    'HIGHDAY': (2, 2),
    'LOWDAY': (2, 2),
    'SEQUENCE': (1, 1),
    'SUMAC': (2, 2),
}

TOKEN_RE = re.compile(r"""
    \s*(?:
        (?P<num>\d+\.\d+|\.\d+|\d+)
      | (?P<id>[A-Za-z_][A-Za-z0-9_]*)
      | (?P<op><=|>=|==|!=|\|\||=|[+\-*/^<>?:(),&])
    )""", re.VERBOSE)

def lex(s):
    toks=[]; pos=0
    while pos < len(s):
        if s[pos:].strip() == '':
            break
        m = TOKEN_RE.match(s, pos)
        if not m:
            raise ParseError(f'lex fail at {pos}: {s[pos:pos+30]!r}')
        pos = m.end()
        kind = m.lastgroup
        val = m.group(kind)
        toks.append((kind, val))
    toks.append(('end',''))
    return toks

class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0
    def peek(self):
        return self.toks[self.i]
    def consume(self, val=None):
        k,v = self.toks[self.i]
        if val is not None and v != val:
            raise ParseError(f'expected {val} got {k}:{v} at token {self.i}')
        self.i += 1
        return (k,v)
    def parse(self):
        node = self.ternary()
        if self.peek()[0] != 'end':
            raise ParseError(f'trailing tokens at {self.i}: {self.toks[self.i:self.i+6]}')
        return node
    def ternary(self):
        c = self.logic_or()
        if self.peek()[1] == '?':
            self.consume('?')
            t = self.ternary()  # right assoc
            self.consume(':')
            f = self.ternary()
            return ('IF', c, t, f)
        return c
    def logic_or(self):
        l = self.logic_and()
        while self.peek()[1] == '||' or (self.peek()[0]=='id' and self.peek()[1]=='OR'):
            self.consume()
            r = self.logic_and()
            l = ('BIN', '||', l, r)
        return l
    def compare(self):
        l = self.add()
        while self.peek()[1] in ('<','>','<=','>=','==','!=','='):
            op = self.consume()[1]
            if op == '=': op = '=='
            r = self.add()
            l = ('BIN', op, l, r)
        return l
    def logic_and(self):
        l = self.compare()
        while self.peek()[1] == '&':
            self.consume('&')
            r = self.compare()
            l = ('BIN', '&', l, r)
        return l
    def add(self):
        l = self.mul()
        while self.peek()[1] in ('+','-'):
            op = self.consume()[1]
            r = self.mul()
            l = ('BIN', op, l, r)
        return l
    def mul(self):
        l = self.unary()
        while self.peek()[1] in ('*','/'):
            op = self.consume()[1]
            r = self.unary()
            l = ('BIN', op, l, r)
        return l
    def unary(self):
        if self.peek()[1] in ('+','-'):
            op = self.consume()[1]
            return ('UN', op, self.unary())
        return self.power()
    def power(self):
        b = self.atom()
        if self.peek()[1] == '^':
            self.consume('^')
            e = self.unary()  # right associative, allow - exponent
            return ('POW', b, e)
        return b
    def atom(self):
        k,v = self.peek()
        if k == 'num':
            self.consume()
            return ('NUM', float(v) if '.' in v else int(v))
        if k == 'id':
            self.consume()
            name = v.upper()
            if self.peek()[1] == '(':
                self.consume('(')
                args=[]
                if self.peek()[1] != ')':
                    args.append(self.ternary())
                    while self.peek()[1] == ',':
                        self.consume(',')
                        args.append(self.ternary())
                self.consume(')')
                return ('FUNC', name, args)
            return ('VAR', name)
        if v == '(':
            self.consume('(')
            n = self.ternary()
            self.consume(')')
            return n
        raise ParseError(f'unexpected token {k}:{v} at {self.i}')

def parse_str(s):
    return Parser(lex(s)).parse()

MACRO_SRC = {
    'TR': 'MAX(MAX(HIGH-LOW,ABS(HIGH-DELAY(CLOSE,1))),ABS(LOW-DELAY(CLOSE,1)))',
    'DTM': '(OPEN<=DELAY(OPEN,1)?0:MAX((HIGH-OPEN),(OPEN-DELAY(OPEN,1))))',
    'DBM': '(OPEN>=DELAY(OPEN,1)?0:MAX((OPEN-LOW),(OPEN-DELAY(OPEN,1))))',
    'HD': 'HIGH-DELAY(HIGH,1)',
    'LD': 'DELAY(LOW,1)-LOW',
}
MACRO_AST = {k: parse_str(v) for k, v in MACRO_SRC.items()}


def lexical_and_syntax_fix(i, raw):
    s = raw
    log = []
    pairs = [('，', ','), ('（', '('), ('）', ')'), ('？', '?'), ('：', ':'),
             ('–', '-'), ('./', '/'), ('.*', '*')]
    applied = []
    for a, b in pairs:
        if a in s:
            applied.append(f'{a}->{b}({s.count(a)})')
        s = s.replace(a, b)
    if applied:
        log.append('词法符号归一: ' + ', '.join(applied))
    s = s.strip().rstrip(';')

    # Identifier typos (word-boundary safe, explicit)
    ident_map = {}
    if re.search(r'\bDELAT\b', s):
        s = re.sub(r'\bDELAT\b', 'DELTA', s)
        log.append('DELAT→DELTA')
    if re.search(r'\bHGIH\b', s):
        s = re.sub(r'\bHGIH\b', 'HIGH', s)
        log.append('HGIH→HIGH')
    if i == 52 and re.search(r'\bL\b', s):
        s = re.sub(r'\bL\b', 'LOW', s)
        log.append('L→LOW(A52)')
    if re.search(r'\bVOL\b', s):
        s = re.sub(r'\bVOL\b', 'VOLUME', s)
        log.append('VOL→VOLUME')
    if re.search(r'\bMA\(', s):
        s = re.sub(r'\bMA\(', 'MEAN(', s)
        log.append('MA(→MEAN(')
    if re.search(r'\bSMEAN\(', s):
        s = re.sub(r'\bSMEAN\(', 'SMA(', s)
        log.append('SMEAN(→SMA(')

    if i == 23:
        old = s
        s = s.replace('STD(CLOSE:20),0', 'STD(CLOSE,20):0')
        assert s != old, 'A23 pattern mismatch'
        log.append('A23 三元冒号错位修正 STD(CLOSE:20),0→STD(CLOSE,20):0 (同式后段同名项为证)')
    if i == 166:
        s = s.replace('(20-2)(', '(20-2)*(')
        s = s.replace('SUM((CLOSE/DELAY(CLOSE,1),20)^2,20)',
                      'SUM((CLOSE/DELAY(CLOSE,1))^2,20)')
        log.append('A166 补隐式乘号 (20-2)(→(20-2)*( 并去多余括号内逗号数 (CLOSE/DELAY(CLOSE,1),20)→CLOSE/DELAY(CLOSE,1)')
    if i == 180:
        old = s
        s = s.replace('? ((-1 * TSRANK', '? (-1 * TSRANK')
        assert s.endswith(')))') and s != old
        s = s[:-1]
        log.append('A180 真分支多余左括号去一: ? ((-1→? (-1 并去末尾多余右括号)')
    return s, log

def fmt(n):
    if n[0] == 'NUM':
        return repr(n[1]) if isinstance(n[1], float) else str(n[1])
    if n[0] == 'VAR':
        return n[1]
    if n[0] == 'FUNC':
        return f"{n[1]}({', '.join(fmt(a) for a in n[2])})"
    if n[0] == 'UN':
        return f"{n[1]}{fmt(n[2])}"
    if n[0] == 'BIN':
        return f"({fmt(n[2])} {n[1]} {fmt(n[3])})"
    if n[0] == 'POW':
        return f"({fmt(n[1])}^{fmt(n[2])})"
    if n[0] == 'IF':
        return f"({fmt(n[1])} ? {fmt(n[2])} : {fmt(n[3])})"
    raise ValueError(n)

def is_num(n, val=None):
    if n[0] != 'NUM':
        return False
    return True if val is None else (n[1] == val)


def is_int_const(n, min_v=None):
    return (n[0] == 'NUM' and isinstance(n[1], int)
            and (min_v is None or n[1] >= min_v))

def extract_inner_mean_window(node):
    # find MEAN(..., n) inside node, used only for A165/A183 declared assumption
    found = []
    def w(x):
        if x[0] == 'FUNC':
            if x[1] == 'MEAN' and len(x[2]) == 2 and is_int_const(x[2][1]):
                found.append(x[2][1][1])
            for a in x[2]:
                w(a)
        elif x[0] in ('BIN',):
            w(x[2]); w(x[3])
        elif x[0] == 'UN':
            w(x[2])
        elif x[0] == 'POW':
            w(x[1]); w(x[2])
        elif x[0] == 'IF':
            for z in x[1:]:
                w(z)
    w(node)
    assert len(set(found)) == 1, f'expected unique MEAN window, got {found}'
    return found[0]

def canonicalize(n, fnum, repairs, a54_n=5, a165_mode='rolling_ts_n'):
    """Explicit, logged AST arity/structure canonicalization for window computation."""
    if n[0] == 'VAR':
        if n[1] in MACRO_AST:
            repairs.append(f'宏展开 {n[1]}')
            return canonicalize(MACRO_AST[n[1]], fnum, repairs, a54_n, a165_mode)
        if n[1] == 'SEQUENCE':
            # bare SEQUENCE template only valid in REGBETA, handled by lookback as constant series
            return n
        return n
    if n[0] == 'UN':
        return ('UN', n[1], canonicalize(n[2], fnum, repairs, a54_n, a165_mode))
    if n[0] == 'BIN':
        return ('BIN', n[1], canonicalize(n[2], fnum, repairs, a54_n, a165_mode),
                canonicalize(n[3], fnum, repairs, a54_n, a165_mode))
    if n[0] == 'POW':
        return ('POW', canonicalize(n[1], fnum, repairs, a54_n, a165_mode),
                canonicalize(n[2], fnum, repairs, a54_n, a165_mode))
    if n[0] == 'IF':
        return ('IF', canonicalize(n[1], fnum, repairs, a54_n, a165_mode),
                canonicalize(n[2], fnum, repairs, a54_n, a165_mode),
                canonicalize(n[3], fnum, repairs, a54_n, a165_mode))
    if n[0] != 'FUNC':
        return n

    name = n[1]
    args = [canonicalize(a, fnum, repairs, a54_n, a165_mode) for a in n[2]]

    if name == 'DELAY' and len(args) == 1:
        repairs.append(f'DELAY 缺省周期补 n=1 ({fmt(n)[:60]})')
        args = [args[0], ('NUM', 1)]
    elif name == 'DELTA' and len(args) == 1:
        repairs.append('DELTA 缺省周期补 n=1')
        args = [args[0], ('NUM', 1)]
    elif name == 'STD' and len(args) == 1 and fnum == 54:
        repairs.append(f'A54 STD 缺窗 n 取公开原始 WQ#18 的 {a54_n} (DDB 用10，另列敏感性)')
        args = [args[0], ('NUM', a54_n)]
    elif name == 'MEAN' and len(args) == 1 and fnum == 127:
        repairs.append('A127 MEAN 缺窗 n 补 12 (内层 MAX 窗=12 且 DDB/popbo 一致)')
        args = [args[0], ('NUM', 12)]
    elif name == 'SMA' and len(args) == 2 and fnum == 146:
        repairs.append('A146 末位 SMA(A,60) 缺 m：窗口 n=60 明确；递推计算补 m=2 (窗口 L_emit/L_n 与 m 无关)')
        args = [args[0], args[1], ('NUM', 2)]
    elif name == 'SUM' and len(args) == 1 and fnum == 181:
        repairs.append('A181 分母 SUM 缺窗补 n=20 (分子 SUM 窗=20 且 DDB/popbo 一致)')
        args = [args[0], ('NUM', 20)]
    elif name == 'CORR' and len(args) == 2 and fnum == 36:
        # handled together with enclosing SUM/RANK below via marker; fallback here
        repairs.append('A36 CORR 补 n=6 (见外层 RANK/SUM 结构归位)')
        args = [args[0], args[1], ('NUM', 6)]

    # A10: RANK(MAX(X), 5) -> RANK(roll MAX window 5 of X)
    if fnum == 10 and name == 'RANK' and len(args) == 2 \
            and args[0][0] == 'FUNC' and args[0][1] == 'MAX' and len(args[0][2]) == 1 \
            and is_int_const(args[1], 1):
        inner = args[0][2][0]
        w = args[1][1]
        repairs.append(f'A10 外层 RANK(...,{w}) 与内层 MAX(...) 参数错位归位为 RANK(MAX滚动窗({fmt(inner)},{w}))')
        return ('FUNC', 'RANK', [('FUNC', 'TSMAX', [inner, ('NUM', w)])])

    # A36: RANK(SUM(CORR(A,B), 6), 2) -> RANK(SUM(CORR(A,B,6), 2)) (public consensus)
    if fnum == 36 and name == 'RANK' and len(args) == 2 \
            and args[0][0] == 'FUNC' and args[0][1] == 'SUM' and len(args[0][2]) == 2 \
            and args[0][2][0][0] == 'FUNC' and args[0][2][0][1] == 'CORR':
        corr_args = args[0][2][0][2]
        # note args above may already have appended CORR n=6; handle pre-canonical via raw n args check
        if len(corr_args) == 3 and corr_args[2] == ('NUM', 6) and is_int_const(args[0][2][1]) \
                and is_int_const(args[1]):
            a, b = corr_args[0], corr_args[1]
            w_sum = args[1][1]
            w_corr = corr_args[2][1]
            repairs.append(f'A36 三参数 RANK/SUM/CORR 结构归位: CORR 窗取 {w_corr}、SUM 窗取 {w_sum}、RANK 单参 (DDB/popbo/ta_cn 一致)')
            corr_c = ('FUNC', 'CORR', [a, b, ('NUM', w_corr)])
            sum_c = ('FUNC', 'SUM', [corr_c, ('NUM', w_sum)])
            return ('FUNC', 'RANK', [sum_c])

    # A165 / A183 1-arg SUMAC and 1-arg outer MAX/MIN
    if fnum in (165, 183):
        if name == 'SUMAC' and len(args) == 1:
            n_w = extract_inner_mean_window(args[0])
            repairs.append(f'A{fnum} 1参 SUMAC(X) 窗口有限化假设取内层 MEAN 窗 n={n_w}')
            return ('FUNC', 'SUMAC', [args[0], ('NUM', n_w)])
        if name in ('MAX', 'MIN') and len(args) == 1:
            inner = args[0]
            n_w = extract_inner_mean_window(inner)
            if a165_mode == 'rolling_ts_n':
                op = 'TSMAX' if name == 'MAX' else 'TSMIN'
                return ('FUNC', op, [inner, ('NUM', n_w)])
            elif a165_mode == 'rowmax_sum_n':
                # cross-sectional max/min over stocks adds 0 lookback beyond child
                return ('FUNC', 'CS_ROW' + name, [inner])
            elif a165_mode == 'expanding':
                return ('EXPANDING_' + name, inner)
            else:
                raise ValueError(a165_mode)

    # REGBETA 2-arg SEQUENCE(n): keep canonical REGBETA with explicit n injected into 3rd arg? Keep arity 2 + special handler.
    # REGRESI 5-arg (Y, X1, X2, X3, n): keep and handle variable arity in lookback.
    if name in ('MAX', 'MIN') and len(args) == 2:
        a, b = args
        if (not is_num(a, 0)) and (not is_num(b, 0)) and is_int_const(b, 2) and (not is_num(a)):
            ts_name = 'TSMAX' if name == 'MAX' else 'TSMIN'
            repairs.append(f'{name}({fmt(a)[:30]}...,{b[1]}) 按第二参数整数窗归一为 {ts_name}(...,{b[1]})')
            return ('FUNC', ts_name, [a, ('NUM', b[1])])

    return ('FUNC', name, args)


def lookback_closed(n, sma_mode='emit', ret_from_close=False, sma_tol=1e-4, a165_mode='rolling_ts_n'):
    """Return (L_prior_bars, witness_string). L = min number of prior trading bars before t."""
    typ = n[0]
    if typ == 'NUM':
        return (0, '常数(0)')
    if typ == 'VAR':
        name = n[1]
        if name == 'SEQUENCE':
            return (0, 'SEQUENCE模板(按窗口n生成1..n，不占行情bar)')
        if name == 'RET' and ret_from_close:
            return (1, 'RET按 CLOSE/DELAY(CLOSE,1)-1 现算(需前收1根)')
        if name == 'SELF':
            # Only inside Alpha143; handled via canonical IF special case? SELF leaf here represents lag-1 state.
            return (1, 'SELF=t-1日Alpha143状态(初值1)')
        return (0, f'原始/外部列 {name}')
    if typ == 'UN':
        return lookback_closed(n[2], sma_mode, ret_from_close, sma_tol, a165_mode)
    if typ == 'BIN':
        l1, w1 = lookback_closed(n[2], sma_mode, ret_from_close, sma_tol, a165_mode)
        l2, w2 = lookback_closed(n[3], sma_mode, ret_from_close, sma_tol, a165_mode)
        if l1 >= l2:
            return (l1, w1)
        return (l2, w2)
    if typ == 'POW':
        l1, w1 = lookback_closed(n[1], sma_mode, ret_from_close, sma_tol, a165_mode)
        l2, w2 = lookback_closed(n[2], sma_mode, ret_from_close, sma_tol, a165_mode)
        if l1 >= l2:
            return (l1, w1)
        return (l2, w2)
    if typ == 'IF':
        lc, wc = lookback_closed(n[1], sma_mode, ret_from_close, sma_tol, a165_mode)
        l1, w1 = lookback_closed(n[2], sma_mode, ret_from_close, sma_tol, a165_mode)
        l2, w2 = lookback_closed(n[3], sma_mode, ret_from_close, sma_tol, a165_mode)
        best = max((lc, '条件: ' + wc), (l1, '真分支: ' + w1), (l2, '假分支: ' + w2), key=lambda z: z[0])
        return best
    if typ == 'EXPANDING_MAX' or typ == 'EXPANDING_MIN':
        la, wa = lookback_closed(n[1], sma_mode, ret_from_close, sma_tol, a165_mode)
        return (10**9, f'无界扩展窗口MAX/MIN→{wa}')

    assert typ == 'FUNC', n
    name, args = n[1], n[2]

    def L(x):
        return lookback_closed(x, sma_mode, ret_from_close, sma_tol, a165_mode)

    if name == 'SEQUENCE':
        return (0, 'SEQUENCE(n)常数序列(0行情bar)')
    if name in ('RANK', 'ABS', 'LOG', 'SIGN'):
        return L(args[0])
    if name == 'DELAY':
        la, wa = L(args[0]); k = args[1][1]
        return (la + k, f'DELAY偏移+{k}→{wa}')
    if name == 'DELTA':
        la, wa = L(args[0]); k = args[1][1]
        return (la + k, f'DELTA滞后{k}→{wa}')
    if name in ('MAX', 'MIN'):
        la, wa = L(args[0]); lb, wb = L(args[1])
        b = args[1]; a = args[0]
        # 0 bound -> elementwise pairwise; integer literal >=2 with non-NUM A -> rolling TS window
        if is_num(b, 0) or is_num(a, 0):
            return (max(la, lb), wa if la >= lb else wb)
        if is_int_const(b, 2) and not is_num(a):
            label = '滚动MAX窗' if name == 'MAX' else '滚动MIN窗'
            return (la + b[1] - 1, f'{label}{b[1]}→{wa}')
        return (max(la, lb), wa if la >= lb else wb)
    if name == 'SMA':
        la, wa = L(args[0])
        nw, mw = args[1][1], args[2][1]
        if sma_mode == 'emit':
            return (la, f'SMA({nw},{mw})首日Y=A递推(输出起点不增回看)→{wa}')
        if sma_mode == 'window_n':
            return (la + nw - 1, f'SMA({nw},{mw})前{nw}个有效样本初始化/满n输出→{wa}')
        if sma_mode == 'conv':
            alpha = mw / nw
            k = int(math.ceil(math.log(sma_tol) / math.log(1.0 - alpha)))
            return (la + k, f'SMA({nw},{mw})容差{sma_tol:.0e}收敛预热K={k}→{wa}')
        raise ValueError(sma_mode)

    # Rolling window operators with single series child (+ condition for SUMIF)
    if name in ('SUM', 'MEAN', 'STD', 'TSMIN', 'TSMAX', 'TSRANK', 'PROD', 'WMA',
                'DECAYLINEAR', 'HIGHDAY', 'LOWDAY', 'SUMAC'):
        if len(args) != 2 or not is_int_const(args[1], 1):
            raise ValueError(f'bad rolling args {n}')
        la, wa = L(args[0]); w = args[1][1]
        return (la + w - 1, f'{name}窗口{w}(+{w-1})→{wa}')
    if name in ('CORR', 'COVIANCE'):
        la, wa = L(args[0]); lb, wb = L(args[1]); w = args[2][1]
        la0 = max(la, lb)
        w0 = wa if la >= lb else wb
        return (la0 + w - 1, f'{name}窗口{w}(+{w-1})→{w0}')
    if name == 'COUNT':
        lc, wc = L(args[0]); w = args[1][1]
        return (lc + w - 1, f'COUNT窗口{w}(+{w-1})→{wc}')
    if name == 'SUMIF':
        la, wa = L(args[0]); lc, wc = L(args[2]); w = args[1][1]
        l0 = max(la, lc); w0 = wa if la >= lc else wc
        return (l0 + w - 1, f'SUMIF窗口{w}(+{w-1})→{w0}')
    if name == 'FILTER':
        la, wa = L(args[0]); lc, wc = L(args[1])
        l0 = max(la, lc); w0 = wa if la >= lc else wc
        return (l0, f'FILTER按日历位掩码(不压缩时间轴, +0)→{w0}')
    if name == 'REGBETA':
        if len(args) == 3:
            w = args[2][1]
            children = [args[0], args[1]]
        elif len(args) == 2 and args[1][0] == 'FUNC' and args[1][1] == 'SEQUENCE':
            w = args[1][2][0][1]
            children = args  # includes SEQUENCE -> L=0
        else:
            raise ValueError(f'REGBETA arity {fmt(n)}')
        l0 = 0; w0 = '无'
        for c in children:
            lc, wc = L(c)
            if lc >= l0:
                l0, w0 = lc, wc
        return (l0 + w - 1, f'REGBETA窗口{w}样本(+{w-1})→{w0}')
    if name == 'REGRESI':
        # last arg is window n; preceding args are Y and X regressors
        w = args[-1][1]
        children = args[:-1]
        l0 = 0; w0 = '无'
        for c in children:
            lc, wc = L(c)
            if lc >= l0:
                l0, w0 = lc, wc
        return (l0 + w - 1, f'REGRESI窗口{w}样本({len(children)}个回归列, +{w-1})→{w0}')
    if name == 'CS_ROWMAX' or name == 'CS_ROWMIN':
        return L(args[0])
    raise ValueError(f'Unhandled node {n}')


def main():
    raw = json.load(open(sys.argv[1], encoding='utf-8'))
    out = []
    for i in range(1, 192):
        raw_s = raw[str(i)]['joined'] if isinstance(raw[str(i)], dict) else raw[str(i)]
        s_fix, _ = lexical_and_syntax_fix(i, raw_s)
        st = parse_str(s_fix)
        configs = [
            ('L_primary', dict(sma_mode='emit', ret_from_close=False, a54_n=5)),
            ('L_sma_minperiods_n', dict(sma_mode='window_n', ret_from_close=False, a54_n=5)),
            ('L_ret_from_close', dict(sma_mode='emit', ret_from_close=True, a54_n=5)),
            ('L_sma_conv_1e-4', dict(sma_mode='conv', ret_from_close=False, a54_n=5, sma_tol=1e-4)),
            ('L_sma_conv_1e-6', dict(sma_mode='conv', ret_from_close=False, a54_n=5, sma_tol=1e-6)),
        ]
        rec = {'num': i}
        for name, cfg in configs:
            a54 = cfg.pop('a54_n')
            ct = canonicalize(st, i, [], a54_n=a54, a165_mode='rolling_ts_n')
            rec[name] = lookback_closed(ct, **cfg)[0]
        out.append(rec)
    assert len(out) == 191 and [r['num'] for r in out] == list(range(1, 192))
    print(json.dumps(out, ensure_ascii=False))

if __name__ == '__main__':
    main()