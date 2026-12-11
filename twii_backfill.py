r"""twii_backfill.py — 加權指數近端日線備援（Yahoo ^TWII 斷供時補洞）

背景：2026-12-11 發現 Yahoo ^TWII 日線 12/10、12/11 兩根是 None（時間戳存在、
OHLC 空），排程更新會連續缺數。備援來源＝Google Finance「加權指數 IX0001:TPE」
公開頁面（實測盤中即時，含現價、漲跌、開高低、頁面時間戳）。

只補「Yahoo chart 時間戳有那天、但收盤是 None」的日子——不自己造日曆，
所以國定假日不會被補成假交易日。補法：
  - 快照日（頁面時間戳那天）＝盤中 bar：[開, 高, 低, 現價]（Yahoo 盤中口徑同）
  - 快照日之前、Yahoo 有時間戳但缺的日子＝只有收盤可推算（現價－漲跌＝昨收），
    補 (close, chg%)，chg 用再前一天已知收盤算；OHLC 缺（頁面本來就容忍 ohl=None）

用法：fill(yahoo_chart_dict, ohlc_dict|None) → 原地更新並回傳；抓失敗就原樣回傳。
"""
from __future__ import annotations

import re
import urllib.request
from datetime import datetime, timezone, timedelta

TWC = timezone(timedelta(hours=8))
_URL = "https://www.google.com/finance/quote/IX0001:TPE?hl=zh-TW"
_HD = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def _fetch_snapshot():
    """→ {price, prev_close, open, high, low, date:'YYYYMMDD'} 或 None。"""
    h = urllib.request.urlopen(urllib.request.Request(_URL, headers=_HD), timeout=20) \
        .read().decode("utf-8", "ignore")
    txt = re.sub(r"<[^>]+>", "|", h)
    txt = re.sub(r"\|+", "|", txt)
    mm = re.search(r"\|加權指數\|([\d,]+\.\d+)\|", txt)
    if not mm:
        return None
    price = float(mm.group(1).replace(",", ""))
    mc = re.search(r"\|\(?([+-][\d,]+\.\d+)\)?\|", txt[mm.end():mm.end() + 80])
    if not mc:
        return None
    chg = float(mc.group(1).replace(",", ""))
    stats = dict(re.findall(r"\|(開盤價|高點|低點)\|([\d,]+\.\d+)(?=\|)", txt))
    tm = re.search(r"(\d{1,2})月(\d{1,2}日), (?:上午|下午)?\s*(\d{1,2}:\d{2}:\d{2}) \[GMT\+8\]", txt)
    if not tm:
        return None
    mon, day = re.match(r"(\d{1,2})月(\d{1,2})日", tm.group(0)).groups()
    date = f"{datetime.now(TWC).year}{int(mon):02d}{int(day):02d}"
    return {"price": price, "prev_close": round(price - chg, 2), "date": date,
            "open": float(stats.get("開盤價", "0").replace(",", "")) or None,
            "high": float(stats.get("高點", "0").replace(",", "")) or None,
            "low": float(stats.get("低點", "0").replace(",", "")) or None}


def yahoo_null_days(range_="10d"):
    """Yahoo ^TWII 近 range_ 内「時間戳存在但收盤為 None」的日子（＝斷供日）。"""
    import json as _json
    u = ("https://query1.finance.yahoo.com/v8/finance/chart/^TWII"
         + f"?range={range_}&interval=1d")
    try:
        res = _json.load(urllib.request.urlopen(
            urllib.request.Request(u, headers=_HD), timeout=30))["chart"]["result"][0]
    except Exception:  # noqa: BLE001
        return []
    closes = res["indicators"]["quote"][0]["close"]
    out = []
    for s, c in zip(res["timestamp"], closes):
        if c is None:
            out.append(datetime.fromtimestamp(s, TWC).strftime("%Y%m%d"))
    return out


def fill(twii: dict, ohlc: dict | None = None, null_days: list[str] | None = None) -> dict:
    """twii={YYYYMMDD:(close,chg%)}；null_days 不傳就自己查 Yahoo 斷供日。回傳同一個 dict。"""
    if null_days is None:
        null_days = yahoo_null_days()
    try:
        snap = _fetch_snapshot()
    except Exception:  # noqa: BLE001
        return twii
    if not snap:
        return twii
    # 1) 快照日＝盤中 bar（Yahoo 該日缺才補，避免覆蓋完整日線）
    d0 = snap["date"]
    if d0 in null_days or d0 not in twii:
        o, h_, l = snap["open"], snap["high"], snap["low"]
        twii[d0] = (snap["price"], None)
        if ohlc is not None and o and h_ and l:
            ohlc[d0] = [o, h_, l, snap["price"]]
    # 2) 快照日之前、斷供且缺收盤的日子：用昨收推算補close（OHLC 補不了）
    prev_d = None
    for d in sorted(null_days):
        if d < d0:
            prev_d = d
    if prev_d and prev_d not in twii:
        older = [k for k in sorted(twii) if k < prev_d and twii[k][0]]
        if older:
            base = twii[older[-1]][0]
            chg = round(100 * (snap["prev_close"] / base - 1), 2) if base else None
            twii[prev_d] = (snap["prev_close"], chg)
    # 3) 補快照日 chg%（對前一根已知收盤）
    if twii.get(d0, (None, None))[1] is None:
        older = [k for k in sorted(twii) if k < d0 and twii[k][0]]
        if older:
            base = twii[older[-1]][0]
            twii[d0] = (snap["price"], round(100 * (snap["price"] / base - 1), 2))
    return twii