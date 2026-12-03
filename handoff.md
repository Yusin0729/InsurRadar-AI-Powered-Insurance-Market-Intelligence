# InsurRadar 交接（2026-12-02）

給接手的 A／B／C／D 組同學或開發 agent。本檔是目前狀態的總覽；前端、RAG 的歷史細節看 `docs/HANDOFF.md`，資料管線看 `docs/C_DATA_GUIDE.md`，協作規則看 `AGENTS.md`（動手前必讀）。

## 一、現況

| 項目 | 狀態 |
| --- | --- |
| 分支 | `dev`，比 `origin/dev` 多 2 個 commit（`e5258b5`、`2b9825f`），尚未 push |
| 未 commit | 2026-12-02 的修改：17 個檔案，加上新檔 `tests/test_stage5_data_meaning.py` 與本檔 |
| 測試 | 338 項全部通過（2026-12-02，未連網） |
| 正式快照 | 仍是 `real_2026_11_05_v4`，沒有動過 |
| 候選快照 | `candidate_2026_12_02_v7`，驗證 0 錯誤、466 提示，**尚未採用** |
| 人工複核 | 437 筆證據全部是「未複核」，沒有任何人簽核過 |
| 真實 Gemini | 新的 Prompt 和回答檢查**還沒用真實 Gemini 測過** |

`Paris Hackathon.code-workspace` 是個人工作區檔，不要 commit。

## 二、Demo 前一定要知道

現在跑的是 v4，有兩題不能直接展示：

1. **「哪些保險商品提供 6 年期繳費方案？」** v4 的快取把 2.25% 說成增值回饋分享金。富邦官網 DM 第 3 頁和條款第十二條寫的是預定利率，所以這筆快取已被程式擋下，會改成即時呼叫 Gemini。
2. **「超美利第 10 年末的解約金是多少？」** 題目拿掉了「保證」，因為台灣人壽 DM 那一欄沒有這兩個字。新題目還沒有快取。舊題目若一字不差輸入，v4 仍會顯示舊的「保證」回答，**不要輸入**。

其餘 6 題快取照常可用。採用 v7 並重產快取後，這兩題就會正常（見第五節）。

## 三、已完成

| 批次 | 內容 | commit |
| --- | --- | --- |
| 階段 1 | 畫面與觀察 ID 的錯誤、證據視窗、索引失敗復原、Gemini 逾時與重試 | `e5258b5` |
| 階段 1 補強～4 | 斷線提示與快取備援、回答數值檢查、快照快取、利率走勢與並排比較、側欄條件、B 組校對工具 | `2b9825f` |
| 12/2 修改 | 「保證解約金」、年期對調、分享金名目的檢查；畫面與報告加註；檢索題與文件更正 | 未 commit |
| B 組預審 | 查官網 DM、條款與 12 月利率，逐筆預審校對清單，做出候選 v6 | 不進 Git |
| 13 項決定 | 由 AI 代為決定，做出候選 v7 | 不進 Git |

12/2 這批的重點檔案：

- `services/answer_checks.py`：新增 `term_issues`（年期歸屬）、`label_issues`（分享金名目）、`surrender_guarantee_issues`（保證解約金）、分享金非保證補註。問答、AI 觀察、Demo 快取共用。
- `services/data_service.py`：`format_benefits`、`is_acceptance_unconfirmed`，供比較頁與報告顯示。快照原值不會被改寫。
- `ui/cards.py`：待補欄位代號改顯示中文。資料中的代號仍叫 `csv_y*_guaranteed`，沒有改名。
- `tests/data/retrieval_questions*.json`：預期證據已改成對應 v7。**用 v4 跑評估時 q01、h01 會未命中，這是預期的。**

## 四、待做：真人工作（B 組）

先看 `data/real/handoff/stage4/b_decisions/README.md`。重要的先做：

1. 開台灣人壽 DM 第 2、4 頁，逐字看 E6～E13、註 1、通路那句。DM 是圖片檔，文字是 AI 看圖抄的。E8～E12 的五個金額已另外對過第 2 頁原圖，數字相符。
2. 開富邦 DM 第 3 頁，確認 E16 是預定利率（2 年期 1.5%，6、8 年期 2.25%）。
3. 到三家官網確認 2026-12 宣告利率：南山 4.30%、台灣人壽 4.20%、富邦 4.35%（非保證，可能調整）。
4. 問南山：ACUPL 的 6、10 年期現在是否仍受理投保。v7 已註明「目前是否仍受理投保未確認」。
5. 問富邦：「以千美元為單位」是什麼意思。
6. 簽核 57 筆證據，填 `review_queue_v7_sign.csv`。**不要用 v5、v6 的清單。** 內容要改的先不要簽，改完重產清單。

簽核代表真人看過原檔。AI 的意見放在最右邊三欄，只供參考，不能代替簽核。

仍查不到、保持空白的欄位：三家上市日、南山與富邦的通路、利率生效起訖。

## 五、待做：採用 v7

需要 Gemini 金鑰，會消耗額度，並把快照片段送到 Gemini。執行前要先取得授權。

**先決定順序**：簽核會產生新的 `dataset_id`（例如 v8），索引和快取又得重做一次。時間夠就先簽核再採用；急著 Demo 就先用 v7，畫面會如實顯示「待複核」。

```powershell
# 1. 備份並取代正式快照
Copy-Item data/real/dataset.json data/real/handoff/dataset.v4_before_v7.json
Copy-Item data/real/handoff/stage4/b_decisions/dataset.candidate_v7.json data/real/dataset.json

# 2. 重建索引、評估、重產快取
.venv\Scripts\python.exe -m tools.build_index data/real/dataset.json
.venv\Scripts\python.exe -m tools.eval_retrieval --offline
.venv\Scripts\python.exe -m tools.eval_retrieval --offline --questions tests/data/retrieval_questions_holdout.json
.venv\Scripts\python.exe -B -m tools.build_demo_cache
```

採用後確認：

- 離線評估應為主題組 10/10（MRR 1.000）、保留題 9/10（MRR 0.800，h09 未命中，v4 就是如此）。
- 8 題快取全部重產，逐題核對數字、引用和用語。三題宣告利率的最新月份會變成 2026-12。
- README 與各文件中寫的 `real_2026_11_05_v4`、筆數與評估分數要一起更新。
- `data/real/handoff/stage4/b_review/downloads/` 和 `b_review/rates/` **不可刪**，v7 的證據直接指到那裡。

要退回 v4：把備份複製回 `data/real/dataset.json` 即可，原索引與快取都還在。

## 六、待做：程式

| 優先 | 項目 |
| --- | --- |
| 高 | commit 12/2 的修改 |
| 高 | 用真實 Gemini 測 8 題以上，看新檢查會不會誤擋 |
| 中 | `tools/scrape_rates.py:45` 的 User-Agent 含專案名稱，改成一般字串 |
| 中 | RAG 不核對月份與利率是否同一筆：同時引用 8 月與 11 月證據時，「8 月 4.35%」會通過 |
| 中 | B12：報告的投保規則仍是 JSON、證據區過長（保障特色已改好） |
| 低 | `csv_y*_guaranteed` 欄位代號改名，要和 B 組工作簿、待追查事項一起改 |
| 低 | 12 月利率等更新要手動併入快照，沒有自動合併工具 |
| 低 | 沒有 CI；直接開 `/comparison` 會出現 Page not found，請從 `/` 進入 |

回答檢查的已知限制：商品歸屬只檢查百分比與年齡，不含金額；年期檢查只抓「正好是另一個年期的數值」；商品或年期不明的句子不判斷。通過檢查不代表語意正確。

## 七、不要踩的地雷

- `app.py` 的順序不可改：`st.navigation` → `sync_filter_state` → `render_sidebar_filters` → `page.run()`。篩選元件移回頁面函式，切頁會遺失輸入，而且 AppTest 測不到。
- 快照內容一改就要換 `dataset_id`，否則檢索器和快取會用到舊資料。
- `describe_mode` 要和 `search` 在同一執行緒讀取，否則會得到預設值。
- 不可把 `human_review_status` 改成 `confirmed` 來讓畫面好看，只能由 `tools/apply_review.py` 套用真人簽核結果。
- `data/real/`、`.env` 不進 Git。要在別台機器跑，需另外複製整個 `data/real/`。

## 八、常用指令

```powershell
# 啟動
.venv\Scripts\python.exe -B -m streamlit run app.py --server.address 127.0.0.1

# 全部測試（約 1 分鐘，不連網）
.venv\Scripts\python.exe -B -m unittest discover -s tests

# 在不動正式快照的情況下試看 v7（離線，不呼叫嵌入 API；提問仍會呼叫 Gemini）
$env:INSURRADAR_DATASET_PATH = "data/real/handoff/stage4/b_decisions/dataset.candidate_v7.json"
$env:INSURRADAR_OFFLINE = "1"
.venv\Scripts\python.exe -B -m streamlit run app.py --server.address 127.0.0.1
```

## 九、檔案位置

| 位置 | 內容 |
| --- | --- |
| `data/real/handoff/stage4/b_decisions/` | 候選 v7、13 項決定（`decisions.csv`）、v7 簽核清單、B 組說明 |
| `data/real/handoff/stage4/b_review/` | 官網下載檔與 SHA-256、逐筆預審、候選 v6 |
| `data/real/handoff/stage4/` | 候選 v5、原始校對清單、候選補值 |
| `docs/BUG_LIST_MVP.md` | bug 清單（B10、B11 待複核，B12 部分完成，B14、B15 待真人確認） |
| `docs/C_DATA_GUIDE.md` 四之九 | 校對流程與每月利率更新步驟 |
