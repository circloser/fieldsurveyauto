# -*- coding: utf-8 -*-
"""교육 영상 — 파트 제목 카드(파트 1 · 쌓인 조사표를 한꺼번에 엑셀로)."""
import asyncio

from . import _edu as E

TITLE = '파트 1 · 쌓인 조사표를 한꺼번에 엑셀로'
LINES = ['① 템플릿 만들기 — 조사표에서 읽을 칸 정하기', '② 작성된 조사표 여러 장 → 엑셀 한 파일']
TEXT = '파트 1에서는 종이 조사표로 템플릿을 만들고,\n쌓인 조사표를 한꺼번에 엑셀로 만듭니다.'


async def run(studio):
    T = E.Talk(studio)
    async with studio.paused():                         # 음성 미리 만들기(영상에서 잘라 낸다)
        await asyncio.to_thread(E.warm, [TEXT])
    async with studio.paused():
        await E.opening(studio, TITLE, LINES, theme="green")
    studio.chip('파트 1 · 조사표를 엑셀로')
    await E.card(studio, T, TEXT, TITLE, LINES, theme="green")
    await studio.wait(0.6)
