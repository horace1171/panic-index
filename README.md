# 恐慌指數（panic-index）

主體：散戶恐慌指數網站。三頻道 YouTube 留言逐則 AI 判讀（盲測）× 前一晚 VIX × 加權點位閘門，含事件回測。
散戶圖只是範例，不進主頁。

## 資料來源

- 留言：哲哲（@s178）、股癌（@Gooaye）、陳昆仁（@daren888）——yt-dlp 抓留言（winget 版）。
- 市場：加權指數（^TWII）與 VIX（^VIX）日線（Yahoo，10y）。「前一晚 VIX」＝留言日之前最近一個美股收盤。
- 週六／休日上傳：留言歸到下一個交易日；市場欄位照「發留言前最近一次收盤」錨定，不進當日漲跌相關。

## 管線（四支腳本，都在這個 repo）

1. `update_panic_index.py` — 排程 `Strata_PanicIndex_Update`，每天 **06:00／18:00**：重抓三頻道近 10 天影片留言（留言會累積）→ 關鍵字口徑日彙總 `data/daily.json` → commit＋push。
2. `ai_sentiment.py` — 逐留言 AI 判讀：先規則排除 CTA 打卡／頻道本人留言，跨頻道去重（口號樣板只判一次），40 則／批送本機引擎（127.0.0.1:18500），每則輸出 `rel（股市/離題/spam）×sent（恐慌/看空/看多/焦慮/中立/NA）`。**盲測**：prompt 不含市場資料。标签存 `labels.jsonl`，斷點續跑。引擎掛掉每 15 分鐘重試。
3. `build_site.py` — 指數計算：fear5（近 5 交易日恐慌＋焦慮留言）、百分位溫度（與過去 ≤250 交易日比，至少 60 天且 AI 覆蓋 ≥50% 才出數）、**尾端倍數（無上限）**、閘門（加權距 60 日高點 ≥10%）、雙重確認（v1：閘門＋留言百分位 ≥90）、事件回測 v1（往前 5/20/60 報酬＋跌深配對）→ `data/panic.json`。
4. `post_fetch_chain.py` — 排程 `Strata_PanicIndex_PostFetch`（manual）：等全史抓取完成（`Strata_YTcomments_full`，got≥3000 才算，不足會自動重触发续抓，最多 6 次）→ AI 全量判讀 → build_site → push → 寫 DONE 旗標。

全史留言資料：`%TEMP%\agent_scratch\_keep\yt_comments_full\<channel>\comments\`（可中斷續跑）；滚动视窗：`yt_comments_recent\`。
log：`%TEMP%\agent_scratch\{panic_index_ai,panic_index_chain,yt_comments_full}\run.log`。

## 已知限制（頁面上也列）

- AI 判讀為單判（非雙重盲判）、不附理由；判讀規則先看過文章才定，回測可能偏乐观。
- 事件數少、未做 p 值；同一波可能拆成多筆事件、持有期重疊。
- 2015 年以來多頭為主；百分位基期會漂移（結構转换时失真）。

## 免責

歷史統計不代表未來，也不是投資建議。

## 接手記錄（2026-12-30，新機 Linux）

舊機（Windows）2026-12-24 遷出後，本機接手；管線已移植到 Linux：

- **repo 位置**：`~/Documents/Strata/Workspace/panic-index`（腳本路徑改为 `__file__` 解析，跨平台）。
- **工具**：`工具/yt_comments.py` 已重建（原檔未隨備份過來）；副本存 `tools/yt_comments.py` 随 repo 備援。腳本會自動找兩個位置。
- **scratch 根**：Linux＝`~/.strata/agent_scratch`（Windows 仍＝`%TEMP%\agent_scratch`）。
  留言語料：`_keep/yt_comments_recent/<channel>/`（滚动视窗 10 天）；全史語料（舊機）未迁移，歷史日沿用 data/panic.json（BASE 合并）。
- **排程**：本機 cron（舊機為 Windows 排程）：
  - `0 6,18 * * *` → `update_panic_index.py`（重抓近 10 天留言→daily.json→push）
  - `30 6,18 * * *` → `label_rebuild_chain.py`（AI 判讀→build_site→push）
- **依賴**：yt-dlp（pip --user）、node（yt-dlp JS runtime）、本機 AI 引擎 127.0.0.1:18500（key 在 `~/.strata/data/native-instances/`）。
- **已知缺口**：
  1. PTT 情緒管線（舊機 `ptt_sentiment` 專案）未迁移→主圖紫線（PTT 百分位）停止更新；temp 退回兩元件（留言＋VIX）平均。
  2. 全史留言語料（5318 支影片）未迁移→2019–2024 的 drilldown 原文沿用旧 data/comments/；如需全史可重抓（过夜）。
  3. push 需要 GitHub 憑證（本機無 token／SSH key）。
- **2026-12-25**：TWSE 休市（耶誕），已入 trading_calendar（derived）。