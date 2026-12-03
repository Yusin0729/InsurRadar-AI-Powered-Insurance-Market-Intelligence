# InsurRadar 交接（2026-12-03 更新）

給接手的 A／B／C／D 組同學或開發 agent。本檔是目前狀態的總覽；前端、RAG 的歷史細節看 `docs/HANDOFF.md`，資料管線看 `docs/C_DATA_GUIDE.md`，協作規則看 `AGENTS.md`（動手前必讀）。

## 一、現況

| 項目 | 狀態 |
| --- | --- |
| 分支 | `dev`，已 push 到 `origin/dev` |
| 測試 | 338 項全部通過（2026-12-03，在 v7 上執行，未連網） |
| 正式快照 | **`candidate_2026_12_02_v7`**（2026-12-03 採用）；v4 備份在 `data/real/handoff/dataset.v4_before_v7.json` |
| 索引與快取 | v7 索引 464 個片段；8 題 Demo 快取已用真實 Gemini 重產 |
| 人工複核 | 437 筆證據全部是「未複核」，沒有任何人簽核過，畫面如實顯示「待複核」 |
| 真實 Gemini | RAG 問答 8 題已測（見第五節）；**AI 重點觀察還沒用真實 Gemini 測過** |

`Paris Hackathon.code-workspace` 是個人工作區檔，不要 commit。`data/real/` 不在 Git 裡，別台機器要跑 v7 需另外複製整個資料夾。

## 二、Demo 前一定要知道

8 題快取都可以展示（題目須一字不差，見 README「Demo 流程」）。

- 「哪些保險商品提供 6 年期繳費方案？」已不再出現 2.25%。
- 「超美利第 10 年末的解約金是多少？」答 305,291.60，352,216.45 標為非保證試算（假設宣告利率 4.20%）。舊題目（含「保證」）在 v7 沒有快取，不要輸入。
- 「各家美元保單投保年齡限制為何？」只列南山 6 年期（0～75 歲），沒提 v7 補上的 10 年期。南山 10 年期是否仍受理投保尚未確認，照此回答即可。

## 三、已完成

| 批次 | 內容 | commit |
| --- | --- | --- |
| 階段 1 | 畫面與觀察 ID 的錯誤、證據視窗、索引失敗復原、Gemini 逾時與重試 | `e5258b5` |
| 階段 1 補強～4 | 斷線提示與快取備援、回答數值檢查、快照快取、利率走勢與並排比較、側欄條件、B 組校對工具 | `2b9825f` |
| 12/2 修改 | 「保證解約金」、年期對調、分享金名目的檢查；畫面與報告加註；檢索題與文件更正 | `65c94a4` |
| B 組預審 | 查官網 DM、條款與 12 月利率，逐筆預審校對清單，做出候選 v6 | 不進 Git |
| 13 項決定 | 由 AI 代為決定，做出候選 v7 | 不進 Git |
| 採用 v7 | 取代正式快照、重建索引、評估、重產 8 題快取；README 與文件改寫為 v7 | 資料不進 Git；文件見本次 commit |

12/2 這批的重點檔案：

- `services/answer_checks.py`：新增 `term_issues`（年期歸屬）、`label_issues`（分享金名目）、`surrender_guarantee_issues`（保證解約金）、分享金非保證補註。問答、AI 觀察、Demo 快取共用。
- `services/data_service.py`：`format_benefits`、`is_acceptance_unconfirmed`，供比較頁與報告顯示。快照原值不會被改寫。
- `ui/cards.py`：待補欄位代號改顯示中文。資料中的代號仍叫 `csv_y*_guaranteed`，沒有改名。
- `tests/data/retrieval_questions*.json`：預期證據已改成對應 v7。退回 v4 跑評估時 q01、h01 會未命中，這是預期的。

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

## 五、已完成：採用 v7（2026-12-03）

v7 在 B 組簽核前先採用，供 Demo 使用；畫面如實顯示「待複核」。B 組簽核後會產生新的 `dataset_id`（例如 v8），屆時要照下列步驟再做一次索引、評估和快取。

```powershell
# 1. 備份並取代正式快照（已執行）
Copy-Item data/real/dataset.json data/real/handoff/dataset.v4_before_v7.json
Copy-Item data/real/demo_cache/demo_answers.json data/real/handoff/demo_answers.v4_before_v7.json
Copy-Item data/real/handoff/stage4/b_decisions/dataset.candidate_v7.json data/real/dataset.json

# 2. 重建索引、評估、重產快取（已執行；需 Gemini 金鑰，會消耗額度並把快照片段送到 Gemini）
.venv\Scripts\python.exe -m tools.build_index data/real/dataset.json
.venv\Scripts\python.exe -m tools.eval_retrieval --offline
.venv\Scripts\python.exe -m tools.eval_retrieval --offline --questions tests/data/retrieval_questions_holdout.json
$env:INSURRADAR_DATASET_PATH = "data/real/dataset.json"
.venv\Scripts\python.exe -B -m tools.build_demo_cache
```

結果：

- 索引：`data/real/index/candidate_2026_12_02_v7_62d824d524373272.npz`，464 個片段。
- 檢索評估（k=3）：只用關鍵字為主題組 10/10（MRR 1.000）、保留題 9/10（MRR 0.800，h09 未命中，v4 就是如此）；向量＋關鍵字為主題組 10/10（MRR 1.000）、保留題 10/10（MRR 0.933）。
- 8 題快取（`gemini-3.5-flash-lite`）全部一次成功且通過回答檢查，沒有誤擋：6 題有答案，「保單貸款利率」「哪一家最好」回資料不足。三題宣告利率的最新月份為 2026-12（南山 4.30%、台灣人壽 4.20%、富邦 4.35%，皆註明非保證）。
- `data/real/handoff/stage4/b_review/downloads/` 和 `b_review/rates/` **不可刪**，v7 的證據直接指到那裡。

要退回 v4：把 `dataset.v4_before_v7.json` 複製回 `data/real/dataset.json`、`demo_answers.v4_before_v7.json` 複製回 `data/real/demo_cache/demo_answers.json`。v4 索引仍在 `data/real/index/`。

## 六、待做：程式

| 優先 | 項目 |
| --- | --- |
| 高 | 用真實 Gemini 測 AI 重點觀察，看新檢查會不會誤擋（RAG 問答 8 題已測，沒有誤擋） |
| 高 | 開瀏覽器實際走一遍 Demo 流程（重新整理、連續點按尚未測） |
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

# 網路不穩時：離線檢索＋只用快取回答已快取題目
$env:INSURRADAR_OFFLINE = "1"
$env:INSURRADAR_DEMO_CACHE = "1"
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
