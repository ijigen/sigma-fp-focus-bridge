"""測試用的相機設定基準。

固定下來的理由不是整齊，是**每一個量到的數字都只在某組設定下成立**。
銳利度指標的斜率隨色彩模式變（Off 讓所需擺動加倍）、雜訊底線隨 ISO 變、
可用的取樣率隨快門變、景深隨光圈變。換一組設定重跑，數字對不起來，
而如果沒記下當時是什麼設定，就分不出是改動造成的還是設定造成的。

這是使用者實際拍片用的那組，不是為了好看挑的。

    .venv/bin/python focus_ai/profile.py          # 檢查目前是否符合
    .venv/bin/python focus_ai/profile.py --apply  # 套用
"""
import sys

from client import request

PROFILE = {
    "capture_mode": 2,          # CINE
    "record_format": 1,         # CinemaDNG
    "movie_resolution": 1,
    "frame_rate": 29.97,
    "exposure_mode": "Manual",
    "aperture": 2.0,
    "shutter_speed": 1 / 60,    # 30p 下的 180° —— 也剛好是取樣率最高的選擇
    "iso": 100,
    "iso_auto": "Manual",
    "white_balance": "ColorTemp",
    "color_temp": 5500,
    "color_mode": "Off",
}

#: 相機讀回來跟寫進去不會完全相等的欄位。
#: frame_rate 存成有理數，29.97 讀回 30.0；shutter_speed 同理。
TOLERANT = {"frame_rate": 0.01, "shutter_speed": 0.02}


def check():
    now = request("GET", "/api/settings").get("settings", {})
    bad = []
    for k, want in PROFILE.items():
        got = now.get(k)
        tol = TOLERANT.get(k)
        if tol is not None and isinstance(got, (int, float)):
            ok = abs(got - want) / max(abs(want), 1e-9) < tol
        else:
            ok = str(got) == str(want)
        if not ok:
            bad.append((k, want, got))
    return bad, now


def main():
    if "--apply" in sys.argv:
        r = request("POST", "/api/settings", PROFILE)
        if r.get("rejected"):
            print("相機沒有接受：", r["rejected"])
    bad, now = check()
    for k in PROFILE:
        mark = "✗" if any(b[0] == k for b in bad) else " "
        print(f"  {mark} {k:<18} {now.get(k)}")
    if bad:
        print("\n不符：")
        for k, want, got in bad:
            print(f"    {k}: 期望 {want}，實際 {got}")
        return 1
    print("\n符合測試基準")
    return 0


if __name__ == "__main__":
    sys.exit(main())
