# -*- coding: utf-8 -*-
"""구성안(storyboard.json)의 beat 를 장면 스크립트에서 쓰는 도우미.

자막 문구 · 표시 시간(hold_s) · 내레이션 길이를 **한곳(storyboard.json)** 에서 관리한다. 장면 스크립트는 beat id 만 쓴다.

    from tools.demo_video.script import Script

    async def run(studio):
        S = Script(studio)
        pc = await studio.pc()
        async with S.beat("s04_f1_auto.1"):                       # ① 자막을 띄우고
            await pc.click("a.card[href='/pdf-designer']")        # ② 조작을 하고
        # ③ 블록을 나갈 때: 이 beat 가 화면에 떠 있은 시간이 max(구성안 hold_s, 내레이션 길이 + 숨 0.35초, 읽는 시간)이 될 때까지 기다린다
        S.summary()                                               # 장면 끝에: beat 마다 목표·내레이션·실제 시간 표

- 영상은 **내레이션 있는 판과 없는 판** 두 가지로 나간다(화면·길이는 같다). 그래서 자막 한 줄이 떠 있는 시간은 그 문장을 읽는
  음성보다 길어야 한다 — `Script` 가 음성 길이(build/demo_video/tts_cache 의 미리 합성해 둔 클립)를 보고 기다린다.
- 자막 문구는 여기서 바꾸지 않는다(내레이션과 어긋난다). 문구를 고쳐야 하면 보고한다.
- 블록 안의 조작이 목표 시간을 넘기면 `← 넘침` 으로 기록된다 — 조작 속도(cps, duration)를 올리거나 준비 동작을 paused() 로 뺀다.
- 음성 트랙은 녹화 뒤 take.json 의 자막 시각으로 만든다(장면 스크립트는 음성을 다루지 않는다).
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from .common import read_time

STORYBOARD = Path(__file__).resolve().parent / "storyboard.json"
GAP = 0.35                      # 문장과 다음 문장 사이의 숨(초)
# 합성이 덧붙이는 시간(take 이음 0.4초 · 영상 끝 정지 1.0초)만큼 덜 녹화하는 beat — 구성안의 hold_s 는 최종 영상 기준이다
ADJUST = {"s07_card2.1": -0.4, "s11_card3.1": -0.4, "s18_ai_optional.1": -0.4, "s19_outro.3": -1.0}


@dataclass
class Beat:
    id: str
    scene: str
    caption: str
    say: str | None
    hold_s: float
    action: str
    map_ref: str


def load_storyboard() -> dict:
    return json.loads(STORYBOARD.read_text(encoding="utf-8"))


def all_beats() -> dict[str, Beat]:
    out: dict[str, Beat] = {}
    for sc in load_storyboard()["scenes"]:
        for b in sc["beats"]:
            out[b["id"]] = Beat(b["id"], sc["id"], b.get("caption") or "", b.get("say"), float(b["hold_s"]),
                                b.get("action") or "", b.get("map_ref") or "")
    return out


def say_for(caption: str) -> str | None:
    """자막 문장 → 읽기용 문장(구성안에 따로 정해 둔 것이 있을 때만). 음성 트랙을 만들 때 쓴다."""
    flat = " ".join((caption or "").split())
    for b in all_beats().values():
        if " ".join(b.caption.split()) == flat:
            return b.say
    return None


class Script:
    def __init__(self, studio, narration: bool = True):
        self.studio = studio
        self.beats = all_beats()
        self.narration = narration
        self._nar = None
        self._cur: tuple[Beat, float] | None = None
        self.rows: list[dict] = []

    # ------------------------------------------------------------ 내레이션 길이
    def narration_seconds(self, b: Beat) -> float:
        """이 beat 의 내레이션 길이(초). 캐시에 없으면 어림값(글자 수 ÷ 5.5)을 쓰고 기록에 남긴다."""
        if not self.narration or not b.caption:
            return 0.0
        try:
            if self._nar is None:
                from tools.demo_audio import Narrator
                self._nar = Narrator(offline=True)
            return float(self._nar.duration(b.caption, b.say))
        except Exception as e:  # noqa: BLE001 — 캐시에 없거나 음성 도구를 못 불러옴
            est = len("".join((b.say or b.caption).split())) / 5.5 + 0.16
            self.studio.log(f"내레이션 길이를 어림값으로 씀({b.id}: {est:.1f}초) — {type(e).__name__}")
            return est

    def need(self, b: Beat, extra: float = 0.0) -> float:
        target = max(0.5, b.hold_s + ADJUST.get(b.id, 0.0))
        return max(target, self.narration_seconds(b) + GAP, read_time(b.caption)) + extra

    # ------------------------------------------------------------ beat
    def get(self, beat_id: str) -> Beat:
        if beat_id not in self.beats:
            raise KeyError(f"구성안에 없는 beat: {beat_id}")
        return self.beats[beat_id]

    def show(self, beat_id: str) -> Beat:
        """이 beat 의 자막을 띄운다(기다리지 않는다). 끝낼 때는 `await S.done()`."""
        b = self.get(beat_id)
        if b.say:
            self.studio.caption(b.caption or None, say=b.say)      # 읽기용 문장도 take.json 에 남긴다(음성 트랙이 그대로 쓴다)
        else:
            self.studio.caption(b.caption or None)
        self.studio.mark(b.id)
        self._cur = (b, self.studio.out_now())
        return b

    async def done(self, extra: float = 0.0) -> None:
        """지금 beat 의 표시 시간이 찰 때까지 기다린다(영상 시간 기준 — 잘라 내는 구간 안에서는 기다리지 않는다)."""
        if not self._cur:
            return
        b, start = self._cur
        st = self.studio
        need = self.need(b, extra)
        used = st.out_now() - start
        while True:
            left = need - (st.out_now() - start)
            sp = st.speed()
            if left <= 0 or sp == 0:
                break
            await asyncio.sleep(min(left * sp, 0.25))
        actual = st.out_now() - start
        target = b.hold_s + ADJUST.get(b.id, 0.0)
        over = used - target
        self.rows.append({"id": b.id, "target": round(target, 2), "narration": round(self.narration_seconds(b), 2),
                          "actions": round(used, 2), "actual": round(actual, 2)})
        if over > 0.3:
            st.log(f"beat {b.id}: 조작 {used:.1f}초 — 목표 {target:.1f}초를 {over:+.1f}초 넘침")
        self._cur = None

    @asynccontextmanager
    async def beat(self, beat_id: str, extra: float = 0.0):
        """자막을 띄우고 → (블록 안의 조작) → 표시 시간이 찰 때까지 기다린다."""
        b = self.show(beat_id)
        yield b
        await self.done(extra)

    # ------------------------------------------------------------ 요약
    def summary(self) -> float:
        """beat 마다 목표 · 내레이션 · 조작 · 실제 시간을 기록으로 남기고 실제 합계를 돌려준다."""
        tot_t = tot_a = 0.0
        for r in self.rows:
            flag = "  ← 넘침" if r["actual"] > r["target"] + 0.3 else ""
            self.studio.log(f"  {r['id']:22} 목표 {r['target']:5.1f}  음성 {r['narration']:5.2f}  조작 {r['actions']:5.1f}  실제 {r['actual']:5.1f}{flag}")
            tot_t += r["target"]; tot_a += r["actual"]
        self.studio.log(f"  합계: 목표 {tot_t:.1f}초 · 실제 {tot_a:.1f}초 ({tot_a - tot_t:+.1f}초)")
        return tot_a
