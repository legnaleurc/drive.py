import sys
from pathlib import Path

import yaml

from ._operations import get_operation_paths, needs_processing
from ._types import MediaDescriptor


async def revert() -> None:
    data = yaml.safe_load(sys.stdin)
    files: list[MediaDescriptor] = data["files"]

    for file_data in files:
        if not needs_processing(file_data):
            continue

        paths = get_operation_paths(Path(file_data["path"]), file_data)
        if not paths.backup.exists(follow_symlinks=False):
            continue
        if not paths.backup.is_file() and not paths.backup.is_symlink():
            raise RuntimeError(f"invalid backup file: {paths.backup}")
        if paths.source != paths.final and paths.source.exists(follow_symlinks=False):
            raise RuntimeError(f"source already exists: {paths.source}")

        outputs = [
            path
            for path in (paths.final, paths.temporary)
            if path.exists(follow_symlinks=False)
        ]
        if len(outputs) > 1 or any(
            path.is_symlink() or not path.is_file() for path in outputs
        ):
            raise RuntimeError(f"inconsistent transcode state: {paths.source}")

        # Keep the backup available for a retry until output removal succeeds.
        paths.temporary.unlink(missing_ok=True)
        if paths.source == paths.final:
            paths.backup.replace(paths.source)
        else:
            paths.final.unlink(missing_ok=True)
            paths.backup.rename(paths.source)
        print(f"restored {paths.source}")
