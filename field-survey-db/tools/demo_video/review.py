# -*- coding: utf-8 -*-
"""검수 도구 — 영상(mp4)이나 take 를 눈으로·숫자로 확인한다.

    python tools/demo_video/review.py sheet <mp4 경로 | 장면 id> [--every 2] [--at 1.5,8,12] [--cols 3] [--rows 3] [--out 폴더]
        n초 간격(또는 지정한 시각)의 프레임을 시각을 찍어 한 장에 모은 PNG(기본 640×360 9칸)를 만든다 → Read 로 본다.
    python tools/demo_video/review.py frame <mp4 경로 | 장면 id> <초> [--out 파일.png]
        그 시각의 원본 크기(1920×1080) 프레임 한 장.
    python tools/demo_video/review.py info <mp4 경로 | 장면 id>
        길이·fps·크기·비트레이트 / take 는 구간(배속·잘라냄)·자막 목록과 표시 시간·글자 수(읽기 시간 미달 경고)·프레임 통계.

장면 id 를 주면 take(build/demo_video/takes/<id>)를 합성기로 바로 그린다(인코딩 없이) — 영상과 같은 그림이다.
"""
from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "tools.demo_video"

from .common import FPS, PREVIEW, TAKES, imwrite, log, utf8_console  # noqa: E402
from .compose import Renderer, Take, font  # noqa: E402
from .encode import probe, read_frames  # noqa: E402


def _stamp(sec: float) -> str:
    return f"{int(sec // 60):02d}:{sec % 60:04.1f}"


class Source:
    """영상 파일 또는 take 에서 시각별 프레임을 꺼낸다."""

    def __init__(self, ref: str):
        p = Path(ref)
        self.is_video = p.suffix.lower() in (".mp4", ".avi", ".mov", ".webm") or p.is_file()
        if self.is_video:
            if not p.exists():
                raise FileNotFoundError(ref)
            self.path = p
            self.name = p.stem
            self.info = probe(p)
            self.duration = self.info["duration"]
            self.fps = self.info["fps"] or FPS
            self.default_out = p.parent
        else:
            self.take = Take(TAKES / ref)
            self.renderer = Renderer([self.take], tail=0.0)
            self.name = ref
            self.duration = self.renderer.total / FPS
            self.fps = FPS
            self.default_out = PREVIEW / ref

    def frames(self, times: list[float]) -> dict[float, np.ndarray]:
        if self.is_video:
            n = max(1, int(round(self.duration * self.fps)))
            idx = {t: min(n - 1, max(0, int(round(t * self.fps)))) for t in times}
            got = read_frames(self.path, idx.values())
            return {t: got[i] for t, i in idx.items() if i in got}
        return {t: self.renderer.render_at(min(t, self.duration - 1 / FPS)).copy() for t in times}

    def close(self) -> None:
        if not self.is_video:
            self.renderer.close()


def make_sheets(ref: str, every: float = 2.0, at: list[float] | None = None, cols: int = 3, rows: int = 3, out_dir=None,
                cell: tuple[int, int] = (640, 360), prefix: str | None = None, say=log) -> list[Path]:
    """모아 보기 PNG 들을 만들고 경로를 돌려준다."""
    src = Source(ref)
    try:
        if at:
            times = sorted(t for t in at if 0 <= t <= src.duration)
        else:
            times, t = [], min(every / 2, max(0.0, src.duration / 2))
            while t < src.duration:
                times.append(round(t, 3))
                t += every
        if not times:
            times = [0.0]
        frames = src.frames(times)
        out_dir = Path(out_dir) if out_dir else src.default_out
        out_dir.mkdir(parents=True, exist_ok=True)
        per = cols * rows
        cw, ch = cell
        pad, head = 8, 34
        f = font(22, 700)
        paths = []
        for n in range(0, len(times), per):
            chunk = times[n:n + per]
            sheet = Image.new("RGB", (cols * cw + (cols + 1) * pad, head + rows * ch + (rows + 1) * pad), (32, 35, 40))
            d = ImageDraw.Draw(sheet)
            d.text((pad, head / 2 + 2), f"{src.name} · 길이 {_stamp(src.duration)} · {every:g}초 간격 · {n // per + 1}/{(len(times) + per - 1) // per}",
                   font=font(20, 600), fill=(220, 224, 228), anchor="lm")
            for i, t in enumerate(chunk):
                fr = frames.get(t)
                x, y = pad + (i % cols) * (cw + pad), head + pad + (i // cols) * (ch + pad)
                if fr is None:
                    continue
                small = cv2.resize(fr, (cw, ch), interpolation=cv2.INTER_AREA)
                sheet.paste(Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB)), (x, y))
                label = _stamp(t)
                tw = int(f.getlength(label)) + 16
                d.rectangle((x, y, x + tw, y + 30), fill=(194, 37, 92))
                d.text((x + 8, y + 15), label, font=f, fill=(255, 255, 255), anchor="lm")
            path = out_dir / f"{prefix or src.name}_sheet_{n // per + 1:02d}.png"
            sheet.save(str(path))
            paths.append(path)
        say(f"모아 보기 {len(paths)}장: " + ", ".join(str(p) for p in paths))
        return paths
    finally:
        src.close()


def save_frame(ref: str, seconds: float, out=None, say=log) -> Path:
    src = Source(ref)
    try:
        fr = src.frames([seconds]).get(seconds)
        if fr is None:
            raise ValueError(f"{seconds}초 프레임이 없습니다(길이 {src.duration:.1f}초)")
        out = Path(out) if out else src.default_out / f"{src.name}_frame_{seconds:07.2f}.png"
        imwrite(out, fr)
        say(f"프레임: {out}")
        return out
    finally:
        src.close()


def take_info(take_id: str) -> dict:
    tk = Take(TAKES / take_id)
    try:
        tracks = {}
        for n, tr in tk.tracks.items():
            normal = [(s0, s0 + (o1 - o0)) for o0, o1, s0, sp in tk.play if abs(sp - 1.0) < 1e-6]      # 보통 속도 구간(원본 시각)

            def in_normal(a: float, b: float, normal=normal) -> bool:
                return any(x0 <= a and b <= x1 for x0, x1 in normal)

            moving = [b - a for a, b in zip(tr.times, tr.times[1:]) if b - a < 0.1 and in_normal(a, b)]
            rmoving = [b - a for a, b in zip(tr.recv, tr.recv[1:]) if b - a < 0.1 and in_normal(a, b)]
            tracks[n] = {"frames": len(tr.times), "bytes": sum(tr.size), "size": f"{tr.w}x{tr.h}",
                         "motion_fps": round(1 / statistics.median(moving), 1) if moving else 0.0,
                         "recv_motion_fps": round(1 / statistics.median(rmoving), 1) if rmoving else 0.0,
                         "delay_ms": tr.delay_ms(),
                         "stills": sum(1 for k in tr.kinds if k == "s"), "clicks": len(tr.cur.get("clicks") or []),
                         "taps": len(tr.cur.get("taps") or []), "dialogs": len(tr.dialogs)}
        segs = [{"t": round(t, 2), "speed": sp} for t, sp in tk.meta.get("segments") or []]
        return {"id": tk.id, "source_duration": round(tk.duration, 2), "duration": round(tk.out_duration, 2), "frames": tk.frames,
                "failed": tk.failed, "segments": segs, "cut_seconds": round(sum(b - a for a, b, _ in tk.cuts), 2),
                "fast": [{"at": round(o0, 2), "speed": sp, "shown": round(o1 - o0, 2)} for o0, o1, _, sp in tk.play if sp > 1],
                "captions": tk.caption_report(), "chips": [(round(t, 2), c) for t, c in tk.chips],
                "layouts": [(round(t, 2), lay.get("kind")) for t, lay in tk.layouts], "marks": [(round(t, 2), n) for t, n in tk.marks],
                "tracks": tracks}
    finally:
        tk.close()


def print_take_info(take_id: str, say=print) -> dict:
    info = take_info(take_id)
    say(f"take {info['id']}: 영상 {info['duration']}초({info['frames']}프레임) · 원본 {info['source_duration']}초 · 잘라 낸 시간 {info['cut_seconds']}초"
        + (f" · 실패: {info['failed'].splitlines()[-1][:160]}" if info["failed"] else ""))
    for fz in info["fast"]:
        say(f"  배속 {fz['speed']:g}배: {_stamp(fz['at'])} 부터 {fz['shown']}초 동안")
    for t, kind in info["layouts"]:
        say(f"  배치 {_stamp(t)} {kind}")
    for t, c in info["chips"]:
        say(f"  단계 {_stamp(t)} {c}")
    for t, name in info["marks"]:
        say(f"  표지 {_stamp(t)} {name}")
    warn = 0
    for c in info["captions"]:
        flag = "" if c["ok"] else "   ← 읽을 시간이 모자랍니다"
        warn += 0 if c["ok"] else 1
        say(f"  자막 {_stamp(c['t'])} 표시 {c['shown']:5.2f}초 · {c['chars']:2d}자(필요 {c['need']:.1f}초) · {c['text']!r}{flag}")
    for n, tr in info["tracks"].items():
        say(f"  쪽 {n}: {tr['size']} · 프레임 {tr['frames']}장({tr['bytes'] / 1e6:.1f}MB, 정지 화면 {tr['stills']}장) · "
            f"움직일 때 {tr['motion_fps']}fps(받은 간격 기준 {tr['recv_motion_fps']}fps, 받는 지연 중간 {tr['delay_ms'][0]}ms·95% {tr['delay_ms'][1]}ms·최대 {tr['delay_ms'][2]}ms) · "
            f"누름 {tr['clicks']} · 터치 {tr['taps']} · 대화 상자 {tr['dialogs']}")
    if warn:
        say(f"  경고: 읽을 시간이 모자란 자막 {warn}개 — 그 뒤에 await studio.hold() 를 넣으세요.")
    return info


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description="시연 영상 검수 도구")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sheet", help="모아 보기 PNG")
    s.add_argument("ref", help="mp4 경로 또는 장면 id")
    s.add_argument("--every", type=float, default=2.0)
    s.add_argument("--at", default="", help="쉼표로 나눈 시각들(초) — 주면 --every 대신 쓴다")
    s.add_argument("--cols", type=int, default=3)
    s.add_argument("--rows", type=int, default=3)
    s.add_argument("--cell", default="640x360")
    s.add_argument("--out", default=None, help="출력 폴더")
    f = sub.add_parser("frame", help="한 시각의 원본 크기 프레임")
    f.add_argument("ref")
    f.add_argument("seconds", type=float)
    f.add_argument("--out", default=None)
    i = sub.add_parser("info", help="길이·자막 표시 시간 등")
    i.add_argument("ref")
    a = ap.parse_args()
    if a.cmd == "sheet":
        cw, ch = (int(v) for v in a.cell.lower().split("x"))
        at = [float(x) for x in a.at.split(",") if x.strip()] or None
        for p in make_sheets(a.ref, every=a.every, at=at, cols=a.cols, rows=a.rows, out_dir=a.out, cell=(cw, ch)):
            print(p)
    elif a.cmd == "frame":
        print(save_frame(a.ref, a.seconds, a.out))
    else:
        p = Path(a.ref)
        if p.suffix.lower() == ".mp4" or p.is_file():
            v = probe(p, count=True)
            print(f"{p}: {v['codec']} {v['width']}x{v['height']} {v['fps']}fps · {v['frames']}프레임 {v['duration']:.2f}초 · "
                  f"{v['bytes'] / 1e6:.2f}MB · {v['mbps']:.2f}Mbps")
        else:
            print_take_info(a.ref)
    return 0


if __name__ == "__main__":
    sys.exit(main())
