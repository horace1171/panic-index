r"""build_site.py — 恐慌指數計算＋網站資料產生（data/panic.json）

輸入：ai_sentiment.py 的 labels.jsonl＋三頻道留言（full＋recent 合并）＋Yahoo ^TWII/^VIX
口徑（v1，全部寫進 panic.json.defs 顯示在頁面上）：
  - 留言先排除 CTA 打卡／頻道本人；AI 标签 rel（股市/離題/spam）×sent（恐慌/看空/看多/焦慮/中立/NA）
  - 恐慌群＝sent∈{恐慌,焦慮}；fear5＝5 個交易日滚动和；百分位＝與過去 ≤250 個交易日比（至少 60 天才出數）
  - 週六/休日上傳→歸到下一个交易日（連假留言當 monday 新聞）
  - temp＝(留言百分位＋前一晚VIX百分位)/2；tail_x＝fear5÷過去250日最大 fear5（無上限）
  - 閘門 dd60＝加權收盤距 60 日高點跌幅≤-10%；dual＝dd60 達標且留言百分位≥90
  - 回測 v1：事件日（temp≥90 穿越、dual episode 起点）往前 5/20/60 報酬＋跌深配對（dd60 最近 10 日、排除事件±20日）
盲測原則：情緒标签在判讀時不看市場資料；市場對照全部是这里事後 join。
"""
from __future__ import annotations

import bisect
import hashlib
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime
from pathlib import Path

for _tp in (Path.home() / "Documents/Strata/Workspace/工具",
             Path(__file__).resolve().parent / "tools"):
    if (_tp / "yt_comments.py").exists():
        sys.path.insert(0, str(_tp))
        break
import yt_comments as yc  # noqa: E402

# 接手（2026-12-30）：路徑跨平台——repo＝本腳本所在；scratch＝Windows %TEMP%／Linux ~/.strata
REPO = Path(__file__).resolve().parent
_SCRATCH = (Path(os.environ.get("TEMP", "")) / "agent_scratch") if os.name == "nt" \
    else Path.home() / ".strata" / "agent_scratch"
KEEP = _SCRATCH / "_keep"
AIDIR = _SCRATCH / "panic_index_ai"
CHANNELS = ["s178", "gooaye", "daren888"]
FEAR = {"恐慌", "焦慮"}


def norm(t):
    return re.sub(r"\s+", " ", t or "").strip()


def load_labels():
    lab = {}
    p = AIDIR / "labels.jsonl"
    if p.exists():
        for ln in p.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
                lab[r["h"]] = (r.get("rel", "unparsed"), r.get("sent", "NA"))
            except Exception:
                continue
    return lab


def comment_files():
    """{channel: {vid: path}}，recent 覆盖 full。"""
    out = {}
    for h in CHANNELS:
        files = {}
        for base in (KEEP / "yt_comments_full" / h / "comments",
                     KEEP / "yt_comments_recent" / h / "comments"):
            if base.exists():
                for f in base.glob("new_*.json"):
                    files[f.stem[4:]] = f
        out[h] = files
    return out


def yahoo_ohlc(symbol, rng="10y"):
    """Yahoo chart 日線 OHLC → {YYYYMMDD: [open, high, low, close]}（給網站 K 線用）。"""
    u = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(symbol)
         + f"?range={rng}&interval=1d")
    res = json.load(urllib.request.urlopen(
        urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=30))["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    ts = res["timestamp"]
    out = {}
    for i, s in enumerate(ts):
        if q["close"][i] is None:
            continue
        d = datetime.fromtimestamp(s).strftime("%Y%m%d")
        vals = []
        ok = True
        for k in ("open", "high", "low", "close"):
            v = (q.get(k) or [None] * len(ts))[i]
            if v is None:
                ok = False
                break
            vals.append(round(v, 2))
        if ok:
            out[d] = vals
    return out


def main():
    labels = load_labels()
    cfiles = comment_files()
    twii = yc.yahoo_chart("^TWII", "10y")
    vix = yc.yahoo_chart("^VIX", "10y")
    ohlc = yahoo_ohlc("^TWII")
    sys.path.insert(0, str(REPO))
    import twii_backfill as tbf
    twii = tbf.fill(twii, ohlc)   # Yahoo 斷供時用 Google Finance 補近端日線（2026-12-11）
    days = sorted(twii)
    didx = {d: i for i, d in enumerate(days)}
    vdays = sorted(vix)

    # 搬機（2026-12-24）：舊機 %TEMP% 的留言語料與 labels.jsonl 沒隨備份過來，
    # 本地語料只剩滚动视窗 → 歷史日沿用舊 panic.json（BASE），只有新語料日重算。
    BASE = {}
    BASEFIRST = None
    BASEVIDS = 0
    _bp = REPO / "data" / "panic.json"
    if _bp.exists():
        try:
            _bj = json.loads(_bp.read_text(encoding="utf-8"))
            for _row in _bj.get("series", []):
                BASE[_row["d"]] = _row
            BASEFIRST = (_bj.get("stats") or {}).get("first_comment_day")
            BASEVIDS = (_bj.get("stats") or {}).get("videos") or 0
        except Exception:  # noqa: BLE001
            BASE = {}

    # PTT Stock 板情緒（v2 新元件）：盤中＋盤後合計每日恐慌數 → fear5 → 百分位
    ptt_panic = {}
    # 接手（2026-12-30）：PTT 資料來源候選（舊機路徑／本機／環境變數指定），沒有就跳過
    ptt_json = next((p for p in (
        Path(os.environ["PANIC_PTT_JSON"]) if os.environ.get("PANIC_PTT_JSON") else None,
        Path.home() / "Documents/Strata/ptt_sentiment/data/ptt_sentiment_daily.json",
        Path(r"E:\Pair\03_work\ptt_sentiment\data\ptt_sentiment_daily.json"),
    ) if p and p.exists()), None)
    if ptt_json and ptt_json.exists():
        try:
            pj = json.loads(ptt_json.read_text(encoding="utf-8"))
            for row in pj.get("days", []):
                t = row.get("total", {})
                ptt_panic[row["date"].replace("-", "")] = t.get("恐慌", 0)
        except Exception:
            ptt_panic = {}
    ptt_fear5 = {}
    pset = set(ptt_panic)
    for i2, d2 in enumerate(days):
        w5 = [x for x in days[max(0, i2 - 4):i2 + 1] if x in pset]
        if w5:
            ptt_fear5[d2] = sum(ptt_panic[x] for x in w5)
    print(f"PTT: {len(ptt_panic)} days loaded, fear5 on {len(ptt_fear5)} trading days")

    # 每日计数（依上传日→归属性交易日）
    per_day = defaultdict(lambda: defaultdict(float))   # day -> metric -> value
    ch_sent = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))  # day -> channel -> sent -> n（股市相关）
    day_items = defaultdict(list)   # day -> [{t,c,s,l}]（股市相關原文，供網站 drilldown）
    authors = defaultdict(set)
    n_raw = n_cta = n_unlab = 0
    first_day = None
    for h, files in cfiles.items():
        for vid, f in files.items():
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            up = d.get("upload_date")
            if not up:
                continue
            i = didx.get(up)
            if i is None:
                j = bisect.bisect_right(days, up)   # 週六/假日→下一个交易日
                if j >= len(days):
                    continue
                i = j
            day = days[i]
            r = per_day[day]
            r["views"] += d.get("view_count") or 0
            for c in d.get("comments") or []:
                n_raw += 1
                t = c.get("text") or ""
                if yc.is_cta(t) or c.get("author_is_uploader"):
                    n_cta += 1
                    continue
                nt = norm(t)
                if not nt:
                    continue
                rel, sent = labels.get(hashlib.sha1(nt.encode()).hexdigest()[:16], ("unlabeled", "NA"))
                if rel == "unlabeled":
                    n_unlab += 1
                if rel == "股市":
                    cs = ch_sent[day][h]
                    cs[sent] += 1
                    cs["tot"] += 1
                    day_items[day].append({"t": nt[:280], "c": h, "s": sent,
                                           "l": c.get("like_count") or 0})
                r["tot"] += 1
                r["mkt"] += 1 if rel == "股市" else 0
                r["fear"] += 1 if sent in FEAR else 0
                r["bear"] += 1 if sent == "看空" else 0
                r["bull"] += 1 if sent == "看多" else 0
                r["q"] += 1 if ("？" in t or "?" in t) else 0
                authors[day].add(c.get("author"))
            if per_day[day]["tot"] > 0 and (first_day is None or day < first_day):
                first_day = day

    # fear5：5 個「交易日」滚动和（無上傳日＝0，與原站同口徑）
    # 搬機合併：新語料沒有的日，fear 沿用舊 panic.json（否則歷史日被洗成 0）
    day_list = sorted(per_day)
    fear_by_day = {}
    for d in days:
        if d in per_day:
            fear_by_day[d] = per_day[d].get("fear", 0)
        elif d in BASE:
            fear_by_day[d] = BASE[d].get("fear") or 0
    fear5 = {}
    for i2, d2 in enumerate(days):
        fear5[d2] = sum(fear_by_day[x] for x in days[max(0, i2 - 4):i2 + 1])
    series = []
    events = []
    prev_temp = None
    prev_dual = False
    for i, day in enumerate(days):
        r = per_day.get(day)
        if r is None and day in BASE:
            # 搬機沿用：這日不在新語料内 → 直接用舊 panic.json 的列（含 ohl 刷新）
            row = dict(BASE[day])
            if ohlc.get(day):
                row["ohl"] = ohlc[day]
            series.append(row)
            temp = row.get("temp")
            partial = row.get("partial")
            dual = bool(row.get("dual"))
            if temp is not None and not partial:
                if prev_temp is not None and prev_temp < 90 and temp >= 90:
                    events.append({"d": day, "type": "temp90", "temp": temp,
                                   "dd60": row.get("dd60"), "dual": dual})
                if prev_temp is not None and prev_temp < 95 and temp >= 95:
                    events.append({"d": day, "type": "temp95", "temp": temp,
                                   "dd60": row.get("dd60"), "dual": dual})
                prev_temp = temp
            if dual and not prev_dual:
                if not any(e["d"] == day for e in events):
                    events.append({"d": day, "type": "dual", "temp": temp,
                                   "dd60": row.get("dd60"), "dual": True})
            prev_dual = dual
            continue
        r = r or {}
        close, chg = twii[day]
        hi60 = max(twii[x][0] for x in days[max(0, i - 59):i + 1])
        dd60 = round(100 * (close / hi60 - 1), 2)
        gate = dd60 <= -10.0
        # VIX 前一晚
        j = bisect.bisect_left(vdays, day)
        vix_prev = vix[vdays[j - 1]][0] if j > 0 else None
        vix_pct = None
        if vix_prev is not None and j > 60:
            w = [vix[x][0] for x in vdays[max(0, j - 250):j]]
            vix_pct = round(100 * sum(1 for v in w if v < vix_prev) / len(w), 1)
        # 留言百分位
        c_pct = None
        tx = None
        f5 = fear5.get(day)
        labeled_frac = 1 - n_unlab / max(n_raw - n_cta, 1)
        if first_day and day >= first_day and i >= 60 and labeled_frac >= 0.5:
            w = [fear5[x] for x in days[max(0, i - 250):i]]
            if len(w) >= 60 and f5 is not None:
                c_pct = round(100 * sum(1 for v in w if v < f5) / len(w), 1)
                mx = max(w)
                tx = round(f5 / mx, 2) if mx > 0 else None
        # PTT 恐慌百分位（v2）：ptt_fear5 與過去≤250個交易日比（只算有資料日，≥60天才出數）
        ptt_pct = None
        pf5 = ptt_fear5.get(day)
        if pf5 is not None:
            wp = [ptt_fear5[x] for x in days[max(0, i - 250):i] if x in ptt_fear5]
            if len(wp) >= 60:
                ptt_pct = round(100 * sum(1 for v in wp if v < pf5) / len(wp), 1)
        # v2：temp＝有值元件（留言cp／VIX／PTT）的平均；剩一個時標 partial
        comps = [c for c in (c_pct, vix_pct, ptt_pct) if c is not None]
        temp = round(sum(comps) / len(comps)) if comps else None
        partial = len(comps) == 1
        dual = bool(gate and c_pct is not None and c_pct >= 90)
        row = {"d": day, "taiex": round(close, 2), "chg": chg, "dd60": dd60, "gate": gate,
               "ohl": ohlc.get(day),
               "vix": vix_prev, "vixp": vix_pct, "fear5": f5 if f5 is not None else None,
               "cp": c_pct, "ptt5": pf5, "pttp": ptt_pct,
               "temp": temp, "partial": partial, "tx": tx, "dual": dual,
               "mkt": int(r.get("mkt", 0)), "fear": int(r.get("fear", 0)),
               "bear": int(r.get("bear", 0)), "bull": int(r.get("bull", 0)),
               "q": int(r.get("q", 0)), "tot": int(r.get("tot", 0)),
               "views": int(r.get("views", 0)), "authors": len(authors.get(day, ()))}
        series.append(row)
        # 事件：temp 穿越 90／dual episode 啟動點（只在雙元件齊備、非 partial 時才記事件）
        if temp is not None and not partial:
            if prev_temp is not None and prev_temp < 90 and temp >= 90:
                events.append({"d": day, "type": "temp90", "temp": temp, "dd60": dd60, "dual": dual})
            if prev_temp is not None and prev_temp < 95 and temp >= 95:
                events.append({"d": day, "type": "temp95", "temp": temp, "dd60": dd60, "dual": dual})
            prev_temp = temp
        if dual and not prev_dual:
            if not any(e["d"] == day for e in events):
                events.append({"d": day, "type": "dual", "temp": temp, "dd60": dd60, "dual": True})
        prev_dual = dual

    # 回测 v1：事件日往前报酬＋跌深配对
    by_day = {row["d"]: row for row in series}
    dset = {row["d"]: i for i, row in enumerate(series)}
    ev_days = sorted({e["d"] for e in events})
    for e in events:
        i = dset[e["d"]]
        for k, key in ((5, "ret5"), (20, "ret20"), (60, "ret60")):
            j = i + k
            e[key] = round(100 * (series[j]["taiex"] / series[i]["taiex"] - 1), 2) if j < len(series) else None
        # 跌深配对：dd60 最近 10 日，排除事件±20日与其他事件日
        # （候选日的 ret20 用 series 的 taiex 现算——series 列本来没有 ret20 栏）
        cands = []
        for row in series:
            j2 = dset[row["d"]]
            if abs(j2 - i) <= 20 or row["d"] in ev_days or j2 + 20 >= len(series):
                continue
            r20 = 100 * (series[j2 + 20]["taiex"] / row["taiex"] - 1)
            cands.append((abs(row["dd60"] - e["dd60"]), r20))
        cands.sort(key=lambda x: x[0])
        pair = [c[1] for c in cands[:10]]
        e["excess20"] = round(e["ret20"] - sum(pair) / len(pair), 2) if (pair and e.get("ret20") is not None) else None
        e["pair_n"] = len(pair)
    summary = {}
    for t in ("temp90", "temp95", "dual"):
        es = [e for e in events if e["type"] == t and e.get("ret20") is not None]
        if es:
            ex = [e["excess20"] for e in es if e.get("excess20") is not None]
            summary[t] = {"n": len(es),
                          "ret5": round(sum(e["ret5"] for e in es if e.get("ret5") is not None) / max(len(es), 1), 2),
                          "ret20": round(sum(e["ret20"] for e in es) / len(es), 2),
                          "ret60": round(sum(e["ret60"] for e in es if e.get("ret60") is not None) / max(len(es), 1), 2),
                          "excess20": round(sum(ex) / len(ex), 2) if ex else None}
    latest = next((row for row in reversed(series) if row["temp"] is not None), series[-1])
    out = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "stats": {"comments_raw": n_raw, "cta_excluded": n_cta, "unlabeled": n_unlab,
                  "labeled_pct": round(100 * (n_raw - n_cta - n_unlab) / max(n_raw - n_cta, 1), 1),
                  "comment_days": len(day_list) if day_list else len(BASE),
                  "first_comment_day": min([x for x in (first_day, BASEFIRST) if x], default=first_day),
                  "videos": max(sum(len(v) for v in cfiles.values()), BASEVIDS)},
        "latest": latest,
        "events": events, "backtest": summary, "series": series,
        "defs": [
            "恐慌溫度 temp＝(YouTube留言百分位 cp＋前一晚VIX百分位＋PTT恐慌百分位)中有值元件的平均，0–100；百分位＝各自 fear5 與過去≤250個交易日比（至少60天才出數）",
            "v2（2026-12-10）納入 PTT Stock 盤中＋盤後閒聊恐慌留言百分位（主圖紫線）；PTT 資料自 2025-12-09 起、約 2026-03 起才有百分位，之前 temp＝兩元件平均（與 v1 同值）。注意：PTT 單篇文章有推文上限，盤中留言數每天額滿（~1490），百分位只反映相對高低",
            "fear5＝近5個交易日『恐慌＋焦慮』留言數（AI 判讀，先排除打卡／本人留言，去重後判讀）",
            "尾端倍數 tail_x＝當日 fear5÷過去250日最大 fear5，無上限（恐慌不設頂）",
            "閘門：加權距60日高點跌幅≥10%；雙重確認＝閘門達標且留言百分位≥90（v1 定義）",
            "週六／休日上傳的留言歸到下一個交易日；前一晚VIX＝留言日之前最近一個美股收盤",
            "回測 v1：事件日往前5/20/60日加權報酬；跌深配對＝dd60最接近的10個非事件日（排除±20日）；樣本少，僅供參考",
            "AI 判讀為單判（非雙重盲判），未附理由；判讀時不看市場資料（盲測），市場對照為事後 join",
            "歷史統計不代表未來，也不是投資建議",
            "三頻道情緒分布（channels.json）＝股市相關留言的 AI 情緒計數，逐日逐頻道；原文（comments/<日>.json）只收股市相關、按讚前 300 則",
        ],
    }
    p = REPO / "data" / "panic.json"
    p.parent.mkdir(exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"panic.json written: {p.stat().st_size:,} bytes, {len(series)} days, {len(events)} events, latest temp={latest['temp']}")

    # 網站擴充資料：三頻道逐日情緒分布＋逐日股市相關原文（供 drilldown）
    cdir = REPO / "data" / "comments"
    cdir.mkdir(exist_ok=True)
    # 2026-12-24 搬機：不再清掉全部舊日檔（語料只剩视窗，舊日 drilldown 沿用）；
    # 只覆寫本轮 day_items 有算出的日。
    for d_, items in day_items.items():
        items.sort(key=lambda x: -x["l"])
        (cdir / f"{d_}.json").write_text(
            json.dumps({"d": d_, "items": items[:300]}, ensure_ascii=False), encoding="utf-8")
    by_day = {d_: {h_: dict(v) for h_, v in chans.items()} for d_, chans in ch_sent.items()}
    # 搬機合併：舊日 channels 計數沿用舊 channels.json（新算出的日覆蓋）
    _cp = REPO / "data" / "channels.json"
    if _cp.exists():
        try:
            for d_, v in (json.loads(_cp.read_text(encoding="utf-8")).get("by_day") or {}).items():
                by_day.setdefault(d_, v)
        except Exception:  # noqa: BLE001
            pass
    (REPO / "data" / "channels.json").write_text(
        json.dumps({"generated_at": datetime.now().isoformat(timespec="seconds"), "by_day": by_day},
                   ensure_ascii=False), encoding="utf-8")
    print(f"channels.json: {len(by_day)} days; comments/: {len(day_items)} files")


if __name__ == "__main__":
    main()