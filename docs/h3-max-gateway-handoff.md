# CNB Bot 交接：capsule-cinema 支持 MiniMax H3-Max / H3-Lite / H3-Highspeed

> 交给 cnb.cool 的 NPC bot 执行。**先读完整篇再动手**，不要跳过「约束」段。
> 本文只定义任务与验收，bot 按任务顺序执行，每完成一个任务 commit 一次。

## 0. 元信息

| 项 | 值 |
|---|---|
| 仓库 | `cnb.cool/mengxa.com/capsule-cinema`（分支 `main`） |
| 关联仓库 | `cnb.cool/mengxa.com/Octop-electron`（本任务**不改**） |
| 目标 | 让影棚支持 MiniMax H3 家族的 4 个模型，并支持经 new-api 网关调用 |
| 前序任务 | issue #2 的 TASK-1/2/3 已完成并合入 `main`（`fb78ef8` / `1d78037` / `614617a`） |
| 上游依据 | 官方 V2 接口文档 + `docs/minimax-video-setup.md` |

## 1. 约束（bot 必须遵守）

1. **不提交 `.env`**：`.gitignore` 已忽略，任何情况下不得 `git add -f .env`，令牌不得进 Git。
2. **`CREW_*` 不要碰**：`CREW_MODEL_NAME` / `CREW_API_KEY` / `CREW_BASE_URL` 由 Octop 桌面端启动 MCP 子进程时注入（`D:/Octop-electron/desktop/src/main/external-apps/runtime-model.ts:62-91`）。在影棚 `.env` 里写这些变量无效（dotenv `override=False`）。
3. **不要重做 issue #2 的 TASK-1/2/3**：那三项已合入 `main`。**但注意**（见第 2 节），TASK-2 的实现与本任务要改的 `minimax_image_generator_tool.py` 是同一个文件，改动时**不要覆盖**已合入的 `MINIMAX_IMAGE_USE_GATEWAY` 开关逻辑。
4. **适配层放 overlay**：非官方渠道的适配代码放 `lib/local_channels/`（`lib/src/config_registry.py:24-26,37-49`），**不要污染公开代码**。这是 `public_channel_policy: official_only` 的既有约定。
5. **ffmpeg 必须用完整版**：`C:\tools\ffmpeg\ffmpeg.exe`。PATH 里的 `C:\Users\huawei\bin\ffmpeg.BAT` 是 Remotion 裁剪版，缺 `rawvideo`/`drawtext`，会报误导性错误。
6. **本地只做冒烟**：导入模块、打一两个关键接口、跑单文件用例即可。**全量 pytest 交 CI**，本地不跑。
7. **GPG 签名坑**：本仓库 `commit.gpgsign=true`，但 NPC 环境可能没有可用 GPG key。若 commit 报签名失败，用 `git -c commit.gpgsign=false commit` 单次绕过，**不要**去改仓库的 git config。
8. 每个任务单独 commit，commit message 用 `fix:` / `feat:` 前缀，不要 `--no-verify`。

## 2. 背景事实（bot 据此理解，不要重复调研）

### 2.1 已合入的网关实现（issue #2 成果）

| 提交 | 内容 |
|---|---|
| `fb78ef8` | 图像工具移除对 `MINIMAX_BASE_URL` 的回退（该变量是 TTS 的网关开关，语义冲突） |
| `1d78037` | 图像工具加 `MINIMAX_IMAGE_USE_GATEWAY=1` 开关，走 `/v1/images/generations`；含 `/v1/v1` 路径折叠、HTTP-200 内嵌 error 检测、`success_count` 校验 |
| `614617a` | 视频网关适配层放 `lib/local_channels/`（`new_api_videos.py` / `minimax_gateway_video.py`）；`load_registry()` 修好了 env list 与 mapping 的形状假设 |

**已修好的坑，不要重新踩**：
- `MINIMAX_BASE_URL` 语义冲突（TTS 开关 vs 图像端点）→ 图像侧只认 `MINIMAX_IMAGE_BASE_URL` + 独立开关
- 网关 base_url 若已含 `/v1`，再拼 `/v1/...` 会变成 `/v1/v1/...` → 拼接前统一折叠
- 网关可能 HTTP 200 但 body 里带 `error` → 必须查 body
- 网关按**请求的 n** 扣费，即使 `metadata.success_count < n` → 必须校验
- `local-channels/` 带连字符不是 Python 包 → 放 `lib/local_channels/`
- 每个 registry key 必须是真实 `BaseTool` 子类（有 `name`/`description`/`args_schema`/`_run`），否则 `getattr(module, class_name)` 失败

### 2.2 现状：网关视频适配器只覆盖 V1 家族

`lib/local_channels/` 里现有两个引擎：

| engine key | 模型 | 能力 |
|---|---|---|
| `gateway-minimax-hailuo-2.3` | `MiniMax-Hailuo-2.3` | 文生 + 图生（网关侧首帧走 `metadata.first_frame_image`） |
| `gateway-seedance2.0` | `doubao-seedance-2-0-260128` | 文生 + 图生 |

**都没有 H3 系列**。本任务补上。

### 2.3 官方 V2 接口的 H3 家族（关键事实）

同一个端点 `POST /v2/video_generation`，**同一套 `content[]` 协议**，只换 `model` 字段：

| 模型 | 分辨率 | 时长 | 说明 |
|---|---|---|---|
| `MiniMax-H3` | `768P` / `2K` | 4–15s | 画质优先，现有实现就是它 |
| `MiniMax-H3-Highspeed` | `480P` / `768P` | 4–15s | 质量与速度兼顾 |
| `MiniMax-H3-Lite` | `480P` / `768P` | 4–15s | 低成本，适合批量尝试 |
| `MiniMax-H3-Max` | `480P` / `768P` | **5–15s** | 极速生成（fal.ai 后训练） |

官方每秒价（国际站）：`H3-Max 480P` $0.05/s、`H3-Max 768P` $0.08/s、`H3 768P` $0.08/s、`H3 2K` $0.13/s。

⇒ **H3-Max 480P 是最便宜的预览路线**，比 H3 2K 便宜约 2.6 倍。

其它 V2 契约要点：
- `resolution` 必填；`duration` 必填、整数；`ratio` 文生视频必填且**不能是 `adaptive`**，图生/首尾帧恒为 `adaptive`
- `generate_audio` 默认 `true`；`aigc_watermark` 默认 `false`
- `extra.prompt_expansion_mode` 是 **H3-Max 专属**字段（`disabled` / `balanced`（默认） / `quality`）
- 响应形状：创建返回 `task_id`；查询 `GET /v2/query/video_generation/{task_id}` 返回 `{"task": {...}}`，`task.status` 取值 `queued`/`running`/`succeeded`/`failed`/`cancelled`，成功后 `task.content.url` 是视频地址
- `H3-Lite` 暂不支持 `adaptive`（多模态参考场景需显式指定具体比例）

### 2.4 网关侧当前没有 H3 渠道（重要）

远程网关 `https://aikey4k.mengxa.com:8443` 的 `/api/pricing` 目前列出的 MiniMax 视频模型只有：
`MiniMax-Hailuo-2.3` / `-2.3-Fast` / `MiniMax-Hailuo-02` / `T2V-01` / `I2V-01` / `S2V-01`。
**连 `MiniMax-H3` 都没有，更没有 H3-Max。**

网关代码侧**已有 `hailuov2` 适配器**（H3 专用，且**实现了 `EstimateBilling`**，按秒 + 分辨率计倍率，比 V1 家族的固定单价精确），只是还没配渠道。

⇒ **网关渠道由用户另行安排。** 本任务要保证的是：
1. 代码侧**完整支持** H3 家族（官方直连路径可立即用）
2. 网关路径**代码就绪**：网关渠道补上后无需再改代码即可走网关
3. 网关侧**当前不可用**时必须**明确报错**，不能静默降级或假装成功

### 2.5 现有 H3 直连实现的硬编码（要放开的地方）

`lib/custom_tools/video_generation/minimax_h3_video_generator_tool.py`：

| 位置 | 现状 | 要改成 |
|---|---|---|
| `minimax_api_version()` | 只认 V1 家族，其余都当 V2 | H3 家族已是 V2，**无需改**（确认即可） |
| `build_minimax_h3_payload()` | 强制 `model == "MiniMax-H3"` 且 `resolution == "2K"` | 按模型放开 model 白名单与分辨率档位 |
| `_duration_seconds()` | 固定 4–15 秒 | H3-Max 收紧为 5–15 秒 |
| `MINIMAX_H3_RESOLUTION` | 单值 `"2K"` | 改成按模型查表 |

## 3. 任务清单

### TASK-1（先做）：放开 H3 家族的 model 白名单与规格

**目标**：`build_minimax_h3_payload` 支持 4 个模型各自的分辨率与时长约束。

**要做**：
1. 在 `minimax_h3_video_generator_tool.py` 新增模型规格表，例如：

```python
# Each H3-family model has its own resolution tiers and duration window.
MINIMAX_H3_MODEL_SPECS = {
    "MiniMax-H3":            {"resolutions": ("768P", "2K"),  "duration_range": (4, 15)},
    "MiniMax-H3-Highspeed":  {"resolutions": ("480P", "768P"), "duration_range": (4, 15)},
    "MiniMax-H3-Lite":       {"resolutions": ("480P", "768P"), "duration_range": (4, 15)},
    "MiniMax-H3-Max":        {"resolutions": ("480P", "768P"), "duration_range": (5, 15)},
}
```

2. `build_minimax_h3_payload()` 改为：按 `model` 查规格 → 校验 `resolution` 在该模型允许档位内 → 校验 `duration` 在该模型时长区间内。**保留**「H3 家族不支持的 model 一律报错」的原有严格性，不要放宽成任意 model 都放行。
3. `_duration_seconds()` 改为接受模型的时长区间。
4. 现有 `MiniMax-H3` 的行为**必须完全不变**（回归重点）：`model=MiniMax-H3` + `resolution=2K` + `duration=5` 仍然正常构造。
5. **保留 H3 的降级禁令**：现有 `video_generator.py:198-205` 的 `_fallback_engines` 对 `minimax-h3` 禁止降级。H3 家族其它成员（Max/Lite/Highspeed）也应禁止降级到 720p 引擎 —— 但如果它们被登记为 `explicit_only`，降级链天然不会带它们，**先确认现状再决定要不要改**，不要盲改。

**验收**：
- 加一个单测文件 `tests/test_minimax_h3_models.py`，覆盖：4 个模型各自合法/非法分辨率与时长；`MiniMax-H3` + `2K` 回归不变。
- `python -m pytest tests/test_minimax_h3_models.py -q` 通过。

### TASK-2：新增 H3 家族引擎记录与别名

**目标**：让运行时能按引擎键选到具体 H3 家族成员。

**要做**：
1. `lib/config/video_engines.yaml` 新增引擎记录。建议键名与规格：

| engine key | default_model | resolutions | 时长 | aliases |
|---|---|---|---|---|
| `minimax-h3-max` | `MiniMax-H3-Max` | 480P / 768P | 5–15 | `minimax_h3_max`, `MiniMax-H3-Max`, `h3max` |
| `minimax-h3-lite` | `MiniMax-H3-Lite` | 480P / 768P | 4–15 | `minimax_h3_lite`, `MiniMax-H3-Lite`, `h3lite` |
| `minimax-h3-highspeed` | `MiniMax-H3-Highspeed` | 480P / 768P | 4–15 | `minimax_h3_highspeed`, `MiniMax-H3-Highspeed`, `h3highspeed` |

2. `features` 照 `minimax-h3` 现有条目填（`text_to_video` / `image_to_video` / `first_last_frame` / `multimodal_reference` 均为 `true`，`native_audio` 为 `true`），但 `resolutions` 与 `duration_range` 按上表。
3. `best_for` / `strengths` / `weaknesses` 写清楚定位差异：
   - `minimax-h3-max`：最快最便宜，适合低成本预览与批量尝试
   - `minimax-h3-lite`：最低成本创意探索
   - `minimax-h3-highspeed`：质量与速度兼顾
   - 共同 `weaknesses`：不支持 2K；文生视频必须指定具体画幅；结果下载链接有时效
4. **`selection_rules` 决策**（见第 4 节，需在动手前按用户口径执行；本任务默认按「显式指定」处理）：
   - `minimax-h3` 现在是 `high_resolution_explicit`，选它就禁止降级
   - H3 家族其余成员**建议 `explicit_only`**：它们是「便宜快速」路线，与 `seedance2.0` 默认路线不同，不应被自动选中
   - 若按显式处理，加入 `selection_rules.explicit_only` 列表
5. `lib/config/tool_registry.yaml` 与 `lib/config/tool_capabilities.yaml` 登记对应工具类（`runtime_engine` 指向新键）。
6. `lib/config/env_registry.json` 登记模型覆盖变量（参考现有 `MINIMAX_VIDEO_MODEL` 的登记方式）。

**验收**：
- `python -c "import sys;sys.path.insert(0,'lib');from src.video_engines import get_engine_spec;print(get_engine_spec('minimax-h3-max'))"` 能解析出规格。
- 别名归一化可用：`normalize_engine_name('h3max')` → `minimax-h3-max`。
- `references/channel-policy.md` 与 `references/engines-and-voices.md` 补上这几个引擎的选择说明。

### TASK-3：网关路径就绪（V2 家族走 new-api）

**目标**：网关侧 H3 渠道补上后，`MiniMax-H3` / `H3-Max` 等能经网关调用，无需再改代码。

**要做**：
1. 在 `lib/local_channels/` 新增（或扩展）一个 **H3 家族走网关**的适配器，引擎键建议 `gateway-minimax-h3`（或按模型再分键）。
2. 网关的 V2 task 通路与 V1 家族**不是同一个适配器**：
   - V1 家族（现有 `new_api_videos.py`）：`POST /v1/videos` → `GET /v1/videos/{id}` → `GET /v1/videos/{id}/content`
   - V2 家族（H3）：网关侧对应 `hailuov2` 适配器，**具体端点以网关实际实现为准**
   ⇒ **不要假设 V1 的三个端点对 V2 同样成立**。先读网关侧 `relay/channel/task/hailuov2/` 的适配器实现确认端点与请求体形状，再写代码。若网关端点无法从公开信息确认，**在代码里把端点做成可配置**，并在文档里写明「待网关侧确认」。
3. **网关当前没有 H3 渠道**（见 2.4）⇒ 代码必须能在「网关不支持该模型」时**明确报错**，不得静默降级、不得假装成功。
4. 请求体注意网关的 `metadata` 语义（**这是 new-api 的既有契约，别踩**）：
   - 网关把整个 `metadata` 反序列化进上游请求，且该反序列化是**覆盖式**的 ⇒ `model` 与 `prompt` 必须在 `metadata` 里**重复写一遍**，否则被覆盖成空
   - 首帧图**只能**走 `metadata.first_frame_image`；顶层 `image` / `images` 字段会被**静默忽略**
5. 网关错误可能藏在 HTTP 200 里 ⇒ 查 body 的 `error` 字段；上游额度耗尽会返回 `code: "2056"`，要单独识别并提示「额度不足」，不要重试。

**验收**：
- 单测覆盖：网关不可用时明确报错；`metadata` 覆盖式契约被正确实现（重复写 model/prompt）；`2056` 被识别。
- **不要在真实网关上跑计费调用**（视频按条计，日池 3 条/24h）。只做打桩测试。

### TASK-4（可选，做不做都行）：回归与文档

- `scripts/run_tests.mjs` 纳入新增的单测文件。
- `docs/minimax-video-setup.md` 补一节「H3 家族与网关」，写清：模型规格对照、每模型分辨率/时长、网关侧现状（无 H3 渠道）、以及「代码已就绪、等渠道补上」。

## 4. 需要用户确认的一个口径（本任务按默认执行）

`minimax-h3-max` 是否进 `selection_rules.supported`（可被自动选中）？

- **默认（本任务按此执行）**：进 `explicit_only` —— 必须显式 `video_engine=minimax-h3-max` 才用，不参与自动选择与降级链。
- 理由：它是「便宜快速」路线，与默认的 `seedance2.0`（720p + 原生有声）定位不同；自动选中会让用户在没预期的情况下从 Seedance 切到 MiniMax。
- 若用户后续要求改为可自动选中，改 `selection_rules` 即可，代价很小。

## 5. 验收命令（bot 跑这些）

```bash
# 语法检查
python -m py_compile \
  lib/custom_tools/video_generation/minimax_h3_video_generator_tool.py \
  lib/src/video_engines.py

# 新增单测
python -m pytest tests/test_minimax_h3_models.py -q

# 引擎解析冒烟
python -c "import sys; sys.path.insert(0,'lib'); \
from src.video_engines import get_engine_spec, normalize_engine_name; \
print(normalize_engine_name('h3max')); print(get_engine_spec('minimax-h3-max'))"

# 全量留给 CI，本地不跑
```

## 6. 明确不做（本次范围外）

- 不改 `cnb.cool/mengxa.com/Octop-electron`（Octop 侧 provider / active model / token_quota 由用户处理）。
- 不改 `CREW_*` 注入逻辑。
- 不在网关侧新增 H3 渠道（**用户另行安排**）。
- 不在真实网关上跑计费调用。
- 不重做 issue #2 的 TASK-1/2/3。
- 不跑全量 pytest（交 CI）。

## 7. 参考资料

- `docs/minimax-video-setup.md` —— new-api 视频网关实测（端点、参数、计费坑）
- `docs/minimax-image-01-setup.md` —— new-api 图像网关实测
- `docs/newapi-gateway-handoff.md` —— issue #2 的交接规格（本任务的直接前序）
- 官方 V2 接口：`POST https://api.minimax.cn/v2/video_generation`，查询 `GET /v2/query/video_generation/{task_id}`
