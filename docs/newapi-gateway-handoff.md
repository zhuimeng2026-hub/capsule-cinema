# CNB Bot 交接：capsule-cinema 接入 new-api 网关（阶段一 → 阶段二）

> 交给 cnb.cool 的 NPC bot 执行。**先读完整篇再动手**，不要跳过「约束」段。
> 本文只定义任务与验收，bot 按任务顺序执行，每完成一个任务 commit 一次。
>
> ⚠️ **两条铁律（§1.7 / §1.8）**：① 开工前先自检/开通所需权限，权限不足不得假装完成；
> ② 每个任务 commit 后必须 `git push` 回 `cnb main`，**未推送视为未完成**。
> 2026-12-04 已踩过「报已完成但只在自己工作区 commit、没推远端」的坑。

## 0. 元信息

| 项 | 值 |
|---|---|
| 仓库 | `D:/capsule-cinema`（分支 `main`） |
| 关联仓库 | `D:/Octop-electron`（本任务**不改**） |
| 目标 | 影棚模型调用统一走 new-api 网关：多模型聚合 + 积分计费 |
| 阶段 | 阶段一（配置侧，已完成于本机）/ **阶段二（本文要 bot 做的代码改动）** |
| 上游依据 | 本机 `.workbuddy/memory/2026-12-04.md`、`docs/minimax-*-setup.md` |

## 1. 约束（bot 必须遵守）

1. **不提交 `.env`**：`.gitignore:279-284` 已忽略，任何情况下不得 `git add -f .env`，令牌不得进 Git。
2. **`CREW_*` 不要碰**：`CREW_MODEL_NAME` / `CREW_API_KEY` / `CREW_BASE_URL` 由 Octop 桌面端启动 MCP 子进程时注入（`D:/Octop-electron/desktop/src/main/external-apps/runtime-model.ts:62-91`）。在影棚 `.env` 里写这些变量无效（dotenv `override=False`）。
3. **适配层放 overlay**：`lib/config/env_registry.json:3` 定 `public_channel_policy: official_only`。非官方渠道的适配代码放 git-ignored 的 `local-channels/`（`lib/src/config_registry.py:24-26,37-49`），**不要污染公开代码**。
4. **ffmpeg 必须用完整版**：`C:\tools\ffmpeg\ffmpeg.exe`（N-126826）。PATH 里的 `C:\Users\huawei\bin\ffmpeg.BAT` 是 Remotion 裁剪版，缺 `rawvideo`/`drawtext`，会报误导性错误。
5. **本地只做冒烟**：导入模块、打一两个关键接口、跑单文件用例即可。**全量 pytest 交 CI（CNB `.cnb.yml` 门禁）**，本地不跑。
6. 每个任务单独 commit，commit message 用 `fix:` / `feat:` 前缀，不要 `--no-verify`。
7. **执行前先自检/开通权限**：开工前确认 NPC 对目标仓库具备所需权限（读代码 `repo-code:r`、写入 `repo-code:w`、评论 `repo-notes:rw`、**推送到目标分支**）。权限不足必须先自行在 CNB 后台开通/确认，或在 issue 明确回报「缺哪项权限、需要谁开通」并停止；**不得在权限缺失时"假装完成"**。
   > **根因备忘（2026-12-04 实测）**：本次任务前两次派单全部失败，根因就是**触发时没开工作模式**。
   > CNB 的 `api@npc` / 评论触发都有工作模式开关：评论触发靠编辑器右上角「替我上班」，
   > API 触发靠入参 `workMode: true`（评论 API 的字段名是 `work_mode`）。
   > **未开启时 `CNB_TOKEN` 以只读为主** → NPC 只能读代码、写评论，**无法 commit、无法 push**，
   > 它的「工作区」也只是本次流水线的一次性克隆，会话结束即消失（这正是上次成果全丢的原因）。
   > 另：`workMode` 生效要求调用方令牌含 `repo-npc-start:rw` 且调用者为 **Developer 及以上**，否则被强制置为 false。
   > 触发方自助做法：评论 API 传 `{"body": "...", "work_mode": true}`。
8. **完成的定义 = 推送到远端**：本地 commit / 工作区改动**不算完成**。每个任务 commit 后必须 `git push` 回 `cnb main`（或开 PR），并在 issue 回报 commit hash + **push 的完整输出** + `git log origin/main --oneline` 结果，调用方以远端实际可见为验收依据。**未推送一律视为未完成**，不得以「已 commit / 冒烟通过 / 已执行完」宣称完成；push 报错时把**完整报错原文**贴到 issue，不得跳过。git-ignored 文件（如 `local-channels/` overlay）须单列交付方式（贴完整源码），不能拿"进不了 git"当不推送的借口。

## 2. 背景事实（bot 据此理解，不要重复调研）

### 2.1 链路

```
Octop Settings → Models（provider base_url/api_key，加密存后端）
  → GET /api/providers/runtime-model → CREW_* 三个变量
  → Octop 桌面端 spawn MCP 子进程时注入
  → 影棚 agents.py:138-148 用 OpenAIChat 读 CREW_*（LLM 规划）
```

- 影棚 MCP server 启动：`scripts/mcp_server.py`，stdio 硬编码（`lib/src/mcp_server/server.py:303`）。
- env 加载：`scripts/env_loader.py:30-47`，`DOTENV_PATH` 或仓库根 `.env`，`override=False`。

### 2.2 网关地址与逻辑模型名

| 项 | 值 |
|---|---|
| new-api 网关 | `https://aikey4k.mengxa.com:8443`（`/health` 200，`/v1/models` 需令牌） |
| 豆包 TTS 逻辑模型 | `factory-doubao-volcano-tts`（`lib/custom_tools/audio_generation/doubao_tts_tool.py:25`） |
| MiniMax TTS 逻辑模型 | `speech-2.8-turbo`（`lib/custom_tools/audio_generation/minimax_tts_tool.py:26`） |

### 2.3 各工具网关可配置性（已调研，不要重复）

| 工具 | 变量 | 现状 |
|---|---|---|
| LLM | `CREW_BASE_URL` | ✅ 零代码可用 |
| 豆包 TTS | `DOUBAO_TTS_BASE_URL` | ✅ 已有 `/v1/audio/speech` 分支 |
| MiniMax TTS | `MINIMAX_BASE_URL` | ✅ 已有 `/v1/audio/speech` 分支 |
| Ark Seedream 图像 | `ARK_BASE_URL` | ✅ 路径兼容 `/v1/images/generations` |
| **MiniMax 图像** | `MINIMAX_IMAGE_BASE_URL` | ❌ 私有 `/v1/image_generation`，需改路径 |
| MiniMax H3 视频 | `MINIMAX_VIDEO_BASE_URL` | ❌ 私有异步任务协议 |
| Ark Seedance 视频 | `ARK_BASE_URL` | ❌ 私有 `/contents/generations/tasks` |

## 3. 任务清单

### TASK-1：修复 `MINIMAX_BASE_URL` 变量冲突（P0，最小改动）

**问题**：`MINIMAX_BASE_URL` 被两个工具共用且语义冲突：
- `lib/custom_tools/audio_generation/minimax_tts_tool.py:91-101`：当**网关开关**，走 `/v1/audio/speech`（正确）
- `lib/custom_tools/image_generation/minimax_image_generator_tool.py:208-213`：当**图像端点回退**，走 `/v1/image_generation`（new-api 不认）

设了 `MINIMAX_BASE_URL=https://<gateway>` 会 TTS 通、图像坏。

**要做**：
1. 在 `minimax_image_generator_tool.py` 中，**移除对 `MINIMAX_BASE_URL` 的回退**，只保留 `MINIMAX_IMAGE_BASE_URL` → 默认 `https://api.minimaxi.com`。改 `:208-213`。
2. 在两处加注释说明冲突（TTS 侧 `:91` 与图像侧 `:211`），防止后人再踩。
3. 在 `lib/config/env_registry.json` 登记 `MINIMAX_IMAGE_BASE_URL`（当前只登记了 `MINIMAX_*` 其他项，确认是否存在）。

**验收**：
- 设 `MINIMAX_BASE_URL=<gateway>` 后，图像工具的 base_url 仍为官方端点（单测或直接 import 检查）。
- `python -m py_compile` 两文件通过。

### TASK-2：MiniMax 图像工具改走网关路径（P1）

**问题**：网关暴露 `POST /v1/images/generations`，工具走 `POST /v1/image_generation`。payload 网关已兼容（`aspect_ratio` / `prompt_optimizer` 原生字段支持）。

**要做**：
1. `lib/custom_tools/image_generation/minimax_image_generator_tool.py:240-245`：当 base_url 指向网关时，路径改为 `/v1/images/generations`。
   - 判断方式优先用显式开关（如 `MINIMAX_IMAGE_USE_GATEWAY=1`），不要靠 base_url 字符串猜测。
   - 避免把 `https://host/v1` 拼成 `/v1/v1/images/generations`：路径拼接前统一 `rstrip("/")`，且区分"根地址"与"含 /v1 地址"。
2. 网关错误可能藏在 HTTP 200 里（`n>9` 上游拒绝但网关仍 200，按 `n` 扣费）。`:246` 现在只判状态码，要加 `error` 字段检测。
3. 图片 URL 24h 过期——现有立即下载逻辑（`:257-267`）已应对，不要破坏。

**验收**：
- 加开关后，官方端点行为完全不变（回归）。
- 网关模式下路径正确、错误能被捕获。

### TASK-3：视频工具网关适配层（P2，放 local-channels）

**问题**：MiniMax H3 视频（`minimax_h3_video_generator_tool.py`）与 Ark Seedance（`volcengine_seedance_video_generator_tool.py`）都是私有异步任务协议，网关对应 `/v1/videos` + `/v1/videos/{id}` + `/v1/videos/{id}/content`。

**要做**：
1. 在 `local-channels/` 下建适配层，映射：
   - 提交：私有 payload → `{model, prompt, seconds, size, metadata.first_frame_image}`
   - 轮询：`/v1/videos/{id}`
   - 下载：`/v1/videos/{id}/content`
2. 参考 `docs/minimax-video-setup.md:236-256,310-328,438-470`（网关端点与 Python 示例）。
3. 注意 V1 模型（`MiniMax-H3` 走 V2 / `hailuov2`，网关有 `EstimateBilling`；V1 适配器没有，定价口径不同）。

**验收**：
- 不启用适配层时，官方路径行为不变。
- 适配层能被 `lib/src/config_registry.py` 的 overlay merge 加载到。

> ⚠️ **2026-12-04 实测补充：上一版 TASK-3 交付虽然自带 smoke 全过，但与影棚运行时对接是断的。**
> 派单时**必须**带上 §3.1 的 5 条验收，否则 bot 会重复交付「协议层 + 纯函数」而没有可用适配器。

### 3.1 TASK-3 的硬性验收（必须用影棚真实加载路径验证，不能只跑自带 smoke）

**影棚的消费点是 `lib/custom_tools/video_generation/video_generation_tool.py:105-106`**：

```python
record = load_tool_registry()[class_name]
return getattr(import_module(record["module"]), class_name)()
```

即：**注册表的键名会被当作类名去 `getattr`**，`module` 必须是能 `import_module()` 成功的 dotted path，
模块里**必须有同名 `BaseTool` 子类**（含 `name` / `description` / `args_schema` / `_run`）。

三个已实测确认的坑：

| # | 坑 | 症状 | 正确做法 |
|---|---|---|---|
| 1 | `module` 写 `local_channels.x`，但目录是 `local-channels`（连字符非合法包名），且影棚**没有** overlay 的 sys.path 映射或 import hook | `ModuleNotFoundError: No module named 'local_channels'` | 目录名合法化 / 加 `__init__.py` / `module` 写可导入路径，**并自己跑一次 import 验证** |
| 2 | 只写了纯函数（`generate()`），没有 `BaseTool` 子类 | `AttributeError` | 补真正的 Tool 类，**类名 == 注册表键名** |
| 3 | `env_registry.json` overlay 用了 `envs` 键 | `load_registry('env_registry.json','envs')` 返回 0 条 | 键名是 **`env`**（`tool_registry.yaml` → `tools`，`env_registry.json` → `env`） |

**验收 1（最关键）：真实实例化**
```bash
"$PY" -c "
import sys; sys.path.insert(0, r'D:/capsule-cinema/lib')
from importlib import import_module
from src.config_registry import load_tool_registry
for name, rec in load_tool_registry().items():
    if name.startswith('NewApi'):
        print('OK', name, type(getattr(import_module(rec['module']), name)()).__name__)
"
```

**验收 2：走影棚真实入口**
```bash
"$PY" -c "
import sys; sys.path.insert(0, r'D:/capsule-cinema/lib')
from custom_tools.video_generation.video_generation_tool import resolve_video_tool
print('OK', type(resolve_video_tool('<runtime_engine 值>')).__name__)
"
```
（引擎 key 取注册表 `runtime_engine` 字段，先用 `registered_video_engines()` 确认实际值。）

**验收 3：overlay 合入且公开工具不丢**——`load_registry('env_registry.json','env')` 必须 > 0。

**验收 4：干净 clone 可用**——在 `git clone` 出来的新目录里重跑验收 1。
这条专门防「文件没进仓库 / 被 `.gitignore` 吞掉」——`.gitignore:30` 忽略 `local-channels/`，
而 bot 工作区是全新 clone，拿不到本机已有的 overlay 文件，需要 `.gitignore` 加 `!` 例外或换落点。

**验收 5：官方路径不回归**——`registered_video_engines()` 里官方引擎仍在。

## 4. 验收命令（bot 跑这些）

```bash
PY="C:/Users/huawei/.workbuddy/binaries/python/envs/default/Scripts/python.exe"

# 语法检查
"$PY" -m py_compile \
  D:/capsule-cinema/lib/custom_tools/image_generation/minimax_image_generator_tool.py \
  D:/capsule-cinema/lib/custom_tools/audio_generation/minimax_tts_tool.py

# 网关冒烟（需先在 .env 填 NEW_API_TOKEN，bot 不要自己编造令牌）
"$PY" D:/capsule-cinema/scripts/check_newapi_gateway.py

# 导入检查（确认工具模块可加载）
"$PY" -c "import sys; sys.path.insert(0, r'D:/capsule-cinema/lib'); from custom_tools.image_generation import minimax_image_generator_tool; print('OK')"
```

## 5. 明确不做（本次范围外）

- 不改 `D:/Octop-electron`（Octop 侧 provider / active model / token_quota 由用户处理）。
- 不改 `CREW_*` 注入逻辑。
- 不做中英互译执行器（LLM 能给译文，但"写回 storyboard → 重烧字幕"编排另立任务）。
- 不碰 `LocalRemakeEditor.tsx` 的「可替换元素」Card（前端任务，另立）。
- 不运行全量 pytest（交 CI）。

## 6. 参考资料

- `docs/minimax-image-01-setup.md` —— new-api 图像网关实测（端点、参数、计费坑）
- `docs/minimax-video-setup.md` —— new-api 视频网关实测（异步任务、定价）
- `.workbuddy/memory/2026-12-04.md` —— 本阶段探查与落盘记录
- `41.Octop视频链路专题/Octop-rea-video-capsule-cinema复合项目专题.md`（ob-vault）—— 完整能力边界与链路
