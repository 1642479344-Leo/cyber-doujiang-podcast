"""双人语音合成（Edge-TTS）与音频后期处理（FFmpeg/pydub）模块。"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

from src.writer import DialogueLine

logger = logging.getLogger(__name__)


def split_long_text(text: str, max_chars: int = 320) -> List[str]:
    """按中文句末标点拆分超长段落，提升 Edge-TTS 合成稳定性与自然停顿。"""
    cleaned = (text or "").strip()
    if len(cleaned) <= max_chars:
        return [cleaned] if cleaned else []

    sentences = re.split(r"(?<=[。！？；!?])", cleaned)
    chunks: List[str] = []
    current = ""
    for sent in sentences:
        sent = sent.strip()
        if not sent:
            continue
        if len(current) + len(sent) <= max_chars:
            current += sent
        else:
            if current:
                chunks.append(current)
            # 若单句依然超长，按逗号二次切分或硬切
            if len(sent) > max_chars:
                for idx in range(0, len(sent), max_chars):
                    chunks.append(sent[idx : idx + max_chars])
                current = ""
            else:
                current = sent
    if current:
        chunks.append(current)
    return chunks


async def _synthesize_chunk(
    text: str,
    voice: str,
    rate: str,
    pitch: str,
    output_path: Path,
    semaphore: asyncio.Semaphore,
    max_retries: int = 4,
) -> None:
    """调用 edge-tts 合成单个音频片段，内置并发控制与指数退避重试。"""
    import edge_tts  # type: ignore

    async with semaphore:
        last_err: Exception = RuntimeError("未知 TTS 错误")
        for attempt in range(1, max_retries + 1):
            try:
                communicate = edge_tts.Communicate(
                    text=text, voice=voice, rate=rate, pitch=pitch
                )
                await communicate.save(str(output_path))
                if output_path.exists() and output_path.stat().st_size > 0:
                    return
                raise RuntimeError("Edge-TTS 生成了空音频文件")
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                wait_sec = min(2**attempt, 12)
                logger.warning(
                    "Edge-TTS 合成失败 (第 %d/%d 次，%ds 后重试): %s",
                    attempt,
                    max_retries,
                    wait_sec,
                    exc,
                )
                await asyncio.sleep(wait_sec)
        raise RuntimeError(f"Edge-TTS 多次重试仍失败: {last_err}") from last_err


async def _synthesize_all_chunks(
    plan: List[Tuple[int, str, str, str, str, Path]],
) -> None:
    semaphore = asyncio.Semaphore(4)
    tasks = [
        _synthesize_chunk(
            text=text,
            voice=voice,
            rate=rate,
            pitch=pitch,
            output_path=path,
            semaphore=semaphore,
        )
        for (_, text, voice, rate, pitch, path) in plan
    ]
    await asyncio.gather(*tasks)


def synthesize_podcast_audio(
    dialogue: List[DialogueLine],
    output_mp3_path: Path,
    podcast_cfg: Dict[str, Any],
    episode_title: str = "",
) -> Tuple[int, int]:
    """将双人对话逐字稿合成为归一化 MP3 文件，返回 (时长秒数, 文件字节数)。"""
    from pydub import AudioSegment  # type: ignore

    hosts_cfg = podcast_cfg.get("hosts", {})
    host_a_cfg = hosts_cfg.get("host_a", {})
    host_b_cfg = hosts_cfg.get("host_b", {})

    audio_cfg = podcast_cfg.get("audio", {})
    bitrate = str(audio_cfg.get("bitrate", "96k"))
    sample_rate = int(audio_cfg.get("sample_rate", 44100))
    channels = int(audio_cfg.get("channels", 1))
    pause_same_ms = int(audio_cfg.get("pause_same_speaker_ms", 250))
    pause_switch_ms = int(audio_cfg.get("pause_speaker_switch_ms", 450))
    pause_section_ms = int(audio_cfg.get("pause_section_switch_ms", 900))
    target_dbfs = float(audio_cfg.get("target_dbfs", -16.0))

    output_mp3_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="cyber_doujiang_tts_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        # 展开所有需要合成的片段
        chunk_meta: List[Tuple[str, str, Path]] = []  # (speaker, section, path)
        synth_plan: List[Tuple[int, str, str, str, str, Path]] = []

        idx = 0
        for line in dialogue:
            voice_cfg = host_b_cfg if line.speaker == "host_b" else host_a_cfg
            voice = str(
                voice_cfg.get(
                    "voice",
                    "zh-CN-XiaoxiaoNeural"
                    if line.speaker == "host_b"
                    else "zh-CN-YunjianNeural",
                )
            )
            rate = str(voice_cfg.get("rate", "+2%"))
            pitch = str(voice_cfg.get("pitch", "+0Hz"))

            for sub_text in split_long_text(line.text):
                chunk_path = tmp_dir / f"chunk_{idx:04d}.mp3"
                synth_plan.append((idx, sub_text, voice, rate, pitch, chunk_path))
                chunk_meta.append((line.speaker, line.section, chunk_path))
                idx += 1

        if not synth_plan:
            raise RuntimeError("对话内容为空，无法合成音频")

        logger.info("开始调用 Edge-TTS 合成 %d 个语音片段...", len(synth_plan))
        asyncio.run(_synthesize_all_chunks(synth_plan))

        logger.info("语音片段合成完毕，开始使用 FFmpeg/pydub 拼接与响度归一化...")
        combined = AudioSegment.silent(duration=350, frame_rate=sample_rate)
        prev_speaker = ""
        prev_section = ""

        for speaker, section, chunk_path in chunk_meta:
            seg = AudioSegment.from_mp3(str(chunk_path))
            # 统一单句响度，避免男女声或不同句音量跳动
            if seg.dBFS != float("-inf"):
                gain = target_dbfs - seg.dBFS
                # 限制极端增益，防止底噪放大
                gain = max(min(gain, 12.0), -12.0)
                seg = seg.apply_gain(gain)

            if prev_speaker:
                if section != prev_section:
                    pause_ms = pause_section_ms
                elif speaker != prev_speaker:
                    pause_ms = pause_switch_ms
                else:
                    pause_ms = pause_same_ms
                combined += AudioSegment.silent(duration=pause_ms, frame_rate=sample_rate)

            combined += seg
            prev_speaker = speaker
            prev_section = section

        combined += AudioSegment.silent(duration=600, frame_rate=sample_rate)
        combined = combined.set_frame_rate(sample_rate).set_channels(channels)

        tags = {
            "title": episode_title or podcast_cfg.get("podcast", {}).get("title", "赛博豆浆油条"),
            "artist": podcast_cfg.get("podcast", {}).get("author", "阿乐 & AI 晨间编辑部"),
            "album": podcast_cfg.get("podcast", {}).get("title", "赛博豆浆油条"),
            "genre": "Podcast",
        }
        combined.export(
            str(output_mp3_path),
            format="mp3",
            bitrate=bitrate,
            tags=tags,
        )

    duration_seconds = int(round(len(combined) / 1000.0))
    file_size_bytes = os.path.getsize(output_mp3_path)
    logger.info(
        "音频合成完成：%s（时长 %d 分 %02d 秒，大小 %.2f MB）",
        output_mp3_path.name,
        duration_seconds // 60,
        duration_seconds % 60,
        file_size_bytes / (1024 * 1024),
    )
    return duration_seconds, file_size_bytes
