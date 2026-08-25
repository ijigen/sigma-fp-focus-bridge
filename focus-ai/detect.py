"""用 macOS 的 Vision framework 找主體。

選它而不是 torch 系的模型，理由是它在裝置上跑、不需要幾百 MB 的相依、
而且不必為了推論再開一個行程。對焦迴路的預算是每張影格 23 ms，任何需要
跨行程搬 500 KB 影像的方案在這裡都不合格。

回傳的座標一律換算成畫面像素，原點在左上 —— Vision 用的是左下原點的
正規化座標，那個差異只要弄錯一次就會讓對焦點上下顛倒。
"""
import Quartz
import Vision


def _cgimage(jpeg: bytes):
    src = Quartz.CGImageSourceCreateWithData(
        Quartz.CFDataCreate(None, jpeg, len(jpeg)), None)
    if src is None or Quartz.CGImageSourceGetCount(src) < 1:
        return None
    return Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)


def _run(jpeg: bytes, request):
    image = _cgimage(jpeg)
    if image is None:
        return [], (0, 0)
    w = Quartz.CGImageGetWidth(image)
    h = Quartz.CGImageGetHeight(image)
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
        image, None)
    ok, _ = handler.performRequests_error_([request], None)
    if not ok:
        return [], (w, h)
    return list(request.results() or []), (w, h)


def _box(obs, size):
    """Vision 的正規化座標 → 畫面像素，原點改成左上。"""
    w, h = size
    bb = obs.boundingBox()
    x = bb.origin.x * w
    width = bb.size.width * w
    height = bb.size.height * h
    # Vision 的 y 從底部往上算
    y = (1.0 - bb.origin.y - bb.size.height) * h
    out = {
        "x": float(x), "y": float(y),
        "w": float(width), "h": float(height),
        "cx": float(x + width / 2), "cy": float(y + height / 2),
        "confidence": float(getattr(obs, "confidence", lambda: 1.0)()),
    }
    # 臉的朝向。轉頭會讓視寬縮成 cos(yaw) 倍 —— 轉 45 度就是 0.71，幾何
    # 會誤判成退後 40%。有了角度就能修正回來。
    for name in ("yaw", "pitch", "roll"):
        fn = getattr(obs, name, None)
        v = fn() if fn is not None else None
        out[name] = None if v is None else float(v)
    q = getattr(obs, "faceCaptureQuality", None)
    out["quality"] = None if q is None or q() is None else float(q())
    return out


#: 超過這個角度就不信這一幀的臉寬。門檻而不是修正 —— 理由見下。
#:
#: 原本是 40，**量過之後放寬到 60**。用人框寬度當獨立的第二個估計（校正集
#: 是 |yaw|<30° 的 179 幀，檢驗集不重疊），臉寬和它的差距是：
#:
#:     15–30°   159 幀   −0.1%   散布 3.9%
#:     30–40°   432 幀   −1.4%   散布 2.8%     ← 原本只信到這裡
#:     40–50°   189 幀   −2.6%   散布 3.6%
#:     50–70°    35 幀   +4.0%   散布 6.1%
#:
#: 40–50° 只比 30–40° 差一點點，50–70° 也只有 4% 距離誤差（65 公分時是
#: 2.6 公分）。而被丟掉的代價不是「少一點精度」，是**整段不更新距離** ——
#: 使用者看到的就是「臉一轉就失焦」。實測一段 60 秒的素材裡，15% 的影格
#: 因為這個門檻被丟掉。
#:
#: 60° 以上沒有資料：臉部偵測本身到那裡也差不多失效了，接手的是 body.py。
MAX_TRUSTED_YAW_DEG = 60.0


def trusted_width(face):
    """可以拿來換算距離的臉寬，轉太多就回 None。

    直覺上該除以 cos(yaw) 把轉頭造成的縮短補回來。**實測不要那樣做**：
    一個人在固定距離轉頭到 -40 度，臉寬的總變異只有 2.9%，而除以 cos 之後
    變成 3.4% —— 修正讓它更糟。

    原因是 Vision 回的框是正方形的（臉高與臉寬數值完全相同），量的是頭的
    範圍而不是臉的投影寬度，所以本來就對轉頭有抵抗力：轉到 -35.8 度時
    餘弦模型預測縮 19%，實際只縮 7%。

    2.9% 的變異換算成距離誤差約 3%，在一公尺是 3 公分，可以忽略。真正的
    側臉（接近 90 度）還沒量過，那時偵測本身大概也已經失效，所以這裡設
    門檻而不是外推。
    """
    import math
    yaw = face.get("yaw")
    if yaw is not None and abs(math.degrees(yaw)) > MAX_TRUSTED_YAW_DEG:
        return None
    return face["w"]


def faces(jpeg: bytes):
    req = Vision.VNDetectFaceRectanglesRequest.alloc().init()
    obs, size = _run(jpeg, req)
    return [_box(o, size) for o in obs], size


def humans(jpeg: bytes):
    req = Vision.VNDetectHumanRectanglesRequest.alloc().init()
    obs, size = _run(jpeg, req)
    return [_box(o, size) for o in obs], size


def eyes(jpeg: bytes):
    """臉部特徵點裡的雙眼中心，同樣換算成畫面像素。

    眼睛才是要合焦的地方 —— 臉的中心會落在鼻子附近，而人像的慣例是對眼睛。
    """
    req = Vision.VNDetectFaceLandmarksRequest.alloc().init()
    obs, size = _run(jpeg, req)
    w, h = size
    out = []
    for o in obs:
        lm = o.landmarks()
        if lm is None:
            continue
        face = _box(o, size)
        pts = {}
        for name, region in (("left", lm.leftEye()), ("right", lm.rightEye())):
            if region is None:
                continue
            n = region.pointCount()
            if not n:
                continue
            xs = ys = 0.0
            for i in range(n):
                p = region.normalizedPoints()[i]
                xs += p.x
                ys += p.y
            # 特徵點是相對於臉框的正規化座標，再轉成畫面座標
            fx = face["x"] + (xs / n) * face["w"]
            fy = face["y"] + (1.0 - ys / n) * face["h"]
            pts[name] = (float(fx), float(fy))
        if pts:
            out.append({"face": face, "eyes": pts})
    return out, size
