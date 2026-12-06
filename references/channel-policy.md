# Public Channel Policy

The public repository uses an explicit allowlist. Public media-generation
integrations are limited to:

- official Volcengine Ark for image and video generation;
- official Agnes API for optional free-tier text-to-image and short text-to-video;
- official MiniMax for image-01 generation, H3-family video (H3, H3-Max, H3-Lite, H3-Highspeed) and TTS;
- official Doubao for TTS;
- RunningHub workflow adapters as public, inspectable examples.

Local ffmpeg/Pillow processing, user-provided media, and capsule-packaged assets
are not cloud channels and remain available.

## Selection table

| Need | Public route | Required env |
| --- | --- | --- |
| Image generation | `VolcengineImageGeneratorTool` (Seedream 5.0 Pro) | `ARK_API_KEY` |
| Video generation | `Seedance20VideoGeneratorTool` (Seedance 2.0) | `ARK_API_KEY` |
| Explicit high-resolution video | `MiniMaxH3VideoGeneratorTool` (MiniMax H3, 2K) | `MINIMAX_API_KEY` |
| Explicit cheap/fast H3 video | `MiniMaxH3MaxVideoGeneratorTool` (`minimax-h3-max`, 480P/768P, 5-15s), `MiniMaxH3LiteVideoGeneratorTool` (`minimax-h3-lite`), or `MiniMaxH3HighspeedVideoGeneratorTool` (`minimax-h3-highspeed`) | `MINIMAX_API_KEY` |
| Explicit Hailuo 2.3 video | `MiniMaxHailuo23VideoGeneratorTool` (MiniMax Hailuo 2.3, V1 API) | `MINIMAX_API_KEY` |
| Image generation with a character reference | `MiniMaxImageGeneratorTool` (MiniMax image-01) | `MINIMAX_API_KEY` |
| Optional free-tier text-to-image | `AgnesImageGeneratorTool` (Agnes Image 2.1 Flash) | `AGNES_API_KEY` |
| Optional free-tier short text-to-video | `AgnesVideoGeneratorTool` (Agnes Video v2.0) | `AGNES_API_KEY` |
| MiniMax narration | `UniversalTTSTool` with `provider=minimax` | `MINIMAX_API_KEY` |
| Doubao narration | `DoubaoTTSTool` or `UniversalTTSTool` with `provider=doubao` | `DOUBAO_TTS_API_KEY` |
| Action transfer | RunningHub example tools | `RUNNINGHUB_API_KEY` and workflow-specific values when required |
| MiniMax H3 FL2VA first/last-frame video | `RunningHubMiniMaxH3VideoGeneratorTool` | `RUNNINGHUB_API_KEY` |
| MiniMax H3 FL2VA multi-image video | `RunningHubMiniMaxH3MultiReferenceVideoGeneratorTool` | `RUNNINGHUB_API_KEY` |
| MiniMax H3 FL2VA text-to-video | `RunningHubMiniMaxH3TextToVideoGeneratorTool` | `RUNNINGHUB_API_KEY` |
| Lip sync | RunningHub example tools | `RUNNINGHUB_API_KEY` and workflow-specific values when required |
| BGM | user-provided local file or capsule asset | none |
| Subtitles, concat, QA | local tools | none |

## Public/runtime boundary

Public registries are `lib/config/tool_registry.yaml`,
`lib/config/tool_capabilities.yaml`, and `lib/config/env_registry.json`. A clean
clone must work without importing any unlisted adapter.

Additional providers are local-only. Put their registry records in
`local-channels/tool_registry.yaml` and
`local-channels/tool_capabilities.yaml`. The directory is ignored by Git and is
merged only at runtime. Credentials stay in `.env`; never put secret values or
private endpoints in a registry, capsule, manifest, log, or document.

Fallbacks are allowlist-bound. Failure may fall back to another listed public
tool, a user-provided/local-media edit, an explicitly configured local overlay,
or an honest blocker. Never select an unlisted cloud route silently.

The official defaults are `doubao-seedream-5-0-pro-260628` and
`doubao-seedance-2-0-260128`. Model environment variables are optional
overrides. Seedance 2.0 must be enabled on the account before use; lack of
balance, resource package, or model permission is a blocker rather than a
reason to switch providers silently.

The default complete-video route remains `seedance2.0` at `720p`. MiniMax H3
is an opt-in high-resolution route selected when the user explicitly requests
H3, Hailuo-03, 2K, or high resolution, or passes
`video_engine=minimax-h3`. An H3 run must fail honestly instead of silently
falling back to 720p or a static preview. The H3 V2 contract uses one
`/v2/video_generation` endpoint and one `content[]` protocol across four
models. `MiniMax-H3` keeps its original 2K-only behaviour. The three cheaper
members are explicit-only: pick them by name (`video_engine=minimax-h3-max`,
`minimax-h3-lite`, or `minimax-h3-highspeed`, aliases `h3max`/`h3lite`/
`h3highspeed`) and they never enter an automatic selection or fallback chain.
They cover 480P/768P; H3-Max runs 5-15s while the others run 4-15s. H3-Max is
the cheapest preview route (480P), H3-Lite the lowest-cost creative
exploration, and H3-Highspeed balances quality and speed. None supports 2K.
Text-to-video must use a concrete ratio; H3-Lite does not support `adaptive`
for multimodal references. Result URLs expire, so the adapter downloads them
immediately and keeps only the local path. Optional non-secret configuration
variables are `MINIMAX_VIDEO_BASE_URL`, `MINIMAX_VIDEO_MODEL`, and
`MINIMAX_VIDEO_TIMEOUT_SECONDS`. Official references:
[video guide](https://platform.minimaxi.com/docs/guides/video-generation.md),
[create](https://platform.minimaxi.com/docs/api-reference/video-generation-v2-create.md),
[query](https://platform.minimaxi.com/docs/api-reference/video-generation-v2-query.md),
[list](https://platform.minimaxi.com/docs/api-reference/video-generation-v2-list.md), and
[cancel/delete](https://platform.minimaxi.com/docs/api-reference/video-generation-v2-delete.md).

The optional Agnes defaults are `agnes-image-2.1-flash` and
`agnes-video-v2.0`. Each user supplies their own key. The provider's free-tier
FAQ currently says core models are free indefinitely and without a time limit,
but this means no end date is published, not unlimited requests. The current
free/default effective limits are about 20 RPM for 1K images, 10 RPM for 2K,
1 RPM for 3K/4K, and 1 RPM for video. The free daily video-seconds quota is not
publicly specified; the documented 500 seconds per day belongs to paid Token
Plans. Free access has no production SLA, and the provider may change limits or
model policy. Agnes image and video results must be downloaded and inspected
because the provider may normalize pixel dimensions. The video route is
text-to-video only, and provider audio is removed by default unless the caller
explicitly sets `preserve_native_audio=true`. Official references:
[API platform](https://platform.agnes-ai.com/),
[FAQ](https://wiki.agnes-ai.com/en/docs/faqs.md), and
[limits](https://wiki.agnes-ai.com/en/docs/tokenplan.md).

## RunningHub example rules

The MiniMax H3 FL2VA adapter defaults to `https://www.runninghub.cn`; local
development may override the non-secret endpoint with `RUNNINGHUB_BASE_URL`
and request timeout with `RUNNINGHUB_TIMEOUT_SECONDS`.

- Workflow IDs may be committed when the workflow itself is intended as a
  public example.
- API keys, cookies, signed URLs, upload URLs, and result URLs must not be
  committed or logged.
- Download results to a local artifact path and keep only task status, task ID,
  dimensions, duration, and local paths in manifests.
- Verify face framing for lip sync, input size limits for uploads, and the
  actual duration/dimensions of every returned video.
