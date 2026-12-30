r"""trading_day.py — 台股交易日判斷（休市自動知道）

背景：2026-12-11 用戶告知隔日（12/12）休市，但系統無管道預知→建在地行事曆。
來源雙軌：
  1. holidays：已知休市日（用戶告知／手動補）。
  2. derived：sync 時回推——TWSE FMTQIK 月報裡「weekday 但無資料」且已過 2 天
     的日子自動入列（資料驅動，不靠人工）。
判準：週一～五 且不在 holidays → 交易日；週六日 → 休市。

CLI：
  python trading_day.py check [YYYY-MM-DD]   # 不帶日期＝今天
  python trading_day.py next                 # 下一個交易日（今天不算）
  python trading_day.py sync                 # 用 TWSE 月報回推補 derived 休市日
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent  # 接手（2026-12-30）：跨平台
CAL = REPO / "data" / "trading_calendar.json"


def load() -> dict:
    if CAL.exists():
        return json.loads(CAL.read_text(encoding="utf-8"))
    return {"updated": "", "source": "", "holidays": {}}


def save(d: dict) -> None:
    d["updated"] = date.today().isoformat()
    CAL.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def is_trading(d: date, cal: dict | None = None) -> bool:
    cal = cal or load()
    if d.weekday() >= 5:
        return False
    return d.isoformat() not in cal.get("holidays", {})


def next_trading(after: date | None = None, cal: dict | None = None) -> date:
    cal = cal or load()
    d = (after or date.today()) + timedelta(days=1)
    for _ in range(10):
        if is_trading(d, cal):
            return d
        d += timedelta(days=1)
    return d


def _fetch_month(ym: str) -> set[str]:
    """ym='YYYYMM' → 該月有 TWSE 資料的日期集合（YYYYMMDD）。
    urllib 優先；憑證問題退 unverified SSL；再退 curl／wget（接手 2026-12-30 跨平台）。"""
    u = f"https://www.twse.com.tw/exchangeReport/FMTQIK?response=json&date={ym}01"
    txt = None
    try:
        import urllib.request
        txt = urllib.request.urlopen(
            urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}),
            timeout=20).read().decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        try:
            import ssl
            import urllib.request
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            txt = urllib.request.urlopen(
                urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}),
                timeout=20, context=ctx).read().decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001
            for exe in ("curl", "curl.exe", "wget"):
                p = subprocess.run([exe, "-q" if exe == "wget" else "-s", "-m", "20",
                                    "-A", "Mozilla/5.0", "-L", u] if exe != "wget"
                                   else [exe, "-q", "-O", "-", "-A", "Mozilla/5.0", u],
                                   capture_output=True, text=True,
                                   encoding="utf-8", errors="replace")
                if p.returncode == 0 and p.stdout:
                    txt = p.stdout
                    break
    try:
        j = json.loads(txt) if txt else {}
    except Exception:  # noqa: BLE001
        return set()
    out = set()
    for row in j.get("data", []):
        s = row[0]  # '115/12/01'
        try:
            y, m, dd = s.split("/")
            out.add(f"{int(y) + 1911}{int(m):02d}{int(dd):02d}")
        except Exception:  # noqa: BLE001
            continue
    return out


def sync() -> int:
    cal = load()
    hol = cal.setdefault("holidays", {})
    added = 0
    today = date.today()
    m1 = today.replace(day=1)
    months = [m1, (m1 - timedelta(days=1)).replace(day=1)]
    for mm in months:
        ym = f"{mm.year}{mm.month:02d}"
        days = _fetch_month(ym)
        if not days:
            continue
        d = date(mm.year, mm.month, 1)
        while d.month == mm.month:
            iso = d.isoformat()
            if d.weekday() < 5 and iso not in hol and d <= today - timedelta(days=2) \
                    and f"{d.year}{d.month:02d}{d.day:02d}" not in days:
                hol[iso] = "derived: TWSE 無資料"
                added += 1
            d += timedelta(days=1)
    if added:
        cal["source"] = cal.get("source", "") + "; sync" if cal.get("source") else "sync+user"
        save(cal)
    return added


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    cal = load()
    if cmd == "sync":
        n = sync()
        print(f"sync: 新增 {n} 個 derived 休市日；目前 holidays={sorted(cal.get('holidays', {}))}")
    elif cmd == "next":
        print(next_trading().isoformat())
    else:
        d = date.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else date.today()
        if is_trading(d, cal):
            print(f"{d.isoformat()} 交易日")
        else:
            why = "週末" if d.weekday() >= 5 else cal.get("holidays", {}).get(d.isoformat(), "休市")
            print(f"{d.isoformat()} 休市（{why}）")


if __name__ == "__main__":
    main()