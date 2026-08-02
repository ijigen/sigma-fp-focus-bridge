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
    return {
        "x": float(x), "y": float(y),
        "w": float(width), "h": float(height),
        "cx": float(x + width / 2), "cy": float(y + height / 2),
        "confidence": float(getattr(obs, "confidence", lambda: 1.0)()),
    }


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
