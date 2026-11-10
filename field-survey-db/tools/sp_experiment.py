# -*- coding: utf-8 -*-
"""종명 칸 생태 특화 효과 실험 — 국가생물종목록(분류군)과 출현 기록이 손글씨 판독과 옮겨 적기 대조를 얼마나 바꾸는가.

    python tools/sp_experiment.py <국가생물종목록.xlsx 또는 nsl.json> [출력폴더] [--group 조류] [--n 300] [--seed 1] [--no-ocr]

실험 1(판독) — 그 분류군의 종 가운데 '그 조사구역에 흔한 종' 풀(60종, 지프 분포, 사전 안에 자모 하나 차이 이웃이 있는 종 10개 포함)을
  정하고, 풀에서 뽑은 종명 n개를 손글씨 느낌 글꼴(휴먼편지체, 없으면 기본)로 그려 흐림·잡음을 넣은 뒤 글자 인식(EasyOCR)으로 읽는다.
    ① 판독 그대로 맞은 비율  ② 종 사전의 가장 가까운 이름(core.species.ocr_candidates, 출현 기록 없이)
    ③ 종 사전 + 출현 기록 순위(같은 함수, 풀의 지프 빈도로 만든 가상 출현 기록 500건)
실험 2(대조) — 종이의 종명(참값)과 옮겨 적은 값을 같은 원본 신호(판독 = 종이 글자, 신뢰도 0.9)로 대조(core.cross_check.compare_cell):
    정상 70% · 이명(종이에는 가상의 옛 이름, 옮긴 사람은 정명) 10% · 자모 하나 차이의 다른 종(국가생물종목록의 실제 쌍) 10% · 사전에 없는 오타 10%
  → 글자 대조(기존 규칙)와 분류군 대조(종 사전)의 강한 판정(보내기 전 확인) 비율 — 이명은 오경보, 다른 종은 검출.
결과: <출력>/sp_experiment.json · .md. 이명·출현 기록·손글씨는 지어낸 것이다(실제 조사 자료가 아님). 국가생물종목록의 이름은 실제.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

HAND_FONT = r"C:\Windows\Fonts\HMFMPYUN.TTF"
STRONG = ("missing", "extra", "mismatch", "choice")


def load_list(path: Path) -> dict:
    from core import species
    if path.suffix.lower() == ".json":
        return json.loads(path.read_text(encoding="utf-8"))
    return species.parse_nsl(path.read_bytes(), path.name)


def neighbors(names: list[str]) -> dict[str, list[str]]:
    """자모 하나 차이의 이웃(같은 사전 안)."""
    from core.cross_check import edit_distance, jamo, norm_text
    J = {n: jamo(norm_text(n)) for n in names}
    out: dict[str, list[str]] = {}
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if abs(len(J[a]) - len(J[b])) <= 1 and edit_distance(J[a], J[b]) == 1:
                out.setdefault(a, []).append(b)
                out.setdefault(b, []).append(a)
    return out


def render(name: str, rnd: random.Random):
    """종명 한 칸 — 손글씨 느낌 글꼴로 쓰고 기울임·흐림·잡음(회색 numpy)."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    try:
        font = ImageFont.truetype(HAND_FONT, rnd.randint(30, 38))
    except OSError:
        font = ImageFont.truetype(r"C:\Windows\Fonts\malgun.ttf", rnd.randint(28, 34))
    im = Image.new("L", (40 + 40 * len(name), 70), 255)
    ImageDraw.Draw(im).text((14 + rnd.randint(-4, 4), 10 + rnd.randint(-4, 4)), name, fill=rnd.randint(20, 70), font=font)
    im = im.rotate(rnd.uniform(-3, 3), fillcolor=255, resample=Image.BICUBIC)
    im = im.filter(ImageFilter.GaussianBlur(rnd.uniform(0.3, 1.0)))
    a = np.asarray(im).astype("float32") + np.random.default_rng(rnd.randint(0, 10 ** 6)).normal(0, 9, (im.height, im.width))
    return a.clip(0, 255).astype("uint8")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("list")
    ap.add_argument("out", nargs="?", default="sp_experiment_out")
    ap.add_argument("--group", default="조류")
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--no-ocr", action="store_true")
    a = ap.parse_args(argv)
    from core import species
    from core.cross_check import compare_cell, norm_text
    rnd = random.Random(a.seed)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    nsl = load_list(Path(a.list))
    names = sorted({t[5] for t in nsl["taxa"] if t[1] == a.group and t[6] == "species" and len(t[5]) >= 2})
    nb = neighbors(names)
    with_nb = sorted(nb)
    pool = rnd.sample(with_nb, min(10, len(with_nb)))
    pool += rnd.sample([n for n in names if n not in pool], 60 - len(pool))
    rnd.shuffle(pool)
    weights = [1 / (i + 1) for i in range(len(pool))]                  # 지프 — 앞쪽 종일수록 흔함
    idx = species.Index(nsl, None, [a.group])
    key_of = {n: idx.resolve(n)["key"] for n in pool}
    occ: dict = {}
    for n in rnd.choices(pool, weights, k=500):                       # 가상 출현 기록(그 조사구역·그 철)
        species._add(occ, "z:site", 5, key_of[n], 1)
    res: dict = {"group": a.group, "list": nsl.get("ver"), "names": len(names), "pairs_1jamo": sum(len(v) for v in nb.values()) // 2,
                 "pool": len(pool), "seed": a.seed}

    # ---- 실험 1: 판독
    if not a.no_ocr:
        from core import ocr
        if not ocr.available():
            res["ocr"] = "글자 인식 엔진 없음"
        else:
            # 참값: 80% 는 그 조사구역의 풀(지프), 20% 는 분류군 전체에서 고르게(출현 기록에 없는 뜻밖의 종 — 출현 기록이 틀릴 때)
            cache = out / "ocr_rows.json"
            rows = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else []
            t0 = time.time()
            if len(rows) != a.n:
                rows = []
                for i in range(a.n):
                    truth = rnd.choices(pool, weights)[0] if rnd.random() < 0.8 else rnd.choice(names)
                    txt, conf = ocr.read_crop(render(truth, rnd))
                    rows.append([truth, txt, round(float(conf), 3), truth in pool])
                cache.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

            def pick(txt, **kw):
                hit0 = idx.resolve(txt) if txt else None
                if hit0:
                    return hit0["ko"]
                c = species.ocr_candidates(txt, idx, **kw) if txt else []
                return c[0]["name"] if c else txt

            variants = [("dict", {}), ("lin0.35", {"w": 0.35, "mode": "lin"}), ("lin0.1", {"w": 0.1, "mode": "lin"}),
                        ("log0.1", {"w": 0.1, "mode": "log"}), ("log0.05", {"w": 0.05, "mode": "log"}), ("tie", {"mode": "tie", "w": 0})]
            acc = {}
            for name, kw in variants:
                kw2 = dict(kw, occ=occ, site="z:site", month=5) if name != "dict" else {}
                ok = [norm_text(pick(r[1], **kw2)) == norm_text(r[0]) for r in rows]
                acc[name] = {"all": sum(ok) / len(rows), "pool": sum(o for o, r in zip(ok, rows) if r[3]) / max(1, sum(r[3] for r in rows)),
                             "outside": sum(o for o, r in zip(ok, rows) if not r[3]) / max(1, sum(not r[3] for r in rows))}
            res["ocr"] = {"n": a.n, "sec": round(time.time() - t0, 1), "raw": sum(norm_text(r[1]) == norm_text(r[0]) for r in rows) / len(rows),
                          "outside_share": sum(not r[3] for r in rows) / len(rows), "variants": acc,
                          "examples": [r for r in rows if norm_text(r[1]) != norm_text(r[0])][:25]}

    # ---- 실험 2: 대조(판독 = 종이 글자, 신뢰도 0.9)
    aliases, old_of = {"items": []}, {}
    for n in pool:                                                     # 가상 옛 이름 — 실제 이름과 자모 둘 이상 차이
        old = n[:-1] + rnd.choice("갈날달말발살") + "옛" if len(n) > 2 else n + "옛"
        old_of[n] = old
        aliases["items"].append([old, key_of[n], "가상"])
    idx2 = species.Index(nsl, aliases, [a.group])
    resolve = lambda s: (idx2.resolve(s) or {}).get("key", "")   # noqa: E731
    cnt = {k: {"n": 0, "text": 0, "taxon": 0} for k in ("normal", "synonym", "other_species", "typo")}
    sig = lambda s: {"ink": 0.03, "px": 300, "ocr": s, "conf": 0.9}   # noqa: E731
    for i in range(2000):
        t = rnd.choices(pool, weights)[0]
        u = rnd.random()
        if u < 0.7:
            kind, paper, typed = "normal", t, t
        elif u < 0.8:
            kind, paper, typed = "synonym", old_of[t], t
        elif u < 0.9 and nb.get(t):
            kind, paper, typed = "other_species", t, rnd.choice(nb[t])
        else:
            kind, paper = "typo", t
            c0 = ord(t[-1]) - 0xAC00                                   # 마지막 글자의 모음 하나를 바꾼 오타(자모 하나 차이) — 사전에 없는 글자만
            if not 0 <= c0 < 11172:
                continue
            v = (c0 // 28) % 21
            typed = t[:-1] + chr(0xAC00 + (c0 // 588) * 588 + ((v + 1) % 21) * 28 + c0 % 28)
            if resolve(typed):
                continue
        c = cnt[kind]
        c["n"] += 1
        c["text"] += (compare_cell("text", typed, sig(paper)) or {}).get("v") in STRONG
        c["taxon"] += (compare_cell("text", typed, sig(paper), resolve=resolve) or {}).get("v") in STRONG
    res["verify"] = {k: {"n": v["n"], "text_strong": round(v["text"] / max(1, v["n"]), 4), "taxon_strong": round(v["taxon"] / max(1, v["n"]), 4)}
                     for k, v in cnt.items()}
    (out / "sp_experiment.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    md = [f"# 종명 칸 생태 특화 효과 실험 ({res['list']} · {a.group})", "",
          f"- 분류군 {res['names']}종, 자모 하나 차이 쌍 {res['pairs_1jamo']}개, 조사구역 풀 {res['pool']}종(지프 분포)", ""]
    if isinstance(res.get("ocr"), dict):
        o = res["ocr"]
        md += ["## 실험 1 — 손글씨 판독 정확도", "", f"참값 {o['n']}개 중 {o['outside_share']:.0%} 는 출현 기록에 없는 종(분류군 전체에서 고르게).", "",
               "| 방식 | 전체 | 출현 기록에 있는 종 | 없는 종 |", "|---|---|---|---|", f"| 판독 그대로 | {o['raw']:.1%} | | |"]
        for k, v in o["variants"].items():
            md.append(f"| 종 사전 {'(가까운 이름)' if k == 'dict' else '+ 출현 기록 ' + k} | {v['all']:.1%} | {v['pool']:.1%} | {v['outside']:.1%} |")
        md += ["", f"{o['sec']}초", ""]
    md += ["## 실험 2 — 옮겨 적기 대조의 강한 판정 비율", "", "| 경우 | 수 | 글자 대조 | 분류군 대조 | 바람직 |", "|---|---|---|---|---|"]
    want = {"normal": "0", "synonym": "0(오경보)", "other_species": "1(검출)", "typo": "-"}
    for k, v in res["verify"].items():
        md.append(f"| {k} | {v['n']} | {v['text_strong']:.1%} | {v['taxon_strong']:.1%} | {want[k]} |")
    (out / "sp_experiment.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print((out / "sp_experiment.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
