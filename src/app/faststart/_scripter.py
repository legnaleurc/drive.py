import shlex
import sys
from pathlib import Path, PureWindowsPath

import yaml

from ._operations import (
    VIDEO_CODEC_SET,
    WEBM_AUDIO_CODEC_SET,
    get_operation_paths,
    needs_processing,
    outputs_webm,
)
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
LIBAOM_PRESERVE_FORMAT = (
    "-c:v",
    "libaom-av1",
    "-crf",
    "32",
    "-b:v",
    "0",
    "-cpu-used",
    "6",
    "-pix_fmt",
    "+",
)
DECODERS = ("cpu", "amf", "d3d11va", "cuda", "vaapi")
MP4_OPTIONS = ("-movflags", "+faststart")

TRANSCODE_FUNCTION = """\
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

    ffmpeg -nostdin -y "$@" "$tmp"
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
        [string[]]$FFmpegArguments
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

    & ffmpeg.exe -nostdin -y @FFmpegArguments $TempPath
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


async def script(
    encoder: str = "svt-av1",
    shell: str = "posix",
    decoder: str = "cpu",
    device: str | None = None,
) -> None:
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

    jobs = []
    for file_data, source in zip(files, sources, strict=True):
        decode, encode, note = _video_encode_options(
            file_data, encoder, decoder, device, powershell
        )
        options = [
            *decode,
            "-i",
            str(source),
            *_build_ffmpeg_options(file_data, encode),
        ]
        jobs.append((get_operation_paths(source, file_data), options, note))

    print("$ErrorActionPreference = 'Stop'" if powershell else "set -e")
    if not jobs:
        return

    print()
    function = POWERSHELL_TRANSCODE_FUNCTION if powershell else TRANSCODE_FUNCTION
    quote = _powershell_quote if powershell else shlex.quote
    print(function)
    for operation_paths, options, note in jobs:
        if note:
            print(f"# {note}")
        paths = [str(path) for path in operation_paths]
        if powershell:
            arguments = " ".join(map(quote, paths))
            ffmpeg_options = ", ".join(map(quote, options))
            print(f"Invoke-Transcode {arguments} @({ffmpeg_options})")
        else:
            print(shlex.join(["transcode", *paths, *options]))


def _needs_video_encode(file_data: MediaDescriptor) -> bool:
    if outputs_webm(file_data):
        return False
    return (
        file_data["actions"]["compress_video"]
        or file_data["source"]["video"]["codec"] not in VIDEO_CODEC_SET
    )


def _video_encode_options(
    file_data: MediaDescriptor,
    encoder: str,
    decoder: str,
    device: str | None,
    powershell: bool,
) -> tuple[tuple[str, ...], tuple[str, ...], str | None]:
    if not _needs_video_encode(file_data):
        return (), ("-c:v", "copy"), None

    if encoder == "amf":
        video = file_data["source"]["video"]
        depth = video.get("bit_depth")
        chroma = video.get("chroma_subsampling")
        if chroma == "4:2:0" and depth == 10:
            return (
                (),
                (*ENCODER_OPTIONS["svt-av1"], "-pix_fmt", "yuv420p10le"),
                "AMF QVBR requires 8-bit input. Using CPU decode and 10-bit SVT-AV1.",
            )
        if chroma != "4:2:0" or depth != 8:
            return (
                (),
                LIBAOM_PRESERVE_FORMAT,
                "AMF QVBR requires known 8-bit 4:2:0 input. Using CPU decode and libaom.",
            )

    decode, device_options = _hardware_options(encoder, decoder, device, powershell)
    encode = ENCODER_OPTIONS[encoder] + device_options
    if encoder == "amf" and decoder == "cpu":
        # QVBR pre-analysis can hang with planar yuv420p input.
        # https://github.com/GPUOpen-LibrariesAndSDKs/AMF/issues/631
        encode += ("-vf", "format=nv12")
    return decode, encode, None


def _hardware_options(
    encoder: str, decoder: str, device: str | None, powershell: bool
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if device is not None and decoder != "vaapi":
        if not device.isascii() or not device.isdecimal():
            raise ValueError("--device must be a nonnegative GPU index")

    if decoder == "amf":
        if encoder != "amf":
            raise ValueError("AMF decoding requires the AMF encoder")
        if powershell:
            init = (
                "-init_hw_device",
                f"d3d11va=faststart:{device or '0'}",
                "-init_hw_device",
                "amf=amf@faststart",
            )
        else:
            if device is not None:
                raise ValueError("--device for native AMF decoding requires Windows")
            init = ("-init_hw_device", "amf=amf")
        # The strict pixel format rejects software frames if decoding falls back.
        return (
            "-xerror",
            *init,
            "-hwaccel",
            "amf",
            "-hwaccel_device",
            "amf",
            "-hwaccel_output_format",
            "amf",
        ), ("-pix_fmt", "+amf")

    if decoder == "cpu":
        if device is None:
            return (), ()
        if encoder == "nvenc":
            return (), ("-gpu", device)
        if encoder == "amf" and powershell:
            return (
                "-init_hw_device",
                f"d3d11va=faststart:{device}",
                "-init_hw_device",
                "amf=amf@faststart",
                "-filter_hw_device",
                "amf",
            ), ()
        raise ValueError("--device with CPU decoding requires NVENC or Windows AMF")

    if decoder == "vaapi":
        if encoder != "svt-av1":
            raise ValueError("VAAPI decoding is supported with SVT-AV1")
        options = ("-xerror", "-hwaccel", "vaapi")
        if device is not None:
            options += ("-hwaccel_device", device)
        return options, ()

    if decoder == "d3d11va" and encoder != "svt-av1":
        raise ValueError("D3D11VA decoding requires SVT-AV1. For AMF, use amf or cpu.")
    if decoder == "cuda" and encoder not in ("svt-av1", "nvenc"):
        raise ValueError("CUDA decoding supports SVT-AV1 or NVENC")

    options = (
        "-xerror",
        "-init_hw_device",
        f"{decoder}=faststart:{device or '0'}",
        "-hwaccel",
        decoder,
        "-hwaccel_device",
        "faststart",
    )
    if encoder == "nvenc":
        options += ("-hwaccel_output_format", "cuda")
    return options, ()


def _build_ffmpeg_options(
    file_data: MediaDescriptor, encode_options: tuple[str, ...]
) -> list[str]:
    source = file_data["source"]
    actions = file_data["actions"]
    video_cmd = ["-map", "0:v:0", *encode_options]
    webm = outputs_webm(file_data)
    audio_cmd = _get_audio_cmd(source["audio"], actions["keep_audio"], webm)
    subtitle_cmd = [
        option
        for stream in source["subtitles"]
        if stream["index"] in actions["keep_subtitles"]
        for option in ("-map", f"0:s:{stream['index']}")
    ]
    title_cmd = _get_title_cmd(actions["drop_title"])

    container_cmd = [] if webm else [*MP4_OPTIONS]

    return video_cmd + audio_cmd + subtitle_cmd + title_cmd + container_cmd


def _get_audio_cmd(
    audios: list[AudioStream], keep_audio: list[int], webm: bool
) -> list[str]:
    copy_codecs = WEBM_AUDIO_CODEC_SET if webm else {"AAC"}
    encoder = "libopus" if webm else "aac"
    rv: list[str] = []
    selected = [stream for stream in audios if stream["index"] in keep_audio]
    for output_index, audio in enumerate(selected):
        codec = "copy" if audio["codec"] in copy_codecs else encoder
        rv += ["-map", f"0:a:{audio['index']}", f"-c:a:{output_index}", codec]
    return rv


def _get_title_cmd(drop_title: bool) -> list[str]:
    if drop_title:
        return ["-metadata", "title="]
    return []
