"""Independent reference simulator for AlphaPurify Exposures.py hand-checks.

Pure stdlib only (fractions.Fraction, decimal.Decimal, datetime, math).
NEVER imports AlphaPurify, polars, pandas, or numpy.

Input convention:
  rows: list of dicts with keys:
      "dt": naive datetime.datetime (bar timestamp)
      "sym": str
      "price": float | None (None == Polars null; float('nan') allowed only in
               cases explicitly flagged by caller via nan_mode; baseline exact
               simulator expects no float NaN in price/factor/exposures)
      "factor": float | None
      exposures passed via exposure_values: list per row in same order as
                `exposure_cols` (float | None)
  To avoid recomputing input semantics through AP, caller converts each float
  via Fraction(x) so reference arithmetic is exact rational over the exact IEEE
  float bit values handed to AP.

All z-scores use sample std (ddof=1, Polars default). Square roots and linear
solves use decimal.Decimal with 60-digit precision; linear algebra is an exact
rational-style RREF / independent-column Gauss-Jordan / nullspace projection
implemented here from scratch (zero external linear algebra).
"""

from datetime import datetime, timezone
from decimal import Decimal, localcontext
from fractions import Fraction

PREC = 60
ZERO = Decimal(0)
ONE = Decimal(1)
PIVOT_TOL = Decimal("1e-30")
EPOCH = datetime(1970, 1, 1)


def dt_to_us(dt: datetime) -> int:
    delta = dt - EPOCH
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def us_to_dt(us: int) -> datetime:
    from datetime import timedelta
    return EPOCH + timedelta(microseconds=us)


def d_of(x) -> Decimal:
    if isinstance(x, Decimal):
        return x
    if isinstance(x, Fraction):
        return Decimal(x.numerator) / Decimal(x.denominator)
    if isinstance(x, int):
        return Decimal(x)
    # float -> exact binary rational first, then Decimal
    fr = Fraction(x)
    return Decimal(fr.numerator) / Decimal(fr.denominator)


def f_of(x) -> Fraction:
    if isinstance(x, Fraction):
        return x
    if x is None:
        raise ValueError("cannot convert None to Fraction")
    return Fraction(x)


def rref(mat, tol=PIVOT_TOL):
    """Gauss-Jordan RREF with partial pivoting in Decimal. Returns (M, pivots)."""
    M = [list(r) for r in mat]
    nrows = len(M)
    ncols = len(M[0]) if nrows else 0
    pivots = []
    r = 0
    with localcontext() as ctx:
        ctx.prec = PREC
        for c in range(ncols):
            if r >= nrows:
                break
            p = max(range(r, nrows), key=lambda i: abs(M[i][c]))
            if abs(M[p][c]) < tol:
                continue
            M[r], M[p] = M[p], M[r]
            pv = M[r][c]
            M[r] = [v / pv for v in M[r]]
            for i in range(nrows):
                if i != r and abs(M[i][c]) >= tol:
                    fac = M[i][c]
                    M[i] = [M[i][j] - fac * M[r][j] for j in range(ncols)]
            pivots.append(c)
            r += 1
        M = [[ZERO if abs(v) < tol else v for v in row] for row in M]
    return M, pivots


def inv_matrix(mat):
    """Exact-decimal inverse via augmented Gauss-Jordan RREF."""
    n = len(mat)
    aug = [list(mat[i]) + [ONE if j == i else ZERO for j in range(n)] for i in range(n)]
    M, piv = rref(aug)
    if piv[:n] != list(range(n)):
        raise ValueError("matrix singular in inv_matrix")
    return [row[n:] for row in M]


def matmul(A, B):
    with localcontext() as ctx:
        ctx.prec = PREC
        nrows = len(A)
        inner = len(B)
        ncols = len(B[0]) if inner else 0
        Bt = [[B[i][j] for i in range(inner)] for j in range(ncols)]
        return [[sum((A[i][k] * Bt[j][k] for k in range(inner)), ZERO) for j in range(ncols)]
                for i in range(nrows)]


def ols_min_norm(X_dec, y_dec):
    """Minimum-norm least-squares solution in Decimal from scratch.

    beta_part: least-squares solution on independent pivot columns (others 0).
    Nullspace basis N from RREF of X; project beta_part off nullspace exactly:
      beta_min = beta_part - N^T (N N^T)^(-1) (N beta_part)
    """
    with localcontext() as ctx:
        ctx.prec = PREC
        m = len(X_dec)
        k = len(X_dec[0])
        _, piv = rref(X_dec)
        r = len(piv)
        B = [[row[c] for c in piv] for row in X_dec]
        Bt = [[B[i][j] for i in range(m)] for j in range(r)]
        G = matmul(Bt, B)
        Ginv = inv_matrix(G)
        Bty = [sum((Bt[j][i] * y_dec[i] for i in range(m)), ZERO) for j in range(r)]
        beta_B = [sum((Ginv[j][l] * Bty[l] for l in range(r)), ZERO) for j in range(r)]
        beta_part = [ZERO] * k
        for idx, col in enumerate(piv):
            beta_part[col] = beta_B[idx]
        # nullspace basis vectors from RREF of X
        M, _ = rref(X_dec)
        free_cols = [c for c in range(k) if c not in piv]
        if not free_cols:
            return beta_part
        basis = []
        for fc in free_cols:
            vec = [ZERO] * k
            vec[fc] = ONE
            for i, pc in enumerate(piv):
                vec[pc] = -M[i][fc]
            basis.append(vec)
        # Gram of basis (q x q)
        q = len(basis)
        Gram = [[sum((basis[a][j] * basis[b][j] for j in range(k)), ZERO) for b in range(q)]
                for a in range(q)]
        Gram_inv = inv_matrix(Gram)
        Nb = [sum((basis[a][j] * beta_part[j] for j in range(k)), ZERO) for a in range(q)]
        coeff = [sum((Gram_inv[a][b] * Nb[b] for b in range(q)), ZERO) for a in range(q)]
        out = list(beta_part)
        for j in range(k):
            sub = sum((coeff[a] * basis[a][j] for a in range(q)), ZERO)
            out[j] = beta_part[j] - sub
        return out


def zscore(vals):
    """Polars z-score (ddof=1) on list of Fraction/None -> list of Fraction-ish Decimal or None.

    Returns list of Decimal or None (when n<2 std is None -> null in Polars;
    when std==0 -> NaN marker float('nan')). Uses Decimal precision PREC.
    """
    with localcontext() as ctx:
        ctx.prec = PREC
        non_null = [v for v in vals if v is not None]
        n = len(non_null)
        if n < 2:
            return [None for _ in vals]
        fr_vals = [f_of(v) for v in non_null]
        mean_fr = sum(fr_vals, Fraction(0)) / n
        var_fr = sum(((v - mean_fr) ** 2 for v in fr_vals), Fraction(0)) / (n - 1)
        mean_d = d_of(mean_fr)
        if var_fr == 0:
            return [None if v is None else float("nan") for v in vals]
        var_d = d_of(var_fr)
        std_d = var_d.sqrt()
        out = []
        for v in vals:
            if v is None:
                out.append(None)
            else:
                out.append((d_of(f_of(v)) - mean_d) / std_d)
        return out


def pearson(xs, ys):
    """Pearson correlation (pandas .corr semantics, ddof-invariant) -> float."""
    with localcontext() as ctx:
        ctx.prec = PREC
        pairs = [(d_of(x), d_of(y)) for x, y in zip(xs, ys)
                 if x is not None and y is not None and x == x and y == y]
        n = len(pairs)
        if n < 2:
            return float("nan")
        mx = sum((p[0] for p in pairs), ZERO) / n
        my = sum((p[1] for p in pairs), ZERO) / n
        sxx = sum(((p[0] - mx) ** 2 for p in pairs), ZERO)
        syy = sum(((p[1] - my) ** 2 for p in pairs), ZERO)
        sxy = sum(((p[0] - mx) * (p[1] - my) for p in pairs), ZERO)
        if sxx == 0 or syy == 0:
            return float("nan")
        return float(sxy / (sxx * syy).sqrt())


def _prepare_base(rows, exposure_cols, price_key="price", factor_key="factor",
                  fac_shift=None, price_zero_to_null=True):
    """Simulate __init__ + price/fut_ret computation shared by PE and Pure.

    Returns (base_rows_sorted_by_sym_dt, td_us).
    Each base row: dict(sym, dt_us, day_ord, price (Fraction|None), price0_as_null,
                        fac (Fraction|None), expo (list of Fraction|None),
                        raw_index, fut_ret (Fraction|None for 1-shift... set by caller))
    """
    # __init__ drop_nulls([trade_date, symbol, price] + exposure_cols):
    # NOTE: factor_name is NOT in __init__ drop_nulls!
    clean = []
    for idx, r in enumerate(rows):
        ex_vals = r["expos"]
        if r["dt"] is None or r["sym"] is None or r[price_key] is None or any(v is None for v in ex_vals):
            continue
        clean.append({
            "sym": r["sym"],
            "dt_us": dt_to_us(r["dt"]),
            "day_ord": r["dt"].date().toordinal(),
            "price_raw": f_of(r[price_key]),
            "fac_raw": None if r[factor_key] is None else f_of(r[factor_key]),
            "expo_raw": [f_of(v) for v in ex_vals],
            "src_idx": idx,
        })
    clean.sort(key=lambda b: (b["sym"], b["dt_us"]))
    if len(clean) < 2:
        raise ValueError("fewer than 2 rows in sorted base_df (AP would IndexError on [1])")
    td_us = clean[1]["dt_us"] - clean[0]["dt_us"]

    # fac_shift truthy check (0 and None both skip; negative shifts allowed in AP)
    by_sym = {}
    for b in clean:
        by_sym.setdefault(b["sym"], []).append(b)
    if fac_shift:
        k = fac_shift
        for s, lst in by_sym.items():
            for u, b in enumerate(lst):
                src = u - k
                if src < 0 or src >= len(lst):
                    b["fac"] = None
                    b["expo"] = [None] * len(exposure_cols)
                else:
                    b["fac"] = lst[src]["fac_raw"]
                    b["expo"] = list(lst[src]["expo_raw"])
    else:
        for b in clean:
            b["fac"] = b["fac_raw"]
            b["expo"] = list(b["expo_raw"])

    # price 0 -> null for denominator; shift(period) of raw price checked == 0
    for s, lst in by_sym.items():
        for u, b in enumerate(lst):
            p_cur = b["price_raw"]
            b["p_cur_eff"] = None if p_cur == 0 else p_cur
            # caller attaches lag_price per period (shift by row position on clean rows)
    return clean, by_sym, td_us


def _fut_ret_list(by_sym, period):
    for s, lst in by_sym.items():
        for u, b in enumerate(lst):
            src = u - period
            p_lag = None if src < 0 else lst[src]["price_raw"]
            if p_lag == 0:
                p_lag_eff = None
            else:
                p_lag_eff = p_lag
            if b["p_cur_eff"] is None or p_lag_eff is None:
                b[f"fut_ret_{period}"] = None
            else:
                r = p_lag_eff / b["p_cur_eff"] - 1
                if r == -1:
                    r = None
                b[f"fut_ret_{period}"] = r


def _day_last_map(clean):
    m = {}
    for b in clean:
        key = (b["sym"], b["day_ord"])
        if key not in m or b["dt_us"] > m[key]:
            m[key] = b["dt_us"]
    return m


def _to_f64(v):
    if v is None:
        return None
    return float(v)


def simulate_pe(rows, exposure_cols, rebalance_period=1, bins=5, position="l",
                overnight="on", fac_shift=None, factor_key="factor", price_key="price"):
    """Exact reference of PortfolioExposures.calc_stats (Exposures.py:188-400)."""
    clean, by_sym, td_us = _prepare_base(rows, exposure_cols, price_key, factor_key, fac_shift)
    _fut_ret_list(by_sym, rebalance_period)
    all_dates = sorted({b["dt_us"] for b in clean})
    reb_dates = set(all_dates[::rebalance_period])
    day_last = _day_last_map(clean)

    kept = []
    for b in clean:
        is_on = (b["dt_us"] + rebalance_period * td_us) > day_last[(b["sym"], b["day_ord"])]
        b["is_overnight"] = is_on
        in_reb = b["dt_us"] in reb_dates
        if overnight == "on":
            mask = in_reb
        elif overnight == "off":
            mask = ((not is_on) or in_reb)
        elif overnight == "only":
            mask = (is_on or in_reb)
        else:
            raise UnboundLocalError("AP mask unbound for invalid overnight")
        if mask:
            kept.append(b)

    # z-score exposure_cols per date over kept rows, then drop_nulls([factor]+exposures)
    by_date = {}
    for b in kept:
        by_date.setdefault(b["dt_us"], []).append(b)
    z_by_id = {}
    for dt_us, grp in by_date.items():
        zcols = [zscore([g["expo"][j] for g in grp]) for j in range(len(exposure_cols))]
        for i, g in enumerate(grp):
            z_by_id[id(g)] = [zcols[j][i] for j in range(len(exposure_cols))]

    df = []
    for b in kept:
        zv = z_by_id[id(b)]
        # drop_nulls at :255 on factor + exposures (z null if n<2; NaN float kept in AP -> our
        # non-NaN test cases never hit NaN here)
        if b["fac"] is None or any(v is None for v in zv):
            continue
        b["z"] = zv
        df.append(b)

    # n_stocks & quantile per date (lines 258-278), then drop_nulls(["fut_ret"]) (:279)
    by_date2 = {}
    for b in df:
        by_date2.setdefault(b["dt_us"], []).append(b)
    per_date_meta = {}
    ols_df = []
    for dt_us, grp in by_date2.items():
        # rank descending=True; unique factor values in exact hand-check cases
        srt = sorted(grp, key=lambda g: (-g["fac"], g["sym"]))
        n_stocks = len(grp)
        for pos_idx, b in enumerate(srt):
            q = int((Fraction(pos_idx * bins, n_stocks)).numerator // (Fraction(pos_idx * bins, n_stocks)).denominator) + 1
            if q > bins:
                q = bins
            b["quantile"] = q
            b["pos_index"] = pos_idx
        pre_fut_null_n = sum(1 for b in srt if b[f"fut_ret_{rebalance_period}"] is not None)
        kept_fut = [b for b in srt if b[f"fut_ret_{rebalance_period}"] is not None]
        ols_df.extend(kept_fut)
        q1_all = [b["sym"] for b in srt if b["quantile"] == 1]
        q1_after = [b["sym"] for b in kept_fut if b["quantile"] == 1]
        qb_after = [b for b in kept_fut if b["quantile"] == bins]
        per_date_meta[dt_us] = {
            "n_stocks_denominator": n_stocks,
            "n_ols_rows": len(kept_fut),
            "q1_before_fut_null_drop": sorted(q1_all),
            "q1_members_used": sorted(q1_after),
            "q_bins_members_used": [b["sym"] for b in qb_after],
            "q1_realized_ap_window": (float(sum((b[f"fut_ret_{rebalance_period}"] for b in kept_fut if b["quantile"] == 1), Fraction(0))) / len(q1_after)) if q1_after else None,
            "q_bins_realized_ap_window": (float(sum((b[f"fut_ret_{rebalance_period}"] for b in qb_after), Fraction(0))) / len(qb_after)) if qb_after else None,
        }

    # mean_df (positions l/s/ls)
    ols_by_date = {}
    for b in ols_df:
        ols_by_date.setdefault(b["dt_us"], []).append(b)

    K = len(exposure_cols)
    mean_rows = {}
    for dt_us, grp in ols_by_date.items():
        ex_means = []
        for j in range(K):
            vals = []
            for b in grp:
                q = b["quantile"]
                if position == "l":
                    if q == 1:
                        vals.append(b["z"][j])
                elif position == "s":
                    if q == bins:
                        vals.append(-b["z"][j])
                elif position == "ls":
                    if q == 1:
                        vals.append(b["z"][j])
                    elif q == bins:
                        vals.append(-b["z"][j])
            ex_means.append(sum(vals, ZERO) / len(vals) if vals else None)
        mean_rows[dt_us] = ex_means

    # OLS per date on ols_by_date; exact min-norm solution
    beta_by_date = {}
    for dt_us, grp in ols_by_date.items():
        y = [d_of(b[f"fut_ret_{rebalance_period}"]) for b in grp]
        X = [[ONE] + [d_of(v) for v in b["z"]] for b in grp]
        beta_by_date[dt_us] = ols_min_norm(X, y)

    dates_sorted = sorted(dt for dt in mean_rows if dt in beta_by_date)
    out_rows = []
    cum_attr = [Decimal(1)] * K
    cum_inter = Decimal(1)
    cum_port = Decimal(1)
    cum_cols_per_f = [Decimal(1)] * K
    for dt_us in dates_sorted:
        expo = [d_of(v) if v is not None else ZERO for v in mean_rows[dt_us]]
        beta_vec = beta_by_date[dt_us]  # [intercept, beta_1..beta_K]
        # AP fill_null(0).fill_nan(0) on result_df before products:
        inter = Decimal(0) if beta_vec[0] is None else beta_vec[0]
        slopes = [Decimal(0) if v is None else v for v in beta_vec[1:]]
        attr = [expo[j] * slopes[j] for j in range(K)]
        for j in range(K):
            cum_cols_per_f[j] *= (Decimal(1) + attr[j])
        cum_inter *= (Decimal(1) + inter)
        port_ret = inter + sum(attr, ZERO)
        cum_port *= (Decimal(1) + port_ret)
        row = {"dt_us": dt_us, "intercept": float(inter), "portfolio_ret": float(port_ret)}
        for j, f in enumerate(exposure_cols):
            row[f"{f}_expo"] = float(expo[j])
            row[f] = float(slopes[j])
            row[f"{f}_attr"] = float(attr[j])
            row[f"{f}_cum_ret"] = float(cum_cols_per_f[j] - Decimal(1))
        row["intercept_cum_ret"] = float(cum_inter - Decimal(1))
        row["portfolio_cum_ret"] = float(cum_port - Decimal(1))
        out_rows.append(row)
    return out_rows, per_date_meta


def simulate_pure(rows, exposure_cols, factor_name, overnight="on", fac_shift=None,
                  factor_key="factor", price_key="price"):
    """Exact reference of PureExposures.calc_stats (Exposures.py:807-989) for non-NaN inputs."""
    clean, by_sym, td_us = _prepare_base(rows, exposure_cols, price_key, factor_key, fac_shift)
    _fut_ret_list(by_sym, 1)
    day_last = _day_last_map(clean)

    kept = []
    for b in clean:
        is_on = (b["dt_us"] + td_us) > day_last[(b["sym"], b["day_ord"])]
        if overnight == "off":
            mask = not is_on
        elif overnight == "only":
            mask = is_on
        else:
            mask = True  # "on" or any invalid string (no branch in AP)
        if mask:
            kept.append(b)

    by_date = {}
    for b in kept:
        by_date.setdefault(b["dt_us"], []).append(b)

    K = len(exposure_cols)
    cols_all = exposure_cols + [factor_name]
    z_map = {}
    for dt_us, grp in by_date.items():
        zcols = [zscore([g["expo"][j] for g in grp]) for j in range(K)] + \
                [zscore([g["fac"] for g in grp])]
        for i, g in enumerate(grp):
            z_map[id(g)] = [zc[i] for zc in zcols]

    df = []
    for b in kept:
        zv = z_map[id(b)]  # first K exposures, last factor z
        if b["fac"] is None or any(v is None for v in zv):
            continue
        # model NaN detection: z NaN only when constant column (std=0)
        b["z_expo"] = zv[:K]
        b["z_fac"] = zv[K]
        df.append(b)

    # weights & mean_df per date (weight = z_fac / sum(abs(z_fac)))
    df_by_date = {}
    for b in df:
        df_by_date.setdefault(b["dt_us"], []).append(b)
    mean_rows = {}
    weights_by_date = {}
    for dt_us, grp in df_by_date.items():
        denom = sum((abs(g["z_fac"]) for g in grp), ZERO)
        ws = [g["z_fac"] / denom for g in grp]
        weights_by_date[dt_us] = [(grp[i]["sym"], ws[i]) for i in range(len(grp))]
        mean_rows[dt_us] = [sum((ws[i] * grp[i]["z_expo"][j] for i in range(len(grp))), ZERO)
                            for j in range(K)]

    # OLS per date: NOTE df includes rows with fut_ret None (never dropped in Pure!).
    # If any y is null -> Polars to_numpy gives NaN -> beta all NaN -> result_df.fill_nan(0) -> 0.
    beta_by_date = {}
    ols_n_by_date = {}
    null_fut_n_by_date = {}
    for dt_us, grp in df_by_date.items():
        ols_n_by_date[dt_us] = len(grp)
        null_cnt = sum(1 for g in grp if g["fut_ret_1"] is None)
        null_fut_n_by_date[dt_us] = null_cnt
        if null_cnt > 0:
            beta_by_date[dt_us] = [Decimal(0)] * (K + 1)
        else:
            y = [d_of(g["fut_ret_1"]) for g in grp]
            X = [[ONE] + [d_of(v) for v in g["z_expo"]] for g in grp]
            beta_by_date[dt_us] = ols_min_norm(X, y)

    dates_sorted = sorted(dt for dt in mean_rows if dt in beta_by_date)
    out_rows = []
    cum_f = [Decimal(1)] * K
    cum_alpha = Decimal(1)
    cum_port = Decimal(1)
    for dt_us in dates_sorted:
        expo = mean_rows[dt_us]
        bvec = beta_by_date[dt_us]
        inter, slopes = bvec[0], bvec[1:]
        attr = [expo[j] * slopes[j] for j in range(K)]
        for j in range(K):
            cum_f[j] *= (Decimal(1) + attr[j])
        cum_alpha *= (Decimal(1) + inter)
        port_ret = inter + sum(attr, ZERO)
        cum_port *= (Decimal(1) + port_ret)
        row = {"dt_us": dt_us, "intercept": float(inter), "portfolio_ret": float(port_ret),
               f"{factor_name}_cum_ret": float(cum_port - Decimal(1)), "Alpha": float(cum_alpha - Decimal(1))}
        for j, f in enumerate(exposure_cols):
            row[f"{f}_expo"] = float(expo[j])
            row[f] = float(slopes[j])
            row[f"{f}_attr"] = float(attr[j])
            row[f"{f}_cum_ret"] = float(cum_f[j] - Decimal(1))
        out_rows.append(row)

    meta = {
        "per_date": {dt_us: {"n_ols_rows": ols_n_by_date[dt_us],
                             "n_null_fut_ret_in_ols": null_fut_n_by_date[dt_us]} for dt_us in dates_sorted},
        "weights_by_date": weights_by_date,
    }
    # correlation reference on df after drop_nulls (same rows as df_by_date, includes null fut_ret rows)
    corr_df_rows = []
    for dt_us in sorted(df_by_date):
        grp = df_by_date[dt_us]
        # Pearson corr of z_fac vs z_expo[j] == Pearson corr of fac vs expo[j] on grp
        rec = {"dt_us": dt_us}
        for j, f in enumerate(exposure_cols):
            rec[f] = pearson([g["fac"] for g in grp], [g["expo"][j] for g in grp])
        corr_df_rows.append(rec)
    pooled_cols = [factor_name] + exposure_cols
    corr_mat = []
    for a in pooled_cols:
        row_c = []
        for b in pooled_cols:
            va = [g["z_fac"] if a == factor_name else g["z_expo"][exposure_cols.index(a)] for g in df]
            vb = [g["z_fac"] if b == factor_name else g["z_expo"][exposure_cols.index(b)] for g in df]
            row_c.append(pearson(va, vb))
        corr_mat.append({"col": a, "values": row_c})
    return out_rows, meta, corr_df_rows, {"columns": pooled_cols, "rows": corr_mat}
