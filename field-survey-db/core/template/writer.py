"""템플릿 기반 엑셀 출력 — 박스 순서 = 열 순서, 파일 하나당 한 행.

sheet_name_field 를 주면 요약 시트 뒤에 대상지(행)마다 개별 시트(항목|값)를 만든다.
"""
from __future__ import annotations

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core.report import _sheet_name, record_sheet_base

_HEADER_FILL = PatternFill("solid", fgColor="191F28")
_HEADER_FONT = Font(color="FFFFFF", bold=True, size=11)
_CENTER = Alignment(horizontal="center", vertical="center")

# 이상치 칸 — 옅은 주황 배경 + 진한 주황 굵은 글씨 + 셀 메모(사유)
_OUT_FILL = PatternFill("solid", fgColor="FFE9D8")
_OUT_FONT = Font(color="C2410C", bold=True)


IMG_PREFIX = "__IMG__:"   # 이미지 캡처 박스 값 표식(core.pdf_pipeline.IMG_PREFIX 와 동일)


def _row_values(row: dict, fields: list[str], num_fields=None) -> list:
    """엑셀 한 줄 값 — '숫자' 유형 열은 수(int/float)로 넣어 합계·평균·정렬이 되게 한다.

    숫자로 지정한 열만 바꾼다(일반 열의 '001' 같은 값이 1이 되지 않도록).
    값 전체가 숫자가 아니면(빈칸·'없음'·'좌안 12 우안 15') 글자 그대로 둔다.
    """
    from core.numeric import excel_cell_value
    nums = set(num_fields or ())
    return [row.get("_파일명", "")] + [excel_cell_value(row.get(f, ""), f in nums) for f in fields]


def _append_row(ws, values: list) -> None:
    """값 한 줄 넣기 — '='로 시작하는 글자(현장에서 적은 값)가 엑셀 수식으로 바뀌지 않게 글자 칸으로 둔다."""
    ws.append(values)
    for c in ws[ws.max_row]:
        if c.data_type == "f":
            c.data_type = "s"


def _place_images(ws, row_idx: int, row: dict, fields: list[str],
                  col_offset: int = 2) -> None:
    """'이미지' 모드 값(__IMG__:경로)은 글자 대신 그림을 셀에 넣는다."""
    from openpyxl.drawing.image import Image as XLImage

    for j, f in enumerate(fields):
        v = row.get(f, "")
        if not (isinstance(v, str) and v.startswith(IMG_PREFIX)):
            continue
        col = col_offset + j
        cell = ws.cell(row=row_idx, column=col)
        cell.value = None
        try:
            img = XLImage(v[len(IMG_PREFIX):])
            scale = min(160 / max(1, img.width), 90 / max(1, img.height), 1.0)
            img.width = int(img.width * scale)
            img.height = int(img.height * scale)
            img.anchor = cell.coordinate
            ws.add_image(img)
            rd = ws.row_dimensions[row_idx]
            rd.height = max(rd.height or 15, img.height * 0.75 + 4)
            cl = get_column_letter(col)
            cd = ws.column_dimensions[cl]
            cd.width = max(cd.width or 10, img.width / 7 + 2)
        except Exception:  # noqa: BLE001  (그림 파일 유실 등 — 표식만 남김)
            cell.value = "[이미지]"


def _mark_outliers(ws, row_idx: int, row: dict, fields: list[str],
                   col_offset: int = 2) -> None:
    """행 dict의 '_이상치'({필드: 사유})를 읽어 해당 셀에 서식·메모를 입힌다."""
    flags = row.get("_이상치") or {}
    if not flags:
        return
    for j, f in enumerate(fields):
        reason = flags.get(f)
        if not reason:
            continue
        c = ws.cell(row=row_idx, column=col_offset + j)
        c.fill = _OUT_FILL
        c.font = _OUT_FONT
        c.comment = Comment(str(reason), "오토다타")


def write_bundle_excel(groups: list[dict], out_path: str, num_fields=None,
                       first_col: str = "파일명") -> str:
    """서식별 시트로 나눠 저장(AI 번들 추출용).

    groups: [{"label": 시트이름, "fields": [열...], "rows": [{'_파일명':.., field:val}]}]
    num_fields: '숫자' 유형 열 이름들(엑셀에 수로 기록). 시트마다 다르면 g["num_fields"] 로 준다.
    first_col: 첫 열(행의 '_파일명' 값) 머리글 — 디지털 입력 기록은 파일이 아니라 '기록'.
    """
    wb = Workbook()
    wb.remove(wb.active)  # 기본 시트 제거 후 서식별로 생성
    used: set[str] = set()
    for g in groups:
        title = _sheet_name(g.get("label") or "추출결과", used)
        used.add(title)
        ws = wb.create_sheet(title)
        headers = [first_col] + list(g["fields"])
        ws.append(headers)
        for col in range(1, len(headers) + 1):
            c = ws.cell(row=1, column=col)
            c.fill = _HEADER_FILL
            c.font = _HEADER_FONT
            c.alignment = _CENTER
        ws.freeze_panes = "A2"
        nums = g.get("num_fields") or num_fields
        for row in g["rows"]:
            _append_row(ws, _row_values(row, list(g["fields"]), nums))
            _place_images(ws, ws.max_row, row, list(g["fields"]))
            _mark_outliers(ws, ws.max_row, row, list(g["fields"]))
        for i, h in enumerate(headers, start=1):
            ws.column_dimensions[get_column_letter(i)].width = max(10, min(30, len(str(h)) * 2 + 4))
    if not wb.sheetnames:  # 추출 결과가 하나도 없을 때
        wb.create_sheet("추출결과")
    wb.save(out_path)
    return out_path


def _style_header(ws, ncols: int) -> None:
    for col in range(1, ncols + 1):
        c = ws.cell(row=1, column=col)
        c.fill = _HEADER_FILL
        c.font = _HEADER_FONT
        c.alignment = _CENTER
    ws.freeze_panes = "A2"


def write_template_excel(rows: list[dict], fields: list[str], out_path: str,
                         sheet_name_field: str | None = None,
                         group_field: str | None = None,
                         max_sheets: int = 300, num_fields=None) -> str:
    """rows: [{'_파일명':..., field: value, ...}], fields: 박스 순서.

    group_field: 그 필드 값(예: 제목)이 같은 행끼리 묶어 값 이름의 시트로 분류.
    sheet_name_field: 행(대상지)마다 개별 시트(항목|값). 둘은 배타적으로 쓰인다.
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "추출결과"
    headers = ["파일명"] + fields
    ws.append(headers)
    for col in range(1, len(headers) + 1):
        c = ws.cell(row=1, column=col)
        c.fill = _HEADER_FILL
        c.font = _HEADER_FONT
        c.alignment = _CENTER
    ws.freeze_panes = "A2"

    for row in rows:
        _append_row(ws, _row_values(row, fields, num_fields))
        _place_images(ws, ws.max_row, row, fields)
        _mark_outliers(ws, ws.max_row, row, fields)

    for i, h in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(i)].width = max(10, min(30, len(str(h)) * 2 + 4))

    # 제목(양식)별 분류 시트 — 같은 값의 행들을 묶어 그 값 이름의 시트로
    if group_field:
        groups: dict[str, list[dict]] = {}
        for row in rows:
            key = str(row.get(group_field, "") or "").strip() or "(제목없음)"
            groups.setdefault(key, []).append(row)
        for gname, grows in list(groups.items())[:max_sheets]:
            s = wb.create_sheet(_sheet_name(gname, set(wb.sheetnames)))
            s.append(headers)
            _style_header(s, len(headers))
            for row in grows:
                _append_row(s, _row_values(row, fields, num_fields))
                _place_images(s, s.max_row, row, fields)
                _mark_outliers(s, s.max_row, row, fields)
            for i, h in enumerate(headers, start=1):
                s.column_dimensions[get_column_letter(i)].width = max(10, min(30, len(str(h)) * 2 + 4))

    # 대상지별 개별 시트(항목|값 세로표) — 시트 이름 = 선택한 추출값
    if sheet_name_field:
        for n, row in enumerate(rows):
            if n >= max_sheets:
                break
            s = wb.create_sheet(_sheet_name(record_sheet_base(row, sheet_name_field),
                                            set(wb.sheetnames)))
            s.append(["항목", "값"])
            for col in (1, 2):
                c = s.cell(row=1, column=col)
                c.fill = _HEADER_FILL
                c.font = _HEADER_FONT
                c.alignment = _CENTER
            _append_row(s, ["파일명", row.get("_파일명", "")])
            flags = row.get("_이상치") or {}
            from core.numeric import excel_cell_value
            nums = set(num_fields or ())
            for f in fields:
                _append_row(s, [f, excel_cell_value(row.get(f, ""), f in nums)])
                if flags.get(f):
                    c = s.cell(row=s.max_row, column=2)
                    c.fill = _OUT_FILL
                    c.font = _OUT_FONT
                    c.comment = Comment(str(flags[f]), "오토다타")
            s.column_dimensions["A"].width = 22
            s.column_dimensions["B"].width = 34
            s.freeze_panes = "A2"

    wb.save(out_path)
    return out_path
