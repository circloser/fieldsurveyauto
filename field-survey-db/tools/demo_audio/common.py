# -*- coding: utf-8 -*-
"""시연 영상 내레이션 도구 공통 — 경로·규격 상수, WAV 읽기·쓰기(numpy), 음량 계산, 안전한 파일 바꿔치기, PowerShell 실행.

산출물은 모두 build/demo_video 아래(ASCII 경로)에만 만든다. 앱 코드·실제 data/·dist/·설정 파일은 건드리지 않는다.
"""
from __future__ import annotations

import itertools
import math
import os
import random
import struct
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np

PKG = Path(__file__).resolve().parent
ROOT = PKG.parents[1]                       # field-survey-db
BUILD = ROOT / "build" / "demo_video"
TTS_CACHE = BUILD / "tts_cache"             # 합성한 클립(같은 문장은 다시 합성하지 않는다)
TMP = BUILD / "audio_tmp"                   # 렌더·변환 중간 파일(ASCII 이름) — 끝나면 지운다
TEST = BUILD / "audio_test"                 # 자체 검증(selftest) 산출물

SR = 48000                                  # 음성 트랙 표본율(16bit mono)
FPS = 30


def log(*a) -> None:
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def utf8_console() -> None:
    """콘솔이 cp949 여도 한글·기호를 찍다 죽지 않게."""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


def is_ascii(path) -> bool:
    try:
        str(path).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


_tmp_seq = itertools.count(1)


def tmp_path(tag: str, suffix: str) -> Path:
    """build/demo_video/audio_tmp 아래의 겹치지 않는 ASCII 임시 경로(파일은 만들지 않는다).
    Windows 시계는 굵어서(잇따른 호출이 같은 값) 시각만으로는 겹친다 — 프로세스 번호 + 일련번호를 함께 쓴다."""
    TMP.mkdir(parents=True, exist_ok=True)
    return TMP / f"{tag}_{os.getpid()}_{int(time.time()) % 100000:05d}_{next(_tmp_seq):03d}{suffix}"


def remove_quiet(*paths) -> None:
    for p in paths:
        try:
            if p:
                Path(p).unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- 안전한 쓰기·읽기(여러 프로세스가 같은 파일을 다룰 때)
class FileBusyError(OSError):
    """출력 파일을 바꿀 수 없다 — 다른 프로그램이 열고 있거나, 그 이름이 폴더다."""


def _part_name(path: Path) -> Path:
    """같은 폴더의 임시 이름 — 프로세스·스레드·일련번호가 들어가 다른 쓰기와 겹치지 않는다."""
    return path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident() & 0xFFFF:04x}-{next(_tmp_seq)}.tmp")


def replace_file(tmp, dst, wait_s: float = 3.0) -> None:
    """tmp → dst 바꿔치기. Windows 에서는 다른 프로세스가 dst 를 읽는 순간 PermissionError 가 난다 — 잠깐씩 쉬며 다시 한다.
    끝내 안 되면 tmp 를 지우고 FileBusyError."""
    tmp, dst = Path(tmp), Path(dst)
    deadline = time.monotonic() + wait_s
    pause = 0.01
    while True:
        try:
            os.replace(tmp, dst)
            return
        except PermissionError as e:
            if dst.is_dir() or time.monotonic() >= deadline:
                remove_quiet(tmp)
                why = "그 이름의 폴더가 있습니다" if dst.is_dir() else "다른 프로그램이 열고 있습니다"
                raise FileBusyError(f"출력 파일을 바꿀 수 없습니다({why}): {dst}") from e
            time.sleep(pause + random.uniform(0, pause))
            pause = min(pause * 1.6, 0.12)
        except OSError:
            remove_quiet(tmp)
            raise


def write_bytes_atomic(path, data: bytes, wait_s: float = 3.0) -> Path:
    """임시 이름에 쓴 뒤 바꿔치기 — 읽는 쪽이 반쯤 쓴 파일을 보지 않는다. 실패하면 임시 파일을 남기지 않는다."""
    path = Path(path)
    if path.is_dir():
        raise FileBusyError(f"출력 파일을 쓸 수 없습니다(그 이름의 폴더가 있습니다): {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _part_name(path)
    try:
        tmp.write_bytes(data)
    except BaseException:
        remove_quiet(tmp)
        raise
    replace_file(tmp, path, wait_s)
    return path


def read_bytes_retry(path, wait_s: float = 2.0) -> bytes:
    """파일 읽기 — 다른 프로세스가 막 바꿔치기하는 순간의 PermissionError 는 잠깐 쉬고 다시 읽는다."""
    path = Path(path)
    deadline = time.monotonic() + wait_s
    pause = 0.01
    while True:
        try:
            return path.read_bytes()
        except PermissionError:
            if path.is_dir() or time.monotonic() >= deadline:
                raise
            time.sleep(pause + random.uniform(0, pause))
            pause = min(pause * 1.6, 0.12)


def purge_stale_parts(folder, older_s: float = 3600.0) -> int:
    """폴더에 남은 오래된 임시 파일(*.tmp — 쓰다가 죽은 프로세스의 것)을 지운다 → 지운 개수."""
    n, now = 0, time.time()
    try:
        for p in Path(folder).glob("*.tmp"):
            try:
                if now - p.stat().st_mtime > older_s:
                    p.unlink()
                    n += 1
            except OSError:
                pass
    except OSError:
        pass
    return n


def pid_alive(pid: int) -> bool:
    """그 번호의 프로세스가 살아 있는가(잠금 파일의 주인이 죽었는지 볼 때). 알 수 없으면 True."""
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return True
    try:                                    # Windows 의 os.kill(pid, 0) 은 프로세스를 끝내 버린다 — 핸들로 묻는다
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        h = k.OpenProcess(0x1000, False, pid)           # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5         # 접근 거부 = 있기는 하다
        try:
            code = wintypes.DWORD()
            k.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
            if not k.GetExitCodeProcess(h, ctypes.byref(code)):
                return True
            return code.value == 259                    # STILL_ACTIVE
        finally:
            k.CloseHandle.argtypes = (wintypes.HANDLE,)
            k.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return True


# ---------------------------------------------------------------- WAV
def _wav_layout(head: bytes, total: int) -> dict | None:
    """WAV 머리(파일 앞부분) → {fmt, data_at, data_size(머리에 적힌 값), …}. WAV 가 아니면 None."""
    if len(head) < 12 or head[:4] not in (b"RIFF", b"RF64") or head[8:12] != b"WAVE":
        return None
    pos, fmt = 12, None
    while pos + 8 <= len(head):
        cid, size = struct.unpack("<4sI", head[pos:pos + 8])
        start = pos + 8
        if cid == b"fmt ":
            fmt = head[start:start + size]
        elif cid == b"data":
            if fmt is None or len(fmt) < 16:
                return None
            tag, ch, sr, _rate, align, bits = struct.unpack("<HHIIHH", fmt[:16])
            if tag == 0xFFFE and len(fmt) >= 26:
                tag = struct.unpack("<H", fmt[24:26])[0]
            return {"tag": tag, "channels": ch, "sr": sr, "align": align, "bits": bits, "data_at": start, "data_size": size,
                    "file_size": total}
        pos = start + size + (size & 1)
    return None


def wav_probe(path) -> dict | None:
    """WAV 파일의 머리만 읽어 온전한지 본다 → {frames, sr, channels, bits, bytes} 또는 None(없음·WAV 아님·잘림).

    머리에 적힌 data 길이와 실제 파일 크기가 맞아야 온전한 것으로 친다(반 토막 난 캐시 파일을 걸러 낸다).
    """
    path = Path(path)
    try:
        total = path.stat().st_size
        if total < 44:
            return None
        with open(path, "rb") as f:
            head = f.read(65536)
    except OSError:
        return None
    lay = _wav_layout(head, total)
    if not lay or lay["channels"] < 1 or lay["align"] < 1 or lay["sr"] < 1:
        return None
    have = total - lay["data_at"]
    if lay["data_size"] in (0, 0xFFFFFFFF) or lay["data_size"] > have or have - lay["data_size"] > 1024:
        return None                          # 길이를 적지 않았거나(스트리밍), 적힌 것보다 짧거나(잘림), 뒤에 엉뚱한 것이 붙음
    frames = lay["data_size"] // lay["align"]
    if frames < 1:
        return None
    return {"frames": frames, "sr": lay["sr"], "channels": lay["channels"], "bits": lay["bits"], "tag": lay["tag"], "bytes": total}


def parse_wav(data: bytes) -> tuple[np.ndarray, int]:
    """WAV 바이트 → (표본 [n, 채널] float32 −1..1, 표본율).

    PCM 8/16/24/32bit, float 32/64bit, 확장 형식(WAVE_FORMAT_EXTENSIBLE — Windows 변환기가 쓴다)을 읽는다.
    data 청크 길이가 0 이거나 파일보다 길면(스트리밍으로 받은 WAV) 파일 끝까지를 표본으로 본다.
    """
    if len(data) < 12 or data[:4] not in (b"RIFF", b"RF64") or data[8:12] != b"WAVE":
        raise ValueError("WAV 가 아닙니다(RIFF/WAVE 머리가 없음)")
    pos, fmt, body = 12, None, None
    while pos + 8 <= len(data):
        cid, size = struct.unpack("<4sI", data[pos:pos + 8])
        start = pos + 8
        if cid == b"fmt ":
            fmt = data[start:start + size]
        elif cid == b"data":
            end = start + size
            if size in (0, 0xFFFFFFFF) or end > len(data):
                end = len(data)
            body = data[start:end]
            break
        pos = start + size + (size & 1)
    if fmt is None or body is None or len(fmt) < 16:
        raise ValueError("WAV 에 fmt/data 청크가 없습니다")
    tag, ch, sr, _rate, align, bits = struct.unpack("<HHIIHH", fmt[:16])
    if tag == 0xFFFE and len(fmt) >= 26:                 # 확장 형식 — 실제 형식은 SubFormat 의 첫 2바이트
        tag = struct.unpack("<H", fmt[24:26])[0]
    if ch < 1 or align < 1:
        raise ValueError("WAV 형식이 이상합니다(채널·블록 크기)")
    n = len(body) // align
    body = body[:n * align]
    if tag == 1 and bits == 16:
        a = np.frombuffer(body, "<i2").astype(np.float32) / 32768.0
    elif tag == 1 and bits == 8:
        a = (np.frombuffer(body, np.uint8).astype(np.float32) - 128.0) / 128.0
    elif tag == 1 and bits == 24:
        raw = np.frombuffer(body, np.uint8).reshape(-1, 3).astype(np.int32)
        v = raw[:, 0] | (raw[:, 1] << 8) | (raw[:, 2] << 16)
        a = (np.where(v >= 1 << 23, v - (1 << 24), v) / 8388608.0).astype(np.float32)
    elif tag == 1 and bits == 32:
        a = (np.frombuffer(body, "<i4") / 2147483648.0).astype(np.float32)
    elif tag == 3 and bits == 32:
        a = np.frombuffer(body, "<f4").astype(np.float32)
    elif tag == 3 and bits == 64:
        a = np.frombuffer(body, "<f8").astype(np.float32)
    else:
        raise ValueError(f"읽을 수 없는 WAV 형식입니다(형식 {tag}, {bits}bit)")
    return a.reshape(-1, ch), int(sr)


def read_wav(path, mono: bool = True) -> tuple[np.ndarray, int]:
    """WAV 파일 → (표본, 표본율). mono=True 면 채널을 평균해 1차원으로. 읽지 못하면 어느 파일인지 적어 ValueError."""
    try:
        a, sr = parse_wav(read_bytes_retry(path))
    except ValueError as e:
        raise ValueError(f"{e}: {path}") from None
    if mono:
        a = a[:, 0].copy() if a.shape[1] == 1 else a.mean(axis=1).astype(np.float32)
    return a, sr


def wav_bytes(x: np.ndarray, sr: int = SR) -> bytes:
    """float 표본(1차원 mono 또는 [n, 채널]) → 16bit PCM WAV 바이트."""
    import io
    x = np.asarray(x)
    ch = 1 if x.ndim == 1 else x.shape[1]
    pcm = np.clip(np.round(x.astype(np.float64) * 32768.0), -32768, 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def write_wav(path, x: np.ndarray, sr: int = SR) -> Path:
    """16bit PCM WAV 로 쓴다 — 임시 이름에 쓴 뒤 바꿔치기(읽는 쪽이 반쯤 쓴 파일을 보지 않게, 실패해도 임시 파일이 남지 않게)."""
    return write_bytes_atomic(path, wav_bytes(x, sr))


def wav_duration(path) -> float:
    a, sr = read_wav(path)
    return len(a) / sr


# ---------------------------------------------------------------- 음량
def dbfs(v: float) -> float:
    return 20.0 * math.log10(max(float(v), 1e-10))


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))) if len(x) else 0.0


def peak(x: np.ndarray) -> float:
    return float(np.max(np.abs(x))) if len(x) else 0.0


def envelope(x: np.ndarray, sr: int, win_s: float = 0.010) -> np.ndarray:
    """표본마다의 짧은 구간 RMS(가운데 맞춘 창) — 말소리 시작·끝 찾기에 쓴다."""
    n = len(x)
    if n == 0:
        return np.zeros(0)
    c = np.concatenate(([0.0], np.cumsum(np.square(x, dtype=np.float64))))
    half = max(1, int(sr * win_s) // 2)
    i = np.arange(n)
    lo, hi = np.maximum(i - half, 0), np.minimum(i + half + 1, n)
    return np.sqrt((c[hi] - c[lo]) / (hi - lo))


def frame_levels(x: np.ndarray, sr: int, win_s: float = 0.02) -> np.ndarray:
    """겹치지 않는 20ms 프레임의 RMS."""
    w = max(1, int(sr * win_s))
    n = len(x) // w
    if n == 0:
        return np.array([rms(x)])
    return np.sqrt(np.mean(np.square(x[:n * w].astype(np.float64)).reshape(n, w), axis=1))


def active_rms(x: np.ndarray, sr: int, gate_db: float = 20.0) -> float:
    """말소리 구간만의 RMS — 문장 안 쉼(쉼표·띄어 읽기)은 빼고 잰다.

    20ms 프레임 가운데 −70dBFS 를 넘는 것들의 평균 에너지에서 gate_db 아래까지를 말소리로 본다.
    쉼이 긴 문장과 짧은 문장의 '들리는 크기'를 같게 맞추려는 것이다(전체 RMS 로 맞추면 쉼이 긴 문장이 더 커진다).
    """
    lv = frame_levels(x, sr)
    on = lv[lv > 10 ** (-70 / 20)]
    if len(on) == 0:
        return 0.0
    ref = math.sqrt(float(np.mean(on ** 2)))
    act = on[on > ref * 10 ** (-gate_db / 20)]
    return math.sqrt(float(np.mean(act ** 2))) if len(act) else ref


def speech_span(x: np.ndarray, sr: int, rel_db: float = 50.0, floor_db: float = -75.0) -> tuple[int, int] | None:
    """말소리가 시작하는 표본과 끝나는 표본(끝은 포함하지 않음) — 가장 큰 소리보다 rel_db 작은 데까지를 말소리로 본다.
    전체가 무음(−60dBFS 아래)이면 None."""
    env = envelope(x, sr)
    top = float(env.max()) if len(env) else 0.0
    if top < 10 ** (-60 / 20):
        return None
    thr = max(top * 10 ** (-rel_db / 20), 10 ** (floor_db / 20))
    on = np.flatnonzero(env > thr)
    return int(on[0]), int(on[-1]) + 1


def resample(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    """표본율 바꾸기(FFT — 주파수 영역에서 자르거나 0 으로 채운다). 짧은 클립용."""
    if sr_in == sr_out or len(x) == 0:
        return np.asarray(x, dtype=np.float32)
    n = len(x)
    m = int(round(n * sr_out / sr_in))
    spec = np.fft.rfft(np.asarray(x, dtype=np.float64))
    out = np.zeros(m // 2 + 1, dtype=np.complex128)
    k = min(len(out), len(spec))
    out[:k] = spec[:k]
    return (np.fft.irfft(out, m) * (m / n)).astype(np.float32)


def fade_edges(x: np.ndarray, sr: int, fade_in: float, fade_out: float) -> np.ndarray:
    """앞뒤를 부드럽게(코사인 곡선) — 클립 경계에서 딸깍 소리가 나지 않게."""
    y = np.array(x, dtype=np.float32, copy=True)
    a = min(int(sr * fade_in), len(y) // 2)
    b = min(int(sr * fade_out), len(y) // 2)
    if a > 0:
        y[:a] *= (0.5 - 0.5 * np.cos(np.pi * np.arange(a) / a)).astype(np.float32)
    if b > 0:
        y[-b:] *= (0.5 + 0.5 * np.cos(np.pi * (np.arange(b) + 1) / b)).astype(np.float32)
    return y


# ---------------------------------------------------------------- PowerShell(WinRT 변환기)
def run_ps(script: Path, args: list[str], timeout: float) -> tuple[int, str]:
    """PowerShell 5.1 로 ps1 을 돌린다 → (종료 코드, 출력). 자식 프로세스에는 음성 키 환경변수를 넘기지 않는다."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("AZURE_SPEECH")}
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script), *args]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return -1, f"TIMEOUT {timeout:.0f}s"
    raw = (r.stdout or b"") + (b"\n" + r.stderr if r.stderr else b"")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("mbcs", errors="replace")
    return r.returncode, text.strip()


def ps_fields(text: str, head: str) -> dict[str, str]:
    """ps1 이 찍은 결과 줄 'HEAD k=v k=v …' 을 사전으로(없으면 빈 사전)."""
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith(head + " ") or line == head:
            return dict(p.split("=", 1) for p in line.split()[1:] if "=" in p)
    return {}
