"""影格從哪來、指令送到哪去 —— 迴圈不需要知道。

## 為什麼這條縫最重要

舊的 `replay.py` import 了 `follow.py`，**工具跟被測的東西綁死**，所以刪掉舊
程式就等於刪掉工具。而更隱蔽的版本是：重放自己抄了一份控制邏輯，於是重放
說「好」而正式版做的是別的事。

所以：

    frames   LiveFrames(相機)      │  RecordedFrames(錄影檔)
    driver   LensDriver(真馬達)     │  SimDriver(相機閘門模型)

同一份 `loop.py`，兩種接法。**重放跑的是真正的迴圈，不是複製品。**

## 沒有 Clock

時間從影格來，不是從時鐘來。實時跑的時候影格帶著相機的時間戳；重放的時候
影格帶著錄下來的時間戳。迴圈兩邊都只讀 `frame.t`。

多一個 Clock 抽象只會多一個要對齊的東西 —— 而**時間基準對不齊**正是這個
專案連續三次診斷錯誤的原因。
"""
from __future__ import annotations

import time
from dataclasses import dataclass


@dataclass
class Frame:
    """一張影格。欄位就是 raw 紀錄的欄位（見 record.py）。"""

    t: float                    #: 相機標的時間（絕對，Unix 紀元秒）
    seq: int | None
    pos: float | None           #: 相機回報的對焦位置。**會過時**
    pos_age_ms: float | None    #: 那個回報多舊 —— `pos` 可不可信的旗標
    jpeg: bytes | None = None
    i: int = -1                 #: 在錄影裡的索引；實時是 -1


# ── 影格 ────────────────────────────────────────────────────────────────
class LiveFrames:
    """相機。**沒有新影格時 yield None** —— 迴圈自己決定要不要做別的事。"""

    def __init__(self, stream):
        self.stream = stream

    def __iter__(self):
        while True:
            got = self.stream.take()
            if got is None:
                time.sleep(0.002)
                yield None
                continue
            meta, jpeg = got
            yield Frame(t=float(meta.get("t") or time.time()),
                        seq=meta.get("seq"), pos=meta.get("pos"),
                        pos_age_ms=meta.get("pos_age_ms"), jpeg=jpeg)

    def close(self):
        self.stream.close()


class RecordedFrames:
    """錄影檔。有限，而且**永遠不 yield None** —— 重放沒有「等下一張」。

    影格是惰性載入的：一份十分鐘的錄影好幾 GB，而多數實驗用不到像素。
    `want_jpeg=False` 就完全不碰磁碟。
    """

    def __init__(self, reader, want_jpeg=False):
        self.r = reader
        self.want_jpeg = want_jpeg

    def __iter__(self):
        for i, f in enumerate(self.r.frames):
            yield Frame(t=f["t"], seq=f.get("seq"), pos=f.get("pos"),
                        pos_age_ms=f.get("pos_age_ms"), i=i,
                        jpeg=self.r.jpeg(f) if self.want_jpeg else None)

    def close(self):
        pass


# ── 驅動 ────────────────────────────────────────────────────────────────
class LensDriver:
    """真的馬達。薄薄一層包住 client.Motion。

    **到位保證住在 bridge**（`focus_driver_loop`）：相機在鏡頭移動中會靜靜
    丟掉指令，而 bridge 有相機的即時狀態，會在閒置時補送。這裡不重做一遍。
    """

    def __init__(self, motion):
        self.m = motion

    def go(self, t, position):
        self.m.go(position)

    def drive(self, t, position):
        """掃描用：不節流，讓馬達持續在走。"""
        self.m.drive(position)

    def position_at(self, t):
        return self.m.current

    def close(self):
        self.m.close()


#: 相機在鏡頭行進中是聾的，與距離無關的那一段。實測 ~60 ms。
#:
#: 實測：下一個 4000 單位的移動（忙碌 250 ms），之後 0/20/40/60/80/120/200 ms
#: 送的第二個指令全部消失，300 ms 送的才生效。四組不同段數的斜坡也逐一對得上。
#:
#: 兩個版本拿去重現十組實測：60 ms 版對八組，115 ms 版對七組。對不上的兩組是
#: 相位敏感的邊緣情況。**不要拿這個模型去調那種等級的東西** —— 真的控制器閉環
#: 在相機回報的位置上，不靠它。
DEAD_S = 0.060
#: 行進速度。實測忙碌時間 800→146 ms、1600→200、3200→250，斜率約 22000。
SPEED = 22000.0


class SimDriver:
    """模擬的相機。閘門模型，不是延遲模型。

    閘門開著才收指令；收下就整段照馬達自己的速度走完，**期間送什麼都沒用**。
    這是實測的行為，不是簡化。
    """

    def __init__(self, start):
        self.pos = float(start)
        self.frm = self.to = float(start)
        self.started = self.free_at = -1e18
        self.commands = []          # (時間, 位置)，給診斷用

    def go(self, t, position):
        self.commands.append((t, float(position)))
        if t < self.free_at:
            return False            # 聾的，這一筆消失
        self.pos = self.to          # 上一段已經走完
        self.frm, self.to = self.pos, float(position)
        self.started = t
        self.free_at = t + DEAD_S + abs(self.to - self.frm) / SPEED
        return True

    drive = go

    def position_at(self, t):
        if t >= self.free_at:
            self.pos = self.to
        elif self.free_at > self.started:
            # 移動中：線性內插。最後一小段是到位後的保持，所以乘 1.15 再夾住。
            k = min(1.0, (t - self.started) /
                    max(self.free_at - self.started, 1e-9) * 1.15)
            self.pos = self.frm + (self.to - self.frm) * k
        return self.pos

    def close(self):
        pass
