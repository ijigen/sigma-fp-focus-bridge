"""從散景本身把幾何的偏差修掉，不用擺動。

背景（量到的數字在 FINDINGS.md）：

    幾何（臉寬）   有號、無歧義      精度 155 單位
    模糊（散景）   無號              精度  10 單位
    景深（f/1.4）                    ±100 單位

模糊準得多，但它只給大小不給正負 —— 單張畫面看不出是前焦還是後焦，軸向色差、
球面像差、像散三條光學路在這台機器上都測過，全是零。

繞開的方式是換座標。記錄的不是「位置 → 模糊」，而是

    誤差 = 目前位置 − 幾何算出的目標      對上      模糊指標

主體在動，所以峰值在動；但**誤差**的峰值是靜止的 —— 它就是幾何的系統性偏差
（臉寬假設值與這個人實際臉寬的差，加上鏡頭尺度的殘差）。於是可以拿一段時間的
資料擬一條拋物線，頂點就是要補的量。

橫向的散布不用製造：跟焦本來就有滯後，主體一動誤差就掃過一段範圍。刻意擺動
只有在主體完全靜止、什麼調變都沒有的時候才需要 —— 那時候 follow.py 的隱形
檢查仍然在。

而且這是拋物線擬合，不是爬山。爬山會在峰值附近來回試探，那正是抽風。
"""
import collections
import io

import numpy as np
from PIL import Image, ImageFilter

#: 保留多久的樣本。太長的話「幾何偏差是常數」這個前提會被人換位置、
#: 換姿勢破壞；太短則湊不出足夠的散布。
WINDOW_S = 6.0
#: 至少要幾個樣本、誤差至少要橫跨多少單位，才值得擬合。
#: 散布不夠的話拋物線的曲率純粹是雜訊 —— 這是這個專案已經踩過的坑
#: （track.py 的頂點一度外插出去 356 個單位）。
MIN_SAMPLES, MIN_SPREAD = 25, 90.0

#: 只有這個範圍內的樣本能進擬合。
#:
#: 模糊指標在 ±450 單位之外就攤平了（見 FINDINGS 的表），拿飽和的尾巴去擬
#: 拋物線，頂點沒有意義。實測第一版沒有這個限制：啟動時的追焦滯後讓誤差
#: 散布到 2500 單位，擬出來的偏差在 −118 和 −2 之間來回甩。
FIT_HALF = 300.0

#: 每次最多把偏差推多少，以及最多多久推一次。
#:
#: 偏差是個緩慢變化的常數（臉寬假設與這個人的差），不是每幀要追的東西。
#: 第一版每幀推 40 單位 = 每秒 1200 單位的權限，遠超過它該有的。
MAX_STEP, UPDATE_EVERY_S = 8.0, 0.5


def blurness(jpeg, box=None, crop=0.6, axis=None):
    """畫面有多銳利，除掉場景對比的影響。

    做法是把畫面再模糊一次，看梯度掉多少：銳利的掉很多，已經糊掉的掉不了
    多少。絕對銳利度做不到這件事 —— 它隨場景對比而變，換個背景就換一組數字。

    量臉框而不是畫面中央：場景常有好幾個焦平面，量錯地方會對到別的東西上。

    axis：只取單一方向的梯度，用來把**動態模糊**排除掉。

    動態模糊和失焦模糊對這個指標來說是同一件事，而前者大得多：28mm、1/60 秒
    快門下，一個人以 0.5 m/s 橫向移動就塗抹 10.5 像素，是容許彌散圓（1.35
    像素）的八倍。實測在已經合焦的幀裡（誤差 <60 單位），指標隨塗抹量從
    0.285 掉到 0.154 —— 跌 46%，而對焦完全沒變，等於冒充了約 150 單位的
    失焦，是景深的 1.7 倍。

    分得開是因為動態模糊只沿著移動方向塗抹，失焦則各向同性。axis=0 取的是
    列與列之間的差（垂直方向的變化），不受**水平**塗抹影響；axis=1 反之。
    單軸不損失失焦靈敏度：掃描資料上，峰值與失焦 300 單位外的對比，兩軸
    3.27 倍、水平 3.24、垂直 3.25。
    """
    im = Image.open(io.BytesIO(jpeg))
    im.draft("L", (im.width // 2, im.height // 2))
    im = im.convert("L")
    if box is not None:
        scale = im.width / 1620.0
        x, y = box["x"] * scale, box["y"] * scale
        w, h = box["w"] * scale, box["h"] * scale
        left, top = int(max(0, x)), int(max(0, y))
        right, bottom = int(min(im.width, x + w)), int(min(im.height, y + h))
        if right - left < 24 or bottom - top < 24:
            return None
        im = im.crop((left, top, right, bottom))
    else:
        w, h = im.size
        cw, ch = int(w * crop), int(h * crop)
        im = im.crop(((w - cw) // 2, (h - ch) // 2, (w + cw) // 2, (h + ch) // 2))

    a = np.asarray(im, np.float32)
    if a.mean() < 8:
        return None
    b = np.asarray(im.filter(ImageFilter.GaussianBlur(1.0)), np.float32)

    def grad(x):
        if axis is None:
            return (np.abs(np.diff(x, axis=1)).mean()
                    + np.abs(np.diff(x, axis=0)).mean())
        return float(np.abs(np.diff(x, axis=axis)).mean())

    ga = grad(a)
    if ga < 1e-6:
        return None
    return float((ga - grad(b)) / ga)


class BiasTracker:
    """看著「誤差 vs 模糊」，把幾何的系統性偏差擬出來。

    用法：每一幀丟進 add(誤差, 模糊)，然後問 bias()。
    """

    def __init__(self, window_s=WINDOW_S):
        self.window_s = window_s
        self.samples = collections.deque()      # (時間, 誤差, 模糊)
        self._bias = 0.0
        self._last_update = 0.0
        self.last_fit = None                    # 給顯示用

    def add(self, t, error, blur):
        if blur is None:
            return
        self.samples.append((t, float(error), float(blur)))
        while self.samples and t - self.samples[0][0] > self.window_s:
            self.samples.popleft()

    def bias(self):
        return self._bias

    def update(self, now):
        """能擬就把偏差往頂點推一步，回傳這次的擬合結果或 None。"""
        if now - self._last_update < UPDATE_EVERY_S:
            return None
        # 只留在拋物線還成立的那一段。超出去的是飽和的尾巴。
        usable = [s for s in self.samples if abs(s[1] - self._bias) <= FIT_HALF]
        if len(usable) < MIN_SAMPLES:
            return None
        e = np.array([s[1] for s in usable], float)
        m = np.array([s[2] for s in usable], float)
        lo, hi = e.min(), e.max()
        if hi - lo < MIN_SPREAD:
            return None                          # 散布不夠，曲率會是雜訊
        self._last_update = now

        c = np.polyfit(e, m, 2)
        if c[0] >= 0:
            return None                          # 開口向上，不是峰值
        vertex = -c[1] / (2 * c[0])
        if not (lo <= vertex <= hi):
            return None                          # 外插出去的頂點不採信

        # 誤差在頂點時最銳利 —— 表示「目前位置 − 幾何目標 = vertex」才是對的，
        # 所以幾何目標要加上 vertex。
        step = float(np.clip(vertex - self._bias, -MAX_STEP, MAX_STEP))
        self._bias += step
        self.last_fit = {"vertex": float(vertex), "spread": float(hi - lo),
                         "n": len(e), "bias": self._bias}
        return self.last_fit
