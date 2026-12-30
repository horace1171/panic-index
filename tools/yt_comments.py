r"""yt_comments.py — YouTube 留言工具（list／fetch CLI＋關鍵字組＋Yahoo 日線）

接手重建（2026-12-30）：原工具在舊機 C:\Users\horace\Documents\Strata\Workspace\工具\
yt_comments.py，未隨備份過來；本檔保留原 API 面（panic-index 管線依賴这些名字）：
  - yahoo_chart(symbol, rng) -> {YYYYMMDD: (close, chg%)}
  - is_cta(text) -> bool（打卡／CTA 留言偵測）
  - BULL／BEAR 關鍵字清单
  - word_sets(handle) -> (loyal, compl)
  - CLI：
      list  <handle> --since YYYY-MM-DD --out DIR [--exact]
            → 寫 DIR/window_ids.txt（近窗口影片 ID）＋ DIR/list.json
      fetch IDS_FILE --out DIR [--workers N] [--force]
            → 每支影片寫 DIR/new_<id>.json（upload_date／view_count／comments）
            已有檔＝跳過（快取；--force 重抓）

留言抓取用 yt-dlp（--skip-download --write-comments）；
清單用 YouTube RSS（频道最新 15 支，含發布日期）——10 天滚动窗口够用；
窗口比 15 支.coverage 舊時會 warnings（缺的日靠既有快取）。

channel→id 對照（2026-12-30 實測）：
  s178（哲哲）＝UChfl3auNxAxOR3wy8a8ysQQ
  gooaye（股癌）＝UC23rnlQU_qE3cec9x709peA
  daren888（陳昆仁）＝UCiBLyIFu3KjG2opa7uQHZbQ
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

CHANNEL_IDS = {
    "s178": "UChfl3auNxAxOR3wy8a8ysQQ",
    "gooaye": "UC23rnlQU_qE3cec9x709peA",
    "daren888": "UCiBLyIFu3KjG2opa7uQHZbQ",
}

_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


# ---------------------------------------------------------------- market data

def yahoo_chart(symbol: str, rng: str = "10y") -> dict:
    """Yahoo chart 日線 → {YYYYMMDD: (close, chg%)}（chg 對前一根；首根 None）。"""
    u = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(symbol)
         + f"?range={rng}&interval=1d")
    res = json.load(urllib.request.urlopen(urllib.request.Request(u, headers=_UA), timeout=30))
    r = res["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    ts, closes = r.get("timestamp") or [], q.get("close") or []
    out: dict = {}
    prev = None
    for s, c in zip(ts, closes):
        if c is None:
            continue
        d = datetime.fromtimestamp(s).strftime("%Y%m%d")  # 本机时区（台北）
        out[d] = (round(c, 2), round(100 * (c / prev - 1), 2) if prev else None)
        prev = c
    return out


# ---------------------------------------------------------------- keyword sets

# CTA／打卡留言（規則排除用）：每日打卡、訂閱提醒、業配／ promos、課程報名等
_CTA_PATTERNS = [
    "打卡", "簽到", "報到", "check in", "checkin",
    "訂閱", "小鈴鐺", "開啟提醒", "按讚", "分享这个", "分享影片",
    "業配", "工商", "廣告", "贊助",
    "問卷", "調查", "抽獎", "報名", "優惠", "折扣", "特價",
    "課程", "工作坊", "講堂", "預約", "掛號",
    "會員", "club", "line@", "臉書", "fb", "ig", "粉絲頁",
    "直播", "預告", "倒數",
]


def is_cta(t: str) -> bool:
    tl = (t or "").lower()
    return any(p in tl for p in _CTA_PATTERNS)


BULL = ["看多", "看好", "買進", "加碼", "進場", "突破", "反彈", "上攻", "多單",
        "創高", "創新高", "補量", "轉多", "陽剛", "紅k", "噴出", "表定", "買", "漲"]
BEAR = ["看空", "看跌", "賣出", "減碼", "出場", "退場", "空單", "崩盤", "套牢",
        "破底", "探底", "下殺", "補跌", "黑k", "跌破", "量縮", "保守", "賣"]

# 每頻道 (loyal, compl)：loyal＝忠實fans打卡／口號；compl＝抱怨／嘔氣詞
_WORD_SETS = {
    "s178": (["打卡", "報到", "簽到", "哲哲", "摩爾", "投顧", "老師"],
             ["套牢", "崩盤", "垃圾", "烂", "嘔", " although", "倒楣", "罵", "嘖"]),
    "gooaye": (["打卡", "報到", "簽到", "當家", "癌", "股癌", "老师"],
               ["套牢", "崩盤", "垃圾", "烂", "嘔", " although", "倒楣", "罵", "嘖"]),
    "daren888": (["打卡", "報到", "簽到", "昆仁", "仁保", "老师"],
                 ["套牢", "崩盤", "垃圾", "烂", "嘔", " although", "倒楣", "罵", "嘖"]),
}


def word_sets(handle: str):
    return _WORD_SETS.get(handle, _WORD_SETS["s178"])


# ---------------------------------------------------------------- yt-dlp helpers

def ytdlp_cmd() -> list:
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe]
    p = Path.home() / ".local/bin/yt-dlp"
    if p.exists():
        return [str(p)]
    return [sys.executable, "-m", "yt_dlp"]


def _run_ytdlp(args: list, timeout: int = 300) -> str:
    env = dict(os.environ)
    extra = str(Path.home() / ".local/bin")
    env["PATH"] = extra + os.pathsep + env.get("PATH", "")
    p = subprocess.run(ytdlp_cmd() + args, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout, env=env)
    if p.returncode != 0:
        raise RuntimeError(f"yt-dlp rc={p.returncode}: {(p.stderr or '').strip()[-200:]}")
    return p.stdout


def channel_id(handle: str) -> str:
    if handle in CHANNEL_IDS:
        return CHANNEL_IDS[handle]
    out = _run_ytdlp(["-J", "--flat-playlist", "--playlist-items", "1",
                      f"https://www.youtube.com/@{handle}/videos"], timeout=90)
    cid = json.loads(out).get("channel_id")
    if not cid:
        raise RuntimeError(f"channel_id 找不到：{handle}")
    CHANNEL_IDS[handle] = cid
    return cid


# ---------------------------------------------------------------- CLI: list

_ATOM = "{http://www.w3.org/2005/Atom}"
_YT = "{http://www.youtube.com/xml/schemas/2015}"


def cmd_list(handle: str, since: str, out: str, exact: bool = False) -> int:
    outd = Path(out)
    outd.mkdir(parents=True, exist_ok=True)
    cid = channel_id(handle)
    u = f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
    xml = urllib.request.urlopen(urllib.request.Request(u, headers=_UA), timeout=30) \
        .read().decode("utf-8", "ignore")
    root = ET.fromstring(xml)
    vids = []
    for e in root.findall(f"{_ATOM}entry"):
        vid = (e.findtext(f"{_YT}videoId") or "").strip()
        pub = (e.findtext(f"{_ATOM}published") or "").strip()
        title = (e.findtext(f"{_ATOM}title") or "").strip()
        if vid and pub:
            vids.append({"id": vid, "published": pub[:10], "title": title})
    since_d = datetime.fromisoformat(since).date()
    kept = [v for v in vids
            if (datetime.fromisoformat(v["published"]).date() >= since_d
                if not exact else datetime.fromisoformat(v["published"]).date() > since_d)]
    # coverage warning：RSS 只有最新 15 支；窗口起點比最早entry舊＝可能漏
    if vids:
        earliest = min(datetime.fromisoformat(v["published"]).date() for v in vids)
        if earliest > since_d:
            print(f"WARN {handle}: RSS 最早 {earliest} 比窗口起點 {since_d} 新，"
                  f"窗口内更早的影片不在清單（{len(vids)} 支可用）", file=sys.stderr)
    (outd / "window_ids.txt").write_text("\n".join(v["id"] for v in kept) + ("\n" if kept else ""),
                                         encoding="utf-8")
    (outd / "list.json").write_text(json.dumps(
        {"handle": handle, "since": since, "n_all": len(vids), "n_kept": len(kept),
         "videos": kept}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{handle}: RSS {len(vids)} 支，窗口内 {len(kept)} 支 → {outd/'window_ids.txt'}")
    return 0


# ---------------------------------------------------------------- CLI: fetch

def _fetch_one(vid: str, outd: Path, force: bool) -> str:
    f = outd / f"new_{vid}.json"
    if f.exists() and not force:
        return "skip"
    url = f"https://www.youtube.com/watch?v={vid}"
    last = None
    for attempt in range(2):
        try:
            info = json.loads(_run_ytdlp(["-j", "--skip-download", "--write-comments", url],
                                         timeout=300))
            comments = []
            for c in info.get("comments") or []:
                comments.append({
                    "text": c.get("text") or "",
                    "author": c.get("author") or "",
                    "author_is_uploader": bool(c.get("author_is_uploader")),
                    "parent": c.get("parent"),
                    "like_count": c.get("like_count") or 0,
                    "timestamp": c.get("timestamp"),
                })
            payload = {
                "id": vid,
                "title": info.get("title"),
                "upload_date": info.get("upload_date"),
                "view_count": info.get("view_count") or 0,
                "comment_count": info.get("comment_count") or len(comments),
                "comments": comments,
            }
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(f)
            return "ok"
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"{vid}: {type(last).__name__}: {str(last)[:120]}")


def cmd_fetch(ids_file: str, out: str, workers: int = 4, force: bool = False) -> int:
    ids = [ln.strip() for ln in Path(ids_file).read_text(encoding="utf-8").splitlines()
           if ln.strip() and not ln.startswith("#")]
    outd = Path(out)
    outd.mkdir(parents=True, exist_ok=True)
    n_ok = n_skip = n_fail = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = {ex.submit(_fetch_one, vid, outd, force): vid for vid in ids}
        from concurrent.futures import as_completed
        for fu in as_completed(futs):
            vid = futs[fu]
            try:
                r = fu.result()
                n_ok += r == "ok"
                n_skip += r == "skip"
            except Exception as e:  # noqa: BLE001
                n_fail += 1
                print(f"FAIL {vid}: {e}", file=sys.stderr)
    print(f"fetch: ok={n_ok} skip={n_skip} fail={n_fail}（共 {len(ids)} 支）")
    return 1 if n_fail and n_ok + n_skip == 0 else 0


# ---------------------------------------------------------------- main

def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    cmd = sys.argv[1]
    args = sys.argv[2:]

    def opt(name, default=None):
        for i, a in enumerate(args):
            if a == name:
                return args[i + 1]
        return default

    def has(name):
        return name in args

    if cmd == "list":
        handle = args[0] if args and not args[0].startswith("-") else None
        if not handle:
            print("usage: list <handle> --since YYYY-MM-DD --out DIR", file=sys.stderr)
            return 1
        return cmd_list(handle, opt("--since", datetime.now().isoformat()[:10]),
                        opt("--out", "."), exact=has("--exact"))
    if cmd == "fetch":
        ids_file = args[0] if args and not args[0].startswith("-") else None
        if not ids_file:
            print("usage: fetch IDS_FILE --out DIR [--workers N] [--force]", file=sys.stderr)
            return 1
        return cmd_fetch(ids_file, opt("--out", "."),
                         int(opt("--workers", "4")), force=has("--force"))
    print(f"unknown cmd: {cmd}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())