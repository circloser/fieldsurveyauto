# -*- coding: utf-8 -*-
"""교육 영상 — 제목 카드(3편 · 조사표를 디지털 양식으로)."""
import asyncio

from . import _edu as E

TITLE = '3편 · 조사표를 디지털 양식으로'
LINES = ['쓰던 조사표로 템플릿 만들기', '템플릿으로 휴대전화 입력 양식 만들기', 'QR 로 나눠 주고 실시간으로 받기']
TEXT = '3편에서는 쓰던 조사표로 템플릿을 만들고,\n휴대전화 입력 양식을 만들어 나눠 줍니다.'


async def run(studio):
    T = E.Talk(studio)
    async with studio.paused():                         # 음성 미리 만들기(영상에서 잘라 낸다)
        await asyncio.to_thread(E.warm, [TEXT])
    async with studio.paused():
        await E.opening(studio, TITLE, LINES)
    studio.chip('3편 · 디지털 양식')
    await E.card(studio, T, TEXT, TITLE, LINES)
    await studio.wait(0.6)
