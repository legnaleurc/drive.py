import shlex
import sys
from pathlib import Path, PureWindowsPath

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

POWERSHELL_TRANSCODE_FUNCTION = """\
function Invoke-Transcode {
    param(
        [string]$SourcePath,
        [string]$TempPath,
        [string]$BackupPath,
        [string]$FinalPath,
        [string[]]$EncoderArguments
    )

    $hasSource = Test-Path -LiteralPath $SourcePath
    $hasTemp = Test-Path -LiteralPath $TempPath
    $hasBackup = Test-Path -LiteralPath $BackupPath
    $hasFinal = Test-Path -LiteralPath $FinalPath

    if ($hasBackup -and $hasFinal) {
        if ((($SourcePath -eq $FinalPath) -or !$hasSource) -and !$hasTemp) {
            return
        }
        throw "inconsistent transcode state: $SourcePath"
    }

    if ($hasBackup -and $hasTemp) {
        if (!$hasSource -and !$hasFinal) {
            Move-Item -LiteralPath $TempPath -Destination $FinalPath
            return
        }
        throw "inconsistent transcode state: $SourcePath"
    }

    if ($hasBackup -or (($SourcePath -ne $FinalPath) -and $hasFinal) -or !$hasSource) {
        throw "inconsistent transcode state: $SourcePath"
    }

    & ffmpeg.exe -nostdin -y -i $SourcePath @EncoderArguments -movflags @MP4_FLAGS@ $TempPath
    if ($LASTEXITCODE -ne 0) {
        throw "FFmpeg exited with code ${LASTEXITCODE}: $SourcePath"
    }
    Move-Item -LiteralPath $SourcePath -Destination $BackupPath
    Move-Item -LiteralPath $TempPath -Destination $FinalPath
}
"""


def _powershell_quote(value: str) -> str:
    for quote in ("'", "‘", "’", "‚", "‛"):
        value = value.replace(quote, quote * 2)
    return "'" + value + "'"


async def script(encoder: str = "svt-av1", shell: str = "posix") -> None:
    data = yaml.safe_load(sys.stdin)
    files: list[MediaDescriptor] = data["files"]
    files = [file_data for file_data in files if needs_processing(file_data)]

    powershell = shell == "powershell"
    path_type = PureWindowsPath if powershell else Path
    sources = [path_type(file_data["path"]) for file_data in files]
    if powershell:
        for path in sources:
            if path.root and not path.drive:
                raise ValueError(
                    f"PowerShell requires a Windows drive or UNC path for {path}"
                )

    print("$ErrorActionPreference = 'Stop'" if powershell else "set -e")
    if not files:
        return

    encode_options = ENCODER_OPTIONS[encoder]
    if encoder != "svt-av1" and any(_needs_video_encode(file) for file in files):
        print()
        check = [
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
            "NUL" if powershell else "-",
        ]
        message = f"AV1 encoder {encoder} could not initialize with this host's ffmpeg"
        if powershell:
            print("& ffmpeg.exe " + " ".join(map(_powershell_quote, check)))
            print("if ($LASTEXITCODE -ne 0) {")
            print(f"    throw {_powershell_quote(message)}")
            print("}")
        else:
            print(f"if ! ffmpeg {shlex.join(check)}; then")
            print(f"    echo {shlex.quote(message)} >&2")
            print("    exit 1")
            print("fi")

    print()
    template = (
        POWERSHELL_TRANSCODE_FUNCTION if powershell else TRANSCODE_FUNCTION_TEMPLATE
    )
    quote = _powershell_quote if powershell else shlex.quote
    print(template.replace("@MP4_FLAGS@", quote(MP4_FLAGS)))
    for file_data, source in zip(files, sources, strict=True):
        paths = [str(path) for path in get_operation_paths(source)]
        options = _build_ffmpeg_options(file_data, encode_options)
        if powershell:
            arguments = " ".join(map(quote, paths))
            ffmpeg_options = ", ".join(map(quote, options))
            print(f"Invoke-Transcode {arguments} @({ffmpeg_options})")
        else:
            print(shlex.join(["transcode", *paths, *options]))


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
