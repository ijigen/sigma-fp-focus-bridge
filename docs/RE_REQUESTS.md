# 反編譯需求：Sigma fp 韌體 5.02

給接手反編譯的人。目標不是「把韌體讀懂」，是回答六個具體問題 —— 每一個都
擋著一個實作決定，而且每一個都在真機上量過一半。

**環境**：`ghidra_proj/SIGMAfp`，program `seg0_c0000000.bin`（base `0xC0000000`）；
資料段是 `seg1_c2ef6e00.bin`（base `0xC2EF6E00`）。

**已知的錨點**

| 位址 | 是什麼 |
|---|---|
| `0xC2F22F2C` | 指令描述子表起點，71 筆，每筆 16 bytes：`{u32 opcode, ptr handler, ptr name, ptr aux}` |
| `0xC04F5AE8` | `SetCamDataGroupFocus` (`0x9032`) 的對焦邏輯 |
| `0xC04EF000` | `GIMBAL_ExecRelativeFocusDriving` (`0x9411`) |
| `0xC04EF1F8` | `GIMBAL_ExecAbsoluteFocusDriving` (`0x9412`) |
| `0xC04EF7D0` | 兩條路徑共用的對焦驅動器 |
| `0xC035FFC0` | `0x9411` 最後呼叫的驅動函式，簽名看起來是 `(pulses, 0, 0)` |
| `0xC3033834` | captureState 全域（getter `FUN_c0017ac8` = base+0x18） |
| `0xC02DFFB0` / `0xC02DFFD0` | 對焦的近／遠端限位 |
| `0xC0501350` / `0xC0501508` | CamDataGroup TLV parser |

**格式要求**：每個結論標明是「反編譯確認」還是「推論」，並附位址。推論寫成
事實是這個專案代價最高的錯誤 —— 已經發生過兩次，一次讓相機掉線，一次讓文件
寫錯。不確定就寫不確定。

---

## 需求 1 — 全部 71 筆指令的資料相位（最高優先）

**問題**：每個 opcode 是 no-data、data-in、還是 data-out？

**為什麼擋著**：送錯相位會讓相機從 USB 上掉線，只能重啟。已經發生過 ——
`SigmaCloseApplication`(`0x902F`) 是 data-out，被當成 no-data 送出去，相機
等一個永遠不會來的資料相位，`USBTimeoutError` 之後掉線。

**線索**：描述子表的第 4 個欄位 `aux` 會分群，而且跟已量到的相位一致：

| aux | 筆數 | 已量到的相位 |
|---|---|---|
| `0xC0501EA8` | 9 | data-out（`SetCamDataGrp1-6`、`SnapCommand`、`SetCamDataGroupFocus`） |
| `0xC0501EC8` | 3 | data-out（`CloseApplication`、`SetCamDataGroupGPS`、`SetCamOpPermission`） |
| `0xC04EF528` | 15 | no-data（GIMBAL 全家，少 `0x9401`） |
| `0xC0501E28` | 18 | data-in |
| `0xC0501EE8` | 1 | data-in（`ConfigAPI`） |
| `0xC0501E48` | 13 | 未知（校正組 + `XC*`） |
| `0xC0501E68` | 11 | 未知 |
| `0xC0501E88` | 1 | 未知（`SetCamDataGroupMovie`） |

**要的東西**：讀那 8 個 `aux` 函式，判斷各自屬於哪一種相位，輸出全部 71 筆的
對照表（opcode、名稱、相位）。順帶說明 `aux` 到底是什麼 —— 是相位處理器、
參數描述子、還是別的。

`0xC0501E28` 和 `0xC0501E68` 都含 `Get*`，所以 `aux` 分的可能不只是相位；
如果是這樣，請說明第二個維度是什麼。

---

## 需求 2 — 對焦驅動器在移動中收到新目標會怎樣（決定跟焦迴路的形狀）

**問題**：馬達正在移動時，新的目標指令進來 —— 覆寫（轉彎）、排隊、還是丟棄？

**為什麼擋著**：`0x9032` 那條路實測**會靜靜丟掉**：一次 4000 單位的移動約
250 ms，而移動開始後 0/20/40/60/80/120/200 ms 送的指令全部消失，300 ms 送的
才生效。如果 `0x9412` 也一樣，跟焦程式就不能是「每格算一個目標送出去」，
必須是「預測一段軌跡、送完等它走完」—— 完全不同的演算法。

**要讀的**：`0xC04EF7D0`（共用驅動器）與 `0xC035FFC0`。具體問題：

1. 有沒有「馬達忙碌中」的狀態旗標？在哪？
2. 新目標進來時，那個旗標怎麼被檢查？丟棄、覆寫、還是排隊？
3. `0x9411` / `0x9412` 的 handler 有沒有在呼叫驅動器**之前**自己先檢查忙碌？
   （`0x9032` 是 ACK 之後丟掉，而 GIMBAL 的閘門會回傳狀態碼 —— 這個差別很重要）
4. 如果會丟棄：從主機端有沒有辦法知道被丟了？回應碼會不同嗎？

---

## 需求 3 — 對焦位置的限位從哪來，主機讀不讀得到

**問題**：近／遠端限位（`0xC02DFFB0` / `0xC02DFFD0`）的值存在哪，有沒有任何
opcode 讀得到？

**為什麼擋著**：跟焦程式需要鏡頭的有效範圍才能正規化輸出。目前唯一已知的來源
是 `GetCamCanSetInfo5`(`0x9030`)，但那是 API 模式專屬，而跟焦全程在 GIMBAL
模式。實測值：3168–14296（28mm 鏡頭）。

**要的東西**：
1. 限位是從鏡頭讀的還是查表的？換鏡頭會不會更新？
2. `GIMBAL_GetParameter`(`0x9432`) 或其他 `0x94xx` 指令拿得到嗎？
3. 送一個超出範圍的絕對位置給 `0x9412` 會怎樣 —— 夾住還是回 `0x200F`？
   （如果是夾住，主機就能靠「送 0 和送 65535 再讀回」自己探出範圍）

---

## 需求 4 — `GIMBAL_GetParameter` (`0x9432`) @ `0xC04EF560`

**問題**：它回什麼？為什麼連續呼叫會讓 PTP transaction 錯位？

**實測現象**：連續送同一個指令，回應開始比請求慢一拍，表現為交錯出現
`AttributeError: ResponseCode`（回應容器裡沒有 ResponseCode）。相機自己
恢復了，但這是掉線的前置狀態，所以列為不要碰。

**要的東西**：它的資料相位、參數格式、回傳內容。如果它真的有資料相位而我們
用 no-data 送它，那就解釋了錯位。

---

## 需求 5 — session 狀態機 `mgr[0x728]`

**問題**：這個欄位有哪些值、誰寫它、轉換條件是什麼？

**實測**：
- API 模式（`ConfigAPI` `0x9035` 開的）啟用時，十六個 GIMBAL 指令**全部**回 `0x2003`，
  連 `GIMBAL_OpenApplication`(`0x9401`) 自己也是
- `CloseApplication`(`0x902F`) 之後 `0x9401` 立刻成功
- 反過來不對稱：GIMBAL session 開著時送 `ConfigApi`，**會被收下並回 79 bytes 資料，
  但不生效** —— 整組 `0x90xx` 仍然回 0 bytes。關掉 GIMBAL 也不會讓它追溯生效，
  要再送一次 `ConfigApi`

**要的東西**：
1. `mgr[0x728]` 的值域與語意（已知：`0x9401` 要求 ==0，GIMBAL 的閘門 aux 要求 ==3）
2. 為什麼 `ConfigApi` 在 GIMBAL 開著時「成功但不生效」—— 它寫了什麼、少做了什麼？
3. **`ConfigAdjustment`(`0x9101`) 是不是第三個互斥的 session？** 指令表有三組平行的
   open/close（`ConfigAPI`/`CloseApplication`、`ConfigAdjustment`/`CloseAdjustment`、
   `GIMBAL_Open`/`GIMBAL_Close`），但只有前兩者的互斥被量過。

---

## 需求 6 — 機身按鍵被什麼鎖住

**問題**：哪個旗標讓機身按鍵失效？是哪一個 session 開啟時設的？

**實測**：API 模式會鎖住機身按鍵（已知），**GIMBAL session 也會**（原本以為
不會，實機打臉）。

**為什麼要問**：如果控制程式在錄影中掛掉，操作者沒辦法從機身停止錄影，只能
拔線或斷電。想知道有沒有辦法在開 session 時就保留停止錄影的按鍵，或者有沒有
一個「解鎖」指令可以在緊急時送。

---

## 需求 7（低優先）— 校正模式 `0x9101`–`0x910A`

**只要求分類，不要求細節。** 這一段是 `ConfigAdjustment` / `SaveAdjustmentData` /
`ResetCommand` / `SetCamAdjustmentStatus` —— 名字看起來會寫入逐機出廠校正。

**要的東西**：哪些是寫入、寫到哪裡（RAM 還是非揮發性記憶體）、有沒有任何一個
是不可逆的。目前的處理方式是「完全不碰」，但那是因為不知道，不是因為知道。

同樣低優先：`XC*`(`0x9201`–`0x9205`) 是什麼。看起來像內部除錯介面
（SetLong / GetLong / SetVar / GetVar / Execute），但那個猜測完全建立在
四個識別字上。
