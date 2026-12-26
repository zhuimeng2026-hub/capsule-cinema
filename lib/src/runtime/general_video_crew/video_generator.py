from pathlib import Path
from typing import Dict, List, Optional
import hashlib
import json
import os
import subprocess

from custom_tools.quality_check import VideoQualityCheckerTool
from custom_tools.video_generation import GenerateAllVideosTool
from custom_tools.video_generation.video_generation_tool import select_video_prompt_by_engine
from custom_tools.video_processing import ImageToVideoFallbackTool
from src.capsule_resolver import resolve_video_fallback
from src.config_registry import load_tool_registry
from src.contracts.storyboard_contract import (
    REUSE_VIDEO_SUFFIXES,
    is_existing_video_scene,
    is_still_scene,
    resolve_reuse_media_path,
)
from src.logger import get_logger
from src.video_generation_config import normalize_video_engine_name
from .config import CONFIG

logger = get_logger("video_generator")


class VideoGenerator:
    """Core storyboard video runtime generator."""

    def __init__(self):
        self.video_batch_tool = GenerateAllVideosTool()
        self.quality_checker = VideoQualityCheckerTool()
        self.image_fallback_tool = ImageToVideoFallbackTool()

    def generate_videos(
        self,
        storyboard: List[Dict],
        image_result: Dict,
        output_dir: str,
        engine: str = None,
        enable_quality_check: bool = None,
        max_regeneration_attempts: int = None,
        aspect_ratio: str = None,
        force_image_fallback: bool = False,
        fallback_animation_type: str = "auto",
        execution_directive: Dict | None = None,
        required_flags: Optional[List[str]] = None,
        allow_static_fallback: bool = True,
        reuse_video_roots: Optional[List[str]] = None,
    ) -> Dict:
        engine = normalize_video_engine_name(engine or CONFIG.DEFAULT_VIDEO_ENGINE)
        enable_quality_check = (
            enable_quality_check
            if enable_quality_check is not None
            else CONFIG.ENABLE_VIDEO_QUALITY_CHECK
        )
        max_regeneration_attempts = max_regeneration_attempts or CONFIG.MAX_VIDEO_REGENERATION_ATTEMPTS
        aspect_ratio = aspect_ratio or CONFIG.DEFAULT_ASPECT_RATIO
        image_outputs = image_result.get("outputs", {})
        video_route = "external_video_engine"

        if force_image_fallback:
            logger.info(f"🎬 强制使用图片备用视频方案: {fallback_animation_type}")
            all_outputs = self._fallback_to_image_videos(
                storyboard,
                image_outputs,
                output_dir,
                animation_type=fallback_animation_type,
            )
            video_route = "image_fallback"
            return self._build_video_result(storyboard, all_outputs, video_route)

        still_indices = [index for index, scene in enumerate(storyboard) if is_still_scene(scene)]
        reuse_indices = [index for index, scene in enumerate(storyboard) if is_existing_video_scene(scene)]
        non_engine = set(still_indices) | set(reuse_indices)
        video_indices = [index for index in range(len(storyboard)) if index not in non_engine]
        # Explicitly planned still/reused shots never call the paid engine or consume daily quota.
        all_outputs = self._generate_still_scenes(
            storyboard=storyboard,
            image_outputs=image_outputs,
            output_dir=output_dir,
            still_indices=still_indices,
            aspect_ratio=aspect_ratio,
        )
        reuse_outputs, reuse_sources = self._reuse_existing_videos(
            storyboard=storyboard,
            output_dir=output_dir,
            reuse_indices=reuse_indices,
            reuse_video_roots=reuse_video_roots,
            aspect_ratio=aspect_ratio,
        )
        all_outputs.update(reuse_outputs)
        if video_indices:
            logger.info(
                f"🖼️ 显式静帧 {len(still_indices)} 个、复用视频 {len(reuse_indices)} 个；"
                f"待引擎生成真实视频 {len(video_indices)} 个"
            )
        else:
            logger.info(
                f"🖼️ 无付费视频调用：静帧 {len(still_indices)} 个、复用视频 {len(reuse_indices)} 个"
            )
            if reuse_indices and not still_indices:
                video_route = "reused_existing_video"
            elif reuse_indices:
                video_route = "reuse_and_still"
            else:
                video_route = "still_image_only"
            return self._build_video_result(
                storyboard, all_outputs, video_route, reuse_sources=reuse_sources
            )

        fallback_engines = self._fallback_engines(engine, required_flags=required_flags)
        last_error = None

        for current_engine in fallback_engines:
            missing_indices = [
                index
                for index in video_indices
                if not self._is_valid_output(all_outputs.get(index))
            ]
            if not missing_indices:
                break

            logger.info(f"🎬 使用视频生成引擎: {current_engine}，补齐 {len(missing_indices)} 个场景")
            try:
                scene_list = [(index, storyboard[index]) for index in missing_indices]
                partial_outputs = self._generate_video_batch(
                    scene_list=scene_list,
                    image_outputs=image_outputs,
                    output_dir=output_dir,
                    engine=current_engine,
                    aspect_ratio=aspect_ratio,
                    execution_directive=execution_directive,
                )

                if enable_quality_check and partial_outputs:
                    partial_outputs = self._analyze_and_regenerate_videos(
                        video_outputs=partial_outputs,
                        scene_list=scene_list,
                        image_outputs=image_outputs,
                        output_dir=output_dir,
                        engine=current_engine,
                        max_regeneration_attempts=max_regeneration_attempts,
                        execution_directive=execution_directive,
                    )

                for index, path in partial_outputs.items():
                    if self._is_valid_output(path):
                        all_outputs[index] = path

                video_generated = sum(
                    1 for index in video_indices if self._is_valid_output(all_outputs.get(index))
                )
                success_rate = video_generated / len(video_indices)
                if success_rate < 1.0:
                    logger.warning(f"⚠️ 视频生成尚未补齐: {success_rate:.1%}")
            except Exception as exc:
                last_error = str(exc)
                logger.error(f"❌ 视频引擎 {current_engine} 失败: {last_error}")

        missing_indices = [
            index
            for index in video_indices
            if not self._is_valid_output(all_outputs.get(index))
        ]
        if missing_indices:
            if engine == "minimax-h3":
                fallback_allowed = False
                fallback_blocked_reason = "minimax-h3 is an explicit 2K route; lower-resolution fallback is forbidden"
            elif self._requires_same_engine(engine):
                fallback_allowed = False
                fallback_blocked_reason = f"{engine} requires same-engine output; provider and static fallback are forbidden"
            else:
                fallback_allowed, fallback_blocked_reason = self._static_fallback_allowed(
                    required_flags=required_flags,
                    allow_static_fallback=allow_static_fallback,
                )
            if not fallback_allowed:
                logger.error(f"❌ 静态图片备用视频方案被胶囊/角色合同禁止: {fallback_blocked_reason}")
                return self._build_video_result(
                    storyboard,
                    all_outputs,
                    video_route,
                    fallback_blocked=True,
                    fallback_blocked_reason=fallback_blocked_reason,
                    error=last_error or "external video engines did not produce all required scene videos",
                    reuse_sources=reuse_sources,
                )
            logger.warning(f"🔄 对 {len(missing_indices)} 个缺失场景启用图片备用视频方案，最后错误: {last_error}")
            fallback_outputs = self._fallback_missing_to_image_videos(
                storyboard=storyboard,
                image_outputs=image_outputs,
                output_dir=output_dir,
                missing_indices=missing_indices,
                animation_type=fallback_animation_type,
            )
            for index, path in fallback_outputs.items():
                if self._is_valid_output(path):
                    all_outputs[index] = path
            video_route = "image_fallback"

        return self._build_video_result(
            storyboard, all_outputs, video_route, reuse_sources=reuse_sources
        )

    def _build_video_result(
        self,
        storyboard: List[Dict],
        all_outputs: Dict,
        video_route: str,
        *,
        fallback_blocked: bool = False,
        fallback_blocked_reason: str = "",
        error: str = "",
        reuse_sources: Optional[Dict] = None,
    ) -> Dict:
        generated_count = sum(1 for value in all_outputs.values() if self._is_valid_output(value))
        failed_count = len(storyboard) - generated_count
        still_count = sum(1 for scene in storyboard if is_still_scene(scene))
        reuse_count = sum(1 for scene in storyboard if is_existing_video_scene(scene))
        reuse_sources = reuse_sources or {}
        logger.info(f"🎥 视频生成完成: 总计{generated_count}/{len(storyboard)}, 失败{failed_count}个")

        return {
            "outputs": all_outputs,
            "reuse_sources": reuse_sources,
            "summary": {
                "total": len(storyboard),
                "generated": generated_count,
                "failed": failed_count,
                "regular_count": generated_count,
                "still_scene_count": still_count,
                "reused_scene_count": reuse_count,
                "video_scene_count": len(storyboard) - still_count,
                "video_route": video_route,
                "fallback_blocked": fallback_blocked,
                "fallback_blocked_reason": fallback_blocked_reason,
                "error": error,
            },
        }

    @staticmethod
    def _static_fallback_allowed(
        *,
        required_flags: Optional[List[str]] = None,
        allow_static_fallback: bool = True,
    ) -> tuple[bool, str]:
        if not allow_static_fallback:
            return False, "capsule contract marks static/image fallback as preview-only"
        required = {str(flag) for flag in (required_flags or [])}
        incompatible = sorted(required & {"native_audio", "first_last_frame"})
        if incompatible:
            return False, "required_flags include " + ", ".join(incompatible)
        return True, ""

    @staticmethod
    def _is_valid_output(value: object) -> bool:
        return bool(value and isinstance(value, str) and not value.startswith("错误"))

    def _fallback_engines(self, engine: str, required_flags: Optional[List[str]] = None) -> List[str]:
        # MiniMax H3 V2 is the explicit 2K route. Falling back to the default
        # 720p engine would silently violate a high-resolution requirement.
        normalized_engine = normalize_video_engine_name(engine)
        if normalized_engine == "minimax-h3" or self._requires_same_engine(normalized_engine):
            return [normalized_engine]
        available_env = {key for key, value in os.environ.items() if value}
        return resolve_video_fallback(engine, available_env, required_flags=required_flags)

    @staticmethod
    def _requires_same_engine(engine: str) -> bool:
        normalized_engine = normalize_video_engine_name(engine)
        return any(
            isinstance(record, dict)
            and normalize_video_engine_name(str(record.get("runtime_engine") or "")) == normalized_engine
            and str(record.get("fallback_policy") or "").strip().lower() == "same_engine_only"
            for record in load_tool_registry().values()
        )

    def _generate_video_batch(
        self,
        scene_list: List[tuple],
        image_outputs: Dict,
        output_dir: str,
        engine: str,
        aspect_ratio: str = "9:16",
        execution_directive: Dict | None = None,
    ) -> Dict:
        temp_image_outputs = {}
        scenes_for_tool = []

        for temp_index, (original_index, scene) in enumerate(scene_list):
            image_path = image_outputs.get(original_index)
            if not image_path or (isinstance(image_path, str) and image_path.startswith("错误")):
                logger.warning(f"⚠️ 场景{original_index}图片不可用，跳过视频生成")
                continue
            if not Path(image_path).exists():
                logger.warning(f"⚠️ 场景{original_index}图片不存在: {image_path}")
                continue

            temp_image_outputs[temp_index] = image_path
            video_prompt = select_video_prompt_by_engine(scene, engine)
            video_prompt = self._apply_prompt_directive(video_prompt, execution_directive)
            scenes_for_tool.append({
                "index": temp_index,
                "video_prompt": video_prompt,
                "video_prompt_chinese": scene.get("video_prompt_chinese", ""),
                "video_prompt_english": scene.get("video_prompt_english", ""),
                "original_index": original_index,
            })

        if not scenes_for_tool:
            return {}

        video_result = self.video_batch_tool._run(
            image_paths=temp_image_outputs,
            scenes=scenes_for_tool,
            output_dir=output_dir,
            engine=engine,
            aspect_ratio=aspect_ratio,
        )

        mapped_outputs = {}
        for temp_index, scene_data in enumerate(scenes_for_tool):
            original_index = scene_data["original_index"]
            if temp_index in video_result.get("outputs", {}):
                mapped_outputs[original_index] = video_result["outputs"][temp_index]
        return mapped_outputs

    def _analyze_and_regenerate_videos(
        self,
        video_outputs: Dict,
        scene_list: List[tuple],
        image_outputs: Dict,
        output_dir: str,
        engine: str,
        max_regeneration_attempts: int,
        execution_directive: Dict | None = None,
    ) -> Dict:
        original_to_temp = {original_idx: temp_idx for temp_idx, (original_idx, _) in enumerate(scene_list)}
        scene_map = {original_idx: scene for original_idx, scene in scene_list}

        for original_index, video_path in list(video_outputs.items()):
            if not video_path or not Path(str(video_path)).exists():
                continue

            attempts = 0
            while attempts < max_regeneration_attempts:
                try:
                    analysis = self.quality_checker._run(video_path=video_path, check_focus="quality")
                    if not analysis.get("needs_regeneration", False):
                        break

                    scene = scene_map.get(original_index)
                    temp_index = original_to_temp.get(original_index)
                    regenerated = self.video_batch_tool._run(
                        image_paths={temp_index: image_outputs.get(original_index)},
                        scenes=[{
                            "index": temp_index,
                            "video_prompt": self._apply_prompt_directive(
                                select_video_prompt_by_engine(scene, engine),
                                execution_directive,
                            ),
                            "original_index": original_index,
                        }],
                        output_dir=output_dir,
                        engine=engine,
                    )
                    new_path = regenerated.get("outputs", {}).get(temp_index)
                    if not new_path:
                        break
                    video_outputs[original_index] = new_path
                    video_path = new_path
                    attempts += 1
                except Exception as exc:
                    logger.warning(f"⚠️ 场景{original_index}视频质量检测失败: {exc}")
                    break
        return video_outputs

    @staticmethod
    def _still_dimensions(aspect_ratio: str) -> tuple[int, int]:
        return (1920, 1080) if aspect_ratio == "16:9" else (1080, 1920)

    def _generate_still_scenes(
        self,
        storyboard: List[Dict],
        image_outputs: Dict,
        output_dir: str,
        still_indices: List[int],
        aspect_ratio: str,
    ) -> Dict:
        """Render explicitly planned still_image scenes as static clips without paid video calls."""
        if not still_indices:
            return {}
        width, height = self._still_dimensions(aspect_ratio)
        fallback_dir = Path(output_dir) / "fallback_videos"
        fallback_dir.mkdir(parents=True, exist_ok=True)
        still_outputs: Dict = {}
        for index in still_indices:
            scene = storyboard[index]
            image_path = image_outputs.get(index)
            if not image_path or not Path(str(image_path)).exists():
                still_outputs[index] = "错误: 图片不可用"
                continue
            output_path = fallback_dir / f"scene_{index:02d}_still.mp4"
            result = self.image_fallback_tool.create_video_from_image(
                image_path=image_path,
                output_path=str(output_path),
                duration=scene.get("duration", CONFIG.DEFAULT_SCENE_DURATION),
                scene_id=index,
                animation_type="static",
                width=width,
                height=height,
            )
            if result.get("status") == "success":
                still_outputs[index] = result["output_path"]
            else:
                still_outputs[index] = f"错误: {result.get('error', '未知错误')}"
        return still_outputs

    @staticmethod
    def _probe_video_duration(path: Path) -> float:
        raw = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "json", str(path),
            ],
            text=True,
        )
        return float(json.loads(raw)["format"]["duration"])

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _reuse_existing_videos(
        self,
        storyboard: List[Dict],
        output_dir: str,
        reuse_indices: List[int],
        reuse_video_roots: Optional[List[str]],
        aspect_ratio: str,
    ) -> tuple[Dict, Dict]:
        """Normalize trusted local clips into scene clips without any paid engine call."""
        if not reuse_indices:
            return {}, {}
        width, height = self._still_dimensions(aspect_ratio)
        reuse_dir = Path(output_dir) / "reused"
        reuse_dir.mkdir(parents=True, exist_ok=True)
        outputs: Dict = {}
        sources: Dict = {}
        for index in reuse_indices:
            scene = storyboard[index]
            source = resolve_reuse_media_path(
                scene,
                field="existing_video_path",
                roots=reuse_video_roots,
                allowed_suffixes=REUSE_VIDEO_SUFFIXES,
            )
            if source is None:
                outputs[index] = "错误: 复用视频路径缺失、格式不支持或不在受控目录内"
                continue
            try:
                source_duration = self._probe_video_duration(source)
            except Exception as exc:
                outputs[index] = f"错误: 复用视频无法读取时长: {exc}"
                continue
            target_duration = float(scene.get("duration") or CONFIG.DEFAULT_SCENE_DURATION)
            if source_duration <= 0 or target_duration <= 0:
                outputs[index] = "错误: 复用视频或分镜时长非法"
                continue
            output_path = reuse_dir / f"scene_{index:02d}_reused.mp4"
            filter_complex = (
                f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,"
                f"setsar=1,fps=24,setpts=PTS*({target_duration}/{source_duration}),"
                f"trim=duration={target_duration},setpts=PTS-STARTPTS,format=yuv420p[v]"
            )
            try:
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(source),
                        "-filter_complex", filter_complex,
                        "-map", "[v]", "-an",
                        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
                        "-r", "24", "-movflags", "+faststart", str(output_path),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
            except subprocess.CalledProcessError as exc:
                outputs[index] = f"错误: 复用视频规范化失败: {exc.stderr.strip()}"
                continue
            outputs[index] = str(output_path)
            sources[index] = {
                "source_path": str(source),
                "sha256": self._sha256_file(source),
                "source_duration": round(source_duration, 3),
                "target_duration": target_duration,
                "output_path": str(output_path),
            }
            logger.info(f"♻️ 复用受控视频 {source.name} → scene_{index:02d} ({target_duration:.3f}s)")
        return outputs, sources

    def _fallback_to_image_videos(
        self,
        storyboard: List[Dict],
        image_outputs: Dict,
        output_dir: str,
        animation_type: str = "auto",
    ) -> Dict:
        fallback_dir = Path(output_dir) / "fallback_videos"
        fallback_dir.mkdir(parents=True, exist_ok=True)
        video_outputs = {}

        for i, scene in enumerate(storyboard):
            image_path = image_outputs.get(i)
            if not image_path or not Path(str(image_path)).exists():
                video_outputs[i] = "错误: 图片不可用"
                continue

            output_path = fallback_dir / f"scene_{i:02d}_fallback.mp4"
            result = self.image_fallback_tool.create_video_from_image(
                image_path=image_path,
                output_path=str(output_path),
                duration=scene.get("duration", CONFIG.DEFAULT_SCENE_DURATION),
                scene_id=i,
                animation_type=animation_type,
            )
            if result.get("status") == "success":
                video_outputs[i] = result["output_path"]
            else:
                video_outputs[i] = f"错误: {result.get('error', '未知错误')}"
        return video_outputs

    def _fallback_missing_to_image_videos(
        self,
        storyboard: List[Dict],
        image_outputs: Dict,
        output_dir: str,
        missing_indices: List[int],
        animation_type: str = "auto",
    ) -> Dict:
        fallback_storyboard = [storyboard[index] for index in missing_indices]
        fallback_image_outputs = {
            temp_index: image_outputs.get(original_index)
            for temp_index, original_index in enumerate(missing_indices)
        }
        fallback_outputs = self._fallback_to_image_videos(
            fallback_storyboard,
            fallback_image_outputs,
            output_dir,
            animation_type=animation_type,
        )
        return {
            missing_indices[temp_index]: path
            for temp_index, path in fallback_outputs.items()
            if temp_index < len(missing_indices)
        }

    @staticmethod
    def _success_rate(outputs: Dict, total: int) -> float:
        if total <= 0:
            return 0.0
        generated = sum(1 for value in outputs.values() if VideoGenerator._is_valid_output(value))
        return generated / total

    @staticmethod
    def _apply_prompt_directive(prompt: str, execution_directive: Dict | None) -> str:
        if not isinstance(execution_directive, dict):
            return prompt
        additions = [str(item).strip() for item in execution_directive.get("prompt_additions", []) if str(item).strip()]
        negatives = [str(item).strip() for item in execution_directive.get("prompt_negatives", []) if str(item).strip()]
        if not additions and not negatives:
            return prompt
        parts = [prompt]
        if additions:
            parts.append("Required additions: " + ", ".join(additions))
        if negatives:
            parts.append("Avoid: " + ", ".join(negatives))
        return " ".join(part for part in parts if part)
