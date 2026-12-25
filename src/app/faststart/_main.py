import sys
from argparse import ArgumentParser
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal

from ._cleanup import cleanup
from ._revert import revert
from ._scanner import scan
from ._scripter import DECODERS, ENCODER_OPTIONS, script


async def main(args: list[str]) -> int:
    action = _parse_args(args)
    try:
        await action()
    except Exception as e:
        print(e, file=sys.stderr)
        return 1
    return 0


def _parse_args(args: list[str]) -> Callable[[], Awaitable[None]]:
    parser = ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    scan_parser = subparsers.add_parser("scan", help="Scan a given path")
    scan_parser.add_argument("path", help="Path to scan")

    script_parser = subparsers.add_parser(
        "script", help="Generate script to stdout from stdin"
    )
    script_parser.add_argument(
        "--encoder",
        choices=ENCODER_OPTIONS,
        default="svt-av1",
        help="AV1 encoder on the host running the generated script (default: svt-av1)",
    )
    script_parser.add_argument(
        "--shell",
        choices=("posix", "powershell"),
        default="posix",
        help="Shell on the execution host (default: posix)",
    )
    script_parser.add_argument(
        "--decoder",
        choices=DECODERS,
        default="cpu",
        help="Video decoder on the execution host (default: cpu)",
    )
    script_parser.add_argument(
        "--device",
        help="GPU index for D3D11, AMF or CUDA/NVENC, or VAAPI render device path",
    )

    subparsers.add_parser("cleanup", help="Remove old files from stdin manifest")
    subparsers.add_parser("revert", help="Restore old files from stdin manifest")

    kwargs = parser.parse_args(args)
    command: Literal["scan", "script", "cleanup", "revert"] = kwargs.command
    match command:
        case "scan":
            path: str = kwargs.path
            return lambda: scan(Path(path))
        case "script":
            return lambda: script(
                kwargs.encoder, kwargs.shell, kwargs.decoder, kwargs.device
            )
        case "cleanup":
            return lambda: cleanup()
        case "revert":
            return lambda: revert()
