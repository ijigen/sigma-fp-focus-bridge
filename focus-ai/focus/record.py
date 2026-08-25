"""紀錄格式。整個開發流程的地基。

一份錄影同時餵飽四個用途（DESIGN 第十三、十四節）：

    掃描資料集    同一張臉、只有焦點不同的幾十張畫面 → 銳利度算子的測試台
    追蹤素材      離線重放的輸入
    迴歸真值      成功的幀 → 那些時刻的正確答案
    失敗證據      失敗的幀 → 事後檢討為什麼

所以格式要一次設計對：格式錯了，前面錄的全部要重錄。

## 三層，而且這個模組只認識第一層

**這個檔案不 import 任何邏輯模組，而且不能開始 import。** 一旦紀錄的內容
取決於演算法，演算法一改，舊素材就不能跟新素材比 —— 而這個專案已經因為
地基變動損失過兩批量測（節流那次、指標那次），不能有第三次。

    raw        相機和硬體給的         log.jsonl     寫完就唯讀，永不再改
    derived    偵測器算出來的         cues-*.jsonl  可以重算、可以並存多版
    decide     某一版邏輯的決策       decide-*.jsonl

`log.jsonl` 只放 raw：影格、時間戳、相機回報的位置、送出去的指令、相機設定。
**沒有任何一項取決於我們的程式怎麼寫。**

偵測器的輸出是**快取，不是真值** —— 影格還在，隨時可以用任何一版偵測器重算。
所以它放在旁邊的附加檔，帶版本標籤，刪掉也不損失任何東西。

這也讓錄的時候更快：不跑偵測器就省下每幀 20 ms，掉的幀更少，raw 更完整。

## 兩條鐵律

**一、絕對時間戳。**

踩過：focus-ai 的 log、獨立輪詢、bridge 的驅動紀錄各自從 0 開始，而鏡頭以
每秒數百單位在動 —— 對齊差一秒就是數百單位的假誤差。因此連續三次診斷錯誤
（以為相機丟指令、以為影格串流干擾、以為鏡頭慢三十倍），並圍繞假結論改了
一堆東西。

這裡所有 `t` 都是 `time.time()`（Unix 紀元秒），保留到 0.1 ms。

**二、觀察和決策分開。**

    frame   相機和偵測器回報了什麼    ← 不變的事實，跨版本相同
    decide  我們的程式算出了什麼      ← 版本專屬

迴歸測試比較的是不同版本的 `decide`，而 `frame` 是它們共同的輸入。混在一起
就沒辦法問「同樣的輸入，新版做了什麼不同的事」。

**不存任何推導量。** 特別是銳利度 —— 那正是我們要換掉的東西，存下來就會變成
「用舊指標算的數字」混進資料裡。要銳利度就從 jpeg 重算。

## 版面

    data/<名字>/
        log.jsonl        第一行是 meta，之後每幀一行 + 事件行
        f/000123.jpg     影格（--no-frames 時不存）

單一 jsonl 而不是 meta.json + log.jsonl：兩個檔會不同步，而第一行讀起來
一樣便宜。JSONL 是純附加的，中途當掉最多壞掉最後一行，丟掉就好。

## 影格會掉，而且掉了看得出來

四個偵測器多執行緒要 20.1 ms，佔 30 fps 預算的六成。錄的時候可能跟不上。

`seq` 是 bridge 給的流水號，**不連續就是掉幀** —— 讀的時候查得出來，不會
把掉幀誤讀成「那段時間什麼都沒發生」。
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import time

#: 格式版本。改了不相容的東西就 +1，讀的時候擋掉舊的。
VERSION = 1


def _rev():
    """記下當時的程式版本 —— 不然事後不知道這批資料是哪一版錄的。"""
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=2,
                             cwd=pathlib.Path(__file__).parent.parent)
        rev = out.stdout.strip() or None
    except Exception:
        return None
    try:
        dirty = subprocess.run(["git", "status", "--porcelain"],
                               capture_output=True, text=True, timeout=2,
                               cwd=pathlib.Path(__file__).parent.parent)
        if dirty.stdout.strip():
            rev = f"{rev}+dirty"
    except Exception:
        pass
    return rev


def _r(v, n=1):
    """四捨五入，但 None 保持 None。"""
    return None if v is None else round(float(v), n)


class Writer:
    """寫一份錄影。

        w = Writer("data/walk", note="關燈，走近走遠")
        w.meta(camera=settings, focus_range=(lo, hi), lens_mm=28)
        ...
        w.frame(meta, jpeg, cues=obs)
        w.cmd(7500, "go")
        w.close()

    每一筆都立刻 flush。錄到一半當掉時，已經寫下去的仍然可用 —— 而當掉的
    那一次往往正是最想看的那一次。
    """

    def __init__(self, path, note=None, frames=True, overwrite=False):
        self.dir = pathlib.Path(path)
        # **錄進已經有東西的資料夾要擋下來。**
        #
        # 踩過（2026-08-06）：往 data/t4 又錄了一次 31 幀，log.jsonl 被整個
        # 蓋掉，f/ 的前 29 張也被蓋掉。原本 1269 幀的 log 沒了 —— 而那正是
        # 「側臉會抖」那份素材，是當時唯一有大量轉頭的錄影。衍生的
        # cues.jsonl 還在，但每一幀的時間和對焦位置回不來了。
        #
        # 素材是**量測結果**，重錄不出同一份。所以預設不覆蓋。
        if not overwrite and (self.dir / "log.jsonl").exists():
            raise FileExistsError(
                f"{self.dir} 已經有一份錄影了。換一個名字，或確定要蓋掉。")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.fdir = self.dir / "f"
        if frames:
            self.fdir.mkdir(exist_ok=True)
        self.keep_frames = frames
        self.log = open(self.dir / "log.jsonl", "w", buffering=1)
        self.n_frames = 0
        self.bytes_frames = 0
        self._last_seq = None
        self.dropped = 0
        self._meta_written = False
        self._note = note
        self._t0 = time.time()

    # ── 寫 ────────────────────────────────────────────────────────────
    def _put(self, rec):
        self.log.write(json.dumps(rec, ensure_ascii=False,
                                  separators=(",", ":")) + "\n")

    def meta(self, **kw):
        """場次資訊。**第一件事**，而且只能一次。"""
        if self._meta_written:
            raise RuntimeError("meta 只能寫一次")
        self._meta_written = True
        self._put({"rec": "meta", "v": VERSION, "t": round(time.time(), 4),
                   "note": self._note, "code": _rev(),
                   "frames": self.keep_frames, **kw})

    def frame(self, meta, jpeg):
        """一張影格。`meta` 是 bridge 給的 dict。

        **只寫 raw。** 偵測器的輸出不進這裡 —— 那是衍生資料，放附加檔
        （見 `Side`）。

        兩個時間都記，因為**分不出哪個才是拍攝時刻**：

            t       bridge 標在這幀上的時間
            t_recv  我們拿到它的時間

        DESIGN 第十九節要把「影像年齡」和「致動延遲」拆開，而拆不拆得開就
        取決於 `t` 到底是什麼。現在不知道，所以兩個都留著，事後再判斷 ——
        少記一個就永遠拆不開了。
        """
        if not self._meta_written:
            raise RuntimeError("要先寫 meta")
        now = time.time()
        seq = meta.get("seq")
        if self._last_seq is not None and seq is not None and seq > self._last_seq + 1:
            self.dropped += seq - self._last_seq - 1
        self._last_seq = seq

        rec = {"rec": "frame", "t": round(float(meta.get("t") or now), 4),
               "t_recv": round(now, 4), "seq": seq,
               "pos": _r(meta.get("pos")),
               "pos_age_ms": meta.get("pos_age_ms")}
        if self.keep_frames and jpeg:
            name = f"f/{self.n_frames:06d}.jpg"
            (self.dir / name).write_bytes(jpeg)
            self.bytes_frames += len(jpeg)
            rec["jpg"] = name
        self.n_frames += 1
        self._put(rec)

    def cmd(self, position, how="go"):
        """送出去的對焦指令。

        **必須自成一筆,不能塞進 frame。** 指令的節奏和影格不同（掃描時
        20/秒、影格 30/秒），而 DESIGN 第十九節的交叉相關要的正是這兩條
        序列各自的時間軸。
        """
        self._put({"rec": "cmd", "t": round(time.time(), 4),
                   "pos": _r(position), "how": how})

    def event(self, what, **kw):
        """對硬體做了什麼：掃描起訖、開始錄影。`what` 是短字串。

        **不要拿它記演算法的內部狀態** —— 那是衍生資料，放 `Side`。判準是
        「換一套演算法之後，這一行還會是同一行嗎」。
        """
        self._put({"rec": "event", "t": round(time.time(), 4),
                   "what": what, **kw})

    def resync(self):
        """接下來的序號跳躍不算掉幀。

        分段掃描每格只取一張、其餘刻意不取，而那不是掉幀 —— 是我們沒要。
        不分開的話計數器會報「掉 169 幀」，讀起來像串流壞了。

        **掉幀計數要能相信，不然它就只是噪音。**
        """
        self._last_seq = None

    def side(self, name, **meta):
        """開一個附加檔，寫衍生資料。見 `Side`。"""
        return Side(self.dir, name, **meta)

    def close(self):
        if not self.log.closed:
            self._put({"rec": "end", "t": round(time.time(), 4),
                       "frames": self.n_frames, "dropped": self.dropped})
            self.log.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    @property
    def summary(self):
        dt = time.time() - self._t0
        mb = self.bytes_frames / 1e6
        return (f"{self.n_frames} 幀 / {dt:.1f} 秒"
                f"（{self.n_frames/max(dt,1e-6):.1f} fps）"
                + (f"，掉 {self.dropped} 幀" if self.dropped else "")
                + (f"，影格 {mb:.0f} MB" if mb else "，未存影格"))


class Side:
    """附加檔：從 raw 算出來的東西。

        s = Side(dir, "cues", by="cues.py", detectors=["face", "body"])
        s.put(0, face={"size": 274, ...}, body=None)
        s.close()

    存在的理由是**讓 raw 永遠不必被改**。偵測器換版、演算法換版，都只是多
    一個附加檔；`log.jsonl` 一個位元組都不動，所以昨天錄的素材今天照樣能跟
    新版比。

    對齊用**影格序號**（在 log.jsonl 裡是第幾筆 frame），不是時間戳。序號
    穩定是因為 log.jsonl 永遠不重寫；時間戳比對則會被浮點和四捨五入咬到。

    刪掉附加檔不損失任何東西 —— 影格還在，隨時可以重算。
    """

    def __init__(self, directory, name, **meta):
        self.path = pathlib.Path(directory) / f"{name}.jsonl"
        self.f = open(self.path, "w", buffering=1)
        self.n = 0
        self._w({"rec": "side", "v": VERSION, "name": name,
                 "t": round(time.time(), 4), "code": _rev(), **meta})

    def _w(self, rec):
        self.f.write(json.dumps(rec, ensure_ascii=False,
                                separators=(",", ":")) + "\n")

    def put(self, i, **fields):
        """第 `i` 張影格的衍生資料。`i` 是 Reader.frames 的索引。"""
        self.n += 1
        self._w({"i": int(i), **fields})

    def close(self):
        if not self.f.closed:
            self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class Reader:
    """讀一份錄影。

        r = Reader("data/walk")
        r.meta["focus_range"]
        for f in r.frames:
            jpeg = r.jpeg(f)        # 要用才載入

    影格是**惰性載入**的：一份十分鐘的錄影是好幾 GB，而多數實驗（預測座標
    系、延遲、因果判別）根本用不到像素，只用得到 cues 和 pos。
    """

    def __init__(self, path):
        self.dir = pathlib.Path(path)
        self.meta = None
        self.frames: list[dict] = []
        self.cmds: list[dict] = []
        self.events: list[dict] = []
        self.end = None
        self._sides: dict[str, tuple[dict, list]] = {}
        with open(self.dir / "log.jsonl") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    break            # 錄到一半當掉，最後一行不完整
                k = rec.get("rec")
                if k == "meta":
                    self.meta = rec
                elif k == "frame":
                    self.frames.append(rec)
                elif k == "cmd":
                    self.cmds.append(rec)
                elif k == "event":
                    self.events.append(rec)
                elif k == "end":
                    self.end = rec
        if self.meta is None:
            raise ValueError(f"{path} 沒有 meta —— 不是紀錄檔或錄壞了")
        if self.meta.get("v") != VERSION:
            raise ValueError(f"格式版本 {self.meta.get('v')}，這支程式是 {VERSION}")

    def jpeg(self, frame):
        name = frame.get("jpg")
        return (self.dir / name).read_bytes() if name else None

    # ── 附加檔 ────────────────────────────────────────────────────────
    @property
    def sides(self):
        """有哪些附加檔。"""
        return sorted(p.stem for p in self.dir.glob("*.jsonl")
                      if p.name != "log.jsonl")

    def side(self, name):
        """讀一個附加檔，回傳 (它的 meta, 一個對齊 frames 的 list)。

        沒算到的影格是 None —— **和「算了但沒偵測到」是兩件事**，後者是
        一個有 key 而值為 null 的 dict。
        """
        if name in self._sides:
            return self._sides[name]
        path = self.dir / f"{name}.jsonl"
        if not path.exists():
            raise FileNotFoundError(
                f"{path} 不存在。有的是：{self.sides or '（沒有）'}")
        meta, rows = None, [None] * len(self.frames)
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    break
                if rec.get("rec") == "side":
                    meta = rec
                    continue
                i = rec.get("i")
                if i is not None and 0 <= i < len(rows):
                    rows[i] = {k: v for k, v in rec.items() if k != "i"}
        self._sides[name] = (meta, rows)
        return self._sides[name]

    @property
    def gaps(self):
        """哪裡掉了幀。回傳 [(前一個 seq, 後一個 seq, 掉了幾張)]。

        掉幀和「那段時間什麼都沒發生」是兩件事，而混淆這兩者會讓任何
        時序分析出錯。
        """
        out, last = [], None
        for f in self.frames:
            s = f.get("seq")
            if s is None:
                continue
            if last is not None and s > last + 1:
                out.append((last, s, s - last - 1))
            last = s
        return out

    def describe(self):
        m = self.meta
        span = (self.frames[-1]["t"] - self.frames[0]["t"]) if self.frames else 0
        lost = sum(g[2] for g in self.gaps)
        return "\n".join([
            f"{self.dir}",
            f"  {m.get('note') or '（無備註）'}",
            f"  程式 {m.get('code')}   格式 v{m.get('v')}",
            f"  {len(self.frames)} 幀 / {span:.1f} 秒"
            f"（{len(self.frames)/max(span,1e-6):.1f} fps）"
            + (f"，掉 {lost} 幀（{len(self.gaps)} 段）" if lost else ""),
            f"  影格 {'有' if any(f.get('jpg') for f in self.frames) else '無'}"
            f"   指令 {len(self.cmds)}   事件 {len(self.events)}",
            f"  附加檔 {'、'.join(self.sides) if self.sides else '（無）'}",
            f"  行程 {m.get('focus_range')}   鏡頭 {m.get('lens_mm')}mm"
            f"   ISO {(m.get('camera') or {}).get('iso')}",
        ])
