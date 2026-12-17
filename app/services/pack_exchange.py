"""离线道具包互换。外部 ID 与本地 ID 隔离，仅更新由同一包导入且未被修改的卡片。"""
from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from ..context import AppContext
from ..domain.enums import GrenadeType, MediaRole, Platform, ReviewStatus, RightsStatus, Side, ThrowMethod
from ..domain.errors import AppError, InvalidInputError, RightsBlockedError
from ..domain.models import Lineup, LineupDraft, LineupMedia, Source
from ..safety.redaction import redact
from ..safety.url_validation import validate_url
from ..storage.pack_archive import FORMAT, MEMBER, digest, install_media, read_pack, write_pack
from ..storage.paths import sha256_file
from ..storage.workspace import WorkspaceRepository
from .quick_lookup import QuickLookup

MODES = ("text", "images", "full")


def _check(ok: object) -> None:
    if not ok:
        raise InvalidInputError("道具包内容异常或格式不受支持。")


def _text(s: str, limit: int = 120) -> str:
    _check(isinstance(s, str) and len(s) <= limit and "\x00" not in s and "<" not in s)
    return redact(s, max_length=limit)


def _link(url: str) -> str:
    if not url:
        return ""
    parsed = validate_url(url)
    if parsed.external_id:
        page = parsed.part_id or ""
        return "https://www.bilibili.com/video/" + parsed.external_id + (
            "?p=" + page if re.fullmatch(r"\d{1,5}", page) else "")
    path = urlsplit(url).path
    _check(parsed.is_short_link and re.fullmatch(r"/[a-zA-Z0-9_-]+/?", path))
    return "https://b23.tv" + path


class PackExchange:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.lookup = QuickLookup(ctx)
        self.repo = ctx.map_res_repo

    def _local(self, c: Lineup) -> str:
        # 不把收藏和练习进度当作作者内容，升级时原样保留。
        marks = [{k: m[k] for k in ("role", "section", "x", "y", "resource_version")}
                 for m in self.lookup.maps.marks(c.map_id) if m["lineup_id"] == c.id]
        return digest(dict(name=c.name, map=c.map_id, kind=c.grenade_type.value, side=c.side.value,
                           start=c.start_area, target=c.target_area, method=c.throw_method.value,
                           instructions=c.instructions, tags=sorted(c.tags), aliases=c.aliases,
                           source=c.source_id, status=c.review_status.value, preferred=c.preferred,
                           segments=[s.to_dict() for s in c.segments],
                           coords=[c.xyz_json, c.landing_json, c.angles_json], marks=marks,
                           media=sorted((m.role.value, m.asset_id, m.annotation_json)
                                        for group in c.media.values() for m in group)))

    def export(self, path: Path, pack_id: str, mode: str = "text", *,
               allow_redistribution: bool = False, author: str = "") -> int:
        _check(mode in MODES)
        if mode != "text" and not allow_redistribution:
            raise RightsBlockedError("请先确认拥有所选图片或短片的再分发权。")
        pack = next((p for p in self.lookup.packs.packs() if p["id"] == pack_id), None)
        if not pack:
            raise InvalidInputError("请先保存个人道具包。")
        mid = pack["map_id"]
        ids = pack["lineup_ids"]
        _check(0 < len(ids) <= 1000)
        marks = self.lookup.maps.marks(mid)
        cards, files = [], {}
        for lid in ids:
            c = self.ctx.lineups.get(lid)
            if not c or c.map_id != mid or c.review_status != ReviewStatus.PUBLISHED:
                raise InvalidInputError("请先完成卡片制作，移除已归档或已删除的条目后再导出。")
            src = self.ctx.sources.get(c.source_id) if c.source_id else None
            media = {}
            if mode != "text" and src and src.rights_status == RightsStatus.AUTHORIZED:
                for slot, file in self.lookup.media(c).items():
                    if slot == "clip" and mode != "full":
                        continue
                    try:
                        name = f"media/{sha256_file(file)}{file.suffix.lower()}"
                    except OSError as exc:
                        raise InvalidInputError("教学文件不可读，请在道具库中检查。") from exc
                    if MEMBER.fullmatch(name):
                        media[slot] = name
                        files[name] = file
            url = _link(src.canonical_url) if src and src.canonical_url else ""
            cards.append(dict(id=lid, name=_text(c.name, 80), kind=c.grenade_type.value, side=c.side.value,
                              start=_text(c.start_area), target=_text(c.target_area), method=c.throw_method.value,
                              instructions=_text(c.instructions, 10000), aliases=_text(c.aliases, 1000),
                              tags=[_text(t) for t in c.tags], url=url, ms=c.source_start_ms, media=media,
                              marks=[{k: m[k] for k in ("role", "x", "y", "section", "resource_version")}
                                     for m in marks if m["lineup_id"] == lid]))
        key = "exchange.version." + pack_id
        doc = dict(format=FORMAT, id=pack_id, name=_text(pack["name"], 80), author=_text(author, 80),
                   version=self.repo.get_ui_int(key, 0) + 1, map=self.ctx.maps.get(mid).game_name,
                   mode=mode, cards=cards)
        self._validate(doc, set(files))
        write_pack(path, doc, files)
        self.repo.set_ui(key, str(doc["version"]))
        return len(files)

    def _validate(self, doc: dict, names: set[str]) -> int:
        _check(doc["mode"] in MODES and re.fullmatch(r"[a-f0-9]{32}", doc["id"]))
        _check(type(doc["version"]) is int and 0 < doc["version"] <= 2**31)
        _check(_text(doc["name"], 80).strip())
        _check(_text(doc["author"], 80) == doc["author"])
        info = next((i for i in self.ctx.maps.list_maps() if i.game_name == doc["map"]), None)
        if not info:
            raise InvalidInputError("本机没有该地图记录。")
        _check(isinstance(doc["cards"], list) and 0 < len(doc["cards"]) <= 1000)
        seen, required = set(), set()
        for c in doc["cards"]:
            _check(re.fullmatch(r"[\w-]{1,80}", c["id"]) and c["id"] not in seen)
            seen.add(c["id"])
            _check(_text(c["name"], 80).strip())
            _check(Side(c["side"]) and GrenadeType(c["kind"]) and ThrowMethod(c["method"]))
            for field, limit in (("start",120), ("target",120), ("instructions",10000), ("aliases",1000)):
                _check(_text(c[field], limit) == c[field])
            _check(isinstance(c["tags"], list) and len(c["tags"]) <= 100)
            for tag in c["tags"]:
                _check(_text(tag) == tag)
            _check(isinstance(c["url"], str) and _link(c["url"]) == c["url"])
            _check(c["ms"] is None or type(c["ms"]) is int and 0 <= c["ms"] <= 2**53)
            _check(isinstance(c["media"], dict) and isinstance(c["marks"], list))
            for slot, filename in c["media"].items():
                _check(slot in ("stand", "aim", "throw", "result", "clip") and filename in names)
                _check((slot == "clip") == filename.endswith(".mp4"))
                _check(doc["mode"] == "full" or doc["mode"] == "images" and slot != "clip")
                required.add(filename)
            _check(len(c["marks"]) <= 2)
            for m in c["marks"]:
                _check(m["role"] in ("start", "target") and re.fullmatch(r"[\w.-]{1,64}", m["section"]))
                _text(m["resource_version"], 200)
                _check(all(type(m[k]) in (int, float) and 0 <= m[k] <= 1 for k in ("x", "y")))
        _check(names == required)
        return info.id

    def preview(self, path: Path) -> dict:
        doc, names = read_pack(path)
        try:
            mid = self._validate(doc, names)
            state_key = "exchange.received." + doc["id"]
            state = json.loads(self.repo.get_ui(state_key, "{}"))
            _check(not state or state["map_id"] == mid)
            actions = {}
            for card in doc["cards"]:
                previous = state.get("items", {}).get(card["id"])
                local = self.ctx.lineups.get(previous["id"]) if previous else None
                if not local:
                    action = "new"
                elif previous["digest"] == digest(card):
                    action = "same"
                elif (self._local(local) != previous["local"] or doc["version"] <= previous["version"]
                      or not set(self.lookup.media(local)).issubset(card["media"])):
                    action = "keep"
                else:
                    action = "update"
                actions[card["id"]] = action
            return dict(doc=doc, mid=mid, names=names, key=state_key, state=state,
                        actions=actions, signature=digest(dict(doc=doc, actions=actions, state=state)))
        except (ValueError, TypeError, AttributeError, KeyError, UnicodeError, RecursionError) as exc:
            raise InvalidInputError("道具包格式错误，无法安全读取。") from exc

    def apply(self, path: Path, signature: str) -> dict:
        created = []
        try:
            with self.ctx.db.transaction():
                plan = self.preview(path)
                if plan["signature"] != signature:
                    raise InvalidInputError("导入内容已变化，请重新预览。")
                doc, mid = plan["doc"], plan["mid"]
                state = plan["state"] or dict(id=uuid.uuid4().hex, map_id=mid, items={})
                selected = [c for c in doc["cards"] if plan["actions"][c["id"]] in ("new", "update")]
                names = {f for c in selected for f in c["media"].values()}
                assets = install_media(self.ctx, path, names, created)
                for c in selected:
                    old = state["items"].get(c["id"]) if plan["actions"][c["id"]] == "update" else None
                    lid = self._install(mid, c, assets, old, _text(doc["author"], 80))
                    state["items"][c["id"]] = dict(id=lid, digest=digest(c), version=doc["version"],
                                                       local=self._local(self.ctx.lineups.get(lid)))
                self.repo.set_ui(plan["key"], json.dumps(state))
                ids = [state["items"][c["id"]]["id"] for c in doc["cards"]]
                previous = next((p for p in self.lookup.packs.packs() if p["id"] == state["id"]), None)
                if previous:
                    ids = previous["lineup_ids"] + ids
                ids = [lid for lid in dict.fromkeys(ids)
                       if (entry := self.ctx.lineups.get(lid)) and entry.map_id == mid]
                return self.lookup.packs.save_pack(name=previous["name"] if previous else _text(doc["name"],80),
                    map_id=mid, lineup_ids=ids, profile="practice", budget=100, pack_id=state["id"])
        except Exception as exc:
            for file in created:
                file.unlink(missing_ok=True)
            if isinstance(exc, AppError):
                raise
            raise InvalidInputError("导入失败，已回滚本次修改。请检查文件和磁盘空间。") from exc

    def _install(self, mid: int, c: dict, assets: dict, old: dict | None, author: str) -> str:
        def area_id(label: str) -> int | None:
            if not label:
                return None
            for area in self.ctx.maps.areas(mid):
                if area.label == label:
                    return area.id
            return self.ctx.maps.upsert_area(mid, label).id

        src = self.ctx.sources.create(Source("", Platform.OTHER, title="分享包 · " + (author or "未署名"),
                                           canonical_url=c["url"] or None, rights_status=RightsStatus.BOOKMARK_ONLY))
        media = [LineupMedia(assets[name], MediaRole.THROW if slot == "clip" else MediaRole(slot), i)
                 for i, (slot, name) in enumerate(c["media"].items())]
        draft = LineupDraft(map_id=mid, name=_text(c["name"], 80), side=Side(c["side"]),
                            grenade_type=GrenadeType(c["kind"]), throw_method=ThrowMethod(c["method"]),
                            start_area_id=area_id(c["start"]), target_area_id=area_id(c["target"]),
                            instructions=c["instructions"], aliases=c["aliases"], tags=c["tags"],
                            source_id=src.id, source_start_ms=c["ms"], media=media, pipeline_status="ready")
        if old:
            lid = old["id"]
            self.ctx.lineups.update(lid, draft, replace_content=True)
            self.ctx.lineups.mark_stale(lid)
        else:
            lid = self.ctx.lineups.create(draft)
            self.ctx.lineups.set_review_status(lid, ReviewStatus.PUBLISHED)
        workspace = WorkspaceRepository(self.ctx.db)
        workspace.clear_mark(lid)
        for mark in c["marks"]:
            workspace.set_mark(lid, **mark)
        return lid
