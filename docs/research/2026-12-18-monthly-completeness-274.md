# 2026-12-18 近一月必备数据补全与覆盖核验口径（#274）

## 口径与决策（用户逐项拍板）

- 窗口 `20261118`~`20261217`（22 个交易日）。**必备清单**：`stock_daily_qfq`、`index_daily`、
  `zt_pool`、`strong_stocks`、`market_boards`、`lhb_basic/lhb_stock_detail/lhb_stock_statistic`、
  `sw_board_valuation`。不计入必备（只披露）：`market_snapshot`/`market_indices`（实时语义不可回补）、
  `lhb_yyb_*`（ADR 0023 每日快照、历史不可回补）、`stock_daily_raw`（#223 冻结口径，本轮不补）。
- 处置：`zt_pool 20261216` 与 `strong_stocks` 可补；`market_boards 1117/1118/1123` 为**申万 trend
  上游缺日**（四只板块直连实测该三日无数据），用户定「不自算、不找替代」→ 记上游缺口挂 #228；
  `sw_board_valuation` 用户定「**只取最新一日**」；`stock_daily_qfq` 58 只 `mixed_adjustflag`
  10 天（ADR 0021 整窗不可用）与 5 只水位滞后/新股接受为已披露边界。
- 核验口径：`coverage` 的板块 universe 从旧 `sw_industry_meta` 种子码 110xxx 改为**库内
  `market_boards` 的申万 2021 双级码 801xxx**（原口径固定误报 235 板 × N 天）；把
  `zt_pool`/`strong_stocks`/`sw_board_valuation` 纳入 `coverage`，并新增 `--sections` 过滤
  （历史分析窗口验收仍可只核四段）。`strong_stocks` 台账 `empty` 且 detail 为 `selfcalc_skip:`
  时判 gap（输入不完整跳过自算，不是上游确认无数据）。
- 新增固定入口：`sw-boards --valuation --date <日>`（`tools_morning.fetch_sw_board_valuation_day`），
  只写 `sw_board_valuation` + 台账，不碰 raw/qfq；只能单日——跨日窗口会被适配器
  `_MAX_PAGES=20 × _PAGE_SIZE=50 = 1000` 行防呆上限截断二级（22 天窗口实测只回 1000 行二级），
  逐日查询每天稳定 31 一级 + 131 二级。沿用既有 `sw-boards` 子命令，不新增 CLI 命令名（外部契约不变）。

## 生产执行（`qstock_prod`）

工件目录 `files/prod-completeness-274_20261118_20261217/`：写前备份 `tables-before.dump`
（`zt_pool`/`strong_stocks`/`sw_board_valuation`/`collection_log`，SHA256 `8e725466…cbe03`）、
`preflight.txt`、各命令 stdout/stderr、`coverage-after.json`。

| 命令 | 结果 |
|---|---|
| `limitpool --date 20261216` | `zt_pool` 78 行（ths，重试 error 台账日）、`strong_stocks` 139 行 |
| `limitpool --date 20261118…20261125、20261217` | `zt_pool` 按每日一次守卫跳过上游（各写 skip 台账）；`strong_stocks` 仅 `20261217` 得 145 行，`20261118`~`20261125` 仍 `selfcalc_skip`（见下） |
| `sw-boards --valuation --date 20261217` | 162 行（31 一级 + 131 二级，source=`swsresearch`）+ ok 台账 |
| `coverage --trading-days 22 --end 20261217` | `summary.gaps=245`（见下），`status=error`、exit 1 |

`sw_board_valuation` 的 162 个代码比 `market_boards` 的 155 板多 7 个申万二级代码
（801011 林业Ⅱ、801019 农业综合Ⅱ、801117 其他家电Ⅱ、801207 旅游零售Ⅱ、801216 体育Ⅱ、
801961 油气开采Ⅱ、801983 医疗美容）——分析报表 L2 与 current/trend 的板集合不完全相同，如实入账。

## 补后覆盖（22 个交易日）

| 段 | 覆盖 | 缺口 |
|---|---|---|
| `stock_daily`（qfq） | 5163/5226 只 | 63 只：58 `mixed_adjustflag`（10 天，ADR 0021 边界）+ 5 只水位滞后/新股（688121/688496/002717 尾部滞后；301661 首 20261208、688845 首 20261202 新股自然缺） |
| `index_daily` | 7/7 | 0 |
| `market_boards` | 155 板 × 20/22 天 | 155 板均缺 `20261118`、`20261123`（另窗口外 `20261117`）——申万 trend 上游缺日，挂 #228 |
| `lhb` | 22/22 | 0（#265/#267 已补，`detail_missing=0`） |
| `zt_pool` | 22/22 | 0（`20261216` 已补 78 行） |
| `strong_stocks` | 16/22 | 6 天 `20261118`~`20261125`：固定口径要目标日前 10 个交易日 `zt_pool` 台账窗，而生产 `zt_pool` 历史最早 `20261113` → `selfcalc_skip`；属 zt_pool 历史覆盖边界（#200） |
| `sw_board_valuation` | 1/22 | 21 天按用户决策「只取最新」不补（申万报表逐日可取但本轮只落最新 `20261217`） |

`summary.gaps=245` = 63（stock_daily）+ 155（market_boards 上游缺日）+ 6（strong_stocks 输入窗）+
21（sw_board_valuation 只取最新）。所有剩余项都是上述已拍板边界或上游缺口，不再有「没跑」型缺口。

## 验证

- `.venv/bin/pytest -q tests/` → **1090 passed**；`.venv/bin/mypy src/qstock_mcp` → 77 源文件零错误。
- `.venv/bin/python scripts/qstock_external_contract.py verify --baseline docs/contracts/qstock-external-contract.json`
  → `ok=true`（MCP 13 工具与 CLI 27 命令未变）。
- 新增测试 `tests/test_coverage_and_valuation_cli.py`：801xxx universe、逐日段就绪判定
  （含 `selfcalc_skip` 判 gap）、`--sections` 过滤与未知段报错、`fetch_sw_board_valuation_day`
  落库/台账/缺省最近已收盘交易日/未发布日 empty、`sw-boards --valuation` 派发与 `--valuation --check` 冲突。
- 文档同步：`docs/first-run.md`（coverage 必备七段与 `--sections`）、`docs/sw-boards-cli.md`
  （`--valuation` 与单日切片原因）、`docs/scheduler-launchd.md`（子命令表）、
  `docs/database-dictionary.md`（`sw_board_valuation` 写入口）。

## 保留边界

- `strong_stocks 20261118`~`20261125` 要补只能先补 `zt_pool` 更早历史（THS 涨停池历史覆盖，见 #200）。
- `market_boards` 缺日要补只能换源或复现申万指数算法（#228 研究范围）。
- `sw_board_valuation` 若要补齐历史 22 天，本入口已支持逐日调用（每日 ≈4 次请求、申万 0.4s 限速），
  按用户决定本轮只落最新。
- 生产库 `market_boards` 旧码 `sw_industry_meta`（110xxx，796 行）与申万 2021 码并存为既有事实，
  本轮只改 `coverage` 的板 universe，未动 `sw_industry_meta`/`sw_industry_class` 体系。
