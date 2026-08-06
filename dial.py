"""你轉對焦環，我記位置。**鏡頭自己的距離刻度就是廠商標定的凸輪曲線。**

    .venv/bin/python dial.py

## 為什麼這比掃描好

掃描要靠銳利度指標、要有主體、主體不能動、要 14 秒一組。而鏡頭上的距離刻度
是**廠商自己標定的**，完全獨立於我們的偵測器、指標和幾何 —— 而且一次可以取
八九個點。

實測這顆鏡頭（Sigma 28mm F1.4 DG HSM Art）的對焦環是**機械直連**、有實體距離
刻度窗，而且在 PTP 模式下手動對焦仍然有效。所以刻度和對焦位置是同一個東西的
兩種讀法。

## 怎麼用

轉到一條刻度線 → **停一秒** → 轉到下一條 → 停一秒 …… 走完之後 Ctrl-C。
最後把距離依序告訴我就好（例如「無限遠、2、1、0.7、0.5、0.4、0.35、0.3、0.28」）。

停下來才記，所以中間怎麼轉、轉多快都無所謂。
"""
from __future__ import annotations

import argparse
import sys
import time

import client
from capture import speak

#: 位置變化小於這麼多就算「停著」。
STILL_UNITS = 8.0
#: 要停這麼久才記一筆。
DWELL_S = 1.0
#: 記過的位置附近不重複記（避免手抖多記）。
SAME_UNITS = 60.0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seconds", type=float, default=180.0)
    args = ap.parse_args()
    cmd = client.Commands()
    t0 = time.time()
    while cmd.snapshot()[0] is None and time.time() - t0 < 5:
        time.sleep(0.05)
    if cmd.snapshot()[0] is None:
        print("讀不到對焦位置 —— bridge 有開嗎？")
        return 1

    print(f"轉對焦環，每條刻度線停一秒。{args.seconds:.0f} 秒後自己結束。\n")
    speak("轉對焦環，每條刻度線停一秒")
    started = time.time()
    marks: list[float] = []
    anchor = cmd.snapshot()[0]
    since = time.time()
    shown = None
    try:
        while time.time() - started < args.seconds:
            pos, _, age = cmd.snapshot()
            now = time.time()
            if pos is None:
                time.sleep(0.05)
                continue
            if abs(pos - anchor) > STILL_UNITS:
                anchor, since, shown = pos, now, None
                time.sleep(0.05)
                continue
            if (now - since >= DWELL_S and shown is None
                    and all(abs(pos - m) > SAME_UNITS for m in marks)):
                marks.append(float(pos))
                shown = pos
                print(f"  {len(marks):>2}.  位置 {pos:>7.0f}")
                speak(f"第 {len(marks)} 個")
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        cmd.close()

    speak(f"記到 {len(marks)} 個位置")
    print(f"\n記到 {len(marks)} 個位置：")
    print("   " + "  ".join(f"{m:.0f}" for m in marks))
    print("\n現在把對應的距離依序告訴我（由你轉的順序）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
