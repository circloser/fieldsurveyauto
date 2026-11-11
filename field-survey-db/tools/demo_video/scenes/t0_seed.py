# -*- coding: utf-8 -*-
"""상태 'tpl' 임시 준비 — 흐름 1(템플릿 디자이너에서 빈 양식을 올려 세 곳을 고치고 저장)을 녹화 없이 빠르게 돌려
build/demo_video/state/tpl/data 를 만든다. t2·t3 장면 작성자가 t1 이 끝나기를 기다리지 않고 시작하기 위한 것이다.
(최종 영상에서는 t1_flow1 이 진짜 상태 'tpl' 을 다시 만든다 — 이 장면은 영상에 들어가지 않는다.)

조작은 화면 조사 때 검증한 build/demo_video/map_designer/flow_designer.py 의 함수를 그대로 쓴다(이름 다듬기 없이 11개 조작).
"""
import os
import sys
from pathlib import Path

STATE_OUT = "tpl"


async def run(studio):
    os.environ.setdefault("DEMO_PACE", "0.05")
    here = Path(__file__).resolve().parents[3] / "build" / "demo_video" / "map_designer"
    sys.path.insert(0, str(here))
    import flow_designer as fd                       # noqa: E402

    async def no_shot(*a, **k):
        return None
    fd.shot = no_shot
    fd.PACE = 0.05

    pc = await studio.pc()
    async with studio.paused():
        await pc.goto("/pdf-designer")
        await pc.page.wait_for_selector("#dropzone")
        await pc.page.set_input_files("#fileInput", str(studio.examples / "야생조류_현장조사표_빈양식.pdf"))
        await pc.page.wait_for_selector("#main:not([hidden])", timeout=60000)
        await pc.page.wait_for_function("document.querySelectorAll('#pageHost .pbox').length > 0", timeout=30000)
        await pc.page.wait_for_function("[...document.querySelectorAll('#pageHost img')].every(i => i.complete && i.naturalWidth > 0)", timeout=30000)
        await fd.step_scroll_to_workspace(pc.page)
        await fd.step_fix_like_manual(pc.page, full_names=False)
        res = await fd.step_save(pc.page)
        studio.log("저장:", res.get("msg"))
        boxes = await pc.page.evaluate(fd.LIST_JS)
        studio.log("박스:", ", ".join(f"{b['field']}[{b['mode']}]" for b in boxes))
        if len(boxes) != 17:
            raise RuntimeError(f"박스가 17개가 아닙니다: {len(boxes)}")
    studio.caption("상태 준비(영상에 넣지 않음)")
    await studio.wait(0.6)
