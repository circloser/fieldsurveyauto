# -*- coding: utf-8 -*-
"""검증 도구 — 만든 mp4 를 다시 열어 트랙·길이·싱크·화질을 확인한다.

    from tools.demo_audio import mp4info, extract_audio, measure_sync, compare_video
    mp4info("out.mp4")                              # 트랙(avc1 + mp4a)·코덱·길이·표본 수
    extract_audio("out.mp4", "out_audio.wav")       # 음성만 WAV 로(WinRT MediaTranscoder — audio.ps1)
    measure_sync("out.mp4", events)                 # 각 클립이 실제로 시작하는 시각 − 의도한 시각
    compare_video(src, silent, narrated)            # 무음판·음성판의 프레임 수·길이·화질(PSNR)·영상 스트림 일치
"""
from __future__ import annotations

import hashlib
import math
import time
from pathlib import Path

import numpy as np

from . import mp4
from .common import PKG, SR, envelope, is_ascii, ps_fields, read_wav, remove_quiet, resample, run_ps, tmp_path

SYNC_TOLERANCE = 0.06           # 싱크 허용 오차(초)


def mp4info(path) -> dict:
    """mp4 상자를 읽어 트랙·코덱·길이를 돌려준다(mp4.info)."""
    return mp4.info(path)


def extract_audio(mp4_path, out_wav, channels: int = 1) -> dict:
    """mp4(또는 m4a)의 음성 트랙을 48kHz 16bit PCM WAV 로 뽑는다 → {path, duration, seconds}."""
    import os
    import shutil
    src, out_wav = Path(mp4_path), Path(out_wav)
    if not src.is_file():
        raise FileNotFoundError(str(src))
    link = None
    if not is_ascii(src):
        link = tmp_path("xin", src.suffix.lower())
        try:
            os.link(src, link)
        except OSError:
            shutil.copyfile(src, link)
    tmp = tmp_path("xa", ".wav")
    try:
        t0 = time.perf_counter()
        code, text = run_ps(PKG / "audio.ps1", ["-In", str(link or src), "-Out", str(tmp), "-Format", "wav",
                                                "-Channels", str(int(channels)), "-SampleRate", str(SR)], 900.0)
        if code != 0 or not ps_fields(text, "RESULT"):
            err = next((ln.strip() for ln in reversed(text.splitlines()) if ln.strip().startswith(("ERROR", "TIMEOUT"))), text[-300:])
            raise RuntimeError(f"음성 뽑기 실패(audio.ps1) — {err}")
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(tmp, out_wav)
        except OSError:
            shutil.copyfile(tmp, out_wav)
        x, sr = read_wav(out_wav)
        return {"path": str(out_wav), "duration": len(x) / sr, "seconds": round(time.perf_counter() - t0, 2)}
    finally:
        remove_quiet(link, tmp)


# ---------------------------------------------------------------- 싱크
def _xcorr_lag(seg: np.ndarray, ref: np.ndarray) -> tuple[int, float]:
    """seg 안에서 ref 가 가장 잘 맞는 위치(표본)와 그때의 정규화 상관(0~1)."""
    n = 1 << int(math.ceil(math.log2(len(seg) + len(ref))))
    c = np.fft.irfft(np.fft.rfft(seg, n) * np.conj(np.fft.rfft(ref, n)), n)[:max(1, len(seg) - len(ref) + 1)]
    lag = int(np.argmax(c))
    win = seg[lag:lag + len(ref)]
    den = math.sqrt(float(np.dot(ref, ref)) * float(np.dot(win, win)))
    return lag, (float(c[lag]) / den if den > 0 else 0.0)


def _onset(x: np.ndarray, sr: int) -> int | None:
    """첫 소리가 나는 표본 — 짧은 구간 RMS 가 가장 큰 값의 10%(−20dB)를 처음 넘는 곳."""
    env = envelope(x, sr, 0.005)
    if len(env) == 0 or env.max() < 10 ** (-60 / 20):
        return None
    return int(np.argmax(env > env.max() * 0.1))


def _event_clips(events, narrator=None) -> list[tuple[float, Path, str]]:
    """이벤트 목록 → [(시각, 클립 WAV, 이름)]. {"t", "text"[, "say"]} 는 내레이터의 캐시에서 클립을 찾는다(없으면 합성한다)."""
    out = []
    for i, ev in enumerate(events):
        if isinstance(ev, dict):
            t = float(ev.get("t", ev.get("start")))
            src = ev.get("clip") or ev.get("wav") or ev.get("path")
            if src is None:
                if narrator is None:
                    from .tts import Narrator
                    narrator = Narrator()
                src = narrator.clip(ev["text"], ev.get("say"))
            name = " ".join(str(ev.get("text", "")).split())[:20]
        else:
            t, src = float(ev[0]), ev[1]
            name = " ".join(str(getattr(src, "text", "")).split())[:20]
        out.append((t, Path(getattr(src, "path", src)), name or f"#{i + 1}"))
    return out


def measure_sync(mp4_path, events, narrator=None, search_s: float = 1.0, tolerance: float = SYNC_TOLERANCE, audio_wav=None) -> dict:
    """영상에서 음성을 뽑아, 각 클립이 실제로 시작하는 시각을 재서 의도한 시각과의 차이를 돌려준다.

    events = [{"t": 1.2, "text": "자막", "say": "읽기용(선택)"}, …] 또는 [(1.2, wav 경로 | Clip), …].
    잰 방법 두 가지: 교차상관(뽑은 음성에서 클립 파형이 가장 잘 맞는 위치 — error) · 에너지 온셋(첫 소리가 나는 곳 — onset_error).
    → {"events": [{t, measured, error, onset_error, corr, name}], "max_abs_error", "mean_error", "ok"}.
    audio_wav 를 주면 뽑지 않고 그 WAV 를 쓴다(이미 뽑아 둔 경우).
    """
    tmp = None
    if audio_wav is None:
        tmp = tmp_path("sync", ".wav")
        extract_audio(mp4_path, tmp)
        audio_wav = tmp
    try:
        full, sr = read_wav(audio_wav)
    finally:
        remove_quiet(tmp)
    if sr != SR:
        full = resample(full, sr, SR)
    rows, prev_end = [], 0
    for t, wav, name in sorted(_event_clips(events, narrator), key=lambda e: e[0]):
        ref, rsr = read_wav(wav)
        if rsr != SR:
            ref = resample(ref, rsr, SR)
        a = max(0, int(round((t - search_s) * SR)))
        b = min(len(full), int(round((t + search_s) * SR)) + len(ref))
        seg = full[a:b]
        row = {"t": t, "name": name, "measured": None, "error": None, "onset_error": None, "corr": 0.0}
        start = int(round(t * SR))
        if len(seg) >= len(ref) and float(np.abs(seg).max(initial=0.0)) > 1e-4:
            lag, corr = _xcorr_lag(seg, ref)
            row["measured"] = round((a + lag) / SR, 5)
            row["error"] = round((a + lag) / SR - t, 5)
            row["corr"] = round(corr, 4)
            # 온셋: 의도한 시각 0.3초 앞(앞 클립이 끝난 뒤)부터 클립 길이만큼에서 첫 소리를 찾는다
            pre = min(start - prev_end, int(0.3 * SR))
            on_ref = _onset(ref, SR)
            if pre > 0 and on_ref is not None:
                on_seg = _onset(full[start - pre:start + len(ref)], SR)
                if on_seg is not None:
                    row["onset_error"] = round((on_seg - pre - on_ref) / SR, 5)
        prev_end = start + len(ref)
        rows.append(row)
    errs = [r["error"] for r in rows if r["error"] is not None]
    worst = max((abs(e) for e in errs), default=None)
    return {"events": rows, "audio_s": round(len(full) / SR, 4), "max_abs_error": worst,
            "mean_error": (round(float(np.mean(errs)), 5) if errs else None), "tolerance": tolerance,
            "ok": bool(rows) and len(errs) == len(rows) and worst <= tolerance and all(r["corr"] >= 0.5 for r in rows)}


# ---------------------------------------------------------------- 화질·프레임
def _psnr(a: np.ndarray, b: np.ndarray) -> float:
    mse = float(np.mean((a.astype(np.float32) - b.astype(np.float32)) ** 2))
    return 99.0 if mse == 0 else 10.0 * math.log10(255.0 * 255.0 / mse)


def video_stream_hash(path, pictures_only: bool = False) -> str:
    """영상 트랙의 표본 바이트 전체의 SHA-256 — 두 파일의 화면이 비트 단위로 같은지 볼 때 쓴다.

    pictures_only=True 면 그림 자료(H.264 슬라이스 NAL 1~5)만 센다 — 인코더가 비트레이트를 채우려고 넣는 채움 자료(NAL 12)나
    SEI 의 차이는 화면과 상관없으므로 무시한다.
    """
    _ftyp, moov, _top = mp4.load(path)
    trak = next(t for t in moov.all(b"trak") if mp4._handler(t) == "vide")
    s = mp4._samples(trak)
    nls = 4
    if pictures_only:
        stsd = trak.find(b"mdia", b"minf", b"stbl", b"stsd").data
        k = stsd.find(b"avcC")
        if k < 0:
            raise ValueError("H.264(avcC) 영상이 아닙니다.")
        nls = (stsd[k + 8] & 3) + 1
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for o, z in zip(s["offsets"], s["sizes"]):
            f.seek(int(o))
            d = f.read(int(z))
            if not pictures_only:
                h.update(d)
                continue
            p = 0
            while p + nls <= len(d):
                n = int.from_bytes(d[p:p + nls], "big")
                if 1 <= (d[p + nls] & 31) <= 5:
                    h.update(d[p + nls:p + nls + n])
                p += nls + n
    return h.hexdigest()


def _decode(path, step: int):
    """영상을 처음부터 끝까지 읽으며 step 번째마다 프레임을 돌려준다(전체 프레임 수도 센다)."""
    import cv2
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise OSError(f"영상을 열지 못했습니다: {path}")
    i = 0
    while True:
        if i % step == 0:
            ok, fr = cap.read()
            if not ok:
                break
            yield i, fr
        elif not cap.grab():
            break
        i += 1
    cap.release()
    yield -1, i


def frame_offsets(source, encoded, at=(30, 211, 452, 673)) -> list[int | None]:
    """인코딩 결과의 k번째 프레임이 원본의 몇 번째 프레임과 가장 닮았는가(−1·0·+1 가운데) — 모두 0 이어야 프레임이 밀리지 않은 것이다.
    (프레임마다 화면이 달라지는 영상에서만 뜻이 있다.)"""
    import cv2
    want = sorted({k + d for k in at for d in (-1, 0, 1) if k + d >= 0})
    src: dict[int, np.ndarray] = {}
    cap = cv2.VideoCapture(str(source))
    i = 0
    while i <= want[-1]:
        if i in want:
            ok, fr = cap.read()
            if not ok:
                break
            src[i] = fr
        elif not cap.grab():
            break
        i += 1
    cap.release()
    out: list[int | None] = []
    cap = cv2.VideoCapture(str(encoded))
    i, todo = 0, sorted(at)
    while todo and i <= todo[-1]:
        if i == todo[0]:
            ok, fr = cap.read()
            if not ok:
                break
            cands = [(d, _psnr(src[i + d], fr)) for d in (-1, 0, 1) if (i + d) in src]
            out.append(max(cands, key=lambda c: c[1])[0] if cands else None)
            todo.pop(0)
        elif not cap.grab():
            break
        i += 1
    cap.release()
    return out + [None] * (len(at) - len(out))


def compare_video(source, silent, narrated, step: int = 15) -> dict:
    """같은 중간 파일(source)에서 만든 무음판과 음성판을 견준다 — 영상 길이·프레임 수·fps, 원본 대비 화질(PSNR, step 프레임마다),
    두 판끼리의 PSNR(99 = 완전히 같음), 영상 스트림이 비트 단위로 같은지(identical_stream · identical_pictures)."""
    out: dict = {"step": step}
    frames: dict[str, dict[int, np.ndarray]] = {}
    for name, p in (("source", source), ("silent", silent), ("narrated", narrated)):
        frames[name] = {}
        for i, fr in _decode(p, step):
            if i < 0:
                out[f"{name}_frames"] = fr
            else:
                frames[name][i] = fr
    for name, p in (("silent", silent), ("narrated", narrated)):
        v = mp4.track(mp4.info(p), "vide")
        out[f"{name}_video_s"] = v["duration"]
        out[f"{name}_samples"] = v["samples"]
        out[f"{name}_fps"] = v.get("fps")
        common = sorted(set(frames["source"]) & set(frames[name]))
        ps = [_psnr(frames["source"][i], frames[name][i]) for i in common]
        out[f"{name}_psnr_mean"] = round(float(np.mean(ps)), 3) if ps else None
        out[f"{name}_psnr_min"] = round(float(np.min(ps)), 3) if ps else None
    common = sorted(set(frames["silent"]) & set(frames["narrated"]))
    ps = [_psnr(frames["silent"][i], frames["narrated"][i]) for i in common]
    out["between_psnr_min"] = round(float(np.min(ps)), 3) if ps else None
    out["compared_frames"] = len(common)
    out["identical_stream"] = video_stream_hash(silent) == video_stream_hash(narrated)                 # 표본 바이트 전체
    out["identical_pictures"] = video_stream_hash(silent, True) == video_stream_hash(narrated, True)   # 그림 자료만(채움 자료 무시)
    n = out.get("source_frames") or 0
    at = tuple(k for k in (30, 211, 452, 673, 2000, 5000, 8000) if k < n - 1)
    out["frame_offsets_silent"] = frame_offsets(source, silent, at)
    out["frame_offsets_narrated"] = frame_offsets(source, narrated, at)
    return out
