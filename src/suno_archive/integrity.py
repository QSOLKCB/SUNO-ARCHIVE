"""Byte identity, durable publication and local filesystem checks."""
import hashlib
import os
import re
import stat
from pathlib import Path

CHUNK = 1024 * 1024
DIGEST = re.compile(r"[0-9a-f]{64}")

def regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except FileNotFoundError:
        return False

def directory(path: Path) -> bool:
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except FileNotFoundError:
        return False

def open_regular(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not a regular file: " + str(path))
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise

def hash_file(path: Path) -> tuple[str, int]:
    with open_regular(path) as stream:
        h = hashlib.sha256()
        size = 0
        while chunk := stream.read(CHUNK):
            h.update(chunk)
            size += len(chunk)
        return h.hexdigest(), size

def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def object_path(root: Path, digest: str) -> Path:
    if not DIGEST.fullmatch(digest):
        raise ValueError("invalid object digest")
    return root / "objects" / "sha256" / digest[:2] / digest
