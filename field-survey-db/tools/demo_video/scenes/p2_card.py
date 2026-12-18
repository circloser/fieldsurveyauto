# -*- coding: utf-8 -*-
"""교육 영상 — 파트 제목 카드(파트 2 · 조사표를 디지털 입력 양식으로)."""
import asyncio

from . import _edu as E

TITLE = '파트 2 · 조사표를 디지털 입력 양식으로'
LINES = ['담당자: 템플릿 → 디지털 입력 양식 → 링크·QR 로 보내기', '조사자: 휴대전화로 열어 입력 → [기록 보내기]', '담당자 PC: 실시간 기록 → 엑셀 · PDF']
TEXT = '파트 2에서는 조사표를 디지털 입력 양식으로 만들어 조사자에게 보냅니다.\n조사자는 휴대전화로 입력하고, 기록은 PC 로 바로 모입니다.'


async def run(studio):
    T = E.Talk(studio)
    async with studio.paused():                         # 음성 미리 만들기(영상에서 잘라 낸다)
        await asyncio.to_thread(E.warm, [TEXT])
    async with studio.paused():
        await E.opening(studio, TITLE, LINES, theme="green")
    studio.chip('파트 2 · 디지털 입력 양식')
    await E.card(studio, T, TEXT, TITLE, LINES, theme="green")
    await studio.wait(0.6)
