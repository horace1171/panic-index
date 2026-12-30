r"""post_fetch_chain.py — 全史抓取完成後自動接：AI 判讀 → 指數計算 → 網站更新 → push

由排程 Strata_PanicIndex_PostFetch 觸發（manual，跑一次守一整夜）。
等待：%TEMP%\agent_scratch\yt_comments_full\run.log 出現「全部完成」且排程非 Running（最多 48h，每 5 分鐘 poll）
AI：呼叫 ai_sentiment.py（可續跑）；引擎掛掉（exit 2）每 15 分鐘重試，最多 96 次
建站：build_site.py → data/panic.json；git add/commit/pull --rebase/push
log：%TEMP%\agent_scratch\panic_index_chain\run.log；完成寫 DONE 旗標
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

# 接手（2026-12-30）：路徑跨平台
REPO = Path(__file__).resolve().parent
PY = sys.executable
import shutil  # noqa: E402
_SCRATCH = (Path(os.environ["TEMP"]) / "agent_scratch") if os.name == "nt" \
    else Path.home() / ".strata" / "agent_scratch"
FETCH_LOG = _SCRATCH / "yt_comments_full" / "run.log"
CHAINDIR = _SCRATCH / "panic_index_chain"
CHAINDIR.mkdir(parents=True, exist_ok=True)
LOG = CHAINDIR / "run.log"
DONE = CHAINDIR / "DONE.flag"
GIT = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"


def _full_fetch_script() -> Path:
    """全史抓取腳本位置（舊機路徑／本機候選；接手 2026-12-30）。"""
    return next((p for p in (
        Path.home() / "Documents/Strata/Workspace/股票相關/腳本/yt_comments_full.py",
        Path(r"C:\Users\horace\Documents\Strata\Workspace\股票相關\腳本\yt_comments_full.py"),
    ) if p.exists()), Path.home() / "Documents/Strata/Workspace/股票相關/腳本/yt_comments_full.py")


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def run(cmd: list[str], timeout: int = 7200) -> int:
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    tail = (p.stdout or "").strip().splitlines()[-3:]
    log("  cmd exit=%s %s" % (p.returncode, " | ".join(tail)[:300]))
    return p.returncode


def fetch_state() -> str:
    """Windows：排程狀態；Linux：看全史抓取程序是否跑中（Running／Ready）。"""
    if os.name == "nt":
        p = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "(Get-ScheduledTask -TaskName 'Strata_YTcomments_full').State"],
                           capture_output=True, text=True, timeout=60)
        return (p.stdout or "").strip()
    import glob as _g
    for p in _g.glob("/proc/[0-9]*/cmdline"):
        try:
            if "yt_comments_full" in Path(p).read_bytes().decode("utf-8", "ignore"):
                return "Running"
        except Exception:  # noqa: BLE001
            continue
    return "Ready"


def fetch_got() -> int:
    """run.log 最后一次「全部完成 got=N」的 N；没有＝-1。"""
    import re
    if not FETCH_LOG.exists():
        return -1
    ms = re.findall(r"全部完成 got=(\d+)",
                    FETCH_LOG.read_text(encoding="utf-8", errors="replace"))
    return int(ms[-1]) if ms else -1


def wait_fetch() -> bool:
    t0 = time.time()
    retrig = 0
    while time.time() - t0 < 48 * 3600:
        got = fetch_got()
        st = fetch_state()
        if got >= 3000 and st != "Running":
            log(f"全史抓取完成（got={got}，task={st}）")
            return True
        if st != "Running":
            if retrig < 6:
                retrig += 1
                fullpy = _full_fetch_script()
                if fullpy and fullpy.exists():
                    if os.name == "nt":
                        subprocess.run(["powershell", "-NoProfile", "-Command",
                                        "Start-ScheduledTask -TaskName 'Strata_YTcomments_full'"],
                                       capture_output=True, text=True, timeout=120)
                    else:
                        subprocess.Popen([PY, str(fullpy)], stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
                    log(f"抓取不足（got={got}，task={st}）→ 重触发续抓（{retrig}/6；fetch 有快取会自动跳过已抓的）")
                    time.sleep(60)
                    continue
                log(f"抓取不足（got={got}）且找不到全史抓取腳本 → chain 结束，明日人工检查")
                return False
            log(f"重触发 {retrig} 次仍不足（got={got}），chain 结束，明日人工检查")
            return False
        log(f"等待抓取中…（task={st}，got={got}，已等 {(time.time()-t0)/3600:.1f}h）")
        time.sleep(300)
    log("等待超過 48h，放棄")
    return False


def ai_loop() -> bool:
    for i in range(96):
        rc = run([PY, str(REPO / "ai_sentiment.py")], timeout=12 * 3600)
        if rc == 0:
            return True
        log(f"AI 判讀 exit={rc}（2=引擎不可用），15 分鐘後重試（{i+1}/96）")
        time.sleep(900)
    return False


def build_and_push() -> None:
    run([PY, str(REPO / "build_site.py")])
    run([GIT, "-C", str(REPO), "add", "-A"])
    r = subprocess.run([GIT, "-C", str(REPO), "diff", "--cached", "--quiet"], check=False)
    if r.returncode != 0:
        run([GIT, "-C", str(REPO), "commit", "-m", f"panic index full build {datetime.now():%Y-%m-%d %H:%M}"])
    for attempt in range(3):
        run([GIT, "-C", str(REPO), "pull", "--rebase", "origin", "main"])
        rc = run([GIT, "-C", str(REPO), "push", "origin", "main"])
        if rc == 0:
            log("push 成功")
            return
        log(f"push 失败，重試 {attempt+1}/3")
        time.sleep(60)
    log("push 失敗（資料留本機，明日可手動補 push）")


def main() -> None:
    if DONE.exists():
        log("DONE 旗標已存在，不重跑")
        return
    log("=== chain 開始 ===")
    if not wait_fetch():
        return
    # 補抓一輪：首輪常有瞬時失敗（限速／网络抖动→JSONDecodeError），
    # fetch 有快取會跳過已抓的、只重抓缺的；失敗影片實測可 recovered。
    fullpy = _full_fetch_script()
    if Path(fullpy).exists():
        log("補抓一輪（重跑 fetch：已抓跳過、失敗重抓）…")
        run([PY, fullpy], timeout=8 * 3600)
    else:
        log(f"警告：找不到 {fullpy}，跳過補抓")
    if not ai_loop():
        log("AI 判讀未完成（引擎长期不可用），chain 结束，明日重试")
        return
    build_and_push()
    DONE.write_text(datetime.now().isoformat(), encoding="utf-8")
    log("=== chain 完成 ===")


if __name__ == "__main__":
    main()