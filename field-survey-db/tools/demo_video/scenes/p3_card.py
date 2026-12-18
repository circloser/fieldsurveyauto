# -*- coding: utf-8 -*-
"""교육 영상 — 파트 제목 카드(파트 3 · 디지털 입력 조사 프로젝트)."""
import asyncio

from . import _edu as E

TITLE = '파트 3 · 디지털 입력 조사 프로젝트'
LINES = ['① 프로젝트 만들기와 운영 — 담당자', '② 조사자가 보는 화면 — 가입 · 기록 · 보완', '③ 검수와 보고 — 승인 · 진행 현황 · 실적표']
TEXT = '파트 3에서는 여러 조사자와 함께하는\n조사 프로젝트를 만들고 관리하는 방법을 자세히 봅니다.'


async def run(studio):
    T = E.Talk(studio)
    async with studio.paused():                         # 음성 미리 만들기(영상에서 잘라 낸다)
        await asyncio.to_thread(E.warm, [TEXT])
    async with studio.paused():
        await E.opening(studio, TITLE, LINES, theme="green")
    studio.chip('파트 3 · 조사 프로젝트')
    await E.card(studio, T, TEXT, TITLE, LINES, theme="green")
    await studio.wait(0.6)
