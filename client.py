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
import queue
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
        self._cmd.close()


class Commands:
    """一條開著不關的 WebSocket，用來下指令。

    HTTP 每下一次位置要 13.5 ms 的來回，而那 13.5 ms 是**等回應**的時間。
    WebSocket 送出去就結束，不必等 —— 對焦指令本來也不需要回應，位置是
    絕對值，送丟了下一則就蓋過去。

    這件事的分量：以 60/s 用 HTTP 送，一秒就佔掉 810 ms，把主迴路的影格
    和偵測餓死（實測決策間隔從 0.25 s 惡化到 0.5–2.2 s）。改走 WS 之後
    送一則的成本接近零，兩者不再互搶。
    """

    def __init__(self, base=BASE):
        self.url = base.replace("http://", "ws://") + "/ws"
        self._queue = queue.SimpleQueue()
        self._stop = threading.Event()
        self.sent = 0
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        asyncio.run(self._pump())

    async def _pump(self):
        while not self._stop.is_set():
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.ws_connect(self.url) as ws:
                        # 收進來的狀態廣播直接丟掉 —— 我們只用這條連線送。
                        async def drain():
                            async for _ in ws:
                                if self._stop.is_set():
                                    break
                        task = asyncio.ensure_future(drain())
                        while not self._stop.is_set():
                            try:
                                msg = self._queue.get_nowait()
                            except queue.Empty:
                                await asyncio.sleep(0.002)
                                continue
                            await ws.send_str(json.dumps(msg))
                            self.sent += 1
                        task.cancel()
            except Exception:
                if self._stop.is_set():
                    break
                time.sleep(0.5)

    def set_position(self, position):
        self._queue.put({"cmd": "set_position",
                         "position": int(round(position))})

    def close(self):
        self._stop.set()


#: 給一次性呼叫用的 HTTP 版本。控制迴路請用 Commands。
def set_position(position):
    return request("POST", "/api/focus", {"position": int(round(position))})


class Motion:
    """把位置平滑地推向目標的背景執行緒。

    決策和驅動是兩件事，速率也不同：目標要有新影像才算得出來，所以綁在
    影格率（30/s）上；但位置指令實測可以下到 73.8/s 而且全部生效、零合併，
    瓶頸只是 HTTP 來回。

    分開的實際差別：拉焦 400 單位/秒時，跟著影格下指令是每步 13 個單位，
    約景深的 15% —— 那個階梯在拉焦過程中看得出來。用 60/s 推的話每步 5.4
    個單位、6% 景深。

    分執行緒還有一個理由：每次指令吃掉 13.5 ms，而偵測要 12 ms。擠在同一
    個迴路裡，下指令就會餓死偵測。
    """

    def __init__(self, start, rate_hz=60.0, max_slew=400.0, commands=None):
        self.target = float(start)
        self.current = float(start)
        self.max_slew = float(max_slew)
        self._cmd = commands or Commands()
        self._dt = 1.0 / rate_hz
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        last = time.time()
        while not self._stop.is_set():
            now = time.time()
            dt, last = now - last, now
            delta = self.target - self.current
            if abs(delta) < 0.5:
                time.sleep(self._dt)
                continue
            step = max(-self.max_slew * dt, min(self.max_slew * dt, delta))
            self.current += step
            self._cmd.set_position(self.current)
            slack = self._dt - (time.time() - now)
            if slack > 0:
                time.sleep(slack)

    def go(self, position):
        self.target = float(position)

    def jump(self, position):
        """立刻跳過去，不走斜坡 —— 給掃描那種本來就要大動作的場合。"""
        self.target = self.current = float(position)
        self._cmd.set_position(self.current)

    def close(self):
        self._stop.set()
