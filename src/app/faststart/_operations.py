from pathlib import Path
from typing import NamedTuple

from ._types import MediaAnalysis, MediaDescriptor, MediaSource


VIDEO_CODEC_SET = {"AVC", "HEVC", "AV1"}


class OperationPaths(NamedTuple):
    source: Path
    temporary: Path
    backup: Path
    final: Path


def analyze(source: MediaSource) -> MediaAnalysis:
    video = source["video"]
    width, height, fps = video["width"], video["height"], video["fps"]
    bitrate = video["bitrate_bps"]
    analysis: MediaAnalysis = {
        "compression_priority": "manual",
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
        if video["codec"] == "AVC" and bitrate is not None:
            # In the HEVC benchmark, 4 Mb/s caught 14 of 15 samples projected
            # to save at least 25%. At 6 Mb/s, 6 of 15 qualified and the library
            # review queue was nearly halved. Both cutoffs guide planning.
            if bitrate >= 6_000_000:
                analysis["compression_priority"] = "high"
            elif bitrate >= 4_000_000:
                analysis["compression_priority"] = "review"
            else:
                analysis["compression_priority"] = "none"

    duration = source["duration_seconds"]
    if duration and speed is not None:
        analysis["estimated_encode_minutes"] = round(duration * speed / 60)
    return analysis


def needs_processing(file_data: MediaDescriptor) -> bool:
    source = file_data["source"]
    actions = file_data["actions"]
    audio = source["audio"]
    return not (
        source["video"]["codec"] in VIDEO_CODEC_SET
        and source["container"] == "MPEG-4"
        and source["streamable"]
        and all(stream["codec"] == "AAC" for stream in audio)
        and set(actions["keep_audio"]) == {stream["index"] for stream in audio}
        and not actions["keep_subtitles"]
        and not actions["drop_title"]
        and not actions["compress_video"]
    )


def get_operation_paths(source: Path) -> OperationPaths:
    return OperationPaths(
        source=source,
        temporary=source.with_name(f"{source.stem}.tmp.mp4"),
        backup=source.with_name(f"{source.stem}.old{source.suffix}"),
        final=source.with_suffix(".mp4"),
    )
