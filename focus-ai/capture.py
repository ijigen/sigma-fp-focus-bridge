"""錄素材。之後所有離線實驗都吃這個。

    .venv/bin/python capture.py track --seconds 60 --name walk-close
    .venv/bin/python capture.py sweep --name sweep-dark
    .venv/bin/python capture.py sweep --steps 40 --name poster
    .venv/bin/python capture.py show data/walk-close

## 三個模式

**track** —— 不動馬達，只錄。給離線重放、預測座標系 A/B、延遲交叉相關、
因果判別用。人在鏡頭前正常走動就好。

**sweep（連續，預設）** —— 雙向掃過整個行程，一趟約 2.2 秒。給銳利度算子的
測試台用：同一張臉、只有焦點不同的幾十張畫面。

雙向是為了**讓延遲可以從資料本身解出來**：同一個位置一來一回各經過一次，
表觀峰值對稱偏移，差的一半就是延遲。單向的話位置標籤要靠一個我們還不確定
的常數（DESIGN 第十九節：135 / 193 / 240 三個數字對不起來）。

**sweep --steps N** —— 一格一格移動、等到位再拍。位置是**精確**的，不需要
去延遲 —— 代價是慢得多（40 格約 16 秒），所以只適合海報那種不會動的東西。

它的價值不只是資料集：**它是連續掃描去延遲的驗收標準**。同一張海報用兩種
方式各錄一次，兩條銳利度曲線的峰應該落在同一個位置。對不上就是去延遲錯了。

## 這支程式不做判斷

錄下來的只有觀察，沒有決策 —— 因為決策是版本專屬的（見 focus/record.py）。
銳利度也不算，那正是要換掉的東西。
"""
from __future__ import annotations

import argparse
import pathlib
import subprocess
import sys
import time

import baseline
import methods
from client import FrameStream, Motion, request
from focus import record

#: 連續掃描的速度。慢一點取樣密一點，但主體要靜止更久。
#: 5000 單位/秒 掃完 11128 的行程約 2.2 秒，30 fps 下約 66 個樣本。
SWEEP_RATE = 5000.0
#: 掃描時每秒送幾個位置。**必須節流。**
#: 實測不節流時一秒送 499 筆，而相機接受約 8.7 筆 —— 鏡頭只走完一半行程，
#: 而在那之前的每一次 refine 測量都是在測一段從未走完的行程。
COMMAND_HZ = 20.0
#: 分段掃描的等待條件：**等鏡頭停好夠久，不是死等一個固定秒數。**
#:
#: `pos_age_ms` 實測是「位置上次改變到現在多久」——鏡頭三小時沒動時它是
#: 1064 萬，分段掃描（等 0.45 秒）時是 460，連續掃描時是 24。所以它直接就是
#: 一個到位計時器。
#:
#: 要等的是「到位之後又過了一個影像年齡」，不然拍到的還是移動途中的畫面。
#: 影像年齡實測 0.24 秒，加一點餘裕。大步等久、小步等短，自己適應。
SETTLE_AGE_MS = 300.0
#: 等到不耐煩就放棄這一格 —— 相機沒回報位置變化的話會永遠等下去。
SETTLE_MAX_S = 1.2


def _open_stream():
    s = FrameStream()
    t0 = time.time()
    while s.latest is None and time.time() - t0 < 5:
        time.sleep(0.02)
    if s.latest is None:
        s.close()
        raise SystemExit("拿不到影格 —— bridge 有開嗎？相機有連嗎？")
    return s


#: 開錄前要主體穩定多久。太短會在你還在挪位置時就開始，太長很煩。
READY_STILL_S = 1.5
#: 「穩定」的判準：這麼多幀之間，臉寬和框心的變化。
READY_W_REL, READY_PX = 0.10, 40.0
#: 偵測斷多久才算主體不見了。實測偵測空檔中位 220 ms，暗處更頻繁。
READY_GAP_S = 0.8
#: 等不到就放棄，免得無限等下去。
READY_TIMEOUT_S = 90.0


def speak(text):
    """講出來。**使用者看不到終端機的輸出** —— 他在鏡頭前面。

    這是一個人自拍的工具，而所有引導（再靠近一點、就位了、開始）都發生在
    他背對螢幕的時候。印在終端機上等於沒有。
    """
    try:
        subprocess.Popen(["say", "-r", "220", text],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def preflight(stream, countdown=3, wait=True, motion=None, model=None,
              target_px=None, tol=0.08, voice=True):
    """等主體就位並穩定，然後倒數。

    **不要用「我按下指令」當開始的時機。** 使用者要先讀到訊息、再就位、再
    定住，而那全部發生在指令送出之後 —— 實測結果是前七秒的資料全部報廢，
    連續三次。倒數三秒解決不了這件事，因為倒數也是從指令送出開始算的。

    所以改成程式自己等：看到臉、而且臉夠穩定夠久了，才開始倒數。時機由
    主體決定，不由我決定。

    **等待期間要先把焦點對到主體身上。** 踩過：鏡頭停在上一次掃描結束的位置
    （行程盡頭），主體整個是糊的，而糊掉的臉偵測器估出來的寬度本來就抖 8–12%
    —— 於是「穩定」永遠不成立，等了 90 秒逾時。**拿一個在最不準的條件下量到
    的東西當閘門，閘門就永遠不會開。**

    **這裡 import 偵測器是刻意的例外，而且只能印到主控台** —— 分離的規則是
    「錄下來的內容不能取決於演算法」，印給人看不會改變 log.jsonl 一個位元組。
    對焦到主體身上只改變掃描的起點，而掃描本來就走完整個行程。
    """
    import cues as cues_mod          # 只給人看，不進紀錄

    if wait:
        print("    等你就位 —— 面向鏡頭、坐好不要動就會自己開始", flush=True)
        t0 = time.time()
        hist = []                  # (時間, 臉寬, cx, cy)
        last_face = 0.0
        said = 0.0
        n_seen = n_try = 0
        while time.time() - t0 < READY_TIMEOUT_S:
            got = stream.latest
            if got is None:
                time.sleep(0.05)
                continue
            obs = cues_mod.measure_all(cues_mod.DEFAULT_CUES, got[1], time.time())
            f = obs.get("face")
            now = time.time()
            n_try += 1
            if f is None or not f.size_px:
                # **偵測斷一下不要清空窗口。** 實測空檔中位只有 220 ms，
                # 而暗處更頻繁 —— 一斷就清空的話窗口永遠湊不滿，閘門是我
                # 自己關上的。只有真的一段時間都沒有才算主體不見了。
                if now - last_face > READY_GAP_S:
                    hist.clear()
                if now - said > 5.0:
                    said = now
                    print(f"      還沒看到臉（{n_seen}/{n_try} 幀有臉）",
                          flush=True)
                time.sleep(0.08)
                continue
            n_seen += 1
            last_face = now
            # 有目標距離的話，先引導到位再談穩不穩 —— 不然使用者只能靠猜
            if target_px and abs(f.size_px - target_px) / target_px > tol:
                hist.clear()
                if now - said > 2.0:
                    said = now
                    way = "再靠近一點" if f.size_px < target_px else "再退後一點"
                    print(f"      臉寬 {f.size_px:.0f} px，目標 "
                          f"{target_px*(1-tol):.0f}–{target_px*(1+tol):.0f}"
                          f" —— {way}", flush=True)
                    if voice:
                        speak(way)
                time.sleep(0.05)
                continue

            if motion is not None and model is not None:
                want = model.position(f.size_px)     # 先對到身上再判斷穩不穩
                if want is not None:
                    motion.go(want)
            hist.append((now, f.size_px, f.box["cx"], f.box["cy"]))
            # 保留窗要比要求的跨度長，不然跨度永遠達不到門檻。
            # 踩過：兩者都用 READY_STILL_S，於是過濾後的跨度嚴格小於門檻，
            # 閘門在數學上不可能開 —— 而症狀看起來像「一直找不到臉」，
            # 實際上偵測率是 83%。
            hist = [h for h in hist if now - h[0] <= READY_STILL_S * 2]
            if len(hist) < 4 or hist[-1][0] - hist[0][0] < READY_STILL_S:
                time.sleep(0.05)
                continue
            w = [h[1] for h in hist]
            spread_w = (max(w) - min(w)) / max(sum(w) / len(w), 1e-6)
            spread_px = max(max(abs(a_[2] - b_[2]), abs(a_[3] - b_[3]))
                            for a_ in hist for b_ in hist)
            if spread_w <= READY_W_REL and spread_px <= READY_PX:
                print(f"      就位：臉寬 {f.size_px:.0f} px，"
                      f"中心 ({f.box['cx']:.0f}, {f.box['cy']:.0f})，"
                      f"偵測率 {n_seen/max(n_try,1)*100:.0f}%", flush=True)
                if voice:
                    speak("就位，不要動")
                break
            if now - said > 3.0:
                said = now
                print(f"      看到了，還在動（{len(hist)} 幀：寬差 "
                      f"{spread_w*100:.0f}%、位移 {spread_px:.0f} px）",
                      flush=True)
            time.sleep(0.05)
        else:
            print(f"    ⚠️  等不到穩定的臉（偵測率 "
                  f"{n_seen/max(n_try,1)*100:.0f}%）—— 還是開始錄", flush=True)

    for i in range(countdown, 0, -1):
        print(f"    {i}...", flush=True)
        time.sleep(1.0)
    print("    開始 —— 盯著一個點不要動", flush=True)
    if voice:
        speak("開始")


def _start(args, w, extra=None):
    """讀相機狀態寫進 meta。**設定不對的量測是在回答另一個問題。**"""
    bad, got = baseline.check(verbose=False)
    st = request("GET", "/api/status")
    lo, hi = st["focus_range"]
    focal = float((st.get("camera_status") or {}).get("lens_focal_mm") or 28.0)
    # **方法版號也記進去** —— git 短碼只說「什麼時候錄的」，不說「什麼變了」。
    # `methods.py --data` 靠這個告訴你哪些素材該重算。
    w.meta(camera=got, camera_off_standard={k: list(v) for k, v in bad.items()},
           focus_range=[lo, hi], lens_mm=focal, mode=args.mode,
           methods=methods.versions(), **(extra or {}))
    if bad:
        print(f"⚠️  相機不在標準設定上（{'、'.join(bad)}）—— 記下來了，"
              f"但這批資料只能跟同樣設定的比")
    print(f"行程 {lo}–{hi}   鏡頭 {focal:.0f}mm   ISO {got.get('iso')}")
    return lo, hi


def cmd_track(args):
    """只錄，不動馬達。"""
    stream = _open_stream()
    w = record.Writer(args.out, note=args.note, frames=not args.no_frames)
    try:
        _start(args, w)
        print(f"錄 {args.seconds:.0f} 秒 —— 正常走動就好。Ctrl-C 提早結束")
        t0 = time.time()
        last = 0.0
        while time.time() - t0 < args.seconds:
            got = stream.take()
            if got is None:
                time.sleep(0.002)
                continue
            meta, jpeg = got
            w.frame(meta, jpeg)
            if time.time() - last > 2.0:
                last = time.time()
                print(f"  {time.time()-t0:5.1f}s  {w.n_frames} 幀"
                      + (f"（掉 {w.dropped}）" if w.dropped else ""))
    except KeyboardInterrupt:
        print("\n中斷")
    finally:
        print(w.summary)
        w.close()
        stream.close()
    return 0


def cmd_sweep(args):
    """掃過行程並錄下來。**這會拉焦，看得見也聽得見。**"""
    stream = _open_stream()
    w = record.Writer(args.out, note=args.note, frames=not args.no_frames)
    motion = None
    try:
        lo, hi = _start(args, w, extra={"steps": args.steps,
                                        "rate": None if args.steps else SWEEP_RATE})
        focal = float(w and 28.0) if False else float(
            (request("GET", "/api/status").get("camera_status") or {})
            .get("lens_focal_mm") or 28.0)
        lo, hi = lo + 60, hi - 60          # 別頂到行程盡頭
        # 細掃：粗掃找到峰之後，在峰附近密集取樣。
        # 峰的半高全寬實測 671 單位，而全行程 20 格的間隔是 556 —— 只有一個
        # 樣本跨過峰，拋物線擬不出來。要擬得準就得在峰附近加密。
        if args.lo is not None:
            lo = max(lo, args.lo)
        if args.hi is not None:
            hi = min(hi, args.hi)
        if hi - lo < 100:
            raise SystemExit(f"範圍太窄：{lo:.0f}–{hi:.0f}")
        here = float(request("GET", "/api/focus")["focus_position"])
        motion = Motion(here)
        if not args.no_countdown:
            from focus.model import Model      # 只為了把焦點對到主體身上
            preflight(stream, wait=not args.no_wait, motion=motion,
                      model=Model(lo, hi, focal,
                                  pathlib.Path.home() / ".sigma_fp_focus"
                                  / f"curve_{focal:.0f}mm.json"))

        def grab():
            got = stream.take()
            if got is None:
                return False
            w.frame(*got)
            return True

        def settle(target):
            """等鏡頭到位並停穩一個影像年齡。回傳實際等了多久。"""
            t0 = time.time()
            while time.time() - t0 < SETTLE_MAX_S:
                got = stream.latest
                if got and (got[0].get("pos_age_ms") or 0) >= SETTLE_AGE_MS \
                        and abs((got[0].get("pos") or -1) - target) <= 2:
                    break
                time.sleep(0.01)
            stream.take()                  # 丟掉可能還在途中的那張
            return time.time() - t0

        if args.steps:
            # 來回各一趟：同樣的位置上去一次、下來一次。**兩趟對不起來就是
            # 主體動了** —— 那是唯一能證明資料乾淨的對照，而且免費。
            grid = [lo + (hi - lo) * i / (args.steps - 1)
                    for i in range(args.steps)]
            if args.both:
                grid = grid + grid[::-1]
            n_steps = len(grid)
            print(f"分段掃描 {n_steps} 格 —— 位置精確。"
                  f"**主體請盯著一個點，不要轉頭**")
            w.event("sweep_start", kind="stepped", n=n_steps,
                    both_ways=bool(args.both))
            for i, p in enumerate(grid):
                motion.go(p)
                w.cmd(p, "go")
                settle(p)
                w.resync()                 # 等待期間跳過的幀不算掉幀
                deadline = time.time() + 0.5
                while time.time() < deadline and not grab():
                    time.sleep(0.005)
                if i % 5 == 0:
                    print(f"  {i+1}/{n_steps}   位置 {p:.0f}")
            w.event("sweep_end")
        else:
            print(f"雙向連續掃描 —— 約 {2*(hi-lo)/SWEEP_RATE:.1f} 秒。"
                  f"主體請保持不動")
            w.event("sweep_start", kind="continuous", rate=SWEEP_RATE)
            for a, b in ((lo, hi), (hi, lo)):
                motion.jump(a)
                w.cmd(a, "jump")
                time.sleep(0.9)            # 等它真的到起點再開始
                stream.take()
                w.resync()
                t0, span = time.time(), abs(b - a)
                nxt = 0.0
                while True:
                    el = time.time() - t0
                    done = el * SWEEP_RATE
                    if done >= span:
                        break
                    p = a + (1 if b > a else -1) * done
                    if time.time() >= nxt:
                        nxt = time.time() + 1.0 / COMMAND_HZ
                        motion.drive(p)
                        w.cmd(p, "drive")
                    grab()
                    time.sleep(0.002)
                print(f"  {a:.0f} → {b:.0f}   {w.n_frames} 幀")
            w.event("sweep_end")
    except KeyboardInterrupt:
        print("\n中斷")
    finally:
        print(w.summary)
        w.close()
        stream.close()
        if motion is not None:
            motion.close()
    return 0


def cmd_show(args):
    for p in args.paths:
        try:
            print(record.Reader(p).describe(), "\n")
        except Exception as e:
            print(f"{p}: {e}\n")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="mode", required=True)

    def common(p):
        p.add_argument("--name", help="放到 data/<名字>/")
        p.add_argument("--out", help="完整路徑，蓋過 --name")
        p.add_argument("--note", help="備註 —— 光線、主體、距離，寫下來")
        p.add_argument("--no-frames", action="store_true",
                       help="只存 metadata（小很多，但不能重跑偵測器）")

    t = sub.add_parser("track", help="只錄，不動馬達")
    t.add_argument("--seconds", type=float, default=60.0)
    common(t)

    s = sub.add_parser("sweep", help="掃過行程並錄下來（會拉焦）")
    s.add_argument("--steps", type=int,
                   help="分段掃描的格數。給不會動的東西用，位置精確")
    s.add_argument("--lo", type=float, help="只掃這個範圍（細掃用）")
    s.add_argument("--hi", type=float)
    s.add_argument("--both", action="store_true",
                   help="分段掃描來回各一趟 —— 兩趟對不起來就是主體動了")
    s.add_argument("--no-countdown", action="store_true",
                   help="不要先看一眼也不要倒數")
    s.add_argument("--no-wait", action="store_true",
                   help="不要等主體就位（拍靜物時用）")
    common(s)

    sh = sub.add_parser("show", help="看一份錄影的摘要")
    sh.add_argument("paths", nargs="+")

    args = ap.parse_args()
    if args.mode == "show":
        return cmd_show(args)

    if not args.out:
        if not args.name:
            args.name = f"{args.mode}-{time.strftime('%m%d-%H%M%S')}"
        args.out = str(pathlib.Path("data") / args.name)
    if pathlib.Path(args.out, "log.jsonl").exists():
        raise SystemExit(f"{args.out} 已經有東西了 —— 換個 --name")
    return cmd_track(args) if args.mode == "track" else cmd_sweep(args)


if __name__ == "__main__":
    sys.exit(main())
