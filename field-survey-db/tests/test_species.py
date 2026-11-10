"""종 사전(core/species) — 국가생물종목록 형식 읽기, 조사 분류군으로 동명이종 가리기, 이명(이전 판·이명표)을 정명으로.

국가생물종목록 엑셀은 머리글이 두 줄(1줄: KTSN·NO·관리분류군·Phylum…Species·SubSpecies·Variety·forma·학명·명명자·명명년도·대표국명,
2줄: Name·국명·subsp.·var.·f.)이다. 시험은 같은 꼴의 작은 엑셀을 만들어 쓴다(실제 목록 22MB 는 쓰지 않음).
"""
from __future__ import annotations

import io

import pytest

from core import species
from core.forms import FormsError

H1 = ["KTSN", "NO", "관리분류군", "Phylum", "", "Class", "", "Order", "", "Family", "", "Genus", "", "SubGenus", "", "Species", "",
      "SubSpecies", "", "", "Variety", "", "", "forma", "", "", "학명", "명명자", "명명년도", "대표국명", "종 세부정보 URL"]
H2 = ["", "", "", "Name", "국명", "Name", "국명", "Name", "국명", "Name", "국명", "Name", "국명", "Name", "국명", "Name", "국명",
      "subsp.", "Name", "국명", "var.", "Name", "국명", "f.", "Name", "국명", "", "", "", "", ""]


def _row(ktsn, group, genus, sp, sci, ko, author="L.", year="1758", ssp="", sp_ko=""):
    r = [""] * len(H1)
    r[0], r[1], r[2] = ktsn, "1", group
    r[9], r[11], r[15] = "Fam", genus, sp
    r[16] = sp_ko if ssp else ko
    if ssp:
        r[17], r[18], r[19] = "subsp.", ssp, ko
    r[26], r[27], r[28], r[29] = sci, author, year, ko
    return r


ROWS_2025 = [
    _row("1001", "조류", "Ardea", "alba", "Ardea alba", "중대백로"),
    _row("1002", "조류", "Ardea", "alba", "Ardea alba modesta", "중대백로", ssp="modesta", sp_ko="중대백로"),
    _row("1003", "조류", "Gallicrex", "cinerea", "Gallicrex cinerea", "뜸부기", "(Gmelin)", "(1789)"),
    _row("2001", "대롱편모조류", "Silvetia", "siliquosa", "Silvetia siliquosa", "뜸부기"),
    _row("1004", "조류", "Egretta", "garzetta", "Egretta garzetta", "쇠백로"),
    _row("1005", "조류", "Mareca", "falcata", "Mareca falcata", "청머리오리", "(Georgi)", "(1775)"),
    _row("3001", "곤충류", "Xenarcha", "insularis", "Xenarcha (Pseudophanomeris) insularis", "섬대장고치벌"),
]
ROWS_2024 = [r[:] for r in ROWS_2025]
ROWS_2024[5][26], ROWS_2024[5][29] = "Anas falcata", "청머리오리(구)"   # 2024 판: 옛 학명·옛 국명(같은 KTSN)
ROWS_2024 += [                                                   # 2025 판에서 없어진 KTSN — 이름이 바뀌며 새 번호를 받은 분류군
    _row("0900", "조류", "Herodias", "garzetta", "Herodias garzetta", "쇠백로"),          # 국명이 같고 종소명을 같이 씀 → 1004
    _row("0901", "조류", "Bubo", "bubo", "Bubo bubo", "쇠백로"),                          # 국명만 같고 학명 낱말이 하나도 안 겹침 → 잇지 않음
    _row("0902", "곤충류", "Xenarcha", "insularis", "Xenarcha insularis", "옛섬고치벌"),  # 학명(아속 괄호 빼고)이 같음 → 3001
]


def _xlsx(rows) -> bytes:
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.title = "개요"
    ws = wb.create_sheet("7종")
    for r in [H1, H2, *rows]:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture(scope="module")
def nsl():
    return species.parse_nsl(_xlsx(ROWS_2025), "2025년 국가생물종목록_v1.0.xlsx")


def test_parse_national_species_list(nsl):
    assert nsl["ver"] == "2025년 국가생물종목록_v1.0" and len(nsl["taxa"]) == 7
    t = {x[0]: x for x in nsl["taxa"]}
    assert t["1002"][6] == "subsp" and t["1002"][7] == "Ardea alba" and t["1002"][8] == "중대백로"
    assert t["1003"][3] == "(Gmelin)" and t["1003"][5] == "뜸부기"
    assert species.is_nsl(_xlsx(ROWS_2025), "a.xlsx") and not species.is_nsl(b"x", "a.csv")
    with pytest.raises(FormsError):
        species.parse_nsl(_xlsx([]), "빈.xlsx")


def test_scope_resolves_homonyms_and_species_rank(nsl):
    every = species.Index(nsl)
    r = every.resolve("뜸부기")
    assert r["many"] is True and set(r["cands"]) == {"1003", "2001"}      # 새·바닷말
    birds = species.Index(nsl, groups=["조류"])
    r = birds.resolve("뜸부기")
    assert r["key"] == "1003" and r["many"] is False
    r = birds.resolve("중대백로")                                          # 종·아종이 같은 국명 → 종 단위
    assert r["key"] == "1001" and r["many"] is False and r["cands"] == ["1001", "1002"]
    assert birds.resolve("Ardea alba (Linnaeus, 1758)")["key"] == "1001"   # 명명자가 붙어도
    assert birds.resolve("ardea alba modesta")["key"] == "1002"
    assert species.Index(nsl, groups=["곤충류"]).resolve("Xenarcha insularis")["key"] == "3001"   # 아속 괄호 없이
    assert birds.resolve("없는새") is None
    assert species.guess_groups("야생조류 현장 조사표", nsl) == ["조류"]
    assert species.guess_groups("해조류·부착조류 조사", nsl) == ["대롱편모조류"]   # 바닷말 조사 — 새(조류)가 아니라 바닷말 분류군
    assert species.sci_key("Rosa multiflora Thunb. var. adenochaeta") == "rosamultifloraadenochaeta"
    assert species.sci_key("Ophion luteus luteus") == "ophionluteusluteus"     # 기준 아종은 종과 다르다


def test_aliases_from_previous_edition_and_table(nsl):
    old = species.parse_nsl(_xlsx(ROWS_2024), "2024년 국가생물종목록.xlsx")
    items = species.diff_aliases(old, nsl)
    assert sorted((a[0], a[1]) for a in items) == [("Anas falcata", "1005"), ("Herodias garzetta", "1004"),
                                                   ("옛섬고치벌", "3001"), ("청머리오리(구)", "1005")]
    table = "이명,정명\n쇠백로사촌,쇠백로\n없는이명,없는정명\n".encode("utf-8")
    t_items, miss = species.parse_alias_table(table, "이명표.csv", species.Index(nsl))
    assert t_items == [["쇠백로사촌", "1004", "이명표"]] and miss == ["없는정명"]
    al = {"items": items + t_items + [["중대백로", "1004", "이명표"]]}   # 정명과 같은 글자의 이명은 무시(정명이 먼저)
    idx = species.Index(nsl, al, ["조류"])
    r = idx.resolve("Anas falcata")
    assert r["key"] == "1005" and r["alias"] is True and r["ko"] == "청머리오리"
    assert idx.resolve("쇠백로사촌")["alias"] is True
    assert idx.resolve("중대백로")["key"] == "1001" and idx.resolve("중대백로")["alias"] is False
    p = species.web_payload(nsl, al, ["조류"])
    assert p["v"] == 2 and len(p["taxa"]) == 5 and ["Anas falcata", "1005"] in p["alias"]
    assert all(a[1] in {t[0] for t in p["taxa"]} for a in p["alias"])     # 고른 분류군 밖의 이명은 보내지 않음


def test_upload_and_use_nsl_through_helper(tmp_path, monkeypatch):
    """도우미: 국가생물종목록 엑셀 올리기 → 이 PC 에 저장 → 양식 제목으로 분류군 짐작 → 웹에 v2 사전, 이명 더하면 다시 보냄."""
    from core import fieldctx, forms
    reg = forms.FormRegistry(tmp_path / "data" / "forms.json", tmp_path / "data" / "forms")
    reg.add({"id": "abcdef12", "title": "야생조류 조사", "template": "t", "admin_key": "k", "share_url": "x"})
    reg.add({"id": "abcdef34", "title": "현장 조사", "template": "t", "admin_key": "k", "share_url": "x"})
    sent = {}

    class Client:
        def set_species(self, fid, key, payload):
            sent[fid] = payload
            return {"ok": True}

    r = fieldctx.upload_species(reg, Client(), "abcdef12", _xlsx(ROWS_2025), "2025년 국가생물종목록_v1.0.xlsx")
    assert r["groups"] == ["조류"] and r["species"] == 5 and sent["abcdef12"]["v"] == 2
    assert reg.get("abcdef12")["sp_groups"] == ["조류"] and (tmp_path / "data" / "species" / "nsl.json").exists()
    r = fieldctx.use_nsl(reg, Client(), "abcdef34")                     # 제목으로 짐작할 수 없는 양식 — 고르라고
    assert r["need_groups"] is True and {g["name"] for g in r["groups"]} >= {"조류", "곤충류"}
    r = fieldctx.use_nsl(reg, Client(), "abcdef34", ["곤충류", "없는분류군"])
    assert r["groups"] == ["곤충류"] and r["species"] == 1
    r = fieldctx.add_aliases(reg, Client(), _xlsx(ROWS_2024), "2024년 국가생물종목록.xlsx")
    assert r["added"] == 4 and r["resent"] == 2 and "이전 판" in r["kind"]          # 같은 KTSN 2 + 없어진 KTSN 2
    assert ["Anas falcata", "1005"] in sent["abcdef12"]["alias"]
    r = fieldctx.add_aliases(reg, Client(), _xlsx(ROWS_2024), "2024년 국가생물종목록.xlsx")   # 같은 이명은 두 번 더하지 않음
    assert r["added"] == 0
    st = fieldctx.species_status(reg)
    assert st["ver"] == "2025년 국가생물종목록_v1.0" and st["n"] == 7 and st["aliases"] == 4
    r = fieldctx.upload_species(reg, Client(), "abcdef34", "국명,학명\n까치,Pica serica\n".encode("utf-8"), "목록.csv")
    assert r["species"] == 1 and sent["abcdef34"] == [["까치", "Pica serica"]] and reg.get("abcdef34")["sp_groups"] is None


FAKE = _row("1006", "조류", "Egretta", "fakea", "Egretta fakea", "쇠백료")     # '쇠백로'와 자모 하나 차이인 가상 종(순위 시험용)


def test_occurrence_prior_reranks_handwriting_candidates():
    nsl2 = species.parse_nsl(_xlsx(ROWS_2025 + [FAKE]), "2025.xlsx")
    idx = species.Index(nsl2, groups=["조류"])
    assert species.site_key("가온천 하류", 1, 2) == "z:가온천하류"
    assert species.site_key("", 37.56, 127.04) == "g:37.5,127.0" and species.site_key("", 0, 0) == ""
    assert species.month_of("2026-05-13") == 5 and species.month_of("2026.12.1") == 12 and species.month_of("") == 0
    occ: dict = {}
    species._add(occ, "z:a", 5, "1004", 9)                   # 그 자리 5월에 쇠백로 9건
    species._add(occ, "z:a", 6, "1006", 1)
    species._add(occ, "z:b", 5, "1006", 30)                  # 다른 자리에는 쇠백료가 흔함
    assert species.prior(occ, "1004", "z:a", 5) == (9, 10)    # 앞뒤 한 달(6월 1건 포함)
    assert species.prior(occ, "1006", "z:a", 1) == (0, 0)
    assert species.prior(occ, "1006", "", 5) == (31, 40)
    # 판독 '쇠백뢰'는 두 이름과 자모 하나씩 차이 — 출현 기록이 순위를 정한다
    plain = species.ocr_candidates("쇠백뢰", idx)
    assert {c["name"] for c in plain[:2]} == {"쇠백로", "쇠백료"} and plain[0]["dist"] == plain[1]["dist"] == 1
    ra = species.ocr_candidates("쇠백뢰", idx, {"z:a": occ["z:a"]})
    rb = species.ocr_candidates("쇠백뢰", idx, {"z:b": occ["z:b"]})
    assert ra[0]["name"] == "쇠백로" and rb[0]["name"] == "쇠백료"
    assert species.ocr_candidates("전혀다른긴이름입니다", idx) == [] and species.ocr_candidates("Egretta", idx) == []
    # 종이 원본 칸 신호 — 종명 칸만 바로잡고 원래 판독은 raw 에
    fields = [{"key": "종명", "type": "text", "ctx": "species"}, {"key": "비고", "type": "text"},
              {"key": "관찰", "type": "table", "columns": ["종명", "개체수"], "col_ctx": {"종명": "species"}}]
    sig = {"cells": {"종명": {"ink": 0.03, "ocr": "쇠백뢰", "conf": 0.9}, "비고": {"ink": 0.03, "ocr": "쇠백뢰"},
                     "관찰": {"cells": [[{"ink": 0.03, "ocr": "중대백로"}, {"ink": 0.03, "ocr": "쇠백뢰"}]]}}}
    assert species.fix_species_signals(sig, fields, idx, {"z:b": occ["z:b"]}) == 1
    c = sig["cells"]
    assert c["종명"]["ocr"] == "쇠백료" and c["종명"]["raw"] == "쇠백뢰" and c["종명"]["cands"][:2] == ["쇠백료", "쇠백로"]
    assert c["종명"]["conf"] == 0.79                                  # 사전 이름으로 바꾼 판독은 추정 — 강한 불일치가 되지 않게
    tie = {"cells": {"종명": {"ink": 0.03, "ocr": "쇠백뢰", "conf": 0.9}}}
    assert species.fix_species_signals(tie, fields, idx, None) == 0     # 출현 기록 없이 비기면 고르지 않고 후보만
    assert tie["cells"]["종명"]["ocr"] == "쇠백뢰" and set(tie["cells"]["종명"]["cands"][:2]) == {"쇠백로", "쇠백료"}
    assert c["비고"] == {"ink": 0.03, "ocr": "쇠백뢰"} and c["관찰"]["cells"][0][1]["ocr"] == "쇠백뢰"   # 종명 칸이 아니면 그대로
    assert "raw" not in c["관찰"]["cells"][0][0]                                                        # 이미 사전의 이름
    p = species.web_payload(nsl2, {"items": []}, ["조류"], occ)
    assert sorted(p["occ"]) == ["z:a", "z:b"] and [5, "1004", 9] in p["occ"]["z:a"]


def _registry_with_records(tmp_path, nsl):
    from core import forms
    reg = forms.FormRegistry(tmp_path / "data" / "forms.json", tmp_path / "data" / "forms")
    species.save_nsl(species.dir_of(reg), nsl)
    definition = {"fields": [{"key": "조사구역", "type": "text", "ctx": "zone"}, {"key": "조사일자", "type": "date", "ctx": "date"},
                             {"key": "종명", "type": "text", "ctx": "species"},
                             {"key": "관찰", "type": "table", "columns": ["종명", "개체수"], "col_ctx": {"종명": "species"}}]}
    reg.add({"id": "abcdef12", "title": "야생조류", "template": "t", "admin_key": "k", "share_url": "x", "definition": definition,
             "sp_groups": ["조류"]})
    ents = [{"seq": 1, "id": "entry0000001", "created": "2026-05-02T00:00:00Z",
             "values": {"조사구역": "가온천", "조사일자": "2026-05-01", "종명": "Anas falcata",
                        "관찰": [{"종명": "쇠백로", "개체수": "3"}, {"종명": "중대백로", "개체수": "1"}]},
             "meta": {"taxa": {"종명": {"k": "1005"}, "관찰#0,0": {"k": "1004", "o": "쇠백로사촌"}}}},
            {"seq": 2, "id": "entry0000002", "created": "2026-06-02T00:00:00Z",
             "values": {"조사구역": "가온천", "조사일자": "2026-06-01", "종명": "뜸부기", "관찰": []}, "meta": {}}]
    reg.save_entries("abcdef12", ents)
    return reg


def test_occurrence_from_records_and_csv(tmp_path, nsl):
    reg = _registry_with_records(tmp_path, nsl)
    occ = species.occurrence_from_records(reg, species.Index(nsl, None, None))
    z = occ["z:가온천"]
    assert z["5"] == {"1005": 1, "1004": 1, "1001": 1}               # 'Anas falcata' 는 기록이 보낸 KTSN(meta.taxa)으로
    assert z["6"] == {"1003": 1}                                    # 뜸부기 — 그 양식의 조사 분류군(조류)으로
    csv_data = "종명,날짜,위도,경도\n쇠백로,2026-05-03,37.55,127.01\n없는새,2026-05-03,37.5,127\n중대백로,,37.5,127\n".encode("utf-8")
    occ2, used, miss, skipped = species.occurrence_from_csv(csv_data, "출현.csv", species.Index(nsl, None, ["조류"]))
    assert used == 1 and miss == ["없는새"] and skipped == 1 and occ2 == {"g:37.5,127.0": {"5": {"1004": 1}}}
    with pytest.raises(FormsError):
        species.occurrence_from_csv("이름,값\na,b\n".encode("utf-8"), "x.csv", species.Index(nsl))


def test_excel_taxon_columns(tmp_path, nsl):
    from core import forms
    reg = _registry_with_records(tmp_path, nsl)
    form = reg.get("abcdef12")
    cur, _ = forms.current_records(reg.load_entries("abcdef12"))
    cols, rows, _ = forms.entry_rows(reg, "abcdef12", form["definition"], cur)
    assert cols[-4:] == ["종명 정명", "종명 학명", "종명 원기재명", "종명 KTSN"]
    r1 = next(r for r in rows if r.get("종명") == "Anas falcata")
    assert (r1["종명 정명"], r1["종명 KTSN"], r1["종명 원기재명"]) == ("청머리오리", "1005", "Anas falcata")   # 기록이 보낸 KTSN 으로
    t = next(r for r in rows if r.get("관찰_종명") == "쇠백로")             # 표의 종명 열 — 그 열 바로 뒤에 네 열
    assert (t["관찰_종명 정명"], t["관찰_종명 KTSN"], t["관찰_종명 원기재명"]) == ("쇠백로", "1004", "쇠백로사촌")
    t2 = next(r for r in rows if r.get("관찰_종명") == "중대백로")
    assert t2["관찰_종명 KTSN"] == "1001" and t2["관찰_종명 원기재명"] == ""
    assert cols.index("관찰_종명 정명") == cols.index("관찰_종명") + 1
    r2 = next(r for r in rows if r.get("종명") == "뜸부기")
    assert r2["종명 KTSN"] == "1003" and r2["종명 원기재명"] == ""      # 조사 분류군(조류)으로 새를 고름


def test_web_payload_stays_under_size_budget(nsl, monkeypatch):
    occ = {f"z:site{i:03d}": {"5": {"1004": i + 1, "1001": 1}} for i in range(200)}
    full = species.web_payload(nsl, {"items": []}, ["조류"], occ)
    assert len(full["occ"]) == 200
    monkeypatch.setattr(species, "WEB_BUDGET", 3000)                  # 한도를 작게 — 기록이 적은 자리부터 뺀다
    small = species.web_payload(nsl, {"items": []}, ["조류"], occ)
    assert 0 < len(small.get("occ", {})) < 200 and "z:site199" in small["occ"] and "z:site000" not in small["occ"]
    import json as _j
    assert len(_j.dumps(small, ensure_ascii=False, separators=(",", ":")).encode()) <= 3000
    monkeypatch.setattr(species, "WEB_BUDGET", 200)                   # 분류군만으로도 넘으면 좁히라고
    with pytest.raises(FormsError, match="좁혀"):
        species.web_payload(nsl, {"items": []}, ["조류"], occ)


def _fake_gbif(calls):
    """GBIF API 흉내 — 경로 → 응답. 모르는 경로는 404 처럼 {}."""
    acc = lambda key, kg="Animalia", rank="SPECIES": {"usageKey": key, "matchType": "EXACT", "status": "ACCEPTED", "rank": rank, "kingdom": kg}   # noqa: E731
    syn = lambda *xs: {"endOfRecords": True, "results": [{"canonicalName": n, "taxonomicStatus": s} for n, s in xs]}   # noqa: E731
    ver = lambda *xs: {"endOfRecords": True, "results": [{"vernacularName": n, "language": lang} for n, lang in xs]}   # noqa: E731
    table = {
        "/species/match?name=Ardea+alba&rank=SPECIES&strict=true&kingdom=Animalia": acc(11),
        "/species/11/synonyms?limit=300&offset=0": syn(("Egretta alba", "SYNONYM"), ("Casmerodius albus", "HETEROTYPIC_SYNONYM"),
                                                      ("Ardea modesta", "PROPARTE_SYNONYM"),          # 일부만 옮겨 간 이름 — 뺌
                                                      ("Egretta garzetta", "SYNONYM")),                # 다른 종의 정명 — 뺌
        "/species/11/vernacularNames?limit=300&offset=0": ver(("중대백로", "kor"), ("대백로", "kor"), ("백로", "kor"), ("Great Egret", "eng"),
                                                              ("쇠백로속", "kor")),                 # 속 이름 — 뺌
        "/species/match?name=Ardea+alba+modesta&rank=SUBSPECIES&strict=true&kingdom=Animalia": acc(12, rank="SUBSPECIES"),
        "/species/12/synonyms?limit=300&offset=0": syn(("Egretta alba", "SYNONYM")),                 # 종과 그 아종에 함께 → 종에
        "/species/match?name=Gallicrex+cinerea&rank=SPECIES&strict=true&kingdom=Animalia": {**acc(13), "kingdom": "Plantae"},   # 엉뚱한 계 — 버림
        "/species/match?name=Egretta+garzetta&rank=SPECIES&strict=true&kingdom=Animalia": acc(14),
        "/species/14/vernacularNames?limit=300&offset=0": ver(("백로", "kor")),                       # 다른 종과 겹치는 이름 — 버림
        "/species/match?name=Mareca+falcata&rank=SPECIES&strict=true&kingdom=Animalia":
            {"usageKey": 15, "matchType": "EXACT", "status": "SYNONYM", "acceptedUsageKey": 55, "rank": "SPECIES", "kingdom": "Animalia"},
        "/species/55": {"canonicalName": "Anas falcata"},                                             # GBIF 의 정명 → 이명
        "/species/match?name=Xenarcha+insularis&rank=SPECIES&strict=true&kingdom=Animalia": acc(31),  # 아속 괄호를 빼고 묻는다
        "/species/31/synonyms?limit=300&offset=0": {"endOfRecords": False, "results": [{"canonicalName": "Phanomeris insularis", "taxonomicStatus": "SYNONYM"}]},
        "/species/31/synonyms?limit=300&offset=300": syn(("Xenarcha insulana", "SYNONYM")),
    }

    def get(path):
        calls.append(path)
        return table.get(path, {})
    return get


def test_gbif_aliases_import(tmp_path, nsl):
    from core import fieldctx, forms
    reg = forms.FormRegistry(tmp_path / "data" / "forms.json", tmp_path / "data" / "forms")
    reg.add({"id": "abcdef12", "title": "야생조류 조사", "template": "t", "admin_key": "k", "share_url": "x", "sp_groups": ["조류"]})
    root = species.dir_of(reg)
    species.save_nsl(root, nsl)
    species.save_aliases(root, {"items": [["쇠백로사촌", "1004", "이명표"], ["Casmerodius albus", "1004", "이명표"]], "sources": []})
    sent = {}

    class Client:
        def set_species(self, fid, key, payload):
            sent[fid] = payload
            return {"ok": True}

    calls, prog = [], []
    r = fieldctx.gbif_import(reg, Client(), None, progress=lambda i, n: prog.append((i, n)), get=_fake_gbif(calls))
    assert r["groups"] == ["조류"] and r["taxa"] == 5 and r["asked"] == 5 and r["net_failed"] == 0 and prog[-1] == (5, 5)
    assert r["matched"] == 4                                          # 뜸부기(엉뚱한 계)만 못 맞춤
    assert not any("Silvetia" in c for c in calls)                   # 고른 분류군 밖은 묻지 않음
    items = [a for a in species.load_aliases(root)["items"] if a[2].startswith("GBIF")]
    assert sorted((a[0], a[1], a[2]) for a in items) == [("Anas falcata", "1005", "GBIF"), ("Egretta alba", "1001", "GBIF"),
                                                         ("대백로", "1001", "GBIF 국명")]
    # Casmerodius albus 는 이명표에 이미(다른 분류군) — 더하지 않음 · 백로는 두 종에 걸려 버림 · 중대백로는 정명
    assert r["n"] == 3 and r["added"] == 3 and r["sci"] == 2 and r["ko"] == 1 and r["resent"] == 1 and "CC BY" in r["cite"]
    assert ["대백로", "1001"] in sent["abcdef12"]["alias"] and ["Anas falcata", "1005"] in sent["abcdef12"]["alias"]
    idx = species.Index(nsl, species.load_aliases(root), ["조류"])
    assert idx.resolve("Egretta alba")["key"] == "1001" and idx.resolve("Egretta alba")["alias"] is True
    calls.clear()
    r = fieldctx.gbif_import(reg, Client(), ["조류", "곤충류"], get=_fake_gbif(calls))   # 물어 둔 종은 다시 묻지 않음 · GBIF 이명은 바꿔 넣음
    assert r["asked"] == 1 and all("Xenarcha" in c or "/31/" in c for c in calls) and r["n"] == 5 and r["added"] == 2
    al = species.load_aliases(root)
    assert sum(1 for a in al["items"] if a[2].startswith("GBIF")) == 5 and ["Xenarcha insulana", "3001", "GBIF"] in al["items"]
    assert sum(1 for a in al["items"] if a[0] == "대백로") == 1


def test_gbif_aliases_trimmed_first_under_budget(nsl, monkeypatch):
    al = {"items": [["Anas falcata", "1005", "이전 판"]] + [[f"Gbifname number{i:03d}", "1004", "GBIF"] for i in range(100)]
          + [["대백로", "1001", "GBIF 국명"]]}
    full = species.web_payload(nsl, al, ["조류"])
    assert len(full["alias"]) == 102
    import json as _j
    base = species.web_payload(nsl, {"items": al["items"][:1]}, ["조류"])
    monkeypatch.setattr(species, "WEB_BUDGET", len(_j.dumps(base, ensure_ascii=False, separators=(",", ":")).encode()) + 400)
    small = species.web_payload(nsl, al, ["조류"])
    assert ["Anas falcata", "1005"] in small["alias"] and ["대백로", "1001"] in small["alias"]   # 다른 출처·한글 이름은 남고
    assert 1 < len(small["alias"]) < 102                                                      # 학명 동의어는 넘치는 만큼 뺌


def test_species_files_unreadable_raise_instead_of_wiping(tmp_path, nsl):
    """이명 파일을 못 읽으면(형식 오류·잠김) 빈 것으로 여기고 덮어쓰지 않는다 — 쌓아 둔 이명이 사라지지 않게."""
    root = tmp_path / "species"
    root.mkdir()
    assert species.load_aliases(root) == {"items": [], "sources": []} and species.load_gbif(root) == {"taxa": {}}   # 아직 없음
    (root / "aliases.json").write_text("{깨짐", encoding="utf-8")
    (root / "gbif.json").write_text("[]", encoding="utf-8")
    with pytest.raises(FormsError, match="형식"):
        species.load_aliases(root)
    with pytest.raises(FormsError, match="형식"):
        species.load_gbif(root)


def test_alias_order_same_on_pc_and_web(nsl):
    """같은 글자가 두 분류군에 걸리면 PC(Index)와 웹 종 사전이 같은 쪽을 쓴다 — 다른 출처가 GBIF 보다 먼저."""
    al = {"items": [["대백로", "1001", "GBIF 국명"], ["대백로", "1004", "이명표"], ["GBIF정리본", "1005", "GBIF정리본_2023"]]}
    assert species.Index(nsl, al, ["조류"]).resolve("대백로")["key"] == "1004"
    p = species.web_payload(nsl, al, ["조류"])
    assert [a for a in p["alias"] if a[0] == "대백로"][0] == ["대백로", "1004"]
    assert not species.is_gbif(al["items"][2])                       # 파일 이름이 GBIF 로 시작해도 GBIF 이명이 아님


def test_occurrence_kept_before_gbif_synonyms(nsl, monkeypatch):
    """웹 한도 — 다른 출처 이명 · GBIF 한글 이름 · 출현 기록 · GBIF 학명 동의어 순으로 채운다."""
    import json as _j
    occ = {f"z:site{i:03d}": {"5": {"1004": i + 1}} for i in range(40)}
    gb = [[f"Gbifname number{i:03d}", "1004", "GBIF"] for i in range(300)]
    base = species.web_payload(nsl, {"items": []}, ["조류"])
    monkeypatch.setattr(species, "WEB_BUDGET", len(_j.dumps(base, ensure_ascii=False, separators=(",", ":")).encode()) + 1500)
    without = species.web_payload(nsl, {"items": []}, ["조류"], occ)
    withg = species.web_payload(nsl, {"items": gb}, ["조류"], occ)
    assert len(withg["occ"]) == len(without["occ"]) > 0               # GBIF 학명 동의어가 출현 기록을 밀어내지 않음
    for p in (without, withg):
        assert len(_j.dumps(p, ensure_ascii=False, separators=(",", ":")).encode()) <= species.WEB_BUDGET
    monkeypatch.setattr(species, "MAX_WEB_ALIAS", 50)                 # 웹이 받는 이명 수(worker 30,000)도 지킨다
    monkeypatch.setattr(species, "WEB_BUDGET", 1_750_000)
    assert len(species.web_payload(nsl, {"items": gb}, ["조류"])["alias"]) == 50


def test_previous_edition_split_and_author_particles(nsl):
    """옛 이름 하나가 둘로 나뉘면 이명으로 쓰지 않는다 · 명명자의 'ex' 는 학명 낱말이 아니다."""
    assert species._sci_words("Aaa bbb Thunb. ex Murray var. ccc") == {"aaa", "bbb", "ccc"}
    cur = {"taxa": [["1", "관속식물류", "Ddd eee", "Nakai ex Mori", "", "갈래풀", "species", "", "", "Ddd", "F"],
                    ["2", "관속식물류", "Ggg hhh", "", "", "새풀가", "species", "", "", "Ggg", "F"],
                    ["3", "관속식물류", "Ggg iii", "", "", "새풀나", "species", "", "", "Ggg", "F"]]}
    old = {"ver": "옛판", "taxa": [["9", "관속식물류", "Aaa bbb Thunb. ex Murray var. ccc", "", "", "갈래풀", "var", "", "", "Aaa", "F"],
                                  ["2", "관속식물류", "Ggg old", "", "", "새풀가", "species", "", "", "Ggg", "F"],
                                  ["3", "관속식물류", "Ggg old", "", "", "새풀나", "species", "", "", "Ggg", "F"]]}
    assert species.diff_aliases(old, cur) == []                       # 'ex' 로만 겹치면 잇지 않음 · 'Ggg old' 는 2·3 으로 나뉨


def test_gbif_stale_answers_not_used(nsl):
    """학명이 바뀐 분류군의 옛 답(다시 묻지 못한 것)은 이명으로 쓰지 않는다."""
    cache = {"taxa": {"1005": {"q": "Anas falcata", "m": 1, "n": [["Querquedula falcata", "sci"]]},
                      "1004": {"q": "Egretta garzetta", "m": 1, "n": [["Ardea garzetta", "sci"]]}}}
    assert species.gbif_items(nsl, cache) == [["Ardea garzetta", "1004", "GBIF"]]
