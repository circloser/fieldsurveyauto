# -*- coding: utf-8 -*-
"""시연 영상 만들기 — 장면들을 차례로 녹화하고 합성한다.

    python tools/demo_video/make_demo.py --scenes s20_flow1,s30_flow2 [--out 경로.mp4]
        장면 모듈(tools/demo_video/scenes/<id>.py)을 차례로 녹화한 뒤 이어 붙여 한 편으로 만든다.
    python tools/demo_video/make_demo.py --scenes s20_flow1 --preview
        그 장면만 녹화해 build/demo_video/preview/<id>/<id>.mp4 와 모아 보기 PNG 를 만든다(장면 작성 중 빠른 반복).
    python tools/demo_video/make_demo.py --scenes s10_intro,s20_flow1,s30_flow2 --compose-only [--out …]
        녹화는 건너뛰고 이미 있는 take 로 합성만 한다.

장면 모듈
    STATE_IN = None            # 이어받을 상태 이름(앞 장면의 STATE_OUT)
    STATE_OUT = None           # 끝난 뒤 도우미 data 를 이 이름으로 저장
    SEED_TEMPLATE = False      # 예제 템플릿('야생조류 현장 조사표')을 미리 넣고 시작
    async def run(studio): ...

출력 경로에는 한글이 있어도 된다. 끝나면 코덱·해상도·fps·길이(예상과의 차이)·정지 화면 PSNR 을 검사해 찍는다.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import sys
import time
import traceback
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "tools.demo_video"

from .common import OUT, PREVIEW, TAKES, check_id, log, release_all_locks, utf8_console  # noqa: E402
from .compose import compose  # noqa: E402
from .encode import DEFAULT_BITRATE, DEFAULT_QUALITY  # noqa: E402
from .rec import Studio  # noqa: E402
from .review import make_sheets, print_take_info  # noqa: E402


def load_scene(scene_id: str):
    check_id(scene_id, "장면 id")
    try:
        return importlib.import_module(f"tools.demo_video.scenes.{scene_id}")
    except ModuleNotFoundError as e:
        if e.name and e.name.endswith(scene_id):
            raise SystemExit(f"장면 모듈이 없습니다: tools/demo_video/scenes/{scene_id}.py") from None
        raise


async def record(scene_id: str, timeout: float) -> bool:
    """장면 하나를 녹화한다 → 성공 여부. 실패해도 있는 데까지 take 는 남는다(미리 보기로 어디서 멈췄는지 볼 수 있다)."""
    mod = load_scene(scene_id)
    if not hasattr(mod, "run"):
        raise SystemExit(f"{scene_id}.py 에 async def run(studio) 가 없습니다")
    t = time.time()
    try:
        async with Studio(scene_id, state_in=getattr(mod, "STATE_IN", None), seed_template=bool(getattr(mod, "SEED_TEMPLATE", False))) as studio:
            if getattr(mod, "STATE_OUT", None):
                studio.save_state(mod.STATE_OUT)
            await asyncio.wait_for(mod.run(studio), timeout)
        log(f"[{scene_id}] 녹화 완료({time.time() - t:.0f}초)")
        return True
    except asyncio.TimeoutError:
        log(f"[{scene_id}] 녹화 실패: {timeout:.0f}초 안에 끝나지 않았습니다(--timeout 으로 늘릴 수 있습니다)")
    except Exception:  # noqa: BLE001
        log(f"[{scene_id}] 녹화 실패:\n" + traceback.format_exc())
    return False


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description="오토다타 시연 영상 — 장면 녹화·합성")
    ap.add_argument("--scenes", required=True, help="장면 id 들(쉼표로, 순서대로) — scenes/<id>.py")
    ap.add_argument("--preview", action="store_true", help="장면마다 따로 미리 보기 mp4 + 모아 보기 PNG(build/demo_video/preview/<id>/)")
    ap.add_argument("--compose-only", action="store_true", help="녹화하지 않고 기존 take 로 합성만")
    ap.add_argument("--out", default=None, help="최종 mp4 경로(기본 build/demo_video/out/demo.mp4)")
    ap.add_argument("--quality", type=int, default=DEFAULT_QUALITY, help="H.264 품질 기준 0~100(기본 75). 0 이면 --bitrate 기준")
    ap.add_argument("--bitrate", type=int, default=DEFAULT_BITRATE, help="--quality 0 일 때의 평균 비트레이트(bps)")
    ap.add_argument("--max-mb", type=float, default=60.0, help="최종 영상이 이 크기를 넘으면 품질을 5씩(60까지) 낮춰 다시 인코딩(0 이면 끔)")
    ap.add_argument("--encoder", default="auto", choices=["auto", "direct", "intermediate"])
    ap.add_argument("--hw", action="store_true", help="하드웨어 인코더 사용(기본은 소프트웨어)")
    ap.add_argument("--sheet-every", type=float, default=2.0, help="모아 보기 간격(초)")
    ap.add_argument("--no-sheet", action="store_true", help="모아 보기 PNG 를 만들지 않는다")
    ap.add_argument("--timeout", type=float, default=900.0, help="장면 하나의 녹화 제한 시간(초)")
    a = ap.parse_args()
    scenes = [check_id(s.strip(), "장면 id") for s in a.scenes.split(",") if s.strip()]
    if not scenes:
        raise SystemExit("--scenes 가 비었습니다")
    failed: list[str] = []
    try:
        if not a.compose_only:
            for sid in scenes:
                if not asyncio.run(record(sid, a.timeout)):
                    failed.append(sid)
                    if not a.preview:
                        break                 # 전체 영상은 앞 장면이 실패하면 뒤 장면(상태 이어받기)도 의미가 없다
        ok = not failed
        if a.preview:
            for sid in scenes:
                if not (TAKES / sid / "take.json").exists():
                    log(f"[{sid}] take 가 없어 미리 보기를 건너뜁니다")
                    ok = False
                    continue
                out = PREVIEW / sid / f"{sid}.mp4"
                info = compose([sid], out, quality=a.quality, bitrate=a.bitrate, encoder=a.encoder, hardware=a.hw)
                print_take_info(sid, say=log)
                if not a.no_sheet:
                    make_sheets(str(out), every=a.sheet_every, out_dir=PREVIEW / sid, prefix=sid)
                log(f"[{sid}] 미리 보기: {out}")
                ok = ok and info["ok"]
        elif not failed:
            out = Path(a.out) if a.out else OUT / "demo.mp4"
            info = compose(scenes, out, quality=a.quality, bitrate=a.bitrate, encoder=a.encoder, hardware=a.hw, max_mb=a.max_mb or None)
            for sid in scenes:
                print_take_info(sid, say=log)
            if not a.no_sheet:
                make_sheets(str(out), every=max(a.sheet_every, 5.0), out_dir=OUT / "sheets", prefix=out.stem if out.stem.isascii() else "demo")
            log(f"최종 영상: {out}")
            ok = info["ok"]
        if failed:
            log("실패한 장면: " + ", ".join(failed))
        return 0 if ok else 1
    finally:
        release_all_locks()


if __name__ == "__main__":
    sys.exit(main())
