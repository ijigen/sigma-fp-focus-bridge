#!/bin/bash
# sigma-fp-focus-ai 啟動腳本
#
#   ./run_mac.sh                        跟焦，Ctrl-C 結束
#   ./run_mac.sh --no-sweep             只跟焦，絕不拉焦
#   ./run_mac.sh --seconds 60 --record data/take1
#   ENTRY=calibrate.py ./run_mac.sh     建這顆鏡頭的曲線
#   ENTRY=look.py ./run_mac.sh          用眼睛看目前對得準不準
#
set -e
cd "$(dirname "$0")"

ENTRY="${ENTRY:-run.py}"
BRIDGE="http://localhost:1025"

# ── 不要 sudo ────────────────────────────────────────────────────────────
#
# bridge 需要 root 是因為要從 ptpcamerad 手上搶到 USB 相機。這支不碰 USB，
# 只跟 bridge 講 HTTP，所以完全不需要。
#
# 而且用了會壞事，壞得很安靜：.venv/ 和 ~/.sigma_fp_focus/ 會變成 root 所有，
# 之後不用 sudo 跑就寫不進學好的鏡頭曲線 —— 錯誤訊息只會說 permission
# denied，看不出來是這裡造成的。
if [ "$(id -u)" -eq 0 ]; then
  echo "不要用 sudo 跑這支。" >&2
  echo "需要 root 的是 bridge（它要搶 USB），這支只講 HTTP。" >&2
  echo "用 root 跑會讓 .venv/ 和 ~/.sigma_fp_focus/ 變成 root 所有。" >&2
  exit 1
fi

# ── venv ─────────────────────────────────────────────────────────────────
if [ ! -d ".venv" ]; then
  echo "==> 第一次啟動，建立 venv 並安裝依賴..."
  python3 -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt
fi

# ── 先確認 bridge 在跑 ───────────────────────────────────────────────────
#
# 不檢查的話得到的是一串 connection refused 的 traceback，讀起來像程式壞了，
# 而實際上只是忘記開 bridge。這是最常見的啟動失敗，值得一句人話。
if ! curl -sf -m 3 "$BRIDGE/api/status" >/dev/null 2>&1; then
  echo "連不上 bridge（$BRIDGE）。" >&2
  echo "先在另一個終端機開起來：" >&2
  echo "    sudo ../sigma-fp-bridge/dist/sigma-fp-bridge-macos-arm64" >&2
  echo "或跑原始碼： sudo ../sigma-fp-bridge/run_mac.sh" >&2
  exit 1
fi

echo "==> $ENTRY"
echo "    Ctrl-C 結束"
echo ""
exec .venv/bin/python "$ENTRY" "$@"
