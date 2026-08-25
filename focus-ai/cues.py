"""線索：這一幀量到了什麼。

一個線索回答的是「畫面上有個東西，它現在這麼大、在這裡」。**它不回答
「那是誰」，也不回答「該對到哪」** —— 那兩件事分別是 target.py 和
planner 的工作。這個分界是整個重構的起點：現在的程式裡臉寬同時在做
三份工作（認人、量距離、決定對焦點），所以臉一不見，三份工作一起斷。

線索分兩類，差別是**它觀測的是什麼**：

  度量（metric）  這個東西在畫面上多大 → 可以換算絕對距離
                  前提是它真實大小固定。臉、頭、人體都算。
                  每一種有自己的比例常數，而那個常數在有臉的時候免費學。

  誤差（error）   只知道「偏了多少、往哪偏」，不知道絕對距離
                  失焦量、散景偏差、擺動。**對任何東西都有效**，
                  包括沒有已知大小的物品和背景 —— 但只在峰值附近有意義。

  位置（position）只知道「它在畫面的哪裡」，尺寸不可信
                  通用視覺追蹤器。它跟得住主體，但框的大小會自己漂 ——
                  實測 0.8 秒內從 859 長到 1359，而人並沒有動。

物品和背景沒有度量線索。那不是實作沒做，是物理上就沒有：不知道它多大，
畫面上的尺寸就換算不出距離。所以追物品時只能靠誤差線索爬山，天生比追人
弱。要補這個缺口得換工具（單目深度模型），不是換演算法。

四個偵測器同時跑得起來：實測循序 54.3 ms、一個 handler 餵四個 30.8 ms、
四執行緒 20.1 ms —— 塞得進 33 ms 的影格預算。Vision 走 ANE/GPU 而且執行時
放掉 GIL，所以多執行緒真的平行（實測 2.93× 加速，理論上限 3.39×）。
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field

import Quartz
import Vision

import detect

#: 框的邊緣離畫面邊界多近就算貼邊（像素）。
EDGE_MARGIN = 6
#: 雙眼合併區域取臉框寬度的幾分之幾。涵蓋雙眼和眉毛，不含鼻尖和下巴。
EYE_FRAC = 0.55
#: **單眼**區域取臉框寬度的幾分之幾。
#:
#: 要小到兩個框不重疊 —— 眼距約臉寬的 0.4，所以單眼框必須小於那個。
#: 踩過：用 0.42 時兩個框重疊近一半，量出來的兩眼峰值完全相同（差 0 單位），
#: 看起來像「兩眼同深度」，其實是量了同一塊區域。
EYE_ONE_FRAC = 0.30


@dataclass
class Observation:
    """一個線索在一張影格上量到的東西。"""

    cue: str                    #: 哪個線索："face" / "body" / "head"
    kind: str                   #: "metric" 或 "error"
    t: float                    #: 這張影格的時間
    size_px: float              #: 度量線索：這個東西在畫面上多大
    box: dict                   #: 框，格式同 detect.faces
    confidence: float = 1.0
    #: 框有沒有被畫面邊緣切到。**切到的尺寸是假的** —— 人要走出畫面時臉會
    #: 先被切掉，量到的寬度變小，系統就以為人退到很遠。實測那一幀量到 293，
    #: 而前一幀還是 362（小了 19%）。
    clipped: bool = False
    #: 這一幀信不信得過。不可信的仍然回傳（位置還有用），但不拿來估距離。
    trusted: bool = True
    why: str | None = None      #: 不可信的原因，給 log 和除錯用
    #: 這一幀偵測到的**所有**框，不只勝出的那個。
    #:
    #: 「該對誰」（strategy.py）需要看到全部。原本它自己再跑一次偵測器拿，
    #: 而那是同一張圖偵測兩次 —— 實測讓 enrich 從 16.7 ms/幀 變成 31 ms/幀。
    candidates: list = field(default_factory=list)
    frame: tuple = (0, 0)       #: 這張影格多大，貼邊判定和對焦點換算都要


def _clipped(box, frame_w, frame_h, sides_only=False, margin=EDGE_MARGIN):
    """框有沒有貼到畫面邊緣。

    sides_only 給人框用：下緣被裁掉的是腿，不影響寬度，而那佔了貼邊情況的
    107/115 —— 一律排除的話會丟掉大部分可用的樣本。
    """
    if (box["cx"] - box["w"] / 2 <= margin
            or box["cx"] + box["w"] / 2 >= frame_w - margin):
        return True
    if sides_only:
        return False
    return (box["cy"] - box["h"] / 2 <= margin
            or box["cy"] + box["h"] / 2 >= frame_h - margin)


def _biggest(boxes):
    return max(boxes, key=lambda b: b["w"] * b["h"]) if boxes else None


class Cue:
    """一個線索。子類別只需要實作 detect_boxes 和挑框的規則。"""

    name = "?"
    kind = "metric"
    sides_only = False           #: 貼邊檢查只看左右嗎
    request_class = None

    def boxes(self, jpeg):
        req = self.request_class.alloc().init()
        obs, size = detect._run(jpeg, req)
        return [detect._box(o, size) for o in obs], size

    def measure(self, jpeg, t, pick=None) -> Observation | None:
        """回傳這一幀的觀測，什麼都沒偵測到就回 None。

        pick 是選框的規則（例如「跟上一幀最像的那個」）。給 None 就取最大的
        —— 但那在兩個人同框時會在他們之間來回跳，所以正式追蹤時一定要給。
        """
        boxes, size = self.boxes(jpeg)
        if not boxes:
            return None
        box = (pick(boxes) if pick else _biggest(boxes))
        if box is None:
            return None
        w, h = size
        clip = _clipped(box, w, h, self.sides_only)
        return Observation(cue=self.name, kind=self.kind, t=t,
                           size_px=box["w"], box=box,
                           confidence=box.get("confidence", 1.0),
                           clipped=clip, trusted=not clip,
                           why="貼邊" if clip else None, frame=(w, h),
                           candidates=boxes)


class FaceCue(Cue):
    """臉。目前唯一有「可信度」概念的線索 —— 轉太多就不採信寬度。"""

    name, kind = "face", "metric"

    def boxes(self, jpeg):
        return detect.faces(jpeg)

    def measure(self, jpeg, t, pick=None):
        obs = super().measure(jpeg, t, pick)
        if obs is None:
            return None
        if obs.trusted and detect.trusted_width(obs.box) is None:
            # 轉太多。框還在（對焦點還跟得住），只是寬度不拿來估距離。
            obs.trusted, obs.why = False, "轉太多"
        return obs


class BodyCue(Cue):
    """人體。下緣被裁不影響寬度，所以貼邊只看左右。"""

    name, kind = "body", "metric"
    sides_only = True
    request_class = Vision.VNDetectHumanRectanglesRequest


class HeadCue(Cue):
    """頭。**背對時才出現** —— 實測 1040 幀裡它和臉只同時出現 2 次。

    正因為幾乎不共存，它的比例學不到（沒有共同的幀可以比）。能用它的關鍵
    是交接錨定：只要它和距離成正比，交接時對齊一次就夠，絕對比例不必知道。
    """

    name, kind = "head", "metric"
    request_class = Vision.VNDetectHumanHeadRectanglesRequest


class TrackCue(Cue):
    """通用視覺追蹤器。**不認得那是什麼** —— 只是把上一幀那塊畫面繼續跟住。

    存在的理由是語意偵測器有硬性極限。實測把影格上方逐步裁掉（等同構圖越
    收越緊）：

        裁 20–30%   臉貼邊（尺寸已經不可信），人框正常
        裁 40%      臉不見，人框還在
        裁 50%      **臉、人框、頭同時失效**

    而「只剩軀幹」正是使用者最常見的構圖。追蹤器不需要認出主體，所以撐得
    過那條線。實測信心 0.98、框寬穩定在 745–780（同時人框報 850）。

    兩個必要條件：

    **每一幀都要餵。** 它是序列式的，跳幀就跟丟。所以它跟其他線索一起每幀
    跑，不能等到需要時才啟動。

    **會漂，所以要重新播種。** 通用追蹤器跟久了會滑到背景上。只要有語意
    線索在，就用它重新播種 —— 語意偵測負責「這是誰」，追蹤器負責「它還在
    那裡」，各做各擅長的。

    它的絕對比例不必學：Target 的交接錨定只要求線索和距離成正比，而框大小
    本來就是。這正是重構打開的那條路。
    """

    #: **位置線索，不是度量線索。** 框的大小不能拿來估距離。
    #:
    #: 實測：追蹤器接手之後框在 0.8 秒內從 859 單調長到 1359，而主體沒有
    #: 移動。系統把它讀成「高速接近」，焦點一路衝到近端，接著框撞到畫面
    #: 邊緣被判不可信，就凍在那個錯的位置整整三十秒。相關式追蹤器的框會
    #: 因為很多原因改變大小，距離只是其中之一 —— 拿它當尺寸是錯的。
    #:
    #: 它可靠的是「主體還在那裡、在畫面的這個位置」。那對兩件事有用：
    #: 對焦點跟得住，以及知道主體還沒走（別急著改對場景）。
    name, kind = "track", "position"

    #: 信心低於這個就不採用 —— 追蹤器滑掉的時候信心會先掉。
    MIN_CONFIDENCE = 0.3

    def __init__(self):
        self._handler = None
        self._req = None
        self._frame = (0, 0)
        #: 播種時「這個框的寬度」對「主體的等效尺寸」的比例。
        #: **尺度必須在播種時固定下來**，不能事後學 —— 播種來源會變（臉不見
        #: 就改用人框），而人框比臉框大三倍。實測沒固定時尺寸一幀之內從 309
        #: 跳到 859，整條追蹤鏈立刻報廢。
        self._scale = 1.0

    def seed(self, box, frame, equiv=None):
        """用一個語意線索的框重新播種。

        equiv 是主體當下的等效尺寸（參考線索的單位）。給了它，追蹤器回報的
        尺寸就一律換算成同一個單位，不管這次是誰播的種。
        """
        w, h = frame
        if w <= 0 or h <= 0:
            return
        self._scale = (box["w"] / equiv) if equiv else 1.0
        import Quartz
        bbox = Quartz.CGRectMake(box["x"] / w, 1.0 - (box["y"] + box["h"]) / h,
                                 box["w"] / w, box["h"] / h)
        det = Vision.VNDetectedObjectObservation.observationWithBoundingBox_(bbox)
        self._handler = Vision.VNSequenceRequestHandler.alloc().init()
        self._req = (Vision.VNTrackObjectRequest.alloc()
                     .initWithDetectedObjectObservation_(det))
        self._req.setTrackingLevel_(Vision.VNRequestTrackingLevelAccurate)
        self._frame = frame

    def measure(self, jpeg, t, pick=None):
        if self._req is None:
            return None
        image = detect._cgimage(jpeg)
        if image is None:
            return None
        w = Quartz.CGImageGetWidth(image)
        h = Quartz.CGImageGetHeight(image)
        ok, _ = self._handler.performRequests_onCGImage_error_(
            [self._req], image, None)
        res = self._req.results() if ok else None
        if not res:
            self._req = None                 # 跟丟了，等下一次播種
            return None
        o = res[0]
        self._req.setInputObservation_(o)
        conf = float(o.confidence())
        bb = o.boundingBox()
        x = bb.origin.x * w
        bw = bb.size.width * w
        bh = bb.size.height * h
        y = (1.0 - bb.origin.y - bb.size.height) * h
        box = {"x": x, "y": y, "w": bw, "h": bh,
               "cx": x + bw / 2, "cy": y + bh / 2, "confidence": conf,
               "yaw": None, "pitch": None, "roll": None, "quality": None}
        clip = _clipped(box, w, h, sides_only=True)
        weak = conf < self.MIN_CONFIDENCE
        return Observation(cue=self.name, kind=self.kind, t=t,
                           size_px=bw / max(self._scale, 1e-6),
                           box=box, confidence=conf, clipped=clip,
                           trusted=not (clip or weak),
                           why=("貼邊" if clip else "信心低" if weak else None),
                           frame=(w, h))


class EyeCue(Cue):
    """雙眼所在的區域。**不給尺寸，只給「該清楚的地方」。**

    近距離時景深薄到只有幾公釐，而一張臉從鼻尖到耳朵橫跨十幾個景深 —— 那時
    「對到臉」沒有意義，只有「對到哪一片」有意義。人像的慣例是眼睛。

    實測（0.42 m、臉寬 568 px 的分段掃描）：

        量臉框   峰 8973   對比 20.1×
        量眼睛   峰 9008   對比 40.3×

    峰只差 35 單位（0.3 個景深，因為正面時眼睛剛好在臉框的平均深度附近），
    但**對比是兩倍** —— 訊號強一倍，掃描和「變糊了嗎」的判斷都因此更穩。
    轉頭時兩者才會真的分開。

    成本 13.4 ms，和臉框一樣，而且與其他線索並行。
    """

    name, kind = "eye", "region"

    def measure(self, jpeg, t, pick=None):
        out, size = detect.eyes(jpeg)
        if not out or not out[0].get("eyes"):
            return None
        e, f = out[0]["eyes"], out[0]["face"]
        pts = list(e.values())
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        # 眼睛區域取臉框的一半寬 —— 涵蓋雙眼和眉毛，不含鼻尖和下巴
        w = f["w"] * EYE_FRAC
        box = {"x": cx - w / 2, "y": cy - w / 2, "w": w, "h": w,
               "cx": cx, "cy": cy, "confidence": f.get("confidence", 1.0)}
        # 兩隻眼睛各自的框。**哪一隻比較近不用猜** —— 掃描時分別量，峰值
        # 落在較高位置的那隻就是較近的。那是定義，不是慣例。
        w1 = f["w"] * EYE_ONE_FRAC
        each = [{"x": px - w1 / 2, "y": py - w1 / 2, "w": w1, "h": w1,
                 "cx": px, "cy": py, "side": k,
                 "confidence": f.get("confidence", 1.0)}
                for k, (px, py) in sorted(e.items())]
        wf, hf = size
        clip = _clipped(box, wf, hf, False)
        return Observation(cue=self.name, kind=self.kind, t=t,
                           size_px=box["w"], box=box,
                           confidence=box["confidence"],
                           clipped=clip, trusted=not clip,
                           why="貼邊" if clip else None, frame=(wf, hf),
                           candidates=each)


DEFAULT_CUES = (FaceCue(), BodyCue(), HeadCue(), TrackCue(), EyeCue())


def reseed(cue_list, obs, equiv=None, prefer=("face", "head", "body")):
    """用可信的語意線索幫追蹤器重新播種。

    通用追蹤器跟久了會滑到背景上，所以只要有語意線索在就重播種：語意偵測
    負責「這是誰」，追蹤器負責「它還在那裡」。少了這一步，追蹤器會在人離開
    之後繼續自信地跟著牆壁。

    **偏好小的框**：臉 → 頭 → 人體。主體靠近時大的框先貼到畫面邊緣，而貼邊
    的框寬度是假的 —— 實測人走近之後追蹤器整整三十秒都因為貼邊而不被採用，
    焦點就卡在原地。小的框撐得久一點。

    equiv 讓追蹤器把尺度固定在主體的等效尺寸上，見 TrackCue.seed。
    """
    tracker = next((c for c in cue_list if isinstance(c, TrackCue)), None)
    if tracker is None:
        return
    for name in prefer:
        o = obs.get(name)
        if o is not None and o.trusted:
            tracker.seed(o.box, o.frame, equiv)
            return


def measure_all(cues, jpeg, t, picks=None) -> dict[str, Observation]:
    """所有線索跑在同一張影格上，用執行緒平行。

    平行是真的：Vision 走 ANE/GPU，執行時放掉 GIL。實測四個偵測器
    循序 54.3 ms、四執行緒 20.1 ms（2.93× 加速，理論上限 3.39×）。
    """
    picks = picks or {}
    out: dict[str, Observation] = {}
    lock = threading.Lock()

    def run(c):
        try:
            got = c.measure(jpeg, t, picks.get(c.name))
        except Exception:
            return                      # 一個線索壞掉不該讓整幀失敗
        if got is not None:
            with lock:
                out[c.name] = got

    threads = [threading.Thread(target=run, args=(c,)) for c in cues]
    for x in threads:
        x.start()
    for x in threads:
        x.join()
    return out
