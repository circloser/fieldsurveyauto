# -*- coding: utf-8 -*-
"""영상에 음성 트랙 얹기 — H.264(avc1) + AAC 48kHz mp4. Windows 내장 변환기(WinRT)만 쓴다(ffmpeg 없이).

    from tools.demo_audio import mux
    r = mux("inter.mp4", "narration.wav", "out/demo_narrated.mp4", silent="out/demo_silent.mp4")   # 이미 만든 무음판에 음성만 붙이기(권장)
    r = mux("inter.mp4", "narration.wav", "out/demo_narrated.mp4", bitrate=4_000_000, fps=30)      # 무음판 없이 — 중간 파일을 한 번 인코딩
    r["ok"], r["duration"], r["problems"], r["seconds"]

두 가지 길(method):
  · "remux"(기본, "auto" 도 같다) — 무음 H.264 mp4(transcode.ps1 의 결과)의 영상 트랙은 그대로 두고, wav 만 AAC 로 인코딩해
               (audio.ps1) 파이썬으로 한 파일로 묶는다(mp4.remux). silent 를 주면 영상을 다시 인코딩하지 않으니 무음판과 화면이
               비트 단위로 같고 몇 초면 끝난다. silent 를 주지 않으면 중간 파일을 transcode.ps1 로 먼저 무음 H.264 로 만든다.
  · "render" — mux.ps1(WinRT MediaComposition): 중간 파일(cv2 mp4v) + wav 를 한 번에 H.264 + AAC 로 렌더한다. Windows 가 그때
               고르는 인코더에 따라 5분 영상에 3분~13분이 걸렸다(README 의 측정값) — 느리고 들쭉날쭉해서 기본으로 쓰지 않는다.

출력 경로에 한글이 있어도 된다 — ASCII 임시 이름(build/demo_video/audio_tmp)으로 만든 뒤 파이썬이 옮긴다.
끝나면 트랙(avc1 + mp4a)·길이·프레임 수를 검사해 돌려준다(ok 가 False 면 problems 에 까닭).
"""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import numpy as np

from . import mp4
from .common import PKG, SR, dbfs, is_ascii, ps_fields, read_wav, remove_quiet, resample, rms, run_ps, tmp_path, write_wav

BITRATE = 4_000_000             # 영상 비트레이트(무음판과 같은 값을 써야 화면이 같다)
AUDIO_BITRATE = 160_000         # AAC 비트레이트
AAC_FRAME = 1024


class MuxError(RuntimeError):
    pass


def _ps(script: str, args: list[str], what: str, timeout: float) -> dict:
    code, text = run_ps(PKG / script, args, timeout)
    f = ps_fields(text, "RESULT")
    if code != 0 or not f or f.get("status") not in ("OK", "None"):
        err = next((ln.strip() for ln in reversed(text.splitlines()) if ln.strip().startswith(("ERROR", "RESULT", "TIMEOUT"))),
                   text[-300:] or f"종료 코드 {code}")
        raise MuxError(f"{what} 실패({script}) — {err}")
    return f


def _ascii_in(path: Path, tag: str) -> tuple[Path, Path | None]:
    """PowerShell 에 넘길 입력 — 경로에 한글이 있으면 ASCII 임시 이름으로(하드 링크, 안 되면 복사). → (쓸 경로, 지울 임시 경로)."""
    if is_ascii(path):
        return path, None
    tmp = tmp_path(tag, path.suffix.lower())
    try:
        os.link(path, tmp)
    except OSError:
        shutil.copyfile(path, tmp)
    return tmp, tmp


def _move(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError:                         # 다른 드라이브
        shutil.copyfile(src, dst)
        src.unlink()


def video_facts(path) -> dict:
    """영상 파일의 프레임 수·길이·코덱 — mp4 면 상자에서, 아니면(avi 등) cv2 로."""
    try:
        v = mp4.track(mp4.info(path), "vide")
        if v and v.get("samples"):
            return {"frames": int(v["samples"]), "duration": float(v["duration"]), "codec": v.get("codec"), "fps": v.get("fps"),
                    "wh": v.get("wh")}
    except (mp4.Mp4Error, OSError, ValueError, IndexError):
        pass
    import cv2
    use, tmp = _ascii_in(Path(path), "probe")
    try:
        cap = cv2.VideoCapture(str(use))
        if not cap.isOpened():
            raise MuxError(f"영상을 열지 못했습니다: {path}")
        n, fps = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)), float(cap.get(cv2.CAP_PROP_FPS))
        wh = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        cap.release()
    finally:
        remove_quiet(tmp)
    return {"frames": n, "duration": n / fps if fps else 0.0, "codec": None, "fps": fps, "wh": wh}


def transcode_silent(video_path, out_mp4, bitrate: int = BITRATE, fps: int = 30, width: int = 1920, height: int = 1080,
                     hardware: bool = True) -> dict:
    """중간 파일 → 무음 H.264 mp4(transcode.ps1 — 영상 도구의 무음판과 같은 방식·설정)."""
    src, src_tmp = _ascii_in(Path(video_path), "tin")
    tmp = tmp_path("silent", ".mp4")
    try:
        dur = video_facts(src)["duration"]
        f = _ps("transcode.ps1", ["-In", str(src), "-Out", str(tmp), "-Bitrate", str(int(bitrate)), "-Fps", str(int(fps)),
                                  "-Width", str(int(width)), "-Height", str(int(height))] + ([] if hardware else ["-NoHardware"]),
                "무음 H.264 변환", max(300.0, dur * 10 + 120))
        _move(tmp, Path(out_mp4))
    finally:
        remove_quiet(src_tmp, tmp)
    return {"path": str(out_mp4), "seconds": float(f.get("seconds", 0)), **video_facts(out_mp4)}


def encode_aac(wav_path, out_m4a, bitrate: int = AUDIO_BITRATE, channels: int = 2) -> dict:
    """WAV → AAC(.m4a, 48kHz) — audio.ps1."""
    src, src_tmp = _ascii_in(Path(wav_path), "ain")
    tmp = tmp_path("aac", ".m4a")
    try:
        f = _ps("audio.ps1", ["-In", str(src), "-Out", str(tmp), "-Format", "aac", "-Bitrate", str(int(bitrate)),
                              "-Channels", str(int(channels)), "-SampleRate", str(SR)], "AAC 인코딩", 600.0)
        _move(tmp, Path(out_m4a))
    finally:
        remove_quiet(src_tmp, tmp)
    return {"path": str(out_m4a), "seconds": float(f.get("seconds", 0))}


def _fit_wav(wav_path: Path, samples: int, warnings: list[str]) -> Path:
    """음성 트랙을 정확히 samples 표본(48kHz mono)으로 맞춘 임시 WAV — 짧으면 무음을 붙이고, 길면 자른다."""
    x, sr = read_wav(wav_path)
    if sr != SR:
        x = resample(x, sr, SR)
    if len(x) > samples:
        cut = x[samples:]
        if len(cut) > SR * 0.05:
            loud = dbfs(rms(cut)) > -60.0
            warnings.append(f"음성 트랙이 영상보다 {len(cut) / SR:.2f}초 깁니다 — 잘랐습니다"
                            + ("(잘린 부분에 소리가 있습니다)." if loud else "(잘린 부분은 무음)."))
        x = x[:samples]
    elif len(x) < samples:
        if samples - len(x) > SR * 0.05:
            warnings.append(f"음성 트랙이 영상보다 {(samples - len(x)) / SR:.2f}초 짧습니다 — 끝에 무음을 붙였습니다.")
        x = np.concatenate([x, np.zeros(samples - len(x), np.float32)])
    return write_wav(tmp_path("fit", ".wav"), x, SR)


def mux(video_path, wav_path, out_mp4, bitrate: int = BITRATE, fps: int = 30, *, method: str = "auto", silent=None,
        audio_bitrate: int = AUDIO_BITRATE, width: int = 1920, height: int = 1080, tolerance: float = 0.05) -> dict:
    """영상에 음성 트랙(wav)을 얹어 H.264 + AAC mp4 를 만든다 → {ok, out, method, duration, video, audio, problems, warnings, seconds, steps}.

    video_path  중간 파일(cv2 mp4v 등). remux 에 silent 를 주면 None 이어도 된다(주면 프레임 수를 견준다).
    wav_path    build_track 이 만든 음성 트랙(영상 길이와 같아야 한다 — 다르면 맞추고 warnings 에 적는다).
    silent      이미 만든 무음 H.264 mp4 — 주면 그 영상 트랙을 그대로 쓴다(다시 인코딩하지 않는다).
    """
    if method not in ("auto", "render", "remux"):
        raise ValueError("method 는 'auto' · 'render' · 'remux' 가운데 하나입니다.")
    if method == "auto":
        method = "remux"
    if method == "render" and silent is not None:
        raise ValueError("render 는 중간 파일을 다시 인코딩합니다 — silent(무음판)를 쓰려면 method='remux' 로 하세요.")
    if method == "render" and video_path is None:
        raise ValueError("render 에는 video_path(중간 파일)가 필요합니다.")
    if method == "remux" and video_path is None and silent is None:
        raise ValueError("video_path 나 silent 가운데 하나는 있어야 합니다.")
    wav_path, out_mp4 = Path(wav_path), Path(out_mp4)
    for p in (video_path, wav_path, silent):
        if p is not None and not Path(p).is_file():
            raise FileNotFoundError(str(p))
    t_all = time.perf_counter()
    steps: dict[str, float] = {}
    warnings: list[str] = []
    temps: list[Path | None] = []
    out_tmp = tmp_path("mux", ".mp4")
    temps.append(out_tmp)
    try:
        src = video_facts(video_path) if video_path is not None else None
        if method == "render":
            expected = src["frames"] / fps if src["frames"] else src["duration"]
            v_in, v_tmp = _ascii_in(Path(video_path), "vin")
            temps.append(v_tmp)
            fit = _fit_wav(wav_path, int(round(expected * SR)), warnings)
            temps.append(fit)
            t0 = time.perf_counter()
            _ps("mux.ps1", ["-Video", str(v_in), "-Audio", str(fit), "-Out", str(out_tmp), "-Bitrate", str(int(bitrate)),
                            "-AudioBitrate", str(int(audio_bitrate)), "-Fps", str(int(fps)), "-Width", str(int(width)),
                            "-Height", str(int(height))], "렌더", max(600.0, expected * 12 + 180))
            steps["render"] = round(time.perf_counter() - t0, 2)
        else:
            if silent is None:
                t0 = time.perf_counter()
                silent_use = tmp_path("silent", ".mp4")
                temps.append(silent_use)
                tr = transcode_silent(video_path, silent_use, bitrate=bitrate, fps=fps, width=width, height=height)
                steps["transcode"] = round(time.perf_counter() - t0, 2)
                steps["transcode_encode"] = tr["seconds"]          # 그 가운데 인코딩 자체(나머지는 PowerShell·변환기 준비)
            else:
                silent_use = Path(silent)
            sv = video_facts(silent_use)
            if sv.get("codec") != "avc1":
                raise MuxError(f"무음판의 영상 트랙이 H.264(avc1)가 아닙니다: {silent_use}")
            if src and src["frames"] and sv["frames"] != src["frames"]:
                raise MuxError(f"무음판과 중간 파일의 프레임 수가 다릅니다({sv['frames']} / {src['frames']}) — 같은 영상이 아닙니다.")
            expected = sv["duration"]                    # 묶기만 하므로 길이는 무음판 그대로(fps 인자와 상관없다)
            src = src or sv
            # AAC 는 1024 표본 단위 — 음성이 영상보다 길어지지 않게(길이가 무음판과 같게) 프레임 경계에서 끊는다
            fit = _fit_wav(wav_path, int(sv["duration"] * SR) // AAC_FRAME * AAC_FRAME, warnings)
            temps.append(fit)
            m4a = tmp_path("aac", ".m4a")
            temps.append(m4a)
            t0 = time.perf_counter()
            encode_aac(fit, m4a, bitrate=audio_bitrate)
            steps["aac"] = round(time.perf_counter() - t0, 2)
            t0 = time.perf_counter()
            mp4.remux(silent_use, m4a, out_tmp)
            steps["remux"] = round(time.perf_counter() - t0, 2)

        info = mp4.info(out_tmp)
        v, a = mp4.track(info, "vide"), mp4.track(info, "soun")
        problems = []
        if not v or v.get("codec") != "avc1":
            problems.append(f"영상 트랙이 H.264(avc1)가 아닙니다({v.get('codec') if v else '없음'}).")
        if not a or a.get("codec") != "mp4a":
            problems.append(f"음성 트랙이 AAC(mp4a)가 아닙니다({a.get('codec') if a else '없음'}).")
        if v and abs(v["duration"] - expected) > tolerance:
            problems.append(f"영상 길이가 다릅니다(기대 {expected:.3f}초 / 결과 {v['duration']:.3f}초).")
        if a and abs(a["duration"] - expected) > tolerance:
            problems.append(f"음성 길이가 다릅니다(기대 {expected:.3f}초 / 결과 {a['duration']:.3f}초).")
        if abs(info["duration"] - expected) > tolerance:
            problems.append(f"전체 길이가 다릅니다(기대 {expected:.3f}초 / 결과 {info['duration']:.3f}초).")
        if v and src and src.get("frames") and v.get("samples") != src["frames"]:
            problems.append(f"프레임 수가 다릅니다(원본 {src['frames']} / 결과 {v.get('samples')}).")
        if a and a.get("audio") and a["audio"][2] != SR:
            problems.append(f"음성 표본율이 48kHz 가 아닙니다({a['audio'][2]}).")
        _move(out_tmp, out_mp4)
        info["path"] = str(out_mp4)
        return {"ok": not problems, "out": str(out_mp4), "method": method, "duration": info["duration"], "expected": expected,
                "video": v, "audio": a, "problems": problems, "warnings": warnings, "steps": steps,
                "seconds": round(time.perf_counter() - t_all, 2), "size": out_mp4.stat().st_size, "info": info}
    finally:
        remove_quiet(*temps)
