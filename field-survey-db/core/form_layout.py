"""디지털 입력 양식의 '양식 모양' — 종이 조사표의 표 칸 배치를 휴대전화 화면에 그대로 옮기기 위한 격자.

양식 PDF 의 표 칸(선)과 박스 자리로 CSS 격자(grid)를 만든다.
  · 박스(입력 항목)는 자기 칸에 — 칸과 거의 같으면 칸 경계에 맞추고(snap), 칸을 대부분 덮으면 그 칸은 따로 그리지 않는다
  · 박스가 든 칸(박스가 칸의 일부만 차지)은 '흐름 칸' — 칸 안의 인쇄 글자와 박스들을 왼쪽부터 차례로(도보 □ 차량 □ 기타 [__])
  · 다른 박스 안에 든 박스(고르기 목록 안의 '기타 내용')는 그 박스 칸 안에 함께
  · 박스가 없는 칸 = 인쇄된 라벨 칸(배경색 그대로) 또는 빈 칸, 칸 밖의 글자 줄(표 제목·안내) = 글 줄
쪽마다 {page, cols(열 너비 비율), rows([{min(px), gap}]), items:[...]} — 칸 선이 없는 쪽(스캔 양식)은 만들지 않는다(목록 모양).
items: t=f(항목 key, nest, colw·rows 표) · c(흐름: flow=[{k}|{text}]) · l(라벨 text, bg) · e(빈 칸) · x(글 줄 text)
         공통 c=[열 시작, 끝], r=[행 시작, 끝](0부터, 끝은 다음 경계)
"""
from __future__ import annotations

TOL = 2.5          # 이 거리(pt) 안의 칸 경계는 같은 선으로 본다


def _area(r) -> float:
    return max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])


def _ov(a, b) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))


def _center_in(a, b, pad: float = 1.0) -> bool:
    cx, cy = (a[0] + a[2]) / 2, (a[1] + a[3]) / 2
    return b[0] - pad <= cx <= b[2] + pad and b[1] - pad <= cy <= b[3] + pad


def _bounds(vals: list[float]) -> list[float]:
    out: list[float] = []
    for v in sorted(vals):
        if not out or v - out[-1] > TOL:
            out.append(v)
    return out


def _idx(bounds: list[float], v: float) -> int:
    return min(range(len(bounds)), key=lambda i: abs(bounds[i] - v))


def _fills(pdf_path: str, page_no: int) -> list[tuple]:
    """칠해진 사각형(라벨 칸 배경) — (x0,y0,x1,y1,'#rrggbb')."""
    try:
        import fitz
        with fitz.open(pdf_path) as d:
            drawings = d[page_no].get_drawings()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for dr in drawings:
        f, r = dr.get("fill"), dr.get("rect")
        if not f or r is None or len(f) < 3 or min(f[:3]) > 0.985:      # 흰색은 배경 아님
            continue
        out.append((r.x0, r.y0, r.x1, r.y1, "#%02x%02x%02x" % tuple(round(c * 255) for c in f[:3])))
    return out


def _lines(words) -> list[tuple]:
    """단어 → 줄(x0,y0,x1,y1,text)."""
    lines: list[list] = []
    for w in sorted(words, key=lambda w: (w.cy, w.x0)):
        if lines and abs(lines[-1][-1].cy - w.cy) < 3.5 and w.x0 - lines[-1][-1].x1 < 40:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [(min(w.x0 for w in ln), min(w.y0 for w in ln), max(w.x1 for w in ln), max(w.y1 for w in ln),
             " ".join(w.text for w in sorted(ln, key=lambda w: w.x0))) for ln in lines]


def page_layout(pdf_path: str, page, boxes: list[dict], cells: list) -> dict | None:
    """한 쪽의 격자. boxes = 이 쪽의 양식 항목 박스(키 'field' 는 양식 정의의 key)."""
    if not cells or not boxes:
        return None
    crect = [(c.x0, c.y0, c.x1, c.y1, (c.text or "").strip()) for c in cells
             if (c.x1 - c.x0) >= 4 and (c.y1 - c.y0) >= 4]
    fields = [{"k": b["field"], "r": (float(b["x0"]), float(b["y0"]), float(b["x1"]), float(b["y1"])),
               "b": b} for b in boxes]
    # ① 박스 안의 박스 → 그 박스에 함께(고르기 목록 + 기타 내용)
    for f in fields:
        host = [g for g in fields if g is not f and _center_in(f["r"], g["r"]) and _area(f["r"]) < 0.8 * _area(g["r"])]
        if host:
            f["in"] = min(host, key=lambda g: _area(g["r"]))
    top = [f for f in fields if "in" not in f]
    used: set[int] = set()
    # ② 칸에 맞추기(박스 ≈ 칸) · 박스가 덮은 칸 흡수
    for f in top:
        best = max(range(len(crect)), key=lambda i: _ov(f["r"], crect[i]), default=None)
        if best is not None:
            c = crect[best]
            o = _ov(f["r"], c)
            if _area(f["r"]) and o >= 0.85 * _area(f["r"]) and o >= 0.4 * _area(c) and best not in used:
                f["r"] = c[:4]
                used.add(best)
    for i, c in enumerate(crect):
        if i in used:
            continue
        if any(_ov(f["r"], c) >= 0.6 * _area(c) for f in top):
            used.add(i)
    items: list[dict] = []
    # ③ 박스가 든 칸 = 흐름 칸 / 나머지 = 라벨·빈 칸
    fills = _fills(pdf_path, page.page_no)
    words = list(page.words)
    flowed: set[int] = set()
    for i, c in enumerate(crect):
        if i in used:
            continue
        inner = [f for f in top if id(f) not in flowed and _center_in(f["r"], c)]
        if any(_ov(f["r"], c) > 0.1 * _area(c) and not _center_in(f["r"], c) for f in top):
            continue                                         # 박스와 어긋나게 겹치는 칸 — 그리지 않는다
        bg = next((fc[4] for fc in fills if abs(fc[0] - c[0]) < 3 and abs(fc[1] - c[1]) < 3
                   and abs(fc[2] - c[2]) < 3 and abs(fc[3] - c[3]) < 3), "")
        if inner:
            flow = [{"k": f["k"], "x": f["r"][0]} for f in inner]
            for w in words:
                if _center_in((w.x0, w.y0, w.x1, w.y1), c[:4]) and not any(
                        _center_in((w.x0, w.y0, w.x1, w.y1), f["r"]) for f in inner):
                    flow.append({"text": w.text, "x": w.x0})
            flow.sort(key=lambda z: z["x"])
            merged: list[dict] = []
            for z in flow:                                   # 붙은 글자는 한 덩어리로
                if "text" in z and merged and "text" in merged[-1]:
                    merged[-1]["text"] += " " + z["text"]
                else:
                    merged.append({k: v for k, v in z.items() if k != "x"})
            for f in inner:
                flowed.add(id(f))
            items.append({"t": "c", "rect": c[:4], "flow": merged, **({"bg": bg} if bg else {})})
        elif c[4]:
            items.append({"t": "l", "rect": c[:4], "text": " ".join(c[4].split()) if len(c[4]) < 40 else c[4],
                          **({"bg": bg} if bg else {})})
        else:
            items.append({"t": "e", "rect": c[:4], **({"bg": bg} if bg else {})})
    # 라벨 칸 배경: 칠한 사각형이 칸과 조금 어긋나 못 찾은 라벨 칸은 다른 라벨 칸들의 배경색으로
    labs = [it for it in items if it["t"] == "l"]
    colors = [it["bg"] for it in labs if it.get("bg")]
    if colors and len(colors) * 2 >= len(labs):
        common = max(set(colors), key=colors.count)
        for it in labs:
            it.setdefault("bg", common)
    # ④ 항목 칸(흐름 칸에 들어가지 않은 박스) — 표는 머리글 열 너비·데이터 줄 수
    for f in top:
        if id(f) in flowed:
            continue
        it = {"t": "f", "k": f["k"], "rect": f["r"]}
        nest = [g["k"] for g in fields if g.get("in") is f]
        if nest:
            it["nest"] = nest
        if (f["b"].get("mode") or "") == "table":
            inside = [c for c in crect if _center_in(c[:4], f["r"])]
            ys = _bounds([c[1] for c in inside])
            hr = int(f["b"].get("header_rows", 1) or 1)
            if len(ys) > hr:
                it["rows"] = max(1, min(12, len(ys) - hr))
                head = sorted((c for c in inside if abs(c[1] - ys[0]) <= TOL), key=lambda c: c[0])
                tot = sum(c[2] - c[0] for c in head)
                if head and tot > 0:
                    it["colw"] = [round((c[2] - c[0]) / tot, 3) for c in head]
        items.append(it)
    # ⑤ 칸 밖의 글자 줄(표 제목·안내) — 표 왼쪽 끝부터 오른쪽 끝까지
    left = min(c[0] for c in crect)
    right = max(c[2] for c in crect)
    taken = [it["rect"] for it in items]
    loose = [w for w in words if not any(_center_in((w.x0, w.y0, w.x1, w.y1), r) for r in taken + [c[:4] for c in crect])]
    for x0, y0, x1, y1, text in _lines(loose):
        items.append({"t": "x", "rect": (left, y0 - 1, right, y1 + 1), "text": text,
                      **({"big": True} if (y1 - y0) >= 14 else {})})
    for it in items:                                          # 제목 박스는 표 폭 전체에
        if it["t"] == "f" and (next((f["b"] for f in top if f["k"] == it.get("k")), {}).get("mode") == "title"):
            it["rect"] = (left, it["rect"][1], right, it["rect"][3])
    # ⑥ 격자 경계 → 열 비율·행 높이
    xs = _bounds([v for it in items for v in (it["rect"][0], it["rect"][2])])
    ys = _bounds([v for it in items for v in (it["rect"][1], it["rect"][3])])
    if len(xs) < 2 or len(ys) < 2:
        return None
    out_items = []
    for it in items:
        c0, c1 = _idx(xs, it["rect"][0]), _idx(xs, it["rect"][2])
        r0, r1 = _idx(ys, it["rect"][1]), _idx(ys, it["rect"][3])
        if c1 <= c0 or r1 <= r0:
            continue
        d = {k: v for k, v in it.items() if k != "rect"}
        d["c"], d["r"] = [c0, c1], [r0, r1]
        out_items.append(d)
    covered = [False] * (len(ys) - 1)
    for d in out_items:
        for r in range(d["r"][0], d["r"][1]):
            covered[r] = True
    width = xs[-1] - xs[0]
    rows = []
    for r in range(len(ys) - 1):
        h = ys[r + 1] - ys[r]
        rows.append({"min": round(min(h * 1.0, 220)), "gap": False} if covered[r]
                    else {"min": round(min(h * 0.5, 16)), "gap": True})
    return {"page": page.page_no, "cols": [round((xs[i + 1] - xs[i]) / width * 100, 2) for i in range(len(xs) - 1)],
            "rows": rows, "items": out_items}


def build_layout(pdf_path: str, boxes: list[dict], definition: dict) -> list[dict]:
    """양식 PDF + 박스 + 양식 정의 → 쪽별 격자 목록(칸 선이 있는 쪽만). 실패하면 빈 목록(목록 모양으로)."""
    from core.pdf_reader import detect_cells, read_pdf
    keys = {f["key"] for f in definition.get("fields", [])}
    try:
        doc = read_pdf(str(pdf_path), ocr_scanned=False)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for page in doc.pages:
        pboxes = [b for b in boxes if int(b.get("page", 0) or 0) == page.page_no and b.get("field") in keys]
        if not pboxes:
            continue
        try:
            cells = detect_cells(str(pdf_path), page.page_no)
            lay = page_layout(str(pdf_path), page, pboxes, cells)
        except Exception:  # noqa: BLE001
            lay = None
        if lay:
            out.append(lay)
    return out
