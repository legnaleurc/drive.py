import mimetypes
import sys
from pathlib import Path


# These common video extensions are absent from Python's built-in table.
_VIDEO_MIME_TYPES = {
    ".flv": "video/x-flv",
    ".m4v": "video/mp4",
    ".mkv": "video/x-matroska",
    ".wmv": "video/x-ms-wmv",
}


def detect_mime(path: Path) -> str:
    if sys.platform == "win32":
        mime_type, _ = mimetypes.guess_file_type(path)
        return mime_type or _VIDEO_MIME_TYPES.get(
            path.suffix.lower(), "application/octet-stream"
        )

    import magic

    return magic.from_file(str(path), mime=True)  # type: ignore
