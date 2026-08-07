"""單目深度：一張畫面就給出「什麼比較近、什麼比較遠」。

    .venv/bin/python depth.py --check data/depth    # 對照量出來的準焦位置

## 它能取代搜尋，取代不了量測

模型給的是**相對**深度，度量精度約 ±10–20% —— **比景深粗十倍**。所以：

    完全失去主體   看一張畫面 → 大概知道主體在哪個距離 → 直接過去
                  取代的是「掃全行程」那五秒，不是最後的對準

## 模型

`apple/coreml-depth-anything-v2-small` 的 F16 版，48 MB。**不進倉庫**（在
`.gitignore` 的 `models/` 底下），要自己抓：

    M=models/DepthAnythingV2SmallF16.mlpackage
    B=https://huggingface.co/apple/coreml-depth-anything-v2-small/resolve/main/DepthAnythingV2SmallF16.mlpackage
    mkdir -p "$M/Data/com.apple.CoreML/weights"
    for f in Manifest.json Data/com.apple.CoreML/model.mlmodel \\
             Data/com.apple.CoreML/weights/weight.bin; do
      curl -sL "$B/$f" -o "$M/$f"
    done

透過 pyobjc 的 CoreML 載入，**不需要 PyTorch、不需要轉檔**。

## 踩過的坑：輸出是一張 float16 的單通道**影像**，不是 MLMultiArray

`outputDescription.type()` 是 4（Image），格式 `OneComponent16Half`，
518×392。所以要走 `imageBufferValue()` 讀 CVPixelBuffer，
`multiArrayValue()` 會回 `None`。

**讀成 float32 會得到 0.000–0.008 加一堆 NaN** —— 那看起來像模型壞了，其實是
把 half 當成 float 讀。舊筆記記著這個症狀但沒留下程式，所以這次又踩了一次
（另外還踩了輸入尺寸：518×392 是**輸入**，我以為是輸出）。

**每列可能有 padding**，所以要按 `bytesPerRow` 切，不能直接 reshape。

## 怎麼驗

`data/depth` 是為這件事錄的：多深度場景，40 格分段掃描，5×3 網格每格的準焦
位置都量出來了，跨 **17.8 個景深**。所以驗法是：把同一張影格餵給模型，看它
排出來的遠近順序和那 15 個數字對不對得上。

**先前拿 `data/rectest` 測得到相關 −0.404，但那份錄影整個場景只跨 4.5 個景深
—— 沒有深度可以排序，所以那個數字不是模型的反證。**
"""
from __future__ import annotations

import argparse
import pathlib
import sys
import time

import numpy as np

#: 方法版號 —— **行為變了就 +1**。改名字、搬位置、重構都不算。
METHODS = {
    "單目深度": (1, "coreml-depth-anything-v2-small F16，518×392 進出，輸出是 float16 影像"),
}

MODEL = pathlib.Path(__file__).resolve().parent / \
    "models" / "DepthAnythingV2SmallF16.mlpackage"
#: 模型的輸入尺寸。**518×392，不是正方形。**
#:
#: 踩過：以為 518×392 是輸出的形狀（FINDINGS 舊版是這樣寫的），餵 518×518
#: 進去，CoreML 回「Image size 518 x 518 not in allowed set of image sizes」。
#: 那個錯誤訊息很清楚，但只有真的跑過才看得到 —— 而先前那次沒有留下程式。
IN_W, IN_H = 518, 392


class Depth:
    """載入一次，之後每張影格呼叫 `of()`。"""

    def __init__(self, path=MODEL):
        import CoreML
        import Foundation
        if not path.exists():
            raise SystemExit(f"找不到模型：{path}\n見 depth.py 檔頭的下載指令")
        url = Foundation.NSURL.fileURLWithPath_(str(path))
        # 編譯是一次性的，但 CoreML 每次都要求給編譯過的路徑。
        c, err = CoreML.MLModel.compileModelAtURL_error_(url, None)
        if err is not None:
            raise SystemExit(f"編譯失敗：{err}")
        self.m, err = CoreML.MLModel.modelWithContentsOfURL_error_(c, None)
        if err is not None:
            raise SystemExit(f"載入失敗：{err}")
        d = self.m.modelDescription()
        self.in_name = list(d.inputDescriptionsByName())[0]
        self.out_name = list(d.outputDescriptionsByName())[0]

    def of(self, im):
        """PIL 影像 → 深度圖（float32 陣列）。**值越大 = 越近**（實測等級相關
        +0.932 對「對焦位置」，而位置越大越近）。59 ms，暖機後。"""
        import CoreML
        import Quartz
        import Foundation

        rgb = im.convert("RGB").resize((IN_W, IN_H))
        a = np.asarray(rgb, np.uint8)
        h, w, _ = a.shape
        # numpy → CGImage → CVPixelBuffer，CoreML 的影像輸入吃的是後者
        prov = Quartz.CGDataProviderCreateWithCFData(
            Foundation.NSData.dataWithBytes_length_(a.tobytes(), a.nbytes))
        cg = Quartz.CGImageCreate(
            w, h, 8, 24, w * 3,
            Quartz.CGColorSpaceCreateDeviceRGB(),
            Quartz.kCGBitmapByteOrderDefault, prov, None, False,
            Quartz.kCGRenderingIntentDefault)
        fv, err = CoreML.MLFeatureValue.featureValueWithCGImage_pixelsWide_pixelsHigh_pixelFormatType_options_error_(
            cg, w, h, Quartz.kCVPixelFormatType_32BGRA, None, None)
        if err is not None:
            raise RuntimeError(f"建立輸入失敗：{err}")
        prov_in, err = CoreML.MLDictionaryFeatureProvider.alloc()\
            .initWithDictionary_error_({self.in_name: fv}, None)
        if err is not None:
            raise RuntimeError(f"建立輸入失敗：{err}")
        out, err = self.m.predictionFromFeatures_error_(prov_in, None)
        if err is not None:
            raise RuntimeError(f"推論失敗：{err}")
        return _from_pixel_buffer(
            out.featureValueForName_(self.out_name).imageBufferValue())


def _from_pixel_buffer(pb):
    """CVPixelBuffer（單通道 float16）→ numpy float32。

    **按 `bytesPerRow` 切，不要直接 reshape** —— 每一列後面可能有 padding，
    直接 reshape 會把畫面切歪成斜的。
    """
    import Quartz
    if pb is None:
        raise RuntimeError("輸出不是影像 —— 檢查 outputDescription.type()")
    Quartz.CVPixelBufferLockBaseAddress(pb, Quartz.kCVPixelBufferLock_ReadOnly)
    try:
        w = Quartz.CVPixelBufferGetWidth(pb)
        h = Quartz.CVPixelBufferGetHeight(pb)
        stride = Quartz.CVPixelBufferGetBytesPerRow(pb)
        buf = Quartz.CVPixelBufferGetBaseAddress(pb).as_buffer(stride * h)
        a = np.frombuffer(buf, np.uint8).reshape(h, stride)
        a = a[:, :w * 2].copy().view(np.float16).reshape(h, w)
        return a.astype(np.float32)
    finally:
        Quartz.CVPixelBufferUnlockBaseAddress(pb, Quartz.kCVPixelBufferLock_ReadOnly)


# ── 驗收 ────────────────────────────────────────────────────────────────
def check(path, gx=5, gy=3):
    """對照 `data/depth` 量出來的準焦位置。

    **不比絕對值，比順序。** 模型給的是相對深度，而我們要的是「誰比誰近」——
    所以判準是 Spearman 等級相關，不是最小平方。
    """
    import collections
    from focus.record import Reader
    from focus.sharpness import gray, tenengrad_var

    r = Reader(path)
    boxes = {(ix, iy): {"x": 1620 * ix / gx, "y": 911 * iy / gy,
                        "w": 1620 / gx, "h": 911 / gy}
             for iy in range(gy) for ix in range(gx)}

    # ── 真值：每格自己的準焦位置 ──────────────────────────────────────
    cur = {k: collections.defaultdict(list) for k in boxes}
    for x in r.frames:
        if x.get("pos") is None:
            continue
        for k, b in boxes.items():
            got = gray(r.jpeg(x), b)
            if got:
                cur[k][round(x["pos"])].append(tenengrad_var(*got))
    truth, sharpest = {}, None
    for k, d in cur.items():
        pos = np.array(sorted(d))
        v = np.array([np.mean(d[p]) for p in pos])
        if len(pos) < 5 or v.max() <= 0 or v.max() / max(v.min(), 1e-12) < 4:
            continue
        i = int(np.argmax(v))
        truth[k] = float(pos[i])
        if sharpest is None or v.max() > sharpest[0]:
            sharpest = (v.max(), None)

    # ── 模型：用最銳利的那一幀（隨便哪一幀都可以，但清楚的比較公平）──
    from PIL import Image
    import io
    best = max(r.frames, key=lambda x: 0 if x.get("pos") is None
               else -abs(x["pos"] - np.median(list(truth.values()))))
    im = Image.open(io.BytesIO(r.jpeg(best)))
    d = Depth()
    t0 = time.time()
    dm = d.of(im)
    ms = (time.time() - t0) * 1000
    dm = dm.squeeze()
    print(f"模型輸出 {dm.shape}  值域 {dm.min():.3f}–{dm.max():.3f}  推論 {ms:.0f} ms")

    H, W = dm.shape
    rows = []
    for k in sorted(truth, key=lambda k: (k[1], k[0])):
        ix, iy = k
        sub = dm[int(H * iy / gy):int(H * (iy + 1) / gy),
                 int(W * ix / gx):int(W * (ix + 1) / gx)]
        rows.append((k, truth[k], float(np.median(sub))))

    print(f"\n{'格':<8}{'量到的準焦位置':>14}{'模型深度':>10}")
    for k, t, m in rows:
        print(f"{str(k):<8}{t:>14.0f}{m:>10.3f}")

    tv = np.array([x[1] for x in rows])
    mv = np.array([x[2] for x in rows])
    rt = np.argsort(np.argsort(tv))
    rm = np.argsort(np.argsort(mv))
    rho = np.corrcoef(rt, rm)[0, 1]
    print(f"\n格數 {len(rows)}   準焦位置跨度 {tv.max()-tv.min():.0f} 單位 "
          f"= {(tv.max()-tv.min())/145:.1f} 個景深")
    print(f"**等級相關 {rho:+.3f}**   （位置越大越近；實測 +0.932，"
          f"所以模型的「大」= 近）")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", metavar="錄影目錄",
                    help="對照量出來的準焦位置")
    a = ap.parse_args()
    if not a.check:
        ap.print_help()
        return 1
    return check(a.check)


if __name__ == "__main__":
    sys.exit(main())
