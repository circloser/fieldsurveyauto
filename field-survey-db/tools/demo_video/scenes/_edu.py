# -*- coding: utf-8 -*-
"""교육 영상(e*) 장면들이 함께 쓰는 것 — 내레이션 길이에 맞춘 자막, 시험용 프로젝트·양식 준비.

가상 자료만 쓴다: 예제 템플릿 '야생조류 현장 조사표', examples/entries.json, 가상 이름(김하늘·이나래·박담당).
요청은 이 장면의 도우미(studio.base)와 로컬 양식 서버(studio.forms_origin)로만 보낸다.
"""
from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request

from core.net import http_open

PRETTY = "https://autodata.singlena.workers.dev"
TEMPLATE = "야생조류 현장 조사표"
_NAR = None


def nar():
    global _NAR
    if _NAR is None:
        from tools.demo_audio.tts import Narrator
        _NAR = Narrator()
    return _NAR


def _flat(text: str) -> str:
    return " ".join(str(text).split())


class Talk:
    """자막 = 내레이션. say() 로 띄우고, 조작한 뒤 done() 으로 음성 길이만큼은 기다린다."""

    def __init__(self, studio):
        self.s = studio
        self.cur = None

    def say(self, text: str, spoken: str | None = None) -> None:
        self.cur = (text, spoken)
        self.s.caption(text, say=spoken) if spoken else self.s.caption(text)

    async def done(self, extra: float = 0.0) -> None:
        text, spoken = self.cur
        d = await asyncio.to_thread(nar().duration, _flat(text), spoken)
        await self.s.hold(at_least=d + 0.45 + extra)

    async def line(self, text: str, spoken: str | None = None, extra: float = 0.0) -> None:
        self.say(text, spoken)
        await self.done(extra)


def warm(lines) -> None:
    """녹화 전에 문장을 미리 합성해 둔다(녹화 중에 기다리지 않게)."""
    nar().warm([_flat(x) if isinstance(x, str) else (_flat(x[0]), x[1]) for x in lines])


def http(method: str, url: str, body=None, headers=None, timeout=120):
    data = None if body is None else json.dumps(body).encode("utf-8")
    h = {"content-type": "application/json", "user-agent": "AutoData-demo"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with http_open(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8")
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"{method} {url} → {e.code}: {raw[:300]}") from None


def entries():
    from tools.demo_video.common import EXAMPLES
    return json.loads((EXAMPLES / "entries.json").read_text(encoding="utf-8"))


def setup_project(studio, title="○○습지 식생·조류 조사 (예제)", admin="박담당", form_title="○○습지 조류 조사표", members=()):
    """프로젝트 + 예제 템플릿으로 만든 양식 + 가입 코드. members=[(이름, PIN, 소속)] 는 미리 가입시킨다."""
    b, o = studio.base, studio.forms_origin
    _, r = http("POST", f"{b}/api/forms/publish", {"template": TEMPLATE, "title": form_title})
    form = r["form"]
    _, p = http("POST", f"{b}/api/projects", {"title": title, "name": admin, "password": "demo-pass-2026"})
    pid = p["id"]
    http("POST", f"{b}/api/projects/{pid}/forms", {"form_id": form["id"]})
    _, me = http("GET", f"{b}/api/projects/{pid}")
    code = me["join_url"].split("j=")[1]
    sess = {}
    for name, pin, org in members:
        _, j = http("POST", f"{o}/api/projects/{pid}/join", {"code": code, "name": name, "pin": pin, "org": org})
        sess[name] = j
    return {"pid": pid, "form": form, "code": code, "join_url": me["join_url"], "sess": sess}


def member_submit(studio, ctx, name, eid, values, created, replaces=None):
    o, f = studio.forms_origin, ctx["form"]
    tok = ctx["sess"][name]["token"]
    meta = {"fs": {"sv": values, "sot": {}, "tx": {}, "sh": ""}}
    if replaces:
        meta["replaces"] = replaces
    http("POST", f"{o}/api/forms/{f['id']}/entries?k={f['write_key']}",
         {"id": eid, "client_id": "demo-" + name, "created": created, "values": values, "photos": {}, "meta": meta},
         {"x-member": f"{ctx['pid']}.{tok}"})


MASK_JS = """([o, pretty]) => {
  const fix = (x) => String(x || '').split(o).join(pretty);
  for (const root of [document.getElementById('projView'), document.getElementById('projMsg')]) {
    if (!root) continue;
    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) if (n.nodeValue.includes(o)) n.nodeValue = fix(n.nodeValue);
    root.querySelectorAll('input').forEach((i) => { if (i.value.includes(o)) i.value = fix(i.value); });
  }
}"""


async def mask(pc, studio, qr_for=None):
    """프로젝트 카드의 로컬 주소를 공개 주소 모양으로 바꿔 보인다(QR 도 같은 주소로)."""
    await pc.page.evaluate(MASK_JS, [studio.forms_origin, PRETTY])
    if qr_for:
        import base64
        from core.forms import qr_svg
        q = "data:image/svg+xml;base64," + base64.b64encode(qr_svg(qr_for).encode("utf-8")).decode("ascii")
        await pc.page.evaluate("(q) => { const i = document.querySelector('.pj-qr'); if (i) i.src = q; }", q)


async def open_project(pc, pid):
    await pc.goto("/entry")
    await pc.wait_for("#projPick [data-pid]", state="attached")
    await pc.page.click(f'#projPick [data-pid="{pid}"]')
    await pc.wait_for("#pjDash", timeout=30000)


async def card(studio, T, text, title, lines, kicker="오토다타 교육 영상", theme="dark"):
    """제목 카드 + 그 동안 읽는 내레이션."""
    T.say(text)
    d = await asyncio.to_thread(nar().duration, _flat(text), None)
    await studio.card(title, lines, kicker=kicker, theme=theme, seconds=max(4.0, d + 0.8))


async def opening(studio, title, lines, kicker="오토다타 교육 영상", theme="dark"):
    """(paused 안에서) 첫 카드 모습을 0초의 배치로 넣는다 — 영상 첫 프레임이 빈 흰 화면이 되지 않게(t2_flow2 와 같은 돌아가기)."""
    card = await studio._card_track()
    await card.page.evaluate("d => window.setCard(d)", {"kicker": kicker, "title": title, "lines": lines, "theme": theme, "foot": None})
    await asyncio.sleep(0.4)
    path = studio.take_dir / "opening_bg.png"
    await card.page.screenshot(path=str(path))
    studio.layout("still", image=str(path), fit="cover")
    studio.events[-1]["t"] = 0.0
