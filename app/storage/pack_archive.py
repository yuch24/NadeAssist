"""仅解析自己的结构化归档。拒绝多余成员，绝不使用归档文件名作为落盘路径。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
import zipfile
from pathlib import Path

from ..context import AppContext
from ..domain.enums import AssetKind
from ..domain.errors import AppError, InvalidInputError
from ..domain.models import Asset
from .paths import ensure_free_space, sha256_file

LIMIT = 512 * 1024 * 1024
MANIFEST_LIMIT = 4 * 1024 * 1024
MEMBER = re.compile(r"media/([0-9a-f]{64})\.(png|jpe?g|webp|mp4)")
FORMAT = "nadeassist-pack/1"


def encode(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def digest(data: dict) -> str:
    return hashlib.sha256(encode(data)).hexdigest()


def write_pack(path: Path, doc: dict, files: dict[str, Path]) -> None:
    if path.suffix.lower() != ".nadepack" or path.exists():
        raise InvalidInputError("请使用未被占用的 .nadepack 文件名，避免覆盖现有文件。")
    part = path.with_name(uuid.uuid4().hex + ".part")
    try:
        raw = encode(doc)
        if len(raw) > MANIFEST_LIMIT or sum(f.stat().st_size for f in files.values()) > LIMIT:
            raise InvalidInputError("道具包过大，请拆分导出或改用图文版。")
        with zipfile.ZipFile(part, "x") as z:
            z.writestr("manifest.json", raw)
            for name, file in files.items():
                z.write(file, name)
        # 先完成临时文件，再以独占方式发布，避免覆盖原文件。
        if os.name == "nt":
            part.rename(path)
        else:
            os.link(part, path)
    except (OSError, ValueError, zipfile.LargeZipFile) as exc:
        raise AppError("导出失败，请检查文件名、目录权限和磁盘空间。") from exc
    finally:
        part.unlink(missing_ok=True)


def read_pack(path: Path) -> tuple[dict, set[str]]:
    try:
        if path.stat().st_size > LIMIT + MANIFEST_LIMIT * 2:
            raise InvalidInputError("归档超过大小限制。")
        with zipfile.ZipFile(path) as z:
            items = z.infolist()
            names = set(z.namelist())
            if (len(items) > 5001 or len(items) != len(names) or "manifest.json" not in names
                    or z.getinfo("manifest.json").file_size > MANIFEST_LIMIT
                    or any(i.compress_type != zipfile.ZIP_STORED or i.flag_bits & 1 for i in items)
                    or sum(i.file_size for i in items) > LIMIT + MANIFEST_LIMIT):
                raise InvalidInputError("归档目录或大小不符合要求。")
            names.remove("manifest.json")
            if not all(MEMBER.fullmatch(n) for n in names):
                raise InvalidInputError("包内含未知文件，已拒绝导入。")
            doc = json.loads(z.read("manifest.json"))
            if not isinstance(doc, dict) or doc.get("format") != FORMAT:
                raise InvalidInputError("不支持的道具包版本。")
            return doc, names
    except (OSError, zipfile.BadZipFile, ValueError, RecursionError, RuntimeError, KeyError) as exc:
        raise InvalidInputError("无法打开道具包，请检查文件是否完整。") from exc


def _check_header(data: bytes, suffix: str) -> None:
    if not {".png": data.startswith(b"\x89PNG\r\n\x1a\n"), ".jpg": data.startswith(b"\xff\xd8\xff"),
            ".jpeg": data.startswith(b"\xff\xd8\xff"), ".mp4": data[4:8] == b"ftyp",
            ".webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP"}.get(suffix):
        raise InvalidInputError("素材实际格式与文件类型不符。")


def install_media(ctx: AppContext, path: Path, names: set[str], created: list[Path]) -> dict[str, str]:
    result = {}
    with zipfile.ZipFile(path) as z:
        total = sum(z.getinfo(n).file_size for n in names)
        if total > LIMIT:
            raise InvalidInputError("素材超过大小限制。")
        ensure_free_space(ctx.assets.root, total)
        for name in names:
            match = MEMBER.fullmatch(name)
            if not match:
                raise InvalidInputError("素材文件名异常。")
            sha = match.group(1)
            suffix = "." + match.group(2)
            kind = AssetKind.VIDEO if suffix == ".mp4" else AssetKind.IMAGE
            folder = ctx.assets.render_dir if kind == AssetKind.VIDEO else ctx.assets.root / "image"
            folder.mkdir(parents=True, exist_ok=True)
            with z.open(name) as src, tempfile.NamedTemporaryFile(dir=folder, delete=False, suffix=suffix) as dst:
                file = Path(dst.name)
                created.append(file)
                first = src.read(32)
                _check_header(first, suffix)
                dst.write(first)
                while chunk := src.read(262144):
                    dst.write(chunk)
            if sha256_file(file) != sha:
                raise InvalidInputError("素材校验失败，已取消整个导入。")
            existing = next((a for a in ctx.assets_repo.find_by_sha(sha)
                             if a.kind == kind and ctx.assets.absolute(a.relative_path).parent == folder.resolve()
                             and ctx.assets.exists(a.relative_path)
                             and sha256_file(ctx.assets.absolute(a.relative_path)) == sha), None)
            if existing:
                file.unlink()
                created.remove(file)
                result[name] = existing.id
            else:
                a = Asset("", kind, ctx.assets.relative(file), sha, file.stat().st_size)
                result[name] = ctx.assets_repo.create(a).id
    return result
