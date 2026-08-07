"""方法版號的登記處與檢查器。**結論會過期，這支程式是唯一會告訴你的東西。**

    .venv/bin/python methods.py            列出所有方法，並檢查 FINDINGS
    .venv/bin/python methods.py --list     只列方法

## 為什麼需要它

這個專案的結論散在文件裡，而它們的地基（解碼方式、銳利度算子、擬峰方法…）
會被改。改的人不會記得去翻兩千行找出哪些結論死了。

實際發生過：`sharpness.gray()` 從「一律半尺寸解碼」改成「160 px 以下全尺寸」，
那一刻「峰的半高全寬 500」就死了（實際 375）—— 但沒有任何一條文件被改，而
`hunt.FINE_RATE = 2800` 到現在還建立在那個死掉的數字上。

**版號抓的是「地基動了」，抓不到「當初就量錯」。** 後者要靠重驗（`重驗` 欄）
和「這個測試可能怎麼騙你」那一行。三個機制各抓一種死法。

## 怎麼用

每個擁有方法的模組在檔頭宣告：

    METHODS = {
        "解碼": (2, "160 px 以下全尺寸；v1 一律半尺寸"),
    }

**行為變了就 +1。** 改名字、搬位置、重構都不算。

**引用的版號是「量測當時那一版」。** 版號一動，舊結論就被列出來 —— 那不是
錯誤，是要求你去確認它在新版下還成不成立。確認過就把引用改成新版號；確認不了
就讓它一直亮著。

**版號描述的是「哪一版程式」，不是「跑了哪個分支」。** 踩過：`解碼 v2` 只在
160 px 以下的框才走全尺寸，於是我把用大框量的新結論標成 `解碼 v1` —— 檢查器
立刻報「要重測」，而那三條其實是在 v2 上量的。分支不是版本。

`FINDINGS.md` 的每一條結論宣告它用了什麼：

    方法   解碼 v2 ｜ 銳利度算子 v1

版號對不上就是要重測。引用到沒有程式的方法 —— 例如「絕對刻度」（再模糊 σ，
量過但那十五行從來沒有被 commit）—— 一律報成**無法重驗**，而且永遠不准升到
第 3 類（使用者確認過的結論）。
"""
from __future__ import annotations

import argparse
import ast
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent
FINDINGS = ROOT / "FINDINGS.md"

#: 只認全形或半形直線當分隔，避免把說明文字吃進來。
_SEP = re.compile(r"[｜|]")
#: 「名字 v3」——名字可以含中文括號。
_CITE = re.compile(r"^\s*(.+?)\s*v(\d+)\s*$")


def registry():
    """掃出所有模組宣告的方法。**用 ast 讀，不 import** —— import 會跑到
    numpy / PIL，而這支檢查器要能在沒有環境的地方跑。"""
    found: dict[str, tuple[int, str, str]] = {}
    for p in sorted(ROOT.rglob("*.py")):
        if ".venv" in p.parts or p.name == "methods.py":
            continue
        try:
            tree = ast.parse(p.read_text())
        except SyntaxError:
            continue
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            if not any(getattr(t, "id", None) == "METHODS" for t in node.targets):
                continue
            try:
                table = ast.literal_eval(node.value)
            except ValueError:
                continue
            rel = str(p.relative_to(ROOT))
            for name, (ver, why) in table.items():
                if name in found:
                    print(f"!! 「{name}」被宣告兩次："
                          f"{found[name][1]} 和 {rel}", file=sys.stderr)
                found[name] = (ver, rel, why)
    return found


def citations():
    """從 FINDINGS 抓出每條結論引用的方法。回傳 (引用, 讀不懂的)。

    **讀不懂的一定要報出來。** 踩過：方法欄寫成「解碼 v1（當時是半尺寸）」，
    正規式吃不到，於是那條結論被**靜靜跳過** —— 檢查器回報「全部對得上」，
    而它其實根本沒檢查那一條。一個會漏報的檢查器比沒有檢查器更糟。
    """
    if not FINDINGS.exists():
        return [], []
    out, bad, title = [], [], "（檔案開頭）"
    for line in FINDINGS.read_text().splitlines():
        if line.startswith("#"):
            title = line.lstrip("#").strip()
        elif line.strip().startswith("方法"):
            body = line.strip()[2:].strip()
            if body.startswith("（"):      # 「（無 —— 用眼睛驗的）」
                continue
            for part in _SEP.split(body):
                m = _CITE.match(part)
                if m:
                    out.append((title, m.group(1), int(m.group(2))))
                elif part.strip():
                    bad.append((title, part.strip()))
    return out, bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="只列方法")
    args = ap.parse_args()

    reg = registry()
    print(f"── 方法登記（{len(reg)} 個）"
          f"{'─' * max(0, 46 - len(str(len(reg))))}")
    for name, (ver, rel, why) in sorted(reg.items()):
        print(f"  {name:<14} v{ver}  {rel}")
        print(f"  {'':<14}      {why}")
    if args.list:
        return 0

    cites, bad = citations()
    print(f"\n── FINDINGS 的引用（{len(cites)} 條）{'─' * 30}")
    for title, part in bad:
        print(f"  ? 讀不懂  {title}")
        print(f"           「{part}」—— 格式要是「名字 v3」，這一條沒有被檢查")
    if not cites:
        print("  一條都沒有 —— FINDINGS 還沒改成新格式。")
        print("  在每條結論下加一行：  方法   解碼 v2 ｜ 銳利度算子 v1")
        return 0

    stale, missing = [], []
    for title, name, ver in cites:
        if name not in reg:
            missing.append((title, name))
        elif reg[name][0] != ver:
            stale.append((title, name, ver, reg[name][0]))

    for title, name, was, now in stale:
        print(f"  ⚠ 要重測  {title}")
        print(f"           「{name}」v{was} → v{now}：{reg[name][2]}")
    for title, name in missing:
        print(f"  ✗ 無法重驗  {title}")
        print(f"             「{name}」沒有任何程式宣告它 —— "
              f"產生這個數字的程式沒有留下來")
    if not stale and not missing:
        print("  全部對得上。")
    return 1 if (stale or missing or bad) else 0


if __name__ == "__main__":
    sys.exit(main())
