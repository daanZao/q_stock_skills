# 申万 boards 固定入口操作手册（`qstock-scheduler sw-boards / backfill --source sw / sw-dict / sw-meta`）

issue #118（spec #111）：boards 行业维度迁移申万官网（swsresearch.com），一级
（31）+二级（124）双级口径。本手册是该能力的固定 CLI 入口说明——抓取、历史
回补、成分字典在线刷新、三方位对拍都走同一入口，可重复运行、可挂定时任务；
不使用一次性临时脚本。

## 适用场景

| 场景 | 命令要点 |
| --- | --- |
| 收盘后抓当日申万双级板块快照 | `sw-boards --date <当日>`（收盘后调用=当日收盘截面） |
| 迁移初始化：板块历史回补 | `backfill --source sw`（155 板块逐只 trend 历史日线；深度取决于上游当前能力，见上游实测口径条） |
| 补一段历史窗口 / 修订某天 | `backfill --source sw --start <起> --end <止>` |
| 最近 90 个交易日整窗刷新 | `backfill --source sw --trading-days 90 --force`（成功台账不跳过） |
| 对拍验证（官网 vs 库内 vs 自算） | `sw-boards --date <日> --check [--level 1\|2\|all] [--limit N]` |
| 成分字典在线刷新（含北交所归属） | `sw-dict`（申万不定期维护，建议周频） |
| 成分字典回滚/离线导入（本地备份 xls） | `sw-dict --file <本地 xls>`（与 `--url` 互斥，固定 `source_system='sw'`） |
| 行业名称表种子导入/修正 | `sw-meta`（无参数，内置 CSV 种子按 `industry_code` 幂等 upsert） |
| 每日估值维度例行入库 | `morning`（申万分析报表 sw_board_valuation part，T+1） |
| 单日估值维度补写（不碰 raw/qfq） | `sw-boards --valuation --date <日>`（只写 `sw_board_valuation` + 台账；缺省最近已收盘交易日，issue #274） |
| 历史估值区间回补（季度窗口、大页） | `sw-boards --valuation --start <起> --end <止>`（只写 `sw_board_valuation` + 台账；issue #501） |

## 前置条件

- 已完成 editable 安装：`.venv/bin/pip install -e ".[sources,dev]"`；
- 环境变量 `PG_DSN` 指向目标库（**业务库执行前请阅读下方"回滚方法"**；
  验证/冒烟用测试库，如 `postgresql://localhost/qstock_test_118`）；
- 数据库表已由 CLI 或空库 `scripts/qstock_schema.sql` 初始化（轻量初始化固定 `qstock-scheduler init`，其他现役 CLI
  固定入口保留自身幂等 schema 保障；幂等建表含 `src/qstock_cli/sql/018_sw_board_valuation.sql`）；
  存量库迁移只经 CLI，MCP 工具不隐式执行 `ensure_schema`。

## 命令

```bash
# 1. 收盘后板块快照（收盘后批 close 的 boards 段同链；单段重跑/冒烟入口）
qstock-scheduler sw-boards --date 20261023
#    → market_boards 落 industry_l1（31）+ industry_l2（124）行；
#      响应 boards.planned_absent_fields 机器可读声明申万不发布的三字段
#      （资金流/量比/领涨股，第四态废弃口径，不报故障）

# 2. 板块历史回补（申万官网 trend，一次调用=单指数历史日线；实测深度见上游口径条）
qstock-scheduler backfill --source sw                          # 全量 19990101~前一交易日
qstock-scheduler backfill --source sw --start 20260901 --end 20261023   # 指定窗口
#    → 回补行 source='swsresearch'，与实时采集行（NULL）区分；
#      业务键幂等；逐板块断点续跑（台账 sw-backfill 前缀）；连续 10 板
#      全源失败熔断；缺省 0.4s/请求限速（155 板块全量约 2~3 分钟）

# 3. 三方位对拍（不落库）
qstock-scheduler sw-boards --date 20261023 --check
qstock-scheduler sw-boards --date 20261023 --check --level all --limit 10
#    → 逐板块比较 申万官网（current 收盘截面） vs 库内 market_boards 行
#      vs 库内自算 query_sw_board_daily；mismatches 列落库差异（对拍产出
#      非失败），官网抓取失败才 exit 1

# 4. 成分字典导入（在线刷新 / 本地文件回滚）
qstock-scheduler sw-dict
#    → 缺省走在线默认 URL：官网分类 xls 直链下载 → 解析 → 事务内清空重载
#      'sw' 体系（与核心函数 tools_init.import_board_classification 同一入口语义，重复执行幂等）
qstock-scheduler sw-dict --file /path/to/StockClassifyUse_stock.xls
#    → 直接导入本地分类 xls（固定 source_system='sw'，不触网；回滚/离线用）；
#      --url 与 --file 互斥，缺省（两者都不传）走在线默认 URL；
#      在线、--url、--file 三种路径都先显式幂等 ensure_schema

# 5. 行业名称表种子导入
qstock-scheduler sw-meta
#    → 无参数；读取内置 CSV 种子按 industry_code 幂等 upsert sw_industry_meta，
#      不碰成分变更史 sw_industry_class；写库前先显式幂等 ensure_schema

# 6. 次晨批估值维度（T+1，随 morning 例行）
qstock-scheduler morning --date 20261023
#    → sw_board_valuation part：申万每日分析报表（换手率/PE/PB/流通市值/
#      股息率）按 (trade_date, board_code) 幂等落库

# 7. 历史估值区间回补（issue #501）：按自然季度切窗、page_size=2000、
#    默认 2.0s 间隔、超时/5xx 指数退避 5s/15s/45s 最多 3 次；单窗口失败
#    不中断整轮，汇总 failures 并以 exit 1 提示重跑
qstock-scheduler sw-boards --valuation --start 20240101 --end 20241231
#    → 写入 public.sw_board_valuation（业务键幂等）；
#      每窗口落一条 collection_log（trade_date=窗口尾日，detail='range_backfill: <起>-<止>'）；
#      可自定义 --page-size（缺省 2000）、--max-pages（缺省 50）、
#      --interval（缺省 2.0，不得低于 1.5）；输出含 windows_total/ok/failed 与 failures
```

参数与口径说明：

- `--date`：交易日 yyyymmdd。sw-boards 为实时语义（收盘后末次快照=当日
  收盘截面），历史日期被防线拒收（`realtime_section_no_backfill`）；
  历史数据一律走 `backfill --source sw`。
- `query_sw_board_daily` 固定读取 `stock_daily_qfq` 的有效非价格字段，输出
  pending/混合隔离披露，历史只披露 trend 覆盖与缺口。2026-12-10 起该工具仅作
  研究/诊断：`sw_amount_weighted` 与官网指数的对齐未经 #228 证明，不作为 current
  缺失降级或正式报告数据源；current/trend 缺失均只披露，任何日期不消费自算。
  公共工具继续限当日，全历史对齐研究只能使用隔离测试库/离线入口。
- `--trading-days N`：按 A 股交易日历选择 N 日窗口，可用 `--end` 改截止日，
  缺省截止最近已收盘交易日；与 `--start` 互斥。
- `--force`：忽略同板块同窗口成功台账并整窗重抓，覆盖窗内同键记录、窗外不动；
  不加时保持断点续跑，只有完全相同的成功窗口才跳过。
- 实时快照与历史回补的边界：current 接口的 最新价/昨收 与 trend 收盘价
  对拍一致（2026-10-24 实测 ratio=1.000000）；量纲在适配器映射层换算
  （current 成交额百万元→万元、成交量万手→股；trend 成交额亿元→万元、
  成交量亿股→股；ADR 0006/0008），换算系数经同一交易日收盘对拍核实。
- 三字段废弃：申万官网不发布 主力资金净流入/量比/领涨股——响应
  `planned_absent_fields` 与采集台账 detail 机器可读声明（issue #118，
  #113 第四态语义），列恒 NULL，日报/复盘不设对应栏目、不入 data_gaps。
- `sw-dict` / `sw-meta` 输出与退出码：stdout 只输出 JSON（含 `job`、`status`），
  exit 0 成功、1 失败、2 参数错误（如 `sw-dict --url` 与 `--file` 同时传入）；
  两者写库前都先显式幂等 `ensure_schema`。
- 估值维度为 T+1：当日收盘后 `sw-boards` 快照行不含估值，次晨批
  `morning` 落 `sw_board_valuation` 后按 `(trade_date, board_code)` 互查。
- `--valuation`：申万每日分析报表（T+1 估值维度）**单日**落 `sw_board_valuation`
  与台账，不碰 raw/qfq（与 `morning` 区分）；`--date` 为目标日、缺省最近已收盘
  交易日（issue #274）。单日模式保持原护栏 `_MAX_PAGES=20 × _PAGE_SIZE=50 = 1000`
  行不变（跨日会被截断，故不用于跨日）；逐日查询每天稳定 31 一级 + 131 二级；
  未发布日（如当日）上游返空并按 empty 落账、退出码 0；与 `--check` 同用按参数
  错误 exit 2。
- `--valuation --start/--end`：有界日期区间回补（issue #501，spec #499）。按自然
  季度切窗、`page_size=2000`（服务端无 1,000 行硬上限；按响应 `count` 提前止页）、
  请求间隔缺省 2.0s（硬下限 1.5s）、超时/HTTP 5xx 指数退避重试（5s/15s/45s）。
  单窗口最终失败不中断后续窗口，汇总 `failures` 并 exit 1，直接重跑同一区间幂等
  续补；`--date`、`--check` 与区间参数互斥（exit 2）。
- 板块 5/10 日涨跌：回补后 market_boards 申万行历史深度取决于上游 trend 当前能力
  （2026-12-18 实测 2014-02-21 起 3,096 条；#223 工件 2026-12-09 曾拿到 1999-12-30
  起全历史），不再受"自落库日起积累"限制（daily-review 按申万口径行计算），但上游
  缺日（实测 2026-12-02、2026-12-07）重抓不回来，按缺口披露。
- 上游实测口径（#261，2026-12-18，样本 801770/801010）：trend 单指数 3,096 条、
  首日 2014-02-21；缺 2026-12-02、2026-12-07（801010 另缺 12-04）；发布晚于
  D+1 深夜（12-11 23:41 取 12-10 全空、12-18 可得）。回补只落官网实际返回的行，
  缺日不插值、不用 current 回看补齐；「全量重跑」不是重刷早期历史的手段。见
  `docs/research/2026-12-18-sw-trend-upstream-depth-261.md`。

## 定时任务建议

| 任务 | 频率 | 命令 |
| --- | --- | --- |
| 收盘后批（含 boards 段） | 每交易日收盘后 | `qstock-scheduler close` |
| 次晨批（含估值维度） | 每交易日开盘前 | `qstock-scheduler morning` |
| 成分字典刷新 | 每周一次 | `qstock-scheduler sw-dict` |
| 名称种子导入/修正 | 初始化或改种子 CSV 后按需 | `qstock-scheduler sw-meta` |
| 历史回补巡检 | 按需（断点续跑幂等） | `qstock-scheduler backfill --source sw` |

launchd/cron 安装样例见 `docs/scheduler-launchd.md`；出报时点与数据源就绪
时间线见 README（申万盘中实时 / 分析报表 T+1）。

## 回滚方法

所有入口均为**业务键幂等 upsert / 事务重载**，无破坏性 DDL：

- **快照/回补行（market_boards）**：按 (trade_date, board_type,
  board_name) 业务键 upsert——重跑覆盖同键行，删除即回滚：
  ```sql
  DELETE FROM market_boards
   WHERE source = 'swsresearch' AND trade_date BETWEEN :start AND :end;
  -- 实时采集行（source IS NULL）为申万收盘快照，按 trade_date 删除即可
  ```
- **估值行（sw_board_valuation）**：
  `DELETE FROM sw_board_valuation WHERE trade_date = :day;`
- **估值区间回补（sw_board_valuation，批量写）**（issue #501）：
  - 生产执行前先备份目标区间（区间 run 会 upsert 覆盖既有行）：
    ```bash
    psql "$PG_DSN" -c "\copy (SELECT * FROM sw_board_valuation WHERE trade_date BETWEEN '20240101' AND '20241231') TO 'sw_valuation_backup.csv' CSV HEADER"
    ```
  - 回滚区间新增/覆盖行：
    ```sql
    DELETE FROM sw_board_valuation WHERE trade_date BETWEEN '20240101' AND '20241231';
    ```
  - 恢复备份（删除后整行还原，含 `created_at`）：
    ```bash
    psql "$PG_DSN" -c "\copy sw_board_valuation FROM 'sw_valuation_backup.csv' CSV HEADER"
    ```
  - 回补按季度窗口落 `collection_log`（`trade_date`=窗口尾日，
    `detail='range_backfill: <起>-<止>'`），按窗口重跑幂等；剩余失败窗口见
    命令输出 `failures`。
- **成分字典（sw_industry_class 'sw' 体系）**：sw-dict 为"以文件为准清空
  重载"——回滚需保留旧本地 xls 备份，重导旧文件即恢复（固定 CLI 入口，
  写库前显式幂等 `ensure_schema`；原 MCP `import_board_classification` 已于
  #238 退出）：
  ```bash
  qstock-scheduler sw-dict --file /path/to/StockClassifyUse_stock.xls
  ```
- **行业名称表（sw_industry_meta）**：`sw-meta` 按 `industry_code` 幂等 upsert，
  不碰成分变更史；修正种子 CSV 后重跑 `qstock-scheduler sw-meta` 即恢复
  （原 MCP `import_sw_industry_meta` 已于 #238 退出）。
- **整体**：以上表均为新增列/新增表之外的行级数据，DROP 表不是回滚手段；
  迁移为一次性断代（东财口径与申万口径不混排比较），回滚=删除申万行并
  按旧口径重采（东财链路退役后旧口径不可再采，决策见 spec #111）。

## 验证记录

- 协议解析 fixture：`tests/fixtures/sw/`（2026-10-23/24 实抓响应裁剪），
  测试 `tests/adapters/test_sw_adapter.py` 不触网。
- 量纲对拍：2026-10-24 以 801010 收盘截面实测（current 最新价=trend
  收盘价，ratio=1.000000；成交额/成交量比恰为 100），记录在
  `src/qstock_cli/adapters/_sw_board.py` 模块 docstring。
- 真实抓取冒烟（2026-10-24，CLI 指向测试库 `qstock_test_118`，一次性）：
  | 端点 | 命令 | 结果 |
  | --- | --- | --- |
  | current 双级快照 | `sw-boards` | rc=0，155 行落库（31 一级+124 二级），source=swsresearch，planned_absent_fields 4 项声明 |
  | trend 历史回补 | `backfill --source sw --start 20261020 --end 20261023` | rc=0，155/155 板块 ok、各 4 交易日行、零失败，source='swsresearch' |
  | 分类 xls | `sw-dict` | rc=0，12,929 行 / 5,934 股入库（含北交所 920xxx 归属） |
  | 每日分析报表 | `morning --date 20261023` | 申万估值 part 经协议测试覆盖、报表端点实抓 200（fixture 录制）；**morning 整批在空测试库未跑完**——9 大指数尾行补漏当时走 efinance→akshare→baostock 兜底，本机东财连接级不可达（60s 超时×14 次，spec #111 已记录；#117/#121 起指数尾行链已切腾讯→baostock、东财代码面清零，该环境限制不复存在），baostock 全历史补齐耗时超冒烟时限。现象为环境问题非申万缺陷；有数据的生产库指数尾行已到目标日，零补抓请求，不受影响 |
  | 三方位对拍 | `sw-boards --check` | rc=0，155 板块 mismatches=0（库内行与官网一致），dict_as_of=20261014 |
