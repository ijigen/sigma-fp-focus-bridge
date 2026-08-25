"""該對誰。**沒有技術答案，只有意圖答案。**

畫面裡有兩個人的時候，「哪一個才是主體」不是偵測器能回答的問題 —— 最大的？
最近的？中間的？正在講話的？每一個都是對的，取決於你要拍什麼。

所以這裡不做選擇，只把選擇**變成可以事前指定的參數**。這也是整個專案的最終
目標（使用者的話：「只需要對專案描述想要的對焦方案，就可以動態搭建出合適的
參數」）的一小塊 —— 策略必須是有名字、可設定的東西，不是寫死的偏好。

## 換人是有意的拉焦，不是抽風

對話戲裡「對正在講話的那個」表示每次換人講話焦點就換一個人。那是跟焦員在做
的事，完全合理 —— 使用者的定義是**抽風 = 來回**，不是「移動」。

換人曾經有一個硬前提：新主體的尺度 `k` 從哪來？`k` 只能從掃描解出來，而錄影
中禁止掃描。**那個前提已經被 `model.default_scale()` 解掉了** —— 每個人一出現
就有一個誤差約一個景深的預設尺度，不會掉到「完全沒有幾何」。

## 狀態

| 策略 | 狀態 |
|---|---|
| 最近的 | 單元測試通過。**沒有真實雙人素材驗證過** |
| 畫面中間的 | 同上 |
| 先出現的 | 同上 |
| 表情有變化的 | **只有結構，沒有實作** —— 需要 `VNDetectFaceExpressionsRequest`（實測 10.1 ms）加上時序微分，而且需要對話素材才驗得了 |

現有的五份錄影**沒有任何一幀偵測到兩張臉**，所以這個模組今天無法在真實素材上
驗證。標在這裡是因為這個專案的規矩是「沒有實測效益的東西不要加」—— 它被加了，
所以要說清楚它還沒有實測效益。
"""
from __future__ import annotations

#: 認為是「同一個人」的框中心距離（像素）。用來跨幀延續候選。
#:
#: 延續而不是辨識：實測身分用的特徵向量只要 9.7 ms，但**辨別力未證實**
#: （`VNGenerateImageFeaturePrintRequest` 是通用影像描述子，不是人臉辨識
#: 嵌入，很可能同一個人轉頭的差距比兩個不同的人還大）。而延續便宜又夠用 ——
#: 只有「出畫面又回來」才需要辨識。
SAME_PX = 120.0
#: 候選消失多久就忘掉。
FORGET_S = 2.0


class Candidate:
    """畫面裡的一個人。跨幀延續，所以「先出現的」問得出來。"""

    __slots__ = ("box", "size", "first_t", "last_t", "n")

    def __init__(self, box, t):
        self.box = box
        self.size = float(box["w"])
        self.first_t = self.last_t = t
        self.n = 1

    def update(self, box, t):
        self.box, self.size, self.last_t = box, float(box["w"]), t
        self.n += 1

    def near(self, box):
        return (abs(self.box["cx"] - box["cx"]) ** 2
                + abs(self.box["cy"] - box["cy"]) ** 2) ** 0.5 <= SAME_PX


class Roster:
    """跨幀維持「畫面裡有誰」。

        r = Roster()
        r.update(t, faces)          # faces: 附加檔的 `faces` 清單
        who = r.pick("nearest")
    """

    def __init__(self, frame_w=1620.0):
        self.frame_w = float(frame_w)
        self.people: list[Candidate] = []

    def update(self, t, faces):
        faces = faces or []
        for b in faces:
            hit = next((p for p in self.people if p.near(b)), None)
            if hit is None:
                self.people.append(Candidate(b, t))
            else:
                hit.update(b, t)
        self.people = [p for p in self.people if t - p.last_t <= FORGET_S]

    # ── 策略 ──────────────────────────────────────────────────────────
    def pick(self, how="nearest"):
        """回傳選中的 Candidate，或 None。"""
        if not self.people:
            return None
        if how == "nearest":
            # 最近 = 視角上最大。**前提是候選是同一類東西**（都是臉），
            # 不然大小換算不出距離 —— 那是幾何整條鏈的前提，不是這裡的。
            return max(self.people, key=lambda p: p.size)
        if how == "centre":
            mid = self.frame_w / 2
            return min(self.people, key=lambda p: abs(p.box["cx"] - mid))
        if how == "first":
            return min(self.people, key=lambda p: p.first_t)
        if how == "expression":
            # **還沒實作。** 需要 VNDetectFaceExpressionsRequest（10.1 ms）
            # 逐候選跑，取表情的時序微分 —— 而驗證需要對話素材。
            raise NotImplementedError("表情策略還沒實作，見模組說明")
        raise ValueError(f"不認得的策略：{how}")


#: 可選的策略。給設定介面列出來用。
STRATEGIES = {
    "nearest": "最近的（視角上最大的）",
    "centre": "畫面中間的",
    "first": "先出現的",
    "expression": "表情有變化的（未實作）",
}
