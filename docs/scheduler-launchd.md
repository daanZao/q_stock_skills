# 调度配置说明（launchd，用户自行安装）

`qstock-scheduler` 是仓库自带的调度 CLI（pyproject `[project.scripts]`，直调
tools_* 核心层、不经 MCP 协议层）。本文件给出 macOS launchd 的安装样例；
技能与 MCP server 本身不内置调度。

## 子命令

| 子命令 | 用途 | 建议执行时机 |
| --- | --- | --- |
| `init` | 首次安装与轻量初始化：幂等建表、股票清单、全市场快照和 9 大指数历史日线；MCP 不执行 DDL 或初始化写入 | 首次安装与 schema 迁移时手动执行 |
| `close [--date YYYYMMDD] [--sections A,B]` | 收盘后批：盘面七 section（boards/zt_pool/auction_snapshot/auction_opportunity/strong_stocks/lhb/indices）快照采集，逐 section 落采集台账；另只读汇总 qfq pending 的数量、代码、事件日期和状态原因（`adjustment_pending`，零上游请求，不因此改变退出码）；boards 行业段走申万官网单源链（issue #118，三字段 planned_absent_fields 声明）；概念成分积累已随概念维度退役摘除（issue #119，准入闸未过）。**ADR 0031（#379 随本 PR 实现）统一收盘门禁**：目标日（`--date` 或缺省当天，缺省不改为最近已收盘日）须为交易日且不晚于 `last_closed_trading_day()`，否则盘中/开盘前/非交易日零上游零业务写、exit 1（`close_target_not_closed`）；已收盘历史目标仅 `boards` 走申万 trend 逐行验证 `bargaindate` 写 `source='swsresearch'`（部分失败仍 error 不就绪）与 `indices` 逐源日期验证放行，竞价两段仍拒历史日期（`realtime_section_no_backfill`），当日 `--fallback fuyao` 灾备规则不变且历史禁用（详见 `docs/daily-source-cli.md`）。**ADR 0029（#356 已实施）**：close 同时承接非核心部分 `snapshot`（全市场快照，台账 section `market_snapshot`）、`index_daily`（9 大指数尾行缺失即补）与 `stock_daily`（当日 raw/qfq 增量）；三段在显式历史目标下按实时防线 `realtime_section_no_backfill` 拒收（ADR 0031 历史豁免仍仅 `boards`/`indices`；历史补数走 `index`/`morning`）；内部顺序仅 `stock_daily` 提前到最前，其余保持原相对次序（`zt_pool` 仍先于 `strong_stocks` 自算）；`--sections` 取值扩到这三面；`stock_daily` 与 `morning` 共用「当日台账已 ok 且 qfq 覆盖当日则跳过」守卫（跳过记 skip 明细、零 baostock 请求）。 | 交易日 **20:30** 起（晚间，等 baostock 当日全市场 raw 就绪；ADR 0029，该时点为保守缺省、**待验证**，见下） |
| `morning [--date YYYYMMDD]` | 次晨批：baostock 一把抓前一交易日全市场内部 raw（volume 股、amount 万元），为已初始化股票追加 qfq、处理前向事件并初始化新增股票。另含 9 大指数尾行补采与申万板块分析报表估值维度（issue #118，sw_board_valuation part，T+1），逐部分落采集台账。**ADR 0029**：当日 raw/qfq 的第一生产者转为收盘后批，morning 的四个 part 与 08:30 定时不变，定位收窄为 T+1 面与失败兜底，其当日面在 close 已成功后由共享的「当日台账已 ok 则跳过」守卫跳过（#356 已实施） | 交易日开盘前（如 08:30）；baostock 当日 bar 发布较晚，不要用于当日 |
| `backfill [--start D] [--end D] [--source sw]` | 板块历史回补（issue #121 定稿申万单源）：申万官网 trend 全历史回补申万双级口径行（issue #118，默认 19990101 起、深至 1999，回补行 source='swsresearch'）；东财 push2his 回补已随 issue #121 摘除 | 手动/灾难恢复；非定时任务。手册见 [`sw-boards-cli.md`](sw-boards-cli.md) |
| `sw-boards [--date D] [--check] [--valuation] [--level 1\|2\|all] [--limit N]` | 申万板块固定入口（issue #118）：双级实时快照落库（收盘后=当日收盘截面）；`--check` 官网 vs 库内 vs 自算三方位对拍（不落库）；`--valuation` 申万每日分析报表（T+1 估值维度）**单日**落 `sw_board_valuation` + 台账（issue #274） | 收盘后；对拍/估值按需。手册见 [`sw-boards-cli.md`](sw-boards-cli.md) |
| `sw-dict [--url U \| --file PATH]` | 申万成分字典导入（issue #118/#238）：缺省在线下载官网分类 xls，`--url` 指定直链，`--file` 导入本地 xls（固定 `source_system='sw'`）；`--url` 与 `--file` 互斥；清空重载 'sw' 体系（含北交所归属），写前显式幂等 `ensure_schema`，幂等 | 每周一次（如周末）；回滚/离线用 `--file`。手册见 [`sw-boards-cli.md`](sw-boards-cli.md) |
| `sw-meta` | 申万行业名称表种子导入（#74/#238）：无参数，内置 CSV 按 `industry_code` 幂等 upsert `sw_industry_meta`，不碰成分变更史；写前显式幂等 `ensure_schema` | 初始化或修正种子 CSV 后按需。手册见 [`sw-boards-cli.md`](sw-boards-cli.md) |
| `daily --check --codes A,B [--date D]` | 个股 raw 单日三源对拍：固定 `adj=none`，逐源直取腾讯/新浪/baostock，不读写数据库业务表 | 按需数据质量检查，不挂写库或补数任务。手册见 [`daily-source-cli.md`](daily-source-cli.md) |
| `snapshot [--date D] [--check] [--limit N]` | 全市场快照固定入口（issue #116）：腾讯批量报价 → 腾讯 rank → 新浪三层链抓取落库；`--check` 三源直取对拍（不落库） | 收盘后（如 15:30 后）；ADR 0029 下 `close` 内含该面（#356 已实施）；盘中勿挂高频轮询。手册见 [`snapshot-source-cli.md`](snapshot-source-cli.md) |
| `global-close [--date D \| --start D --end D] [--codes A,B]` | 海外收盘锚点（issue #436 / ADR 0038）：唯一源新浪、固定 23 只白名单（4 指数 + 1 ETF + 18 个股）；缺省最近已收盘美股交易日 = 1 次批量报价 + 逐标的日 K 交叉核对；`--date`/`--start --end` 走日 K 历史回补（`pre_close`/`change_percent`/`quote_time` 恒 NULL）；落 `overseas_daily`（业务日期=美股交易日，原始不复权价，美元/点位原价、`amount` 万美元、指数行 volume/amount NULL）；串行相邻请求 ≥1 秒、连续 3 个连接级失败熔断停轮；不塞入 `morning`/`close` section、不占 baostock/妙想配额。手册见 [`global-close-cli.md`](global-close-cli.md) | **每日北京 08:20**（`morning` 08:30 前；美股常规收盘后 ≥3h；非美股交易日运行按上游自证落 `empty` 台账） |

退出码：0 = 全部 section/part 成功（empty 无数据非故障）；1 = 任一
section/part 失败或输入非法（明细在 stdout JSON 的 `failed_sections`/
`failed_parts`）；2 = 参数错误。重复执行幂等（各业务键 upsert，台账
append-only 追加）。

morning 的 plist 与 close 同构：`ProgramArguments` 第二项改 `morning`、
`StartCalendarInterval` 改开盘前时间（如 Hour=8 Minute=30）、Label 与日志
路径相应改名（如 `com.qstock.scheduler-morning`）。全天候保留这条定时和
close 的晚间定时是两条腿：close 未跑或失败时 morning 补上，close 已成功时
其当日面由共享守卫跳过（ADR 0029）。baostock 当日 bar 晚间才就绪
（实测 18:00 前后尚无当日 bar，次日已有；2026-12-21 22:07 实测已有当日
全市场 5223 行），morning 的目标日恒为前一交易日，不要用 `--date` 指当日。

非交易日执行不会崩溃：除 `close` 外上游当日无数据时 section 报告 empty 并落台账
（`error_kind=no_data_for_date`），退出码 0。**`close` 例外（ADR 0031 / #379）**：
目标日必须是交易日且不晚于 `last_closed_trading_day()`（交易日 15:00 起含 15:00
整点视为已收盘）；在盘中、开盘前或非交易日（含周末/节假日）运行 `close` 会被统一
收盘门禁整体拒绝，退出码 1、所有请求段 `detail="close_target_not_closed"`、零上游
请求与零业务表写入、仅落 `collection_log` 审计台账（status=error, error_kind=unsupported）。
launchd 默认挂在交易日 20:30 满足门禁；不要给 `close` 加非交易日触发，如需手动在周末
补历史已收盘交易日用显式 `close --date <已收盘交易日>`（缺省日期仍是当天、不会自动改成
最近已收盘交易日）。

## launchd 安装（macOS）

1. 确认入口已注册（仓库根目录执行过一次 editable 安装即可）：

   ```bash
   .venv/bin/pip install -e .
   .venv/bin/qstock-scheduler close   # 冒烟：应输出 JSON 汇总
   ```

2. 写 plist `~/Library/LaunchAgents/com.qstock.scheduler-close.plist`（路径按
   实际仓库位置替换；`PG_DSN` 换成生产库连接串）：

   ```xml
   <?xml version="1.0" encoding="UTF-8"?>
   <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
     "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
   <plist version="1.0">
   <dict>
     <key>Label</key><string>com.qstock.scheduler-close</string>
     <key>ProgramArguments</key>
     <array>
       <string>/path/to/q_stock_skills/.venv/bin/qstock-scheduler</string>
       <string>close</string>
     </array>
     <key>EnvironmentVariables</key>
     <dict>
       <key>PG_DSN</key><string>postgresql://localhost/qstock</string>
     </dict>
     <key>StartCalendarInterval</key>
     <dict><key>Hour</key><integer>20</integer><key>Minute</key><integer>30</integer></dict>
     <key>StandardOutPath</key><string>/tmp/qstock-scheduler-close.log</string>
     <key>StandardErrorPath</key><string>/tmp/qstock-scheduler-close.err</string>
   </dict>
   </plist>
   ```

3. 加载与运维：

   ```bash
   launchctl load ~/Library/LaunchAgents/com.qstock.scheduler-close.plist
   launchctl kickstart gui/$(id -u)/com.qstock.scheduler-close   # 手动触发一次验证
   tail -f /tmp/qstock-scheduler-close.log                        # 查看 JSON 输出
   launchctl unload ~/Library/LaunchAgents/com.qstock.scheduler-close.plist
   ```

4. 验证采集结果：`query_collection_log`（MCP 工具）按 trade_date 查当日各
   section/part 台账；有 error 行时按 `error_kind` 与 `detail` 定位（三态契约见
   ADR 0007）。

注意：launchd 的 `StartCalendarInterval` 只按日历触发、不感知 A 股交易日；
节假日触发会产生 empty 台账行，属正常语义（"上游确认无数据"），不是故障。

生产写开关（#432）：日常 `close` / `morning` 的 `stock_daily` 增量在候选事件双日核验
不符时会自动发起单票 `qfq-refresh` 自愈，不需要在 plist 里常设
`QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION=true`（自愈以 `production_authorization=
daily_increment_recovery` 记入 manifest/preflight）；批量与整窗入口
（`qfq-backfill`、`qfq-catchup`、`derived-replay`、`direct-restore`、`restore-verify`、
`qfq-restore`）仍须操作者显式设置该开关。

## 海外收盘 `global-close`（北京 08:20 安装样例）

`global-close` 是独立顶层命令（issue #436 / ADR 0038），**不改** `morning`/`close` 既有定时；建议每日北京 **08:20** 运行（在 `morning` 08:30 之前；美股常规收盘为北京次日 04:00 夏令时 / 05:00 冬令时，距收盘 ≥3h）。先 `--codes SOX,NVDA` 冒烟再挂全白名单；不占 baostock 租约/额度与妙想配额。

写 plist `~/Library/LaunchAgents/com.qstock.scheduler-global-close.plist`（路径与 `PG_DSN` 按实际替换）：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.qstock.scheduler-global-close</string>
  <key>ProgramArguments</key>
  <array>
    <string>/path/to/q_stock_skills/.venv/bin/qstock-scheduler</string>
    <string>global-close</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PG_DSN</key><string>postgresql://localhost/qstock</string>
  </dict>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>8</integer><key>Minute</key><integer>20</integer></dict>
  <key>StandardOutPath</key><string>/tmp/qstock-scheduler-global-close.log</string>
  <key>StandardErrorPath</key><string>/tmp/qstock-scheduler-global-close.err</string>
</dict>
</plist>
```

加载与验收：

```bash
launchctl load ~/Library/LaunchAgents/com.qstock.scheduler-global-close.plist
launchctl kickstart gui/$(id -u)/com.qstock.scheduler-global-close
tail -f /tmp/qstock-scheduler-global-close.log
```

`StartCalendarInterval` 不感知美股交易日/提前收盘日历，非美股交易日或休市日运行由上游自证产生 `empty` 台账（正常语义，非故障）；**待验证**：官方美股节假日表与提前收盘日（2026-12-24 提前收盘/12-25 休市为日历惯例推断）、长期限流/TPS、08:20 时点数据齐备性。详细口径、失败语义与生产预检模板见 [`global-close-cli.md`](global-close-cli.md)。
