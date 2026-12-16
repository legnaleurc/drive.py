from pathlib import Path
from typing import NamedTuple

from ._types import MediaAnalysis, MediaDescriptor, MediaSource


VIDEO_CODEC_SET = {"AVC", "HEVC"}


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

    # Representative timings from the read-only Star library benchmark on the
    # reference machine (Ryzen 7 7800X3D, x265 CRF 21 / medium). Each rate is
    # wall-clock seconds per source second for two five-second clips per file.
    # Measured ranges were 1.74–2.74 for 4K30 and 0.40–0.66 for 1080p30.
    # 1080p60 ranged from 0.78–0.96, and the single 4K60 sample took 4.57.
    # The 720p30, 720p60, and SD30 rates each come from one sampled file.
    if width >= 3500 or height >= 2000:
        standard_speed, high_speed = 2.24, 4.57
    elif width >= 1850 or height >= 1000:
        standard_speed, high_speed = 0.53, 0.84
        if video["codec"] == "AVC" and bitrate is not None:
            # In existing benchmarks, 4 Mb/s caught 14 of 15 samples projected
            # to save at least 25%. At 6 Mb/s, 6 of 15 qualified and the library
            # review queue was nearly halved. Both cutoffs guide review only.
            if bitrate >= 6_000_000:
                analysis["compression_priority"] = "high"
            elif bitrate >= 4_000_000:
                analysis["compression_priority"] = "review"
            else:
                analysis["compression_priority"] = "none"
    elif width >= 1200 or height >= 650:
        standard_speed, high_speed = 0.30, 0.56
    else:
        standard_speed, high_speed = 0.17, None

    duration = source["duration_seconds"]
    if fps and duration:
        speed = high_speed if fps > 40 else standard_speed
        if speed is not None:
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
