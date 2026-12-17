"""只读查看本地 CS2 显式键位。未命中不能代表游戏中一定可用。"""
from __future__ import annotations

import re
from pathlib import Path

from .map_resources import _steam_roots


def binding_status(key: str, roots: list[Path] | None = None) -> str:
    key = key.strip().upper()
    if "+" in key or "-" in key:
        return "组合键请在游戏内试按确认，配置检查只覆盖单键。"
    if not re.fullmatch(r"[A-Z0-9]+", key):
        return "请先输入有效快捷键。"
    pattern = re.compile(r'^\s*"' + re.escape(key) + r'"\s+"([^"]*)"', re.I | re.M)
    checked = False
    for root in _steam_roots() if roots is None else roots:
        for file in root.glob("userdata/*/730/local/cfg/cs2_user_keys*vcfg"):
            try:
                if not file.is_file() or file.stat().st_size > 1_000_000:
                    continue
                text = file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            checked = True
            if any(value.strip() for value in pattern.findall(text)):
                return f"注意：本机 CS2 配置已绑定 {key}，建议换键。"
    return ("本机 CS2 配置中未发现该单键绑定，仍需实机确认。" if checked
            else "未找到可读的 CS2 按键配置，请在游戏内确认。")
