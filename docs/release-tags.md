# 发布标签规约

两类 tag，用开头字符区分：**`main` 上的发布标签以 `v` 开头，开发分支上的阶段标签以数字开头。**

## 规则

| 类别 | 位置 | 形态 | 例 | 远端与发布动作 |
|---|---|---|---|---|
| 发布标签 | `main` 上的提交 | `v` 开头，带阶段后缀按语义标注 | `v0.1.0-alpha` | 推远端 + GitHub Release（alpha/beta/rc 标 prerelease） |
| 阶段标签 | 开发分支（或其历史提交） | 数字开头，无 `v` | `0.1.0rc1` | 仅本地 annotated tag，不建 Release、不推远端 |

- 只看首字符即可判定：`v` 开头 = 已在 `main` 上发布；数字开头 = 分支内的阶段点。
- 发布标签必须指向 `main` 上的提交；阶段标签不得与发布标签重名，也不得改挂到 `main`。
- annotated tag，注释沿用 `qstock <tag>` 形式。

## 标签名与版本号不是一回事

- 打包版本位 `pyproject.toml` 的 `version` 是 PEP 440 版本，ADR 的 `Baseline:` 写它；tag 名是**发布称谓**。两者不必相同，也不必同步改。
- 例：`v0.1.0-alpha` 指向的树，`version` 与 22 份现役 ADR 的 `Baseline:` 均为 `0.1.0rc1`（已是规范 PEP 440 形式）；标签名 `v0.1.0-alpha` 规范化则属 `0.1.0a0`，排序低于 `0.1.0rc1`，所以标签名只作发布称谓，不参与包版本比较。改名 tag 不改版本位；要改版本位得同时改 `tests/infra/test_adr_baseline.py`、`tests/infra/test_rc1_anchors.py`、`tests/cli/test_schema_script.py` 的断言与 `scripts/qstock_schema.py` 的 `HEADER`。
- 文档中对「发布」的称呼用 tag 名（`v0.1.0-alpha`）；对「版本号位」的陈述用版本号（`0.1.0rc1`）。

## 不改写的历史事实

以下位置出现的版本号是当时实测/捕获的结果，**不随标签改名而改写**：

- 冻结工件：`files/rc1-0.1.0rc1/`（本地、未入库，`.gitignore` 排除 `files/`；含 `qstock_mcp-0.1.0rc1-py3-none-any.whl`、`SHA256SUMS`、`package-contents.json`、wheel/sdist 干净安装 venv）。
- 捕获锚点：`docs/contracts/qstock-rc1-database-anchor.json` 的 `baseline`。
- 验收记录：`docs/research/2026-12-17-rc1-release-240.md`（记录当日打的本地 tag `0.1.0rc1` 与工件哈希）。
- 生成物头部：`scripts/qstock_schema.sql` 的 `-- Baseline:` 来自 `scripts/qstock_schema.py` 的 `HEADER` 字面量（不从 `pyproject.toml` 读），改版本位时要手工同步并重生成；它跟版本位走，不跟 tag 名走。
- `docs/knowledge-graph.md` 顶部历史陈述行里的 `0.1.0rc1`。

## 当前标签

| tag | 指向 | 类别 | 远端 |
|---|---|---|---|
| `v0.1.0-alpha` | `main` `dcd06d8`（PR #276） | 发布标签，prerelease | 已推送，GitHub Release 2026-12-18 |
| `0.1.0rc1` | `ef5a4b1`（#240 候选提交 C） | 阶段标签 | 仅本地，未推送 |

## 不合规的后续动作

- 把阶段标签推成发布标签，或在 `main` 上打数字开头的 tag。
- 为改名把冻结工件、捕获锚点或验收记录里的版本号一并改写——那会让审计链说谎。
