import sys
from collections.abc import Iterator
from pathlib import Path

import yaml
from pymediainfo import MediaInfo, Track

from .._mime import detect_mime
from ._operations import analyze, is_compatible_webm
from ._types import AudioStream, MediaDescriptor, MediaSource, SubtitleStream


async def scan(root_path: Path) -> None:
    files: list[MediaDescriptor] = []
    for file_path in _walk(root_path):
        source = _transform(file_path)
        analysis = analyze(source)
        files.append(
            {
                "path": str(file_path),
                "source": source,
                "analysis": analysis,
                "actions": {
                    "compress_video": analysis["compression_priority"] == "high",
                    "drop_title": source["title"] is not None
                    and not is_compatible_webm(source),
                    "keep_audio": [stream["index"] for stream in source["audio"]],
                    "keep_subtitles": [],
                },
            }
        )

    data: dict[str, object] = {"root": str(root_path), "files": files}
    yaml.safe_dump(
        data,
        sys.stdout,
        encoding="utf-8",
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
    )


def _walk(root_path: Path) -> Iterator[Path]:
    for root, _, files in root_path.walk():
        for file_ in files:
            file_path = root / file_

            if _is_generated_file(file_path) or not _is_video(file_path):
                continue

            yield file_path


def _is_generated_file(file_path: Path) -> bool:
    return file_path.stem.endswith(".old") or file_path.name.endswith(
        (".tmp.mp4", ".tmp.webm")
    )


def _is_video(file_path: Path) -> bool:
    return detect_mime(file_path).startswith("video/")


def _get_tags(track: Track) -> dict[str, object] | None:
    language = getattr(track, "language", None)
    if language is None:
        return None
    return {"language": language}


def _positive_int(value: object) -> int | None:
    if isinstance(value, (str, int, float)):
        try:
            number = int(value)
        except (ValueError, OverflowError):
            return None
        if number > 0:
            return number
    return None


def _frame_rate(track: Track) -> float | None:
    try:
        rate = float(track.frame_rate)
    except (TypeError, ValueError):
        return None
    return rate if 0 < rate < float("inf") else None


def _transform(file_path: Path) -> MediaSource:
    media_info = MediaInfo.parse(
        file_path,
        mediainfo_options={"File_TestContinuousFileNames": "0"},
        output=None,
    )

    general = media_info.general_tracks[0]
    video = media_info.video_tracks[0] if media_info.video_tracks else None
    video_duration = _positive_int(video.duration) if video else None
    duration = _positive_int(general.duration) or video_duration
    bitrate = _positive_int(video.bit_rate) if video else None
    if video and bitrate is None and video_duration:
        stream_size = _positive_int(video.stream_size)
        if stream_size:
            bitrate = round(stream_size * 8000 / video_duration)

    audio: list[AudioStream] = [
        {"index": i, "codec": t.format, "tags": _get_tags(t)}
        for i, t in enumerate(media_info.audio_tracks)
    ]
    subtitles: list[SubtitleStream] = [
        {"index": i, "tags": _get_tags(t)} for i, t in enumerate(media_info.text_tracks)
    ]

    return {
        "container": general.format,
        "streamable": general.isstreamable == "Yes",
        "title": getattr(general, "title", None),
        "duration_seconds": duration / 1000 if duration else None,
        "size_bytes": file_path.stat().st_size,
        "video": {
            "codec": video.format if video else "",
            "width": _positive_int(video.width) if video else None,
            "height": _positive_int(video.height) if video else None,
            "fps": _frame_rate(video) if video else None,
            "bitrate_bps": bitrate,
            "bit_depth": _positive_int(video.bit_depth) if video else None,
            "chroma_subsampling": video.chroma_subsampling if video else None,
        },
        "audio": audio,
        "subtitles": subtitles,
    }
