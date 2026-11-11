# -*- coding: utf-8 -*-
"""최종 시연 영상 두 판 만들기 — 내레이션 없는 판(자막만)과 있는 판.

    python tools/demo_video/make_final.py                       기존 take 로 합성 → 두 판
    python tools/demo_video/make_final.py --record              take 를 차례로 다시 녹화한 뒤 합성(t1 이 저장한 템플릿을 t2·t3 가 이어받는다)
    python tools/demo_video/make_final.py --takes s99_smoke --name smoke_test --out-dir build/demo_video/out

두 판은 **같은 영상 스트림**을 쓴다(무음판을 한 번 인코딩하고, 음성판은 그 영상 트랙에 음성만 얹는다) — 화면·길이가 같다.
음성 트랙은 합성이 돌려준 자막 시각표(자막이 뜨는 시각 + 문장)로 만든다(tools/demo_audio, 캐시된 Azure 음성).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "tools.demo_video"

from .common import OUT, log, release_all_locks, utf8_console  # noqa: E402
from .compose import compose  # noqa: E402

TAKES = ["t1_flow1", "t2_flow2", "t3_flow3", "t4_outro"]
VOICE_DELAY = 0.15          # 자막이 뜬 뒤 음성이 시작하기까지(자막 페이드 0.2초와 맞춤)
ROOT = Path(__file__).resolve().parents[3]


def _record(take_ids: list[str], timeout: float) -> None:
    from .make_demo import record
    for tid in take_ids:
        log(f"=== 녹화: {tid}")
        ok = asyncio.run(record(tid, timeout))
        if not ok:
            raise SystemExit(f"녹화 실패: {tid} — 앞 take 가 실패하면 뒤 take 의 상태가 맞지 않으므로 멈춥니다.")


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description="최종 시연 영상 두 판(자막만 / 내레이션)")
    ap.add_argument("--takes", default=",".join(TAKES))
    ap.add_argument("--record", action="store_true", help="합성 전에 take 를 차례로 다시 녹화")
    ap.add_argument("--name", default="[시연영상]_국립생태원_성명", help="파일 이름 머리(확장자·판 이름 제외)")
    ap.add_argument("--out-dir", default=str(ROOT / "제출물"))
    ap.add_argument("--quality", type=int, default=75)
    ap.add_argument("--max-mb", type=float, default=60.0)
    ap.add_argument("--voice", default=None)
    ap.add_argument("--rate", default=None)
    ap.add_argument("--timeout", type=float, default=900.0)
    ap.add_argument("--no-narration", action="store_true")
    a = ap.parse_args()
    take_ids = [t.strip() for t in a.takes.split(",") if t.strip()]
    t0 = time.time()
    try:
        if a.record:
            _record(take_ids, a.timeout)
    finally:
        release_all_locks()

    OUT.mkdir(parents=True, exist_ok=True)
    silent = OUT / "final_silent.mp4"
    info = compose(take_ids, silent, quality=a.quality, max_mb=a.max_mb or None)
    report: dict = {"takes": take_ids, "video": {k: info.get(k) for k in ("codec", "width", "height", "fps", "frames", "duration", "expected",
                                                                         "drift", "bytes", "mbps", "quality", "mode", "ok")},
                    "psnr_min": min(info["psnr"].values()) if info.get("psnr") else None}
    events = [dict(e) for e in info.get("events", [])]
    for e in events:                               # 자막이 뜬 조금 뒤에 말하기 시작
        e["caption_t"] = e["t"]
        e["t"] = round(e["t"] + VOICE_DELAY, 3)
    report["captions"] = len(events)

    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    final_silent = out_dir / f"{a.name}(자막만).mp4"
    shutil.copyfile(silent, final_silent)
    report["silent"] = {"path": str(final_silent), "mb": round(final_silent.stat().st_size / 1e6, 2)}
    log(f"자막만: {final_silent} · {report['silent']['mb']}MB")

    if not a.no_narration and events:
        # 꾸러미 이름으로 가져오면 함수 mux 가 하위 모듈 mux 에 가려질 수 있어 하위 모듈에서 직접 가져온다
        from tools.demo_audio.check import measure_sync
        from tools.demo_audio.mix import narrate
        from tools.demo_audio.mux import mux
        from tools.demo_audio.tts import Narrator
        kw = {}
        if a.voice:
            kw["voice"] = a.voice
        if a.rate:
            kw["rate"] = a.rate
        nar = Narrator(**kw)
        wav = OUT / "final_narration.wav"
        track = narrate(events, total_s=float(info["duration"]), out_wav=str(wav), narrator=nar)
        report["narration"] = {"warnings": list(track.warnings), "peak_db": getattr(track, "peak_db", None), "stats": dict(getattr(nar, "stats", {}))}
        for w in track.warnings:
            log("음성 경고:", w)
        # 자막마다: 표시 시간(다음 자막까지) − (음성 길이 + 시작 지연) = 여유
        tight = []
        for e in events:
            d = nar.duration(e["text"], e.get("say"))
            slack = (e["end"] - e["caption_t"]) - (d + VOICE_DELAY)
            e["voice_s"], e["slack_s"] = round(d, 2), round(slack, 2)
            if slack < 0.15:
                tight.append(f"{e.get('mark') or ''} {e['caption_t']:.1f}s 여유 {slack:+.2f}s · {e['text'][:30]!r}")
        report["narration"]["tight"] = tight
        for t in tight:
            log("음성 여유 부족:", t)
        narrated_tmp = OUT / "final_narrated.mp4"
        r = mux(str(silent), str(wav), str(narrated_tmp), fps=30, silent=str(silent))
        report["mux"] = {k: r.get(k) for k in ("ok", "method", "duration", "expected", "problems", "warnings", "seconds", "size")}
        if not r.get("ok"):
            log("음성 얹기 실패:", r.get("problems"))
        else:
            final_narr = out_dir / f"{a.name}(내레이션).mp4"
            shutil.copyfile(narrated_tmp, final_narr)
            report["narrated"] = {"path": str(final_narr), "mb": round(final_narr.stat().st_size / 1e6, 2)}
            log(f"내레이션: {final_narr} · {report['narrated']['mb']}MB")
            try:
                s = measure_sync(str(narrated_tmp), events, narrator=nar)
                report["sync"] = {"ok": s.get("ok"), "max_abs_error": s.get("max_abs_error"), "mean_error": s.get("mean_error")}
                log(f"싱크: 최대 오차 {s.get('max_abs_error')}초 · ok={s.get('ok')}")
            except Exception as e:  # noqa: BLE001
                report["sync"] = {"error": f"{type(e).__name__}: {e}"[:200]}
    report["events"] = events
    report["seconds"] = round(time.time() - t0, 1)
    (OUT / "final_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"길이 {info['duration']:.2f}초 · 영상 규격 ok={info.get('ok')} · 보고 {OUT / 'final_report.json'}")
    ok = bool(info.get("ok")) and (a.no_narration or not events or bool(report.get("mux", {}).get("ok")))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
