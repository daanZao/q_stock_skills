"""qfq-backfill 核心决策（#211）：Universe 与 --end。"""

from datetime import datetime, timedelta, timezone

import pytest

from qstock_mcp.qfq_backfill import resolve_end, select_universe

_TZ8 = timezone(timedelta(hours=8))


def _at(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=_TZ8)


def test_select_universe_keeps_only_sh_sz_and_is_deterministic():
    universe = select_universe(
        ["600519", "830799", "000001", "920001", "430047", "600519"]
    )

    assert universe.codes == ("000001", "600519")
    assert universe.excluded == ("430047", "830799", "920001")


def test_resolve_end_rejects_today_before_close():
    with pytest.raises(ValueError, match="收盘后"):
        resolve_end("20261120", now=_at(2026, 11, 20, 14, 59))


def test_resolve_end_rejects_future_date():
    with pytest.raises(ValueError, match="晚于今天"):
        resolve_end("20261121", now=_at(2026, 11, 20, 20, 0))


def test_resolve_end_accepts_today_at_close():
    assert resolve_end("20261120", now=_at(2026, 11, 20, 15, 0)) == "20261120"


def test_resolve_end_accepts_past_date_before_close():
    assert resolve_end("20261119", now=_at(2026, 11, 20, 9, 30)) == "20261119"

