# sigma-fp-bridge

**中文** · [English](README.en.md)

用 USB 控制 **Sigma fp** —— 對焦、曝光、錄影設定、錄影、連機拍攝 —— 從瀏覽器、
腳本、或任何講得了 HTTP 的東西。

<!-- GitHub 會把這個裸網址算繪成播放器，因為檔案是它自己託管的；
     指向 docs/demo.mp4 的相對路徑在 GitHub 和 Forgejo 上都不會播。
     檔案留在 docs/ 給在其他地方讀這個 repo 的人。 -->

https://github.com/user-attachments/assets/32b5e32b-f669-43c7-a34f-81bc41edbcac

*1:49 —— 對焦、點擊對焦、設定、錄影。
播不出來？[docs/demo.mp4](docs/demo.mp4)*

> 用 [Claude Code](https://claude.com/claude-code) 做的。協定的反向工程、函式庫
> 的修補、以及大部分程式碼，都是跟它結對寫出來的。

---

> ### 狀態：研究工具，不是相依套件
>
> 這是為了餵一套自動對焦系統而做的 —— live view 進來、對焦位置出去。
> **它做不到那件事，而原因在相機。** 透過 tethering API 送的對焦指令在錄影中
> 會被靜靜忽略；韌體刻意把它們擋在「拍攝狀態閒置」這道閘門後面。有第二個入口
> 在錄影中是通的，而那條路的 session 跟這個 bridge 持著的那個互斥。
>
> 所以自動對焦的工作整個搬走了 —— 影像走 HDMI、控制走 GIMBAL 指令。
> **兩端都不再經過這個 server。**
>
> 底下寫的功能它全都做得到，也做得好，沒有任何東西壞掉。但它已經不在任何人的
> 產品路線上，不該被當成 runtime 相依。活下來的是
> [協定文件](#活下來的東西)和產生它的那些探測工具。
> [完整的死因報告](#為什麼它不再是路線)。
>
> **它當初要餵的那套自動對焦系統現在在 [`focus-ai/`](focus-ai/)**，連同歷史一起
> 併進來了。之後的去向：
>
> | | |
> |---|---|
> | 錄影中控焦，走 GIMBAL 指令 | [**ijigen/sigma-fp-gimbal-ai**](https://github.com/ijigen/sigma-fp-gimbal-ai) |
> | 目前的方向 —— 韌體本身 | [**ijigen/fpSup**](https://github.com/ijigen/fpSup) |
>
> 第二次轉向是同一課上了兩遍：這個 repo 結束在黑盒量測結束的地方，而它解不掉的
> 那些問題，答案一直都寫在韌體裡讀得到。

---

## 跑起來

**1.** 從 [**Releases**](../../releases) 下載 `sigma-fp-bridge-v0.1.1-macos-arm64`。
給 **Apple Silicon** 的 Mac。Intel Mac 請[自己編譯](#從原始碼)。

**2.** 開相機，用 USB-C 線接上電腦。

**3.** 相機螢幕會問要怎麼連線。點 **Camera Control**。

**4.** 開終端機，貼上這四行：

```bash
cd ~/Downloads
chmod +x sigma-fp-bridge-v0.1.1-macos-arm64
xattr -d com.apple.quarantine sigma-fp-bridge-v0.1.1-macos-arm64
sudo ./sigma-fp-bridge-v0.1.1-macos-arm64
```

它會問你 Mac 的密碼。打字時什麼都不會顯示，那是正常的。

**5.** 在瀏覽器開這個：

```
http://localhost:1025/
```

完成。要停止的話在終端機按 `Ctrl` + `C`。

下次只需要最後一行。

### 如果不行

| | |
|---|---|
| *「無法打開，因為無法驗證開發者」* | 你跳過了 `xattr` 那行。跑一次再試。 |
| `Permission denied` | 你跳過了 `chmod` 那行。 |
| `Bad CPU type in executable` | Intel Mac。[從原始碼編譯](#從原始碼)。 |
| `No such file or directory` | 檔案不在 `~/Downloads`。`cd` 到你放的地方。 |
| 相機螢幕沒有跳選單 | 相機選單：**SYSTEM → USB Mode → Camera Control** |
| 相機上的按鍵沒反應 | 正常。在瀏覽器點 **Release to Body** 就會還給你。 |
| 瀏覽器什麼都沒有 | 等幾秒再重整。bridge 會自己一直重試。 |
| 1025 埠被佔用 | `SIGMA_BRIDGE_PORT=9000 sudo -E ./sigma-fp-bridge-v0.1.1-macos-arm64`，然後開 `http://localhost:9000/` |

<sub>執行檔是 ad-hoc 簽章、沒有公證，所以才需要那行 `xattr`。不想這樣做的話就
自己編譯，原始碼就在這裡。</sub>

---

## 它做得到什麼

**對焦** —— 把鏡頭馬達驅動到絕對位置，範圍是從裝著的鏡頭讀來的；拖曳時連續送出的
滑桿；MF / AF-S / AF-C；點預覽畫面放置對焦點，相機真正的 AF 區域會畫在畫面上；
對焦框大小、臉部與眼睛偵測。

**曝光與影像** —— 光圈、快門（速度或角度）、ISO、ISO 自動、曝光補償、測光、
白平衡與色溫、色彩模式、色彩空間、色調、鏡頭光學補償、DC 裁切、電子防手震、
HDR、補光。

**錄影** —— 開始與停止錄影；格式、解析度、位元深度、幀率、音訊；把錄好的 MOV
以約 56 MB/s 拉回來。

**靜態拍攝** —— 連機拍攝並下載到電腦，DNG 或 JPEG 或兩者，也可以選擇不寫進記憶卡。

**Live view** —— MJPEG，約 24 fps，那是相機回得出來的速度。

選項來自相機**當下**宣告它做得到的東西，而且每一次寫入都會讀回比對 —— 所以被
相機默默忽略的設定會被回報出來，而不是當成成功。

### 適用範圍

- **CINE 是測過的路徑。** STILL 也能用 —— 連機拍攝、DNG+JPEG、靜態專屬設定 ——
  但用得少很多。
- **macOS 是測過的平台。** 有 Linux 啟動腳本，理論上沒有東西擋著，但沒跑過。
- 一台機身、一顆鏡頭（45mm F2.8 DG DN）。你的行為不一樣的話，請開 issue。
- **UHD 12-bit CinemaDNG 透過 USB 拿不到**
  （[原因](docs/PROTOCOL.md#what-is-not-reachable)）。

---

## 為什麼它不再是路線

目標從來不是「用 HTTP 控相機」。是一套跟焦 AI：看畫面、決定焦點該在哪、驅動鏡頭。
這個 server 是那件事的管線，而下面每一條量出來的事實，都是管線被繞開的理由。

**錄影中沒辦法透過 tethering API 驅動對焦。** 指令被收下然後丟掉 —— 沒有錯誤、
對焦狀態回報閒置、模式旗標全對、鏡頭不動。停止錄影也不會恢復，只有 release 再
acquire 才解得開。反編譯韌體之後知道原因：`0x9032` 的處理器只有在拍攝狀態閒置時
才碰得到對焦驅動器。這是刻意的。tethering app 在相機靜止時拉焦；拍攝當下，fp
預期對焦屬於它自己的 AF 或鏡頭環。

**有第二個入口在錄影中是通的。** `GIMBAL_ExecAbsoluteFocusDriving`（`0x9412`）
驅動同一顆馬達、用同一個座標空間 —— 送 4000/12000/8000，讀回 4000/11999/8000 ——
而且在一段真的在錄的影片進行中驅動成功，實測，檔案已確認在記憶卡上。它的閘門比較
鬆，因為它本來就是給跟焦器用的，而跟焦器的定義就是在錄影中拉焦。

**但它的 session 跟這一個互斥。** tethering API 開著時，十六個 GIMBAL 指令全部
回 `0x2003`。在 GIMBAL session 裡面，整組 `0x90xx` 回 0 bytes：沒有 live view、
沒有設定、沒有對焦模式與區域、沒有影像傳輸。兩種 session 都鎖住機身按鍵。切換一次
約 750 ms —— 遠遠慢過 33 ms 的影格間隔，而且 `CloseApplication` 很可能會中斷錄影。

於是只剩一個二選一：**錄影中要 live view，還是要控焦。永遠不能兩者兼得。**

**所以那套自動對焦系統從別的地方拿影像。** 用 HDMI 擷取取代 live view、用 GIMBAL
指令取代這個 API。到這裡，迴路的兩端都不再碰這個 server。

**而最後一個留著它的理由也沒了。** 剩下的論點是「開拍前的設定需要 tethering API」
—— 曝光、格式、幀率。但 GIMBAL session 不會動使用者自己的設定，所以設定在機身上做
就好，而操作者本來就在那裡。唯一看起來真的只有 API 拿得到的東西 ——
`GetCamCanSetInfo5` 給的鏡頭對焦範圍 —— 結果驅動到兩端、讀回韌體夾住的值就有了。

不是「大致上多餘」，是零相依。

### 它當初要餵的那個 client：[`focus-ai/`](focus-ai/)

這份檔案開頭講的那套自動對焦系統不是假設 —— 它就在這個 repo 裡，連同它自己的歷史
一起併進來。它靠對焦位置跟著人臉，透過 HTTP 和 WebSocket，從不直接碰相機。三個
互補的訊號：臉在畫面上的寬度（有號、粗略）、散焦模糊（無號、精細）、以及線性預測
用來補相機管線的 135 ms 延遲。鏡頭自己的「臉寬 → 對焦位置」曲線是在一般使用中學
出來的，不需要操作者做任何校正步驟。

**看程式之前先讀 [`focus-ai/FINDINGS.md`](focus-ai/FINDINGS.md)。** 裡面有三條
**走不通**的光學路 —— 軸向色差、球面像差、像散，在這兩顆鏡頭上量出來全是零，所以
單張畫面看不出前焦還是後焦。那些否定結果比程式碼值錢，因為它們讓下一個人不必再量
一次。

它不再維護。錄影就是它停下來的地方：一個沒辦法在拍攝中拉焦的跟焦器不算做到那件事，
而那正是把所有東西推往下面那個方向的原因。

### 後來去了哪裡

那份工作變成了
[**ijigen/sigma-fp-gimbal-ai**](https://github.com/ijigen/sigma-fp-gimbal-ai) ——
HDMI 進、GIMBAL 指令出，迴路裡沒有任何 tethering API。
[docs/HANDOVER.md](docs/HANDOVER.md) 就是交接給它的東西：macOS 的傳輸層、構成整個
相機層的那七個指令、以及最花時間才找到的那些坑。

然後它又搬了一次。這個 repo 從外面答不出來的問題 —— 哪些指令帶資料相位、對焦
驅動器收到移動中送來的目標會怎樣、相機還接受什麼 —— 全部都在韌體裡讀得到，而讀
比探便宜也安全，畢竟猜錯的時候相機會從 USB 上掉線。那份工作是
[**ijigen/fpSup**](https://github.com/ijigen/fpSup)；
[docs/RE_REQUESTS.md](docs/RE_REQUESTS.md) 是它出發時的問題清單。

兩次轉向形狀一樣。[PROTOCOL.md](docs/PROTOCOL.md) 裡記錄的每一條被推翻的結論，
都是量一個黑盒然後過度推廣得來的；而最後每一條都是靠「讀」而不是「量」解決的。

### 活下來的東西

server 是可丟的那一部分。這些不是：

| | |
|---|---|
| **[docs/PROTOCOL.md](docs/PROTOCOL.md)** | 相機的協定，量出來的 —— 包含韌體自己那張 71 筆的指令表、GIMBAL 指令組、以及對焦的閘門 |
| **[docs/GOTCHAS.md](docs/GOTCHAS.md)** | 陷阱，每一條都是付過代價的 |
| `ptp_probe.py` | 原始 opcode 探測，兩種資料相位都有，附上那道「送錯就會讓相機掉線」的防護 |
| `sigma_fp_focus.open_camera` | USB backend 選擇、libusb fallback、從 `ptpcamerad` 手上搶裝置 |
| `tests/fake_camera.py` | 每一個量到的相機行為，包括那些出乎意料的 |

信任任何東西之前先看 PROTOCOL.md 的來源標記：**[M]** 真機量到、**[D]** 從韌體讀出、
**[?]** 推論且未驗證。這個區分存在的理由是，早期草稿裡一條沒標的推論後來被證明是
錯的。

### 它現在還適合做什麼

沒有任何東西退步。如果你要用 HTTP 控制一台 fp —— 連機拍攝、設定、live view、
錄影、協定研究 —— 它做得到，而且那些探測端點讓下一輪反向工程很便宜。它只是不是
那個在拍攝中拉焦的東西。

---

## 文件

| | |
|---|---|
| **[docs/API.md](docs/API.md)** | 每一個端點與 WebSocket 訊息 |
| **[docs/PROTOCOL.md](docs/PROTOCOL.md)** | 相機的 PTP 協定，量出來的 |
| **[docs/GOTCHAS.md](docs/GOTCHAS.md)** | 陷阱，最可能踩到的排前面 |
| **[docs/HANDOVER.md](docs/HANDOVER.md)** | 給接手做跟焦工具的人：macOS 的傳輸層，以及實際驅動 GIMBAL 指令組會發生什麼 |
| **[docs/RE_REQUESTS.md](docs/RE_REQUESTS.md)** | 韌體還要回答什麼，以及每一項各自擋著什麼 |

要自己寫一套實作的話：先 GOTCHAS，再 PROTOCOL。協定只是工，陷阱才是花時間的地方。

```bash
curl http://localhost:1025/api/status
curl -X POST http://localhost:1025/api/focus -H 'Content-Type: application/json' \
     -d '{"position": 8500}'
curl -X POST http://localhost:1025/api/settings -H 'Content-Type: application/json' \
     -d '{"iso": 400, "shutter_angle": 180}'
curl -X POST http://localhost:1025/api/record/start
```

---

## 從原始碼

`run_mac.sh` 跑的是原始碼，不是執行檔 —— 改程式的時候用這個。兩者都需要 `sudo`，
理由是同一個而且跟打包無關。

```bash
git clone https://github.com/ijigen/sigma-fp-bridge.git
cd sigma-fp-bridge
sudo ./run_mac.sh                # 第一次會建立 venv
.venv/bin/python diagnose.py     # 只讀相機，不會驅動馬達
```

不需要 Homebrew：[`libusb-package`](https://pypi.org/project/libusb-package/)
附帶一份 libusb 並以絕對路徑載入，而這件事很重要，因為
[`sudo` 會剝掉 `DYLD_*`](docs/GOTCHAS.md#2-sudo-strips-dyld_)。

打包成單一檔案：

```bash
.venv/bin/python -m pip install pyinstaller
.venv/bin/python -m PyInstaller sigma-fp-bridge.spec
```

產出是 `dist/sigma-fp-bridge-v<版本>-<os>-<arch>`，單一檔案，約 10 MB。版本來自
`mac_bridge_server.py` 裡的 `VERSION`；os 與 arch 來自你編譯的那台機器，不是常數。
它會被附在 release 上；它不進版控，因為樹裡的 binary 每個 clone 的人都會下載，
而幾乎沒有人要。

測試不需要相機 —— 有一台假的頂著：

```bash
for t in tests/test_*.py; do .venv/bin/python "$t"; done
```

---

## 怎麼組起來的

```
瀏覽器 ──HTTP/WS──┐
腳本   ──HTTP─────┤
                   ▼
            mac_bridge_server.py     aiohttp；單一 asyncio loop
                   │
            CameraWorker             獨佔相機的單一執行緒，
                   │                 帶優先權與逾時
                   ▼
            sigma_fp_focus.py        vendor PTP：對焦、設定、拍攝
            camera_settings.py       設定表、APEX 換算
            movie_settings.py        DataGroupMovie
            recording.py             錄影、列舉、下載
            capture.py               連機拍攝
            ifd.py                   線上的編碼
                   │
                   ▼
              sigma-ptpy → ptpy → pyusb → libusb → Sigma fp
```

USB PTP 一次只跑一個 transaction，所以相機存取全部序列化到單一 worker。請求帶著
優先權 —— 對焦指令排在 live view 影格前面 —— 而過期的影格請求會被丟掉而不是排隊。
某個操作卡住時，`/api/status` 仍然答得出來，並指出它卡在哪一步。

---

## 貢獻

最有用的是我沒有的硬體。對焦範圍、`GET /api/dump/info5` 的輸出、任何行為不一樣的
東西。

尤其是對 [PROTOCOL.md](docs/PROTOCOL.md) 的更正 —— 那全部是在一台機身上量的，
而量過一次不等於為真。

---

MIT —— 見 [LICENSE](LICENSE)。與 SIGMA 無關。
