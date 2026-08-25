"""把這顆鏡頭的曲線建起來。**一顆鏡頭一次，不需要尺。**

    .venv/bin/python calibrate.py

## 為什麼需要一支專用的程式

日常的 `run.py` 只在**有理由**時才掃描（見 `budget.py`），而「模型已經夠好了」
就是沒有理由 —— 所以它不會主動去收集新距離的配對。累積足夠**精修**，不足以
**從零開始**：FINDINGS 記著單場次冷啟動試過兩次、兩次都失敗，因為大部分尺寸
區間從來沒有跨過峰值兩側。

從零那次需要**刻意**在幾個明顯不同的距離各掃一次。那是這支程式。

## 不需要距離、不需要尺、不需要規格表

    位置 = a·d² + b·d + c   ，  大小 = k·d
    ⇒ 位置 = (a/k²)·大小² + (b/k)·大小 + C

直接擬「位置 ↔ 大小」就夠。三個係數對四個未知數，差的那個自由度是不可辨識
的整體尺度 λ —— 而它永遠不需要被測出來（見 `focus/model.py`）。

## 你要做的事

站著不動 → 它掃一次 → **換一個明顯不同的距離** → 站著不動 → 再掃。四到五次。

「明顯不同」是指視角大小要差 15% 以上。太近的兩個距離擬不出二次項，那是
`MIN_SPREAD` 存在的理由。

## 硬限制：全程同一個主體

換人就換了 `k`，配對不在同一條拋物線上。中途換人的話前面的全部作廢。
"""
from __future__ import annotations

import argparse
import pathlib
import sys
import time

import baseline
import client
import cues as cues_mod
from capture import preflight, speak
from client import request
from focus.budget import LEARN_MAX_SPREAD
from focus.model import MIN_PAIRS, MIN_SPREAD, Model
from focus.subject import EYE_ABOVE_PX, Subject, from_cue
from focus.sources import LensDriver, LiveFrames
from focus.sweep import HALF, sweep_stepped

#: 新的距離要和已有的配對差這麼多才算「明顯不同」。
NEW_SIZE_REL = 0.15
#: 要走過的距離，以屈光度表示（1/公尺）。
#:
#: 用屈光度而不是像素，因為那樣換鏡頭、換主體都不用改 —— 大小 = 尺度 × 屈光度，
#: 而尺度有預設值（見 model.default_scale）。
#:
#: 0.7–2.4 屈光度 = 1.4 公尺到 0.42 公尺。跨度 3.4×，比 MIN_SPREAD 的 1.8 寬
#: 一倍有餘。實測 182/278/399/524 px 這四組給出 RMS 0.43 個景深。
TARGET_DIOPTRES = (0.7, 1.1, 1.7, 2.4)
#: 每次掃描之間至少等這麼久，讓人有時間移動。
BETWEEN_S = 2.0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--rounds", type=int, default=8,
                    help="（已不使用，保留相容）")
    ap.add_argument("--steps", type=int, default=11, help="每趟幾格")
    ap.add_argument("--target", type=float, metavar="臉寬px",
                    help="只做這一個臉寬（預設走完 TARGET_DIOPTRES 全部）")
    ap.add_argument("--reset", action="store_true",
                    help="把已有的配對清掉重來（換鏡頭或換人時用）")
    args = ap.parse_args()

    bad, _ = baseline.check(verbose=False)
    if bad:
        print(f"⚠️  相機不在標準設定上（{'、'.join(bad)}）")

    st = request("GET", "/api/status")
    lo, hi = st["focus_range"]
    focal = float((st.get("camera_status") or {}).get("lens_focal_mm") or 28.0)
    home = pathlib.Path.home() / ".sigma_fp_focus" / f"curve_{focal:.0f}mm.json"
    model = Model(lo, hi, focal, home)
    if args.reset:
        model.pairs_size, model.coef_size, model.rms_size = [], None, None
        print("配對已清空")
    print(f"行程 {lo}–{hi}   鏡頭 {focal:.0f}mm")
    print(model.progress())
    print()

    stream = client.FrameStream()
    while stream.latest is None:
        time.sleep(0.02)
    motion = client.Motion(float(request("GET", "/api/focus")["focus_position"]))
    driver = LensDriver(motion)
    frames = iter(LiveFrames(stream))
    names = [c.name for c in cues_mod.DEFAULT_CUES]
    sub = Subject()

    try:
        targets = ([args.target] if args.target else
                   [model.scale * d for d in TARGET_DIOPTRES])
        speak(f"要走 {len(targets)} 個距離，我會告訴你往哪邊移動")
        for n_t, target in enumerate(targets):
            have = [s for s, _ in model.pairs_size]
            if have and min(abs(t - target) / target for t in have) < NEW_SIZE_REL:
                print(f"\n第 {n_t+1}/{len(targets)} 個目標 {target:.0f} px"
                      f" —— 已經有了，跳過")
                continue
            print(f"\n第 {n_t+1}/{len(targets)} 個目標：臉寬 {target:.0f} px"
                  f"（約 {100*model.scale/target:.0f} 公分）")
            speak(f"第 {n_t+1} 個位置")

            preflight(stream, countdown=2, wait=True, motion=motion,
                      model=model, target_px=target)

            # 抓框和大小 —— 掃描期間固定用它
            box = size = None
            for _ in range(60):
                got = stream.latest
                if got:
                    o = cues_mod.measure_all(cues_mod.DEFAULT_CUES, got[1],
                                             time.time())
                    f = o.get("face")
                    if f is not None and f.trusted:
                        size = f.size_px
                        # **量的區域近距離換成兩隻眼睛各一個** ——
                        # sweep_stepped 會取峰值位置較高（=較近）的那一隻。
                        # 尺寸仍然來自臉框（那是幾何的尺度），只有「量哪裡
                        # 銳利」換掉。
                        #
                        # 這是「眼睛權重大於臉部」唯一能落地的地方：掃描確認
                        # 的位置變成近眼的平面，模型從那裡學，於是幾何預測
                        # 也跟著對到眼睛。
                        sub.update(time.time(),
                                   {k: from_cue(o.get(k)) for k in names})
                        box = sub.focus_boxes or [f.box]
                        break
                time.sleep(0.05)
            if box is None:
                print("  拿不到可信的臉框 —— 跳過")
                continue

            # **和已有的配對太接近就不用掃了** —— 擠在一起的樣本擬不出二次項
            if have and min(abs(s_ - size) / size for s_ in have) < NEW_SIZE_REL:
                print(f"  臉寬 {size:.0f} px 和已有的太接近"
                      f"（要差 {NEW_SIZE_REL*100:.0f}% 以上）—— 請走遠或走近一點")
                time.sleep(BETWEEN_S)
                continue

            geom = model.position(size)
            centre = geom if geom is not None else (lo + hi) / 2
            half = HALF if geom is not None else (hi - lo) / 2 - 60
            # **校正用分段掃描。** 見 focus/sweep.sweep_stepped 的說明：
            # 近距離的離焦曲線比中距離寬 1.76 倍，而連續掃描的延遲位移
            # （2500 單位/秒 × 0.3 秒 = 750）在那裡佔了曲線寬度的 67%，
            # 兩趟幾乎不重疊。實測連續六次失敗，分段一次就成。
            # **近距離為什麼一直失敗，還沒有答案。**
            #
            # 試過而被推翻的：「離焦曲線在近端比較寬」。同一份錄影裡量臉框
            # 和背景（兩個不同距離）的半高全寬是 837 和 795 —— 差 5%，不是
            # 預測的 2.1 倍。而 FINDINGS 早就寫著「景深整段行程幾乎常數」，
            # 那個模型從一開始就和已知量測矛盾。
            #
            # 目前最可能的解釋是**主體在掃描期間移動**：位置對距離的敏感度
            # 在近端高得多（1 cm 的身體移動在 40 cm 處是 220 單位，在 1 m 處
            # 只有 16 單位，差 14 倍）。但那還沒有被驗證。
            #
            # 下一步不是再猜一個修法，是**錄一份近距離的掃描資料集然後看**。
            print(f"  臉寬 {size:.0f} px → 分段掃 {centre:.0f} ±{half:.0f}"
                  f"（{args.steps} 格，約 {args.steps*2*0.65:.0f} 秒，"
                  f"量{'兩眼' if len(box) > 1 else '臉框'}）")
            r = sweep_stepped(frames, driver, box, centre - half,
                              centre + half, n=args.steps, both_ways=True,
                              lo=lo, hi=hi)

            # 掃完重量一次 —— 人在那幾秒裡動了的話配對是錯的
            after = None
            for _ in range(30):
                f2 = next(frames, None)
                if f2 is None or f2.jpeg is None:
                    continue
                o2 = cues_mod.measure_all(cues_mod.DEFAULT_CUES, f2.jpeg, f2.t)
                fa = o2.get("face")
                if fa is not None and fa.trusted:
                    after = fa.size_px
                    break

            why = None
            if r["pos"] is None:
                why = r.get("why") or "掃不出峰"
            elif r.get("why") in ("樣本太少", "開口向上"):
                why = f"資料是垃圾（{r['why']}）"
            elif (r.get("spread") or 0) > LEARN_MAX_SPREAD:
                why = f"兩趟差 {r['spread']:.0f} 單位（>{LEARN_MAX_SPREAD:.0f}）"
            elif after is None:
                why = "掃完量不到大小"
            elif abs(after - size) / size > 0.08:
                why = f"掃描期間動了（{size:.0f}→{after:.0f} px）"

            if why:
                print(f"  ✗ 不採用：{why}")
                speak("這次不算，" + ("你動了" if "動了" in why else "訊號不夠"))
                time.sleep(BETWEEN_S)
                continue

            driver.go(time.time(), r["pos"])
            model.add_pair(size, r["pos"])
            msg, ok = model.check_size()
            print(f"  ✓ 峰 {r['pos']:.0f}（對比 {r['span']:.1f}×，"
                  f"兩趟差 {r['spread']:.0f}"
                  + (f"，取{r['where']}" if r.get('where') is not None else "")
                  + "）")
            print(f"    {msg}")
            speak(f"好了，第 {len(model.pairs_size)} 組")
            if ok:
                print("\n**曲線建好了。** 再多幾個距離會更穩，Ctrl-C 隨時結束")
                speak("曲線建好了")
            time.sleep(BETWEEN_S)
    except KeyboardInterrupt:
        print("\n中斷")
    finally:
        print()
        print(model.progress())
        need = MIN_PAIRS - len(model.pairs_size)
        if need > 0:
            print(f"還缺 {need} 組")
        elif model.coef_size is None:
            print(f"組數夠了但跨度不夠（要 {MIN_SPREAD}×）"
                  f"—— 需要更遠或更近的距離")
        stream.close()
        motion.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
