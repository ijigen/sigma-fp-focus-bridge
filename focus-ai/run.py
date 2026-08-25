"""跑起來。把兩個迴圈接在一起 —— **這支程式沒有邏輯，只有接線。**

    .venv/bin/python run.py --seconds 60
    .venv/bin/python run.py --seconds 60 --record data/take1
    .venv/bin/python run.py --no-sweep          # 只跟焦，絕不拉焦

## 兩個迴圈

    跟焦   30 Hz    幾何 → 位置 → 送出。看不見它在運作
    學習   偶爾     掃描 → 真值 → 更新模型。會拉焦，看得見

它們共用同一個影格迭代器：掃描期間跟焦暫停，因為那幾秒鐘鏡頭本來就在被掃描
驅動。掃完之後跟焦接手。

## 什麼時候掃，不由這裡決定

`budget.py` 回答「值不值得」，這裡只負責照做並回報結果。那個分工是刻意的 ——
這個專案量到的每一個失敗都是掃描預算的失敗，所以那個決定要住在一個有名字、
可以單獨測試的地方（`test_budget.py` 19 條）。
"""
from __future__ import annotations

import argparse
import pathlib
import sys
import time

import baseline
import client
import cues as cues_mod
from client import request
from focus import loop as loop_mod
from focus import record
from focus import sharpness
from focus.budget import Budget
from focus.model import Model
from focus.sources import Frame, LensDriver, LiveFrames
from focus.subject import Subject, from_cue
from focus.sweep import sweep

#: 多久量一次銳利度。每幀 6 ms，而它只餵給「變糊了嗎」這個判斷 —— 那是
#: 秒等級的事，不需要每幀。
SHARP_EVERY_S = 0.5
#: 多久問一次相機在不在錄影。
REC_EVERY_S = 1.0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seconds", type=float)
    ap.add_argument("--record", help="把這次執行錄下來（raw + 決策附加檔）")
    ap.add_argument("--fuse", action="store_true",
                    help="把臉框和人框按雜訊加權合併成一個尺寸（見 subject.CUE_NOISE）")
    ap.add_argument("--no-sweep", action="store_true",
                    help="絕不掃描 —— 只用現有的模型跟焦")
    ap.add_argument("--coords", default="distance",
                    choices=["distance", "position"])
    ap.add_argument("--auto-record", type=float, metavar="秒",
                    help="模型備好之後自己開錄影，錄這麼久再停。"
                         "**免得為了按錄影鍵走到相機前面** —— 那正好觸發"
                         "特寫失效，而且發生在 take 開始前")
    args = ap.parse_args()

    bad, settings = baseline.check(verbose=False)
    if bad:
        print(f"⚠️  相機不在標準設定上（{'、'.join(bad)}）")

    st = request("GET", "/api/status")
    lo, hi = st["focus_range"]
    focal = float((st.get("camera_status") or {}).get("lens_focal_mm") or 28.0)
    model = Model(lo, hi, focal, pathlib.Path.home() / ".sigma_fp_focus"
                  / f"curve_{focal:.0f}mm.json")
    print(model.progress())

    stream = client.FrameStream()
    while stream.latest is None:
        time.sleep(0.02)
    motion = client.Motion(float(request("GET", "/api/focus")["focus_position"]))
    driver = LensDriver(motion)
    frames = iter(LiveFrames(stream))
    subject = Subject(fuse=args.fuse)
    budget = Budget(model, lo, hi)
    predictor = loop_mod.predict_mod.Predictor(coords=args.coords)
    names = [c.name for c in cues_mod.DEFAULT_CUES]

    w = side = None
    if args.record:
        try:
            w = record.Writer(args.record, note="run.py")
        except FileExistsError as e:
            print(e)
            return 1
        w.meta(camera=settings, camera_off_standard={k: list(v)
                                                     for k, v in bad.items()},
               focus_range=[lo, hi], lens_mm=focal, mode="run")
        side = w.side("decide", by="focus.loop", coords=args.coords)

    t0 = time.time()
    sharp = None
    last_sharp = last_rec = 0.0
    recording = False
    rec_started = None
    ready_said = None
    say = 0.0

    def note(msg):
        nonlocal say
        if time.time() - say > 0.8:
            say = time.time()
            print(f"{time.time()-t0:6.1f}  {msg}")

    try:
        for frame in frames:
            if args.seconds and time.time() - t0 > args.seconds:
                break
            if frame is None:
                continue
            obs = {k: from_cue(v) for k, v in
                   cues_mod.measure_all(cues_mod.DEFAULT_CUES, frame.jpeg,
                                        frame.t).items()}
            obs = {k: obs.get(k) for k in names}

            d = loop_mod.step(frame, obs, subject, model, predictor, driver)
            if w is not None:
                w.frame({"t": frame.t, "seq": frame.seq, "pos": frame.pos,
                         "pos_age_ms": frame.pos_age_ms}, frame.jpeg)
                if side is not None:
                    loop_mod.decide_writer(side)(
                        type(d)(**{**d.__dict__, "i": w.n_frames - 1}))
            if d.sent:
                note(f"跟焦 → {d.want:.0f}（{subject.source} "
                     f"{subject.size_px:.0f}px）")

            now = time.time()
            if subject.visible and now - last_sharp > SHARP_EVERY_S:
                last_sharp = now
                sharp = sharpness.measure(frame.jpeg, subject.focus_box)
            # 自己開錄影：模型備好就開，時間到就停
            if args.auto_record and not recording and rec_started is None:
                if budget.ready_to_record()[0]:
                    request("POST", "/api/record/start")
                    rec_started = now
            elif (args.auto_record and rec_started
                  and now - rec_started > args.auto_record):
                request("POST", "/api/record/stop")
                rec_started = -1e18          # 只做一次
            if now - last_rec > REC_EVERY_S:
                last_rec = now
                try:
                    was = recording
                    recording = bool(request("GET", "/api/status")
                                     .get("recording"))
                    if recording != was:
                        # 明確印出來 —— 不然看不出它有沒有反應
                        print(f"{time.time()-t0:6.1f}  ══ "
                              + ("開始錄影：只跟焦，不再建模型 ══"
                                 if recording else
                                 "停止錄影：恢復建模型 ══"), flush=True)
                    if not recording:
                        good_now, msg = budget.ready_to_record()
                        if good_now != ready_said:
                            ready_said = good_now
                            print(f"{time.time()-t0:6.1f}  {msg}", flush=True)
                except Exception:
                    pass

            if args.no_sweep:
                continue
            plan = budget.consider(frame.t, subject, geom=d.geom, sharp=sharp,
                                   recording=recording,
                                   kind=subject.focus_kind)
            if plan is None:
                continue

            # ── 掃描 ──────────────────────────────────────────────────
            # **量的是「該清楚的區域」，不是追蹤的框** —— 近距離會是眼睛
            box, size_before = subject.focus_box, subject.size_px
            # 學習要的是**參考線索直接量到**的那個，不是合併值
            ref_before = subject.size_ref
            note(f"掃描：{plan.why}（±{plan.half:.0f}，"
                 f"{'雙向' if plan.both_ways else '單向'}）")
            if w is not None:
                w.event("sweep_start", why=plan.why, centre=round(plan.centre),
                        half=round(plan.half), both_ways=plan.both_ways)
            r = sweep(frames, driver, box, plan.centre - plan.half,
                      plan.centre + plan.half, rate=plan.rate,
                      both_ways=plan.both_ways, lo=lo, hi=hi)
            if w is not None:
                w.event("sweep_end", **{k: (round(v, 3) if isinstance(v, float)
                                            else v) for k, v in r.items()})

            # 掃完重量一次大小 —— 人在那幾秒裡動了的話配對是錯的
            size_after = None
            for _ in range(30):
                f2 = next(frames, None)
                if f2 is None or f2.jpeg is None:
                    continue
                o2 = {k: from_cue(v) for k, v in cues_mod.measure_all(
                    cues_mod.DEFAULT_CUES, f2.jpeg, f2.t).items()}
                subject.update(f2.t, {k: o2.get(k) for k in names})
                if subject.visible and subject.size_ref:
                    size_after = subject.size_px
                    break
            sharp_after = (sharpness.measure(f2.jpeg, subject.focus_box)
                           if size_after and f2 is not None else None)

            if w is not None:
                # 掃描期間主迴圈不跑，那些幀是**我們沒要**，不是掉的。
                # 不分開的話 45 秒的執行會報「掉 397 幀 / 19.3 fps」，而
                # 非掃描期間的影格間隔中位其實是 33 ms —— 相機的滿速。
                w.resync()
            good, learnable, why = budget.done(
                frame.t, plan, r, size_before=size_before,
                size_after=size_after, sharp_after=sharp_after,
                kind=subject.focus_kind)
            if good:
                driver.go(time.time(), r["pos"])
                # **只從掃描確認的位置、而且只從直接量到的大小學。**
                # `learnable` 比 `good` 嚴 —— 見 budget.done。
                # **學習只能用參考線索直接量到的大小。** 合併之後的 size_px
                # 是推算的（見 subject._fuse），拿去學會把兩個線索的比例誤差
                # 寫進曲線裡，一輩子錯。
                if learnable and ref_before:
                    model.learn_from_sweep(ref_before, r["pos"])
                note(f"  → {r['pos']:.0f}（對比 {r['span']:.1f}×）"
                     + (f"  學：{len(model.pairs_size)} 組"
                        if learnable else f"  {why}"))
            else:
                note(f"  → {why}")
            predictor = loop_mod.predict_mod.Predictor(coords=args.coords)
    except KeyboardInterrupt:
        print("\n中斷")
    finally:
        print(f"\n{budget.status()}")
        print(model.progress())
        if side is not None:
            side.close()
        if w is not None:
            print(w.summary)
            w.close()
        stream.close()
        motion.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
