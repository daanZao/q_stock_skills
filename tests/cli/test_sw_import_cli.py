"""行业导入 CLI 切片测试（issue #238）：sw-dict --file 与 sw-meta。

用 fake 核心函数与 fake ensure_schema 验证精确调用顺序、stdout JSON 与退出码，
不触真实 PG 或上游。
"""

import json

import pytest

from qstock_cli import scheduler, tools_init


class _FakeConn:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def _patch_db(monkeypatch, events):
    conn = _FakeConn()

    def fake_connect():
        return conn, None

    def fake_ensure_schema(c):
        assert c is conn
        events.append("ensure_schema")
        return ["001.sql"]

    monkeypatch.setattr(scheduler, "connect", fake_connect)
    monkeypatch.setattr(scheduler, "ensure_schema", fake_ensure_schema)
    return conn


def _run(capsys, argv):
    rc = scheduler.main(argv)
    out = json.loads(capsys.readouterr().out)
    return rc, out


def test_sw_dict_file_mode_calls_import_with_fixed_sw(monkeypatch, capsys):
    events = []
    conn = _patch_db(monkeypatch, events)

    def fake_import(source_system, file_path):
        events.append(("import_board_classification", source_system, file_path))
        return {
            "status": "ok",
            "tool": "import_board_classification",
            "stocks": 3,
            "deleted": 0,
            "inserted": 4,
        }

    monkeypatch.setattr(tools_init, "import_board_classification", fake_import)
    monkeypatch.setattr(
        tools_init,
        "refresh_sw_dict",
        lambda *a, **k: pytest.fail("file 模式不得调用在线刷新"),
    )
    path = "/tmp/StockClassifyUse_stock.xls"

    rc, out = _run(capsys, ["sw-dict", "--file", path])

    assert rc == 0
    assert events == ["ensure_schema", ("import_board_classification", "sw", path)]
    assert conn.closed is True
    assert out == {
        "job": "sw-dict",
        "status": "ok",
        "tool": "import_board_classification",
        "stocks": 3,
        "deleted": 0,
        "inserted": 4,
    }


def test_sw_dict_default_online_mode(monkeypatch, capsys):
    events = []
    conn = _patch_db(monkeypatch, events)

    def fake_refresh(*, url=None):
        events.append(("refresh_sw_dict", url))
        return {
            "status": "ok",
            "tool": "refresh_sw_dict",
            "url": "https://example/class.xls",
            "source": "swsresearch",
            "stocks": 2,
            "deleted": 0,
            "inserted": 2,
        }

    monkeypatch.setattr(tools_init, "refresh_sw_dict", fake_refresh)

    rc, out = _run(capsys, ["sw-dict"])

    assert rc == 0
    assert events == ["ensure_schema", ("refresh_sw_dict", None)]
    assert conn.closed is True
    assert out["job"] == "sw-dict"
    assert out["status"] == "ok"
    assert out["source"] == "swsresearch"


def test_sw_dict_explicit_url_passthrough(monkeypatch, capsys):
    events = []
    _patch_db(monkeypatch, events)
    url = "https://example/custom.xls"

    monkeypatch.setattr(
        tools_init,
        "refresh_sw_dict",
        lambda *, url=None: (
            events.append(("refresh_sw_dict", url))
            or {"status": "ok", "url": url}
        ),
    )

    rc, out = _run(capsys, ["sw-dict", "--url", url])

    assert rc == 0
    assert events == ["ensure_schema", ("refresh_sw_dict", url)]
    assert out["job"] == "sw-dict"
    assert out["status"] == "ok"


def test_sw_meta_calls_core_after_ensure_schema(monkeypatch, capsys):
    events = []
    conn = _patch_db(monkeypatch, events)

    def fake_meta():
        events.append("import_sw_industry_meta")
        return {
            "status": "ok",
            "tool": "import_sw_industry_meta",
            "params": {},
            "rows": 7,
        }

    monkeypatch.setattr(tools_init, "import_sw_industry_meta", fake_meta)

    rc, out = _run(capsys, ["sw-meta"])

    assert rc == 0
    assert events == ["ensure_schema", "import_sw_industry_meta"]
    assert conn.closed is True
    assert out == {
        "job": "sw-meta",
        "status": "ok",
        "tool": "import_sw_industry_meta",
        "params": {},
        "rows": 7,
    }


def test_sw_dict_url_and_file_are_mutually_exclusive(monkeypatch):
    events = []
    _patch_db(monkeypatch, events)
    monkeypatch.setattr(
        tools_init,
        "refresh_sw_dict",
        lambda *a, **k: pytest.fail("互斥参数错误不得调用核心"),
    )
    monkeypatch.setattr(
        tools_init,
        "import_board_classification",
        lambda *a, **k: pytest.fail("互斥参数错误不得调用核心"),
    )

    with pytest.raises(SystemExit) as exc:
        scheduler.main(["sw-dict", "--url", "https://example/x.xls", "--file", "/tmp/x.xls"])

    assert exc.value.code == 2
    assert events == []


@pytest.mark.parametrize(
    "argv, patch_name, patch_result",
    [
        (
            ["sw-dict", "--file", "/tmp/x.xls"],
            "import_board_classification",
            {"status": "error", "error": "成分字典导入失败: boom"},
        ),
        (
            ["sw-meta"],
            "import_sw_industry_meta",
            {"status": "error", "error": "行业名称表种子导入失败: boom"},
        ),
    ],
)
def test_core_error_exits_1(
    monkeypatch, capsys, argv, patch_name, patch_result
):
    events = []
    _patch_db(monkeypatch, events)
    monkeypatch.setattr(
        tools_init,
        patch_name,
        lambda *a, **k: events.append("core") or patch_result,
    )

    rc, out = _run(capsys, argv)

    assert rc == 1
    assert events == ["ensure_schema", "core"]
    assert out["status"] == "error"
    assert out["error"] == patch_result["error"]
    assert out["job"] == argv[0]


def test_ensure_schema_failure_stops_before_core(monkeypatch, capsys):
    conn = _FakeConn()
    monkeypatch.setattr(scheduler, "connect", lambda: (conn, None))

    def fail_schema(c):
        raise RuntimeError("ddl failed")

    monkeypatch.setattr(scheduler, "ensure_schema", fail_schema)
    monkeypatch.setattr(
        tools_init,
        "import_sw_industry_meta",
        lambda *a, **k: pytest.fail("ensure_schema 失败不得调用核心"),
    )

    rc, out = _run(capsys, ["sw-meta"])

    assert rc == 1
    assert conn.closed is True
    assert out["status"] == "error"
    assert out["job"] == "sw-meta"
    assert "ddl failed" in out["error"]
