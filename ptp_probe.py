#!/usr/bin/env python3
"""原始 PTP 探測：指定 opcode 和參數，把相機回的位元組原封不動拿回來。

存在的理由是成本。這個專案的協定工作幾乎都是同一個循環：猜一個參數、改
程式、重啟 bridge、看結果。重啟要人工介入，於是每個猜測都很貴，貴到會讓人
傾向「先寫好一個假設再驗證」—— 而那正是這個專案一路踩坑的來源。

有了這個端點，一次重啟之後就能連續試幾十種組合。

⚠️ 這是研究工具，不是一般功能：
  - 亂送 opcode 有機會讓相機不再回應（已經發生過，見 CameraStuck）
  - 只做 data-in（recv）。要送資料給相機的指令不從這裡走。
"""
from __future__ import annotations

import struct
from typing import Any


class ProbeError(RuntimeError):
    """探測失敗。"""


def known_opcodes() -> dict[str, int]:
    """sigma-ptpy 認得的 Sigma 專屬 opcode。

    從 construct Enum 的對應表直接讀，不掃原始碼。原本是用正規表示式掃
    sigma_ptpy 的 .py 檔 —— 那在打包成單一執行檔之後整個垮掉：bundle 裡
    只有編譯過的模組，沒有 .py，掃出來是空的，於是每個 opcode 都變成
    「unknown opcode」。原始碼跑得好好的，只有使用者下載的那份壞掉。
    """
    from sigma_ptpy.sigma_ptp import SigmaPTP

    # 不呼叫 __init__ —— 那會去開 USB 裝置，而這裡只想要一張表
    enum = SigmaPTP.__new__(SigmaPTP)._OperationCode()
    return {name: code for name, code in enum.encoding.items()
            if str(name).startswith("Sigma")}


def recv_raw(cam, opcode, params: list[int] | None = None) -> bytes:
    """發一個 data-in 的 PTP 指令，回傳未經解析的 payload。

    Args:
        opcode: sigma-ptpy 的 OperationCode 名稱（例如 "SigmaGetMovieFileInfo"），
            或直接給數值（例如 0x9010）來探未文件化的指令。ptpy 的
            OperationCode 是 construct 的 Enum 且 default=Pass，未知數值會原樣
            通過，所以數字送得出去。
        params: 指令參數。空的話送不帶參數的版本 —— 有些指令的差別就在這裡。

    ⚠️ 用數值探未知 opcode 是有風險的：沒辦法知道那是讀取還是寫入指令，而這台
    相機對不該收的指令的反應包括「USB 逾時後掉線」，只能靠斷電復原。

    已經掃過的空號（fp 韌體 5.02）：

      **0x902C → 變更通知（已驗證）。**85 bytes 的 IFD，tag 4 是一串讀取類
          opcode，而那串會隨相機操作改變：

              起點        [CaptStatus, 0x902E]
              改 ISO 後    [CaptStatus, 0x902E, GetCamDataGroupFocus]
              移動對焦後    [GetDG2, CaptStatus, 0x902E, GetCamCanSetInfo5]

          tag 1 跟著清單長度走（72 → 78 → 80），是 payload 大小。
          ⚠️ 保留：bridge 背景一直在輪詢對焦，所以「清單會變」是確定的，
          「哪一項對應哪個動作」不是 —— 沒辦法把單一項目歸因到單一操作。

          對 bridge 的實際價值：目前是定時重讀全部設定，有了它可以只重讀
          被點名的那幾組。

      **0x9039 → 有內容，25 bytes 的 IFD**：DataLength=20、一個 entry，
          tag 1 是 UInt8，值 0。單一旗標，意義不明。完整位元組：
          14 00 00 00 01 00 00 00 01 00 01 00 01 00 00 00 00 00 00 00 00 00 00 00 18

      0x902C 原始內容：

          tag 1  UInt32 = 84
          tag 2  UInt16 = 1
          tag 3  UInt16 = 0
          tag 4  UInt16 x6 = 0x9013 0x9014 0x9015 0x9023 0x9027 0x902E
          tag 5  UInt16 x0 = 空

          tag 4 全部是**讀取類 opcode**（GetCamDataGroup2/3/4/5、
          GetCamCaptStatus，加上未文件化的 0x902E）。這個形狀最像變更通知
          ——「這幾樣變了，該重讀」。相機 SDK 常見的模式，主機不必輪詢全部。
          尚未驗證：改一個設定之後再問一次，看清單會不會跟著變。

          附帶價值：0x902E **每一份清單裡都有**，但不論什麼時機、帶什麼參數
          （[0] [1] [0x902E] [1,0]）讀它都是空的。相機持續點名一個永遠沒有
          內容的東西，這點還沒解釋。

      0x9010, 0x9011, 0x901A → 正常完成但 payload 永遠 0 bytes。
          帶參數也試過（[0] [1] [2] [0,0] [1,0] [0xFFFFFFFF]），全部一樣。
      0x9020, 0x9021, 0x9025, 0x9026, 0x902E → 同上，空 payload。
      0x901E, 0x901F → AttributeError: Data（回應裡沒有資料相位）。
      0x901D, 0x9038 → USBTimeoutError，相機掉線，只能斷電。
      0x903A → USBTimeoutError，相機掉線。
      0x903B ~ 0x9042 → AttributeError: Data（沒有資料相位），而且相機安然無恙。

    掃描到此完整（0x9010 ~ 0x9042）。結論：除了 0x902C 之外沒有任何未文件化的
    指令提供得出內容，也沒有任何跟外接 SSD 或 USB 模式有關的東西。

    位置值得記：0x902C 就在 0x902D（GetPictFileInfo2）前面，0x902E 在後面。

    ⚠️ **上面那句「完整」只對讀取類成立，而且範圍比想像的窄。** 這個函式只做
    data-in，所以一個沒有資料相位的動作指令會被記成失敗 —— 分不出「沒有這個
    指令」和「有，但它不吐資料」。

    韌體反編譯把這件事釘死了：**0x9038 是 GPS 指令**，而上面掃描的紀錄是
    「USBTimeoutError，相機掉線，只能斷電」。指令是存在的，掉線只是因為我們
    對一個寫入類指令等了一個永遠不會來的資料相位。所以這裡每一條「掉線」和
    「沒有資料相位」都不能讀成「空號」。

    還活著的候選（正常完成、沒有資料相位、相機安然無恙）：0x901E、0x901F、
    0x903B ~ 0x9042。而且掃的時候參數全是空的或 0。

    **而且 0x9010~0x9042 這個範圍本身就不完整。**韌體裡至少還有 0x9109 與
    0x9433（SetGpsParam），都在掃描範圍外。GIMBAL 系列若共用一個 0x94xx
    opcode，這裡從來沒碰過它。

    Raises:
        ProbeError: opcode 名稱不認得，或相機拒絕。
    """
    from construct import Container

    if isinstance(opcode, str):
        if opcode not in known_opcodes():
            raise ProbeError(f"unknown opcode: {opcode}")
    elif isinstance(opcode, int):
        if not 0x1000 <= opcode <= 0xFFFF:
            raise ProbeError(f"opcode out of range: 0x{opcode:04x}")
    else:
        raise ProbeError("opcode must be a name or a number")
    ptp = Container(
        OperationCode=opcode,
        SessionID=cam._session,
        TransactionID=cam._transaction,
        Parameter=list(params or []),
    )
    try:
        return bytes(cam.recv(ptp).Data)
    except Exception as e:
        raise ProbeError(f"{type(e).__name__}: {e}") from e


#: GIMBAL 指令組。**來源是韌體 v5.02 自己的指令表**，不是 sigma-ptpy —— 那個
#: 函式庫完全不知道有這一組。表在 seg1 的 data 段（0xC2F23124 起），每筆 16
#: bytes 的 {u32 opcode, ptr handler, ptr name, ptr aux}，名字是相機自己的。
#:
#: 這一組存在的意義：對焦驅動有兩個進入點，而它們的閘門不同。
#: SetCamDataGroupFocus(0x9032) 要求拍攝狀態 == 0，錄影必擋；GIMBAL 的
#: Exec*FocusDriving 只要求 != 1。雲台跟焦器本來就要在錄影中拉焦。
GIMBAL_OPCODES = {
    "GIMBAL_OpenApplication": 0x9401,
    "GIMBAL_CloseApplication": 0x9402,
    "GIMBAL_GetCamState": 0x9403,
    "GIMBAL_SetCamFocusAllowance": 0x9404,
    "GIMBAL_GetFocusPosition": 0x9405,
    "GIMBAL_ExecRelativeFocusDriving": 0x9411,
    "GIMBAL_ExecAbsoluteFocusDriving": 0x9412,
    "GIMBAL_StartAutoFocus": 0x9413,
    "GIMBAL_StopAutoFocus": 0x9414,
    "GIMBAL_StartStillCapture": 0x9421,
    "GIMBAL_StopStillCapture": 0x9422,
    "GIMBAL_StartMovieRecording": 0x9423,
    "GIMBAL_StopMovieRecording": 0x9424,
    "GIMBAL_ShiftParameter": 0x9431,
    "GIMBAL_GetParameter": 0x9432,
    "GIMBAL_SetGpsParam": 0x9433,
}

#: GIMBAL 的 handler 到處用這四個回應碼（韌體反編譯確認）。標準 PTP 的名字
#: 跟韌體實際的用法不完全一樣 —— 0x200F 標準叫 AccessDenied，這裡的意思是
#: 「閘門擋下」；0x2019 標準叫 DeviceBusy，這裡是一般失敗。照韌體的用法寫。
RESPONSE_CODES = {
    0x2001: "OK",
    0x2003: "GIMBAL session 沒開，或狀態不對（標準名 SessionNotOpen）",
    0x200F: "閘門擋下 —— 模式／對焦許可／拍攝狀態（標準名 AccessDenied）",
    0x2019: "一般失敗（標準名 DeviceBusy）",
}


def _response_number(raw) -> int | None:
    """把 ptpy 回的 ResponseCode 轉成數字。

    ptpy 的 ResponseCode 是 construct 的 Enum，認得的值回**字串名字**、
    認不得的原樣通過。只接受 int 的話，`0x2003` 會變成 "SessionNotOpen"
    然後 response_code 靜靜地變成 None —— 而回應碼正是這個函式唯一的產出。
    """
    if isinstance(raw, int):
        return raw
    if raw is None:
        return None
    try:
        from sigma_ptpy.sigma_ptp import SigmaPTP
        enc = SigmaPTP.__new__(SigmaPTP)._ResponseCode().encoding
        val = enc.get(str(raw))
        return int(val) if isinstance(val, int) else None
    except Exception:
        return None


def f32_bits(value: float) -> int:
    """把 float 轉成它的 IEEE-754 位元，當 u32 送。

    `GIMBAL_ExecRelativeFocusDriving`(0x9411) 的 Parameter1 是 **float32 的
    位元**，不是整數脈衝 —— handler 從 obj+0x0C 讀 4 bytes 當 float 用。
    這跟 Absolute(0x9412) 不一樣，那個的同一個位置直接當整數位置。

    送錯型別不會有明顯症狀：整數 1 的位元當 float 讀是 1.4e-45，驅動量約等於
    零，看起來就像「指令被吃掉了」—— 跟閘門擋下無法分辨。
    """
    return int.from_bytes(struct.pack("<f", float(value)), "little")


#: 有資料相位、**不能**走 send_raw 的指令。
#:
#: 這張表是實機事故換來的：`SigmaCloseApplication` 其實是 data-out（送一個
#: 10 bytes 的 payload），拿 mesg() 送它，相機會等一個永遠不會來的資料相位，
#: 然後 USB 逾時、掉線、bridge 再也連不回去。
#:
#: 名稱規則：sigma-ptpy 的 SigmaGet* 全是 data-in；下面列的是 data-out。
#: GIMBAL 那組唯一有資料相位的是 0x9401（回機型／序號／協定版本）。
_DATA_OUT = {
    "SigmaCloseApplication", "SigmaSnapCommand", "SigmaSetCamClockAdj",
    "SigmaSetCamDataGroup1", "SigmaSetCamDataGroup2", "SigmaSetCamDataGroup3",
    "SigmaSetCamDataGroup4", "SigmaSetCamDataGroup5",
    "SigmaSetCamDataGroupFocus", "SigmaSetCamDataGroupMovie",
}
_DATA_IN_OPCODES = {0x9401}          # GIMBAL_OpenApplication


def _has_data_phase(opcode) -> str | None:
    """這個 opcode 有資料相位嗎？有的話回傳它是哪一種，給錯誤訊息用。"""
    if isinstance(opcode, str):
        if opcode in _DATA_OUT:
            return "data-out"
        if opcode.startswith("SigmaGet") or opcode == "SigmaConfigApi":
            return "data-in"
        if opcode == "GIMBAL_OpenApplication":
            return "data-in"
    elif opcode in _DATA_IN_OPCODES:
        return "data-in"
    return None


def send_raw(cam, opcode, params: list[int] | None = None,
             force: bool = False) -> dict:
    """發一個**沒有資料相位**的 PTP 指令，回傳回應碼與回應參數。

    `recv_raw()` 等資料相位，所以一個 no-data 的動作指令在那裡會被記成失敗
    —— 分不出「沒有這個指令」和「有，但它不吐資料」。這個專案先前那次
    0x9010–0x9042 全掃就是這樣把 0x9038（SetCamDataGroupGPS，真實存在的
    寫入指令）記成「相機掉線的空號」。

    ⚠️ **這是會讓相機做事的指令，不是讀取。** 韌體裡的指令表已經確認
    0x901D 是 ClearImageDBAll —— 那會清掉整個影像資料庫。送之前先確認
    opcode 是什麼。

    Args:
        opcode: 名稱或數值。
        params: 最多 5 個 u32。float 型別的參數要先過 f32_bits()。
    """
    from construct import Container

    if isinstance(opcode, str):
        # GIMBAL 的名字先查 —— sigma-ptpy 的表裡沒有它們，直接查會被當成
        # 未知名稱擋掉，而那是這一組唯一的用途。
        if opcode in GIMBAL_OPCODES:
            opcode = GIMBAL_OPCODES[opcode]
        elif opcode not in known_opcodes():
            raise ProbeError(f"unknown opcode: {opcode}")
    elif isinstance(opcode, int):
        if not 0x1000 <= opcode <= 0xFFFF:
            raise ProbeError(f"opcode out of range: 0x{opcode:04x}")
    else:
        raise ProbeError("opcode must be a name or a number")

    phase = _has_data_phase(opcode)
    if phase and not force:
        name = opcode if isinstance(opcode, str) else f"0x{opcode:04x}"
        raise ProbeError(
            f"{name} 有 {phase} 的資料相位，不能從這裡送。"
            f"{'用 /api/probe/ptp（data-in）' if phase == 'data-in' else ''}"
            "拿 mesg() 送一個有資料相位的指令，相機會等一個不會來的相位、"
            "USB 逾時然後掉線 —— SigmaCloseApplication 就是這樣掛掉一次的。")

    params = list(params or [])
    if len(params) > 5:
        raise ProbeError("PTP 一個指令最多 5 個參數")
    for p in params:
        if not isinstance(p, int) or not 0 <= p <= 0xFFFFFFFF:
            raise ProbeError(f"參數要是 u32：{p!r}")

    ptp = Container(
        OperationCode=opcode,
        SessionID=cam._session,
        TransactionID=cam._transaction,
        Parameter=params,
    )
    try:
        resp = cam.mesg(ptp)
    except Exception as e:
        raise ProbeError(f"{type(e).__name__}: {e}") from e

    raw = getattr(resp, "ResponseCode", None)
    code = _response_number(raw)
    return {
        "response": str(raw),
        "response_code": code,
        "meaning": RESPONSE_CODES.get(code) if code is not None else None,
        "params": [int(x) for x in (getattr(resp, "Parameter", None) or [])],
    }


def drain_events(cam, seconds: float = 2.0, interval: float = 0.05) -> list[dict]:
    """把相機發出的 PTP 事件收集一段時間。

    ptpy 有一條背景執行緒在輪詢事件端點並丟進佇列，這裡只是把佇列讀乾淨 ——
    **不對相機發任何指令**，所以錄影期間呼叫是安全的，也不會佔住 worker。

    用途：錄影當下相機有沒有主動說些什麼？影片檔案要到錄完才登錄，所以如果
    真有「邊錄邊取」的機制，事件是唯一還沒排除的入口。
    """
    import time

    out: list[dict] = []
    deadline = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < deadline:
        try:
            evt = cam.event(wait=False)
        except Exception as e:
            out.append({"error": f"{type(e).__name__}: {e}"})
            break
        if evt is None:
            time.sleep(interval)
            continue
        out.append({
            "code": str(getattr(evt, "EventCode", None)),
            "session": getattr(evt, "SessionID", None),
            "transaction": getattr(evt, "TransactionID", None),
            "params": [int(x) for x in (getattr(evt, "Parameter", None) or [])],
        })
    return out


def describe(raw: bytes) -> dict[str, Any]:
    """把 payload 攤成方便肉眼比對的幾種視角。"""
    words = [int.from_bytes(raw[i:i + 4], "little")
             for i in range(0, len(raw) - 3, 4)]
    return {
        "bytes": len(raw),
        "raw_hex": raw.hex(),
        "ascii": "".join(chr(b) if 32 <= b < 127 else "." for b in raw),
        "uint32_le": words,
        "all_zero": raw == b"\x00" * len(raw),
    }
