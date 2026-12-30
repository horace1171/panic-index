r"""update_panic_index.py — 恐慌指數網站資料更新（排程 06:00／18:00）

流程：三頻道近 WINDOW_DAYS 天影片留言重抓（留言會累積，舊檔先刪再抓）
     → 日彙總（含加權與「前一晚 VIX」對照）→ data/daily.json → git commit + push。
全史資料（若存在）：%TEMP%\agent_scratch\_keep\yt_comments_full\<channel>\comments\
滚动视窗：%TEMP%\agent_scratch\_keep\yt_comments_recent\<channel>\comments\
log：%TEMP%\agent_scratch\panic_index_update\run.log
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent
for _tp in (Path.home() / "Documents/Strata/Workspace/工具",
             Path(__file__).resolve().parent / "tools"):
    if (_tp / "yt_comments.py").exists():
        sys.path.insert(0, str(_tp))
        break
import yt_comments as yc  # noqa: E402

TOOLS = Path(yc.__file__)
# 接手（2026-12-30）：scratch 根——Windows＝%TEMP%\agent_scratch；Linux＝~/.strata/agent_scratch
_SCRATCH = (Path(os.environ["TEMP"]) / "agent_scratch") if os.name == "nt" \
    else Path.home() / ".strata" / "agent_scratch"
KEEP = _SCRATCH / "_keep"
RECENT = KEEP / "yt_comments_recent"
FULL = KEEP / "yt_comments_full"
LOGDIR = _SCRATCH / "panic_index_update"
LOGDIR.mkdir(parents=True, exist_ok=True)
LOG = LOGDIR / "run.log"
CHANNELS = [("s178", "哲哲"), ("gooaye", "股癌"), ("daren888", "陳昆仁")]
import shutil  # noqa: E402
GIT = shutil.which("git") or r"C:\Program Files\Git\cmd\git.exe"
WINDOW_DAYS = 10


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def refresh_recent(handle: str) -> None:
    d = RECENT / handle
    lst = d / "list"
    lst.mkdir(parents=True, exist_ok=True)
    cdir = d / "comments"
    cdir.mkdir(parents=True, exist_ok=True)
    since = (date.today() - timedelta(days=WINDOW_DAYS)).isoformat()
    subprocess.run([sys.executable, str(TOOLS), "list", handle, "--since", since,
                    "--out", str(lst), "--no-exact"], check=False)
    ids = (lst / "window_ids.txt").read_text(encoding="utf-8").split() if (lst / "window_ids.txt").exists() else []
    log(f"{handle}: 近 {WINDOW_DAYS} 天清單 {len(ids)} 支")
    for vid in ids:  # 留言會累積 → window 內的舊檔先刪再抓
        f = cdir / f"new_{vid}.json"
        if f.exists():
            f.unlink()
    if ids:
        (lst / "ids.txt").write_text("\n".join(ids), encoding="utf-8")
        subprocess.run([sys.executable, str(TOOLS), "fetch", str(lst / "ids.txt"),
                        "--out", str(cdir), "--workers", "4"], check=False)


def day_stats(handle: str, files: dict[str, Path]) -> dict[str, dict]:
    loyal, compl = yc.word_sets(handle)
    out: dict[str, dict] = defaultdict(lambda: {"n": 0, "top": 0, "q": 0, "bull": 0, "bear": 0,
                                                "compl": 0, "loyal": 0, "views": 0, "authors": set()})
    for vid, f in files.items():
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        up = d.get("upload_date")
        if not up:
            continue
        r = out[up]
        r["views"] += d.get("view_count") or 0
        for c in d.get("comments") or []:
            t = c.get("text") or ""
            if yc.is_cta(t) or c.get("author_is_uploader"):
                continue
            r["n"] += 1
            r["top"] += 1 if c.get("parent") in (None, "root") else 0
            r["q"] += 1 if ("？" in t or "?" in t) else 0
            r["bull"] += any(x in t for x in yc.BULL)
            r["bear"] += any(x in t for x in yc.BEAR)
            r["compl"] += any(x in t for x in compl)
            r["loyal"] += any(x in t for x in loyal)
            r["authors"].add(c.get("author"))
    return out


def collect(handle: str) -> dict[str, dict]:
    """全史＋滚动视窗合并（同支影片以视窗较新的为准）。"""
    files: dict[str, Path] = {}
    for base in (FULL / handle / "comments", RECENT / handle / "comments"):
        if base.exists():
            for f in base.glob("new_*.json"):
                files[f.stem[4:]] = f
    return day_stats(handle, files)


def main() -> None:
    log("=== 更新開始 ===")
    for handle, _ in CHANNELS:
        try:
            refresh_recent(handle)
        except Exception as e:  # noqa: BLE001
            log(f"{handle}: 重抓失败 {type(e).__name__}: {e}")
    twii = yc.yahoo_chart("^TWII", "10y")
    sys.path.insert(0, str(REPO))
    import twii_backfill as tbf
    twii = tbf.fill(twii)   # Yahoo 斷供時用 Google Finance 補近端日線（2026-12-11）
    vix = yc.yahoo_chart("^VIX", "10y")
    vix_days = sorted(vix)
    import bisect

    def prev_night(k: str):
        i = bisect.bisect_left(vix_days, k)
        return vix_days[i - 1] if i > 0 else None

    days = set()
    per_channel: dict[str, dict] = {}
    for handle, label in CHANNELS:
        st = collect(handle)
        days.update(st)
        per_channel[handle] = {"label": label, "days": st}
    payload = {"generated_at": datetime.now().isoformat(timespec="seconds"),
               "window_days": WINDOW_DAYS, "channels": {}}
    for k in sorted(days):
        row = {"twii": twii.get(k), "vix_prev": vix.get(prev_night(k)) if prev_night(k) else None}
        entry: dict = {}
        for handle, label in CHANNELS:
            r = per_channel[handle]["days"].get(k)
            entry[handle] = None if r is None else {
                "n": r["n"], "top": r["top"], "q": r["q"], "bull": r["bull"], "bear": r["bear"],
                "compl": r["compl"], "loyal": r["loyal"], "views": r["views"], "authors": len(r["authors"])}
        payload["channels"][k] = {"market": row, "by_channel": entry}
    data_dir = REPO / "data"
    data_dir.mkdir(exist_ok=True)
    # 2026-12-24 搬機：全史留言快取（yt_comments_full）沒隨備份过来，本地只會有
    # 滚动视窗的 days → 與既有 daily.json 合併（新抓的日覆盖、舊日保留），避免歷史被洗掉
    dp = data_dir / "daily.json"
    if dp.exists():
        try:
            old = json.loads(dp.read_text(encoding="utf-8"))
            for k, v in (old.get("channels") or {}).items():
                payload["channels"].setdefault(k, v)
        except Exception:  # noqa: BLE001
            pass
    (data_dir / "daily.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    log(f"data/daily.json 写入（{len(days)} 個上傳日＋保留舊日）")
    subprocess.run([GIT, "-C", str(REPO), "add", "-A"], check=False)
    r = subprocess.run([GIT, "-C", str(REPO), "diff", "--cached", "--quiet"], check=False)
    if r.returncode == 0:
        log("無變更，不 push")
    else:
        subprocess.run([GIT, "-C", str(REPO), "commit", "-m",
                        f"auto update {datetime.now():%Y-%m-%d %H:%M}"], check=False)
        subprocess.run([GIT, "-C", str(REPO), "pull", "--rebase", "origin", "main"], check=False)
        p = subprocess.run([GIT, "-C", str(REPO), "push", "origin", "main"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        log(f"push exit={p.returncode} {(p.stderr or '').strip()[:300]}")
    log("=== 更新結束 ===")


if __name__ == "__main__":
    main()