# MiniMax image-01 渠道配置与还原指南

> 配置日期：2026-11-29
> 环境：new-api 网关（PostgreSQL 主库 `new-api`，容器 `new-api`）
> 变更类型：**纯配置（DB 数据），未修改任何代码**
> 关联文档：[`minimax-video-setup.md`](./minimax-video-setup.md)（同批次的 Hailuo 视频渠道配置）

---

## 一、背景与问题

MiniMax 账号同时提供文本模型（`MiniMax-M2.7` / `M3` / `M3.1-Flash-Preview`）和图像模型 `image-01`。
原先两者共用 channel **#6**，该渠道 `type=14`（Anthropic 协议）、`base_url=https://api.minimaxi.com/anthropic`。

问题：`type=14` 会路由到 `relay/channel/claude` adaptor，而 `claude.Adaptor.ConvertImageRequest`
返回 `not implemented`（`relay/channel/claude/adaptor.go:37`），导致 `image-01` 完全不可用：

| 请求 | 变更前结果 |
| --- | --- |
| `POST /v1/images/generations` | HTTP 500 `not implemented` |
| `POST /v1/chat/completions` | HTTP 400 `unknown model 'image-01' (2013)` |

上游资源本身是好的 —— 直连 `POST https://api.minimaxi.com/v1/image_generation` + `model=image-01` 一直返回 HTTP 200。

**关键点**：`relay/channel/minimax/` 里 `ConvertImageRequest` / `GetRequestURL`（`/v1/image_generation`）/
`miniMaxImageHandler` 全都已实现，只要渠道 `type=35`（MiniMax）就能直接用，**无需改代码**。

---

## 二、最终配置状态

### 2.1 渠道列表

| id | 名称 | type | base_url | priority | group | models |
| --- | --- | --- | --- | --- | --- | --- |
| 6 | MiniMax | 14 (Anthropic) | `https://api.minimaxi.com/anthropic` | 10 | default,vip,svip | MiniMax-M2.7, MiniMax-M3, MiniMax-M2.7-highspeed, MiniMax-M2.5, MiniMax-M2.5-highspeed, MiniMax-M3.1-Flash-Preview |
| 9 | MiniMax-TTS | 35 (MiniMax) | `https://api.minimaxi.com` | 0 | default,vip,svip | speech-02-hd, speech-02-turbo, speech-2.5-hd-preview, speech-2.5-turbo-preview |
| **23** | **MiniMax-Image** | **35 (MiniMax)** | **`https://api.minimaxi.com`** | **10** | **default,vip,svip** | **image-01** |

三个渠道共用同一把上游 key（同一个 MiniMax 账号）。

### 2.2 abilities（路由表）

`image-01` 现在**只**挂在 channel 23 上：

```
 group  |  model   | channel_id | enabled | priority | weight
--------+----------+------------+---------+----------+--------
 default | image-01 |         23 | t       |       10 |      0
 svip    | image-01 |         23 | t       |       10 |      0
 vip     | image-01 |         23 | t       |       10 |      0
```

### 2.3 计费：`options.ModelPrice`

`image-01` 按官方价 **$0.0035/张** 走「按次计费」分支（`usePrice=true`）。

```
quota = modelPrice × QuotaPerUnit(500000) × groupRatio(1) × n
      = 0.0035 × 500000 × 1 × n
      = 1750 quota/张
```

`options.ModelPrice` 当前共 **32 条**（原内置默认 31 条 + 新增 `image-01`）。

> ⚠️ **该 option 是整体替换整个 map**（`setting/ratio_setting/model_ratio.go:355`
> `UpdateModelPriceByJSONString` → `types.LoadFromJsonStringWithCallback` 会执行 `m.data = make(map[K]V)`）。
> 写入时**必须把原有全部条目一起带上**，否则会静默清空其它模型的按次计费价。

---

## 三、变更清单（做了什么）

| # | 操作 | 手段 | 影响面 |
| --- | --- | --- | --- |
| 1 | 新建 channel #23 `MiniMax-Image`（type=35，仅 image-01） | 管理 API `POST /api/channel/` | 新增渠道；API 自动同步 `abilities` |
| 2 | 从 channel #6 的 `models` 移除 `image-01` | 管理 API `PUT /api/channel/` | channel 6 少一个模型；API 自动重写 `abilities` |
| 3 | `options.ModelPrice` 增加 `"image-01": 0.0035`（连同原有 31 条一起写回） | 管理 API `PUT /api/option/` | 60s 内热加载，无需重启 |

**为什么走管理 API 而不是直改 DB**：直改 `channels.models` 不会触发 `Channel.UpdateAbilities`
（`model/ability.go:243`），路由层看不到新模型。管理 API 的 `Insert()`/`Update()` 会自动调用它。

### 备份表

变更前已备份（仍在库里，可随时取用）：

```sql
select * from _bak_ch_image01_20261129;   -- channels id in (6,9) 的原始行
select * from _bak_opt_image01_20261129;  -- options key in ('ModelRatio','ModelPrice','CompletionRatio')
```

---

## 四、SQL 脚本

### 4.1 应用配置（当前状态）

```sql
-- ============================================================
-- 1) 新建 image-01 独立渠道（type=35 MiniMax）
--    key 复用现有 MiniMax 渠道的 key，这里用占位符 <MINIMAX_KEY>
-- ============================================================
INSERT INTO channels (
  id, type, key, name, status, weight, created_time,
  base_url, models, "group", priority, auto_ban,
  test_model, other, model_mapping, param_override, setting
) VALUES (
  23, 35, '<MINIMAX_KEY>', 'MiniMax-Image', 1, 0, extract(epoch from now())::bigint,
  'https://api.minimaxi.com', 'image-01', 'default,vip,svip', 10, 1,
  'image-01', '', '', '',
  '{"force_format":false,"thinking_to_content":false,"proxy":"","pass_through_body_enabled":false,"system_prompt":"","system_prompt_override":false}'
);

-- ============================================================
-- 2) 同步 abilities（直改 DB 时必须手动做！）
--    参照 channel 6 已有行的 priority / weight
-- ============================================================
INSERT INTO abilities ("group", model, channel_id, enabled, priority, weight)
SELECT g, 'image-01', 23, true, 10, 0
FROM unnest(string_to_array('default,vip,svip', ',')) AS g
ON CONFLICT DO NOTHING;

-- ============================================================
-- 3) 从 channel 6 摘除 image-01，并清掉它的 abilities
-- ============================================================
UPDATE channels
   SET models = 'MiniMax-M2.7,MiniMax-M3,MiniMax-M2.7-highspeed,MiniMax-M2.5,MiniMax-M2.5-highspeed,MiniMax-M3.1-Flash-Preview'
 WHERE id = 6;

DELETE FROM abilities WHERE channel_id = 6 AND model = 'image-01';

-- ============================================================
-- 4) 写入计费价
--    ⚠️ ModelPrice 是整体替换 map，必须带全 32 条
-- ============================================================
UPDATE options
   SET value = $json${"black-forest-labs/flux-1.1-pro":0.04,"dall-e-3":0.04,"gpt-4-gizmo-*":0.1,"gpt-4o-mini-tts":0.3,"image-01":0.0035,"imagen-3.0-generate-002":0.03,"mj_blend":0.1,"mj_custom_zoom":0,"mj_describe":0.05,"mj_edits":0.1,"mj_high_variation":0.1,"mj_imagine":0.1,"mj_inpaint":0,"mj_low_variation":0.1,"mj_modal":0.1,"mj_pan":0.1,"mj_reroll":0.1,"mj_shorten":0.1,"mj_upload":0.05,"mj_upscale":0.05,"mj_variation":0.1,"mj_video":0.8,"mj_zoom":0.1,"sora-2":0.3,"sora-2-pro":0.5,"suno_lyrics":0.01,"suno_music":0.1,"swap_face":0.05,"veo-3.0-fast-generate-001":0.15,"veo-3.0-generate-001":0.4,"veo-3.1-fast-generate-preview":0.15,"veo-3.1-generate-preview":0.4}$json$
 WHERE key = 'ModelPrice';
```

### 4.2 回滚（还原到变更前）

```sql
BEGIN;

-- 1) 删除 image-01 渠道及其 abilities
DELETE FROM abilities WHERE channel_id = 23;
DELETE FROM channels     WHERE id = 23;

-- 2) channel 6 恢复 image-01
UPDATE channels
   SET models = 'MiniMax-M2.7,MiniMax-M3,MiniMax-M2.7-highspeed,MiniMax-M2.5,MiniMax-M2.5-highspeed,image-01,MiniMax-M3.1-Flash-Preview'
 WHERE id = 6;

INSERT INTO abilities ("group", model, channel_id, enabled, priority, weight)
SELECT g, 'image-01', 6, true, 10, 0
FROM unnest(string_to_array('default,vip,svip', ',')) AS g
ON CONFLICT DO NOTHING;

-- 3) 恢复 ModelPrice（去掉 image-01，其余 31 条原样保留）
UPDATE options
   SET value = $json${"black-forest-labs/flux-1.1-pro":0.04,"dall-e-3":0.04,"gpt-4-gizmo-*":0.1,"gpt-4o-mini-tts":0.3,"imagen-3.0-generate-002":0.03,"mj_blend":0.1,"mj_custom_zoom":0,"mj_describe":0.05,"mj_edits":0.1,"mj_high_variation":0.1,"mj_imagine":0.1,"mj_inpaint":0,"mj_low_variation":0.1,"mj_modal":0.1,"mj_pan":0.1,"mj_reroll":0.1,"mj_shorten":0.1,"mj_upload":0.05,"mj_upscale":0.05,"mj_variation":0.1,"mj_video":0.8,"mj_zoom":0.1,"sora-2":0.3,"sora-2-pro":0.5,"suno_lyrics":0.01,"suno_music":0.1,"swap_face":0.05,"veo-3.0-fast-generate-001":0.15,"veo-3.0-generate-001":0.4,"veo-3.1-fast-generate-preview":0.15,"veo-3.1-generate-preview":0.4}$json$
 WHERE key = 'ModelPrice';

-- 4) 若要彻底清掉 ModelPrice 这行，回到「纯内置默认」状态：
--    （选项 A，保留默认 31 条）先执行上面的 UPDATE
--    （选项 B，删除该行让它回落到代码内置默认值）
-- DELETE FROM options WHERE key = 'ModelPrice';

COMMIT;
```

### 4.3 演练记录（2026-11-29 已验证）

4.2 的回滚脚本已在事务内**完整演练过**（`BEGIN` → 执行 → 检查 → `ROLLBACK`），结果：

```
DELETE 3   -- abilities(channel 23)
DELETE 1   -- channels(id=23)
UPDATE 1   -- channels(id=6) 挂回 image-01
INSERT 0 3 -- abilities(channel 6)
UPDATE 1   -- options.ModelPrice 回到 31 条

回滚后状态：channel 6 带回 image-01、无 channel 23、
             abilities 只剩 channel 6、ModelPrice 31 条且无 image-01  ✔
ROLLBACK    -- 事务回滚，当前配置完好
```

4.3 的校验脚本同样已实测通过（返回 `cnt=32`、`image01=0.0035`）。

### 4.4 校验脚本

```sql
-- 渠道
SELECT id, name, type, status, priority, base_url, models, model_mapping, "group"
  FROM channels WHERE id IN (6, 9, 23) ORDER BY id;

-- abilities：image-01 应只出现在 channel 23
SELECT "group", model, channel_id, enabled, priority, weight
  FROM abilities WHERE model = 'image-01' ORDER BY channel_id, "group";

-- 计费：应有 32 条且 image-01 = 0.0035
SELECT jsonb_array_length(jsonb_path_query_array(value::jsonb, '$.*')) AS cnt,
       value::jsonb -> 'image-01' AS image01
  FROM options WHERE key = 'ModelPrice';
```

---

## 五、生效方式与验证

### 5.1 热生效

`channels` / `options` 表由 `main.go` 的两个独立 goroutine（`SyncChannelCache` / `SyncOptions`）每 60s
全量重建内存缓存，**改完不需要重启容器**。两个 goroutine 各自独立计时，最坏要等两轮 tick（约 2 分钟）才完全生效。

观察同步日志：

```bash
docker logs --since 2s -f new-api | grep -E "syncing (options|channels) from database"
```

### 5.2 端到端验证

```bash
KEY=$(docker exec postgres psql -U root -d new-api -tA -c "select key from tokens where id=1;")

curl -s -m 120 http://127.0.0.1:3000/v1/images/generations \
  -H "Authorization: Bearer $KEY" -H "content-type: application/json" \
  -d '{"model":"image-01","prompt":"a friendly red panda on a mossy log","n":1,"size":"1024x1024"}'
```

期望：`HTTP 200`，返回 `{"data":[{"url":"https://hailuo-image-algeng-data..."}],"metadata":{"success_count":"1"}}`。

计费核对：

```sql
SELECT to_timestamp(created_at) AS time, model_name, channel_id, quota, left(other,300) AS other
  FROM logs WHERE model_name = 'image-01' ORDER BY id DESC LIMIT 5;
```

期望：`channel_id=23`、`quota=1750`（n=1）、`other` 里含 `"model_price":0.0035`、`"request_conversion":["openai_image"]`。

### 5.3 本次验证结果（2026-11-29）

| 项 | 结果 |
| --- | --- |
| `POST /v1/images/generations`（n=1） | HTTP 200，返回 1 个图片 URL，quota **1750** |
| `POST /v1/images/generations`（n=2） | HTTP 200，返回 2 个图片 URL，quota **3500**（倍率正确叠加） |
| `size=1792x1024` → `aspect_ratio=16:9` | HTTP 200（`relay/channel/minimax/image.go:75` 的 size→比例映射生效） |
| 显式传 `aspect_ratio=9:16` | HTTP 200（`ImageRequest.Extra` 透传生效） |
| 回归：channel 6 文本模型 `MiniMax-M3.1-Flash-Preview` | HTTP 200 ✓ |
| 回归：channel 6 文本模型 `MiniMax-M2.7-highspeed` | HTTP 200 ✓ |

---

## 六、调用方接入指南（image-01）

> 本节面向**调用方开发者**，可直接照此实现。所有行为均已在本网关实测验证（2026-11-29）。

### 6.1 端点与鉴权

| 项 | 值 |
| --- | --- |
| 端点 | `POST {base_url}/v1/images/generations` |
| 鉴权 | `Authorization: Bearer <网关令牌>` |
| Content-Type | `application/json` |
| 模型名 | `image-01` |

`base_url` 为网关对外地址（本机为 `https://aikey4k.mengxa.com/`），调用方应从部署方获取，
不要硬编码上游 MiniMax 地址 —— 网关侧已配好 base_url、key、计费。

### 6.2 请求参数

网关接受 OpenAI `images/generations` 的标准字段，并额外支持 MiniMax 专有参数。

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `model` | string | ✅ | 固定 `image-01` |
| `prompt` | string | ✅ | 提示词 |
| `n` | int | ❌ | 生成张数，默认 1。**上游限制 1–9**（见 6.5） |
| `size` | string | ❌ | OpenAI 风格尺寸，会被换算成 `aspect_ratio`。见 6.3 |
| `aspect_ratio` | string | ❌ | **MiniMax 原生字段**，直接指定宽高比，如 `16:9`。优先级高于 `size` |
| `response_format` | string | ❌ | `url`（默认）或 `b64_json`。见 6.4 |
| `watermark` | bool | ❌ | 是否加 AI 水印，映射到上游 `aigc_watermark` |
| `prompt_optimizer` | bool | ❌ | 上游提示词优化开关，映射到 `prompt_optimizer` |
| `quality` | string | ❌ | 网关会记录到日志，但**不影响** MiniMax 上游行为 |

### 6.3 尺寸 → 宽高比映射

`size` 走 OpenAI 尺寸表，由 `relay/channel/minimax/image.go:75` 的 `aspectRatioFromImageRequest` 换算：

| 传入 `size` | 实际 `aspect_ratio` |
| --- | --- |
| `1024x1024` | `1:1` |
| `1792x1024` | `16:9` |
| `1024x1792` | `9:16` |
| `1536x1024` / `1248x832` | `3:2` |
| `1024x1536` / `832x1248` | `2:3` |
| `1152x864` | `4:3` |
| `864x1152` | `3:4` |
| `1344x576` | `21:9` |
| 其它 `WxH` | 按 gcd 约分（如 `1920x1080` → `16:9`），约分结果不在白名单则回退默认 |

**推荐直接传 `aspect_ratio`**，语义更明确、不依赖换算表。

### 6.4 响应结构

`response_format=url`（默认）：

```json
{
  "data": [
    {
      "url": "https://hailuo-image-algeng-data.oss-cn-wulanchabu.aliyuncs.com/...?Expires=...&Signature=...",
      "b64_json": "",
      "revised_prompt": ""
    }
  ],
  "created": 1795937767,
  "metadata": { "failed_count": "0", "success_count": "1" }
}
```

`response_format=b64_json`：

```json
{
  "data": [
    { "url": "", "b64_json": "<base64 PNG/JPEG>", "revised_prompt": "" }
  ],
  "created": 1795937767,
  "metadata": { "failed_count": "0", "success_count": "1" }
}
```

> `metadata` 里的 `success_count` / `failed_count` 来自**上游**，是判断实际出图张数的依据
> （见 6.5 —— 它可能小于请求的 `n`）。

**图片 URL 24 小时后过期**，调用方若需长期保存，应立即下载或改用 `b64_json`。

### 6.5 ⚠️ 三个必须知道的坑

**坑 1：`n` 超过 9 不会被网关拦截，但上游会拒绝**

网关侧上限是 `dto.MaxImageN = 128`，但 MiniMax 上游只接受 **1–9**。
传 `n=99` 时网关放行，上游返回 2013，但**网关仍返回 HTTP 200**（错误被包在响应体里）：

```json
{"error":{"message":"invalid params, n must be between 1 and 9","type":"minimax_image_error","param":"","code":"2013"}}
```

> ⚠️ 注意 HTTP 状态码是 **200**，不是 4xx。调用方**必须检查响应体里有没有 `error` 字段**，
> 不能只看 HTTP 状态码。

**坑 2：计费按请求的 `n`，不是实际出图张数**

实测 `n=3` 时上游只成功出 2 张（`success_count:2, failed_count:1`），
但网关仍按 3 张计费（quota 5250 = 1750×3）。**失败的那张照样扣钱**。

⇒ 调用方应**按需设置 `n`**，不要盲目多要；并以 `metadata.success_count` 为准判断实际产出。

**坑 3：图片 URL 会过期**

`url` 是带签名的临时链接（`Expires` 参数，24 小时后失效）。

### 6.6 计费

| 项 | 值 |
| --- | --- |
| 计费方式 | 按次（`options.ModelPrice`，`quota_type=1`） |
| 单价 | $0.0035/张（`model_price=0.0035`） |
| 每次扣费 | `1750 quota × n × groupRatio`（默认 groupRatio=1） |

调用方可在响应头或网关后台用量日志中核对扣费。

### 6.7 最小可用示例

```bash
KEY=<网关令牌>

# 最简：1 张，1:1，返回 URL
curl -s "$BASE/v1/images/generations" \
  -H "Authorization: Bearer $KEY" -H "content-type: application/json" \
  -d '{"model":"image-01","prompt":"a friendly red panda on a mossy log","n":1,"size":"1024x1024"}'

# 批量 + 指定宽高比 + 直接取 base64
curl -s "$BASE/v1/images/generations" \
  -H "Authorization: Bearer $KEY" -H "content-type: application/json" \
  -d '{"model":"image-01","prompt":"three poster variants","n":3,"aspect_ratio":"16:9","response_format":"b64_json"}'
```

Python（调用方参考）：

```python
import os, requests

BASE = os.environ["NEW_API_BASE"]          # 网关地址
KEY  = os.environ["NEW_API_KEY"]           # 网关令牌

def generate_image(prompt: str, n: int = 1, aspect_ratio: str = "1:1",
                   response_format: str = "url") -> list[str]:
    resp = requests.post(
        f"{BASE}/v1/images/generations",
        headers={"Authorization": f"Bearer {KEY}", "content-type": "application/json"},
        json={
            "model": "image-01",
            "prompt": prompt,
            "n": n,                      # 上游限制 1–9
            "aspect_ratio": aspect_ratio,
            "response_format": response_format,
        },
        timeout=180,
    )
    body = resp.json()

    # 必须先判 error：上游错误也会返回 HTTP 200
    if "error" in body:
        raise RuntimeError(f"image generation failed: {body['error']}")

    meta = body.get("metadata") or {}
    if meta.get("failed_count", "0") != "0":
        # 有部分张数失败 —— 按 n 计费但没出够图
        print(f"warning: {meta['success_count']}/{n} succeeded")

    return [item.get("url") or item.get("b64_json") for item in body["data"]]
```

---

## 七、已知限制与注意事项

### 7.1 后台「测试」按钮对 image-01 会误报失败

`common.ImageGenerationModels` 列表（`common/model.go:12`）只含
`dall-e-3` / `dall-e-2` / `gpt-image-1` / `prefix:imagen-` / `flux-` / `flux.1-`，
**不含 `image-01`**。后果：

- 渠道测试弹窗选「Auto detect」时，`image-01` 会走 `/v1/chat/completions` 而非
  `/v1/images/generations` → 必然失败（上游 `unknown model 'image-01'`）。
- **不影响实际业务请求** —— 客户端直接 POST `/v1/images/generations` 时路由是正确的。

**规避办法（纯配置）**：在渠道测试弹窗手动选「Image Generation (/v1/images/generations)」端点；
或把 channel 23 的 `test_model` 改成一个文本模型名。

彻底修复需要改代码（把 `image-01` 加进 `common.ImageGenerationModels`），本次未做。

### 7.2 自动测试不会误封渠道

- `common.AutomaticDisableChannelEnabled` 默认 `false`（`common/constants.go:128`）。
- 容器未设置 `CHANNEL_TEST_FREQUENCY` / `CHANNEL_TEST_ENABLED` → `AutoTestChannelEnabled` 为 false，
  定时渠道测试未开启。
- channel 23 的 `auto_ban=1`，但只要自动测试没开就不会触发封禁。

### 7.3 其它

- MiniMax 图片 URL **24 小时后过期**，返回给客户端的是临时签名链接。
- `image-01` 上游按张计费（1–9 张/请求），与网关 `n` 倍率一一对应。
- `MiniMax-M3` 在 abilities 里 `enabled=false`（本次未动），仍处于禁用状态。
- channel 6 / 9 / 23 共用同一把上游 key，任一渠道触发上游限流会互相影响。
