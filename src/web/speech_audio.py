"""Normalize browser recordings for MiMo without changing the playable clip."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from src.web.app_voice import MAX_MS, VoiceError

# MiMo limits base64 to 10 MB. Leave space for the data URL prefix.
_MAX_BYTES = 7_499_900
_FORMATS = {"audio/webm": "webm", "audio/mp4": "mp4", "audio/ogg": "ogg",
            "audio/wav": "wav", "audio/mpeg": "mp3"}
_CONVERSIONS = asyncio.Semaphore(2)


def ffmpeg_path() -> str:
    if getattr(sys, "frozen", False):
        name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
        binary = Path(sys.executable).parent / "speech-ffmpeg" / name
        if binary.is_file():
            return str(binary)
        raise VoiceError(503, "voice.converter_unavailable", "这台运行时缺少随包的语音格式转换组件")
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        return get_ffmpeg_exe()
    except (ImportError, RuntimeError) as error:
        raise VoiceError(503, "voice.converter_unavailable", "这台运行时缺少语音格式转换组件") from error


async def mimo_audio(audio: bytes, content_type: str) -> tuple[bytes, str]:
    if content_type in ("audio/mpeg", "audio/wav") and len(audio) <= _MAX_BYTES:
        return audio, content_type
    if content_type not in _FORMATS:
        raise VoiceError(422, "voice.format", "MiMo 无法读取这个语音格式")
    async with _CONVERSIONS:
        ffmpeg = await asyncio.to_thread(ffmpeg_path)
        # MP4 can require seeking to metadata at the end of the file.
        with TemporaryDirectory(prefix="vorto-voice-") as folder:
            source = Path(folder) / "input"
            await asyncio.to_thread(source.write_bytes, audio)
            try:
                process = await asyncio.create_subprocess_exec(
                    ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-protocol_whitelist", "file,pipe", "-f", _FORMATS[content_type],
                    "-i", str(source), "-vn", "-sn", "-dn", "-t", str(MAX_MS // 1000),
                    "-threads", "1", "-ac", "1", "-ar", "16000", "-codec:a", "libmp3lame",
                    "-b:a", "48k", "-f", "mp3", "pipe:1", stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    env={name: os.environ[name] for name in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP")
                         if name in os.environ},
                )
                try:
                    mp3, _ = await asyncio.wait_for(process.communicate(), 25)
                finally:
                    if process.returncode is None:
                        try:
                            process.kill()
                        except ProcessLookupError:
                            pass
                        await process.wait()
            except OSError as error:
                raise VoiceError(503, "voice.converter_unavailable", "这台运行时无法启动语音格式转换组件") from error
            except (TimeoutError, asyncio.TimeoutError) as error:
                raise VoiceError(422, "voice.conversion_failed", "这段录音转换失败，请重试") from error
    if process.returncode != 0 or not mp3 or len(mp3) > _MAX_BYTES:
        raise VoiceError(422, "voice.conversion_failed", "这段录音转换失败，请重试")
    return mp3, "audio/mpeg"
