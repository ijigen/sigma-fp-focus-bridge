"""預判主體往哪走、走多快，把系統的滯後補回去。

為什麼需要（量到的）：主體以 −584 單位/秒移動時，跟焦誤差穩定在 −247 單位，
相除得 0.42 秒的等效延遲。誤差不是估計不準，是**滯後**乘上速度 —— 而 f/1.4
的景深只有 ±100 單位，所以人一走動就掉出景深。

滯後的組成，全部量過：

    臉寬的指數平滑 α=0.75，決策 10/秒   ≈ 300 ms   ← 最大的一項
    live view 管線                        195 ms
    決策間隔本身                        ≈  50 ms
    馬達速度上限 400 單位/秒              超過就飽和

最後那項是自己設的，不是硬體：實測馬達跑得到 19000–21500 單位/秒，我們限在
400。它存在的理由是讓對焦看起來像人拉的，不是為了保護馬達。

平滑那一項最值得注意，因為它是**為了消雜訊而加的東西反過來變成主要的誤差來源**。
線性擬合同時解決兩件事：擬合本身就在平滑，而擬合出來的直線可以往前求值，
滯後就消掉了。指數平滑只能二選一。
"""
import collections

import numpy as np

#: 用多長的窗擬速度。太短會把偵測雜訊當成速度，太長跟不上加速。
#: 離線重放：0.15–0.35 一樣好，0.45 以上開始變差。
WINDOW_S = 0.25
#: 至少幾個樣本才敢外推。
MIN_SAMPLES = 5
#: 往前推多久：管線 135 ms + 決策間隔的一半（17 ms）+ 馬達走到位的時間。
#:
#: 原本是 0.38 秒，那是把「誤差 ÷ 速度」量到的 0.42 秒整個當成需要補的量。
#: 那個 0.42 秒裡有一大半是**馬達速度上限飽和**造成的 —— 上限提高之後就
#: 不存在了，繼續補等於外推將近三倍。人一停下來，超額的部分就是過衝，而
#: 實測慢速時的誤差反而比中速大（RMS 460 對 235），這是最可能的原因。
LEAD_S = 0.12
#: 外推最多補多少單位。主體突然停下來的時候，這是會過衝的量，
#: 所以綁在景深的量級上而不是任意大。
MAX_LEAD_UNITS = 200.0
#: 擬合殘差超過這個就不外推 —— 那表示主體不是在等速移動，
#: 外推等於拿雜訊當速度。
MAX_RESIDUAL = 90.0


class Predictor:
    """看著目標位置的歷史，估速度並往前外推。"""

    def __init__(self, window_s=WINDOW_S, lead_s=LEAD_S):
        self.window_s = window_s
        self.lead_s = lead_s
        self.samples = collections.deque()      # (時間, 目標位置)
        self.velocity = 0.0                     # 單位/秒，給顯示用
        self.lead = 0.0                         # 這次補了多少單位

    def add(self, t, target):
        self.samples.append((float(t), float(target)))
        while self.samples and t - self.samples[0][0] > self.window_s:
            self.samples.popleft()

    def predict(self, t, target):
        """回傳補上滯後之後的目標。資料不足或不是等速就原樣回傳。"""
        self.add(t, target)
        if len(self.samples) < MIN_SAMPLES:
            self.velocity = self.lead = 0.0
            return target

        ts = np.array([s[0] for s in self.samples]) - t
        ys = np.array([s[1] for s in self.samples])
        if ts.max() - ts.min() < 1e-3:
            return target

        slope, intercept = np.polyfit(ts, ys, 1)
        resid = float(np.sqrt(np.mean((ys - (slope * ts + intercept)) ** 2)))
        if resid > MAX_RESIDUAL:
            # 不是等速。用擬合出來的當下值（那仍然是平滑過的），但不外推。
            self.velocity, self.lead = 0.0, 0.0
            return float(intercept)

        self.velocity = float(slope)
        self.lead = float(np.clip(slope * self.lead_s,
                                  -MAX_LEAD_UNITS, MAX_LEAD_UNITS))
        return float(intercept + self.lead)
