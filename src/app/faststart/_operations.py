from pathlib import PurePath
from typing import NamedTuple

from ._types import MediaAnalysis, MediaDescriptor, MediaSource


VIDEO_CODEC_SET = {"AVC", "HEVC", "AV1"}
WEBM_VIDEO_CODEC_SET = {"VP8", "VP9"}
WEBM_AUDIO_CODEC_SET = {"Opus", "Vorbis"}


class OperationPaths[PathType: PurePath](NamedTuple):
    source: PathType
    temporary: PathType
    backup: PathType
    final: PathType


def analyze(source: MediaSource) -> MediaAnalysis:
    video = source["video"]
    width, height, fps = video["width"], video["height"], video["fps"]
    bitrate = video["bitrate_bps"]
    can_review_compression = source["container"] == "MPEG-4" and video["codec"] == "AVC"
    analysis: MediaAnalysis = {
        "compression_priority": "manual" if can_review_compression else "none",
        "estimated_encode_minutes": None,
    }
    if not width or not height:
        return analysis

    # Wall-clock seconds per source second on the Ryzen 7 7800X3D, using
    # SVT-AV1 preset 6 / CRF 32 on two five-second clips per file. The tested
    # groups averaged 0.87 for 1080p30, 1.19 for 1080p60, and 3.51 for 4K60.
    speed = None
    if width >= 3500 or height >= 2000:
        if fps and fps > 40:
            speed = 3.51
    elif width >= 1850 or height >= 1000:
        if fps:
            speed = 1.19 if fps > 40 else 0.87
        if can_review_compression and bitrate is not None:
            # In the AV1 benchmark, the 3.74 Mb/s sample projected 67% savings,
            # while the 3.39 Mb/s sample projected 25%. Lowering review to
            # 3.5 Mb/s added seven files to the 148-file inventory's queue.
            # Keep 6 Mb/s for automatic selection: 5.5 Mb/s would raise the
            # automatic queue from six files to 96 in that inventory.
            if bitrate >= 6_000_000:
                analysis["compression_priority"] = "high"
            elif bitrate >= 3_500_000:
                analysis["compression_priority"] = "review"
            else:
                analysis["compression_priority"] = "none"

    duration = source["duration_seconds"]
    if duration and speed is not None:
        analysis["estimated_encode_minutes"] = round(duration * speed / 60)
    return analysis


def _prefers_webm(video_codec: str, audio_codecs: set[str]) -> bool:
    if video_codec == "AV1":
        # AV1 fits both containers, so use WebM only when it avoids an audio encode.
        return bool(audio_codecs) and audio_codecs <= WEBM_AUDIO_CODEC_SET
    return video_codec in WEBM_VIDEO_CODEC_SET


def is_compatible_webm(source: MediaSource) -> bool:
    audio_codecs = {stream["codec"] for stream in source["audio"]}
    return (
        source["container"] == "WebM"
        and _prefers_webm(source["video"]["codec"], audio_codecs)
        and audio_codecs <= WEBM_AUDIO_CODEC_SET
    )


def outputs_webm(file_data: MediaDescriptor) -> bool:
    source = file_data["source"]
    actions = file_data["actions"]
    kept_audio_codecs = {
        stream["codec"]
        for stream in source["audio"]
        if stream["index"] in actions["keep_audio"]
    }
    return (
        source["container"] != "MPEG-4"
        and _prefers_webm(source["video"]["codec"], kept_audio_codecs)
        and not actions["compress_video"]
    )


def needs_processing(file_data: MediaDescriptor) -> bool:
    source = file_data["source"]
    actions = file_data["actions"]
    audio = source["audio"]
    compatible_mp4 = (
        source["video"]["codec"] in VIDEO_CODEC_SET
        and source["container"] == "MPEG-4"
        and source["streamable"]
        and all(stream["codec"] == "AAC" for stream in audio)
    )
    return not (
        (compatible_mp4 or is_compatible_webm(source))
        and set(actions["keep_audio"]) == {stream["index"] for stream in audio}
        and not actions["keep_subtitles"]
        and not actions["drop_title"]
        and not actions["compress_video"]
    )


def get_operation_paths[PathType: PurePath](
    source: PathType, file_data: MediaDescriptor
) -> OperationPaths[PathType]:
    suffix = ".webm" if outputs_webm(file_data) else ".mp4"
    return OperationPaths(
        source=source,
        temporary=source.with_name(f"{source.stem}.tmp{suffix}"),
        backup=source.with_name(f"{source.stem}.old{source.suffix}"),
        final=source.with_suffix(suffix),
    )
