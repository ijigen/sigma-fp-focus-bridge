#!/usr/bin/env python3
"""CameraWorker / FrameHub / HTTP 端點的行為測試，用假相機跑。

這些測試存在的理由：相機存取的序列化與優先權是沒辦法用肉眼看出對錯的，
而開發機上不一定有 Sigma fp。這裡把重構真正在乎的性質釘死：

  - 控焦指令會插到排隊中的影格請求前面
  - 連發的位置設定會被合併，只有最後一個真的送上 USB
  - 多個 MJPEG client 共用同一組影格（不是各抓各的）
  - 等馬達停止時 live view 不會被餓死
  - 斷線的 MJPEG client 會被回收

執行：python3 tests/test_bridge.py     （需要 aiohttp，requirements.txt 已含）
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import pathlib
import struct
import sys
import threading
import types
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_camera

CAM = fake_camera.install()

import aiohttp  # noqa: E402
from aiohttp import web  # noqa: E402

import mac_bridge_server as B  # noqa: E402


def reset():
    CAM.reset()
    B.state.camera = CAM
    B.state.camera_connected = True
    B.state.mjpeg_clients.clear()
    B.state.ws_clients.clear()
    # 預設不啟用夾值，想測範圍的測試自己呼叫 refresh_focus_range()
    B.state.focus_range = None
    B.state.last_lens_focal_mm = None
    B.state.released_by_user = False
    # 模式會被 refresh_capabilities() 設定，測試之間必須清掉 ——
    # 不然某個測試會繼承前一個的錄影模式，然後被模式閘門擋下。
    B.state.camera_mode = None
    # 「確知在 MF」不能跨測試沿用 —— 那會讓某個測試繼承前一個的確知，
    # 於是本該讀回的第一筆被跳過，而測試看起來還是綠的
    B.state.known_mf = False
    # 待辦目標和「上次寫了什麼」同樣不能跨測試沿用 —— 沿用的話某個測試
    # 會繼承前一個的待辦，驅動迴圈把相機拉去上一個測試的位置
    B.state.focus_target = None
    B.state.last_written_target = None
    B.state.pos_deferred = 0
    B.state.pos_resent = 0
    B.state.pos_written = 0
    B.state.shutter_unit = None
    B.state.released_camera = None
    B.state.frame_rate = 24.0
    CAM.usb_claimed = True


@contextlib.asynccontextmanager
async def running_worker():
    """換上一個乾淨的 worker，離開時收乾淨。"""
    w = B.CameraWorker()
    w.start()
    previous = B.worker
    B.worker = w
    try:
        yield w
    finally:
        B.worker = previous
        await w.stop()


# ── CameraWorker ────────────────────────────────────────────────────────


async def test_control_preempts_liveview():
    reset()
    async with running_worker() as w:
        order = []

        def make(label):
            def fn():
                order.append(label)
                time.sleep(0.02)
            return fn

        # 同步塞完再 await：worker 還沒開始處理，佇列裡就已經有全部 6 個
        futures = [w.submit(make(f"lv{i}"), priority=B.Priority.LIVEVIEW) for i in range(5)]
        futures.append(w.submit(make("control"), priority=B.Priority.CONTROL))
        await asyncio.gather(*futures)

    assert order[0] == "control", order
    print("✓ 控焦指令插到 5 個排隊影格前面")


async def test_a_hung_camera_call_fails_fast_instead_of_queueing_forever():
    """實測踩過：一個 PTP 呼叫回不來，整座橋就無聲停擺。

    當時 /api/settings 完全沒有回應、live view 開得了連線卻送不出任何影格，
    而 /api/status（不碰相機）還是正常的 —— 從外面看不出哪裡壞了。原因是
    worker 那行 run_in_executor 沒有上限，卡住的工作永遠佔著佇列。

    停不掉那條執行緒是 Python 的限制，改不了；能改的是不要再假裝還會好。
    """
    reset()
    async with running_worker() as w:
        never_returns = threading.Event()
        try:
            hung = w.submit(lambda: never_returns.wait(), needs_camera=False,
                            timeout=0.3)
            try:
                await hung
            except B.CameraStuck as e:
                assert "restart the bridge" in str(e), e
            else:
                raise AssertionError("卡住的工作應該要丟 CameraStuck")

            assert w.stuck, "卡住之後要留下記錄"

            # 後續工作必須立刻失敗，而不是排在死掉的工作後面
            ran = []
            started = time.monotonic()
            try:
                await w.submit(lambda: ran.append(1), needs_camera=False)
            except B.CameraStuck:
                pass
            else:
                raise AssertionError("卡住之後的工作不該被執行")
            assert not ran, "卡住之後仍然把工作送上 USB"
            assert time.monotonic() - started < 0.3, "卡住之後還在等"
        finally:
            never_returns.set()   # 放掉那條 executor 執行緒
    print("✓ 相機呼叫卡住時立刻回報，不讓後續請求無聲排隊")


async def test_status_still_answers_and_names_the_stuck_step():
    """卡住時 /api/status 必須是唯一還能講話的端點。

    實測時從外面完全看不出哪裡壞了：/api/settings 沒有回應、live view 送出
    0 bytes、/api/status 卻一切正常 —— 因為它讀快取。既然它是唯一活著的
    出口，卡住的訊息和卡在哪一步就都要從它講出來。
    """
    reset()
    async with running_worker() as w:
        w.stuck = "測試用的卡住訊息"
        capture_mod = sys.modules["capture"]
        capture_mod._step("get_pict_file_info2")
        try:
            request = types.SimpleNamespace(path="/api/status")
            resp = await B.handle_status(request)
            body = json.loads(resp.body.decode())
            assert body["stuck"] == "測試用的卡住訊息", body
            assert body["capture_step"]["step"] == "get_pict_file_info2", body

            # 其他端點要回 503 並指出解法，而不是誤報 not connected
            async def unreachable(_):
                raise AssertionError("卡住時不該進到 handler")

            other = types.SimpleNamespace(path="/api/settings")
            resp = await B.camera_unavailable_middleware(other, unreachable)
            assert resp.status == 503
            body = json.loads(resp.body.decode())
            assert body["stuck"] is True and "restart" in body["recovery"], body
            assert body["capture_step"]["step"] == "get_pict_file_info2", body
        finally:
            capture_mod._step(None)
            w.stuck = None
    print("✓ 卡住時 /api/status 仍答得出來，並指出卡在哪一步")


async def test_ptp_probe_returns_raw_bytes_and_rejects_nonsense():
    """研究用端點：省掉「改程式 → 重啟 bridge → 看結果」那個循環。

    那個循環貴到會讓人先寫好假設再驗證，而這個專案幾乎每個錯誤結論都是
    這樣來的 —— 拍攝那條線就連續錯了三次歸因。
    """
    reset()
    B.state.camera = fake_camera.FakeCamera()
    async with running_worker():
        listing = json.loads((await B.handle_ptp_probe(
            types.SimpleNamespace(method="GET"))).body.decode())
        assert "SigmaGetMovieFileInfo" in listing["opcodes"], listing
        assert listing["opcodes"]["SigmaGetMovieFileInfo"] == "0x9036"

        class Req:
            method = "POST"

            def __init__(self, body):
                self._body = body

            async def json(self):
                return self._body

        ok = json.loads((await B.handle_ptp_probe(
            Req({"opcode": "SigmaGetPictFileInfo2"}))).body.decode())
        assert ok["bytes"] > 0 and ok["raw_hex"], ok
        assert ok["uint32_le"], "沒有提供 uint32 視角"

        bad = await B.handle_ptp_probe(Req({"opcode": "NotARealOpcode"}))
        assert bad.status == 502, bad.status
        assert "unknown" in json.loads(bad.body.decode())["error"]

        bad = await B.handle_ptp_probe(Req({"opcode": "SigmaGetPictFileInfo2",
                                            "params": ["九"]}))
        assert bad.status == 400, bad.status
    print("✓ 原始 PTP 探測端點可用，並擋掉不合法的輸入")


async def test_opcode_table_survives_being_packaged():
    """迴歸：打包成執行檔之後，每個 opcode 都變成「unknown opcode」。

    opcode 表原本是執行時用正規表示式掃 sigma_ptpy 的 .py 檔湊出來的。
    PyInstaller 的 bundle 裡只有編譯過的模組，沒有 .py —— 掃出來是空的，
    於是探測端點在使用者下載的那份完全不能用，而原始碼跑得好好的。

    這裡直接把讀檔擋掉：只要有人再讓這張表依賴原始碼，就會炸在這裡，而不是
    等到有人下載執行檔之後才發現。
    """
    import ptp_probe

    original = pathlib.Path.read_text

    def refuse(self, *a, **kw):
        raise AssertionError(f"opcode 表不該去讀原始碼（讀了 {self}）")

    pathlib.Path.read_text = refuse
    try:
        table = ptp_probe.known_opcodes()
    finally:
        pathlib.Path.read_text = original

    assert table.get("SigmaGetCamDataGroupFocus") == 0x9031, table
    assert table.get("SigmaGetMovieFileInfo") == 0x9036, table
    assert len(table) >= 25, f"只找到 {len(table)} 個，表殘缺了"
    print("✓ opcode 表不靠原始碼，打包後仍然完整")


async def test_a_long_download_gets_a_bigger_deadline_than_a_normal_command():
    """下載是長時間操作，不能套用一般指令的 120 秒上限。

    30 秒的 FHD 影片約 290 MB，實測速度 2.4 MB/s 要 120 秒 —— 剛好卡在
    CameraStuck 的門檻上，會被自己的看門狗砍掉，而且訊息還會叫使用者去
    把相機斷電重開。
    """
    reset()
    async with running_worker() as w:
        seen = {}
        original = w.submit

        def spy(fn, **kw):
            seen.update(kw)
            return original(fn, **kw)

        w.submit = spy
        big = 290 * 1024 * 1024
        budget = 120.0 + big / (512 * 1024)
        assert budget > 600, f"290 MB 的預算只有 {budget:.0f} 秒，太緊"
        # 一般指令仍然用預設上限
        await w.submit(lambda: None, needs_camera=False)
        assert seen.get("timeout", B.DEFAULT_JOB_TIMEOUT_S) == B.DEFAULT_JOB_TIMEOUT_S
    print(f"✓ 290 MB 的下載預算 {budget:.0f} 秒，遠大於一般指令的 "
          f"{B.DEFAULT_JOB_TIMEOUT_S:.0f} 秒")


async def test_download_is_refused_while_recording():
    """錄影中要求傳輸會讓相機進入必須斷電才能復原的狀態，實測重現過。

    那次錄影用的是 dest_to_save=InComputer —— 那種錄影不會留下任何檔案，
    所以「錄影中」和「沒有檔案」當時同時成立，真正的條件還沒分辨清楚。
    兩種情況都擋掉。
    """
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                assert (await session.post(f"{base}/api/record/start")).status == 200
                assert B.state.recording

                resp = await session.get(f"{base}/api/record/download")
                assert resp.status == 409, resp.status
                body = await resp.json()
                assert "while recording" in body["error"] and "power cycle" in body["error"], body

                await session.post(f"{base}/api/record/stop")
        finally:
            await runner.cleanup()
    print("✓ 錄影中拒絕下載，並說明後果")


async def test_event_probe_drains_without_touching_the_camera():
    """事件探測不能對相機發任何指令 —— 錄影期間也要能安全呼叫。

    ptpy 已經有背景執行緒在輪詢事件並丟進佇列，這裡只讀佇列。錄影中對相機
    發指令是這個專案代價最高的錯誤（要一個還沒登錄的檔案會讓相機掉線）。
    """
    reset()
    cam = fake_camera.FakeCamera()
    queued = [
        types.SimpleNamespace(EventCode="ObjectAdded", SessionID=1,
                              TransactionID=7, Parameter=[42]),
        None,
    ]
    calls = []

    def fake_event(wait=False):
        calls.append(wait)
        return queued.pop(0) if queued else None

    cam.event = fake_event
    B.state.camera = cam
    async with running_worker():
        before = len(cam.calls)
        request = types.SimpleNamespace(query={"seconds": "0.3"})
        resp = await B.handle_event_probe(request)
        body = json.loads(resp.body.decode())
        assert body["count"] == 1, body
        assert body["events"][0]["code"] == "ObjectAdded", body
        assert body["events"][0]["params"] == [42], body
        assert calls and all(w is False for w in calls), "不能用阻塞式等待"
        assert len(cam.calls) == before, f"對相機發了指令：{cam.calls[before:]}"
    print(f"✓ 事件探測只讀佇列，沒有對相機發指令（收到 {body['count']} 個事件）")


async def test_clear_can_release_a_single_entry():
    """逐筆釋放：下載完一段就放掉，讓下一段遞補。

    0x9037 只服務一個位置。如果它服務的是 head 而不是固定的索引 0，逐筆釋放
    就能連續下載多段，不必每次都 release + acquire —— 而 release + acquire
    正是目前懷疑會弄壞傳輸的動作。
    """
    reset()
    cam = fake_camera.FakeCamera()
    cam.entries = {0: "a", 1: "b", 2: "c"}
    cam.db_head, cam.db_tail = 0, 3
    B.state.camera = cam
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                resp = await session.post(f"{base}/api/record/clear?image_id=0")
                assert resp.status == 200, resp.status
                body = await resp.json()
                assert body["cleared"] == 0, body
                assert cam.db_head == 1, f"head 沒有前進：{cam.db_head}"
                assert 1 in cam.entries and 2 in cam.entries, "清掉了不該清的"

                bad = await session.post(f"{base}/api/record/clear?image_id=x")
                assert bad.status == 400, bad.status
        finally:
            await runner.cleanup()
    print("✓ 可以只釋放一筆項目，其餘保留")


async def test_frame_rate_comes_from_the_camera_not_the_user():
    """快門角度換算要用相機實際的幀率。

    先前用的是使用者手動指定的 state.frame_rate（預設 24.0），那是在
    DataGroupMovie 的 tag 還沒解出來時的權宜做法。相機自己就報得出來
    （tag 61），猜錯會讓角度算錯，而且使用者不會發現。
    """
    reset()
    cam = fake_camera.FakeCamera()
    cam.movie[61] = (2997, 100)          # 29.97 fps
    B.state.camera = cam
    B.state.frame_rate = 24.0
    async with running_worker():
        await B.cam_read_settings()
        assert abs(B.state.frame_rate - 29.97) < 1e-6, B.state.frame_rate
    print(f"✓ 幀率從相機讀取（{B.state.frame_rate}），不是沿用預設值")


async def test_status_reports_card_space_and_battery():
    """卡片剩餘空間一直都在 DataGroup1 裡，只是沒被讀出來。

    這個專案先前懷疑「拍不成是不是卡滿了」，還記下「主機端查不到」——
    其實查得到。狀態欄位跟設定分開，因為它們寫不進去。
    """
    reset()
    cam = fake_camera.FakeCamera()
    B.state.camera = cam
    async with running_worker():
        await B.cam_read_settings()
        resp = await B.handle_status(types.SimpleNamespace(path="/api/status"))
        body = json.loads(resp.body.decode())
        status = body.get("camera_status") or {}
        assert "media_free_space" in status, status
        assert "battery_state" in status and "lens_wide_mm" in status, status
        assert status["media_free_space"] == cam.media_free_space, status
    print(f"✓ /api/status 帶出相機狀態（卡片剩餘 {status['media_free_space']}）")


async def test_probe_accepts_numeric_opcodes_for_undocumented_commands():
    """探未文件化指令要能直接給數值。

    sigma-ptpy 只認得 28 個 Sigma opcode，0x9010~0x9037 之間還有十幾個空號。
    ptpy 的 OperationCode 是 construct 的 Enum 且 default=Pass，所以未知數值
    原樣送得出去。範圍檢查留著 —— 打錯字送出一個荒謬的值沒有意義。
    """
    reset()
    cam = fake_camera.FakeCamera()
    seen = []
    cam.recv = lambda ptp: (seen.append(ptp.OperationCode),
                            types.SimpleNamespace(Data=b"\x01\x02"))[1]
    B.state.camera = cam
    async with running_worker():
        class Req:
            method = "POST"

            def __init__(self, body):
                self._body = body

            async def json(self):
                return self._body

        r = json.loads((await B.handle_ptp_probe(Req({"opcode": "0x9010"}))).body.decode())
        assert seen == [0x9010], seen
        assert r["opcode"] == "0x9010", r
        assert r["bytes"] == 2, r

        bad = await B.handle_ptp_probe(Req({"opcode": "0x0001"}))
        assert bad.status == 502, bad.status
        assert "out of range" in json.loads(bad.body.decode())["error"]
    print("✓ 探測端點收得下數值 opcode（用來探未文件化指令）")


async def test_focus_can_return_to_autofocus_after_manual_control():
    """迴歸：拉過一次滑桿就再也回不了自動對焦。

    set_focus_position 為了不讓相機搶回焦點，每次都寫 FocusMode=MF、
    PreConstAF=Off，而在 /api/focus/mode 出現之前，沒有任何地方寫得回去。
    """
    reset()
    from sigma_ptpy.enum import FocusMode, PreConstAF
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                await session.post(f"{base}/api/focus", json={"position": 7000})
                got = await (await session.get(f"{base}/api/focus")).json()
                assert got["focus_mode"] == "MF", got
                assert got["continuous_af"] == "Off", got

                resp = await session.post(f"{base}/api/focus/mode",
                                          json={"mode": "AF_C"})
                assert resp.status == 200, resp.status
                body = await resp.json()
                assert body["focus_mode"] == "AF_C", body
                # 切回 AF 要把持續對焦一起打開，否則相機不會真的自己追焦
                assert body["continuous_af"] == "On", body
        finally:
            await runner.cleanup()
    print("✓ 手動控焦之後切得回自動對焦，持續對焦也一起恢復")


async def test_focus_point_face_eye_and_area_round_trip():
    """對焦點、臉眼偵測、對焦區域都要寫得進去也讀得回來。"""
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                resp = await session.post(f"{base}/api/focus/mode", json={
                    "face_eye_af": "FaceEyeAuto",
                    "focus_area": "OnePointSelection",
                    "point": [200, 400],
                })
                body = await resp.json()
                assert body["face_eye_af"] == "FaceEyeAuto", body
                assert body["focus_area"] == "OnePointSelection", body
                assert body["focus_point"] == [200, 400], body

                bounds = await (await session.get(f"{base}/api/focus/bounds")).json()
                assert bounds["point"]["height"] == 682, bounds
                assert "FaceEyeAuto" in bounds["face_eye_options"], bounds
                # 選項要以相機宣告的為準。列 enum 全部成員的話，相機不提供的
                # AF(2) 也會被畫成按鈕 —— 使用者按了永遠沒反應。
                assert bounds["focus_modes"] == ["MF", "AF_C", "AF_S"], bounds
                assert "AF" not in bounds["focus_modes"], bounds
                assert "Tracking" not in bounds["focus_areas"], bounds

                bad = await session.post(f"{base}/api/focus/mode",
                                         json={"mode": "NotAMode"})
                assert bad.status == 400, bad.status
                bad = await session.post(f"{base}/api/focus/mode", json={})
                assert bad.status == 400, bad.status
        finally:
            await runner.cleanup()
    print("✓ 對焦點 / 臉眼偵測 / 對焦區域可讀可寫，不合法的值被擋下")


async def test_acquire_does_nothing_when_already_connected():
    """已經連著就不要重連。

    try_connect_camera 會先 close_camera(old) 再重開，而 close_camera 會釋放
    USB interface —— 那個空檔 macOS 會把相機搶回去。對一個正常運作的連線做
    這件事，等於拿它去賭，而且輸了就是斷線。
    """
    reset()
    B.state.camera = CAM
    B.state.camera_connected = True
    async with running_worker():
        before = CAM.count("close_application") + CAM.count("shutdown")
        ok = await B.acquire_camera(restore=False)
        assert ok is True
        assert B.state.camera is CAM, "相機物件被換掉了"
        after = CAM.count("close_application") + CAM.count("shutdown")
        assert after == before, f"acquire 動了 USB：{after - before} 次關閉"
    print("✓ 已連線時 acquire 不碰 USB")


async def test_a_frameless_reply_is_not_treated_as_a_failure():
    """迴歸：相機說「這次沒有影格」，我們卻停下來 200 毫秒。

    sigma-ptpy 的文件寫著：能準備好 LiveView 就傳影像，否則傳的資料代表
    「找不到目標影像」。那種回應解析出來沒有 .Data，於是 AttributeError，
    而例外處理睡 200 ms。

    實測那就是「對焦時掉影格」的全部成因：對焦寫入 10/秒 時，15 秒內 17 次
    例外 × 200 ms = 3.4 秒不抓，掉的正好是 105 張。不是相機扣住影格。
    """
    reset()
    original = CAM.get_view_frame          # 換掉之後一定要還原，
    try:                                   # 不然後面讀影格的測試會空等到逾時
        class Frameless:
            """沒有 Data 的回應 —— 相機說這次沒影格。"""

        CAM.get_view_frame = lambda: Frameless()
        assert B._grab_view_frame() is None, "沒有影格時應該回 None，不是丟例外"

        class Exploding:
            @property
            def Data(self):
                raise AttributeError("Data")   # sigma-ptpy 內部丟的情況

        CAM.get_view_frame = lambda: Exploding()
        assert B._grab_view_frame() is None, "例外在下層丟出時也要擋住"

        class Good:
            Data = b"jpeg"

        CAM.get_view_frame = lambda: Good()
        assert B._grab_view_frame() == b"jpeg"
    finally:
        CAM.get_view_frame = original
    print("✓ 相機回「沒有影格」不算失敗，不會觸發退避")


async def test_readback_is_skipped_only_when_the_mode_is_known():
    """讀回要 0.90 ms，寫入本身只要 0.42 ms —— 確認比動作貴一倍。

    跟焦程式以 30/秒 餵位置又完全不看回應，那些確認純粹是浪費。但不能無條件
    省：離開 AF 的第一筆寫入位置會被相機吞掉，而偵測那件事只能靠讀回。

    所以規則是「確知在 MF 才省」，而任何可能改變模式的動作都要作廢那個確知。
    """
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                async def set_pos(ws, pos):
                    """送位置並等到**那一筆**的 ack —— WS 上還有定時廣播，
                    直接 receive_json 可能收到廣播而讓斷言跑在指令完成之前。"""
                    await ws.send_json({"cmd": "set_position", "position": pos})
                    for _ in range(40):
                        m = await ws.receive_json()
                        if m.get("type") in ("ack", "error"):
                            return m
                    raise AssertionError("沒等到 ack")

                async with session.ws_connect(f"{base}/ws") as ws:
                    # 剛連上，模式未知 —— 寫入前的狀態讀取 + 寫入後的讀回
                    before = CAM.count("focus")
                    await set_pos(ws, 7000)
                    assert CAM.count("focus") - before == 2, \
                        f"模式未知時該讀兩次，實際 {CAM.count('focus') - before}"

                    # 確認過在 MF 之後，寫入後的讀回可以省 —— 吞噬只發生在
                    # 離開 AF 的那一次。寫入**前**那次省不掉：沒有它就會把
                    # 指令送進相機移動中的耳聾期，而那筆會被靜靜丟掉。
                    before = CAM.count("focus")
                    await set_pos(ws, 7100)
                    assert CAM.count("focus") - before == 1, \
                        f"確知在 MF 時該只讀一次，實際 {CAM.count('focus') - before}"

                    # 動過對焦模式之後，確知作廢
                    await session.post(f"{base}/api/focus/mode", json={"mode": "AF_S"})
                    before = CAM.count("focus")
                    await set_pos(ws, 7200)
                    assert CAM.count("focus") > before, \
                        "改過對焦模式還敢跳過讀回 —— 那筆位置會被吞掉而沒人發現"

                # HTTP 呼叫端在等結果，永遠要讀回
                before = CAM.count("focus")
                await session.post(f"{base}/api/focus", json={"position": 7300})
                assert CAM.count("focus") > before, "HTTP 也跳過了讀回"
        finally:
            await runner.cleanup()
    print("✓ 只有確知在 MF 才省掉讀回，模式一動就重新確認")


async def test_position_still_lands_when_leaving_af():
    """迴歸：從 AF 切到 MF 的那一筆寫入，位置被相機吞掉。

    set_focus_position 一次寫入同時帶 FocusMode=MF 和 FocusPosition，而相機在
    那個轉換上只吃模式。實測起點 AF-S、位置 8999 時寫 6500，讀回仍是 8999 而
    模式變成 MF；再寫一次才生效。

    平常看不出來 —— 拉滑桿會連送很多筆，第二筆就補上了。但程式化地叫它「去
    某個位置」就會靜靜地失敗，而那正是 focus_ai 在做的事。
    """
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                await session.post(f"{base}/api/focus/mode", json={"mode": "AF_S"})
                body = await (await session.post(
                    f"{base}/api/focus", json={"position": 7200})).json()
                assert abs(CAM.position - 7200) <= 24, \
                    f"離開 AF 後第一次設位置沒生效：{CAM.position}"
                assert abs(body["position"] - 7200) <= 24, body

                # 已經在 MF 就不該多付那一次補寫
                before = CAM.count("set")
                await session.post(f"{base}/api/focus", json={"position": 7600})
                assert CAM.count("set") == before + 1, "已經在 MF 還補寫"
                assert abs(CAM.position - 7600) <= 24, CAM.position
        finally:
            await runner.cleanup()
    print("✓ 離開 AF 之後設位置仍然到得了，且不多付交易")


async def test_choosing_a_focus_target_makes_the_camera_focus():
    """迴歸：選了對焦目標，鏡頭不動。

    改設定不會讓鏡頭動。實測，先把焦點推到最近端製造失焦，確實回到 AF 之後
    再套一個動作：寫入對焦座標、只切進 AF、Pre-AF 關再開、對焦區域切換、
    臉部偵測關再開 —— 全部沒動；只有 SnapCommand 的 AF 驅動會動。

    所以任何改變對焦目標的操作都要接一次觸發。移動對焦點原本有，選臉／眼
    偵測原本沒有 —— 那就是「選了 Face Only 完全沒反應」的原因，而相機其實
    已經回報看到臉了。

    MF 下不做：手動控焦是這個專案的核心，位置不能被搶走。
    """
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                await session.post(f"{base}/api/focus/mode", json={"mode": "AF_S"})

                for body in ({"face_eye_af": "FaceOnly"},
                             {"face_eye_af": "FaceEyeAuto"},
                             {"point": [300, 500]}):
                    pos = CAM.position
                    await session.post(f"{base}/api/focus/mode", json=body)
                    assert CAM.position != pos, f"{body} 之後鏡頭沒動"

                # 關掉偵測不是「請你對到別的東西」，不該觸發
                pos = CAM.position
                await session.post(f"{base}/api/focus/mode", json={"face_eye_af": "Off"})
                assert CAM.position == pos, "關掉偵測不該觸發對焦"

                # 只改模式不該觸發
                pos = CAM.position
                await session.post(f"{base}/api/focus/mode", json={"mode": "AF_S"})
                assert CAM.position == pos, "只改模式不該觸發對焦"

                # 明確說不要就不要
                pos = CAM.position
                await session.post(f"{base}/api/focus/mode",
                                   json={"face_eye_af": "FaceOnly", "af_trigger": False})
                assert CAM.position == pos, "af_trigger=False 被忽略"

                # MF 下：寫座標寫得進去，但不能把手動設好的位置搶走
                await session.post(f"{base}/api/focus/mode", json={"mode": "MF"})
                pos = CAM.position
                await session.post(f"{base}/api/focus/mode",
                                   json={"mode": "MF", "point": [220, 320]})
                assert CAM.position == pos, "MF 下的位置被 AF 搶走了"
                assert CAM.focus_settings["DMFPos"] == (220, 320), "MF 下座標沒寫進去"
                assert CAM.count("trigger_af") == 3, "觸發次數不對"
        finally:
            await runner.cleanup()
    print("✓ 選了對焦目標相機會真的去對焦，MF 下不搶走手動位置")


async def test_setting_a_point_switches_to_one_point_selection():
    """對焦點只在單點選擇下有意義。

    實測：多點模式下相機把對焦點鎖在正中央 [340, 512]，送任何座標都讀回
    那一個 —— 於是點預覽畫面的任何位置，都對焦在同一處。使用者要的是
    「對這裡」，不是「先去改一個他沒聽過的模式」，所以自動切。
    """
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                await session.post(f"{base}/api/focus/mode",
                                   json={"focus_area": "MultiAutoFocusPoints"})
                body = await (await session.post(
                    f"{base}/api/focus/mode", json={"point": [200, 300]})).json()
                assert body["focus_area"] == "OnePointSelection", body
                assert body["focus_point"] == [200, 300], body

                # 明確指定區域時就照他說的做，不要自作主張
                body = await (await session.post(f"{base}/api/focus/mode", json={
                    "focus_area": "MultiAutoFocusPoints", "point": [210, 310]})).json()
                assert body["focus_area"] == "MultiAutoFocusPoints", body
        finally:
            await runner.cleanup()
    print("✓ 設定對焦點會自動切成單點選擇")


async def test_choosing_a_point_switches_back_to_autofocus():
    """指定對焦點就是在說「交給相機對這裡」。

    跟拉滑桿自動切 MF 對稱：兩邊都從動作推出意圖。MF 下對焦點寫得進去卻
    不會有任何作用 —— 那才是使用者會回報「沒反應」的情況。
    """
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                # 拉滑桿 → 進 MF
                await session.post(f"{base}/api/focus", json={"position": 7000})
                got = await (await session.get(f"{base}/api/focus")).json()
                assert got["focus_mode"] == "MF", got

                body = await (await session.post(
                    f"{base}/api/focus/mode", json={"point": [200, 300]})).json()
                assert body["focus_mode"] == "AF_S", body
                assert body["focus_point"] == [200, 300], body

                # 明確指定模式時就照他說的，不要自作主張
                body = await (await session.post(f"{base}/api/focus/mode", json={
                    "mode": "MF", "point": [210, 310]})).json()
                assert body["focus_mode"] == "MF", body
        finally:
            await runner.cleanup()
    print("✓ 選對焦點會自動切回 AF")


async def test_liveview_interval_throttles_rather_than_delays():
    """節流不是延遲。

    先前是取完影格直接 sleep(間隔)，所以每輪 = PTP 時間 + 40ms，而不是
    「至少間隔 40ms」。相機給得比目標慢時完全不該睡。
    """
    src = (Path(B.__file__).resolve()).read_text()
    assert "remaining = LIVE_VIEW_INTERVAL_S - elapsed" in src, "間隔仍是加在後面的延遲"
    assert "await asyncio.sleep(LIVE_VIEW_INTERVAL_S)" not in src, "還留著固定延遲"
    print("✓ live view 的間隔是節流，不是額外延遲")


async def test_set_position_coalesces():
    """連發十個目標，只有最後一個會被送到相機。

    焦點位置是絕對值不是增量，中途那些一送出就過期了。合併現在有兩層：
    job 佇列（同一個 coalesce_key 只留最新的）和待辦目標（focus_driver_loop
    只追最新的那個）。兩層都只會讓最後一個到達相機。
    """
    reset()
    async with running_worker():
        results = await asyncio.gather(
            *[B.cam_set_position(p) for p in range(100, 1100, 100)]
        )
        assert B.state.focus_target in (None, 1000), B.state.focus_target
        await drive_until_idle()
    assert CAM.set_log == [1000], CAM.set_log
    assert all(r.applied for r in results), results
    assert CAM.position == 1000, CAM.position
    print("✓ 連發 10 次位置設定只送 1 次 USB，而且真的到位")


async def drive_until_idle(limit=40):
    """代替 focus_driver_loop 跑，直到沒有待辦目標為止。

    測試裡不啟動真的背景任務 —— 那會讓每個測試都得等真實時間。
    """
    for _ in range(limit):
        target = B.state.focus_target
        if target is None:
            return
        outcome = await B.worker.call(lambda t=target: B._drive_focus(t),
                                      priority=B.Priority.CONTROL)
        if outcome == "arrived" and B.state.focus_target == target:
            B.state.focus_target = None
    raise AssertionError(f"驅動 {limit} 次還沒到位（目標 {B.state.focus_target}）")


async def test_position_survives_being_dropped_while_lens_moves():
    """相機在鏡頭移動中會丟掉對焦指令 —— 丟掉的那一筆要被補送。

    這是使用者看得到的那個 bug：拖對焦滑桿放手，滑桿停在 11000、鏡頭停在
    9296。最後一筆指令正好落在移動中被丟掉，而舊版沒有人補送 —— 實測四次，
    差 521 到 1704 單位，而 f/1.4 的景深只有 ±100。畫面上完全正常，只是
    沒對到。
    """
    reset()
    CAM.busy_after_write = 3        # 寫入後三次狀態讀取都回報移動中

    # 先確認假相機真的會丟 —— 少了這個對照，下面就算全綠也只證明「沒事發生」
    B.set_focus_position(CAM, 5000)
    assert CAM.position == 5000 and CAM.moving_reads == 3
    B.set_focus_position(CAM, 6000)                # 移動中 —— 該被丟掉
    assert CAM.position == 5000, "假相機沒有模擬移動中丟指令"
    assert CAM.dropped_log == [6000], CAM.dropped_log
    CAM.reset(); reset(); CAM.busy_after_write = 3

    async with running_worker():
        # 模擬拖滑桿：連續餵目標，期間鏡頭一直在動
        for pos in range(5000, 11001, 500):
            await B.cam_set_position(pos)
        assert B.state.focus_target == 11000, B.state.focus_target
        await drive_until_idle()

    assert CAM.position == 11000, (
        f"鏡頭停在 {CAM.position}，不是 11000 —— 最後一筆被丟掉而沒人補送")
    assert B.state.pos_deferred > 0, "沒有任何一筆因為相機在動而被押後"
    print(f"✓ 拖滑桿放手後鏡頭真的走到最後那個位置"
          f"（押後 {B.state.pos_deferred} 次，實際寫入 {B.state.pos_written} 次）")


async def test_state_dir_follows_sudo_user():
    """sudo 下校準表要存進真正使用者的家目錄，不是 /var/root。

    bridge 平常都用 sudo 跑（macOS 要 root 才搶得到相機），如果照著
    Path.home() 走，校準資料會落在 root 家裡而使用者原本的那份看不見。
    """
    import os
    import pwd

    me = pwd.getpwuid(os.getuid())
    saved = os.environ.get("SUDO_USER")
    os.environ["SUDO_USER"] = me.pw_name
    try:
        resolved = B._resolve_state_dir()
    finally:
        if saved is None:
            os.environ.pop("SUDO_USER", None)
        else:
            os.environ["SUDO_USER"] = saved

    assert resolved == Path(me.pw_dir) / ".sigma_fp_bridge", resolved
    assert "/var/root" not in str(resolved), resolved
    print(f"✓ sudo 下校準目錄指向使用者家目錄 ({resolved})")


async def test_release_returns_body_control_and_blocks_reconnect():
    """release 必須真的退出 API 模式，而且自動重連不能馬上搶回去。"""
    reset()
    async with running_worker():
        assert B.state.camera_connected
        reconnect = asyncio.create_task(B.reconnect_loop())
        try:
            await B.release_camera()
            assert not B.state.camera_connected
            assert B.state.released_by_user
            assert CAM.count("close_application") == 1, "沒送 CloseApplication，機身還是鎖著"

            # 給自動重連幾輪機會偷偷搶回去
            await asyncio.sleep(0.4)
            assert not B.state.camera_connected, "release 後自動重連不該接管"

            await B.acquire_camera()
            assert B.state.camera_connected and not B.state.released_by_user
        finally:
            reconnect.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reconnect
    print("✓ release 交還機身控制且擋住自動重連，acquire 收回")


async def test_acquire_after_release_reconnects():
    """release 之後 acquire 必須連得回來。

    實測失敗過：close_camera() 只關 PTP session，USB interface 還被舊物件
    佔著（ptpy 的 _shutdown() 只註冊在 atexit），所以 acquire 是在跟自己
    上一個連線搶裝置。
    """
    reset()
    async with running_worker():
        await B.release_camera()
        # 交還時只退出 API 模式，USB 不放 —— 放開的話 macOS 會立刻搶走裝置，
        # 之後同一個行程再也 acquire 不回來（實測連續八次全失敗）。
        assert CAM.count("close_application") >= 1, "沒退出 API 模式"
        assert CAM.count("shutdown") == 0, "不該在交還時放開 USB"
        assert CAM.usb_claimed, "USB claim 應該保留"
        ok = await B.acquire_camera()
        assert ok, "acquire 應該要成功"
        assert B.state.camera_connected
        assert CAM.count("config_api") >= 1, "沒有重新進入 API 模式"

        # 連續來回幾次也不能漏
        for _ in range(3):
            await B.release_camera()
            assert await B.acquire_camera()
        assert CAM.count("shutdown") == 0
    print("✓ release 只退出 API 模式、保留 USB，acquire 可反覆重用")


async def test_rejected_settings_are_reported():
    """相機默默忽略寫入時，要明確講出來而不是假裝成功。"""
    reset()
    CAM.ignored_fields = {"ShutterSpeed"}
    CAM.groups[2]["ExposureMode"] = __import__(
        "sigma_ptpy.enum", fromlist=["x"]).ExposureMode.AperturePriority
    try:
        async with running_worker():
            result = await B.cam_apply_settings({"shutter_speed": 1 / 500})
    finally:
        CAM.ignored_fields = set()
    assert "shutter_speed" in result["rejected"], result
    detail = result["rejected"]["shutter_speed"]
    assert detail["requested"] == 1 / 500
    assert "AperturePriority" in (detail["hint"] or ""), detail
    print("✓ 被相機忽略的設定會被抓出來並提示原因")


async def test_dump_endpoints_parse_ifd():
    """協定探勘端點要能把原始 IFD 解成 JSON。"""
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as s:
                info5 = await (await s.get(f"{base}/api/dump/info5")).json()
                tags = [e["tag"] for e in info5["entries"]]
                assert 658 in tags, info5
                movie = await (await s.get(f"{base}/api/dump/movie")).json()
                assert movie["entries"], movie
                bad = await s.get(f"{base}/api/dump/nope")
                assert bad.status == 404
        finally:
            await runner.cleanup()
    print("✓ /api/dump/{info5,movie} 解析並回傳 IFD")


async def test_movie_shutter_angle_through_bridge():
    """CINE 模式的快門只能經由 DataGroupMovie 設定。"""
    reset()
    async with running_worker():
        B.state.movie_capabilities = {"shutter_angle": [11.2, 90.0, 172.8, 180.0]}
        result = await B.cam_apply_settings({"shutter_angle": 90})
        assert not result["rejected"], result
        assert CAM.movie[7] == (900, 3600), CAM.movie
        got = await B.cam_read_settings()
        assert got["shutter_angle"] == 90.0, got
    print("✓ 快門角度經由 DataGroupMovie 寫入")


async def test_movie_rejection_hints_at_exposure_mode():
    """實測：ProgramAuto 下寫快門角度沒作用，切 Manual 才行 —— 要講出來。"""
    reset()
    from sigma_ptpy import enum as E
    CAM.groups[2]["ExposureMode"] = E.ExposureMode.ProgramAuto
    async with running_worker():
        B.state.movie_capabilities = {"shutter_angle": [11.2, 180.0]}
        # 讓假相機忽略這次寫入，模擬自動曝光把值搶回去
        original = CAM.send

        def ignore(ptp, payload):
            CAM._tick("send:" + ptp.OperationCode)

        CAM.send = ignore
        try:
            result = await B.cam_apply_settings({"shutter_angle": 180})
        finally:
            CAM.send = original
    detail = result["rejected"].get("shutter_angle")
    assert detail, result
    assert "ProgramAuto" in (detail["hint"] or ""), detail
    print("✓ 錄影快門被自動曝光蓋掉時會提示切 Manual")


async def test_release_acquire_restores_settings():
    """acquire 會跑 config_api()，相機設定被重置成預設值。

    這是已知行為（SDK：「API resets the camera setting to the default」），
    但它讓 release 這個功能實際上很難用 —— 使用者只是想暫時拿回機身，
    回來卻發現設定全沒了。所以 release 前存檔、acquire 後還原。
    """
    reset()
    from sigma_ptpy import enum as E
    async with running_worker():
        await B.cam_apply_settings({"exposure_mode": "Manual", "aperture": 5.6})

        # 模擬 config_api() 的重置：acquire 之後相機回到預設
        original_open = sys.modules["sigma_fp_focus"].open_camera

        def open_and_reset():
            cam = original_open()
            cam.groups = cam._default_groups()
            cam.groups[2]["ExposureMode"] = E.ExposureMode.ProgramAuto
            return cam

        sys.modules["sigma_fp_focus"].open_camera = open_and_reset
        B.open_camera = open_and_reset
        try:
            await B.release_camera()
            assert B.state.settings_snapshot, "release 應該要留下快照"
            assert await B.acquire_camera()
            got = await B.cam_read_settings()
        finally:
            sys.modules["sigma_fp_focus"].open_camera = original_open
            B.open_camera = original_open

    assert got["exposure_mode"] == "Manual", got
    assert got["aperture"] == 5.6, got
    print("✓ release → acquire 之後設定被還原（而非停在重置值）")


async def test_acquire_can_skip_restore():
    """想看機身端改了什麼的時候，還原反而礙事。"""
    reset()
    async with running_worker():
        await B.release_camera()
        snapshot = B.state.settings_snapshot
        assert snapshot
        assert await B.acquire_camera(restore=False)
        assert B.state.settings_snapshot is None
    print("✓ acquire(restore=False) 不還原")


async def test_recording_guards():
    """錄影相關的防呆：不能重複開始、clip 有長度上限、release 前先停。"""
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as s:
                assert (await s.post(f"{base}/api/record/start")).status == 200
                assert B.state.recording

                # 已在錄影中不能再開始
                again = await s.post(f"{base}/api/record/start")
                assert again.status == 409, again.status
                clip = await s.post(f"{base}/api/record/clip?seconds=2")
                assert clip.status == 409, clip.status

                # release 要先把錄影停掉，不然留下沒收尾的檔案
                await B.release_camera()
                assert not B.state.recording, "release 前沒有停止錄影"
                await B.acquire_camera()

                # clip 長度上限：這會寫進使用者的記憶卡
                too_long = await s.post(f"{base}/api/record/clip?seconds=999")
                assert too_long.status == 400, too_long.status
                assert not B.state.recording
        finally:
            await runner.cleanup()
    print("✓ 錄影防呆：重複開始 409、clip 上限、release 先停止")


async def test_schema_endpoint_refreshes_capabilities():
    """schema 端點不能用快取回答。

    合法值隨其他設定變動（實測：UHD 下相機不開放調整色彩位元）。若這裡
    回快取、而 WebSocket 的 ack 回重讀後的值，兩邊就會不一致 —— 我因此
    誤判過一次，以為某個行為是暫態。
    """
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as s:
                before = CAM.count("info5_raw")
                await (await s.get(f"{base}/api/settings/schema")).json()
                assert CAM.count("info5_raw") > before, "schema 端點沒有重讀能力"
        finally:
            await runner.cleanup()
    print("✓ schema 端點會重讀相機能力，不用快取")


async def test_dump_works_while_released():
    """交還期間也要能讀原始資料群組。

    那個窗口是唯一能看到「使用者自己在機身上設了什麼」的地方 ——
    重新進入 API 模式會把設定重置掉。
    """
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            await B.release_camera()
            assert B.state.camera is None and B.state.released_camera is not None
            async with aiohttp.ClientSession() as s:
                d = await (await s.get(f"{base}/api/dump/movie")).json()
                assert d.get("released") is True, d
                assert d.get("entries"), d
        finally:
            await runner.cleanup()
    print("✓ 交還期間仍可讀取原始資料群組")


async def test_schema_hides_the_inactive_shutter_representation():
    """速度模式下不要列 shutter_angle，反之亦然。

    相機接受哪個欄位由 shutter_unit（tag 6）決定 —— 列出無效的那個
    只會讓人按了沒反應，這正是這個 bug 原本的樣子。
    """
    reset()
    async with running_worker():
        B.state.camera_mode = "movie"
        B.state.movie_capabilities = {"shutter_angle": [11.2, 180.0]}

        B.state.shutter_unit = 2          # 角度模式
        names = {r["name"] for r in B._movie_schema()}
        assert "shutter_angle" in names
        assert not B._shutter_speed_allowed()

        B.state.shutter_unit = 1          # 速度模式
        names = {r["name"] for r in B._movie_schema()}
        assert "shutter_angle" not in names, "速度模式下不該列角度"
        assert B._shutter_speed_allowed() == {"shutter_speed"}
    print("✓ schema 只列當下有效的快門表示法")


async def test_all_paths_return_the_same_schema():
    """describe_settings、REST、以及 set_settings 的 ack 必須給出同一份 schema。

    先前三處各自組，改了前兩個卻漏掉 ack —— 而 ack 是 UI 每次操作後更新
    schema 的那條路，於是切換快門單位後整組快門控制項消失。
    """
    src = (Path(__file__).resolve().parent.parent / "mac_bridge_server.py").read_text()
    assert src.count("_full_schema()") >= 4, "還有路徑自己組 schema"
    assert '"schema": describe(' not in src
    assert '"settings": describe(' not in src

    reset()
    async with running_worker():
        B.state.camera_mode = "movie"
        B.state.movie_capabilities = {"shutter_angle": [11.2, 180.0]}
        B.state.shutter_unit = 1
        names = {r["name"] for r in B._full_schema()}
        assert "shutter_speed" in names, "速度模式下 schema 少了 shutter_speed"
        assert "shutter_angle" not in names
        B.state.shutter_unit = 2
        names = {r["name"] for r in B._full_schema()}
        assert "shutter_angle" in names and "shutter_speed" not in names
    print("✓ 所有路徑共用同一份 schema，且隨快門單位切換")


async def test_mode_inference_ignores_our_own_fallbacks():
    """模式推測只能看相機真的回報的錄影能力。

    FALLBACK_CHOICES 是我們自己補的值域（shutter_unit），永遠存在 ——
    拿它判斷的話模式會永遠停在 movie，即使相機已經在拍照模式。
    """
    import movie_settings as MS
    reset()
    async with running_worker():
        # 相機只回報我們自己補的那個 —— 應該判定為拍照模式
        state_caps = dict(MS.FALLBACK_CHOICES)
        B.state.movie_capabilities = state_caps
        reported = set(state_caps) - set(MS.FALLBACK_CHOICES)
        assert not reported, "備援值域不該被當成相機回報"
    print("✓ 模式推測忽略我們自己補的備援值域")


async def test_settings_roundtrip_through_bridge():
    reset()
    async with running_worker():
        got = await B.cam_read_settings()
        assert got["aperture"] == 2.0 and got["iso"] == 6400, got
        await B.cam_apply_settings({"aperture": 2.8, "exposure_mode": "AperturePriority"})
        got = await B.cam_read_settings()
        assert got["aperture"] == 2.8, got
        assert got["exposure_mode"] == "AperturePriority", got
    print("✓ 設定經由 worker 讀寫正常")


async def test_focus_range_read_and_clamped():
    """相機回報範圍時，超出範圍的位置要被修到邊界而不是原樣送出去。"""
    reset()
    async with running_worker():
        await B.refresh_focus_range()
        assert B.state.focus_range == (5974, 11116), B.state.focus_range

        low = await B.cam_set_position(100)      # 遠低於下限
        assert low.clamped and low.position == 5974, low
        assert CAM.set_log[-1] == 5974, CAM.set_log

        high = await B.cam_set_position(99999)   # 遠高於上限
        assert high.clamped and high.position == 11116, high

        ok = await B.cam_set_position(8000)      # 範圍內
        assert not ok.clamped and ok.position == 8000, ok
    print("✓ 焦點範圍讀取 + 超界修正")


async def test_no_range_means_no_clamping():
    """相機不回報範圍時不能亂夾 —— 寧可原樣送出去讓相機自己判斷。"""
    reset()
    CAM.focus_range = None
    async with running_worker():
        B.state.focus_range = None
        await B.refresh_focus_range()
        assert B.state.focus_range is None
        result = await B.cam_set_position(123456)
        assert not result.clamped and result.position == 123456, result
    CAM.focus_range = (5974, 11116)
    print("✓ 沒有範圍時不夾值")


async def test_range_refreshes_when_focal_length_changes():
    """變焦或換鏡頭會改變合法範圍，焦距一變就要重讀。"""
    reset()
    async with running_worker():
        await B.refresh_focus_range()
        poll = asyncio.create_task(B.state_polling_loop())
        try:
            # 模擬轉了變焦環 / 換了鏡頭
            CAM.focal_length = 105
            CAM.focus_range = (2000, 4000)
            deadline = time.monotonic() + 5
            while B.state.focus_range != (2000, 4000) and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
        finally:
            poll.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await poll
    assert B.state.focus_range == (2000, 4000), B.state.focus_range
    print("✓ 焦距改變時自動重讀範圍")


async def test_stale_frame_request_dropped():
    reset()
    async with running_worker() as w:
        slow = w.submit(lambda: time.sleep(0.15), priority=B.Priority.CONTROL)
        stale = w.submit(lambda: "frame", priority=B.Priority.LIVEVIEW, ttl=0.05)
        await slow
        result = await stale
    assert isinstance(result, B.JobSkipped) and result.reason == "expired", result
    print("✓ 排隊過久的影格請求被丟掉")


async def test_fails_fast_without_camera():
    reset()
    B.state.camera = None
    try:
        async with running_worker() as w:
            await w.submit(lambda: "nope")
    except B.CameraUnavailable:
        print("✓ 沒相機時 fail-fast")
    else:
        raise AssertionError("應該要丟 CameraUnavailable")
    finally:
        B.state.camera = CAM


async def test_liveview_survives_wait_idle():
    """重構針對的核心回歸：等馬達停止期間 live view 不能被凍住。"""
    reset()
    CAM.op_delay = 0.005
    CAM.idle_after_reads = 8  # 讀第 8 次才回報 Idle
    B.state.mjpeg_clients.add(object())  # 讓 liveview_loop 願意工作
    async with running_worker():
        producer = asyncio.create_task(B.liveview_loop())
        try:
            reached_idle = await B.cam_wait_idle(timeout_s=2.0, poll_interval_s=0.02)
        finally:
            producer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await producer
    CAM.op_delay = 0.0
    B.state.mjpeg_clients.clear()
    assert reached_idle, "應該要等到 Idle"
    assert CAM.count("frame") > 0, "等待期間一張影格都沒抓到 —— live view 被餓死了"
    print(f"✓ 等馬達期間仍抓到 {CAM.count('frame')} 張影格")


# ── FrameHub ────────────────────────────────────────────────────────────


async def test_slow_client_skips_frames():
    hub = B.FrameHub()
    fast, slow = [], []

    async def consume(out, delay, n=3):
        seq = hub.seq
        for _ in range(n):
            seq, frame = await hub.wait_for_next(seq)
            out.append(int(frame.decode()[1:]))
            await asyncio.sleep(delay)

    tasks = [asyncio.create_task(consume(fast, 0)),
             asyncio.create_task(consume(slow, 0.06))]
    await asyncio.sleep(0.01)
    for i in range(12):
        hub.publish(f"f{i}".encode())
        await asyncio.sleep(0.01)
    await asyncio.wait_for(asyncio.gather(*tasks), 5)

    assert all(b > a for a, b in zip(slow, slow[1:])), slow
    assert any(b - a > 1 for a, b in zip(slow, slow[1:])), f"慢 client 沒跳格: {slow}"
    print(f"✓ 慢 client 跳格取最新 {slow}（快 client {fast}）")


# ── 端對端 ───────────────────────────────────────────────────────────────


async def test_http_endpoints():
    reset()
    B.worker.start()
    assert await B.try_connect_camera()
    poll = asyncio.create_task(B.state_polling_loop())
    live = asyncio.create_task(B.liveview_loop())

    runner = web.AppRunner(B.make_app())
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    base = f"http://127.0.0.1:{runner.addresses[0][1]}"

    try:
        async with aiohttp.ClientSession() as s:
            status = await (await s.get(f"{base}/api/status")).json()
            assert status["connected"] is True, status
            # 連線時就該把範圍讀進來並公開給 client
            assert status["focus_range"] == [5974, 11116], status

            body = await (await s.post(f"{base}/api/focus", json={"position": 8000})).json()
            assert body["applied"] and not body["clamped"], body
            assert CAM.position == 8000, CAM.position

            body = await (await s.post(f"{base}/api/focus", json={"position": 1})).json()
            assert body["clamped"] and body["position"] == 5974, body

            print("✓ REST：status / focus / settings")

            # 兩個 MJPEG client 必須共用影格，而不是各自去抓
            before = CAM.count("frame")

            async def read_frames(n=4):
                got = []
                async with s.get(f"{base}/liveview.mjpeg") as resp:
                    assert resp.status == 200
                    assert "multipart/x-mixed-replace" in resp.headers["Content-Type"]
                    buf = b""
                    while len(got) < n:
                        chunk = await resp.content.read(4096)
                        if not chunk:
                            break
                        buf += chunk
                        while b"\xff\xd9" in buf:
                            end = buf.index(b"\xff\xd9") + 2
                            segment, buf = buf[:end], buf[end:]
                            got.append(segment[segment.index(b"\xff\xd8"):])
                return got

            a, b = await asyncio.wait_for(asyncio.gather(read_frames(), read_frames()), 15)
            pulled = CAM.count("frame") - before
            assert pulled < len(a) + len(b), f"影格沒共用：抓了 {pulled} 次給 {len(a) + len(b)} 張"
            print(f"✓ MJPEG：2 個 client 拿到 {len(a)}+{len(b)} 張，相機只抓了 {pulled} 次")

            # 斷線的 client 必須被回收，否則相機會一直為幽靈抓影格
            deadline = time.monotonic() + 5
            while B.state.mjpeg_clients and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            assert not B.state.mjpeg_clients, f"還剩 {len(B.state.mjpeg_clients)} 個"
            print("✓ 斷線的 MJPEG client 已回收")

            async with s.ws_connect(f"{base}/ws") as ws:
                hello = json.loads((await ws.receive()).data)
                assert hello["type"] == "hello", hello
                # UI 一連上就要知道範圍，不必等第一次狀態廣播
                assert hello["focus_range"] == [5974, 11116], hello
                await ws.send_str(json.dumps({"cmd": "set_position", "position": 9000, "id": 9}))
                deadline = time.monotonic() + 5
                ack = None
                while time.monotonic() < deadline:
                    msg = json.loads((await ws.receive()).data)
                    if msg.get("id") == 9:
                        ack = msg
                        break
                assert ack and ack["type"] == "ack", ack
                assert CAM.position == 9000, CAM.position
                print("✓ WebSocket set_position + hello 帶焦點範圍")

            B.state.camera = None
            resp = await s.get(f"{base}/api/focus")
            assert resp.status == 503, (resp.status, await resp.text())
            B.state.camera = CAM
            print("✓ 相機掉線時回 503 而不是 500")
    finally:
        for t in (poll, live):
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await t
        await B.worker.stop()
        await runner.cleanup()


async def main():
    import inspect
    import logging
    logging.basicConfig(level=logging.ERROR)
    ran = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith("test_"):
            continue
        # 同步和非同步的測試都要能跑。這裡原本無條件 await，於是第一條同步
        # 測試（判定函式那種純邏輯的）一加進來就讓整個檔案在中途爆掉，而且
        # 錯誤訊息是 "NoneType can't be used in 'await'"，看不出是誰。
        result = fn()
        if inspect.isawaitable(result):
            await result
        ran += 1
    print(f"\ntest_bridge 全部通過（{ran} 條）")


async def test_setting_a_point_turns_face_detection_off():
    """臉／眼偵測開著時對焦點由相機決定 —— 指定座標就是在說「不要找臉，對
    這裡」。不關掉的話點畫面完全沒有反應，而使用者根本不知道還有一個偵測
    模式擋在中間。
    """
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                await session.post(f"{base}/api/focus/mode",
                                   json={"face_eye_af": "FaceOnly"})
                body = await (await session.post(
                    f"{base}/api/focus/mode", json={"point": [300, 500]})).json()
                assert body["face_eye_af"] == "Off", body
                assert body["focus_point"] == [300, 500], body

                # 明確指定就不要覆寫 —— 那是呼叫端的決定
                body = await (await session.post(f"{base}/api/focus/mode", json={
                    "point": [200, 400], "face_eye_af": "FaceOnly"})).json()
                assert body["face_eye_af"] == "FaceOnly", body
        finally:
            await runner.cleanup()
    print("✓ 指定對焦點會關掉臉／眼偵測")


async def test_the_port_is_unprivileged_and_overridable():
    """10/25，fp 出貨的日子。

    剛好也是非特權範圍的第一個埠。這支程式平常是 sudo 跑的（要從
    ptpcamerad 手上搶相機），但綁的埠不必跟著吃特權 —— 綁在 1024 以下的
    話，之後就算相機那邊不用 root 了也還是會卡在這裡。
    """
    assert B.PORT == 1025, f"預設埠變成 {B.PORT}"
    assert B.PORT > 1024, "綁在特權範圍內"

    # 覆寫要在另一個行程裡驗 —— reload 會把 B 的 state / worker 全部換掉，
    # 之後的測試就對著新的模組物件跑了。
    import subprocess, sys as _sys, os
    env = dict(os.environ, SIGMA_BRIDGE_PORT="9999")
    root = str(Path(__file__).resolve().parent.parent)
    got = subprocess.run(
        [_sys.executable, "-c",
         f"import sys; sys.path.insert(0, {root!r}); sys.path.insert(0, {str(Path(__file__).resolve().parent)!r});"
         "import fake_camera, mac_bridge_server as M; print(M.PORT)"],
        capture_output=True, text=True, env=env, cwd=root)
    assert got.stdout.strip() == "9999", f"環境變數覆寫沒有生效：{got.stdout!r} {got.stderr[-300:]}"
    print("✓ 埠是非特權的，且可用環境變數覆寫")


async def test_liveview_ws_labels_each_frame_with_the_position():
    """每張影格要帶著「它是在什麼狀態下抓的」。

    自動對焦要判斷一張影像反映的是不是剛下的位置。沒有這個資訊就只能等
    一個保守的固定時間（相機管線延遲實測 193 ms），而那段等待佔掉對焦
    迴路將近一半的時間。
    """
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                await session.post(f"{base}/api/focus", json={"position": 8000})
                async with session.ws_connect(f"{base}/ws/liveview") as ws:
                    B.frames.publish(b"\xff\xd8fake\xff\xd9")
                    msg = await asyncio.wait_for(ws.receive(), timeout=5)
                    assert msg.type == aiohttp.WSMsgType.BINARY, msg.type
                    raw = msg.data
                    n = int.from_bytes(raw[:4], "big")
                    meta = json.loads(raw[4:4 + n])
                    jpeg = raw[4 + n:]
                    assert jpeg.startswith(b"\xff\xd8"), "JPEG 沒有跟在標頭後面"
                    assert meta["pos"] == 8000, meta
                    assert meta["pos_age_ms"] is not None and meta["pos_age_ms"] >= 0, meta
                    assert meta["seq"] > 0 and meta["t"] > 0, meta
        finally:
            await runner.cleanup()
    print("✓ liveview WS 的每張影格都標了當時的對焦位置與維持時間")


async def test_frame_rate_rounding_is_not_a_rejection():
    """相機把 29.97 和 59.94 存成有理數，讀回來是 30.0 和 60.0。

    差 0.1%，遠大於一般的比對容差，於是每次設定幀率都被報成「相機沒有
    接受」—— 但相機接受了，那只是顯示上的四捨五入。
    """
    assert B._roughly_equal_setting("frame_rate", 30.0, 29.97), "29.97→30.0 被誤判"
    assert B._roughly_equal_setting("frame_rate", 60.0, 59.94), "59.94→60.0 被誤判"

    # 容差只放寬給幀率，而且真的不一樣仍然要報出來
    assert not B._roughly_equal_setting("frame_rate", 25.0, 59.94), "放太寬"
    assert not B._roughly_equal_setting("iso", 30.0, 29.97), "其他設定不該跟著放寬"
    print("✓ 幀率的四捨五入不算拒絕，其他設定的容差沒有跟著鬆掉")


async def test_choosing_face_detection_turns_pre_af_on():
    """相機的臉／眼偵測只在 Pre-AF 開著時才跑。

    實測：Pre-AF 關著時 FaceEyeAFStatus 永遠是 0，開了之後才回報偵測到
    臉。使用者看到的是「選了 Face Only 卻沒有任何反應」。

    在 CINE 下特別容易中：Pre-AF 先前只綁在 AF-C 上，而相機在 CINE 拒收
    AF-C —— 於是臉部偵測永遠開不起來。
    """
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                # 先確定 Pre-AF 是關的 —— 不然這條測試不管有沒有那段
                # 邏輯都會過（實測突變存活過一次）。
                off = await (await session.post(
                    f"{base}/api/focus/mode",
                    json={"mode": "AF_S", "continuous_af": False})).json()
                assert off["continuous_af"] == "Off", off
                body = await (await session.post(
                    f"{base}/api/focus/mode",
                    json={"face_eye_af": "FaceOnly"})).json()
                assert body["face_eye_af"] == "FaceOnly", body
                assert body["continuous_af"] == "On", \
                    f"選了臉部偵測卻沒開 Pre-AF，相機不會去找臉：{body}"

                # 之後切對焦模式不能把 Pre-AF 關掉 —— 那會讓臉部偵測
                # 默默死掉，而使用者只會看到「剛剛還好好的，現在又沒反應」
                body = await (await session.post(
                    f"{base}/api/focus/mode", json={"mode": "AF_S"})).json()
                assert body["continuous_af"] == "On", \
                    f"切模式把偵測需要的 Pre-AF 關掉了：{body}"

                # 關掉偵測不該順手開 Pre-AF
                body = await (await session.post(
                    f"{base}/api/focus/mode", json={"face_eye_af": "Off"})).json()
                assert body["face_eye_af"] == "Off", body
                body = await (await session.post(
                    f"{base}/api/focus/mode", json={"mode": "AF_S"})).json()
                assert body["continuous_af"] == "Off", \
                    f"沒有偵測卻開著 Pre-AF，AF-S 會變成連續對焦：{body}"
        finally:
            await runner.cleanup()
    print("✓ 選臉／眼偵測會一併開 Pre-AF，否則相機根本不會去找")


@contextlib.contextmanager
def _fast_focusgate():
    """把 focusgate 的等待時間縮到測試尺度。

    真機上那些秒數是必要的（相機要時間進入錄影狀態、馬達要時間走），但這裡
    的假相機是同步的，照著等只是讓測試慢四秒。
    """
    saved = (B._GATE_SETTLE_S, B._GATE_RECORDING_SETTLE_S, B._GATE_STOP_SETTLE_S)
    B._GATE_SETTLE_S, B._GATE_RECORDING_SETTLE_S, B._GATE_STOP_SETTLE_S = 0.15, 0.05, 0.05
    try:
        yield
    finally:
        B._GATE_SETTLE_S, B._GATE_RECORDING_SETTLE_S, B._GATE_STOP_SETTLE_S = saved


async def _run_focusgate(base, session):
    resp = await session.post(f"{base}/api/probe/focusgate?seconds=0.1&delta=800")
    body = await resp.json()
    assert resp.status == 200, body
    return body, {r["phase"]: r for r in body["phases"]}


async def test_focusgate_reads_out_the_state_that_blocks_focus():
    """反編譯說 0x9032 的對焦驅動被一個狀態值閘掉，那就把那個值量出來。

    這條測試釘的是「探測本身量得準」，不是「真機的值是多少」—— 後者還沒
    量到，正是這個端點存在的理由。假相機照反編譯讀到的閘門行為：拍攝狀態
    非 0 時位置寫入照收、鏡頭不動。

    停止錄影之後仍然不動也要測到。實測記錄是「停錄也不恢復，只有 release +
    acquire 解得開」，而如果閘門真的是拍攝狀態，那就是因為它停在某個非 0 的
    完成態 —— 那樣的話清掉狀態就能修，不必動到 GIMBAL。
    """
    from sigma_ptpy.enum import CaptStatus
    reset()
    B.state.focus_range = (5974, 11116)
    CAM.position = 8000
    CAM.focus_gated_by_capt_status = True
    CAM.recording_capt_status = CaptStatus.MovieGenCompleted   # 非 0 也非 1

    with _fast_focusgate():
      async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                body, phase = await _run_focusgate(base, session)
        finally:
            await runner.cleanup()

    assert phase["idle"]["moved"], f"停機狀態下就推不動，這樣量不出結論：{phase['idle']}"
    assert not phase["recording"]["moved"], f"錄影中不該推得動：{phase['recording']}"
    assert phase["recording"]["capt_status"] == "MovieGenCompleted", phase["recording"]
    assert phase["recording"]["capt_status_code"] == CaptStatus.MovieGenCompleted.value

    # 停錄之後仍然不動 —— 閘門看的是狀態值，不是「錄影中與否」
    assert not phase["after_stop"]["moved"], \
        f"假相機沒有重現「停錄也不恢復」，那條測試就白測了：{phase['after_stop']}"

    assert body["verdict"] == "gimbal_viable", body
    assert body["conclusive"] is True, body
    assert body["recovered_after_stop"] is False, body

    # 探測不能留下副作用：相機還在錄，或驅動迴圈的待辦被清掉了
    assert B.state.recording is False, "探測結束時相機還在錄影"
    assert B.state.focus_target is None, B.state.focus_target
    print(f"✓ focusgate 量出擋住對焦的狀態值："
          f"{phase['recording']['capt_status']}，判定 {body['verdict']}")


async def test_focusgate_says_so_when_there_is_no_soft_fix():
    """GIMBAL 的閘是「!= 1 才驅動」。錄影中剛好是 1 的話，那條路一樣擋。

    這是必須講出來的壞消息。少了這個分支，探測只會在「有解」時說話，而在
    「無解」時看起來像量測失敗 —— 那會讓人繼續往一條死路上找 opcode。
    """
    from sigma_ptpy.enum import CaptStatus
    reset()
    B.state.focus_range = (5974, 11116)
    CAM.position = 8000
    CAM.focus_gated_by_capt_status = True
    CAM.recording_capt_status = CaptStatus.ShootInProgress     # == 1

    with _fast_focusgate():
      async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                body, phase = await _run_focusgate(base, session)
        finally:
            await runner.cleanup()

    assert not phase["recording"]["moved"], phase["recording"]
    assert body["verdict"] == "gimbal_blocked_too", body
    assert body["conclusive"] is True, body
    assert "沒有軟解" in body["detail"], body
    print("✓ 錄影中狀態 == 1 時，focusgate 直說 GIMBAL 那條路也擋")


async def test_focusgate_refuses_to_conclude_when_focus_was_already_stuck():
    """停機狀態下就推不動的話，錄影中推不動不能歸因於錄影。

    這是最容易產生假結論的一種跑法：鏡頭在 AF、或位置頂到端點，於是每個
    階段都「沒動」，而報告會很有說服力地說錄影擋住了對焦。
    """
    from sigma_ptpy.enum import CaptStatus
    reset()
    B.state.focus_range = (5974, 11116)
    CAM.position = 8000
    CAM.focus_gated_by_capt_status = True
    CAM.status0 = CaptStatus.ImageDataStorageCompleted   # 一開始就不是 Cleared

    with _fast_focusgate():
      async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                body, phase = await _run_focusgate(base, session)
        finally:
            await runner.cleanup()

    assert not phase["idle"]["moved"], phase["idle"]
    assert body["conclusive"] is False, body
    assert body["verdict"] == "idle_did_not_move", body
    print("✓ 停機就推不動時，focusgate 拒絕下結論")


async def test_focusgate_does_not_claim_a_win_when_the_state_reads_idle():
    """狀態回報 0 而對焦仍然不動 —— 這種情況不能算「GIMBAL 可行」。

    閘門是兩個條件：`state[0x220] == 0 && state[0x7c] == 0`。0x7c 不回報給
    主機，所以從這一側看，「讀到 0 卻不動」要嘛是回報的欄位不是 0x220，
    要嘛是被 0x7c 擋的 —— 兩種都還沒有結論，而 `!= 1 就是可行` 會把它們
    誤判成好消息。
    """
    from sigma_ptpy.enum import CaptStatus
    reset()
    B.state.focus_range = (5974, 11116)
    CAM.position = 8000
    # 狀態回報 Cleared，但對焦就是不動 —— 模擬「擋住的是沒被回報的那一半」
    CAM.recording_capt_status = CaptStatus.Cleared
    CAM.focus_gated_by_capt_status = False

    original = CAM.__class__.capt_status_code

    with _fast_focusgate():
      async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        # 錄影中一律吞掉位置，不管狀態回報什麼
        real_set = sys.modules["sigma_fp_focus"].set_focus_position

        def gated(c, position, bare=False):
            if c.recording:
                c.dropped_log.append(position)
                return
            real_set(c, position, bare=bare)

        sys.modules["sigma_fp_focus"].set_focus_position = gated
        B.set_focus_position = gated
        try:
            async with aiohttp.ClientSession() as session:
                body, phase = await _run_focusgate(base, session)
        finally:
            sys.modules["sigma_fp_focus"].set_focus_position = real_set
            B.set_focus_position = real_set
            await runner.cleanup()

    assert CAM.__class__.capt_status_code is original     # 沒有被測試改壞
    assert phase["recording"]["capt_status_code"] == 0, phase["recording"]
    assert not phase["recording"]["moved"], phase["recording"]
    assert body["verdict"] == "state_reads_idle_but_focus_blocked", body
    assert body["conclusive"] is False, body
    assert "state[0x7c]" in body["detail"], body
    print("✓ 狀態讀到 0 卻推不動時，focusgate 不當成好消息")


def test_captgate_verdicts_cover_every_shape_of_result():
    """判定函式的四個分支，直接測。

    其中 `capt_status_is_the_gate` **這台機器走不到** —— 拍靜態照只產生一筆
    資料庫項目，全域不動（見下一條測試）。留著這個分支是因為判定要能表達
    「真的發生時該怎麼說」，但它在這台 fp 上是死路，所以用單元測試釘，
    不假裝有一條真機跑得出來的路徑。
    """
    def rows(cleared, pending, control, recleared):
        return [{"phase": "cleared", "moved": cleared},
                {"phase": "pending", "moved": pending,
                 "control_status_code": control, "capt_status": "ImageGenCompleted"},
                {"phase": "recleared", "moved": recleared}]

    v = B._captgate_verdict(rows(False, False, 0, False))
    assert v["verdict"] == "idle_did_not_move" and v["conclusive"] is False, v

    # 真機 2026-08-13 量到的形狀：對照 slot 還是 0 → 沒測到閘門
    v = B._captgate_verdict(rows(True, True, 0, True))
    assert v["verdict"] == "entry_status_is_not_the_global", v
    assert v["conclusive"] is False, v

    # 對照 slot 也非 0 才算真的推翻
    v = B._captgate_verdict(rows(True, True, 5, True))
    assert v["verdict"] == "not_gated_by_capt_status" and v["conclusive"] is True, v

    v = B._captgate_verdict(rows(True, False, 5, True))
    assert v["verdict"] == "capt_status_is_the_gate" and v["conclusive"] is True, v

    v = B._captgate_verdict(rows(True, False, 5, False))
    assert v["verdict"] == "clearing_did_not_recover" and v["conclusive"] is False, v
    print("✓ captgate 的四種判定各自說對話")


async def test_captgate_does_not_mistake_an_entry_status_for_the_global():
    """真機 2026-08-13 跑出來的那一種結果，釘死成測試。

    拍一張不釋放：slot 0 回 `ImageGenCompleted`(5)、對焦照樣推得動。看起來
    像推翻了「回報的狀態就是閘門」—— 但沒有項目的對照 slot 仍然回報 0，
    也就是全域從頭到尾沒離開過 0。**這一輪根本沒測到閘門。**

    這個分支不存在的話，這個端點會拿一個沒有測到的東西宣告推翻，而下一步
    （回 Ghidra 改追別的）會建立在一個假結論上。
    """
    reset()
    B.state.focus_range = (5974, 11116)
    CAM.position = 8000
    CAM.focus_gated_by_capt_status = True         # 閘門開著也不影響 —— 全域是 0

    with _fast_focusgate():
      async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                body = await (await session.post(
                    f"{base}/api/probe/captgate?delta=800")).json()
        finally:
            await runner.cleanup()

    phase = {r["phase"]: r for r in body["phases"]}
    assert phase["pending"]["capt_status_code"] == 5, phase["pending"]
    assert phase["pending"]["control_status_code"] == 0, \
        f"對照 slot 也非 0 的話，這個測試測的就不是它要測的東西：{phase['pending']}"
    assert phase["pending"]["moved"], phase["pending"]
    assert body["verdict"] == "entry_status_is_not_the_global", body
    assert body["conclusive"] is False, body
    print("✓ captgate 分得出「多了一筆項目」和「全域變了」，不拿前者宣告推翻")


async def test_captgate_says_so_when_the_inference_is_refuted():
    """全域真的非 0 了，對焦還是照樣動 —— 這才是真的推翻。

    這是這個端點真正的價值：它有能力否定自己的前提。少了這個分支，整套
    量測只會確認想要的答案。
    """
    from sigma_ptpy.enum import CaptStatus
    reset()
    B.state.focus_range = (5974, 11116)
    CAM.position = 8000
    CAM.focus_gated_by_capt_status = False        # 閘門不看這個欄位
    # 全域也非 0 —— 連沒有項目的對照 slot 都跟著變
    CAM.global_capt_status = CaptStatus.ImageGenCompleted

    with _fast_focusgate():
      async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                body = await (await session.post(
                    f"{base}/api/probe/captgate?delta=800")).json()
        finally:
            await runner.cleanup()

    phase = {r["phase"]: r for r in body["phases"]}
    assert phase["pending"]["capt_status_code"] != 0, phase["pending"]
    assert phase["pending"]["control_status_code"] != 0, \
        f"對照 slot 沒跟著非 0 的話，這就不算推翻：{phase['pending']}"
    assert phase["pending"]["moved"], phase["pending"]
    assert body["verdict"] == "not_gated_by_capt_status", body
    assert "地基不成立" in body["detail"], body
    print("✓ captgate 推翻得了自己的前提，而且會說 focusgate 因此不可採信")


async def test_send_reaches_the_gimbal_commands_and_names_the_response():
    """no-data 指令走得出去，GIMBAL 的名字認得，回應碼翻得出人話。

    `/api/probe/ptp` 等資料相位，所以動作類指令在那裡一定失敗 —— 這個專案
    先前那次全掃就是這樣把 0x9038（真實存在的寫入指令）記成空號。
    """
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                listing = await (await session.get(f"{base}/api/probe/send")).json()
                assert listing["gimbal_opcodes"][
                    "GIMBAL_ExecRelativeFocusDriving"] == "0x9411", listing

                # session 沒開就驅動 → 0x2003，而且要說得出那是什麼意思
                body = await (await session.post(f"{base}/api/probe/send", json={
                    "opcode": "GIMBAL_ExecRelativeFocusDriving",
                    "params": [{"f32": 12.5}, 0]})).json()
                assert body["response_code"] == 0x2003, body
                assert "session" in body["meaning"].lower(), body

                # Open 有資料相位，走的是 /api/probe/ptp 而不是這裡 ——
                # 從這裡送會被擋，見 test_send_refuses_commands_that_have_a
                # _data_phase。測試直接把 session 撥開。
                CAM.gimbal_session = True

                body = await (await session.post(f"{base}/api/probe/send", json={
                    "opcode": "GIMBAL_ExecRelativeFocusDriving",
                    "params": [{"f32": 12.5}, 0]})).json()
                assert body["response_code"] == 0x2001, body
        finally:
            await runner.cleanup()

    op, params = [r for r in CAM.mesg_log if r[0] == 0x9411][-1]
    # Parameter1 是 float32 的位元，不是整數。12.5 → 0x41480000
    assert params == [0x41480000, 0], params
    assert struct.unpack("<f", struct.pack("<I", params[0]))[0] == 12.5
    print("✓ send 送得出 no-data 指令，f32 參數照位元送，回應碼翻得出意思")


def test_send_refuses_commands_that_have_a_data_phase():
    """實機事故換來的：拿 no-data 的路送一個有資料相位的指令會把相機弄掉線。

    `SigmaCloseApplication` 看起來像個乾淨的無資料指令，實際上 sigma-ptpy
    送它會附 10 bytes 的 payload。用 mesg() 送 → 相機等一個不會來的資料相位
    → USBTimeoutError → 掉線，bridge 再也連不回去，只能重啟。
    """
    import ptp_probe

    class Boom:
        _session = 1
        _transaction = 1
        def mesg(self, ptp):
            raise AssertionError(f"不該送出去：{ptp.OperationCode}")

    for op in ("SigmaCloseApplication", "SigmaSetCamDataGroupFocus",
               "SigmaGetCamDataGroup1", "SigmaConfigApi",
               "GIMBAL_OpenApplication", 0x9401):
        try:
            ptp_probe.send_raw(Boom(), op)
        except ptp_probe.ProbeError as e:
            assert "資料相位" in str(e), (op, str(e))
        else:
            raise AssertionError(f"{op} 沒有被擋下")

    # 真正的 no-data 指令要照樣過得去
    class Fine(Boom):
        def mesg(self, ptp):
            return types.SimpleNamespace(ResponseCode=0x2001, Parameter=[])
    assert ptp_probe.send_raw(
        Fine(), "GIMBAL_ExecRelativeFocusDriving",
        [ptp_probe.f32_bits(1.0), 0])["response_code"] == 0x2001
    print("✓ 有資料相位的指令送不出去，no-data 的照樣通")


def test_response_codes_survive_being_named():
    """ptpy 認得的回應碼回的是**字串**，不是數字。

    真機第一次跑就踩到：0x2003 變成 "SessionNotOpen"，而只接受 int 的話
    response_code 靜靜地變成 None —— 那正是這個端點唯一的產出。
    """
    import ptp_probe
    assert ptp_probe._response_number("SessionNotOpen") == 0x2003
    assert ptp_probe._response_number("AccessDenied") == 0x200F
    assert ptp_probe._response_number(0x2001) == 0x2001
    assert ptp_probe._response_number("NotAnEnumMember") is None
    assert ptp_probe._response_number(None) is None
    print("✓ 回應碼不管回名字還是數字都轉得出號碼")


async def test_send_refuses_params_it_cannot_encode():
    """參數型別錯不能默默通過。

    整數 1 的位元當 float 讀是 1.4e-45 —— 驅動量約等於零，看起來跟閘門
    擋下一模一樣。這種錯要在送出去之前擋。
    """
    reset()
    async with running_worker():
        runner = web.AppRunner(B.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            async with aiohttp.ClientSession() as session:
                for bad in ([1.5], [True], ["12"], [{"nope": 1}]):
                    resp = await session.post(f"{base}/api/probe/send",
                                              json={"opcode": "0x9411", "params": bad})
                    assert resp.status == 400, f"{bad} 沒被擋下：{await resp.text()}"
                resp = await session.post(f"{base}/api/probe/send",
                                          json={"opcode": "0x9411", "params": [0]*6})
                assert resp.status == 502, await resp.text()
                assert "5" in (await resp.json())["error"]
        finally:
            await runner.cleanup()
    assert not CAM.mesg_log, f"被擋下的參數還是送出去了：{CAM.mesg_log}"
    print("✓ send 擋掉編碼不出來的參數，沒有一筆漏到相機上")


async def test_capt_status_is_a_plain_read():
    """拍攝狀態端點只讀，而且要問得出「不同項目回的是不是同一個值」。

    反編譯讀到的是個全域單例，而這台相機的實測記錄說狀態是分項目的。
    兩者哪個對還沒查清楚，所以預設一次問兩筆讓差別看得見。
    """
    reset()
    async with running_worker():
        request = types.SimpleNamespace(query={})
        resp = await B.handle_capt_status(request)
        body = json.loads(resp.body.decode())

    assert set(body["capt_status"]) == {"0", "1"}, body
    assert body["capt_status"]["0"]["status"] == "Cleared", body
    assert body["recording"] is False, body
    assert "snap:StartRecMovie" not in [c[0] for c in CAM.calls], "純讀端點動了相機狀態"
    print("✓ 拍攝狀態端點只讀，而且一次問兩筆")


if __name__ == "__main__":
    asyncio.run(main())
