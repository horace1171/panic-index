r"""backtest_v2.py — 回測 v2：事件去重合併＋bootstrap 95% 信賴區間＋母體基準對照

用法：python backtest_v2.py [panic.json 路徑]（預設 ./data/panic.json）
輸出：data/backtest_v2.json ＋ stdout 的 markdown 表（可貼進站內或 README）

與 v1 的差異（全部寫進輸出 JSON 的 method 欄）：
 1. 事件去重合併：同一天同時觸發多個門檻（v1 同日會各記一筆、回測 n 被灌水）
    → 合併為一筆，主標籤取最強（雙重＞temp95＞temp90），各組互斥、n 可相加。
 2. 每個事件組加 bootstrap（10,000 次重取樣、固定種子）95% 信賴區間。
 3. 基準組改成「達閘門（dd60≤-10%）且非事件日」的全部日子（母體對照），
    另附「全部交易日」當第二參考；v1 的跌深配對（10 日）保留在事件明細裡不動。
 4. 超額報酬＝事件組平均 − 基準組平均，差額的 bootstrap 信賴區間一併給。
 5. 事件日往前 5/20/60 報酬用 series 的加權收盤重算（與 v1 同公式），
    未來資料不足的天數該期別記 null、不進平均。

純 standard library，無 numpy 依賴；在倉庫任何位置直接跑。
"""
from __future__ import annotations

import json
import random
import sys
from datetime import datetime
from pathlib import Path

SEED = 20261209
B = 10000                     # bootstrap 次數
HORIZONS = (5, 20, 60)
LABELS = ("temp90", "temp95", "dual")   # 由弱到強；主標籤取最強
NAME = {"temp90": "溫度≥90", "temp95": "溫度≥95", "dual": "雙重確認", "all_ev": "全部事件（去重）"}


def fwd(series, i, k):
    """事件日 i 起算 k 個交易日后的加權報酬（%）；資料不足回 None。"""
    j = i + k
    if j >= len(series):
        return None
    a, b = series[i]["taiex"], series[j]["taiex"]
    if not a or not b:
        return None
    return round(100.0 * (b / a - 1.0), 2)


def boot_ci(vals, rng):
    """平均值 95% CI（percentile method）。"""
    n = len(vals)
    if n == 0:
        return None, None
    means = sorted(sum(rng.choices(vals, k=n)) / n for _ in range(B))
    return round(means[int(0.025 * B)], 2), round(means[min(int(0.975 * B), B - 1)], 2)


def diff_ci(a, b, rng):
    """兩組平均差的 95% CI（各組獨立重取樣）。"""
    if not a or not b:
        return None, None
    na, nb = len(a), len(b)
    diffs = sorted((sum(rng.choices(a, k=na)) / na) - (sum(rng.choices(b, k=nb)) / nb)
                   for _ in range(B))
    return round(diffs[int(0.025 * B)], 2), round(diffs[min(int(0.975 * B), B - 1)], 2)


def stats_block(vals, rng):
    if not vals:
        return {"n": 0, "mean": None, "median": None, "ci95": None}
    s = sorted(vals)
    lo, hi = boot_ci(vals, rng)
    med = s[len(s) // 2] if len(s) % 2 else round((s[len(s) // 2 - 1] + s[len(s) // 2]) / 2, 2)
    return {"n": len(vals), "mean": round(sum(vals) / len(vals), 2), "median": med, "ci95": [lo, hi]}


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "data" / "panic.json"
    pan = json.loads(path.read_text(encoding="utf-8"))
    series = pan["series"]
    dset = {r["d"]: i for i, r in enumerate(series)}

    # ---- 事件去重合併：同一天多筆 → 一筆，主標籤取最強 ----
    by_date = {}
    for e in pan.get("events", []):
        by_date.setdefault(e["d"], []).append(e["type"])
    rank = {"temp90": 0, "temp95": 1, "dual": 2}
    dedup = []
    for d, types in sorted(by_date.items()):
        uniq = sorted(set(types), key=lambda t: rank[t])
        dedup.append({"d": d, "types": uniq, "primary": uniq[-1],
                      "temp": next((e.get("temp") for e in pan["events"] if e["d"] == d), None)})
    ev_days = {e["d"] for e in dedup}

    # ---- 基準組 ----
    gate_days, all_days = [], []
    for i, r in enumerate(series):
        for k in HORIZONS:
            v = fwd(series, i, k)
            r.setdefault("_ret", {})[k] = v
        if i + 20 < len(series):
            all_days.append(i)
            if r.get("gate") and r["d"] not in ev_days:
                gate_days.append(i)

    rng = random.Random(SEED)
    cohorts = {}
    groups = {t: [dset[e["d"]] for e in dedup if e["primary"] == t] for t in LABELS}
    groups["all_ev"] = [dset[e["d"]] for e in dedup]
    for gname, idxs in groups.items():
        blk = {"name": NAME[gname], "n_dates": len(idxs)}
        for k in HORIZONS:
            vals = [series[i]["_ret"][k] for i in idxs if series[i]["_ret"].get(k) is not None]
            blk[f"ret{k}"] = stats_block(vals, rng)
        # 超額：對閘門基準／全樣本基準
        for bname, bidxs in (("gate", gate_days), ("all", all_days)):
            for k in (20,):
                bvals = [series[i]["_ret"][k] for i in bidxs if series[i]["_ret"].get(k) is not None]
                cvals = [series[i]["_ret"][k] for i in idxs if series[i]["_ret"].get(k) is not None]
                if bvals and cvals:
                    lo, hi = diff_ci(cvals, bvals, rng)
                    blk[f"excess{k}_vs_{bname}"] = {
                        "mean": round(sum(cvals) / len(cvals) - sum(bvals) / len(bvals), 2),
                        "ci95": [lo, hi],
                        "baseline_n": len(bvals)}
        cohorts[gname] = blk
    baselines = {}
    for bname, bidxs in (("gate", gate_days), ("all", all_days)):
        baselines[bname] = {"name": "達閘門非事件日" if bname == "gate" else "全部交易日（≥21日未來資料）",
                            "n_dates": len(bidxs)}
        for k in HORIZONS:
            vals = [series[i]["_ret"][k] for i in bidxs if series[i]["_ret"].get(k) is not None]
            baselines[bname][f"ret{k}"] = stats_block(vals, rng)

    out = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "method": [
            "v2：事件依日去重合併，主標籤取最強（雙重＞temp95＞temp90），各組互斥",
            f"bootstrap {B:,} 次、種子 {SEED}、percentile 95% CI",
            "基準組＝達閘門（dd60≤-10%）且非事件日；另附全部交易日為第二參考",
            "超額＝事件組平均−基準組平均，差額 CI 為兩組獨立重取樣",
            "事件日往前 5/20/60 報酬；未來資料不足的天不進平均",
            "樣本少時 CI 寬；bootstrap 不修正多重比較，僅供參考",
        ],
        "dedup_events": dedup,
        "baselines": baselines,
        "cohorts": cohorts,
    }
    op = path.parent / "backtest_v2.json"
    op.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")

    # ---- markdown 報表 ----
    def fmt(b):
        if not b or b["n"] == 0 or b.get("mean") is None:
            return "—｜—", 0
        ci = b.get("ci95") or ["—", "—"]
        return f"{b['mean']:+.2f}%［{ci[0]:+.2f}, {ci[1]:+.2f}］", b["n"]

    lines = ["# 回測 v2（事件去重合併＋bootstrap 95% CI＋基準對照）", "",
             f"產生：{out['generated_at']}　種子 {SEED}　bootstrap {B:,}", "",
             "## 事件組（互斥；n 為去重後日數）", "",
             "| 組 | n | 5日［95%CI］ | 20日［95%CI］ | 60日［95%CI］ |",
             "|---|---|---|---|---|"]
    for g in ("all_ev", "dual", "temp95", "temp90"):
        c = cohorts[g]
        r5, n5 = fmt(c.get("ret5"))
        r20, n20 = fmt(c.get("ret20"))
        r60, n60 = fmt(c.get("ret60"))
        lines.append(f"| {NAME[g]} | {c['n_dates']} | {r5} | {r20} | {r60} |")
    lines += ["", "## 基準組", "", "| 組 | n | 5日 | 20日 | 60日 |", "|---|---|---|---|---|"]
    for bn in ("gate", "all"):
        b = baselines[bn]
        lines.append(f"| {b['name']} | {b['n_dates']} | {fmt(b['ret5'])[0]} | {fmt(b['ret20'])[0]} | {fmt(b['ret60'])[0]} |")
    lines += ["", "## 超額報酬（20日，事件組−基準組，差額 95% CI）", "",
              "| 組 | vs 閘門基準［CI］ | vs 全樣本［CI］ |", "|---|---|---|"]
    for g in ("all_ev", "dual", "temp95", "temp90"):
        c = cohorts[g]
        def fx(key):
            e = c.get(key)
            if not e:
                return "—"
            return f"{e['mean']:+.2f}pp［{e['ci95'][0]:+.2f}, {e['ci95'][1]:+.2f}］（基準 n={e['baseline_n']}）"
        lines.append(f"| {NAME[g]} | {fx('excess20_vs_gate')} | {fx('excess20_vs_all')} |")
    lines += ["", "## 去重事件明細", "", "| 日期 | 全部觸發 | 主標籤 |", "|---|---|---|"]
    for e in dedup:
        lines.append(f"| {e['d']} | {'＋'.join(NAME[t] for t in e['types'])} | {NAME[e['primary']]} |")
    md = "\n".join(lines)
    print(md)
    print(f"\n[written] {op}")


if __name__ == "__main__":
    main()