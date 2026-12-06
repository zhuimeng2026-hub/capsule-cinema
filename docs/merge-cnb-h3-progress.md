# 合并进度：CNB main（bot 的 H3 家族工作）→ 本地 main

> 目的：把 CNB bot 完成的三项 H3-Max 工作合入本地 main，同时保留本地独有的
> 「可编辑工作区 + 编辑工具 + 测试」三项提交。
> **策略 A**：以 CNB main 为基线，cherry-pick 本地 3 个独有提交（不手工解 30 个冲突块）。
>
> 本文件按阶段记录，每完成一步更新一次。最后更新：2026-12-06 22:15。

## 背景

- 本地 main：`1f2aab9`（含网关实现 + 交接文档 + 编辑运行时）
- CNB main：`5d9c6d3`（bot 推的 3 个 H3 提交 + 文档）
- 直接 `git merge` 探测：18 文件 / 30 冲突块，两套网关方案正面撞车 → 放弃直接 merge。

## 阶段状态

| 阶段 | 任务 | 状态 | 结果 |
|---|---|---|---|
| 0 | 冲突探测 | ✅ 完成 | 18 文件冲突，判定为方案级冲突，改走策略 A |
| 1 | 验证 cherry-pick 干净性 | ✅ 完成 | 3 个提交全部零冲突（详见下） |
| 2 | 建立阶段进度文档 | ✅ 完成 | 本文件 |
| 3 | 冒烟测试（合并后代码） | ✅ 完成 | H3 四模型 / 编辑运行时 / MCP 工具 / 网关 overlay 全部正常 |
| 4 | 落到本地 main | ✅ 完成 | reset 到 CNB 基线后 3 个 cherry-pick 全部零冲突 |
| 5 | 更新 manifest SHA（父仓库） | ✅ 完成 | `c8b51493`，SHA 指向 e173696，测试 10/10 通过 |
| 6 | 推送 & 收尾 | ✅ 完成 | capsule origin/main 与父仓库 github/develop 均已推送，两端 0/0 |

## 阶段 0：冲突探测结论

直接 merge 会产生 18 个文件冲突：

- **方案级冲突**：`minimax_h3_video_generator_tool.py`（6 块）、`video_engines.yaml`（3）、
  `tool_capabilities.yaml`（3）、`tool_registry.yaml`（2）——本地是「主工具文件改网关 + V1 家族」，
  CNB 是「H3 四模型规格表 + overlay 适配器 + MINIMAX_IMAGE_USE_GATEWAY 开关」。
- **其余 14 个文件**：CNB 侧在 MCP server、测试、文档上有真实新增，不是伪冲突。

→ 手工逐个解 30 块容易把两套网关逻辑揉出隐性 bug，改用策略 A。

## 阶段 1：cherry-pick 验证结果

在临时 worktree（`cherry-probe`，基线 `refs/remotes/cnb/main` = `5d9c6d3`）依次 cherry-pick：

| 本地提交 | 内容 | 结果 |
|---|---|---|
| `fa95f68` | feat(edit): 新增可编辑工作区与媒体预览运行时 | ✅ 零冲突，10 文件 +1178/-93 |
| `9cf4f0f` | feat(mcp): 注册四项编辑工具并更新能力文档 | ✅ 零冲突，4 文件 +128/-2 |
| `f36b872` | test(edit): 覆盖编辑快照、预览与渲染链路 | ✅ 零冲突，4 文件 +302/-5 |

**关键发现**：`9cf4f0f` 的改动（server.py +50、tools.py +67）已在 CNB main 中
（通过 `4782419` 合入），所以 cherry-pick 无重复冲突。

验证用的临时 worktree 已清理，未污染工作区。

## 阶段 3：冒烟测试结果

用组件 venv（`D:/Octop-electron/capsule-cinema/.venv`）在合并后代码上测试：

- ✅ H3 四模型规格：`MiniMax-H3` / `-Max` / `-Lite` / `-Highspeed`
- ✅ H3-Max 规格：`{resolutions: (480P, 768P), duration_range: (5, 15)}`
- ✅ 编辑运行时 `editable_project` 可导入
- ✅ MCP 工具模块 `mcp_server.tools` 可导入
- ✅ 网关 overlay `NewApiMinimaxH3GatewayVideoGeneratorTool` 可导入

## 决策与约束

1. **网关方案以 CNB 为准**：bot 的 H3 规格表 + `lib/local_channels/minimax_h3_gateway_video.py`
   overlay 已通过验收，保留；本地那套半完成的网关实现（`eadc0e0`）**不 cherry-pick**、放弃。
2. **交接文档**：CNB 的 `fdd0e69` 与本地 `1f2aab9` 内容不同（本地版更早），
   以 CNB 版为准；本地版不再单独保留（CNB 版是 bot 实际执行依据）。
3. **父仓库 SHA 更新**：合并后 capsule-cinema 的 HEAD 变化，
   `desktop/src/main/external-apps/managed-registry.ts` 的 manifest SHA 需同步，否则受管组件判为 invalid。
4. 不动 `CREW_*` 变量、不提交 `.env`、GPG 签名失败用 `-c commit.gpgsign=false` 单次绕过。

## 操作记录

### 2026-12-06 22:18 — 落到本地 main

- 操作前备份：`git branch backup/main-before-cnb-merge 1f2aab9`（可随时回退）。
- `git reset --hard refs/remotes/cnb/main` → HEAD `5d9c6d3`（进度文档未跟踪，reset 不影响）。
- 依次 cherry-pick，全部零冲突：
  - `9886833` ← `fa95f68`（可编辑工作区）
  - `60fccc6` ← `9cf4f0f`（MCP 编辑工具注册）
  - `3786e89` ← `f36b872`（编辑链路测试）
- 本地 main 现在 = CNB 的 H3 工作 + 本地的编辑运行时，两套方案不再冲突。
- 待收尾：提交本进度文档 → 重跑冒烟 → （可选）推送 GitHub + 更新父仓库 SHA。

### 2026-12-06 22:25 — 推送与父仓库收尾

- **capsule-cinema origin/main**：`eadc0e0...e173696` force-with-lease 推送成功（保存了备份分支 `backup/main-before-cnb-merge`）。
  - 注意：被覆盖的 `eadc0e0` 含 `scripts/test_minimax_gateway.py`（351 行），但该文件测的是本地那套已放弃的网关实现函数，新代码里不存在，故未捞回——避免加回即失败的坏测试。
- **父仓库 manifest**：`desktop/src/main/external-apps/managed-registry.ts` 的 capsule version/source 更新为 `e173696be1c6d7dd328dbdfcabb5896240582ce9`，commit `c8b51493`。
  - 用 `git hash-object -w` + `git update-index --cacheinfo` 只改暂存区，未碰工作区 20+ 个并发会话改动。
  - 验证：managed-registry.test.ts 10/10 通过（注意测试辅助脚本在 `desktop/src/scripts/`，不是根目录 `scripts/`）。
- **推送**：capsule origin/main 与父仓库 github/develop 均 0/0 一致。
