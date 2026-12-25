# -*- coding: utf-8 -*-
"""Safe local file writes for Windows ACLs that allow modify but deny replace/delete.

Windows lets a non-admin user overwrite an existing file's contents (Write data) while
denying ``os.replace`` because replacing a file requires DELETE on the target and/or
Delete-child permission on the parent directory.  This module keeps the fast atomic
write path and transparently falls back to a verified in-place rewrite for that case.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Tuple


class LocalStorageError(OSError):
    """A local disk/permission failure that must not be mistaken for a VPN error."""


def is_access_denied_error(exc: BaseException) -> bool:
    if isinstance(exc, PermissionError):
        return True
    if getattr(exc, "errno", None) in (13,):
        return True
    if getattr(exc, "winerror", None) in (5,):
        return True
    msg = str(exc).lower()
    return "access is denied" in msg or "winerror 5" in msg


def is_local_storage_error(exc: BaseException) -> bool:
    """Return True for local filesystem/permission/disk failures, not network/VPN errors."""
    if isinstance(exc, LocalStorageError):
        return True
    if isinstance(exc, (PermissionError, FileNotFoundError, IsADirectoryError, NotADirectoryError)):
        return True
    if isinstance(exc, OSError):
        winerror = getattr(exc, "winerror", None)
        if winerror in (5, 32, 33, 39, 112, 122):
            return True
        if getattr(exc, "errno", None) in (13, 28, 30, 36, 122):
            return True
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "access is denied",
            "permission denied",
            "winerror 5",
            "winerror 32",
            "no space left on device",
            "disk full",
            "read-only file system",
        )
    )


def _write_in_place(path: Path, data: bytes) -> None:
    """Rewrite an existing file without changing its ACL/owner.

    The old bytes are kept in memory so a partial failure can be rolled back before
    re-raising the original OS error.
    """
    old_data = path.read_bytes() if path.is_file() else None
    try:
        mode = "r+b" if old_data is not None else "wb"
        with open(path, mode) as f:
            f.seek(0)
            f.write(data)
            f.truncate()
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        if old_data is not None:
            try:
                with open(path, "r+b") as f:
                    f.seek(0)
                    f.write(old_data)
                    f.truncate()
                    f.flush()
                    os.fsync(f.fileno())
            except Exception:
                pass
        raise


def safe_atomic_write_bytes(path: os.PathLike[str] | str, data: bytes) -> str:
    """Write bytes atomically; fall back to in-place rewrite on Access Denied.

    Returns ``\"replace\"`` for the normal atomic path or ``\"in_place\"`` when the
    existing file's ACL denied replacement.  Raises the real storage error if both
    paths fail.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = bytes(data)
    tmp_path = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=str(target.parent),
        )
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.replace(str(tmp_path), str(target))
            tmp_path = None
            return "replace"
        except OSError as exc:
            if not is_access_denied_error(exc) or not target.is_file():
                raise
            _write_in_place(target, payload)
            return "in_place"
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


def safe_atomic_write_text(
    path: os.PathLike[str] | str,
    text: str,
    *,
    encoding: str = "utf-8",
    newline: str | None = None,
) -> str:
    data = str(text).encode(encoding)
    if newline is not None:
        data = data.replace(b"\r\n", b"\n").replace(b"\n", newline.encode(encoding))
    return safe_atomic_write_bytes(path, data)


def safe_atomic_write_json(
    path: os.PathLike[str] | str,
    data: Any,
    *,
    ensure_ascii: bool = False,
    indent: int = 2,
) -> str:
    text = json.dumps(data, ensure_ascii=ensure_ascii, indent=indent)
    return safe_atomic_write_text(path, text, encoding="utf-8")


def preflight_writable_file(path: os.PathLike[str] | str) -> Tuple[bool, str]:
    """Verify the real write path for *path* without losing/altering its content.

    Existing files are rewritten with their exact current bytes through the same
    atomic-or-in-place mechanism used by save functions.  Missing files are created
    with ``{}`` so callers can use this for JSON state/config files.
    """
    target = Path(path)
    try:
        if target.is_file():
            current = target.read_bytes()
            safe_atomic_write_bytes(target, current)
        else:
            safe_atomic_write_bytes(target, b"{}")
        return True, ""
    except Exception as exc:
        return False, str(exc)
