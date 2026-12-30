r"""ai_sentiment.py — 恐慌指數：逐留言 AI 判讀（相關性＋情緒，盲測）

輸入：%TEMP%\agent_scratch\_keep\yt_comments_full\<h>\comments 与 yt_comments_recent\<h>\comments
      （同支影片以 recent 為準；先規則排除 CTA／頻道本人留言）
去重：全部留言正規化後以 sha1 去重（口號樣板只判一次），標籤存 labels.jsonl（斷點續跑）
批次：40 則／request，本機引擎 127.0.0.1:18500（key 依 mtime 讀 native-instances）
輸出：每則 "編號|rel|sent"；rel∈股市/離題/spam，sent∈恐慌/看空/看多/焦慮/中立/NA
盲測：prompt 不含任何市場資料（情緒判讀不看盤勢，市場對照是 build_site 的事）
log：%TEMP%\agent_scratch\panic_index_ai\run.log
離開：0=全部完成；2=引擎不可用（呼叫端稍後重試）
"""
from __future__ import annotations

import glob
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

for _tp in (Path.home() / "Documents/Strata/Workspace/工具",
             Path(__file__).resolve().parent / "tools"):
    if (_tp / "yt_comments.py").exists():
        sys.path.insert(0, str(_tp))
        break
import yt_comments as yc  # noqa: E402

API = "http://127.0.0.1:18500"
# 接手（2026-12-30）：scratch 根——Windows＝%TEMP%；Linux＝~/.strata
_SCRATCH = (Path(os.environ["TEMP"]) / "agent_scratch") if os.name == "nt" \
    else Path.home() / ".strata" / "agent_scratch"
KEEP = _SCRATCH / "_keep"
AIDIR = _SCRATCH / "panic_index_ai"
AIDIR.mkdir(parents=True, exist_ok=True)
LOG = AIDIR / "run.log"
LABELS = AIDIR / "labels.jsonl"
CHANNELS = ["s178", "gooaye", "daren888"]
BATCH = 40
MAXTOK = 4096
REL_OK = {"股市", "離題", "spam"}
SENT_OK = {"恐慌", "看空", "看多", "焦慮", "中立", "NA"}

SYSTEM = ("你是股市留言的情緒判讀員。只输出标签，不解释、不推测作者身份、"
          "不引用留言内容作判断理由。")
INSTR = """逐則標記下面每則留言，每則輸出一行：編號|相關性|情緒
相關性三選一：
- 股市＝與股票、指數、個股、買賣、部位、行情、投資情緒有關
- 離題＝生活、節目製作、閒聊、其他與股市無關話題
- spam＝廣告、宣傳、無意義洗版
情緒六選一（離題與 spam 必須填 NA）：
- 恐慌＝害怕、套牢痛苦、怕崩盤、認賠、斷頭
- 看空＝悲觀、看跌、減碼、出場、不看好
- 看多＝樂觀、看好、加碼、進場、買進
- 焦慮＝提問、困惑、觀望、猶豫、求指點但無方向
- 中立＝股市相關但無明顯情緒（轉述、資料、問行情數據）
只輸出标签行，格式如：
1|股市|恐慌
2|離題|NA
3|spam|NA"""


def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def engine_key():
    files = glob.glob(str(Path.home() / ".strata/data/native-instances/*.json"))
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    for p in files:
        try:
            k = json.load(io.open(p, encoding="utf-8")).get("api_key")
        except Exception:
            continue
        if not k:
            continue
        req = urllib.request.Request(API + "/v1/models")
        req.add_header("Authorization", "Bearer " + k)
        try:
            urllib.request.urlopen(req, timeout=10)
            return k
        except Exception:
            continue
    return None


def chat(key: str, mid: str, user: str) -> str:
    body = json.dumps({"model": mid, "temperature": 0, "max_tokens": MAXTOK,
                       "messages": [{"role": "system", "content": SYSTEM},
                                    {"role": "user", "content": user}]}).encode("utf-8")
    req = urllib.request.Request(API + "/v1/chat/completions", data=body)
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + key)
    r = json.load(urllib.request.urlopen(req, timeout=900))
    u = r.get("usage", {})
    log(f"  chat in={u.get('prompt_tokens')} out={u.get('completion_tokens')}")
    return r["choices"][0]["message"]["content"]


def norm(t: str) -> str:
    return re.sub(r"\s+", " ", t or "").strip()


def collect() -> dict[str, str]:
    """回傳 {hash: 正規化文本}：全部頻道、規則過濾後、跨頻道去重。"""
    texts: dict[str, str] = {}
    n_raw = n_cta = 0
    for h in CHANNELS:
        files: dict[str, Path] = {}
        for base in (KEEP / "yt_comments_full" / h / "comments",
                     KEEP / "yt_comments_recent" / h / "comments"):
            if base.exists():
                for f in base.glob("new_*.json"):
                    files[f.stem[4:]] = f
        for vid, f in files.items():
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            for c in d.get("comments") or []:
                n_raw += 1
                t = c.get("text") or ""
                if yc.is_cta(t) or c.get("author_is_uploader"):
                    n_cta += 1
                    continue
                nt = norm(t)
                if not nt:
                    continue
                texts.setdefault(hashlib.sha1(nt.encode("utf-8")).hexdigest()[:16], nt)
    log(f"留言 {n_raw:,} 則；規則排除 CTA/本人 {n_cta:,}；去重後待判 {len(texts):,}")
    return texts


def load_done() -> dict[str, dict]:
    done: dict[str, dict] = {}
    if LABELS.exists():
        for ln in LABELS.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
                done[r["h"]] = r
            except Exception:
                continue
    return done


def parse_batch(text: str, n: int) -> dict[int, tuple[str, str]] | None:
    out: dict[int, tuple[str, str]] = {}
    for ln in text.splitlines():
        m = re.match(r"^\s*(\d+)\s*[|｜]\s*(\S+)\s*[|｜]\s*(\S+)\s*$", ln)
        if m:
            i, rel, sent = int(m.group(1)), m.group(2), m.group(3)
            if 1 <= i <= n and rel in REL_OK and sent in SENT_OK:
                out[i] = (rel, sent)
    return out if len(out) >= n * 0.8 else None


def main() -> int:
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else 0
    key = engine_key()
    if not key:
        log("FATAL 引擎不可用或無 api_key")
        return 2
    mid = json.load(urllib.request.urlopen(urllib.request.Request(
        API + "/v1/models", headers={"Authorization": "Bearer " + key}), timeout=15))["data"][0]["id"]
    log(f"model={mid}")
    texts = collect()
    done = load_done()
    todo = [(h, t) for h, t in texts.items() if h not in done]
    if limit:
        todo = todo[:limit]
    log(f"已標 {len(done):,}／本輪待判 {len(todo):,}")
    if not todo:
        log("沒有待判留言，完成")
        return 0
    t0 = time.time()
    n_done = 0
    with LABELS.open("a", encoding="utf-8") as fout:
        for i in range(0, len(todo), BATCH):
            chunk = todo[i:i + BATCH]
            user = INSTR + "\n\n" + "\n".join(
                f"{j+1}. {t[:300]}" for j, (_, t) in enumerate(chunk))
            try:
                resp = chat(key, mid, user)
            except Exception as e:
                log(f"批次失败 {type(e).__name__}: {e}（已標結果有存，重跑可續）")
                return 2
            parsed = parse_batch(resp, len(chunk))
            if parsed is None:
                log(f"批次 {i//BATCH+1} 解析失敗，重試一次")
                try:
                    resp = chat(key, mid, user)
                    parsed = parse_batch(resp, len(chunk))
                except Exception:
                    parsed = None
            for j, (h, _) in enumerate(chunk):
                rel, sent = parsed.get(j + 1, ("unparsed", "NA")) if parsed else ("unparsed", "NA")
                fout.write(json.dumps({"h": h, "rel": rel, "sent": sent}, ensure_ascii=False) + "\n")
            fout.flush()
            n_done += len(chunk)
            el = time.time() - t0
            rate = n_done / max(el, 1)
            log(f"進度 {n_done:,}/{len(todo):,}（{rate:.1f} 則/秒，ETA {(len(todo)-n_done)/max(rate,0.01)/3600:.1f}h）")
    log(f"本輪完成 {n_done:,} 則，wall {time.time()-t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())