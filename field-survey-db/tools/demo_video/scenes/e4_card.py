# -*- coding: utf-8 -*-
"""교육 영상 — 제목 카드(4편 · 종이·스캔 조사표를 엑셀로)."""
import asyncio

from . import _edu as E

TITLE = '4편 · 종이·스캔 조사표를 엑셀로'
LINES = ['작성된 조사표 여러 장을 한꺼번에', '관찰 기록 줄마다 한 행', '이상치는 주황 칸으로 표시']
TEXT = '4편에서는 이미 작성된 종이 조사표를\n한꺼번에 엑셀로 옮깁니다.'


async def run(studio):
    T = E.Talk(studio)
    async with studio.paused():                         # 음성 미리 만들기(영상에서 잘라 낸다)
        await asyncio.to_thread(E.warm, [TEXT])
    async with studio.paused():
        await E.opening(studio, TITLE, LINES)
    studio.chip('4편 · 조사표를 엑셀로')
    await E.card(studio, T, TEXT, TITLE, LINES)
    await studio.wait(0.6)
