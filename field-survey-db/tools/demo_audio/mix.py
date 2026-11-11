# -*- coding: utf-8 -*-
"""음성 트랙 만들기 — 자막마다의 클립을 정해진 시각에 놓아 영상 길이만큼의 WAV 한 개로.

    from tools.demo_audio import build_track, narrate
    tr = build_track([(1.2, clip_a), (6.8, "b.wav")], total_s=30.0, out_wav="narration.wav")
    tr = narrate([{"t": 1.2, "text": "자막"}, {"t": 6.8, "text": "자막", "say": "읽기용"}], 30.0, "narration.wav")   # 합성까지 한 번에
    tr.path, tr.total_s, tr.warnings            # 겹침·영상 끝 넘김은 경고 문장으로 돌려준다(오류를 내지는 않는다)

  · 결과: 48kHz 16bit mono, 길이는 정확히 total_s(표본 단위), 빈 곳은 무음.
  · 클립마다 앞뒤 8ms 페이드. 클립이 다음 클립과 겹치면 앞 클립을 다음 클립 시작에 맞춰 0.15초 페이드아웃으로 줄인다.
  · 영상 끝을 넘는 클립은 끝에서 0.15초 페이드아웃으로 자르고, 끝 뒤에서 시작하는 클립은 뺀다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .common import SR, dbfs, fade_edges, peak, read_wav, resample, write_wav

EDGE_FADE = 0.008           # 클립 앞뒤 페이드(초)
CUT_FADE = 0.15             # 겹치거나 영상 끝을 넘어 줄일 때의 페이드아웃(초)


@dataclass
class Track:
    path: Path                              # 48kHz 16bit mono WAV
    total_s: float                          # 전체 길이(초)
    warnings: list[str] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)    # 놓인 클립: {t, end, duration, path, cut(줄인 초), label}
    peak_db: float = -120.0


def _unpack(ev, i: int) -> tuple[float, Path, str]:
    """이벤트 한 개 → (시작 초, WAV 경로, 경고에 쓸 이름). (초, 경로) · (초, Clip) · {"t":…, "wav"|"path"|"clip":…} 를 받는다."""
    if isinstance(ev, dict):
        t, src = ev.get("t", ev.get("start")), ev.get("clip") or ev.get("wav") or ev.get("path")
    else:
        t, src = ev[0], ev[1]
    if t is None or src is None:
        raise ValueError(f"이벤트 #{i + 1} 에 시각(t)이나 음성(wav)이 없습니다: {ev!r}")
    text = getattr(src, "text", "") or (ev.get("text", "") if isinstance(ev, dict) else "")
    path = Path(getattr(src, "path", src))
    short = " ".join(str(text).split())
    label = f"#{i + 1}({float(t):.2f}초" + (f" ‘{short[:14]}{'…' if len(short) > 14 else ''}’" if short else "") + ")"
    return float(t), path, label


def _fade_out(x: np.ndarray, seconds: float) -> np.ndarray:
    n = min(int(SR * seconds), len(x))
    if n > 0:
        x = x.copy()
        x[-n:] *= (0.5 + 0.5 * np.cos(np.pi * (np.arange(n) + 1) / n)).astype(np.float32)
    return x


def narrate(events, total_s: float, out_wav, narrator=None) -> Track:
    """자막 시각표 → 음성 트랙. events = [{"t": 초, "text": "자막", "say": "읽기용(선택)"}, …] (events.json 과 같은 꼴).
    문장마다 내레이터로 합성해(캐시) build_track 에 넘긴다. "wav" 가 있는 항목은 그 파일을 그대로 쓴다."""
    if narrator is None:
        from .tts import Narrator
        narrator = Narrator()
    clips = []
    for e in events:
        src = e.get("wav") or narrator.clip(e.get("text") or e.get("say") or "", e.get("say"))
        clips.append((float(e["t"]), src))
    return build_track(clips, total_s, out_wav)


def build_track(events, total_s: float, out_wav) -> Track:
    """클립들을 시각에 맞춰 놓은 음성 트랙(WAV)을 만든다. events = [(시작 초, wav 경로 또는 Clip), …]."""
    total = int(round(float(total_s) * SR))
    if total <= 0:
        raise ValueError("total_s 는 0 보다 커야 합니다.")
    out = np.zeros(total, np.float32)
    warnings: list[str] = []
    loaded: dict[Path, np.ndarray] = {}
    items = []
    for i, ev in enumerate(events):
        t, path, label = _unpack(ev, i)
        if path not in loaded:
            x, sr = read_wav(path)
            loaded[path] = fade_edges(resample(x, sr, SR) if sr != SR else x, SR, EDGE_FADE, EDGE_FADE)
        if t < 0:
            warnings.append(f"{label} 의 시각이 0 보다 앞입니다 — 0초에 놓았습니다.")
            t = 0.0
        start = int(round(t * SR))
        if start >= total:
            warnings.append(f"{label} 은(는) 영상 끝({total / SR:.2f}초) 뒤에서 시작합니다 — 뺐습니다.")
            continue
        items.append((start, i, loaded[path], label, path))
    items.sort(key=lambda it: (it[0], it[1]))
    placed = []
    for k, (start, _i, x, label, path) in enumerate(items):
        full = len(x)
        if k + 1 < len(items) and start + len(x) > items[k + 1][0]:
            nxt = items[k + 1]
            over = (start + len(x) - nxt[0]) / SR
            x = _fade_out(x[:max(0, nxt[0] - start)], CUT_FADE)
            warnings.append(f"{label} 이(가) 다음 클립 {nxt[3]} 과 {over:.2f}초 겹칩니다 — 앞 클립을 {CUT_FADE}초 페이드아웃으로 줄였습니다"
                            + ("(통째로 빠졌습니다)." if len(x) == 0 else "."))
        if start + len(x) > total:
            over = (start + len(x) - total) / SR
            x = _fade_out(x[:total - start], CUT_FADE)
            warnings.append(f"{label} 이(가) 영상 끝({total / SR:.2f}초)을 {over:.2f}초 넘습니다 — 끝에서 {CUT_FADE}초 페이드아웃으로 잘랐습니다.")
        out[start:start + len(x)] += x
        placed.append({"t": round(start / SR, 4), "end": round((start + len(x)) / SR, 4), "duration": round(full / SR, 4),
                       "cut": round((full - len(x)) / SR, 4), "path": str(path), "label": label})
    pk = peak(out)
    if pk > 0.999:                                   # 겹침을 줄였으니 생길 일이 없지만, 넘치면 전체를 낮춘다
        out *= 0.98 / pk
        warnings.append(f"트랙 피크가 0dBFS 를 넘어 전체 음량을 {dbfs(0.98 / pk):.1f}dB 낮췄습니다.")
    path = write_wav(out_wav, out, SR)
    return Track(path=path, total_s=total / SR, warnings=warnings, events=placed, peak_db=round(dbfs(peak(out)), 2))
