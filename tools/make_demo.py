"""生成演示数据（仅用于界面验证，写入独立的 .runtime 目录）。

为什么需要它：
* 自动化测试无法使用真实玩家的教学视频，所以用 FFmpeg lavfi 合成**明显是测试图案**的
  视频，走完「导入 → 探测 → 截图 → 多段渲染 → 入库」的真实链路。
* 所有生成的卡片名称都带【示例】前缀，且写入独立数据目录，不污染用户数据。

用法::

    python tools/make_demo.py            # 默认写到 .runtime/demo
    python tools/make_demo.py --dir X    # 指定目录
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.context import AppContext  # noqa: E402
from app.domain.enums import GrenadeType, MediaRole, Side, ThrowMethod  # noqa: E402
from app.domain.models import Segment  # noqa: E402
from app.media.ffmpeg import detect_toolchain  # noqa: E402
from app.services.clip_service import ClipService  # noqa: E402
from app.services.import_service import MediaImportService  # noqa: E402
from app.services.lineup_service import LineupService, WorkbenchInput  # noqa: E402
from app.services.practice_service import PracticeService  # noqa: E402
from app.services.tasks import register_handlers  # noqa: E402


def synth_video(path: Path, seconds: int = 24) -> Path:
    toolchain = detect_toolchain()
    toolchain.require()
    path.parent.mkdir(parents=True, exist_ok=True)
    import subprocess

    subprocess.run(
        [
            toolchain.ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc2=size=960x540:rate=30:duration={seconds}",
            "-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast",
            "-c:a", "aac", "-shortest", str(path),
        ],
        check=True,
        capture_output=True,
        timeout=300,
    )
    return path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", default=str(ROOT / ".runtime" / "demo"))
    parser.add_argument("--keep", action="store_true", help="保留已有数据目录")
    args = parser.parse_args()

    data_dir = Path(args.dir)
    # 演示命令不得递归清理用户传入的任意目录。
    if data_dir.exists() and not args.keep:
        parser.error("请选择新目录，或使用 --keep 保留原有文件")
    data_dir.mkdir(parents=True, exist_ok=True)

    ctx = AppContext.create(data_dir, start_queue=True)
    register_handlers(ctx)
    imports = MediaImportService(ctx)
    clips = ClipService(ctx)
    lineups = LineupService(ctx)
    practice = PracticeService(ctx)

    def landmark_world(map_name: str, key: str) -> tuple[float, float] | None:
        """把 overview 里的归一化地标（TSpawn / bombA …）换算成世界坐标。

        只用于让示例卡片在地图上有个**真实存在**的参考点，
        不代表这里是某个具体投掷的站位。
        """
        info = ctx.map_resources.radar_info(map_name)
        if info is None:
            return None
        spawn = info.spawns.get(key)
        if not spawn:
            return None
        transform = info.transform()
        return transform.norm_to_world(spawn[0], spawn[1])

    try:
        # 如果 mapcache 里已有资源但数据库是新的，先自愈登记，避免示例卡片没有底图。
        ctx.map_resources.rescan()
        source_video = synth_video(data_dir / "samples" / "demo_pattern.mp4", 24)
        asset, source = imports.import_local(source_video, title="示例素材（测试图案）")
        print(f"导入素材：{asset.id} {asset.relative_path}")

        mirage = ctx.maps.find_by_name("de_mirage")
        dust2 = ctx.maps.find_by_name("de_dust2")
        areas = {a.label: a for a in ctx.maps.areas(mirage.id)}
        dust_areas = {a.label: a for a in ctx.maps.areas(dust2.id)}

        def still(time_ms: int, name: str) -> str:
            frame = clips.extract_frame(asset.id, time_ms, name=name)
            return frame.id

        stand_id = still(2_000, "demo_stand")
        aim_id = still(3_500, "demo_aim")
        result_id = still(9_000, "demo_result")
        flash_stand = still(12_000, "demo_flash_stand")
        flash_aim = still(13_000, "demo_flash_aim")
        dust_stand = still(18_000, "demo_dust_stand")

        clip = clips.render_clip(
            asset.id, [Segment(2_000, 9_500)], name="demo_throw_clip"
        )
        print(f"渲染短片：{clip.id} {clip.relative_path}")

        from app.domain.models import LineupMedia

        vip_id = lineups.save(
            WorkbenchInput(
                map_id=mirage.id,
                name="【示例】匪家窗口烟（待验证）",
                grenade_type=GrenadeType.SMOKE,
                side=Side.T,
                throw_method=ThrowMethod.JUMPTHROW,
                instructions="贴住 T 出生点右侧箱子角，准星对准窗口左侧边缘上方一点，跳投。",
                start_area_id=areas["T 出生点"].id,
                target_area_id=areas["窗口"].id,
                source_asset_id=asset.id,
                source_time_ms=2_000,
                segments=[Segment(2_000, 9_500)],
                media=[
                    LineupMedia(stand_id, MediaRole.STAND, 0, 2_000),
                    LineupMedia(aim_id, MediaRole.AIM, 0, 3_500),
                    LineupMedia(result_id, MediaRole.RESULT, 0, 9_000),
                    LineupMedia(clip.id, MediaRole.THROW, 0, 2_000),
                ],
                tags=["示例", "窗口", "跳投"],
                map_revision="demo",
            )
        )
        lineups.publish(vip_id)
        t_spawn = landmark_world("de_mirage", "tspawn")
        bomb_a = landmark_world("de_mirage", "bomba")
        if t_spawn and bomb_a:
            import json as _json

            ctx.lineups.set_coordinates(
                vip_id,
                xyz=_json.dumps({"x": t_spawn[0], "y": t_spawn[1], "z": 0.0}),
                angles=None,
                landing=_json.dumps({"x": bomb_a[0], "y": bomb_a[1], "z": 0.0}),
            )
            print(f"示例坐标：T 出生点 {t_spawn} → A 点 {bomb_a}")

        flash_id = lineups.save(
            WorkbenchInput(
                map_id=mirage.id,
                name="【示例】B 点快速闪",
                grenade_type=GrenadeType.FLASH,
                side=Side.CT,
                throw_method=ThrowMethod.STAND,
                instructions="站在 B 公寓门口，准星对准屋檐缺口，左键直接投。",
                start_area_id=areas["CT 出生点"].id,
                target_area_id=areas["B 点"].id,
                source_asset_id=asset.id,
                source_time_ms=12_000,
                segments=[Segment(12_000, 16_000)],
                media=[
                    LineupMedia(flash_stand, MediaRole.STAND, 0, 12_000),
                    LineupMedia(flash_aim, MediaRole.AIM, 0, 13_000),
                ],
                tags=["示例", "闪光"],
            )
        )
        lineups.publish(flash_id)
        practice.record(flash_id, success=True, hints="full", rating=4, notes="示例练习记录")
        lineups.ctx.lineups.mark_verified(flash_id, map_revision="demo")
        ct_spawn = landmark_world("de_mirage", "ctspawn")
        bomb_b = landmark_world("de_mirage", "bombb")
        if ct_spawn and bomb_b:
            import json as _json

            ctx.lineups.set_coordinates(
                flash_id,
                xyz=_json.dumps({"x": ct_spawn[0], "y": ct_spawn[1], "z": 0.0}),
                angles=None,
                landing=_json.dumps({"x": bomb_b[0], "y": bomb_b[1], "z": 0.0}),
            )
            print(f"示例坐标：CT 出生点 {ct_spawn} → B 点 {bomb_b}")

        dust_id = lineups.save(
            WorkbenchInput(
                map_id=dust2.id,
                name="【示例】A 大烟（草稿）",
                grenade_type=GrenadeType.SMOKE,
                side=Side.T,
                throw_method=ThrowMethod.RUNTHROW,
                instructions="从 A 门出来贴墙，跑一步后左键投掷。",
                start_area_id=dust_areas["A 门"].id,
                target_area_id=dust_areas["A 点"].id,
                source_asset_id=asset.id,
                source_time_ms=18_000,
                media=[LineupMedia(dust_stand, MediaRole.STAND, 0, 18_000)],
                tags=["示例", "草稿"],
            )
        )
        # 第三条保持草稿状态，用来展示「未发布」的视觉差异
        print(f"已创建 3 条示例卡片：{vip_id} / {flash_id} / {dust_id}")
        print(f"数据目录：{data_dir}")
    finally:
        ctx.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
