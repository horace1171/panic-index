# 恐慌指數（panic-index）

三頻道 YouTube 留言散戶情緒＋市場對照的靜態網站。

## 資料來源

- 留言：哲哲（@s178）、股癌（@Gooaye）、陳昆仁（@daren888）——yt-dlp 抓留言，AI 判讀不在本期範圍（統計用已校準的關鍵字口徑，見 Workspace\工具\yt_comments.py）。
- 市場：加權指數（^TWII）與 VIX（^VIX）日線（Yahoo）。「前一晚 VIX」＝留言日之前最近一個美股收盤。
- 週六／休日上傳：錨定到發留言前最近一次收盤（標 *），不進當日漲跌相關。

## 更新

排程 `Strata_PanicIndex_Update` 每天 **06:00** 與 **18:00**（台北）跑 `update_panic_index.py`：
重抓三頻道近 10 天影片的留言（留言會累積）→ 日彙總 → `data/daily.json` → git commit + push → GitHub Pages 自動更新。

全史留言抓取（Strata_YTcomments_full，手動觸發）完成後，彙總會自動納入 %TEMP%\agent_scratch\_keep\yt_comments_full\ 的資料。

## 免責

歷史統計不代表未來，也不是投資建議。留言情緒為關鍵字口徑，非投資建議。