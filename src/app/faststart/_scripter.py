import shlex
import sys
from pathlib import Path

import yaml

from ._operations import VIDEO_CODEC_SET, get_operation_paths, needs_processing
from ._types import AudioStream, MediaDescriptor


H264_PRESET = "veryslow"
H264_CRF = "18"
HEVC_PRESET = "medium"
HEVC_CRF = "21"
MP4_FLAGS = "+faststart"

TRANSCODE_FUNCTION_TEMPLATE = """\
transcode() {
    src=$1
    tmp=$2
    old=$3
    final=$4
    shift 4

    if [ -e "$old" ] && [ -e "$final" ]; then
        if { [ "$src" = "$final" ] || [ ! -e "$src" ]; } && [ ! -e "$tmp" ]; then
            return 0
        fi
        echo "inconsistent transcode state: $src" >&2
        return 1
    fi

    if [ -e "$old" ] && [ -e "$tmp" ]; then
        if [ ! -e "$src" ] && [ ! -e "$final" ]; then
            mv -- "$tmp" "$final"
            return 0
        fi
        echo "inconsistent transcode state: $src" >&2
        return 1
    fi

    if [ -e "$old" ] || { [ "$src" != "$final" ] && [ -e "$final" ]; }; then
        echo "inconsistent transcode state: $src" >&2
        return 1
    fi

    if [ ! -e "$src" ]; then
        echo "inconsistent transcode state: $src" >&2
        return 1
    fi

    ffmpeg -nostdin -y -i "$src" "$@" -movflags @MP4_FLAGS@ "$tmp"
    mv -- "$src" "$old"
    mv -- "$tmp" "$final"
}
"""


async def script() -> None:
    data = yaml.safe_load(sys.stdin)
    files: list[MediaDescriptor] = data["files"]
    files = [file_data for file_data in files if needs_processing(file_data)]

    print("set -e")
    if not files:
        return

    print()
    print(TRANSCODE_FUNCTION_TEMPLATE.replace("@MP4_FLAGS@", shlex.quote(MP4_FLAGS)))
    for file_data in files:
        paths = get_operation_paths(Path(file_data["path"]))
        cmd = [
            "transcode",
            str(paths.source),
            str(paths.temporary),
            str(paths.backup),
            str(paths.final),
            *_build_ffmpeg_options(file_data),
        ]
        print(shlex.join(cmd))


def _build_ffmpeg_options(file_data: MediaDescriptor) -> list[str]:
    source = file_data["source"]
    actions = file_data["actions"]
    video_cmd = _get_video_cmd(source["video"]["codec"], actions["compress_video"])
    audio_cmd = _get_audio_cmd(source["audio"], actions["keep_audio"])
    subtitle_cmd = [
        option
        for stream in source["subtitles"]
        if stream["index"] in actions["keep_subtitles"]
        for option in ("-map", f"0:s:{stream['index']}")
    ]
    title_cmd = _get_title_cmd(actions["drop_title"])

    return video_cmd + audio_cmd + subtitle_cmd + title_cmd


def _get_video_cmd(video_codec: str, compress_video: bool) -> list[str]:
    mapping = ["-map", "0:v:0"]
    if compress_video:
        return mapping + [
            "-c:v",
            "libx265",
            "-crf",
            HEVC_CRF,
            "-preset",
            HEVC_PRESET,
            "-tag:v",
            "hvc1",
        ]
    if video_codec in VIDEO_CODEC_SET:
        return mapping + ["-c:v", "copy"]
    return mapping + ["-c:v", "libx264", "-crf", H264_CRF, "-preset", H264_PRESET]


def _get_audio_cmd(audios: list[AudioStream], keep_audio: list[int]) -> list[str]:
    rv: list[str] = []
    selected = [stream for stream in audios if stream["index"] in keep_audio]
    for output_index, audio in enumerate(selected):
        codec = "copy" if audio["codec"] == "AAC" else "aac"
        rv += ["-map", f"0:a:{audio['index']}", f"-c:a:{output_index}", codec]
    return rv


def _get_title_cmd(drop_title: bool) -> list[str]:
    if drop_title:
        return ["-metadata", "title="]
    return []
