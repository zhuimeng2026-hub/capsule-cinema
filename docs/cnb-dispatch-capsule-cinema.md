@npc/CodeBuddy(deepseek-v4.1-flash)

## 背景

本仓库 `capsule-cinema`（胶囊影 studio，分镜生成 / 配音 / 字幕 / 出片）
与 `rea-video`（逐镜拆解）是 Octop-electron（统筹层）下的**两个独立下级应用**。

2026-12-08 核实了两者之间的全部交接面，确认**本仓库有两处必须修**：

1. **结构化交接通道不可达**（★ 最高优先级）—— 影 studio 明明有「锁定分镜」机制，
   但 `storyboard_path` **在无 capsule 时根本进不了 kwargs**，而这正是主流路线。
2. **handoff schema 常量双份定义** —— 与 rea-video 各写一份，改版本漏一边就 AssemblyError。

**规格全文在 Octop-electron 仓**（本派单的权威依据，请先读）：
- `docs/rea-video-capsule-cinema-handoff.md` —— 交接面全貌（三条路线、文件契约、坑位）
- `docs/cnb-handoff-rea-video-capsule-gaps.md` —— **逐条规格**（本派单对应其中的 B / D-影棚侧）

### 实测证据（已核实到行号，非推测）

**① ★ `storyboard_path` 的可达性缺陷（本派单的核心）**
本仓 `scripts/run_video.py`：

| 行 | 内容 | 缩进 |
|---|---|---|
| 388 | `if args.capsule:` | 4 |
| 399 | `capsule_params = parse_json_object_arg(args.capsule_params_json, ...)` | **8（在该分支内）** |
| 533-534 | `if capsule_params.get("storyboard_path"): kwargs["storyboard_path"] = ...` | **8（在该分支内）** |

→ **无 capsule 时 `capsule_params` 永远是 `{}`，`storyboard_path` 进不了 kwargs。**
而「无 capsule 的通用路线」正是 rea-video 拆解 → 重渲染要走的那条路。

**② 但「锁定分镜」机制本身是现成的，且正是我们要的**
本仓 `lib/video_workflows/general_video/flow.py`：

| 位置 | 事实 |
|---|---|
| `:465-471` | `locked_storyboard_path` 存在 → `🔒 读取服务器锁定分镜，跳过 Agno 规划器` |
| `:258-275` | `_load_locked_storyboard()` 校验：存在的 `.json`、≤ 5 MiB（`MAX_LOCKED_STORYBOARD_BYTES`） |
| `:434` | `'locked_storyboard_path': kwargs.get('storyboard_path') or ''` |

→ **不用新造机制**：只要把 `storyboard_path` 送到 `kwargs`，影 studio 就会**跳过 LLM 重排**，
直接用 rea-video 给的逐镜事实（每镜几秒、景别、机位、切点）。

**③ `produce_video` 是通用路线的入口**
本仓 `lib/src/mcp_server/tools.py:307` 的 `produce_video()`，
现在只接受 `requirements`（自由文本）→ 影 studio 只能靠 LLM 重新猜分镜。

**④ schema 常量双份定义**
`HANDOFF_SCHEMA = "rea_video.remake_handoff.v1"` 在两仓各写一份：
- 本仓 `lib/src/remake_assembly.py:27`
- rea-video `rea_video/integrations/capsule_cinema.py:256`

本仓 `lib/src/remake_assembly.py:42` 的 `load_handoff()` 会校验：
```python
raise AssemblyError(f"{path}: unknown handoff schema {data.get('schema')!r}; update rea-video and Capsule Cinema")
```

## 任务范围

### B. 打通结构化交接通道（★ 最高优先级）

| # | 内容 | 落点 |
|---|---|---|
| B1 | 把 `capsule_params` 的解析与 `storyboard_path` 透传**移出 `if args.capsule:` 分支**，让**无 capsule** 的通用路线也能收 `storyboard_path` | 本仓 `scripts/run_video.py:389-407`、`533-534` |
| B2 | 保持向后兼容：**有 capsule 时的现有行为一字不变**（含 `aspect_ratio` / `target_duration` / `accept_preflight_changes` 的 `setdefault` 语义） | 同上 |
| B3 | `produce_video` MCP 工具新增**可选**入参 `storyboard_path`，透传给 `run_video.py` | 本仓 `lib/src/mcp_server/tools.py:307` |
| B4 | 校验：`storyboard_path` 指向的文件不存在 / 非 `.json` / 超 5 MiB → 返回**可读的 `invalid_argument`**，不要让流程中途炸 | 本仓 `lib/src/mcp_server/tools.py` 的 `_invalid_request` 路径 |
| B5 | 校验规则**与 `_load_locked_storyboard()` 一致**（同一套判据：存在的 `.json`、≤ `MAX_LOCKED_STORYBOARD_BYTES`），不要写第二套不一致的规则 | 同上 |

> **B1 是本次的技术关键点**：不修这条，结构化交接根本传不进去。
> 修完之后，`storyboard_only=true` + `storyboard_path` 的组合应当产出
> **与传入分镜逐镜一致**的工作区（而非 LLM 重排的结果）。

### D. G3 —— handoff schema 版本协商（影 studio 侧）

| # | 内容 | 落点 |
|---|---|---|
| D1 | `load_handoff()` 改成**接受已知版本集合**（如 `{v1, v2}`），未知版本才报错 | 本仓 `lib/src/remake_assembly.py:42-48` |
| D2 | 错误文案里**同时打印两侧版本常量的来源**，让跨仓版本漂移一眼可查 | 同上 |
| D3 | 落 handoff 文件时若带了 `schema_compat`（rea-video 侧新增的字段），**读它**用于兼容判定 | 同上 |
| D4 | 加**最小单测**：用 rea-video 侧的 schema 串校验，确认不会因版本漂移而误报 | 本仓测试目录 |

> ⚠️ **不要让两边共享一个 Python 包** —— 两个仓库是独立发行物，
> 跨仓装依赖会破坏「组件可独立更新」的约定。
> 正确做法是**版本协商 + 兼容已知版本集合**。

### E（可选，若有余力）—— G4 runner 侧配合

rea-video 侧的 runner 正在对齐本仓的断点续跑能力
（本仓 `lib/src/remake_runner.py:83-86` 的 `task_fingerprint()`、`:166-182` 的 `keep_task()` / `resume_task_id`）。
若你发现本仓侧有可改进之处（例如 `task_fingerprint()` 的参数集合应包含哪些键才真正唯一），
请一并说明或修正。

## 执行顺序

```
第一批（优先）  B1–B5  打通 storyboard_path 无 capsule 可达性
第二批          D1–D4  G3 schema 版本协商
第三批（可选）  E      G4 runner 侧配合
```

## ⚠️ 请开好权限

**需要 bot 具备向目标分支推送代码的权限。**

请确认以下状态：

- 你的工作分支已存在且 SHA 可解析（可直接 `git fetch origin` 后从它起）：
  - 仓库 `mengxa.com/capsule-cinema`
  - 分支 `feature/rea-video-capsule-handoff`
  - SHA `ffbd2788ca62`
- 起点是本仓 `main`（CNB 上 `main` = `5d9c6d3c1389`）；
  ⚠️ **本仓在 CNB 上没有 `develop` 分支**，请从 `main` 起，
  并先执行 `git fetch origin && git merge origin/main`
- 若推新分支，确保具备该分支写权限；**不要直接推 `main`**
- 推送后**回帖说明分支名与提交号**，便于复核

## 验收

| # | 用例 | 判定 |
|---|---|---|
| 1 | `produce_video(storyboard_path=…)`（**无 capsule**） | 产出工作区的 `storyboard.json` 镜头数与时长与传入一致，**不是 LLM 重排的结果** |
| 2 | 同上，**有 capsule** | 行为与改动前完全一致（回归） |
| 3 | `storyboard_path` 指向不存在的文件 / 非 `.json` / 超 5 MiB | 返回 `invalid_argument`，文案可读，**不抛栈** |
| 4 | G3：用 rea-video 侧的 schema 串校验 | 已知版本被接受；未知版本才报错；本仓单测通过 |

**本地只做冒烟**：改动文件的 lint + typecheck、**相关单文件用例**。
**全量测试交 CI，不要在本地跑全量。**

## 可直接采纳的参考实现

- 本仓已有的锁定分镜读取实现：本仓 `lib/video_workflows/general_video/flow.py:258-360`
  （`_load_locked_storyboard()`）—— **B1/B5 直接用它，不要另写一套**
- 本仓已有的 handoff 加载与校验：本仓 `lib/src/remake_assembly.py:42-48`
  —— **D1/D2 在原处扩展**
- 上游（Octop-electron）侧已按「`produce_video` 接受可选 `storyboard_path`」实现，
  payload 名就是 `storyboard_path`（snake_case），请保持一致。
