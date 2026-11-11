# -*- coding: utf-8 -*-
"""내레이션 도구 자체 검증 — 시험 영상 만들기, 받아쓰기·음량, 싱크, 렌더 속도, 무음판·음성판 비교.

    python -m tools.demo_audio.selftest speech                        시험 문장 8개 합성 → 받아쓰기 비교 · 음량 편차 · 앞뒤 잘림
    python -m tools.demo_audio.selftest sync [--seconds 30]           시험 영상에 클립을 놓아 트랙 → 얹기 → 트랙·길이·싱크
    python -m tools.demo_audio.selftest speed --seconds 30 120 300    얹기에 걸리는 시간(--methods remux render)
    python -m tools.demo_audio.selftest compare                       무음판(transcode.ps1)·음성판의 길이·프레임 수·화질(PSNR)
    python -m tools.demo_audio.selftest paths                         경로에 한글이 있어도 되는지(출력·입력)
    python -m tools.demo_audio.selftest video --seconds 30            시험 영상만 만든다(cv2 mp4v: 프레임 번호 + 움직이는 막대)

산출물은 build/demo_video/audio_test 아래(큰 결과 영상은 --keep 이 없으면 확인 뒤 지운다). speech 는 Azure 를 부른다(캐시에 없을 때만).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

from .common import FPS, TEST, dbfs, log, read_wav, rms, utf8_console

W, H = 1920, 1080
SENTENCES = [                               # 숫자·영문 약어·버튼 이름·기호가 든 시험 자막
    "작성된 조사표 3장을 올리고\n[추출 + 엑셀 만들기]를 누릅니다.",
    "QR 코드를 휴대전화로 찍으면 입력 화면이 열립니다.",
    "빈 양식 PDF를 올리면 추출할 칸을 자동으로 잡아 줍니다.",
    "결과는 엑셀과 hwpx 파일로 내려받습니다.",
    "9행 가운데 2건이 원본과 달라 노란색으로 표시됩니다.",
    "AutoData는 종이 조사표를 AI로 읽어 DB로 만듭니다.",
    "OCR 결과에서 √ 표시가 된 칸 12개를 확인합니다.",
    "사진·위치를 넣고 [저장] → [보내기]를 차례로 누릅니다.",
]
SYNC_TIMES = [1.0, 7.5, 15.2, 24.0]         # 30초 시험 영상에서 클립을 놓는 시각


def make_video(path: Path, seconds: float, fps: int = FPS, fourcc: str = "mp4v") -> dict:
    """시험 영상(cv2 중간 파일) — 화면 녹화처럼 대부분 멈춰 있고, 프레임 번호와 움직이는 막대만 바뀐다."""
    import cv2
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(round(seconds * fps))
    base = np.full((H, W, 3), 246, np.uint8)
    cv2.rectangle(base, (0, 0), (W, 64), (60, 90, 40), -1)
    for r in range(12):                                   # 표처럼 보이는 줄과 글자(인코더가 할 일이 있게)
        y = 140 + r * 62
        cv2.line(base, (80, y), (W - 80, y), (190, 190, 190), 1)
        cv2.putText(base, f"row {r + 1:02d}  Parus major  {r * 3 + 1}  2026-05-{r + 10:02d}  OK", (100, y + 42),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.0, (40, 40, 40), 2, cv2.LINE_AA)
    cv2.rectangle(base, (0, 960), (W, H), (29, 25, 22), -1)
    api = cv2.CAP_OPENCV_MJPEG if fourcc == "MJPG" else cv2.CAP_FFMPEG
    vw = cv2.VideoWriter(str(path), api, cv2.VideoWriter_fourcc(*fourcc), fps, (W, H))
    if not vw.isOpened():
        raise RuntimeError(f"cv2 VideoWriter 를 열지 못했습니다: {path}")
    t0 = time.perf_counter()
    for i in range(n):
        img = base.copy()
        x = int((W - 300) * (0.5 - 0.5 * np.cos(2 * np.pi * i / (fps * 6))))
        cv2.rectangle(img, (x, 900), (x + 300, 940), (40, 120, 220), -1)
        cv2.putText(img, f"frame {i:05d}  t={i / fps:7.3f}s", (60, 1040), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (255, 255, 255), 3, cv2.LINE_AA)
        vw.write(img)
    vw.release()
    return {"path": str(path), "frames": n, "seconds": n / fps, "size_mb": round(path.stat().st_size / 1e6, 1),
            "write_s": round(time.perf_counter() - t0, 1)}


def test_video(seconds: float) -> Path:
    p = TEST / f"src_{int(seconds)}s.mp4"
    if not p.exists():
        log("시험 영상 만들기", make_video(p, seconds))
    return p


def test_events(seconds: float) -> list[dict]:
    """시험 자막 시각표 — 30초면 정해 둔 네 시각, 더 길면 6.37초마다(문장은 돌려 가며)."""
    times = SYNC_TIMES if abs(seconds - 30.0) < 1e-6 else [round(float(t), 3) for t in np.arange(1.0, seconds - 6.0, 6.37)]
    return [{"t": t, "text": SENTENCES[i % len(SENTENCES)]} for i, t in enumerate(times)]


def cmd_video(a) -> int:
    for s in a.seconds:
        log(make_video(TEST / f"src_{int(s)}s.mp4", s))
    return 0


def cmd_speech(a) -> int:
    """시험 문장 합성 → 받아쓰기 비교, 음량 편차, 앞뒤 잘림."""
    from .tts import Narrator
    nar = Narrator()
    rows, ok = [], True
    for text in SENTENCES:
        c = nar.clip(text)
        v = nar.verify(c)
        t = nar.verify_trim(c)
        x, sr = read_wav(c.path)
        k = int(sr * 0.002)
        edge = max(float(np.max(np.abs(x[:k]))), float(np.max(np.abs(x[-k:]))))
        rows.append({"text": text, "spoken": c.spoken, "duration": c.duration, "rms_db": c.rms_db, "rms_all_db": round(dbfs(rms(x)), 2),
                     "peak_db": c.peak_db, "edge_db": round(dbfs(edge), 1), "similarity": v["similarity"], "lexical": v["lexical"],
                     "diff": v["diff"], "numbers": v["numbers"], "trim_ok": t["ok"], "raw_lexical": t["raw"]})
        ok = ok and v["ok"] and t["ok"]
        print(f"[{c.duration:5.2f}s 말소리 RMS {c.rms_db:6.2f} · 전체 RMS {rows[-1]['rms_all_db']:6.2f} · 피크 {c.peak_db:6.2f} dBFS · 끝단 {rows[-1]['edge_db']:6.1f}] {c.spoken}")
        print(f"      받아쓰기: {v['lexical']}  | 유사도 {v['similarity']:.3f} · 앞뒤 {'온전' if t['ok'] else '원음과 다름'}"
              + (f" · 다른 대목 {json.dumps(v['diff'], ensure_ascii=False)}" if v["diff"] else ""))
    act, allr = [r["rms_db"] for r in rows], [r["rms_all_db"] for r in rows]
    summary = {"clips": len(rows), "active_rms_spread_db": round(max(act) - min(act), 2), "rms_spread_db": round(max(allr) - min(allr), 2),
               "peak_max_db": max(r["peak_db"] for r in rows), "similarity_min": min(r["similarity"] for r in rows),
               "similarity_mean": round(float(np.mean([r["similarity"] for r in rows])), 4), "trim_ok": all(r["trim_ok"] for r in rows),
               "stats": nar.stats}
    print("요약", json.dumps(summary, ensure_ascii=False))
    TEST.mkdir(parents=True, exist_ok=True)
    (TEST / "speech.json").write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    passed = ok and summary["rms_spread_db"] <= 1.5
    print("통과" if passed else "실패")
    return 0 if passed else 1


def cmd_sync(a) -> int:
    """시험 영상 + 정해 둔 시각의 클립 → 트랙 → 얹기 → 트랙(avc1 + mp4a)·길이(±0.05초)·싱크(±0.06초) 확인."""
    from .check import measure_sync, mp4info, video_stream_hash
    from .mix import narrate
    from .mux import mux, transcode_silent
    from .tts import Narrator
    nar = Narrator(offline=True)
    seconds = float(a.seconds[0])
    tag = f"{int(seconds)}s_{a.method}"
    video = test_video(seconds)
    events = test_events(seconds)
    (TEST / f"events_{int(seconds)}s.json").write_text(json.dumps(events, ensure_ascii=False, indent=1), encoding="utf-8")
    track = narrate(events, seconds, TEST / f"track_{int(seconds)}s.wav", narrator=nar)
    log(f"트랙 {track.path.name} {track.total_s:.3f}s 클립 {len(track.events)}개 경고 {track.warnings}")
    out = TEST / f"narrated_{tag}.mp4"
    silent = None
    if a.method == "remux":                                   # 권장 순서: 무음판을 한 번 만들고, 그 영상 트랙에 음성만 붙인다
        silent = TEST / f"silent_{int(seconds)}s.mp4"
        t0 = time.perf_counter()
        transcode_silent(video, silent, bitrate=a.bitrate, fps=FPS)
        log(f"무음판 {silent.name} {time.perf_counter() - t0:.1f}s")
    r = mux(video, track.path, out, bitrate=a.bitrate, fps=FPS, method=a.method, silent=silent)
    log("얹기", json.dumps({k: v for k, v in r.items() if k not in ("info", "video", "audio")}, ensure_ascii=False))
    info = mp4info(out)
    for t in info["tracks"]:
        log("   트랙", {k: t[k] for k in ("handler", "codec", "duration", "samples", "wh", "audio", "fps") if k in t})
    s = measure_sync(out, events, narrator=nar)
    for e in s["events"][:6] + ([{"skip": len(s["events"]) - 12}] if len(s["events"]) > 12 else []) + (s["events"][-6:] if len(s["events"]) > 6 else []):
        if "skip" in e:
            log(f"   … ({e['skip']}개 생략)")
        else:
            on = f"{e['onset_error'] * 1000:+.1f}ms" if e["onset_error"] is not None else "-"
            log(f"   t={e['t']:7.2f}s  실제 {e['measured']:9.4f}s  오차 {e['error'] * 1000:+6.2f}ms  (온셋 {on}, 상관 {e['corr']:.3f})")
    dur_err = info["duration"] - seconds
    same = (video_stream_hash(silent) == video_stream_hash(out)) if silent else None
    log(f"길이 {info['duration']:.4f}s (오차 {dur_err * 1000:+.1f}ms) · 싱크 최대 오차 {s['max_abs_error'] * 1000:.2f}ms · 평균 {s['mean_error'] * 1000:+.2f}ms"
        + (f" · 무음판과 영상 스트림 {'같음' if same else '다름'}" if silent else ""))
    ok = r["ok"] and abs(dur_err) <= 0.05 and s["ok"] and same is not False
    (TEST / f"sync_{tag}.json").write_text(json.dumps({"mux": {k: v for k, v in r.items() if k != "info"}, "sync": s,
                                                      "duration_error": dur_err, "identical_to_silent": same},
                                                     ensure_ascii=False, indent=1), encoding="utf-8")
    if not a.keep and seconds > 60:
        for p in (out, silent):
            if p and p.exists():
                p.unlink()
    log("통과" if ok else "실패")
    return 0 if ok else 1


def cmd_speed(a) -> int:
    """얹기에 걸리는 시간 — 영상 길이별·방식별(중간 파일에서 음성판 mp4 까지)."""
    from .mix import narrate
    from .mux import mux
    from .tts import Narrator
    nar = Narrator(offline=True)
    rows = []
    for seconds in a.seconds:
        video = test_video(seconds)
        track = narrate(test_events(seconds), seconds, TEST / f"track_{int(seconds)}s.wav", narrator=nar)
        for method in a.methods:
            out = TEST / f"speed_{int(seconds)}s_{method}.mp4"
            t0 = time.perf_counter()
            try:
                r = mux(video, track.path, out, bitrate=a.bitrate, fps=FPS, method=method)
                row = {"seconds": seconds, "method": method, "wall_s": round(time.perf_counter() - t0, 1), "ok": r["ok"],
                       "steps": r.get("steps"), "size_mb": round(out.stat().st_size / 1e6, 1), "duration": r.get("duration")}
            except Exception as e:  # noqa: BLE001
                row = {"seconds": seconds, "method": method, "wall_s": round(time.perf_counter() - t0, 1), "ok": False, "error": str(e)[:300]}
            rows.append(row)
            log(json.dumps(row, ensure_ascii=False))
            if not a.keep and out.exists():
                out.unlink()
    (TEST / f"speed_{'_'.join(a.methods)}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def cmd_compare(a) -> int:
    """같은 중간 파일에서 만든 무음판(transcode.ps1)과 음성판 — 영상 길이·프레임 수·화질(원본 대비 PSNR)·프레임 밀림."""
    from .check import compare_video
    from .mix import narrate
    from .mux import mux, transcode_silent
    from .tts import Narrator
    nar = Narrator(offline=True)
    seconds = float(a.seconds[0])
    video = test_video(seconds)
    track = narrate(test_events(seconds), seconds, TEST / f"track_{int(seconds)}s.wav", narrator=nar)
    silent = TEST / "cmp_silent.mp4"
    t0 = time.perf_counter()
    transcode_silent(video, silent, bitrate=a.bitrate, fps=FPS)
    log(f"무음판 {time.perf_counter() - t0:.1f}s")
    out = {}
    for method in a.methods:
        nar_mp4 = TEST / f"cmp_narrated_{method}.mp4"
        t0 = time.perf_counter()
        r = mux(video, track.path, nar_mp4, bitrate=a.bitrate, fps=FPS, method=method, silent=silent if method == "remux" else None)
        log(f"음성판({method}) {time.perf_counter() - t0:.1f}s ok={r['ok']} 전체 길이 {r['duration']:.4f}s")
        c = compare_video(video, silent, nar_mp4, step=a.step)
        out[method] = c
        log(json.dumps(c, ensure_ascii=False))
        if not a.keep:
            nar_mp4.unlink()
    if not a.keep:
        silent.unlink()
    (TEST / "compare.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


def cmd_paths(a) -> int:
    """경로에 한글이 있어도 되는지 — 한글 이름의 입력(영상·음성·무음판)과 출력으로 얹어 본다(끝나면 지운다)."""
    import shutil
    from .check import extract_audio, mp4info
    from .mix import narrate
    from .mux import mux, transcode_silent
    from .tts import Narrator
    nar = Narrator(offline=True)
    video = test_video(30.0)
    box = TEST / "한글 경로 시험"
    box.mkdir(parents=True, exist_ok=True)
    ok = True
    try:
        v2, w2, s2 = box / "중간 영상.mp4", box / "내레이션 트랙.wav", box / "무음판.mp4"
        shutil.copyfile(video, v2)
        track = narrate(test_events(30.0), 30.0, w2, narrator=nar)
        transcode_silent(v2, s2)
        for method, silent in (("remux", s2), ("render", None)) if a.render else (("remux", s2),):
            out = box / f"시연 영상({method}).mp4"
            r = mux(v2, track.path, out, method=method, silent=silent)
            i = mp4info(out)
            x = extract_audio(out, box / f"뽑은 음성({method}).wav")
            good = r["ok"] and out.exists() and abs(x["duration"] - 30.0) < 0.05
            ok = ok and good
            log(f"{method}: ok={r['ok']} 길이 {i['duration']:.3f}s 트랙 {[t.get('codec') for t in i['tracks']]} 뽑은 음성 {x['duration']:.3f}s → {'통과' if good else '실패'}")
    finally:
        shutil.rmtree(box, ignore_errors=True)
    log("통과" if ok else "실패")
    return 0 if ok else 1


def main(argv=None) -> int:
    utf8_console()
    ap = argparse.ArgumentParser(prog="python -m tools.demo_audio.selftest", description="내레이션 도구 자체 검증")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("video", cmd_video), ("speech", cmd_speech), ("sync", cmd_sync), ("speed", cmd_speed),
                     ("compare", cmd_compare), ("paths", cmd_paths)):
        p = sub.add_parser(name, help=(fn.__doc__ or "").strip().splitlines()[0] if fn.__doc__ else None)
        p.set_defaults(fn=fn)
        p.add_argument("--seconds", type=float, nargs="+", default=[30.0])
        p.add_argument("--bitrate", type=int, default=4_000_000)
        p.add_argument("--method", default="remux", choices=["remux", "render"])
        p.add_argument("--methods", nargs="+", default=["remux"], choices=["remux", "render"])
        p.add_argument("--step", type=int, default=15, help="PSNR 을 재는 프레임 간격")
        p.add_argument("--keep", action="store_true", help="큰 결과 영상을 지우지 않는다")
        p.add_argument("--render", action="store_true", help="paths: render 방식도 시험한다(느리다)")
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
