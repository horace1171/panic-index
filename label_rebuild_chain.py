r"""label_rebuild_chain.py — AI 標記＋panic.json 重建（排程 Strata_PanicIndex_LabelRebuild，每日 06:30／18:30）

背景（2026-12-12）：標記鏈原本是手動排程，12/08 後沒跑→12/09–12/11 暴跌日留言沒標→
fear5／cp 崩塌→temp 虛低（12/11 顯示 58、正確 74）。本腳本把「標記→重建→push」自動化。

流程：ai_sentiment.py（增量標記、斷點續跑；引擎不可用＝exit≠0→不重建、保留舊 panic.json）
      → build_site.py（panic.json／channels.json／comments/）→ git add/commit/pull --rebase/push。
log：%TEMP%\agent_scratch\panic_index_label\run.log
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# 接手（2026-12-30）：路徑跨平台
REPO = Path(__file__).resolve().parent
PY = sys.executable
import shutil  # noqa: E402
GIT = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"
_SCRATCH = (Path(os.environ["TEMP"]) / "agent_scratch") if os.name == "nt" \
    else Path.home() / ".strata" / "agent_scratch"
LOGDIR = _SCRATCH / "panic_index_label"
LOGDIR.mkdir(parents=True, exist_ok=True)
LOG = LOGDIR / "run.log"


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def run(cmd: list[str], timeout: int, label: str) -> int:
    try:
        p = subprocess.run(cmd, cwd=str(REPO), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        tail = " | ".join((p.stdout or "").strip().splitlines()[-2:])[:250]
        log(f"{label} rc={p.returncode} {tail}")
        return p.returncode
    except Exception as e:  # noqa: BLE001
        log(f"{label} EXCEPTION {type(e).__name__}: {e}")
        return 99


def main() -> None:
    log("=== label+rebuild 開始 ===")
    rc = run([PY, str(REPO / "ai_sentiment.py")], 10800, "ai_sentiment")
    if rc != 0:
        log("標記失敗（引擎不可用／批次失敗）：保留既有 panic.json，不重建")
        log("=== 結束 ===")
        return
    rc = run([PY, str(REPO / "build_site.py")], 7200, "build_site")
    if rc != 0:
        log("=== 結束 ===")
        return
    subprocess.run([GIT, "-C", str(REPO), "add", "-A"], check=False)
    r = subprocess.run([GIT, "-C", str(REPO), "diff", "--cached", "--quiet"], check=False)
    if r.returncode == 0:
        log("無變更，不 push")
    else:
        subprocess.run([GIT, "-C", str(REPO), "commit", "-m",
                        f"auto label+rebuild {datetime.now():%Y-%m-%d %H:%M}"], check=False)
        subprocess.run([GIT, "-C", str(REPO), "pull", "--rebase", "origin", "main"], check=False)
        pp = subprocess.run([GIT, "-C", str(REPO), "push", "origin", "main"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        log(f"push exit={pp.returncode} {(pp.stderr or '').strip()[:200]}")
    log("=== 結束 ===")


if __name__ == "__main__":
    main()