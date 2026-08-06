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


class Commands:
    """一條開著不關的 WebSocket，用來下指令。

    HTTP 每下一次位置要 13.5 ms 的來回，而那 13.5 ms 是**等回應**的時間。
    WebSocket 送出去就結束，不必等 —— 對焦指令本來也不需要回應，位置是
    絕對值，送丟了下一則就蓋過去。

    這件事的分量：以 60/s 用 HTTP 送，一秒就佔掉 810 ms，把主迴路的影格
    和偵測餓死（實測決策間隔從 0.25 s 惡化到 0.5–2.2 s）。改走 WS 之後
    送一則的成本接近零，兩者不再互搶。

    這條連線同時也是**回授**來源：bridge 以 9.7 Hz 廣播 focus_position 和
    focus_state，而那正是知道鏡頭到了沒、閒了沒的唯一途徑。先前這些訊息
    收進來就丟掉，等於白花的頻寬 —— 而少了它，控制器只能相信自己送出去的
    值，那個信任是錯的（見 Motion）。
    """

    def __init__(self, base=BASE):
        self.url = base.replace("http://", "ws://") + "/ws"
        self._queue = queue.SimpleQueue()
        self._stop = threading.Event()
        self.sent = 0
        #: 相機回報的真實位置與狀態，以及這筆是什麼時候收到的。
        #: state 0 = 閒置，1 = 移動中。
        self.focus_position = None
        self.focus_state = None
        self.state_at = 0.0
        threading.Thread(target=self._run, daemon=True).start()

    def snapshot(self):
        """(位置, 狀態, 這筆有多舊)。還沒收到任何廣播時位置是 None。"""
        return self.focus_position, self.focus_state, time.time() - self.state_at

    def _run(self):
        asyncio.run(self._pump())

    async def _pump(self):
        while not self._stop.is_set():
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.ws_connect(self.url) as ws:
                        async def drain():
                            async for msg in ws:
                                if self._stop.is_set():
                                    break
                                try:
                                    d = json.loads(msg.data)
                                except Exception:
                                    continue
                                if d.get("focus_position") is None:
                                    continue
                                self.focus_position = d["focus_position"]
                                self.focus_state = d.get("focus_state")
                                self.state_at = time.time()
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
    """把目標交給相機的背景執行緒。閒著才送，送出去就確認到位。

    **相機在鏡頭移動中會靜靜丟掉對焦指令。** 實測：下一個 4000 單位的移動，
    之後 0/20/40/60/80/120/200 ms 送的第二個指令全部消失，300 ms 送的才生效
    —— 而那顆鏡頭走 4000 單位剛好要 250 ms 左右。分段的斜坡也一一對得上：
    切 3 段時第 2、3 段完全沒生效，最後停在第 1 段的目標。

    這件事推翻了舊版的兩個前提：

    **一、軟體斜坡是負的。** 每個被接受的指令都要付一次起動延遲（實測不論
    遠近都是 ~60 ms，加上到位後的保持，整段耳聾期約 115 ms）。把一段行程
    在軟體上切成 N 步，就是把那個延遲乘上 N。行程本身很便宜 —— 22000 單位/秒
    —— 貴的是每次重新起動。所以現在直接把目標送過去，平順交給馬達自己的
    加減速，那本來就是它在做的事。

    **二、不能用自己推出來的位置判定到位。** 舊版推著內部的 current 逼近
    target，等 current 追上就不再送 —— 而最後那一筆（唯一重要的那筆）往往
    正好在鏡頭還在動時送出、被丟掉，之後沒有人補送。實測走 1000 單位，三次
    都停在離目標 329 單位的地方不動；f/1.4 的景深只有 ±100。**那是一個常駐
    的對焦誤差，而且畫面上看起來完全正常。**

    **到位保證住在 bridge**（focus_driver_loop）：那裡有相機的即時狀態，
    而且滑桿、web UI、這支程式面對的是同一台相機的同一個脾氣 —— 各自實作
    一遍只會各自漏掉一次。這裡要做的只剩「別送得比相機收得下的還快」。

    先前這裡也做過一層閒置閘門，實測比直接下令多 20–30 ms（等下一則廣播），
    而 bridge 接手之後那層就只剩延遲。
    """

    #: 兩次送出至少隔這麼久。相機接受指令的節奏實測是 8–15 次/秒（小移動
    #: 聾 112–120 ms），送得更快只是讓 bridge 多做幾次狀態讀取，而那要跟
    #: live view 搶同一條 USB。送出的永遠是當下最新的目標，不會積壓。
    MIN_INTERVAL = 0.06

    def __init__(self, start, rate_hz=None, max_slew=None, commands=None):
        # rate_hz / max_slew 已經沒有作用，留著是為了不改動呼叫端。
        # 斜坡由馬達自己做，節奏由 MIN_INTERVAL 和 bridge 決定。
        self.target = float(start)
        self._cmd = commands or Commands()
        self._sent_at = 0.0
        self._sent = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    @property
    def commanded(self):
        """**我要求了什麼**（不是鏡頭現在在哪）。

        **試過拿它取代 current 當控制的基準，結果更糟**：景深內 29% → 8%。
        原因是 delta = want − base 在目標沒變時變成 0，於是不再送出任何
        指令 —— 迴路開路了。而實測 |要求的 − 實際到達的| 中位 158、
        90% 1124，鏡頭並沒有可靠地到位，所以開路就是放著誤差不管。

        回授就算過時（跟獨立輪詢差到中位 243、最大 3580），它仍然在閉迴路
        裡持續施加誤差項。**過時的回授勝過沒有回授。**

        留著這個屬性是為了記住這件事，以及給診斷用。
        """
        return float(self.target)

    @property
    def current(self):
        """鏡頭現在真的在哪 —— **會過時**，只在掃描前定位時用，別拿來控制。"""
        pos, _, age = self._cmd.snapshot()
        if pos is None or age > 1.0:
            return float(self._sent if self._sent is not None else self.target)
        return float(pos)

    def _run(self):
        while not self._stop.is_set():
            time.sleep(0.005)
            if self._sent is not None and abs(self.target - self._sent) < 0.5:
                continue
            if time.time() - self._sent_at < self.MIN_INTERVAL:
                continue
            self._sent, self._sent_at = self.target, time.time()
            self._cmd.set_position(self.target)

    def go(self, position):
        self.target = float(position)

    def drive(self, position):
        """掃描專用：立刻送出，不管死區也不管間隔。

        跟 go 的差別是**沒有節流**。掃描要的是連續的位置流，讓馬達一直在
        動 —— 停下來每個點都要付一次管線延遲（實測 ~170 ms），掃十個點就
        是兩秒。一直移動的話那個延遲只是固定的落後，可以扣掉。

        相機在移動中會丟掉大部分指令，那沒關係：掃描不在乎哪一筆生效，
        只在乎鏡頭持續在走，而位置是從**指令歷史**回推的（見 refine）。
        """
        self.target = float(position)
        self._sent, self._sent_at = self.target, time.time()
        self._cmd.set_position(self.target)

    def jump(self, position):
        """立刻跳過去 —— 給掃描那種本來就要大動作的場合。

        和 go 的差別只剩下不等回授：掃描時我們要它馬上動。
        """
        self.target = float(position)
        self._sent, self._sent_at = self.target, time.time()
        self._cmd.set_position(self.target)

    def close(self):
        self._stop.set()
        self._cmd.close()
