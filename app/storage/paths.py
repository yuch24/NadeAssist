"""路径与文件安全工具。

要点（文档 8.1 / 13.1）：
* 用户数据放 ``%LOCALAPPDATA%/NadeAssist/``，不随升级覆盖。
* 数据库里只存**相对资产根路径**，绝不存临时绝对路径。
* 所有落盘文件名走 UUID + 安全文件名，拒绝路径穿越。
* 写入使用 ``.part`` 临时文件 + ``os.replace`` 原子提交。
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import unicodedata
from pathlib import Path

from ..domain.errors import DiskSpaceError, InvalidInputError
from ..version import USER_DATA_DIRNAME

_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

_UNSAFE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def user_data_dir() -> Path:
    """返回用户数据根目录（不自动创建）。"""
    override = os.environ.get("NADEASSIST_DATA_DIR")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if base:
        return Path(base) / USER_DATA_DIRNAME
    return Path.home() / f".{USER_DATA_DIRNAME.lower()}"


def is_writable_dir(path: Path) -> bool:
    """实际试写一个临时文件来判断可写，而不是只看权限位。"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".nadeassist-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def resolve_data_dir(explicit: Path | None = None) -> tuple[Path, str]:
    """选出可写的数据目录。

    返回 ``(目录, 警告文本)``。警告非空说明默认位置不可写、已回退，
    界面会明确提示，避免用户以为数据写到了预期位置。
    """
    if explicit is not None:
        explicit = Path(explicit)
        if is_writable_dir(explicit):
            return explicit, ""
        raise OSError(f"指定的数据目录不可写：{explicit}")

    preferred = user_data_dir()
    if is_writable_dir(preferred):
        return preferred, ""

    import tempfile

    fallbacks = [
        Path(tempfile.gettempdir()) / USER_DATA_DIRNAME,
        Path.cwd() / f".{USER_DATA_DIRNAME.lower()}-data",
        Path.home() / f".{USER_DATA_DIRNAME.lower()}-data",
    ]
    for candidate in fallbacks:
        if candidate == preferred:
            continue
        if is_writable_dir(candidate):
            warning = (
                f"默认数据目录不可写（{preferred}），已回退到 {candidate}。"
                "可用环境变量 NADEASSIST_DATA_DIR 指定位置。"
            )
            return candidate, warning
    raise OSError(f"找不到可写的数据目录，已尝试：{preferred} 及备用位置")

def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def safe_filename(name: str, *, fallback: str = "file", max_length: int = 80) -> str:
    """把任意标题/文件名收敛成安全的 Windows 文件名主干。"""
    text = unicodedata.normalize("NFKC", str(name or "")).strip()
    text = _UNSAFE_CHARS.sub("_", text)
    text = text.strip(" .")
    text = re.sub(r"\s+", "_", text)
    if not text:
        text = fallback
    if text.split(".")[0].upper() in _WINDOWS_RESERVED:
        text = f"_{text}"
    if len(text) > max_length:
        text = text[:max_length].rstrip(" ._")
    return text or fallback


def is_within(child: Path, parent: Path) -> bool:
    """判断 child 是否位于 parent 之内（解析符号链接后比较）。"""
    try:
        child_r = child.resolve()
        parent_r = parent.resolve()
    except OSError:
        return False
    if child_r == parent_r:
        return True
    try:
        child_r.relative_to(parent_r)
        return True
    except ValueError:
        return False


def resolve_relative(root: Path, relative: str) -> Path:
    """把数据库里的相对路径还原为绝对路径，并阻断路径穿越。"""
    rel = str(relative or "").replace("\\", "/").strip()
    if not rel:
        raise InvalidInputError("资产路径为空")
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        raise InvalidInputError("资产路径必须是相对路径", detail=rel)
    candidate = (root / rel).resolve()
    if not is_within(candidate, root):
        raise InvalidInputError("资产路径越界，已拒绝访问", detail=rel)
    return candidate


def to_relative(root: Path, absolute: Path) -> str:
    """把绝对路径转换为以资产根为基准的 POSIX 风格相对路径。"""
    rel = absolute.resolve().relative_to(root.resolve())
    return rel.as_posix()


def sha256_file(path: Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def ensure_free_space(target_dir: Path, needed_bytes: int, *, reserve: int = 512 * 1024 * 1024) -> None:
    """提前检查磁盘空间，避免渲染到一半才失败（文档 6.2）。"""
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(str(target_dir))
    except OSError:
        return
    if usage.free < needed_bytes + reserve:
        raise DiskSpaceError(
            "磁盘剩余空间不足",
            detail=f"需要约 {(needed_bytes + reserve) / 1e9:.2f} GB，可用 {usage.free / 1e9:.2f} GB",
        )


def atomic_replace(src: Path, dst: Path) -> None:
    """原子替换目标文件；同盘 os.replace 是原子的。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.replace(str(src), str(dst))


def unique_path(directory: Path, stem: str, suffix: str) -> Path:
    """在目录中生成不冲突的路径：stem_<n>.suffix。"""
    directory.mkdir(parents=True, exist_ok=True)
    base = safe_filename(stem)
    suffix = suffix if suffix.startswith(".") else f".{suffix}"
    candidate = directory / f"{base}{suffix}"
    index = 1
    while candidate.exists():
        candidate = directory / f"{base}_{index}{suffix}"
        index += 1
    return candidate
