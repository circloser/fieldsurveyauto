# -*- coding: utf-8 -*-
"""교육 영상 — 제목 카드(정리)."""
import asyncio

from . import _edu as E

TITLE = '정리'
LINES = ['양식 준비 → 조사자 모집 → 현장 입력 → 검수 → 보고', '자료는 기관의 PC 와 기관 서버에만', '자세한 내용은 사용 설명서 5~6장 · 서버 세우기는 8.5절']
TEXT = '조사 한 시즌의 전 과정을 오토다타로 이어 갈 수 있습니다.\n자세한 내용은 사용 설명서를 보세요.'


async def run(studio):
    T = E.Talk(studio)
    async with studio.paused():                         # 음성 미리 만들기(영상에서 잘라 낸다)
        await asyncio.to_thread(E.warm, [TEXT])
    async with studio.paused():
        await E.opening(studio, TITLE, LINES)
    studio.chip('마무리')
    await E.card(studio, T, TEXT, TITLE, LINES)
    await studio.wait(0.6)
