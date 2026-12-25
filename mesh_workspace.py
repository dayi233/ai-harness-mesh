"""Mission-local directory references and write scope validation.

Mounts describe directories visible to the host. They do not create bind mounts
or make an arbitrary third-party client enforce a filesystem sandbox.
"""
from __future__ import annotations

import os
from pathlib import Path


def _expand_short_path(path: Path) -> Path:
    """Expand Windows 8.3 short path components without dereferencing symlinks."""
    if os.name != "nt":
        return path
    raw = str(path)
    try:
        import ctypes
        func = ctypes.windll.kernel32.GetLongPathNameW
        func.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
        func.restype = ctypes.c_uint32
        needed = func(raw, None, 0)
        if not needed:
            return path
        buf = ctypes.create_unicode_buffer(needed)
        written = func(raw, buf, needed)
        if 0 < written < needed:
            return Path(buf.value)
    except Exception:
        pass
    return path


def _directory(value: str) -> Path:
    if not isinstance(value, str) or not value.strip() or any(ord(ch) < 32 for ch in value):
        raise ValueError("目录路径不能为空或含有控制字符")
    stripped = value.strip()
    if stripped.startswith("\\\\") or stripped.startswith("//"):
        raise ValueError("挂载目录必须为本机路径，不允许使用网络共享 UNC 路径")
    path = Path(stripped)
    if not path.is_absolute():
        raise ValueError("请选择已有目录的绝对路径")
    try:
        result = path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError("无法访问目录，请核对路径和权限") from exc
    if not result.is_dir():
        raise ValueError("挂载与授权路径必须为已存在的目录")
    return result


def normalize_mounts(rows) -> list[dict[str, str]]:
    """Resolve user input at mission creation. Unspecified access defaults to RO."""
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise ValueError("挂载目录必须是列表")
    result = []
    roots = []
    for row in rows:
        if not isinstance(row, dict) or row.get("mode", "RO") not in ("RO", "RW"):
            raise ValueError("目录模式仅支持 RO 或 RW")
        path = _directory(row.get("path"))
        if any(path.is_relative_to(root) or root.is_relative_to(path) for root in roots):
            raise ValueError("挂载目录不能重复或相互嵌套，请分别选择独立目录")
        roots.append(path)
        result.append({"path": str(path), "mode": row.get("mode", "RO")})
    return result


def validate_write_paths(mounts, paths, *, grants=None) -> list[str]:
    """Check the intersection of mounted RW directories and signed grants."""
    if mounts is None or mounts == []:
        if grants is None:
            return paths
        if not isinstance(paths, list):
            raise ValueError("授权写入目录必须是列表")
        signed = [_directory(value) for value in grants]
        result = []
        for value in paths:
            path = _directory(value)
            if not any(path.is_relative_to(root) for root in signed):
                raise ValueError("写入目录必须位于已签发的授权范围内")
            if str(path) not in result:
                result.append(str(path))
        return result
    rows = normalize_mounts(mounts)
    if any(_expand_short_path(Path(item["path"])) != Path(row["path"]) for item, row in zip(mounts, rows)):
        raise ValueError("挂载目录已变化，请重新确认任务范围")
    if not isinstance(paths, list):
        raise ValueError("授权写入目录必须是列表")
    roots = [Path(row["path"]) for row in rows if row["mode"] == "RW"]
    if grants is not None:
        signed = []
        for value in grants:
            directory = _directory(value)
            if directory != _expand_short_path(Path(value)) or not any(directory.is_relative_to(root) for root in roots):
                raise ValueError("已签发的授权目录已变化，请重新核对章程")
            signed.append(directory)
        roots = signed
    result = []
    for value in paths:
        path = _directory(value)
        if not any(path.is_relative_to(root) for root in roots):
            raise ValueError("写入目录必须位于 RW 挂载和相应成员的授权范围内")
        if str(path) not in result:
            result.append(str(path))
    return result


def mount_context(rows) -> str:
    if not rows:
        return ""
    lines = ["任务挂载目录（RO 只读；RW 仅为候选，实际写入须经章程授权并服从本轮权限）："]
    for row in normalize_mounts(rows):
        lines.append(f"- [{row['mode']}] {row['path']}")
    return "\n".join(lines)
