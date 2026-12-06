"""FFmpeg concatenation for clips with normalized video and audio streams."""

from functools import lru_cache
from pathlib import Path
import subprocess


@lru_cache(maxsize=1)
def _ffmpeg_supports(flag: str) -> bool:
    """Ask ffmpeg whether it understands an option.

    Version strings are not a reliable signal: nightly and self-built binaries
    report things like ``N-126826``, so the option list itself is the source
    of truth.
    """
    try:
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-h", "full"], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return flag in (result.stdout or "")


def _frame_rate_flag(mode: str = "cfr") -> list[str]:
    """Return the constant-frame-rate flag this ffmpeg understands.

    FFmpeg 5 introduced ``-fps_mode`` and FFmpeg 7 removed ``-vsync``; passing
    the removed one aborts the whole render, so the flag is probed per build.
    """
    if _ffmpeg_supports("-fps_mode"):
        return ["-fps_mode", mode]
    return ["-vsync", mode]


def concatenate_prepared_videos(video_segments: list[str], output_path: str, temp_dir: Path) -> None:
    """Assemble ordered, prepared clips and re-encode to normalize timestamps."""
    # 创建拼接列表文件
    concat_list_path = temp_dir / "concat_list.txt"
    with open(concat_list_path, 'w', encoding='utf-8') as f:
        for video_path in video_segments:
            abs_path = Path(video_path).resolve()
            escaped = str(abs_path).replace("'", "'\\''")
            f.write(f"file '{escaped}'\n")

    # 拼接视频
    # 使用重编码模式确保时间戳连续和音视频同步（关键修复）
    cmd = [
        'ffmpeg', '-y',
        '-f', 'concat',
        '-safe', '0',
        '-i', str(concat_list_path),
        '-map', '0:v:0',          # 只映射视频流
        '-map', '0:a:0',          # 只映射音频流
        '-dn',                    # 禁用数据流（字幕元数据等），避免时长显示不正确
        '-c:v', 'libx264',        # 重编码视频，修复时间戳
        '-preset', 'medium',      # 平衡速度和质量
        '-crf', '23',             # 质量控制（18-28，越小质量越好）
        '-c:a', 'aac',            # 音频重新编码
        '-b:a', '192k',           # 音频码率192kbps（高质量）
        '-ar', '48000',           # 统一音频采样率为48000Hz（更高质量，减少卡顿）
        '-ac', '2',               # 强制双声道，确保一致性
        '-af', 'aresample=async=1:first_pts=0',  # 音频重采样，确保音视频同步
        '-avoid_negative_ts', 'make_zero',  # 修复时间戳问题
        '-fflags', '+genpts',     # 生成正确的PTS
        *_frame_rate_flag("cfr"),  # 恒定帧率，避免帧跳跃
        '-max_muxing_queue_size', '1024',  # 增加复用队列，防止音频丢帧
        str(output_path)
    ]

    subprocess.run(cmd, check=True, capture_output=True)
