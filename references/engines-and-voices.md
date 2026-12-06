# Public Engines and Voices

## Image and video

| Runtime name | Tool | Public provider | Purpose |
| --- | --- | --- | --- |
| `volcengine-seedream` | `VolcengineImageGeneratorTool` | official Volcengine Ark | Seedream 5.0 Pro text/single/multi-reference image generation |
| `agnes-image-2.1-flash` | `AgnesImageGeneratorTool` | official Agnes API | optional free-tier text-to-image; user-owned key required |
| `minimax-image-01` | `MiniMaxImageGeneratorTool` | official MiniMax | image-01 text-to-image; a local reference image can be bound as a character subject reference |
| seedance2.0 | `Seedance20VideoGeneratorTool` | official Volcengine Ark | Seedance 2.0 text, first/last-frame, and multimodal video generation |
| `seedance2.5` (explicit only) | `Seedance25VideoGeneratorTool` | official Volcengine Ark | 4-30 s, multi-shot, up to 30 image / 10 video / 10 audio references; used only when a caller names it, never as an automatic fallback |
| `minimax-h3` | `MiniMaxH3VideoGeneratorTool` | official MiniMax | H3/Hailuo-03 text, first/last-frame, and multimodal 2K video generation |
| `minimax-h3-max` (explicit only) | `MiniMaxH3MaxVideoGeneratorTool` | official MiniMax | H3-Max 480P/768P, 5-15s; fastest and cheapest, for low-cost previews and batch trials |
| `minimax-h3-lite` (explicit only) | `MiniMaxH3LiteVideoGeneratorTool` | official MiniMax | H3-Lite 480P/768P, 4-15s; lowest-cost creative exploration |
| `minimax-h3-highspeed` (explicit only) | `MiniMaxH3HighspeedVideoGeneratorTool` | official MiniMax | H3-Highspeed 480P/768P, 4-15s; balances quality and speed |
| `minimax-hailuo-2.3` (explicit only) | `MiniMaxHailuo23VideoGeneratorTool` | official MiniMax | Hailuo 2.3 on the V1 task API; text-to-video only, 6 or 10 second clips, up to 1080P; use it to spend a separate Hailuo quota pool |
| direct tool only | `AgnesVideoGeneratorTool` | official Agnes API | optional free-tier short text-to-video; not a full `run_video.py` image-to-video engine |

The built-in official model defaults are `doubao-seedream-5-0-pro-260628` and
`doubao-seedance-2-0-260128`. `ARK_SEEDREAM_MODEL` and
`ARK_SEEDANCE_MODEL` are optional overrides for an enabled Model ID or Endpoint
ID. Seedream 5.0 Pro produces one non-streaming image per request. Seedance 2.0
supports 4-15 seconds or automatic duration `-1`, synchronized audio,
first/last frames, and image/video/audio references; audio cannot be the only
reference input.

Engine keys, aliases and every limit above live in `lib/config/video_engines.yaml`;
adapters read them from there. Reference videos must be public URLs or
`asset://` IDs, so local video files are uploaded through
`CAPSULE_MEDIA_UPLOADER` (Volcengine TOS) before the request is sent.

The complete-video default stays on `seedance2.0` at 720p. `minimax-h3` is
selected only for an explicit H3, Hailuo-03, 2K, or high-resolution request.
The three cheaper H3 engines are also explicit-only: name one with
`video_engine=minimax-h3-max` / `minimax-h3-lite` / `minimax-h3-highspeed` (or
their aliases `h3max` / `h3lite` / `h3highspeed`) to use it; none appears in
automatic selection or fallback chains. `minimax-h3` stays at 2K; the cheaper
engines accept 480P or 768P only, so a 2K request to them is rejected instead
of being silently rewritten. H3-Max runs 5-15 seconds, the other members 4-15
seconds. All support 9 reference images, 3 videos, and 3 audio clips. Text-to-
video needs a concrete ratio; H3-Lite does not support `adaptive` for
multimodal references.

The Agnes adapters default to `agnes-image-2.1-flash` and
`agnes-video-v2.0`. The verified public surface is text-to-image and short
text-to-video only. The provider may normalize dimensions, and its video output
may contain native audio; the tool removes that audio by default unless
`preserve_native_audio=true` is explicitly requested. Free-tier quotas and
rate limits remain provider-controlled.

## TTS

`UniversalTTSTool` and `UniversalTTSBatchTool` accept `provider=minimax` or
`provider=doubao`. `DoubaoTTSTool` exposes the official API-Key-authenticated
bidirectional WebSocket route directly. Voices are selected from
`lib/config/voice_catalog.yaml`. Do not silently change provider or voice when
a capsule locks a voice identity.

## Local additions

Runtime names and tool classes for private adapters are loaded from the ignored
`local-channels/` overlay and are deliberately absent from this public file.
