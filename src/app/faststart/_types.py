from typing import Literal, TypedDict


class AudioStream(TypedDict):
    index: int
    codec: str
    tags: dict[str, object] | None


class SubtitleStream(TypedDict):
    index: int
    tags: dict[str, object] | None


class VideoStream(TypedDict):
    codec: str
    width: int | None
    height: int | None
    fps: float | None
    bitrate_bps: int | None
    bit_depth: int | None
    chroma_subsampling: str | None


class MediaSource(TypedDict):
    container: str
    streamable: bool
    title: str | None
    duration_seconds: float | None
    size_bytes: int
    video: VideoStream
    audio: list[AudioStream]
    subtitles: list[SubtitleStream]


class MediaAnalysis(TypedDict):
    compression_priority: Literal["high", "review", "manual", "none"]
    estimated_encode_minutes: int | None


class MediaActions(TypedDict):
    compress_video: bool
    drop_title: bool
    keep_audio: list[int]
    keep_subtitles: list[int]


class MediaDescriptor(TypedDict):
    path: str
    source: MediaSource
    analysis: MediaAnalysis
    actions: MediaActions
