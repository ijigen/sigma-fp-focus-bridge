"""拿錄下來的真實移動，離線重跑跟焦迴路 —— 調參不必再請人在鏡頭前走。

為什麼需要：每次改一個參數就要人走 45 秒，而每次走法都不一樣。實測連續三次
比較得到「RMS 308 → 295 → ?」這種分不出訊號的結果。這個專案曾經因為跨場次
比較，把一個實際上好 9.1% 的模型還原掉。

    .venv/bin/python capture.py track --seconds 60 --name walk
    .venv/bin/python enrich.py data/walk
    .venv/bin/python replay.py data/walk                  # 距離座標 vs 位置座標
    .venv/bin/python replay.py data/walk --sweep lead

## 它跑的是真正的迴圈

`focus/loop.py` 的 `run()`，不是複製品。舊版的 replay 自己抄了一份控制邏輯，
於是重放可能說「好」而正式版做的是別的事。這裡只換掉三個注入的東西：

    影格   RecordedFrames   ← 而不是相機
    驅動   SimDriver        ← 而不是馬達
    觀測   讀附加檔          ← 而不是跑偵測器

## 能重放什麼、不能重放什麼

能，是因為**視角大小不受對焦影響**（實測從無限遠到近端都偵測得到，寬度不隨
失焦改變）。

不能：**任何需要畫面回應指令的東西**。重放時鏡頭不會真的動，畫面永遠是錄的
時候那些。掃描、找峰、銳利度指標都重放不了 —— 那要 `capture.py sweep`。

**這裡評的是「鏡頭有沒有去到幾何說的地方」，不是「畫面清不清楚」。**
混淆這兩者是這個專案最常犯的錯（CLAUDE.md 第一條規矩）。

## 分數

依 DESIGN 第十三節，不用「景深內比例」——十分鐘的 take 抽風 0.5 秒只讓那個
數字從 92.0% 變成 91.9%，看不見你最在乎的事。改用兩個：

    總行程    鏡頭走了多遠，量化成景深的格子。同一段素材上主體要求的部分
              兩版完全相同，會自己抵消 —— 多出來的就是抽風和抖動
    失焦深度  中位數，以景深為單位。不是「內或外」

兩個要一起看，因為它們是代價和收益。
"""
from __future__ import annotations

import argparse
import pathlib
import sys

import numpy as np

from focus import loop as loop_mod
from focus import predict as predict_mod
from focus.model import DOF, Model
from focus.record import Reader
from focus.sources import RecordedFrames, SimDriver


def open_recording(path, side="cues"):
    r = Reader(path)
    try:
        _, rows = r.side(side)
    except FileNotFoundError as e:
        raise SystemExit(f"{e}\n先跑：.venv/bin/python enrich.py {path}")
    return r, rows


def build_model(rec, scale=None):
    """鏡頭曲線 + 主體尺度。

    尺度沒學過就用預設值（見 model.default_scale）。**兩個設定共用同一個 k**，
    所以 A/B 仍然成立；絕對分數會偏，相對比較不受影響。
    """
    lo, hi = rec.meta["focus_range"]
    focal = float(rec.meta.get("lens_mm") or 28.0)
    home = pathlib.Path.home() / ".sigma_fp_focus" / f"curve_{focal:.0f}mm.json"
    m = Model(lo, hi, focal, home)
    if not m.ready:
        raise SystemExit(f"{home} 沒有學好的鏡頭曲線 —— 重放需要它才能"
                         f"把大小換算成位置")
    how = "存檔" if m.scale_learned else "預設"
    if scale is not None:
        m.scale, how = float(scale), "指定"
    return m, how


def replay(rec, rows, model, **kw):
    """跑一次，回傳每幀的 Decision。**這裡呼叫的是正式的迴圈。**"""
    frames = RecordedFrames(rec)
    start = next((f["pos"] for f in rec.frames if f.get("pos")),
                 (model.lo + model.hi) / 2)
    driver = SimDriver(start)
    out = []
    loop_mod.run(frames, lambda f: rows[f.i] or {}, driver, model,
                 on_decide=out.append, **kw)
    return out, driver


def score(decisions, image_age_s=predict_mod.IMAGE_AGE_S):
    """DESIGN 第十三節的兩個數字，加上 RMS 當參考。

    **真值要往前移一個影像年齡。** 錄到的大小反映的是 image_age 之前的世界，
    所以「時刻 t 該對在哪」等於幾何序列在 t + image_age 的值。控制器看到的
    仍然是延遲的版本 —— 那才是它實際的處境。

    少了這一步，重放會獎勵「不要補延遲」，而那正好是錯的結論：第一版就這樣
    告訴我前瞻 0 最好。
    """
    d = [x for x in decisions if x.geom is not None and x.pos is not None]
    if len(d) < 20:
        raise SystemExit(f"只有 {len(d)} 幀算得出幾何 —— 這段素材不適合重放")
    t = np.array([x.t for x in d])
    geom = np.array([x.geom for x in d])
    pos = np.array([x.pos for x in d])
    truth = np.interp(t + image_age_s, t, geom)
    keep = t > t[0] + 0.25 * (t[-1] - t[0])          # 開頭的收斂不算
    e = (truth - pos)[keep]
    # 總行程：量化成景深的格子再數跨了幾格。小於一個景深的移動看不見，所以
    # 不算 —— 不量化的話主體靜止時的抖動（實測中位 21 單位）會淹掉訊號。
    cells = np.round(pos[keep] / DOF)
    return {"n": len(d), "travel": float(np.abs(np.diff(cells)).sum()),
            "miss": float(np.median(np.abs(e)) / DOF),
            "miss90": float(np.percentile(np.abs(e), 90) / DOF),
            "rms": float(np.sqrt((e ** 2).mean()))}


HEAD = f"{'設定':<20}{'幀':>7}{'總行程':>10}{'失焦中位':>11}{'失焦90%':>11}{'RMS':>9}"


def _row(label, s):
    return (f"{label:<22}{s['n']:>6}{s['travel']:>9.0f}{s['miss']:>10.2f}"
            f"{s['miss90']:>10.2f}{s['rms']:>9.0f}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("recording")
    ap.add_argument("--cues", default="cues", help="用哪個附加檔")
    ap.add_argument("--scale", type=float, help="主體尺度 k，蓋過存檔的")
    ap.add_argument("--sweep", choices=["deadband"])
    ap.add_argument("--coords", choices=["distance", "position"])
    args = ap.parse_args()

    rec, rows = open_recording(args.recording, args.cues)
    model, how = build_model(rec, args.scale)

    print(f"{args.recording}   {len(rec.frames)} 幀 / "
          f"{rec.frames[-1]['t']-rec.frames[0]['t']:.0f} 秒")
    print(f"主體尺度 k = {model.scale:.0f}（{how}）"
          + ("" if how == "存檔" else " —— 絕對分數會偏，相對比較不受影響"))
    print(f"景深 {DOF:.0f} 單位\n")

    if not args.sweep:
        modes = [args.coords] if args.coords else ["distance", "position"]
        print(HEAD)
        print("─" * 65)
        got = {}
        for m in modes:
            ds, _ = replay(rec, rows, model, coords=m)
            got[m] = score(ds)
            print(_row("距離座標" if m == "distance" else "位置座標（舊）",
                       got[m]))
        if len(modes) == 2:
            d, p = got["distance"], got["position"]
            print(f"\n距離座標：總行程 {d['travel']/max(p['travel'],1e-9):.2f}×，"
                  f"失焦中位 {d['miss']:.2f} 對 {p['miss']:.2f} 個景深")
            print("（兩個都要低才算無爭議的進步；一個低一個高就是取捨，由人判斷）")
        return 0

    for m in ([args.coords] if args.coords else ["distance", "position"]):
        print(f"\n{'距離座標' if m == 'distance' else '位置座標（舊）'}")
        print(HEAD)
        print("─" * 65)
        for v in (0, 6, 12, 24, 48):
            ds, _ = replay(rec, rows, model, coords=m, deadband=v)
            print(_row(f"deadband={v}", score(ds)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
