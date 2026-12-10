# Capsule Cinema MCP 接入（给 AI Agent 读）

> 把 Capsule Cinema 变成一个 MCP 服务，让 Claude Desktop、Cursor、WorkBuddy、Claude Code、Codex 等任意支持 MCP 的智能体直接调用本地的视频生产能力：查配方、诊断环境、规划、生成、修复分镜。

## 1. MCP 服务器是什么

仓库内置一个 stdio 传输的 MCP 服务器，把运行时能力暴露为 15 个工具：

| 工具 | 作用 | 是否花钱 | 是否改文件 |
| --- | --- | --- | --- |
| `check_environment` | 报告 Python / FFmpeg / 浏览器 / 供应商密钥 / 可用路线 | 否 | 否 |
| `list_capsules` | 列出全部 active 配方（名称、分类、必需输入、标签） | 否 | 否 |
| `show_capsule` | 查看单个配方的完整合同（承诺、适用边界、输入定义） | 否 | 否 |
| `doctor_capsule` | 诊断配方是否可跑（文件完整性、输入、运行前置） | 否 | 否 |
| `list_providers` | 列出已注册供应商与各自解锁的能力 | 否 | 否 |
| `plan_capsule` | 校验请求并预览生产计划 | 否 | 只写计划 |
| `produce_capsule` | 按配方生产视频 | **可能调用付费接口** | 是 |
| `produce_video` | 按自然语言需求生产视频 | **可能调用付费接口** | 是 |
| `repair_scene` | 在既有工作区重生成单个分镜 | **可能调用付费接口** | 是 |
| `reassemble_workspace` | 修完分镜后重新配音、字幕、合成成片 | 否 | 是 |
| `inspect_workspace` | 查看既有运行目录的产物、QA 报告、发布检查点 | 否 | 否 |
| `read_editable_project` | 读取工作区版本、时间线、相对素材路径和可用音色 | 否 | 否 |
| `preview_edit` | 为指定版本生成局部重绘、本地透明图合成、替换视频、本地推拉、配音或配音加字幕的候选预览 | **仅 AI 类调用付费接口** | 是 |
| `get_edit_job` | 轮询候选预览任务，完成后获取预览 ID 和素材 | 否 | 否 |
| `render_edit_version` | 把选中的候选预览合成为新的成片 | 否 | 是 |

服务器是**薄适配层**：真正的业务逻辑仍然在 `lib/src/capsules/` 和 `scripts/` 里，所以 MCP、JSON CLI（`scripts/capsule.py`）和 OpenClaw Skill 三条入口共用同一份实现，不会出现行为分叉。

编辑时先调用 `read_editable_project` 获取 `revision`。提交 `preview_edit` 时为每次编辑提供唯一的 `request_id`，收到 `job_id` 后轮询 `get_edit_job`，再将状态为 `ready` 的 `preview_id` 交给 `render_edit_version`。同一请求可用原 `request_id` 查询已生成结果，失败后重新生成需使用新的 ID。AI 局部重绘和视频生成走 new-api 网关（或兼容的 Seedream/Seedance）；`local_composite` 与 `local_kenburns` 为纯本地、零费用编辑。配音支持已配置的音色，以及 Windows 已安装的中英文系统音色。付费调用只发生在生成 AI 类预览时。

预览和成片保存在运行目录的 `work/editable/` 下，素材路径相对于运行目录。每个镜头可选一个画面预览或视频预览，视频优先于同镜头的静态图。配音替换所选镜头的原音轨，提交空对白可静音该镜头。`voice_captions` 默认输出可切换的字幕轨，设置 `burned_in: true` 会烧录字幕。源画面中已经烧录的字幕可通过 `erase_rect` 指定区域擦除。

### 零成本的本地编辑（不调用付费接口）

除 AI 重绘/图生视频外，还有两类完全本地、零费用的编辑，适合"已有透明素材图、只需贴回并让画面动起来"的场景：

| `edit.kind` | 作用 | 关键字段 |
| --- | --- | --- |
| `local_composite` | 把工作区内的透明 PNG 贴到镜头关键帧上；可选先用 FFmpeg `delogo` 擦掉原主体 | `shot_id`（单镜 ID 或 `"*"` 全部）、`overlay` / `overlay_pool`、`placement`、`erase_rect` |
| `video` + `mode=local_kenburns` | 把静态图用 FFmpeg `zoompan` 缓慢推拉成动态片段 | `shot_id`（单镜或 `"*"`）、`image_preview_id`（可选，指向已有图片预览） |

**单镜贴一张图**：

```json
{
  "kind": "local_composite", "shot_id": "scene_03",
  "overlay": "inputs/angel.png",
  "placement": {"x": 0.55, "y": 0.92, "height": 0.55}
}
```

`placement` 为归一化坐标：`x` 是主体水平中心，`y` 是主体底边，`height` 是主体占画面高度的比例。`overlay` 必须是工作区内相对路径的 PNG/JPEG/WebP（PNG 需带透明通道）。

**批量：素材池轮换贴满所有镜头**（备多张图就能整片替换，零费用）：

```json
{
  "kind": "local_composite", "shot_id": "*",
  "overlay_pool": ["inputs/angel1.png", "inputs/angel2.png", "inputs/angel3.png"],
  "placement": {"x": 0.55, "y": 0.92, "height": 0.55}
}
```

`overlay_pool` 按镜头顺序轮换使用。批量预览返回带 `shot_id` 的多张图，直接把该 `preview_id` 交给 `render_edit_version` 即可整片替换；若要让画面动起来，再提交一条 `{"kind":"video","shot_id":"*","mode":"local_kenburns","prompt":""}`（`shot_id="*"` 时 `prompt` 可留空）。

这套本地能力对应"把视频里每个镜头的主角换成指定形象，并且不消耗图生视频额度"的完整流程：`local_composite`（贴素材）→ `local_kenburns`（推拉动起来）→ `render_edit_version`（拼回成片、保留原音轨）。

AI 局部重绘和视频替换的后端由 `CAPSULE_IMAGE_PROVIDER` / `CAPSULE_VIDEO_PROVIDER` 选择：

| 变量 | 值 | 说明 |
| --- | --- | --- |
| `CAPSULE_IMAGE_PROVIDER` | `newapi` | `image_region` 走 new-api 的 MiniMax `image-01`（`/v1/images/generations`），需要 `MINIMAX_API_KEY`、`MINIMAX_IMAGE_BASE_URL`、`MINIMAX_IMAGE_USE_GATEWAY=1` |
| `CAPSULE_IMAGE_PROVIDER` | `ark` | 默认兼容路径，走火山方舟 Seedream，需要 `ARK_API_KEY` |
| `CAPSULE_VIDEO_PROVIDER` | `gateway` | `video` 替换走 new-api 的 MiniMax Hailuo 2.3（`/v1/videos`），需要 `NEW_API_BASE`、`NEW_API_TOKEN` |
| `CAPSULE_VIDEO_PROVIDER` | `ark` | 默认兼容路径，走火山方舟 Seedance，需要 `ARK_API_KEY` |

`CAPSULE_IMAGE_REFERENCE_TYPE`（`object` / `character`）控制 MiniMax 主体参考类型；换产品图用 `object`，换头像可用 `character`。网关没有 Seedance/H3 渠道时不要选对应引擎，应用不会静默降级。

## 2. 前置条件

```bash
python3.12 --version          # 需要 3.12
ffmpeg -version               # 生成成片前必须；只看配方可暂缺
pip install -r lib/requirements.txt   # 含 mcp>=1.30.0
```

验证服务器能起来（不会进入服务模式，输出一行就退出）：

```bash
python3.12 scripts/mcp_server.py --check
```

预期输出到 stderr：`Capsule Cinema MCP server ready at /path/to/capsule-cinema`

## 3. 客户端配置

启动命令固定为：

```bash
python3.12 <仓库路径>/scripts/mcp_server.py
```

`<仓库路径>` 换成实际绝对路径。服务端不需要额外参数，它会自动定位同级的 `capsules/`、`scripts/`、`output/`。

### WorkBuddy

编辑 `~/.workbuddy/mcp.json`（注意是 `mcp.json`，不是 `.mcp.json`）：

```json
{
  "mcpServers": {
    "capsule-cinema": {
      "command": "python3.12",
      "args": ["C:/capsule-cinema/scripts/mcp_server.py"]
    }
  }
}
```

Windows 上如果 `python3.12` 不在 PATH，改用虚拟环境里的解释器：

```json
{
  "mcpServers": {
    "capsule-cinema": {
      "command": "C:/capsule-cinema/.venv/Scripts/python.exe",
      "args": ["C:/capsule-cinema/scripts/mcp_server.py"]
    }
  }
}
```

写完配置后需要到连接器管理页右上角的自定义连接器入口，对新服务点一次「信任」才会生效。

生产类工具要渲染视频，耗时以分钟计。如果客户端有超时设置，给这个服务配一个大一些的值，避免中途被掐断：

```json
{
  "mcpServers": {
    "capsule-cinema": {
      "command": "C:/capsule-cinema/.venv/Scripts/python.exe",
      "args": ["C:/capsule-cinema/scripts/mcp_server.py"],
      "timeout": 3600
    }
  }
}
```

### Claude Desktop

配置文件位置：

- Windows：`%APPDATA%\Claude\claude_desktop_config.json`
- macOS：`~/Library/Application Support/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "capsule-cinema": {
      "command": "python3.12",
      "args": ["/absolute/path/to/capsule-cinema/scripts/mcp_server.py"]
    }
  }
}
```

改完完全退出并重启 Claude Desktop。

### Cursor

在 Cursor 设置 → MCP 里添加，或编辑 `~/.cursor/mcp.json`：

```json
{
  "mcpServers": {
    "capsule-cinema": {
      "command": "python3.12",
      "args": ["/absolute/path/to/capsule-cinema/scripts/mcp_server.py"]
    }
  }
}
```

### Claude Code

```bash
claude mcp add capsule-cinema -- python3.12 /absolute/path/to/capsule-cinema/scripts/mcp_server.py
```

### Codex

在 `~/.codex/config.toml` 里加：

```toml
[mcp_servers.capsule-cinema]
command = "python3.12"
args = ["/absolute/path/to/capsule-cinema/scripts/mcp_server.py"]
```

### 通用 JSON 格式

任何接受 `mcpServers` 结构的客户端都用这一份：

```json
{
  "mcpServers": {
    "capsule-cinema": {
      "command": "python3.12",
      "args": ["/absolute/path/to/capsule-cinema/scripts/mcp_server.py"],
      "env": {
        "DOTENV_PATH": "/absolute/path/to/capsule-cinema/.env"
      }
    }
  }
}
```

`DOTENV_PATH` 可选。服务器默认读取仓库根目录的 `.env`；只有当密钥放在别处时才需要显式指定。

## 4. 密钥配置

MCP 服务器与 Skill 共用同一套密钥。放在仓库根目录 `.env`（参考 `lib/.env.example`），或者用 `DOTENV_PATH` 指向别处。

关键变量：

| 变量 | 作用 |
| --- | --- |
| `ARK_API_KEY` | 火山引擎豆包（图片 / 视频） |
| `MINIMAX_API_KEY` | MiniMax 图片 / 视频 |
| `AGNES_API_KEY` | Agnes 图片 |
| `DOUBAO_TTS_API_KEY` | 豆包语音合成 |
| `MINIMAX_API_KEY` + `MINIMAX_GROUP_ID` | MiniMax 语音合成 |

**不要把密钥写进 MCP 配置文件**——客户端配置通常会明文保存并可能被同步。

没有密钥时服务器依然可用：`list_capsules`、`show_capsule`、`doctor_capsule`、`check_environment` 全部正常，`repo_signal_grid` 项目介绍视频和仅分镜路线也能跑。

## 5. 智能体该怎么用

服务器在 `instructions` 里带了推荐工作流，核心是**先看后做、不为空转付费**：

1. `check_environment` —— 确认这台机器现在能做什么。
2. `list_capsules` → `show_capsule` —— 找到匹配需求的配方，读懂它的输入契约和「什么时候不该用」。
3. `doctor_capsule` —— 确认这个配方在这台机器上能跑。
4. `plan_capsule` —— 校验请求、预览计划，**不花钱**。这一步能在付费前拦下参数错误。
5. `produce_capsule` / `produce_video` —— 真正生产。**先和用户确认费用**。
6. 出问题时用 `repair_scene` 修单个分镜，而不是整条重跑；修完用 `reassemble_workspace` 把修好的镜头重新合进成片。

想省成本时，先用 `produce_video` 带 `storyboard_only=true` 出分镜，确认方向对了再生成。

## 6. 直接用 CLI

不想接 MCP 也能用同一套能力：

```bash
# 列配方
python3.12 scripts/capsule.py list

# 看某个配方
python3.12 scripts/capsule.py show repo_signal_grid

# 诊断
python3.12 scripts/capsule.py doctor repo_signal_grid

# 规划（不花钱）
python3.12 scripts/capsule.py plan repo_signal_grid \
  --topic "把这个仓库讲成一个 15 秒竖屏介绍视频" \
  --params-json '{}' \
  --output-dir output/my_plan

# 生产
python3.12 scripts/capsule.py run repo_signal_grid \
  --topic "把这个仓库讲成一个 15 秒竖屏介绍视频" \
  --params-json '{}' \
  --output-dir output/my_run
```

所有命令输出 JSON envelope，字段为 `ok` / `status` / `data` / `issues`，便于程序解析。

## 7. 自检

```bash
python3.12 scripts/test_mcp_server.py
```

这个脚本用真实的 MCP 协议握手、列工具、调用只读工具，并验证非法输入（目录穿越）被当作数据拒绝而不是让服务器崩溃。它也已接入 `npm test`。

想要连真实生产一起验证（用零密钥的 `repo_signal_grid` 配方本地渲染一条视频，耗时以分钟计）：

```bash
python3.12 scripts/test_mcp_production.py
```

## 8. 常见问题

**客户端里看不到工具**
先在终端跑 `python3.12 scripts/mcp_server.py --check`。失败说明 Python 或依赖有问题，报错信息会直接指出缺什么。配置写好后要重启客户端；WorkBuddy 还需要在连接器管理页点「信任」。

**工具调用超时**
生产类工具要渲染视频，耗时以分钟计。`check_environment` 正常在 10 秒内返回。如果连只读工具都超时，检查 `PYTHON_BIN` 是否指向了错误的解释器。

**报 `output_dir must stay under ...`**
产出目录被限制在仓库的 `output/` 下，这是有意的，防止写到项目外。想换位置请先确认是安全的。

**`doctor_capsule` 返回 blocked**
多半是这个配方需要某个还没配置的付费供应商。读 `issues` 里的 `missing_env` 字段就知道缺哪个密钥。
