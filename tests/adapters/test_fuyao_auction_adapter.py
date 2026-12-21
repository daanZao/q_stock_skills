"""fuyao 集合竞价快照 `auction/snapshot` 适配器测试（issue #328，Spec #309 簇 B 行 B1）。

全离线、不触网：HTTP 层以 monkeypatch 替换 `urllib.request.urlopen`，等待以注入的
sleep 记录器断言（不读墙钟、不真睡）。本套件不触 PG。

fixture `tests/fixtures/fuyao/auction_snapshot.json` 取自 **2026-12-20 14:00 CST 的
一次真实只读探针响应**（`stage=final&thscodes=600519.SH,000001.SZ`，HTTP 200 /
`code=0`，2 行；仅删去 `request_id`）。该次样本同时是两条换算判据的出处：

- `auction_volume` 上游单位是**手、且可带小数**：`auction_amount / auction_price /
  auction_volume == 100`（600519：53,342,000/1490/358），且「手×100 股 ÷
  （float_market_cap / last_price）流通股本 ×100」与 `auction_turnover_pct` 自洽
  （600519 0.00286 vs 0.0029、000001 0.00257 vs 0.0026）→ 落库按 ADR 0008
  `round(手 × 100)` 换算成**股**。同轮追加的 6 行样本（2026-12-20，含 4 只北交所：
  920002/920118/920008/920016）全部同为 100，并出现 58.79 / 156.75 这种两位小数手；
  **1/11 行**（920097.BJ N泓毅，新股首日）额/价只与「量已是股」自洽 → 置 NULL 不猜
  并计数（`volume_unit_anomalies`）。
- `auction_pct` 是**百分数值**：`(auction_price - pre_close_price)/pre_close_price*100`
  = 0.2422 / -0.2547 与响应逐字相等 → 原值直传不换算。
"""

import json
import urllib.error
import urllib.parse

import pytest

from qstock_cli.adapters import fuyao_adapter
from qstock_cli.adapters.fuyao_adapter import (
    AUCTION_BATCH_MAX,
    AUCTION_SNAPSHOT_PATH,
    AUCTION_STAGE_FINAL,
    FuyaoAdapter,
    map_auction_snapshot_result,
    map_auction_snapshot_rows,
)
from qstock_core.domain.errors import FetchError, fetch_failure_kind
from qstock_core.domain.fields import AUCTION_SNAPSHOT_FIELDS
from tests.support.fixtures import fixtures

FIXTURES = fixtures("fuyao")
API_KEY = "test-api-key"
FIXTURE = "auction_snapshot.json"
SNAP_TS = 1797746302857  # fixture 的 data.timestamp（固定常量，不读时钟）
TOKENS = ["600519.SH", "000001.SZ"]


def _payload(name: str = FIXTURE) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeResponse:
    def __init__(self, status: int, body: str):
        self.status = status
        self._body = body.encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class ScriptedUrlopen:
    """按脚本回放 (status, body) 或异常；记录每次请求的完整 URL 与请求头。"""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests: list[tuple[str, dict]] = []

    def __call__(self, req, timeout=None):
        self.requests.append((req.full_url, dict(req.header_items())))
        if not self._responses:
            raise AssertionError("请求次数超出脚本预期")
        outcome = self._responses.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        status, body = outcome
        return FakeResponse(status, body)

    def queries(self) -> list[dict]:
        return [
            {k: v[0] for k, v in urllib.parse.parse_qs(
                urllib.parse.urlparse(url).query).items()}
            for url, _ in self.requests
        ]


def _install(monkeypatch, responses) -> ScriptedUrlopen:
    scripted = ScriptedUrlopen(responses)
    monkeypatch.setattr(fuyao_adapter.urllib.request, "urlopen", scripted)
    return scripted


@pytest.fixture(autouse=True)
def _api_key_env(monkeypatch, tmp_path):
    """本文件默认给足 Key，并把 `.env` 定位钉到不存在的文件（避免本机 .env 渗入）。"""
    monkeypatch.setenv(fuyao_adapter.API_KEY_ENV, API_KEY)
    monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))


def _adapter(sleeps: list[float] | None = None) -> FuyaoAdapter:
    return FuyaoAdapter(sleep=(sleeps if sleeps is not None else []).append)


class TestMapping:
    def test_maps_exactly_all_columns(self):
        rows = map_auction_snapshot_rows(_payload()["data"]["item"])
        assert len(rows) == 2
        assert set(rows[0]) == set(AUCTION_SNAPSHOT_FIELDS)
        assert len(AUCTION_SNAPSHOT_FIELDS) == 15

    def test_percent_values_pass_through_unchanged(self):
        rows = map_auction_snapshot_rows(_payload()["data"]["item"])
        first, second = rows
        assert first["auction_pct"] == 0.2422  # 百分数值原值直传（不 ÷100、不 ×100）
        assert second["auction_pct"] == -0.2547
        assert first["auction_turnover_pct"] == 0.0029
        assert first["auction_yesterday_ratio_pct"] == 1.4973
        assert first["auction_volume_ratio"] == 1.692

    def test_volume_lots_convert_to_shares(self):
        """上游 `auction_volume` 是手 → 落库按 ADR 0008 换算成股（×100）。"""
        first, second = map_auction_snapshot_rows(_payload()["data"]["item"])
        assert first["auction_volume"] == 35_800
        assert second["auction_volume"] == 498_600

    def test_fractional_lots_round_to_whole_shares(self):
        """北交所最小申报 1 股 → 上游出现两位小数手（实测 58.79 / 156.75 手）。"""
        rows = map_auction_snapshot_rows([
            {"thscode": "920002.BJ", "auction_price": 46.12, "auction_volume": 58.79,
             "auction_amount": 271139.48},
            {"thscode": "920016.BJ", "auction_price": 10.82, "auction_volume": 156.75,
             "auction_amount": 169603.5},
        ])
        assert rows[0]["auction_volume"] == 5_879  # 不是 5,800（`_int` 会截掉小数手）
        assert rows[1]["auction_volume"] == 15_675

    def test_self_contradictory_volume_row_is_nulled_and_counted(self):
        """实测 1/11 行（920097.BJ 新股首日）：额/价只与「量已是股」自洽 → 置 NULL 不猜。"""
        items = [
            {"thscode": "920097.BJ", "auction_price": 15.11, "auction_volume": 958000.0,
             "auction_amount": 14476362.0},
            {"thscode": "600000.SH", "auction_price": 10.5, "auction_volume": 3022.0,
             "auction_amount": 3173100.0},
        ]
        result = map_auction_snapshot_result(items)
        assert result["volume_unit_anomalies"] == 1
        rows = {r["thscode"]: r for r in result["rows"]}
        assert rows["920097.BJ"]["auction_volume"] is None
        assert rows["600000.SH"]["auction_volume"] == 302_200

    def test_volume_without_amount_or_price_is_converted_without_anomaly(self):
        rows = map_auction_snapshot_rows([{"thscode": "600000.SH", "auction_volume": 25.0}])
        assert rows[0]["auction_volume"] == 2_500
        assert map_auction_snapshot_result(
            [{"thscode": "600000.SH", "auction_volume": 25.0}]
        )["volume_unit_anomalies"] == 0

    def test_amount_and_market_cap_yuan_to_wan(self):
        first, second = map_auction_snapshot_rows(_payload()["data"]["item"])
        assert first["auction_amount"] == pytest.approx(5334.2)  # 元 ÷10000 → 万元
        assert second["auction_amount"] == pytest.approx(585.855)
        assert first["float_market_cap"] == pytest.approx(189567374.30204402)
        assert second["float_market_cap"] == pytest.approx(22704651.439469998)

    def test_prices_and_unmatched_pass_through(self):
        first, second = map_auction_snapshot_rows(_payload()["data"]["item"])
        assert first["thscode"] == "600519.SH"
        assert first["ticker"] == "600519"
        assert first["name"] == "XD贵州茅"  # 展位名原样（XD 前缀不剥离）
        assert first["auction_price"] == 1490.0
        assert first["pre_close_price"] == 1486.4
        assert first["open_price"] == 1490.0
        assert first["last_price"] == 1516.44
        # 未匹配量：上游原值不换算、可负（单位未证实 → 待验证）
        assert first["auction_unmatched"] == 3.0
        assert second["auction_unmatched"] == -1978.0

    def test_missing_or_dash_fields_become_none(self):
        """宽容解析：未见证/缺失/`-`/空串一律 None，不补造、不抛错。"""
        rows = map_auction_snapshot_rows([{"thscode": "600000.SH", "auction_pct": "-",
                                          "auction_volume": ""}])
        assert set(rows[0]) == set(AUCTION_SNAPSHOT_FIELDS)
        assert rows[0]["thscode"] == "600000.SH"
        assert all(rows[0][f] is None for f in AUCTION_SNAPSHOT_FIELDS if f != "thscode")

    def test_missing_thscode_rejects_whole_batch(self):
        with pytest.raises(FetchError) as excinfo:
            map_auction_snapshot_rows([{"ticker": "600000"}, {"name": "缺代码"}])
        assert "thscode" in str(excinfo.value)

    def test_malformed_thscode_rejects_whole_batch(self):
        with pytest.raises(FetchError):
            map_auction_snapshot_rows([{"thscode": "600519"}])  # 缺交易所后缀

    def test_lowercase_thscode_is_normalised(self):
        rows = map_auction_snapshot_rows([{"thscode": " 600000.sh "}])
        assert rows[0]["thscode"] == "600000.SH"


class TestFetchRequest:
    def test_request_shape_and_meta(self, monkeypatch):
        scripted = _install(monkeypatch, [(200, json.dumps(_payload()))])
        result = _adapter().fetch_auction_snapshot(TOKENS)
        assert len(scripted.requests) == 1
        url, headers = scripted.requests[0]
        assert urllib.parse.urlparse(url).path == AUCTION_SNAPSHOT_PATH
        assert headers.get("X-api-key") == API_KEY
        assert scripted.queries() == [
            {"stage": AUCTION_STAGE_FINAL, "thscodes": "600519.SH,000001.SZ"}
        ]
        assert len(result["rows"]) == 2
        assert result["tokens"] == 2
        meta = result["meta"]
        assert meta["auction_phase"] == "closed"
        assert meta["data_status"] == "final"
        assert meta["total"] == 2
        assert meta["timestamp"] == SNAP_TS

    def test_only_final_stage_is_accepted(self, monkeypatch):
        """`live` 不落库：适配器在发任何请求之前拒绝。"""
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("live 阶段不得发任何请求"),
        )
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_auction_snapshot(TOKENS, stage="live")
        assert "final" in str(excinfo.value)

    def test_empty_tokens_rejected_before_request(self, monkeypatch):
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("空 token 列表不得发任何请求"),
        )
        with pytest.raises(FetchError):
            _adapter().fetch_auction_snapshot([])

    def test_more_than_batch_max_tokens_rejected_before_dedupe(self, monkeypatch):
        """官方 `thscodes ≤100 个 token（去重前校验）`：超界不发请求。"""
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("超 100 token 不得发任何请求"),
        )
        tokens = [f"{600000 + i:06d}.SH" for i in range(AUCTION_BATCH_MAX + 1)]
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_auction_snapshot(tokens)
        assert str(AUCTION_BATCH_MAX) in str(excinfo.value)

    def test_duplicate_tokens_rejected_before_request(self, monkeypatch):
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("重复 token 不得发任何请求"),
        )
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_auction_snapshot(["600519.SH", "600519.SH"])
        assert "重复" in str(excinfo.value)

    def test_malformed_token_rejected_before_request(self, monkeypatch):
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("非法 token 不得发任何请求"),
        )
        with pytest.raises(FetchError):
            _adapter().fetch_auction_snapshot(["600519"])

    def test_batch_max_tokens_is_accepted(self, monkeypatch):
        tokens = [f"{600000 + i:06d}.SH" for i in range(AUCTION_BATCH_MAX)]
        scripted = _install(monkeypatch, [(200, json.dumps(_payload()))])
        result = _adapter().fetch_auction_snapshot(tokens)
        assert result["tokens"] == AUCTION_BATCH_MAX == 100
        assert len(scripted.queries()[0]["thscodes"].split(",")) == 100

    def test_empty_item_is_empty_rows_not_error(self, monkeypatch):
        payload = _payload()
        payload["data"]["item"] = []
        payload["data"]["total"] = 0
        _install(monkeypatch, [(200, json.dumps(payload))])
        result = _adapter().fetch_auction_snapshot(TOKENS)
        assert result["rows"] == []
        assert result["meta"]["total"] == 0

    def test_missing_item_key_raises_instead_of_silent_empty(self, monkeypatch):
        payload = _payload()
        payload["data"].pop("item")
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_auction_snapshot(TOKENS)
        assert "data.item" in str(excinfo.value)

    def test_data_null_raises(self, monkeypatch):
        payload = _payload()
        payload["data"] = None
        _install(monkeypatch, [(200, json.dumps(payload))])
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_auction_snapshot(TOKENS)
        assert "缺 data" in str(excinfo.value)

    def test_two_batches_share_serial_interval(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (200, json.dumps(_payload())),
            (200, json.dumps(_payload())),
        ])
        adapter = _adapter(sleeps)
        adapter.fetch_auction_snapshot(["600519.SH"])
        adapter.fetch_auction_snapshot(["000001.SZ"])
        assert len(scripted.requests) == 2
        assert sleeps == [fuyao_adapter.MIN_INTERVAL_S]  # 批次之间同样守最短间隔


class TestErrorsReuseCoreBudget:
    """竞价快照复用 core `_request` 的失败分派与两份有界退避预算（#312 内核）。"""

    def test_rate_limited_backs_off_then_succeeds(self, monkeypatch):
        sleeps: list[float] = []
        limited = (429, json.dumps(_payload("rate_limited.json")))
        scripted = _install(monkeypatch, [limited, (200, json.dumps(_payload()))])
        result = _adapter(sleeps).fetch_auction_snapshot(TOKENS)
        assert len(scripted.requests) == 2
        assert sleeps == [1.0]
        assert len(result["rows"]) == 2

    def test_daily_limited_is_fatal_without_any_retry(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (429, json.dumps(_payload("daily_limited.json"))),
        ])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_auction_snapshot(TOKENS)
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert "daily_limited" in str(excinfo.value)
        assert fetch_failure_kind(excinfo.value) == "other"

    def test_prefixed_daily_limited_is_fatal_without_any_retry(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(monkeypatch, [
            (429, json.dumps(_payload("daily_limited_prefixed.json"))),
        ])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_auction_snapshot(TOKENS)
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert "daily_limited" in str(excinfo.value)

    def test_stage_error_1002_is_not_retried(self, monkeypatch):
        sleeps: list[float] = []
        body = {"code": 1002, "message": "Invalid parameter format: stage",
                "request_id": "x", "data": None}
        scripted = _install(monkeypatch, [(200, json.dumps(body))])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_auction_snapshot(TOKENS)
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert "1002" in str(excinfo.value)

    def test_transport_error_retries_bounded_then_stays_connection_level(self, monkeypatch):
        sleeps: list[float] = []
        scripted = _install(
            monkeypatch,
            [urllib.error.URLError("no route")] * (1 + len(fuyao_adapter.NETWORK_BACKOFF_S)),
        )
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_auction_snapshot(TOKENS)
        assert len(scripted.requests) == 4
        assert sleeps == list(fuyao_adapter.NETWORK_BACKOFF_S)
        assert fetch_failure_kind(excinfo.value) == "connection"

    def test_missing_api_key_raises_before_any_request(self, monkeypatch, tmp_path):
        monkeypatch.delenv(fuyao_adapter.API_KEY_ENV, raising=False)
        monkeypatch.setenv("QSTOCK_ENV_FILE", str(tmp_path / "absent.env"))
        monkeypatch.setattr(
            fuyao_adapter.urllib.request, "urlopen",
            lambda *a, **k: pytest.fail("缺 Key 时不得发任何请求"),
        )
        with pytest.raises(FetchError) as excinfo:
            _adapter().fetch_auction_snapshot(TOKENS)
        assert fuyao_adapter.API_KEY_ENV in str(excinfo.value)

    def test_upstream_2003_is_config_error_without_retry(self, monkeypatch):
        sleeps: list[float] = []
        body = {"code": 2003, "message": "permission denied", "request_id": "x", "data": None}
        scripted = _install(monkeypatch, [(403, json.dumps(body))])
        with pytest.raises(FetchError) as excinfo:
            _adapter(sleeps).fetch_auction_snapshot(TOKENS)
        assert len(scripted.requests) == 1
        assert sleeps == []
        assert "2003" in str(excinfo.value)
