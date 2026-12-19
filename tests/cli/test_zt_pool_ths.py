"""zt_pool 换源后的旧 dataapi 边界 + strong_stocks 库内自算测试。

换源（issue #269，ADR 0024）：zt_pool 的生产路径已从旧同花顺数据接口薄封装
`qstock_cli.adapters.ths_adapter.ThsAdapter` 换成同花顺官方 fuyao REST
（`fuyao_adapter.FuyaoAdapter`）；新源生产路径的落库/台账/配置错误/CLI/`--probe`
断言全部在 `tests/cli/test_zt_pool_fuyao_path.py`。本文件只保留：

- 「旧 dataapi 封装代码仍在，但**不再被自动采集调用**」的断言（ADR 0024 §2 保留
  代码、不自动调用、不回退）；
- 注入适配器（测试缝）仍走原 fetch 路径 + `upsert_board_rows` 的边界（与新源无关）；
- strong_stocks 库内自算与 CLI/台账相关既有断言（与新源无关）。
"""

import psycopg2
import pytest
from psycopg2.extras import execute_values

from qstock_cli.adapters import fuyao_adapter, ths_adapter
from qstock_core.domain.fields import ZT_POOL_FIELDS
from qstock_core.utils.dates import trading_day_window, trading_days_between
from qstock_cli.ddl import ensure_schema
from qstock_cli.ledger import record_collection
from qstock_core.read_model.ledger import select_collection_log
from qstock_cli.repository import upsert_board_rows
from qstock_cli.tools_board import fetch_board_snapshot
from qstock_core.read_model.derived import HIGH_WINDOW_DAYS, MULTI_ZT_WINDOW_DAYS
from qstock_cli.tools_strong import compute_strong_rows

# 固定交易日（#243）：原先读 date.today()，非交易日跑必挂；
# 这些用例只关心「日」本身，不依赖今天是不是交易日。
TODAY = "20261201"


def _init(pg_test):
    conn = psycopg2.connect(pg_test)
    ensure_schema(conn)
    conn.close()


def _table_rows(pg_test, table, trade_date):
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM {table} WHERE trade_date = %s ORDER BY stock_code",
            (trade_date,),
        )
        cols = [d.name for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    conn.close()
    return rows


def _ledger(pg_test, section):
    conn = psycopg2.connect(pg_test)
    rows = select_collection_log(conn, trade_date=TODAY, section=section,
                                 limit=20)
    conn.close()
    return rows


class TestOldDataapiKeptButNotCalledByProduction:
    """旧 dataapi 薄封装保留代码（ADR 0024 §2），但自动采集不再调用、不回退。"""

    def test_old_dataapi_wrapper_code_still_present(self):
        assert ths_adapter.ThsAdapter.name == "ths"
        for name in ("fetch_pool_records", "parse_pool_payload", "probe"):
            assert callable(getattr(ths_adapter, name))
        # 旧映射模块同样保留（审计与迁移对照用）
        from qstock_cli.adapters._board_ths import map_ths_pool_rows

        assert callable(map_ths_pool_rows)

    def test_production_zt_pool_path_never_instantiates_ths_adapter(
        self, pg_test, monkeypatch
    ):
        _init(pg_test)

        def _forbidden(*a, **k):
            raise AssertionError("生产路径不得调用旧 dataapi ThsAdapter")

        monkeypatch.setattr(ths_adapter, "ThsAdapter", _forbidden)

        class _FakeFuyao:
            name = "fuyao"

            def fetch_zt_pool(self, trade_date):
                return [{"pool_type": "zt", "stock_code": "600519",
                         "stock_name": "贵州茅台"}]

            # #271 三池各自独立成败：dt/zb 也要有方法，否则会因缺方法落进
            # partial_error（不是我们要断言的语义）；当日两池为空属正常。
            def fetch_dt_pool(self, trade_date):
                return []

            def fetch_zb_pool(self, trade_date):
                return []

        monkeypatch.setattr(fuyao_adapter, "FuyaoAdapter",
                            lambda *a, **k: _FakeFuyao())
        result = fetch_board_snapshot(trade_date=TODAY, sections=["zt_pool"])
        section = result["sections"]["zt_pool"]
        assert section["status"] == "ok"
        assert section["source"] == "fuyao"  # 不是 "ths"
        assert section["rows"] == 1
        (log,) = _ledger(pg_test, "zt_pool")
        assert log["source"] == "fuyao"

    def test_injected_adapters_keep_old_fetch_path(self, pg_test):
        """注入适配器（测试缝）走原 fetch 路径：fake 无新源纪律语义。"""
        _init(pg_test)
        from tests.support.fakes import FakeBoardAdapter, ZT_POOL_ROWS

        result = fetch_board_snapshot(
            trade_date=TODAY, sections=["zt_pool"],
            adapters=[FakeBoardAdapter("fake")])
        assert result["sections"]["zt_pool"]["source"] == "fake"
        assert _table_rows(pg_test, "zt_pool", TODAY)[0]["stock_code"] == \
            ZT_POOL_ROWS[0]["stock_code"]


def _recent_days(n: int) -> list[str]:
    """项目交易日历中的最近 n 日（倒序）。"""
    return list(reversed(trading_days_between(*trading_day_window(n, TODAY))))


def _seed_daily(pg_test, code: str, closes: dict[str, float]):
    """固定 qfq 日线；closes: {trade_date: close}。"""
    conn = psycopg2.connect(pg_test)
    execute_values(
        conn.cursor(),
        "INSERT INTO stock_daily_qfq (stock_code, trade_date, close, change_percent,"
        " volume, amount, turnover_rate, adjustflag, source, value_origin) VALUES %s",
        [
            (code, day, float(close), 1.0, 1000, 5000.0, 2.0, 2,
             "fake", "upstream_qfq")
            for day, close in sorted(closes.items())
        ],
    )
    conn.commit()
    conn.close()


def _seed_zt_ledger(pg_test, days: list[str]):
    conn = psycopg2.connect(pg_test)
    for day in days:
        record_collection(
            conn, trade_date=day, section="zt_pool", status="ok", source="ths", rows=0,
        )
    conn.close()


def _seed_zt(pg_test, entries: list[tuple[str, str, int | None]]):
    """(stock_code, trade_date, consecutive_boards) 直接落 zt_pool。"""
    conn = psycopg2.connect(pg_test)
    rows = [
        {"pool_type": "zt", "stock_code": code, "stock_name": f"股{code}",
         "consecutive_boards": boards, "trade_date": d}
        for code, d, boards in entries
    ]
    upsert_board_rows(conn, "zt_pool", "trade_date",
                      ("pool_type", "stock_code"), ZT_POOL_FIELDS,
                      TODAY, rows)
    conn.close()


def _seed_stock_list(pg_test, codes: list[str]):
    conn = psycopg2.connect(pg_test)
    with conn.cursor() as cur:
        for code in codes:
            cur.execute(
                "INSERT INTO stock_list (stock_code, stock_name, source)"
                " VALUES (%s, %s, 'fake') ON CONFLICT (stock_code)"
                " DO UPDATE SET stock_name = EXCLUDED.stock_name",
                (code, f"名称{code}"))
    conn.commit()
    conn.close()


class TestStrongSelfCalc:
    def _seed_inputs(self, pg_test, with_ledger=True):
        """A=60日新高；B=近10日多次涨停（含今日）；C=无；D=次新股新高。

        days[0]=今日、days[-1]=最早（倒序）；60 日窗口 = days[:60]。
        """
        days = _recent_days(HIGH_WINDOW_DAYS)
        window = days
        recent10 = days[:MULTI_ZT_WINDOW_DAYS]
        ascending = {d: 10.0 + i * 0.1 for i, d in enumerate(reversed(window))}
        descending = {d: 10.0 - i * 0.01 for i, d in enumerate(reversed(window))}
        _seed_stock_list(pg_test, ["600001", "600002", "600003", "600004"])
        _seed_daily(pg_test, "600001", ascending)   # 今日 = 窗口最高收盘
        _seed_daily(pg_test, "600002", descending)  # 今日低于窗口最高
        _seed_daily(pg_test, "600003", descending)
        _seed_daily(pg_test, "600004",
                    {d: 5.0 + i * 0.1 for i, d in enumerate(reversed(days[:3]))})
        _seed_zt(pg_test, [
            ("600002", TODAY, 2),
            ("600002", recent10[3], 1),
            ("600002", recent10[6], 1),
        ])
        if with_ledger:
            _seed_zt_ledger(pg_test, days)

    def test_selfcalc_selects_and_reasons(self, pg_test):
        _init(pg_test)
        self._seed_inputs(pg_test)
        result = fetch_board_snapshot(trade_date=TODAY,
                                      sections=["strong_stocks"])
        assert result["status"] == "ok"
        section = result["sections"]["strong_stocks"]
        assert section["source"] == "selfcalc"
        assert section["status"] == "ok"
        assert section["rows"] > 0, section.get("input_gaps")
        rows = _table_rows(pg_test, "strong_stocks", TODAY)
        by_code = {r["stock_code"]: r for r in rows}
        assert set(by_code) == {"600001", "600002", "600004"}
        assert by_code["600001"]["reason"] == "60日新高"
        # ascending 序列今日 = 窗口最高收盘（值由 _seed_inputs 的窗口长度决定）
        assert by_code["600001"]["latest_price"] == pytest.approx(
            10.0 + (HIGH_WINDOW_DAYS - 1) * 0.1)
        assert "多次涨停" in by_code["600002"]["reason"]
        assert "3 次" in by_code["600002"]["reason"]
        assert by_code["600002"]["consecutive_boards"] == 2  # 取自今日 zt 行
        assert by_code["600002"]["stock_name"] == "名称600002"
        assert by_code["600004"]["reason"] == "60日新高"  # 次新股短窗口同样成立
        (log,) = _ledger(pg_test, "strong_stocks")
        assert log["status"] == "ok"
        assert log["source"] == "selfcalc"

    def test_missing_daily_is_no_data_not_failure(self, pg_test):
        _init(pg_test)
        result = fetch_board_snapshot(trade_date=TODAY,
                                      sections=["strong_stocks"])
        assert result["status"] == "ok"  # 非故障，不中止
        section = result["sections"]["strong_stocks"]
        assert section["status"] == "ok"
        assert section["empty_kind"] == "no_data_for_date"
        assert "跳过自算" in section["note"]
        assert _table_rows(pg_test, "strong_stocks", TODAY) == []
        (log,) = _ledger(pg_test, "strong_stocks")
        assert log["status"] == "empty"
        assert log["error_kind"] == "no_data_for_date"
        assert "selfcalc_skip" in (log["detail"] or "")

    def test_min_zt_count_threshold(self, pg_test):
        """涨停次数 < 阈值不入选（单独口径验证，不依赖 seed 组合）。"""
        _init(pg_test)
        days = _recent_days(HIGH_WINDOW_DAYS)
        window = days
        _seed_daily(pg_test, "600009",
                    {d: 10.0 - i * 0.01 for i, d in enumerate(reversed(window))})
        _seed_zt(pg_test, [("600009", TODAY, 1)])  # 仅 1 次涨停
        _seed_stock_list(pg_test, ["600009"])
        _seed_zt_ledger(pg_test, days)
        conn = psycopg2.connect(pg_test)
        rows = compute_strong_rows(conn, TODAY)
        conn.close()
        assert rows == []  # 非新高 + 涨停次数不足

    def test_schema_migration_idempotent(self, pg_test):
        """017/025 迁移幂等：ensure_schema 重复执行列不重复、列存在。"""
        _init(pg_test)
        _init(pg_test)  # 第二次执行全部 sql/*.sql（含 017/025 ALTER）
        conn = psycopg2.connect(pg_test)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT sealed_amount, reason_type, is_st, is_new,"
                " max_sealed_amount, turnover_rate, continue_day_text,"
                " last_limit_time FROM zt_pool LIMIT 0")
        conn.close()
