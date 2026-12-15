# #247 派生有效输入溯源修正记录

日期：2026-12-15  
目标库：`qstock_prod`（历史 #218/#219 证据库）  
窗口：20261126–20261211  
数据库写入：0（导出连接设置 `readonly=True`）  
上游请求：0  
预检当前最大日期：qfq/zt_pool 均为 20261211，stock_list 5,583 行，目标派生行 3,284  
预计断点命中数：不适用（只读全量重算，无 resume）  
写入表：无  
耗时上限：300 秒；最终导出 11.783 秒  
备份/恢复：只读导出不改库，无需数据库恢复；原工件目录保留，新工件写独立目录  
代码完成：schema 2 导出与切读快照门禁已实现并通过回归  
数据处理完成：只读重导出与独立复验完成  
硬验收：全量机检及 80 项固定种子抽样通过  
切读：本票未执行，沿用 #219 历史结论

## 缺陷与修复

#218 原派生 manifest 把截止 20261204 的 qfq 和截止 20261201 的 zt_pool 冻结族哈希复制为输入绑定，但派生目标窗口截止 20261211。新导出的 schema 2 将 `input` 明确标为 `frozen_baseline`，并在 `effective_inputs` 中记录重放时当前库的实际 qfq、zt_pool、zt_pool 完整性台账和 stock_list 快照。

原工件 `files/qfq-production-218_20261207_20261211/derived/` 与 `files/qfq-cutover-219_20120101_20261211/derived-final/` 均保留，未覆盖或改写。

## 新工件

- 根目录：`files/derived-delivery-247_20261126_20261211/`
- 根 manifest：`files/derived-delivery-247_20261126_20261211/manifest.json`
- qfq 有效输入：20260827–20261211，370,591 行，SHA256 `e9ba02259a23e086a8ed2097e1ee77122b3bc44d5fcde957c71302f2bbffb8f3`。
- zt_pool 有效输入：20261113–20261211，1,620 行 `pool_type='zt'` 记录，SHA256 `49972c22daa3425a3d82bbb37de91a30e8d6e985308e7be552966ca44b16959a`。
- zt_pool 有效台账：同窗口 22 行 ok/empty 台账，SHA256 `1db2080ada2aa081d35aebe81f9c380c95232ac64392af376c4c215a8fa1371b`。
- stock_list：5,583 行，SHA256 `b6e7de8d31a737897bd2617453548c42358a4931b0ac0097d681a4c5999dc6e2`。
- 派生输出：3,284 行，内容 SHA256 `49e8c7e6d5dba7d5cba589bf454c2108e219754a03224ba88d0d2ff553e14dd9`，与 #219 最终派生结果一致。

## 复验

`export_derived_delivery` 在只读事务中完成全量机检与固定种子 20261209 独立抽样，80 项抽样全部通过。随后独立连接重算三组有效输入快照，逐项与 manifest 相等；输出数据文件哈希、#223 基线 manifest 文件哈希及 #219 输出内容哈希均匹配。

最终使用 `qstock-scheduler qfq-cutover-acceptance` 绑定新 manifest 对 `qstock_prod` 真实只读验收，报告 `files/qfq-cutover-247_20120101_20261211/`；10 个门禁全部为 true，包含 `derived_effective_inputs=true`，上游请求为 0，`production_cutover=false`。缺失 qfq 快照及篡改其内容哈希的自动化回归均返回 error。

代码回归：`tests/test_derived_replay.py`、`tests/test_qfq_cutover.py`、`tests/test_consumer_migration.py` 共 32 项通过；`derived_replay.py` 与 `qfq_cutover.py` mypy 通过。
