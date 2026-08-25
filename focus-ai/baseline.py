"""量測之前先確認相機在標準設定上。

為什麼要有這個：有一次相機沒在標準設定上，live view 掉到 **19.7 fps**
（影格間隔 50 ms 對 36 ms），而我把它歸咎於剛換的傳輸線 —— 還準備去查
USB 協商速度。調回標準設定之後立刻回到 27.5 fps。

設定不對的量測不是「稍微不準」，是**在回答另一個問題**：取樣密度變了，
所有跟時間有關的校準（影像年齡、掃描速度、決策間隔）都會跟著偏。

而且它會偽裝成別的問題。先量這個，比事後歸因便宜得多。

    .venv/bin/python baseline.py            # 檢查
    .venv/bin/python baseline.py --fps      # 順便量影格率
"""
import sys

from client import request

#: 使用者的標準測試環境。
#:
#: CinemaDNG FHD 12bit 29.97p / M / f1.4 / 1/60 / 5500K / color mode off
#:
#: **ISO 是可變的**：白天 100、關燈之後 12800。曝光會變，但那不影響對焦 ——
#: 影響對焦的是快門（動態模糊）和光圈（景深），那兩個必須固定。
#:
#: 不過 ISO 會改變**雜訊**，而對焦指標用的是梯度 —— 所以量測時要記下當時的
#: ISO，不同 ISO 的數字不能直接比。
ISO_ALLOWED = (100, 200, 400, 800, 1600, 3200, 6400, 12800, 25600)

STANDARD = {
    "exposure_mode": "Manual",
    "iso_auto": "Manual",
    "aperture": 1.4,
    "shutter_speed": 1 / 60,
    "color_temp": 5500,
    "color_mode": "Off",
    "cinema_dng_quality": 12,
    #: **fp 回報 30.0 就是 29.97。** 機身的技術債，不是設定錯誤 ——
    #: schema 列的合法值是 29.97，讀回來卻是 30.0。不要「修正」它。
    "frame_rate": 30.0,
}

#: 這些欄位是數值，比較時要容許誤差。
TOLERANCE = {"shutter_speed": 1e-4, "aperture": 0.01, "frame_rate": 0.05}


def check(verbose=True):
    """回傳不符的項目。全部符合就是空 dict。"""
    got = request("GET", "/api/settings").get("settings", {})
    if not got:
        raise SystemExit("讀不到設定 —— bridge 沒開？")
    bad = {}
    iso = got.get("iso")
    if iso not in ISO_ALLOWED:
        bad["iso"] = (iso, f"其中之一 {ISO_ALLOWED}")
    elif verbose:
        print(f"  · iso                  {iso}"
              f"（可變 —— 但會改變雜訊，量測時要記下來）")
    for k, want in STANDARD.items():
        cur = got.get(k)
        tol = TOLERANCE.get(k)
        ok = (abs(float(cur) - float(want)) <= tol
              if tol is not None and cur is not None
              else cur == want)
        if not ok:
            bad[k] = (cur, want)
        if verbose:
            mark = "✓" if ok else "✗"
            print(f"  {mark} {k:<20} {cur}" + ("" if ok else f"   應為 {want}"))
    return bad, got


def fps(seconds=8.0):
    """量 live view 的實際影格率。設定會影響它 —— 這就是重點。"""
    import time

    import numpy as np

    import client
    s = client.FrameStream()
    t0 = time.time()
    while s.latest is None and time.time() - t0 < 5:
        time.sleep(0.02)
    last, ts = None, []
    t0 = time.time()
    while time.time() - t0 < seconds:
        cur = s.latest
        if cur is not last:
            last, _ = cur, ts.append(time.time())
        time.sleep(0.002)
    s.close()
    if len(ts) < 5:
        return None, None
    d = np.diff(ts) * 1000
    return len(ts) / seconds, float(np.median(d))


def main():
    print("相機設定 vs 標準環境")
    bad, got = check()
    if bad:
        print(f"\n**{len(bad)} 項不符** —— 在這個狀態下量到的數字"
              f"回答的是另一個問題，先調好再量：")
        for k, (cur, want) in bad.items():
            print(f"    {k}: {cur} → {want}")
    else:
        print("\n全部符合。")
    if "--fps" in sys.argv:
        r, ms = fps()
        if r:
            print(f"\nlive view {r:.1f} fps   影格間隔中位 {ms:.0f} ms")
            print("（標準設定下實測 27.5–30.5 fps / 36 ms。"
                  "掉到 20 fps 通常是設定跑掉了，不是硬體）")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
