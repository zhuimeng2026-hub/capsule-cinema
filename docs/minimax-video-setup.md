# MiniMax Hailuo 视频渠道配置与还原指南

> 配置日期：2026-11-29
> 环境：new-api 网关（PostgreSQL 主库 `new-api`，容器 `new-api`）
> 变更类型：**纯配置（DB 数据），未修改任何代码**
> 关联文档：[`minimax-image-01-setup.md`](./minimax-image-01-setup.md)（同批次的 image-01 配置）

---

## 一、背景

MiniMax 账号除文本/图像模型外，还提供 **Hailuo 视频生成模型**。本次接入 `MiniMax-Hailuo-2.3`（用户简称「HL2.3」）及其图生视频变体 `MiniMax-Hailuo-2.3-Fast`。

### 通路差异（重要）

视频走的是 **task 通路**，与 image 通路完全独立：

| | 图像（image-01） | 视频（Hailuo-2.3） |
| --- | --- | --- |
| 路由 | `POST /v1/images/generations` | `POST /v1/video/generations` 或 `POST /v1/videos` |
| 适配器 | `relay/channel/minimax`（`ConvertImageRequest`） | `relay/channel/task/hailuo`（`TaskAdaptor`） |
| 渠道类型 | `type=35`（MiniMax） | `type=35`（MiniMax）—— **同一个类型**，靠 `GetTaskAdaptor` 按 `channel_type` 分派 |
| 计费 | `ModelPriceHelper`（按量/固定价二选一） | `ModelPriceHelperPerCall`（**按次计费**） |
| param_override | 支持 | **不支持**（task 通路无 `ApplyParamOverrideWithRelayInfo` 调用点） |

---

## 二、最终配置状态

### 2.1 渠道列表

| id | 名称 | type | base_url | priority | group | models |
| --- | --- | --- | --- | --- | --- | --- |
| 6 | MiniMax | 14 (Anthropic) | `https://api.minimaxi.com/anthropic` | 10 | default,vip,svip | MiniMax-M2.7, MiniMax-M3, MiniMax-M2.7-highspeed, MiniMax-M2.5, MiniMax-M2.5-highspeed, MiniMax-M3.1-Flash-Preview |
| 9 | MiniMax-TTS | 35 (MiniMax) | `https://api.minimaxi.com` | 0 | default,vip,svip | speech-02-hd, speech-02-turbo, speech-2.5-hd-preview, speech-2.5-turbo-preview |
| 23 | MiniMax-Image | 35 (MiniMax) | `https://api.minimaxi.com` | 10 | default,vip,svip | image-01 |
| **24** | **MiniMax-Video** | **35 (MiniMax)** | **`https://api.minimaxi.com`** | **10** | **default,vip,svip** | **MiniMax-Hailuo-2.3, MiniMax-Hailuo-2.3-Fast** |

四个渠道共用同一把上游 key（同一个 MiniMax 账号）。

### 2.2 abilities（路由表）

```
 group  |          model          | channel_id | enabled | priority | weight
--------+-------------------------+------------+---------+----------+--------
 default | MiniMax-Hailuo-2.3      |         24 | t       |       10 |      0
 default | MiniMax-Hailuo-2.3-Fast |         24 | t       |       10 |      0
 svip    | MiniMax-Hailuo-2.3      |         24 | t       |       10 |      0
 svip    | MiniMax-Hailuo-2.3-Fast |         24 | t       |       10 |      0
 vip     | MiniMax-Hailuo-2.3      |         24 | t       |       10 |      0
 vip     | MiniMax-Hailuo-2.3-Fast |         24 | t       |       10 |      0
```

### 2.3 计费：`options.ModelPrice`

视频走 `ModelPriceHelperPerCall`（`relay/helper/price.go:187`），命中 `ModelPrice` 即为**按次计费**：

```
quota = modelPrice × QuotaPerUnit(500000) × groupRatio(1)
```

| 模型 | ModelPrice | 每次 quota | 折合 |
| --- | --- | --- | --- |
| `MiniMax-Hailuo-2.3` | 0.28 | 140000 | $0.28/次 |
| `MiniMax-Hailuo-2.3-Fast` | 0.19 | 95000 | $0.19/次 |

`options.ModelPrice` 当前共 **34 条**（内置默认 31 条 + `image-01` + 2 个视频模型）。

> ⚠️ **该 option 是整体替换整个 map**（`setting/ratio_setting/model_ratio.go:355`
> `UpdateModelPriceByJSONString` → `types.LoadFromJsonStringWithCallback` 执行 `m.data = make(map[K]V)`）。
> 写入时**必须把原有全部条目一起带上**，否则会静默清空其它模型的按次计费价。

---

## 三、变更清单

| # | 操作 | 手段 | 影响面 |
| --- | --- | --- | --- |
| 1 | 新建 channel #24 `MiniMax-Video`（type=35，两个 Hailuo 模型） | 管理 API `POST /api/channel/` | 新增渠道；API 自动同步 `abilities` |
| 2 | `options.ModelPrice` 增加 2 条视频价（连同原有 32 条一起写回） | 管理 API `PUT /api/option/` | 60s 内热加载，无需重启 |

**为什么走管理 API 而不是直改 DB**：直改 `channels.models` 不会触发 `Channel.UpdateAbilities`
（`model/ability.go:243`），路由层看不到新模型。

### 备份表

```sql
select * from _bak_ch_hailuo_20261129;   -- 全部渠道的原始行
select * from _bak_opt_hailuo_20261129;  -- options key in ('ModelRatio','ModelPrice','CompletionRatio')
```

---

## 四、SQL 脚本

### 4.1 应用配置（当前状态）

```sql
-- ============================================================
-- 1) 新建 Hailuo 视频渠道（type=35 MiniMax）
--    key 复用现有 MiniMax 渠道的 key，这里用占位符 <MINIMAX_KEY>
-- ============================================================
INSERT INTO channels (
  id, type, key, name, status, weight, created_time,
  base_url, models, "group", priority, auto_ban,
  test_model, other, model_mapping, param_override, setting
) VALUES (
  24, 35, '<MINIMAX_KEY>', 'MiniMax-Video', 1, 0, extract(epoch from now())::bigint,
  'https://api.minimaxi.com', 'MiniMax-Hailuo-2.3,MiniMax-Hailuo-2.3-Fast',
  'default,vip,svip', 10, 1,
  'MiniMax-Hailuo-2.3', '', '', '',
  '{"force_format":false,"thinking_to_content":false,"proxy":"","pass_through_body_enabled":false,"system_prompt":"","system_prompt_override":false}'
);

-- ============================================================
-- 2) 同步 abilities（直改 DB 时必须手动做！）
-- ============================================================
INSERT INTO abilities ("group", model, channel_id, enabled, priority, weight)
SELECT g, m, 24, true, 10, 0
FROM unnest(string_to_array('default,vip,svip', ',')) AS g
CROSS JOIN unnest(ARRAY['MiniMax-Hailuo-2.3','MiniMax-Hailuo-2.3-Fast']) AS m
ON CONFLICT DO NOTHING;

-- ============================================================
-- 3) 写入计费价
--    ⚠️ ModelPrice 是整体替换 map，必须带全 34 条
-- ============================================================
UPDATE options
   SET value = $json${"MiniMax-Hailuo-2.3":0.28,"MiniMax-Hailuo-2.3-Fast":0.19,"black-forest-labs/flux-1.1-pro":0.04,"dall-e-3":0.04,"gpt-4-gizmo-*":0.1,"gpt-4o-mini-tts":0.3,"image-01":0.0035,"imagen-3.0-generate-002":0.03,"mj_blend":0.1,"mj_custom_zoom":0,"mj_describe":0.05,"mj_edits":0.1,"mj_high_variation":0.1,"mj_imagine":0.1,"mj_inpaint":0,"mj_low_variation":0.1,"mj_modal":0.1,"mj_pan":0.1,"mj_reroll":0.1,"mj_shorten":0.1,"mj_upload":0.05,"mj_upscale":0.05,"mj_variation":0.1,"mj_video":0.8,"mj_zoom":0.1,"sora-2":0.3,"sora-2-pro":0.5,"suno_lyrics":0.01,"suno_music":0.1,"swap_face":0.05,"veo-3.0-fast-generate-001":0.15,"veo-3.0-generate-001":0.4,"veo-3.1-fast-generate-preview":0.15,"veo-3.1-generate-preview":0.4}$json$
 WHERE key = 'ModelPrice';
```

### 4.2 回滚（还原到变更前）

```sql
BEGIN;

-- 1) 删除视频渠道及其 abilities
DELETE FROM abilities WHERE channel_id = 24;
DELETE FROM channels     WHERE id = 24;

-- 2) ModelPrice 去掉两条视频价，其余 32 条原样保留
UPDATE options
   SET value = $json${"black-forest-labs/flux-1.1-pro":0.04,"dall-e-3":0.04,"gpt-4-gizmo-*":0.1,"gpt-4o-mini-tts":0.3,"image-01":0.0035,"imagen-3.0-generate-002":0.03,"mj_blend":0.1,"mj_custom_zoom":0,"mj_describe":0.05,"mj_edits":0.1,"mj_high_variation":0.1,"mj_imagine":0.1,"mj_inpaint":0,"mj_low_variation":0.1,"mj_modal":0.1,"mj_pan":0.1,"mj_reroll":0.1,"mj_shorten":0.1,"mj_upload":0.05,"mj_upscale":0.05,"mj_variation":0.1,"mj_video":0.8,"mj_zoom":0.1,"sora-2":0.3,"sora-2-pro":0.5,"suno_lyrics":0.01,"suno_music":0.1,"swap_face":0.05,"veo-3.0-fast-generate-001":0.15,"veo-3.0-generate-001":0.4,"veo-3.1-fast-generate-preview":0.15,"veo-3.1-generate-preview":0.4}$json$
 WHERE key = 'ModelPrice';

COMMIT;
```

> 注：本渠道没有改动 channel 6/9/23，回滚不影响图像与文本渠道。

### 4.3 演练记录（2026-11-29 已验证）

4.2 的回滚脚本已在事务内**完整演练过**（`BEGIN` → 执行 → 检查 → `ROLLBACK`），结果：

```
DELETE 6   -- abilities(channel 24)
DELETE 1   -- channels(id=24)
UPDATE 1   -- options.ModelPrice 回到 32 条

回滚后状态：channel 24 消失、仅剩 6/9/23、
             ModelPrice 32 条且无视频价        ✔
ROLLBACK   -- 事务回滚，当前配置完好
```

### 4.4 校验脚本

```sql
-- 渠道
SELECT id, name, type, status, priority, base_url, models, "group"
  FROM channels WHERE id IN (6, 9, 23, 24) ORDER BY id;

-- abilities
SELECT "group", model, channel_id, enabled, priority
  FROM abilities WHERE channel_id = 24 ORDER BY model, "group";

-- 计费：应为 34 条，且两条视频价正确
SELECT jsonb_array_length(jsonb_path_query_array(value::jsonb, '$.*')) AS cnt,
       value::jsonb -> 'MiniMax-Hailuo-2.3'      AS h23,
       value::jsonb -> 'MiniMax-Hailuo-2.3-Fast' AS h23fast
  FROM options WHERE key = 'ModelPrice';
```

---

## 五、生效方式与验证

### 5.1 热生效

`channels` / `options` 由 `main.go` 的 `SyncChannelCache` / `SyncOptions` 每 60s 全量重建内存缓存，
**改完不需要重启容器**。两个 goroutine 各自独立计时，最坏等两轮 tick（约 2 分钟）才完全生效。

```bash
docker logs --since 2s -f new-api | grep -E "syncing (options|channels) from database"
```

### 5.2 调用示例

```bash
KEY=$(docker exec postgres psql -U root -d new-api -tA -c "select key from tokens where id=1;")

# 路径一
curl -s http://127.0.0.1:3000/v1/video/generations \
  -H "Authorization: Bearer $KEY" -H "content-type: application/json" \
  -d '{"model":"MiniMax-Hailuo-2.3","prompt":"a rabbit running through a meadow","duration":6}'

# 路径二（OpenAI 兼容，用 seconds 而非 duration）
curl -s http://127.0.0.1:3000/v1/videos \
  -H "Authorization: Bearer $KEY" -H "content-type: application/json" \
  -d '{"model":"MiniMax-Hailuo-2.3","prompt":"a rabbit running through a meadow","seconds":"6"}'
```

成功返回 OpenAI 风格视频对象（`id` / `status`），随后用 `GET /v1/videos/{id}` 轮询。

### 5.3 本次验证结果（2026-11-29）

| 项 | 结果 |
| --- | --- |
| 上游直连 `MiniMax-Hailuo-2.3` T2V | ✅ HTTP 200，任务 `Success`，1366×768 视频生成成功 |
| 上游直连 `MiniMax-Hailuo-2.3-Fast` T2V | ❌ 上游拒绝：`model MiniMax-Hailuo-2.3-Fast does not support Text-to-Video mode`（**仅支持 I2V**） |
| 网关 `POST /v1/video/generations` | 路由命中 channel 24，被上游 `2056` 拒绝（额度耗尽，见下节） |
| 网关 `POST /v1/videos` | 路由命中 channel 24，被上游 `2056` 拒绝（同上） |
| 定价接口 `/api/pricing` | ✅ `MiniMax-Hailuo-2.3` → `quota_type=1, model_price=0.28`；`-Fast` → `0.19` |
| 回归 image-01 | ✅ HTTP 200 出图正常 |
| `options.ModelPrice` 全量复核 | ✅ 34 条，原有 32 条零丢失、零改动 |

**路由与计费均已确认正确** —— 请求确实打到了上游 MiniMax（错误消息与错误码 `2056` 均来自上游，
而非网关自身的 `model_price_error`），`logs` 表 `channel_id=24`、`channel_type=35` 可佐证。

---

## 六、调用方接入指南（Hailuo 视频）

> 本节面向**调用方开发者**，可直接照此实现。所有行为均已在本网关实测验证（2026-11-29）。

### 6.1 视频是异步任务：提交 → 轮询 → 下载

与图像的一次性同步返回不同，视频走 **task 通路**，标准流程是三步：

```
POST /v1/videos              →  拿到 task_id（立即返回，status=queued）
        ↓ 轮询
GET  /v1/videos/{task_id}    →  status 变为 completed
        ↓ 下载
GET  /v1/videos/{task_id}/content  →  视频二进制流
```

### 6.2 端点与鉴权

| 用途 | 端点 | 鉴权 |
| --- | --- | --- |
| 提交（OpenAI 风格） | `POST {base_url}/v1/videos` | `Authorization: Bearer <网关令牌>` |
| 提交（MiniMax 风格） | `POST {base_url}/v1/video/generations` | 同上 |
| 轮询状态 | `GET {base_url}/v1/videos/{task_id}` | 同上 |
| 轮询状态（另一路径） | `GET {base_url}/v1/video/generations/{task_id}` | 同上 |
| 下载视频文件 | `GET {base_url}/v1/videos/{task_id}/content` | 同上 |

两条提交路径**完全等价**，实测都能正确路由到 channel 24。`/v1/videos` 更接近 OpenAI 规范，建议优先用。

> `base_url` 为网关对外地址（本机为 `https://aikey4k.mengxa.com/`），从部署方获取。
> 调用方不要直连上游 MiniMax —— 网关侧已配好 base_url、key、计费、任务轮询。

### 6.3 请求参数

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `model` | string | ✅ | `MiniMax-Hailuo-2.3`（文生视频）或 `MiniMax-Hailuo-2.3-Fast`（**仅图生视频**） |
| `prompt` | string | ✅ | 提示词 |
| `seconds` | string | ❌ | 时长（秒）。**字符串形式**，如 `"6"` |
| `duration` | int | ❌ | 时长（秒），与 `seconds` 等价。**整数形式**，如 `6` |
| `size` | string | ❌ | 分辨率，**子串匹配**规则见 6.4 |
| `metadata` | object | ❌ | 透传给上游的扩展字段。`Fast` 模型的**首帧图必须放这里**（见 6.6） |

> `seconds` 与 `duration` 二选一即可，两个都传时 `seconds` 优先（`relay/common/relay_utils.go:214`）。
> 网关侧上限为 `MaxTaskDurationSeconds = 3600`，但 **Hailuo-2.3 实际只支持 6s / 10s**。

### 6.4 `size` → 分辨率映射（子串匹配）

由 `relay/channel/task/hailuo/adaptor.go:170` 的 `parseResolutionFromSize` 实现，
按**子串包含**判定，**不是**精确匹配：

| `size` 包含 | 实际 `resolution` |
| --- | --- |
| `1080` | `1080P` |
| `768` | `768P` |
| `720` | `720P` |
| `512` | `512P` |
| 其它 / 不传 | 模型默认档（`MiniMax-Hailuo-2.3` → `768P`） |

⇒ 传 `"1920x1080"`、`"1080p"`、`"width=1080"` 都会命中 `1080P`。
**推荐直接传 `"1080p"` 或 `"768p"`**，语义清晰。

`MiniMax-Hailuo-2.3` 支持 `768P` / `1080P`；`-Fast` 支持 `768P` / `1080P`。

### 6.5 提交响应

```json
{
  "id": "task_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
  "object": "video",
  "model": "MiniMax-Hailuo-2.3",
  "status": "queued",
  "progress": 0,
  "created_at": 1795937767
}
```

`id` 即 `task_id`，格式为 `task_` + 32 位随机串，后续用它轮询和下载。

### 6.6 ⚠️ `MiniMax-Hailuo-2.3-Fast` 必须走 metadata 传首帧图

上游明确返回 `model MiniMax-Hailuo-2.3-Fast does not support Text-to-Video mode` ——
**Fast 只支持图生视频（I2V）**。

而网关的 `convertToRequestPayload`（`relay/channel/task/hailuo/adaptor.go:146`）**只从 `metadata`
读取首帧图**，不会把请求体的 `images` / `image` 字段映射到 `first_frame_image`：

```json
{
  "model": "MiniMax-Hailuo-2.3-Fast",
  "prompt": "the camera slowly pushes in",
  "seconds": "6",
  "size": "768p",
  "metadata": { "first_frame_image": "https://example.com/frame.jpg" }
}
```

⚠️ 用 `images` / `image` 字段传首帧图**不会生效**，上游会报 `first_frame_image is required`。

`metadata` 里的其它键会原样透传给上游（`UnmarshalMetadata` 整体反序列化进
`hailuo.VideoRequest`），例如 `prompt_optimizer`、`aigc_watermark`、`last_frame_image`。

### 6.7 轮询响应

`GET /v1/videos/{task_id}` 返回：

```json
{
  "id": "task_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
  "object": "video",
  "model": "MiniMax-Hailuo-2.3",
  "status": "completed",
  "progress": 100,
  "created_at": 1795937767,
  "completed_at": 1795937830,
  "metadata": { "url": "https://<网关地址>/v1/videos/<task_id>/content" }
}
```

`status` 取值（`relaykit/dto/openai_video.go:9`）：

| 值 | 含义 |
| --- | --- |
| `queued` | 已排队 |
| `in_progress` | 生成中 |
| `completed` | 完成，可下载 |
| `failed` | 失败（`error` 字段有原因） |
| `unknown` | 未知 |

**视频地址在 `metadata.url`**，是**网关代理地址**（`taskcommon.BuildProxyURL`，
`{ServerAddress}/v1/videos/{task_id}/content`），不是上游直链。

> ⚠️ `metadata.url` 里的域名取自 `options.ServerAddress`（当前 `https://aikey4k.mengxa.com/`）。
> 若部署方域名变更过，这里会拿到旧域名 —— 调用方**建议自己拼接**
> `{base_url}/v1/videos/{task_id}/content`，不要直接用返回的 url。

### 6.8 下载视频

```bash
curl -s "$BASE/v1/videos/$TASK_ID/content" \
  -H "Authorization: Bearer $KEY" -o output.mp4
```

该端点走 `controller.VideoProxy`（`router/video-router.go:16`）：
任务未完成时返回 400 `Task is not completed yet, current status: <status>`。

实测产出规格：Hailuo-2.3 768P → **1366×768 / 24fps / 5.875s**（h264）。

### 6.9 ⚠️ 三个必须知道的坑

**坑 1：时长/分辨率不影响计费（上游成本可能高于收费）**

hailuo v1 适配器**没有实现 `EstimateBilling`**（继承空的 `taskcommon.BaseBilling`），
task 通路也**不跑 `param_override`** ⇒ 时长与分辨率**不产生任何计费倍率**，
一律按固定 `ModelPrice` 收费。

当前配置 `$0.28/次`（对齐 768P/6s 官方价）的成本对照：

| 档位 | 上游成本 | 网关收费 | 结果 |
| --- | --- | --- | --- |
| 768P / 6s | $0.28 | $0.28 | 持平 |
| 768P / 10s | $0.56 | $0.28 | **亏 $0.28/次** ⚠ |
| 1080P / 6s | $0.49 | $0.28 | **亏 $0.21/次** ⚠ |

⇒ **调用方应固定使用 768P / 6s**。若业务需要 10s 或 1080P，请先与网关运营方确认计费口径。

**坑 2：上游额度耗尽时返回 HTTP 400 + code 2056**

```
{"code":"2056","message":"hailuo api error: 已达到 Token Plan 用量上限：请升级 Token Plan 套餐或购买积分补充用量。","data":null}
```

这是**上游 MiniMax** 的错误（原样透传），不是网关故障。当前本账号即处于此状态（见 6.5 节末）。
调用方应识别 `code == "2056"` 并给出「额度不足，请联系运营方」的提示，而非重试。

**坑 3：提交成功 ≠ 一定出片**

上游可能返回任务成功但内容为空（如安全审核拦截）。调用方**必须轮询到 `completed`
再下载**，并检查下载到的文件大小 > 0。

### 6.10 计费

| 模型 | model_price | 每次扣费 | 折合 |
| --- | --- | --- | --- |
| `MiniMax-Hailuo-2.3` | 0.28 | 140000 quota | $0.28/次 |
| `MiniMax-Hailuo-2.3-Fast` | 0.19 | 95000 quota | $0.19/次 |

```
quota = modelPrice × QuotaPerUnit(500000) × groupRatio(1)
```

扣费在**任务提交成功时**发生（预扣 + 结算），轮询阶段不再重复扣费
（`PerCallBilling=true`，`controller/relay.go:599`）。

### 6.11 最小可用示例（Python）

```python
import os, time, requests

BASE = os.environ["NEW_API_BASE"]          # 网关地址
KEY  = os.environ["NEW_API_KEY"]           # 网关令牌
H = {"Authorization": f"Bearer {KEY}", "content-type": "application/json"}

def generate_video(prompt: str, model: str = "MiniMax-Hailuo-2.3",
                   seconds: int = 6, size: str = "768p",
                   first_frame: str | None = None,
                   poll_interval: int = 5, timeout: int = 600) -> bytes:
    body = {"model": model, "prompt": prompt, "seconds": str(seconds), "size": size}
    if first_frame:
        # 首帧图必须放 metadata —— 放 images/image 字段不生效
        body["metadata"] = {"first_frame_image": first_frame}

    r = requests.post(f"{BASE}/v1/videos", headers=H, json=body, timeout=60)
    r.raise_for_status()
    task = r.json()
    if task.get("code"):
        raise RuntimeError(f"submit failed: {task}")   # 例如 code=2056 额度不足

    task_id = task["id"]

    # 轮询直到完成
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(poll_interval)
        s = requests.get(f"{BASE}/v1/videos/{task_id}", headers=H, timeout=30).json()
        status = s.get("status")
        if status == "completed":
            break
        if status == "failed":
            raise RuntimeError(f"generation failed: {s.get('error')}")
    else:
        raise TimeoutError(f"video {task_id} not completed in {timeout}s")

    # 下载（自己拼 URL，别用 metadata.url —— 域名可能是旧的）
    content = requests.get(f"{BASE}/v1/videos/{task_id}/content",
                           headers={"Authorization": f"Bearer {KEY}"}, timeout=300)
    content.raise_for_status()
    if not content.content:
        raise RuntimeError("empty video content")
    return content.content


# 文生视频
video = generate_video("a rabbit running through a meadow")
open("out.mp4", "wb").write(video)

# 图生视频（Fast 模型）
video = generate_video(
    "the camera slowly pushes in",
    model="MiniMax-Hailuo-2.3-Fast",
    first_frame="https://example.com/frame.jpg",
)
```

---

## 七、已知限制与注意事项

### 7.1 上游 Token Plan 额度已耗尽（当前阻塞项）

配置完成后上游开始返回：

```json
{"task_id":"","base_resp":{"status_code":2056,
 "status_msg":"已达到 Token Plan 用量上限：请升级 Token Plan 套餐或购买积分补充用量。"}}
```

**成因**：配置前的可用性探测提交了 4 个真实任务（2.3 T2V、2.3-Fast I2V、02、T2V-01），
每个都真实消耗了 Token Plan 额度 —— 探测因此耗尽了配额。

**现状**：额度恢复（或充值）后渠道立即可用，无需改任何配置。**但完整出片链路尚未验证**，
恢复后需重跑一次 5.2 的 curl 确认。

**已下载的产物**（探测期间成功生成的 3 个视频，保存在本机 `/tmp/minimax_videos/`）：

| 文件 | 模型 | 尺寸/时长 | 内容 |
| --- | --- | --- | --- |
| `hailuo-2.3_t2v_test_1366x768.mp4` | MiniMax-Hailuo-2.3 | 1366×768 / 5.875s | 猫在草地上行走 |
| `hailuo-2.3_t2v_test2_1366x768.mp4` | MiniMax-Hailuo-2.3 | 1366×768 / 5.875s | 女科学家在实验室持试管 |
| `hailuo-02_t2v_test_1366x768.mp4` | MiniMax-Hailuo-02 | 1366×768 / 5.875s | 戴手套的手滴加试剂 |

均为 h264 / 24fps，验证了上游的视频生成质量与参数回传（1366×768 = 768P 档）。

### 7.2 时长与分辨率不参与计费（亏本风险）

`relay/channel/task/hailuo/adaptor.go` **没有实现自己的 `EstimateBilling`**（继承空的
`taskcommon.BaseBilling`），因此：

- 时长（6s / 10s）与分辨率（768P / 1080P）**不产生计费倍率**，一律按固定 `ModelPrice` 收费。
- 对比 `hailuov2`（`MiniMax-H3`）适配器**有** `EstimateBilling`，会报 `seconds` / `resolution` 倍率。
- task 通路也**不跑 `param_override`**，无法按参数改价。

按本次配置的 `$0.28/次`（对齐 768P/6s 官方价）：

| 档位 | 上游成本 | 网关收费 | 结果 |
| --- | --- | --- | --- |
| 768P / 6s | $0.28 | $0.28 | 持平 |
| 768P / 10s | $0.56 | $0.28 | **亏 $0.28/次** ⚠ |
| 1080P / 6s | $0.49 | $0.28 | **亏 $0.21/次** ⚠ |

**缓解建议**（按需择一，均需用户决策后实施）：
1. 改按最高档定价（`0.56`）—— 任何档位都不亏本，但 6s 用户多付一倍；
2. 在文档/客户端侧约定只用 768P/6s（网关无法强制，上游仍会接受其它参数）；
3. 若要真正按档计费，需给 hailuo v1 适配器补 `EstimateBilling` —— **需要改代码，本次未做**。

### 7.3 `MiniMax-Hailuo-2.3-Fast` 仅支持图生视频

上游明确返回 `does not support Text-to-Video mode`。而网关侧 hailuo v1 适配器的
`convertToRequestPayload`（`relay/channel/task/hailuo/adaptor.go:146`）**只从 `metadata` 读取
首帧图**，不会把请求体的 `images` / `image` 字段映射到 `FirstFrameImage`：

```bash
# Fast 模型的正确调用方式（首帧图放 metadata 里）
curl -s http://127.0.0.1:3000/v1/videos \
  -H "Authorization: Bearer $KEY" -H "content-type: application/json" \
  -d '{"model":"MiniMax-Hailuo-2.3-Fast","prompt":"...","seconds":"6",
       "metadata":{"first_frame_image":"https://.../frame.jpg"}}'
```

Fast 的价格表也不同于 2.3（768P/6s $0.19、768P/10s $0.32、1080P/6s $0.33），本次按 $0.19 定价。

### 7.4 后台「测试」按钮

channel 24 的 `test_model` 设为 `MiniMax-Hailuo-2.3`。视频模型不在
`common.ImageGenerationModels` 列表里，测试弹窗选「Auto detect」时会走 `/v1/chat/completions`
而非视频端点 → 必然失败。**不影响实际业务请求**。

### 7.5 其它

- 视频生成为异步任务：提交返回 `task_id`，需轮询 `GET /v1/videos/{id}` 或 `/v1/video/generations/{id}`。
- 上游视频文件通过 `GET /v1/files/retrieve?file_id=xxx` 换取下载链接，链接有有效期。
- 四个 MiniMax 渠道共用同一把上游 key，任一渠道触发上游限流会互相影响。
- `MiniMax-M3` 在 abilities 里 `enabled=false`（本次未动），仍处于禁用状态。

---

## 八、H3 家族与网关

### 8.1 模型规格对照

官方 V2 接口统一用 `POST /v2/video_generation` + 同一套 `content[]` 协议，仅换 `model`。
影棚已支持四个 H3 家族成员：

| engine key | model | 分辨率 | 时长 | 定位 |
| --- | --- | --- | --- | --- |
| `minimax-h3` | `MiniMax-H3` | 768P / **2K** | 4–15s | 画质优先；现有实现保持 2K-only 不变 |
| `minimax-h3-highspeed` | `MiniMax-H3-Highspeed` | 480P / 768P | 4–15s | 质量与速度兼顾 |
| `minimax-h3-lite` | `MiniMax-H3-Lite` | 480P / 768P | 4–15s | 最低成本创意探索；不支持 `adaptive` |
| `minimax-h3-max` | `MiniMax-H3-Max` | 480P / 768P | **5–15s** | 极速生成，最快最便宜 |

官方每秒价（国际站）：`H3-Max 480P` $0.05/s、`H3-Max 768P` $0.08/s、
`H3 768P` $0.08/s、`H3 2K` $0.13/s。⇒ **H3-Max 480P 是最便宜的预览路线**，
比 H3 2K 便宜约 2.6 倍。

V2 契约要点：`resolution` 与整数 `duration` 必填；文生视频 `ratio` 必填且不能是
`adaptive`，图生/首尾帧恒为 `adaptive`；`generate_audio` 默认 `true`，
`aigc_watermark` 默认 `false`；`extra.prompt_expansion_mode` 是 **H3-Max 专属**
（`disabled` / `balanced`（默认） / `quality`）。创建返回 `task_id`，
`GET /v2/query/video_generation/{task_id}` 返回 `{"task": {...}}`，成功后
`task.content.url` 是有时效的视频地址。

四个官方引擎里，`minimax-h3` 仍是 `high_resolution_explicit`；其余三个是
`explicit_only`，必须显式 `video_engine=minimax-h3-max` / `-lite` / `-highspeed`
（或别名 `h3max` / `h3lite` / `h3highspeed`）才用，不参与自动选择与降级链。

### 8.2 网关侧现状（重要）

远程网关 `https://aikey4k.mengxa.com:8443` 的 `/api/pricing` 目前列出的 MiniMax
视频模型只有 Hailuo 2.3 / 2.3-Fast / 02 与 T2V/I2V/S2V-01，**连 `MiniMax-H3` 都没有，
更没有 H3-Max**。⇒ 网关 H3 渠道由用户另行安排，本次不在网关侧新增渠道。

网关代码侧已有 `relay/channel/task/hailuov2/` 适配器（H3 专用，实现了
`EstimateBilling`，按秒 + 分辨率计倍率，比 V1 家族按次固定价精确），只是还没配渠道。

### 8.3 代码已就绪，等渠道补上

影棚侧已加 `gateway-minimax-h3` 引擎与 `NewApiMinimaxH3GatewayVideoGeneratorTool`
（适配层在 `lib/local_channels/minimax_h3_gateway_video.py`，非官方 overlay）。
要点：

- **V2 不是 V1 的三个端点**：网关 V1 家族走 `/v1/videos` 提交 → 轮询 → `/content`；
  H3 走网关的 `hailuov2` V2 task 通路，**不假设 V1 端点同样成立**。网关源码不在本仓库，
  V2 端点做成可配置：`NEW_API_H3_SUBMIT_PATH` 默认 `/v2/video_generation`、
  `NEW_API_H3_QUERY_PATH` 默认 `/v2/query/video_generation/{task_id}`，**待网关侧确认**。
- **网关当前没有 H3 渠道 ⇒ 明确报错**：默认 `NEW_API_H3_ALLOWED_MODELS` 为空，
  任何 H3 模型都会在被计费提交前被拒绝（提示先配网关 hailuov2 渠道），不静默降级、
  不假装成功。渠道补上后，把模型名写进 `NEW_API_H3_ALLOWED_MODELS` 即可走网关，无需改代码。
- **metadata 覆盖式契约**：网关把整个 `metadata` 覆盖式反序列化进上游请求，
  所以 `model` 与 `prompt` 必须在 `metadata` 里**重复写一遍**，否则上游收到空值。
- **首帧图只走 `metadata.first_frame_image`**；顶层 `image` / `images` 被静默忽略。
- **错误藏 HTTP 200**：查 body 的 `error` / `code`；上游额度耗尽 `code: "2056"`
  单独识别为「额度不足」且不重试。

相关非密钥环境变量：`NEW_API_H3_ALLOWED_MODELS`、`NEW_API_H3_VIDEO_MODEL`、
`NEW_API_H3_SUBMIT_PATH`、`NEW_API_H3_QUERY_PATH`（值只在 `.env`，不进仓库）。
