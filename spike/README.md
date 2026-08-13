# spike/

一次性的探針，用來回答「值不值得動架構」這種問題。不是產品程式碼，不會進
執行檔，也不保證維護。

- `icprobe.swift` — ImageCaptureCore 能不能送 Sigma 的 vendor PTP opcode。
  能，而且不用 sudo。結果記在 `docs/GOTCHAS.md`。

  ```bash
  swiftc -O icprobe.swift -o icprobe && ./icprobe
  ```

  `./icprobe gimbal` 問的是另一件事：**沒有資料相位的指令送不送得出去、
  回應參數拿不拿得到。** 先前只驗過會回資料的指令，而 GIMBAL 那組十六個裡
  有十五個是 no-data，值放在回應參數裡。這決定 macOS 上還要不要 sudo ——
  行的話 ImageCaptureCore 可以當傳輸層，不行的話就只剩 libusb + sudo。

  這個子指令**不送 ConfigApi**：GIMBAL session 跟 API 模式互斥，實測 API
  模式開著時十六個指令全回 0x2003。跑之前要先關掉 bridge，它佔著 USB。
