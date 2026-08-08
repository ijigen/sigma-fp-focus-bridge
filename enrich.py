"""在錄好的素材上跑偵測器，把結果寫成附加檔。

    .venv/bin/python enrich.py data/walk            # 寫 cues.jsonl
    .venv/bin/python enrich.py data/walk --as cues-v4
    .venv/bin/python enrich.py data/*/ --force

## 為什麼是離線的一個獨立步驟

錄的時候不跑偵測器，理由是**紀錄不能跟邏輯綁在一起**。

偵測器是我們的程式，會改：換偵測器、調門檻、加線索。如果它的輸出寫進
`log.jsonl`，那每改一次，舊素材錄下來的東西就跟新素材不同 —— 而迴歸測試
的整個前提是「同樣的輸入」。這個專案已經因為地基變動損失過兩批量測
（節流那次、指標那次），不能有第三次。

影格還在，所以偵測器的輸出是**快取，不是資料**。刪掉重算就好，而且可以
同時存好幾版來互相比較：

    data/walk/
        log.jsonl        raw，寫完就唯讀
        cues.jsonl       現在這版偵測器
        cues-yaw60.jsonl 另一組門檻，並存

順帶：錄的時候不跑偵測器省下每幀 13 ms，掉的幀更少，raw 更完整。
"""
from __future__ import annotations

import argparse
import sys
import time

import numpy as np

import cues as cues_mod
import methods
from focus.record import Reader, Side
from focus.subject import from_cue


#: 主體「動了」的判準（**待測** —— 目前是照兩份實測資料訂的）。
#:
#: 判別式是**和時間的相關 vs 和離焦量的相關**：
#:
#:     隨離焦變  →  偵測雜訊。焦點掃過去，偵測器對糊掉的臉估得比較差
#:     隨時間變  →  主體在動。焦點跟時間無關，所以只有人會製造這種相關
#:
#: 實測兩份資料給出相反的答案：乾淨那份臉寬對離焦 r=+0.53、對時間 r=+0.19；
#: 髒的那份對離焦 r=−0.22、對時間 r=+0.88（而使用者確認自己動了）。
#:
#: **這個檢查是自動的，因為我親手示範過人會把它解釋掉。** 我看到 5.1% 的
#: 臉寬散布，寫了一句「極度離焦時偵測比較噪」就放過去了 —— 而那句話被
#: 同一份資料的相關係數否定。
#: 雙向錄影：同一個位置兩趟之間，臉寬和框心可以差多少。
#:
#: 乾淨的實測是臉寬差 1–2%、框心差 3–6 px（偵測雜訊本身中位 1.3 px，
#: 而框心還帶著臉的自然微動）。髒的那份是 10% 以上。
PAIR_MAX_W = 0.05
PAIR_MAX_PX = 25.0
#: 單向錄影的後備判準。
MOVE_R = 0.7
MOVE_SHIFT_PX = 40.0


def stillness(r, name="cues"):
    """主體在錄影期間動了沒。回傳 (訊息, 乾淨嗎)。

    **雙向掃描要拿同一個位置的兩趟互相比，不能用原始全距。**

    踩過：第一版用 yaw 的全距當判準，把一份乾淨的錄影判成「轉頭 20 度」。
    實測那 20 度全部來自糊掉的幀 —— 離焦 <600 的幀只有 6.0 度，離焦 >2000
    的才是 19.9 度。臉一糊，Vision 的角度估計就不準，而那是偵測器的雜訊，
    不是主體的動作。

    配對比較把離焦量控制掉：同一個位置在去程和回程各經過一次，糊的程度
    一樣，剩下的差別就只有主體動了多少 —— 加上對稱的偵測雜訊。
    """
    _, rows = r.side(name)
    # **切段要用全部的影格，不能用「偵測到臉」的子集。**
    #
    # 踩過：用子集切，遇到並列的位置（來回掃描在折返點會有兩幀同位置）
    # argmax 取到第一個，切點就偏了 —— 一份雙向錄影因此被當成單向處理，
    # 退回較弱的後備判準。
    all_pos = [x.get("pos") for x in r.frames]
    valid = [p for p in all_pos if p is not None]
    turn_i = (all_pos.index(max(valid)) if valid else 0)

    a, side = [], []
    for i, (x, row) in enumerate(zip(r.frames, rows)):
        fa = (row or {}).get("face")
        if fa and fa.get("size") and fa.get("box"):
            a.append((x["t"], x.get("pos") or 0.0, fa["size"],
                      fa["box"]["cx"], fa["box"]["cy"]))
            side.append(i <= turn_i)
    if len(a) < 12:
        return "有臉的幀太少，判斷不了", None
    a = np.array(a, float)
    side = np.array(side, bool)
    a[:, 0] -= a[0, 0]
    up, dn = a[side], a[~side]

    if len(up) >= 6 and len(dn) >= 6:
        # 配對：每個去程樣本找回程最接近的位置
        dw, dc = [], []
        for row_ in up:
            j = int(np.argmin(np.abs(dn[:, 1] - row_[1])))
            if abs(dn[j, 1] - row_[1]) > 300:
                continue                      # 沒有夠接近的位置
            dw.append(abs(dn[j, 2] - row_[2]) / max(row_[2], 1e-6))
            dc.append(float(np.hypot(dn[j, 3] - row_[3], dn[j, 4] - row_[4])))
        if len(dw) >= 5:
            mw, mc = float(np.median(dw)), float(np.median(dc))
            head = (f"兩趟同位置比對（{len(dw)} 對）："
                    f"臉寬差 {mw*100:.1f}%，框心差 {mc:.0f} px")
            bad = []
            if mw > PAIR_MAX_W:
                bad.append(f"臉寬差 {mw*100:.1f}% > {PAIR_MAX_W*100:.0f}%")
            if mc > PAIR_MAX_PX:
                bad.append(f"框心差 {mc:.0f} px > {PAIR_MAX_PX:.0f}")
            if bad:
                return f"**主體動了** —— {'；'.join(bad)}\n   {head}", False
            return f"主體夠靜止。{head}", True

    # 單向錄影：沒有配對可用，退回相關係數，而且只看沒那麼糊的幀
    mid = float(np.median(a[:, 1]))
    keep = np.abs(a[:, 1] - mid) < 600
    b = a[keep] if keep.sum() >= 8 else a
    rt = abs(float(np.corrcoef(b[:, 0], b[:, 2])[0, 1]))
    shift = float(max(b[:, 3].max() - b[:, 3].min(),
                      b[:, 4].max() - b[:, 4].min()))
    head = (f"單向錄影，只看合焦附近 {len(b)} 幀："
            f"臉寬 {b[:,2].mean():.0f}±{b[:,2].std():.0f}，"
            f"框心移動 {shift:.0f} px")
    if rt > MOVE_R and shift > MOVE_SHIFT_PX:
        return (f"**主體動了** —— 臉寬隨時間變（r={rt:+.2f}）、"
                f"框心漂 {shift:.0f} px\n   {head}", False)
    return f"主體夠靜止。{head}", True


def enrich(path, name="cues", force=False):
    r = Reader(path)
    if name in r.sides and not force:
        print(f"{path}: {name} 已經有了（--force 覆蓋）")
        return 0
    if not any(f.get("jpg") for f in r.frames):
        print(f"{path}: 沒有影格，跑不了偵測器")
        return 1

    names = [c.name for c in cues_mod.DEFAULT_CUES]
    t0 = time.time()
    n_hit = 0
    with Side(r.dir, name, by="cues.DEFAULT_CUES", detectors=names,
              methods=methods.versions(),
              source="log.jsonl") as s:
        for i, f in enumerate(r.frames):
            jpeg = r.jpeg(f)
            if jpeg is None:
                continue
            # **時間戳用影格自己的**，不是現在。重放時序全靠它。
            obs = cues_mod.measure_all(cues_mod.DEFAULT_CUES, jpeg, f["t"])
            # 每個線索都要有 key：沒有 key = 這版沒跑它，值是 null = 跑了
            # 但沒看到。兩件事，混起來就分不出「偵測器壞了」和「人不在」。
            # 候選清單由線索自己帶回來（Observation.candidates），
            # **不要再跑一次偵測器** —— 那是同一張圖偵測兩次，實測讓每幀
            # 從 16.7 ms 變成 31 ms。
            row = {k: from_cue(obs.get(k)) for k in names}
            s.put(i, **row)
            n_hit += bool(obs)
            if i % 200 == 0 and i:
                print(f"  {i}/{len(r.frames)}")
    dt = time.time() - t0
    print(f"{path}: {len(r.frames)} 幀 → {name}.jsonl   "
          f"{n_hit} 幀有東西（{n_hit/max(len(r.frames),1)*100:.0f}%）   "
          f"{dt:.0f} 秒（{dt/max(len(r.frames),1)*1000:.0f} ms/幀）")
    msg, ok = stillness(Reader(path), name)
    print(f"   {msg}")
    return 0 if ok is not False else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--as", dest="name", default="cues",
                    help="附加檔的名字。並存多版時用")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    bad = 0
    for p in args.paths:
        try:
            bad |= enrich(p, args.name, args.force)
        except Exception as e:
            print(f"{p}: {e}")
            bad = 1
    return bad


if __name__ == "__main__":
    sys.exit(main())
