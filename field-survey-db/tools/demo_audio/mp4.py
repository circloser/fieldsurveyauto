# -*- coding: utf-8 -*-
"""mp4(ISO BMFF) 상자 읽기·쓰기 — 표준 라이브러리 + numpy 만으로.

  · info(path)        트랙·코덱·길이·표본 수(음성 트랙이 들어갔는지, 길이가 맞는지 확인용). 파일 전체가 아니라 moov 만 읽는다.
  · remux(v, a, out)  영상 파일의 영상 트랙 + 음성 파일(m4a)의 음성 트랙을 **다시 인코딩하지 않고** 한 mp4 로 묶는다.
                      표본 바이트를 그대로 옮기므로 화면은 원래 영상과 비트 단위로 같다. moov 를 앞에 두고(바로 재생 시작),
                      0.5초 단위로 영상·음성 덩어리를 번갈아 놓는다.
  · python -m tools.demo_audio.mp4 a.mp4 [b.mp4 …]    상자 구조를 찍어 본다.
"""
from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

import numpy as np

_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts"}


class Mp4Error(RuntimeError):
    pass


class Box:
    """상자 하나 — 그릇(children)이거나 잎(data: 머리 8바이트를 뺀 내용)."""
    __slots__ = ("type", "data", "children")

    def __init__(self, type_: bytes, data: bytes = b"", children: list["Box"] | None = None):
        self.type, self.data, self.children = type_, data, children

    def find(self, *path: bytes) -> "Box | None":
        box = self
        for t in path:
            box = next((c for c in (box.children or []) if c.type == t), None)
            if box is None:
                return None
        return box

    def all(self, type_: bytes) -> list["Box"]:
        return [c for c in (self.children or []) if c.type == type_]

    def replace(self, type_: bytes, new: "Box") -> None:
        for i, c in enumerate(self.children):
            if c.type == type_:
                self.children[i] = new
                return
        self.children.append(new)

    def serialize(self) -> bytes:
        body = b"".join(c.serialize() for c in self.children) if self.children is not None else self.data
        if len(body) + 8 > 0xFFFFFFFF:
            raise Mp4Error("상자가 너무 큽니다(4GB 초과).")
        return struct.pack(">I4s", len(body) + 8, self.type) + body


def _parse(buf: bytes, start: int, end: int) -> list[Box]:
    out, p = [], start
    while p + 8 <= end:
        size, typ = struct.unpack(">I4s", buf[p:p + 8])
        head = 8
        if size == 1:
            size = struct.unpack(">Q", buf[p + 8:p + 16])[0]
            head = 16
        elif size == 0:
            size = end - p
        if size < head or p + size > end:
            raise Mp4Error(f"상자 '{typ.decode('latin1')}' 의 크기가 이상합니다.")
        if typ in _CONTAINERS:
            out.append(Box(typ, children=_parse(buf, p + head, p + size)))
        else:
            out.append(Box(typ, bytes(buf[p + head:p + size])))
        p += size
    return out


def top_boxes(f) -> list[tuple[bytes, int, int, int]]:
    """파일 맨 위 상자들 → [(종류, 위치, 머리 길이, 전체 크기)]."""
    f.seek(0, os.SEEK_END)
    end, pos, out = f.tell(), 0, []
    while pos + 8 <= end:
        f.seek(pos)
        head = f.read(16)
        size, typ = struct.unpack(">I4s", head[:8])
        h = 8
        if size == 1 and len(head) >= 16:
            size = struct.unpack(">Q", head[8:16])[0]
            h = 16
        elif size == 0:
            size = end - pos
        if size < h:
            break
        out.append((typ, pos, h, size))
        pos += size
    return out


def load(path) -> tuple[bytes, Box, list[tuple[bytes, int, int, int]]]:
    """mp4 를 연다 → (ftyp 상자 바이트, moov 나무, 맨 위 상자 목록)."""
    with open(path, "rb") as f:
        top = top_boxes(f)
        ftyp, moov = b"", None
        for typ, pos, h, size in top:
            if typ == b"ftyp" and not ftyp:
                f.seek(pos)
                ftyp = f.read(size)
            elif typ == b"moov" and moov is None:
                f.seek(pos + h)
                buf = f.read(size - h)
                moov = Box(b"moov", children=_parse(buf, 0, len(buf)))
    if moov is None:
        raise Mp4Error(f"moov 상자가 없습니다(mp4 가 아니거나 덜 쓰인 파일): {path}")
    return ftyp, moov, top


# ---------------------------------------------------------------- 상자 내용 읽기
def _full(data: bytes) -> tuple[int, int]:
    return data[0], int.from_bytes(data[1:4], "big")


def _mvhd(data: bytes) -> dict:
    if data[0] == 1:
        ts, dur = struct.unpack(">IQ", data[20:32])
        return {"version": 1, "timescale": ts, "duration": dur, "next_id_at": len(data) - 4}
    ts, dur = struct.unpack(">II", data[12:20])
    return {"version": 0, "timescale": ts, "duration": dur, "next_id_at": len(data) - 4}


def _tkhd(data: bytes) -> dict:
    if data[0] == 1:
        tid = struct.unpack(">I", data[20:24])[0]
        dur = struct.unpack(">Q", data[28:36])[0]
    else:
        tid = struct.unpack(">I", data[12:16])[0]
        dur = struct.unpack(">I", data[20:24])[0]
    w, h = struct.unpack(">II", data[-8:])
    return {"version": data[0], "id": tid, "duration": dur, "width": w / 65536, "height": h / 65536}


def _set_tkhd(data: bytes, tid: int | None = None, duration: int | None = None) -> bytes:
    b = bytearray(data)
    if data[0] == 1:
        if tid is not None:
            b[20:24] = struct.pack(">I", tid)
        if duration is not None:
            b[28:36] = struct.pack(">Q", duration)
    else:
        if tid is not None:
            b[12:16] = struct.pack(">I", tid)
        if duration is not None:
            b[20:24] = struct.pack(">I", min(duration, 0xFFFFFFFF))
    return bytes(b)


def _mdhd(data: bytes) -> tuple[int, int]:
    if data[0] == 1:
        return struct.unpack(">IQ", data[20:32])
    return struct.unpack(">II", data[12:20])


def _elst(data: bytes) -> list[tuple[int, int, float]]:
    """편집 목록 → [(구간 길이(영화 시간 단위), 미디어 시작(트랙 시간 단위, −1 은 빈 구간), 속도)]."""
    ver, n = data[0], struct.unpack(">I", data[4:8])[0]
    out, p = [], 8
    for _ in range(n):
        if ver == 1:
            seg, mt = struct.unpack(">Qq", data[p:p + 16])
            p += 16
        else:
            seg, mt = struct.unpack(">Ii", data[p:p + 8])
            p += 8
        rate = struct.unpack(">i", data[p:p + 4])[0] / 65536
        p += 4
        out.append((seg, mt, rate))
    return out


def _scale_elst(data: bytes, num: int, den: int) -> bytes:
    """편집 목록의 구간 길이(영화 시간 단위)를 다른 영화 시간 단위로 옮긴다."""
    ver, n = data[0], struct.unpack(">I", data[4:8])[0]
    b, p = bytearray(data), 8
    for _ in range(n):
        if ver == 1:
            b[p:p + 8] = struct.pack(">Q", round(struct.unpack(">Q", data[p:p + 8])[0] * num / den))
            p += 20
        else:
            b[p:p + 4] = struct.pack(">I", round(struct.unpack(">I", data[p:p + 4])[0] * num / den))
            p += 12
    return bytes(b)


def _table(data: bytes, width: int, fmt: str) -> np.ndarray:
    """FullBox 표(머리 4 + 개수 4 뒤에 같은 크기 항목들) → numpy 배열."""
    n = struct.unpack(">I", data[4:8])[0]
    return np.frombuffer(data, dtype=fmt, count=n * width, offset=8).reshape(n, width) if width > 1 \
        else np.frombuffer(data, dtype=fmt, count=n, offset=8)


def _samples(trak: Box) -> dict:
    """트랙의 표본 표 → 표본마다의 파일 위치·크기·시각(초)."""
    stbl = trak.find(b"mdia", b"minf", b"stbl")
    if stbl is None:
        raise Mp4Error("표본 표(stbl)가 없습니다.")
    stsz, stsc, stts = stbl.find(b"stsz"), stbl.find(b"stsc"), stbl.find(b"stts")
    stco, co64 = stbl.find(b"stco"), stbl.find(b"co64")
    if stsz is None or stsc is None or stts is None or (stco is None and co64 is None):
        raise Mp4Error("표본 표가 온전하지 않습니다(stsz/stsc/stts/stco).")
    fixed, count = struct.unpack(">II", stsz.data[4:12])
    sizes = np.full(count, fixed, np.int64) if fixed else np.frombuffer(stsz.data, ">u4", count, 12).astype(np.int64)
    chunk_off = (_table(stco.data, 1, ">u4") if stco is not None else _table(co64.data, 1, ">u8")).astype(np.int64)
    sc = _table(stsc.data, 3, ">u4").astype(np.int64)
    if len(sc) and np.any(sc[:, 2] != 1):
        raise Mp4Error("표본 설명이 여러 개인 트랙은 다루지 않습니다.")
    per_chunk = np.zeros(len(chunk_off), np.int64)
    for i in range(len(sc)):
        first = sc[i, 0] - 1
        last = (sc[i + 1, 0] - 1) if i + 1 < len(sc) else len(chunk_off)
        per_chunk[first:last] = sc[i, 1]
    if per_chunk.sum() != count:
        raise Mp4Error(f"표본 수가 맞지 않습니다(stsc {int(per_chunk.sum())} / stsz {count}).")
    chunk_of = np.repeat(np.arange(len(chunk_off)), per_chunk)
    first_in_chunk = np.cumsum(per_chunk) - per_chunk
    cum = np.concatenate(([0], np.cumsum(sizes)))
    offsets = chunk_off[chunk_of] + cum[:-1] - cum[first_in_chunk[chunk_of]]
    tt = _table(stts.data, 2, ">u4").astype(np.int64)
    deltas = np.repeat(tt[:, 1], tt[:, 0])
    if len(deltas) != count:
        raise Mp4Error(f"표본 수가 맞지 않습니다(stts {len(deltas)} / stsz {count}).")
    timescale, _dur = _mdhd(trak.find(b"mdia", b"mdhd").data)
    times = (np.cumsum(deltas) - deltas) / float(timescale)
    return {"sizes": sizes, "offsets": offsets, "times": times, "count": count, "timescale": timescale,
            "media_s": float(deltas.sum()) / timescale}


def _handler(trak: Box) -> str:
    h = trak.find(b"mdia", b"hdlr")
    return h.data[8:12].decode("latin1") if h is not None else ""


def _track_info(trak: Box, movie_ts: int) -> dict:
    t: dict = {"handler": _handler(trak)}
    tk = trak.find(b"tkhd")
    if tk is not None:
        k = _tkhd(tk.data)
        t["id"] = k["id"]
        t["tkhd_duration"] = k["duration"] / movie_ts if movie_ts else None
    md = trak.find(b"mdia", b"mdhd")
    if md is not None:
        ts, dur = _mdhd(md.data)
        t["timescale"], t["duration"] = ts, (dur / ts if ts else None)
    stbl = trak.find(b"mdia", b"minf", b"stbl")
    if stbl is not None:
        sd = stbl.find(b"stsd")
        if sd is not None and len(sd.data) >= 16:
            t["codec"] = sd.data[12:16].decode("latin1")
            if t["handler"] == "vide" and len(sd.data) >= 44:
                t["wh"] = struct.unpack(">HH", sd.data[40:44])
            elif t["handler"] == "soun" and len(sd.data) >= 44:
                ch, bits = struct.unpack(">HH", sd.data[32:36])
                t["audio"] = (ch, bits, struct.unpack(">I", sd.data[40:44])[0] >> 16)
        sz = stbl.find(b"stsz")
        if sz is not None:
            t["samples"] = struct.unpack(">I", sz.data[8:12])[0]
        ss = stbl.find(b"stss")
        if ss is not None:
            t["keyframes"] = struct.unpack(">I", ss.data[4:8])[0]
        tt = stbl.find(b"stts")
        if tt is not None and t.get("timescale"):
            e = _table(tt.data, 2, ">u4")
            t["sample_deltas"] = [(int(c), int(d)) for c, d in e[:4]] + (["…"] if len(e) > 4 else [])
        t["has_ctts"] = stbl.find(b"ctts") is not None
    el = trak.find(b"edts", b"elst")
    if el is not None and t.get("timescale"):
        t["edits"] = [(round(seg / movie_ts, 5), (round(mt / t["timescale"], 5) if mt >= 0 else -1), rate)
                      for seg, mt, rate in _elst(el.data)]
    if t.get("samples") and t.get("duration") and t["handler"] == "vide":
        t["fps"] = round(t["samples"] / t["duration"], 4)
    return t


def info(path) -> dict:
    """mp4 의 트랙·코덱·길이·표본 수. {"duration": 초, "tracks": [{"handler": "vide"|"soun", "codec": "avc1"|"mp4a", …}], …}."""
    _ftyp, moov, top = load(path)
    mv = _mvhd(moov.find(b"mvhd").data)
    names = [t.decode("latin1") for t, *_ in top]
    out = {"path": str(path), "size": Path(path).stat().st_size, "top": names,
           "faststart": "moov" in names and "mdat" in names and names.index("moov") < names.index("mdat"),
           "timescale": mv["timescale"], "duration": mv["duration"] / mv["timescale"] if mv["timescale"] else None,
           "tracks": [_track_info(t, mv["timescale"]) for t in moov.all(b"trak")]}
    return out


def track(info_: dict, handler: str) -> dict | None:
    return next((t for t in info_["tracks"] if t.get("handler") == handler), None)


# ---------------------------------------------------------------- 다시 인코딩하지 않고 묶기
def _chunks(times: np.ndarray, chunk_s: float) -> list[tuple[int, int]]:
    """표본들을 chunk_s 초 단위 덩어리로 → [(첫 표본, 끝 표본(미포함))]."""
    if len(times) == 0:
        return []
    slot = np.floor(times / chunk_s + 1e-9).astype(np.int64)
    cuts = np.flatnonzero(np.diff(slot)) + 1
    edges = np.concatenate(([0], cuts, [len(times)]))
    return [(int(a), int(b)) for a, b in zip(edges[:-1], edges[1:])]


def _stsc(per_chunk: list[int]) -> Box:
    rows, last = [], None
    for i, n in enumerate(per_chunk):
        if n != last:
            rows.append((i + 1, n, 1))
            last = n
    return Box(b"stsc", struct.pack(">II", 0, len(rows)) + b"".join(struct.pack(">III", *r) for r in rows))


def _offsets_box(offsets: list[int], wide: bool) -> Box:
    if wide:
        return Box(b"co64", struct.pack(">II", 0, len(offsets)) + np.asarray(offsets, ">u8").tobytes())
    return Box(b"stco", struct.pack(">II", 0, len(offsets)) + np.asarray(offsets, ">u4").tobytes())


def _retable(trak: Box, per_chunk: list[int], offsets: list[int], wide: bool) -> None:
    """트랙의 덩어리 표(stsc, stco/co64)를 새 배치로 바꾼다. 다른 표(크기·시각·키프레임)는 그대로."""
    stbl = trak.find(b"mdia", b"minf", b"stbl")
    kids = [c for c in stbl.children if c.type not in (b"stsc", b"stco", b"co64")]
    kids += [_stsc(per_chunk), _offsets_box(offsets, wide)]
    stbl.children = kids


def remux(video_mp4, audio_m4a, out_mp4, chunk_s: float = 0.5) -> dict:
    """영상 파일의 영상 트랙 + 음성 파일의 음성 트랙 → 한 mp4(다시 인코딩하지 않는다).

    영상 파일에 음성 트랙이 있어도 쓰지 않는다(영상 트랙만 가져온다). 결과의 길이는 두 트랙 가운데 긴 쪽.
    """
    video_mp4, audio_m4a, out_mp4 = Path(video_mp4), Path(audio_m4a), Path(out_mp4)
    ftyp, vmoov, _ = load(video_mp4)
    _f2, amoov, _ = load(audio_m4a)
    vtrak = next((t for t in vmoov.all(b"trak") if _handler(t) == "vide"), None)
    atrak = next((t for t in amoov.all(b"trak") if _handler(t) == "soun"), None)
    if vtrak is None:
        raise Mp4Error(f"영상 트랙이 없습니다: {video_mp4}")
    if atrak is None:
        raise Mp4Error(f"음성 트랙이 없습니다: {audio_m4a}")
    vs, as_ = _samples(vtrak), _samples(atrak)
    vmv, amv = _mvhd(vmoov.find(b"mvhd").data), _mvhd(amoov.find(b"mvhd").data)
    movie_ts = vmv["timescale"]

    # 트랙 번호·길이(영화 시간 단위)를 영상 파일 기준으로 맞춘다
    vtk, atk = _tkhd(vtrak.find(b"tkhd").data), _tkhd(atrak.find(b"tkhd").data)
    a_id = vtk["id"] + 1
    a_dur = round(atk["duration"] * movie_ts / amv["timescale"])
    atrak.replace(b"tkhd", Box(b"tkhd", _set_tkhd(atrak.find(b"tkhd").data, tid=a_id, duration=a_dur)))
    el = atrak.find(b"edts", b"elst")
    if el is not None and amv["timescale"] != movie_ts:
        atrak.find(b"edts").replace(b"elst", Box(b"elst", _scale_elst(el.data, movie_ts, amv["timescale"])))
    mv = bytearray(vmoov.find(b"mvhd").data)
    total = max(vtk["duration"], a_dur)
    if vmv["version"] == 1:
        mv[24:32] = struct.pack(">Q", total)
    else:
        mv[16:20] = struct.pack(">I", total)
    mv[vmv["next_id_at"]:vmv["next_id_at"] + 4] = struct.pack(">I", a_id + 1)

    # 배치: 시각 순서로 영상·음성 덩어리를 번갈아
    plan = [(float(vs["times"][a]), 0, a, b) for a, b in _chunks(vs["times"], chunk_s)]
    plan += [(float(as_["times"][a]), 1, a, b) for a, b in _chunks(as_["times"], chunk_s)]
    plan.sort(key=lambda c: (c[0], c[1]))
    payload = int(vs["sizes"].sum() + as_["sizes"].sum())
    others = [c for c in vmoov.children if c.type not in (b"mvhd", b"trak")]
    wide = payload + (64 << 20) > 0xFFFFFFFF
    per = ([], [])
    for _t, which, a, b in plan:
        per[which].append(b - a)

    def build(off_v: list[int], off_a: list[int]) -> bytes:
        _retable(vtrak, per[0], off_v, wide)
        _retable(atrak, per[1], off_a, wide)
        return Box(b"moov", children=[Box(b"mvhd", bytes(mv)), vtrak, atrak] + others).serialize()

    moov_len = len(build([0] * len(per[0]), [0] * len(per[1])))
    mdat_head = 16 if payload + 8 > 0xFFFFFFFF else 8
    pos = len(ftyp) + moov_len + mdat_head
    offs = ([], [])
    for _t, which, a, b in plan:
        offs[which].append(pos)
        pos += int((vs if which == 0 else as_)["sizes"][a:b].sum())
    moov = build(offs[0], offs[1])
    if len(moov) != moov_len:
        raise Mp4Error("moov 크기가 달라졌습니다(내부 오류).")

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_mp4.with_name(f"{out_mp4.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as out, open(video_mp4, "rb") as fv, open(audio_m4a, "rb") as fa:
            out.write(ftyp)
            out.write(moov)
            out.write(struct.pack(">I4sQ", 1, b"mdat", payload + 16) if mdat_head == 16 else struct.pack(">I4s", payload + 8, b"mdat"))
            for _t, which, a, b in plan:
                src, tab = (fv, vs) if which == 0 else (fa, as_)
                o, z = tab["offsets"], tab["sizes"]
                i = a
                while i < b:                                   # 원본에서 이어져 있는 표본들은 한 번에 읽는다
                    j = i + 1
                    while j < b and o[j] == o[j - 1] + z[j - 1]:
                        j += 1
                    n = int(z[i:j].sum())
                    src.seek(int(o[i]))
                    data = src.read(n)
                    if len(data) != n:
                        raise Mp4Error("표본 자료를 다 읽지 못했습니다(원본 파일이 잘렸습니다).")
                    out.write(data)
                    i = j
            if out.tell() != len(ftyp) + moov_len + mdat_head + payload:
                raise Mp4Error("쓴 크기가 계획과 다릅니다(내부 오류).")
        os.replace(tmp, out_mp4)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return {"video_samples": vs["count"], "audio_samples": as_["count"], "chunks": len(plan),
            "video_s": vtk["duration"] / movie_ts, "audio_s": a_dur / movie_ts, "duration": total / movie_ts,
            "size": out_mp4.stat().st_size}


# ---------------------------------------------------------------- 구조 찍어 보기
def dump(path, out=sys.stdout) -> None:
    _ftyp, moov, top = load(path)
    print(Path(path).name, "맨 위:", [(t.decode("latin1"), size) for t, _p, _h, size in top], file=out)
    print("  ftyp:", _ftyp[8:12], [_ftyp[i:i + 4] for i in range(16, len(_ftyp), 4)], file=out)

    def walk(box: Box, depth: int) -> None:
        note = ""
        d = box.data
        if box.type == b"mvhd":
            m = _mvhd(d)
            note = f"timescale={m['timescale']} duration={m['duration']} ({m['duration'] / m['timescale']:.5f}s) next_id={struct.unpack('>I', d[-4:])[0]}"
        elif box.type == b"tkhd":
            k = _tkhd(d)
            note = f"flags={_full(d)[1]:#x} id={k['id']} duration={k['duration']} {k['width']:.0f}x{k['height']:.0f}"
        elif box.type == b"mdhd":
            ts, dur = _mdhd(d)
            note = f"timescale={ts} duration={dur} ({dur / ts:.5f}s)"
        elif box.type == b"hdlr":
            note = d[8:12].decode("latin1")
        elif box.type == b"elst":
            note = str(_elst(d))
        elif box.type in (b"stts", b"ctts"):
            e = _table(d, 2, ">u4")
            note = f"{len(e)}항목 {e[:4].tolist()}{'…' if len(e) > 4 else ''}"
        elif box.type == b"stsc":
            e = _table(d, 3, ">u4")
            note = f"{len(e)}항목 {e[:4].tolist()}{'…' if len(e) > 4 else ''}"
        elif box.type in (b"stco", b"co64", b"stss"):
            e = _table(d, 1, ">u8" if box.type == b"co64" else ">u4")
            note = f"{len(e)}개 {e[:4].tolist()}{'…' if len(e) > 4 else ''}"
        elif box.type == b"stsz":
            fixed, n = struct.unpack(">II", d[4:12])
            note = f"표본 {n}개" + (f" 고정 크기 {fixed}" if fixed else "")
        elif box.type == b"stsd":
            note = d[12:16].decode("latin1") + f" (항목 {struct.unpack('>I', d[4:8])[0]}개, {len(d)}바이트)"
        size = len(box.serialize())
        print("  " + "  " * depth + f"{box.type.decode('latin1')} [{size}] {note}", file=out)
        for c in box.children or []:
            walk(c, depth + 1)
    walk(moov, 0)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    for p in sys.argv[1:]:
        dump(p)
