"""Find the shots that show a product, by looking at them.

A commerce remake replaces the product in the reference video. Which shots
carry one is a question only the picture can answer: the breakdown's own text
describes material and camera work, and it says nothing about a bag on a
table.

So the shots are shown to a vision model through the gateway, and the ones
that show something the user could sell are named.

Nothing here is required. The gateway may be unconfigured, the model may
refuse, the network may be down: the caller keeps the shots it had and the
user picks by hand. A missing answer is not a failure.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

BASE_URL_ENV = "NEW_API_BASE"
TOKEN_ENV = "NEW_API_TOKEN"
MODEL_ENV = "NEW_API_PRODUCT_VISION_MODEL"
DEFAULT_MODEL = "MiniMax-M3.1-Flash-Preview"
TIMEOUT_SECONDS = 60.0

# What counts as a product: something a shop sells and a parcel could carry,
# so the user's own product could stand in for it. A logo counts, because the
# brand has to go too.
#
# Nature and scenery do not count. A flower bed, a koi pond, a rockery and a
# garden sculpture are part of the place; nobody ships them, and replacing
# one with the user's product would be a mistake.
PROMPT = (
    "你是电商视频拆解助手。判断这张图里有没有「能换成用户自己商品」的东西。\n"
    "只算画面里被真实拍摄到、且可以单独摆拍的实物商品：家具、器物、摆件、包装商品。\n"
    "不算的：\n"
    "  - 自然与风景（花卉草木、锦鲤游鱼、山石湖石、水、云、雨雪）、人物本身、建筑本身；\n"
    "  - 人物身上穿的戴的（衣服、鞋子、帽子、首饰）—— 那是给人穿的，不是能摆拍的商品位；\n"
    "  - 后期叠加在画面上的文字、字幕、标题、台标、logo 贴纸 —— 那些是图层，"
    "换商品图不会换掉它们，所以它们不算。\n"
    "画面里有被拍摄到的实物商品才算。拿不准时按不算处理。\n"
    "严格只输出 JSON，不要 markdown 代码块，格式："
    '{"has_product": true 或 false, "product_desc": "商品是什么，没有则空字符串", "confidence": 0 到 1 的小数}'
)


class ProductVisionError(RuntimeError):
    """The gateway could not be asked, or the answer could not be read."""


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def gateway_base() -> str:
    """The gateway root, without a trailing /v1.

    The environment may carry either form, and the paths below always start
    with /v1.
    """
    base = _env(BASE_URL_ENV).rstrip("/")
    if not base:
        return ""
    return base[:-3] if base.endswith("/v1") else base


def configured() -> bool:
    """Whether the gateway can be asked at all."""
    return bool(gateway_base() and _env(TOKEN_ENV))


def _model() -> str:
    return _env(MODEL_ENV) or DEFAULT_MODEL


def _data_url(path: Path) -> str:
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def ask_about_image(path: Path, overlays: str = "") -> dict[str, Any]:
    """What the picture shows, as the model reports it.

    `overlays` names the layers the editor put on top of the shot. The model
    cannot tell an overlay from something in the scene, so it is told: a
    label is text pasted over the picture, and replacing the picture leaves
    the label alone.

    The answer is read as JSON. A model that wraps it in prose still answers:
    the first {...} in the reply is taken.
    """
    if not path.is_file():
        raise ProductVisionError(f"no picture at {path}")
    base = gateway_base()
    token = _env(TOKEN_ENV)
    if not base or not token:
        raise ProductVisionError(f"{BASE_URL_ENV} / {TOKEN_ENV} not set")
    text = PROMPT
    if overlays:
        text += f"\n这个镜头已知叠了这些后期图层（它们不是画面里的实物）：{overlays}。"
    body = json.dumps({
        "model": _model(),
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": _data_url(path)}},
        ]}],
        "max_tokens": 400,
        "temperature": 0.0,
    }).encode("utf-8")
    request = urllib.request.Request(
        base + "/v1/chat/completions", data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8")[:200]
        except Exception:  # noqa: BLE001 - the body is a nicety, not the point
            pass
        raise ProductVisionError(f"the gateway refused the request: {exc.code} {detail}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise ProductVisionError(f"the gateway did not answer: {exc}") from exc
    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ProductVisionError(f"no answer in the gateway response: {str(payload)[:160]}") from exc
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return _parse(content)


def _parse(content: str) -> dict[str, Any]:
    text = content.strip()
    if text.startswith("```"):
        # A fenced block still answers; the JSON is inside it.
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        raise ProductVisionError(f"the answer is not JSON: {text[:160]}")
    try:
        parsed = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise ProductVisionError(f"the answer is not JSON: {text[:160]}") from exc
    return parsed if isinstance(parsed, dict) else {}


def find_product_shots(
    shots: list[dict[str, Any]],
    *,
    min_confidence: float = 0.6,
    workers: int = 6,
) -> list[dict[str, Any]]:
    """The shots that show a product.

    Each shot is judged by its own picture; the first frame is the one that
    carries the subject. A shot the model is unsure about is left out: a
    wrong guess would replace a scene that has nothing to do with the product.

    A shot that cannot be judged is skipped rather than failing the run.

    The shots are asked about at the same time: a long video has dozens of
    them, and one question at a time takes minutes.
    """
    targets: list[tuple[Any, Path, str]] = []
    for shot in shots:
        frames = shot.get("frames") or {}
        picture = frames.get("first") or frames.get("sheet") or frames.get("last")
        if not picture:
            continue
        targets.append((shot.get("shot"), Path(str(picture)), _overlay_names(shot)))
    if not targets:
        return []
    found: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        answers = list(pool.map(lambda item: _judge(item[1], item[2]), targets))
    for (number, _, _), answer in zip(targets, answers):
        if answer is None or not answer.get("has_product"):
            continue
        try:
            confidence = float(answer.get("confidence"))
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence < min_confidence:
            continue
        found.append({
            "shot": number,
            "confidence": confidence,
            "product_desc": str(answer.get("product_desc") or ""),
        })
    return found


def _judge(picture: Path, overlays: str = "") -> dict[str, Any] | None:
    """What the picture shows, or None when it cannot be judged."""
    try:
        return ask_about_image(picture, overlays)
    except ProductVisionError:
        return None


def _overlay_names(shot: dict[str, Any]) -> str:
    """The layers the editor put on the shot, named in one phrase."""
    kinds = shot.get("overlays")
    if isinstance(kinds, str):
        kinds = [kinds]
    names = [str(item) for item in (kinds or []) if item]
    return "、".join(names)
