"""跟 bridge 講話：影格串流與位置指令。

兩件事都刻意留在行程內，不外包給 curl：

  * 每次 spawn 一個 curl 送位置指令要 26.6 ms，行程內 urllib 只要 6.2 ms。
    一個決策週期 450 ms 時那是 4.5%，但管線化之後指令會下得更密。
  * 影格走 /ws/liveview，每張自帶抓取當下的對焦位置與它維持了多久。
    沒有這個標籤就只能等一個保守的固定時間（相機管線延遲 193 ms），
    而那段等待佔掉迴路將近一半。

影格全程在記憶體裡 —— 早期的量測腳本每張都寫檔，光是那個就把 24 fps
壓到 12 fps。
"""
import asyncio
import json
import threading
import time
import urllib.request

import aiohttp

BASE = "http://localhost:1025"


def request(method, path, body=None, timeout=20):
    """行程內的 HTTP，不 spawn 子行程。"""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        return json.loads(raw) if raw else {}
    except Exception:
        return {}


class FrameStream:
    """背景執行緒收 /ws/liveview，永遠保留最新一張影格與它的中繼資料。

    對外是同步介面 —— 控制迴路本身不需要是 async，把 async 侷限在這裡
    比讓它感染整個迴路乾淨。
    """

    def __init__(self, base=BASE):
        self.url = base.replace("http://", "ws://") + "/ws/liveview"
        self.latest = None          # (meta, jpeg)
        self.dropped = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        asyncio.run(self._pump())

    async def _pump(self):
        while not self._stop.is_set():
            try:
                timeout = aiohttp.ClientTimeout(total=None, sock_read=10)
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.ws_connect(self.url, max_msg_size=0) as ws:
                        async for msg in ws:
                            if self._stop.is_set():
                                break
                            if msg.type is not aiohttp.WSMsgType.BINARY:
                                continue
                            raw = msg.data
                            n = int.from_bytes(raw[:4], "big")
                            meta = json.loads(raw[4:4 + n])
                            if self.latest is not None:
                                self.dropped += 1     # 上一張還沒被讀走
                            self.latest = (meta, raw[4 + n:])
            except Exception:
                if self._stop.is_set():
                    break
                time.sleep(0.5)

    def take(self):
        """取走最新影格。取走後 latest 清空，所以不會重複算同一張。"""
        got, self.latest = self.latest, None
        return got

    def close(self):
        self._stop.set()


def set_position(position):
    return request("POST", "/api/focus", {"position": int(round(position))})
