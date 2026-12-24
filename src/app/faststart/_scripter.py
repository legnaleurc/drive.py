import shlex
import sys
from pathlib import Path

import yaml

from ._operations import VIDEO_CODEC_SET, get_operation_paths, needs_processing
from ._types import AudioStream, MediaDescriptor


ENCODER_OPTIONS = {
    "svt-av1": ("-c:v", "libsvtav1", "-crf", "32", "-preset", "6"),
    # QVBR 23 is AMD's documented starting point. NVENC CQ is its own scale.
    "amf": (
        "-c:v",
        "av1_amf",
        "-quality",
        "quality",
        "-rc",
        "qvbr",
        "-qvbr_quality_level",
        "23",
    ),
    "nvenc": (
        "-c:v",
        "av1_nvenc",
        "-preset",
        "p6",
        "-tune",
        "hq",
        "-rc",
        "vbr",
        "-cq",
        "32",
        "-b:v",
        "0",
    ),
}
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


async def script(encoder: str = "svt-av1") -> None:
    data = yaml.safe_load(sys.stdin)
    files: list[MediaDescriptor] = data["files"]
    files = [file_data for file_data in files if needs_processing(file_data)]

    print("set -e")
    if not files:
        return

    encode_options = ENCODER_OPTIONS[encoder]
    if encoder != "svt-av1" and any(_needs_video_encode(file) for file in files):
        print()
        check = [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x192:rate=30",
            "-frames:v",
            "1",
            *encode_options,
            "-f",
            "null",
            "-",
        ]
        print(f"if ! {shlex.join(check)}; then")
        message = f"AV1 encoder {encoder} could not initialize with this host's ffmpeg"
        print(f"    echo {shlex.quote(message)} >&2")
        print("    exit 1")
        print("fi")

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
            *_build_ffmpeg_options(file_data, encode_options),
        ]
        print(shlex.join(cmd))


def _needs_video_encode(file_data: MediaDescriptor) -> bool:
    return (
        file_data["actions"]["compress_video"]
        or file_data["source"]["video"]["codec"] not in VIDEO_CODEC_SET
    )


def _build_ffmpeg_options(
    file_data: MediaDescriptor, encode_options: tuple[str, ...]
) -> list[str]:
    source = file_data["source"]
    actions = file_data["actions"]
    video_cmd = ["-map", "0:v:0"]
    video_cmd.extend(
        encode_options if _needs_video_encode(file_data) else ("-c:v", "copy")
    )
    audio_cmd = _get_audio_cmd(source["audio"], actions["keep_audio"])
    subtitle_cmd = [
        option
        for stream in source["subtitles"]
        if stream["index"] in actions["keep_subtitles"]
        for option in ("-map", f"0:s:{stream['index']}")
    ]
    title_cmd = _get_title_cmd(actions["drop_title"])

    return video_cmd + audio_cmd + subtitle_cmd + title_cmd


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
