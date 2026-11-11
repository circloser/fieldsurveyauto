# -*- coding: utf-8 -*-
"""화면 프레임 받는 프로세스 — 브라우저의 디버깅 포트(CDP, 웹소켓)에 직접 붙어 화면 전송(screencast)을 받는다.

    python -m tools.demo_video.capture --port <디버깅 포트> --target <대상 id> --out <폴더> --name pc --t0 <perf_counter 기준>

녹화 프로세스(Playwright·asyncio)와 따로 도는 이유: 화면 전송은 프레임마다 받았다는 응답(ack)을 보내야 다음 프레임이
오는데(밀린 프레임은 브라우저가 버린다), 녹화 프로세스는 Playwright 호출을 하느라 0.1~0.3초씩 멈출 때가 있어 그 사이
움직임이 끊긴다. 이 프로세스는 받자마자 응답하고(받는 스레드), 디스크 쓰기는 다른 스레드가 한다.
표준 라이브러리만 쓴다 — 웹소켓도 여기서 직접 구현했다.

  · 프레임은 <name>.bin 한 파일에 이어 붙이고, <name>.idx(JSON 줄)에 순번 i · 받은 시각 t(녹화 기준 시계, 초) ·
    브라우저가 찍은 시각 ts(유닉스 초, 정지 화면은 없음) · 위치 o · 크기 n · 종류 k(c 화면 전송, s 정지 화면)를 적는다.
    받은 순서 그대로 쓴다(누락·뒤바뀜 없음).
  · 화면이 0.15초 동안 그대로면 정지 화면을 한 장 따로 찍어(Page.captureScreenshot, PNG) 넣는다 — 화면 전송이 마지막
    프레임을 놓쳤더라도 정지 화면은 항상 최신이다.
  · 표준 입력 명령(한 줄씩): `gap <초>`(저장 간격 — 0 모두 저장, inf 마지막 한 장만: 잘라 낼 구간·배속 구간에서 디스크를 아낀다),
    `snap`(지금 한 장), `target <대상 id>`(다른 쪽으로 바꿔 찍기), `stop`(화면이 멎기를 잠깐 기다려 마지막 한 장까지 받고 끝).
  · 표준 출력: `READY`, `SNAP <장 수>`, `DONE <장 수> …`, 오류는 `ERROR …`.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import queue
import select
import socket
import struct
import sys
import threading
import time
import urllib.request
from pathlib import Path
from core.net import http_open  # http·https 전용(file:// 등 열지 않음)

SETTLE = 0.15            # 화면이 이만큼 그대로면 정지 화면을 한 장 찍는다
SNAP_ECHO = 0.15         # 정지 화면을 찍은 직후 이 안에 오는 프레임은 그 촬영이 일으킨 것으로 본다(정지 판단을 다시 시작하지 않는다)
STOP_SETTLE = 0.15       # stop 뒤, 프레임이 이만큼 안 오면 마지막 장을 찍는다
STOP_MAX = 4.0           # stop 뒤 아무리 길어도 이 안에 끝낸다
INF = float("inf")


class WS:
    """아주 작은 웹소켓 클라이언트(RFC 6455) — 텍스트 메시지 주고받기만(확장·압축 없음)."""

    def __init__(self, host: str, port: int, path: str, timeout: float = 10.0):
        self.s = socket.create_connection((host, port), timeout=timeout)
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            self.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
        except OSError:
            pass
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        self.s.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise ConnectionError("웹소켓 연결이 끊겼습니다(핸드셰이크)")
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0]
        if b" 101" not in status:
            raise ConnectionError("웹소켓 연결 거부: " + status.decode("latin1"))
        self.buf = bytearray(rest)
        self.s.settimeout(30.0)
        self._lock = threading.Lock()

    def send(self, text: str) -> None:
        data = text.encode("utf-8")
        n = len(data)
        hdr = bytearray([0x81])
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr += struct.pack(">H", n)
        else:
            hdr.append(0x80 | 127)
            hdr += struct.pack(">Q", n)
        mask = os.urandom(4)
        hdr += mask
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
        with self._lock:
            self.s.sendall(bytes(hdr) + masked)

    def _fill(self, n: int) -> None:
        while len(self.buf) < n:
            chunk = self.s.recv(max(1 << 16, n - len(self.buf)))
            if not chunk:
                raise ConnectionError("웹소켓 연결이 끊겼습니다")
            self.buf += chunk

    def recv(self, timeout: float | None = None) -> bytes | None:
        """메시지 하나(조각 모음 포함). timeout 안에 시작된 메시지가 없으면 None."""
        parts: list[bytes] = []
        while True:
            if not self.buf and not parts and timeout is not None:
                r, _, _ = select.select([self.s], [], [], max(0.0, timeout))
                if not r:
                    return None
            self._fill(2)
            b0, b1 = self.buf[0], self.buf[1]
            fin, op, n = b0 & 0x80, b0 & 0x0F, b1 & 0x7F
            pos = 2
            if n == 126:
                self._fill(4)
                n = struct.unpack(">H", self.buf[2:4])[0]
                pos = 4
            elif n == 127:
                self._fill(10)
                n = struct.unpack(">Q", self.buf[2:10])[0]
                pos = 10
            masked = b1 & 0x80
            if masked:
                pos += 4
            self._fill(pos + n)
            payload = bytes(self.buf[pos:pos + n])
            if masked:
                m = bytes(self.buf[pos - 4:pos])
                payload = bytes(b ^ m[i & 3] for i, b in enumerate(payload))
            del self.buf[:pos + n]
            if op == 0x8:
                raise ConnectionError("브라우저가 웹소켓을 닫았습니다")
            if op == 0x9:                      # ping → pong
                with self._lock:
                    self.s.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
                continue
            if op == 0xA:
                continue
            parts.append(payload)
            if fin:
                return parts[0] if len(parts) == 1 else b"".join(parts)

    def close(self) -> None:
        try:
            self.s.close()
        except OSError:
            pass


def page_ws_path(port: int, target: str) -> str:
    """디버깅 포트에서 대상(쪽)의 웹소켓 경로를 찾는다."""
    with http_open(f"http://127.0.0.1:{port}/json/list", timeout=10) as r:
        items = json.loads(r.read().decode("utf-8"))
    for it in items:
        if it.get("id") == target:
            url = it.get("webSocketDebuggerUrl") or ""
            return "/" + url.split("/", 3)[3] if url else f"/devtools/page/{target}"
    raise RuntimeError(f"디버깅 포트 {port} 에 대상 {target} 이(가) 없습니다")


class Store(threading.Thread):
    """디스크에 쓰는 스레드 — 받은 순서대로, 저장 간격(gap) 규칙에 따라."""

    def __init__(self, out: Path, name: str):
        super().__init__(daemon=True)
        out.mkdir(parents=True, exist_ok=True)
        self.bin = open(out / f"{name}.bin", "wb", buffering=1 << 20)
        self.idx = open(out / f"{name}.idx", "w", encoding="utf-8", buffering=1)
        self.q: queue.Queue = queue.Queue()
        self.off = 0
        self.n = 0
        self.thinned = 0
        self.gap = 0.0
        self.pending = None            # 간격 때문에 미뤄 둔 마지막 프레임 (t, ts, bytes, kind)
        self.last_t = None
        self.max_q = 0

    def put(self, *item) -> None:
        self.q.put(item)
        self.max_q = max(self.max_q, self.q.qsize())

    def _write(self, t: float, ts, data: bytes, kind: str) -> None:
        self.bin.write(data)
        self.idx.write(json.dumps({"i": self.n, "t": round(t, 4), "ts": ts, "o": self.off, "n": len(data), "k": kind}) + "\n")
        self.off += len(data)
        self.n += 1
        self.last_t = t

    def _flush_pending(self) -> None:
        if self.pending is not None:
            self._write(*self.pending)
            self.pending = None

    def run(self) -> None:
        while True:
            item = self.q.get()
            op = item[0]
            if op == "frame":
                _, t, ts, b64, kind = item
                data = binascii.a2b_base64(b64)
                if self.gap <= 0 or kind == "s":
                    self._flush_pending()
                    self._write(t, ts, data, kind)
                elif self.last_t is None or t - self.last_t >= self.gap:
                    self.pending = None
                    self._write(t, ts, data, kind)
                else:
                    if self.pending is not None:
                        self.thinned += 1
                    self.pending = (t, ts, data, kind)
            elif op == "gap":
                if item[1] != self.gap:
                    self._flush_pending()          # 구간이 바뀌는 순간의 화면은 꼭 남긴다
                    self.gap = item[1]
            elif op == "close":
                self._flush_pending()
                self.bin.close()
                self.idx.close()
                return


class Recorder:
    def __init__(self, a):
        self.a = a
        self.t0 = a.t0
        self.store = Store(Path(a.out), a.name)
        self.gap = 0.0
        self.last_frame_t = None       # 화면이 마지막으로 바뀐 시각(화면 전송 프레임 기준)
        self.frames = 0
        self.snapped = True            # 마지막 변화 뒤에 정지 화면을 찍었는가
        self.snap_req = None           # (요청 id, 요청 시각, 명령으로 요청했는가)
        self.snap_done_t = -1.0
        self.msg_id = 100
        self.cmds: queue.Queue[str] = queue.Queue()
        self.stopping = False
        self.stop_t = 0.0
        self.final_asked = False
        self.finished = False
        self.ws = WS("127.0.0.1", a.port, page_ws_path(a.port, a.target))

    def now(self) -> float:
        return time.perf_counter() - self.t0

    def send(self, method: str, params: dict | None = None) -> int:
        self.msg_id += 1
        self.ws.send(json.dumps({"id": self.msg_id, "method": method, "params": params or {}}))
        return self.msg_id

    # ---- 명령
    def _stdin_loop(self) -> None:
        try:
            for line in sys.stdin:
                self.cmds.put(line.strip())
        except Exception:  # noqa: BLE001
            pass
        self.cmds.put("stop")                # 부모가 사라졌다 — 끝낸다

    def handle_cmd(self, line: str) -> None:
        cmd, _, arg = line.partition(" ")
        if cmd == "gap":
            g = INF if arg.strip().lower() in ("inf", "infinity") else max(0.0, float(arg or 0))
            self.gap = g
            self.store.put("gap", g)
        elif cmd == "snap":
            self.request_snap(by_cmd=True)
        elif cmd == "target":                      # 찍는 대상을 다른 쪽(새 탭·팝업)으로
            try:
                self.send("Page.stopScreencast")
            except OSError:
                pass
            self.ws.close()
            self.a.target = arg.strip()
            self.ws = WS("127.0.0.1", self.a.port, page_ws_path(self.a.port, self.a.target))
            self.snap_req = None
            self.send("Page.startScreencast", self.params)
        elif cmd == "stop" and not self.stopping:
            self.stopping = True
            self.stop_t = time.perf_counter()
            self.gap = 0.0
            self.store.put("gap", 0.0)

    def request_snap(self, by_cmd: bool = False) -> None:
        if self.snap_req is not None:
            if by_cmd:
                self.snap_req = (self.snap_req[0], self.snap_req[1], True)
            return
        mid = self.send("Page.captureScreenshot", {"format": "png", "optimizeForSpeed": True})
        self.snap_req = (mid, self.now(), by_cmd)

    # ---- 받기
    def on_message(self, raw: bytes) -> None:
        msg = json.loads(raw)
        if msg.get("method") == "Page.screencastFrame":
            p = msg["params"]
            self.ws.send('{"id":1,"method":"Page.screencastFrameAck","params":{"sessionId":%d}}' % int(p["sessionId"]))
            t = self.now()
            self.frames += 1
            self.store.put("frame", t, (p.get("metadata") or {}).get("timestamp"), p["data"], "c")
            if t - self.snap_done_t > SNAP_ECHO:      # 정지 화면 촬영이 일으킨 프레임이 아니면 — 화면이 바뀐 것
                self.last_frame_t = t
                self.snapped = False
            return
        if self.snap_req and msg.get("id") == self.snap_req[0]:
            _, t_req, by_cmd = self.snap_req
            self.snap_req = None
            data = (msg.get("result") or {}).get("data")
            t = self.now()
            fresh = self.last_frame_t is None or self.last_frame_t <= t_req     # 요청한 뒤로 화면이 바뀌지 않았다
            if data and (fresh or by_cmd):
                self.store.put("frame", t, None, data, "s")
                self.snap_done_t = t
                self.snapped = fresh
            if by_cmd:
                print(f"SNAP {self.frames}", flush=True)
            if self.final_asked:
                if fresh or time.perf_counter() - self.stop_t > STOP_MAX - 0.5:
                    self.finished = True
                else:
                    self.final_asked = False          # 찍는 사이 화면이 또 바뀌었다 — 멎기를 다시 기다린다

    def idle(self) -> None:
        now = self.now()
        quiet = self.last_frame_t is None or now - self.last_frame_t >= (STOP_SETTLE if self.stopping else SETTLE)
        if self.stopping:
            if time.perf_counter() - self.stop_t > STOP_MAX:
                self.finished = True
            elif quiet and not self.final_asked and self.snap_req is None:
                self.final_asked = True
                self.request_snap()
            return
        if quiet and not self.snapped and self.snap_req is None and self.gap != INF:
            self.request_snap()

    def run(self) -> int:
        a = self.a
        self.params = {"format": a.format, "everyNthFrame": max(1, a.every)}
        if a.format == "jpeg":
            self.params["quality"] = a.quality
        self.store.start()
        self.send("Page.startScreencast", self.params)
        threading.Thread(target=self._stdin_loop, daemon=True).start()
        print("READY", flush=True)
        err = None
        try:
            while not self.finished:
                try:
                    while True:
                        self.handle_cmd(self.cmds.get_nowait())
                except queue.Empty:
                    pass
                raw = self.ws.recv(timeout=0.04)
                if raw is not None:
                    self.on_message(raw)
                    if self.stopping:
                        self.idle()
                else:
                    self.idle()
        except (ConnectionError, OSError) as e:      # 브라우저가 먼저 닫혔다 — 받은 데까지 저장하고 끝
            err = e
        if err is None:
            try:
                self.send("Page.stopScreencast")
            except OSError:
                pass
        self.store.put("close")
        self.store.join(timeout=30)
        self.ws.close()
        print(f"DONE {self.store.n} received={self.frames} thinned={self.store.thinned} maxq={self.store.max_q}"
              + (f" (연결 끊김: {err})" if err else ""), flush=True)
        return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="화면 프레임 받는 프로세스")
    ap.add_argument("--port", type=int, required=True, help="브라우저 디버깅 포트(127.0.0.1)")
    ap.add_argument("--target", required=True, help="쪽(page) 대상 id")
    ap.add_argument("--out", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--t0", type=float, required=True, help="녹화 기준 시각(time.perf_counter 값)")
    ap.add_argument("--format", default="png", choices=["png", "jpeg"])
    ap.add_argument("--quality", type=int, default=92)
    ap.add_argument("--every", type=int, default=1)
    a = ap.parse_args()
    try:
        return Recorder(a).run()
    except Exception as e:  # noqa: BLE001
        print(f"ERROR {type(e).__name__}: {e}", flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
