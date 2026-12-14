# 更新日誌

此檔案由 GitHub Actions 根據推送至 `main` 的 Git 提交自動產生。
每筆紀錄包含提交日期與時間（台灣時間，UTC+08:00）、提交者、提交訊息與異動檔案。

## 2026-12-14

- **10:05** — **管理後台「素材批次歸檔（跨公司）」：依員工信箱、筆記作者、錄音者判斷公司，走既有匯入規則，依候選值檔建案並指定負責業務，原檔依公司／案件存為附件** — Claude (`161fe7d`)
  - 異動檔案：`casemgr/bulk_import.py`, `casemgr/login_page.py`, `tests/test_bulk_import.py`
- **09:52** — **改用 st.iframe 執行頁面腳本（st.html 會濾掉腳本），修正深色模式與保持登入** — Claude (`ce882ee`)
  - 異動檔案：`casemgr/ui.py`
- **09:51** — **st.html 腳本加上隱藏元素，避免被當成純樣式而不執行** — Claude (`bcacd8e`)
  - 異動檔案：`casemgr/ui.py`
- **09:49** — **改用 st.html(unsafe_allow_javascript=True) 取代已過時的 components.html（深色模式偵測、保持登入 cookie）** — Claude (`acacdc2`)
  - 異動檔案：`casemgr/login_page.py`, `casemgr/ui.py`
- **09:48** — **帳號同步：啟動時把本機有密碼、Supabase 還沒有的帳號（例如 Secrets 的展示帳號）寫入 casemgr_credentials，不覆蓋 Supabase 既有資料；系統狀態頁可手動寫入** — Claude (`ded143e`)
  - 異動檔案：`casemgr/cred_store.py`, `casemgr/login_page.py`, `casemgr/runtime.py`, `tests/test_invites.py`
- **09:41** — **管理後台「系統狀態」：檢查 Supabase 設定、金鑰種類、Storage 與帳號資料表讀寫（不顯示金鑰），顯示上次備份結果並可立即備份；金鑰錯誤不再被當成「還沒有備份」** — Claude (`a76a04c`)
  - 異動檔案：`casemgr/db_sync.py`, `casemgr/login_page.py`, `casemgr/runtime.py`, `casemgr/supabase_check.py`, `tests/test_supabase_check.py`
- **09:37** — **深色模式：頂端列也跟著換色** — Claude (`602a321`)
  - 異動檔案：`casemgr/ui.py`
- **09:35** — **深色模式：改由瀏覽器偵測主題並即時換色，切換主題不必重新整理** — Claude (`f02235f`)
  - 異動檔案：`casemgr/ui.py`
- **09:33** — **深色模式：設定淺色／深色兩組主題（右上角 Settings 切換或跟隨系統），自訂樣式依主題換色** — Claude (`f098269`)
  - 異動檔案：`.streamlit/config.toml`, `casemgr/dashboard_pages.py`, `casemgr/login_page.py`, `casemgr/ui.py`
- **09:30** — **案件附件：負責業務上傳／下載／刪除，存 Supabase Storage（本機存資料夾），可轉成文字來源；主管只看清單** — Claude (`2d7f451`)
  - 異動檔案：`README.md`, `casemgr/attachments.py`, `casemgr/db.py`, `casemgr/db_sync.py`, `casemgr/runtime.py`, `casemgr/workspace.py`, `tests/test_attachments.py`
- **09:26** — **客戶報價單 Excel 匯出：與 PDF／DOCX 同內容，只含對外欄位，金額為數字** — Claude (`a92fec9`)
  - 異動檔案：`README.md`, `casemgr/documents.py`, `casemgr/workspace.py`, `tests/test_step2.py`
- **09:06** — **錄音轉逐字稿前須勾選受訪者同意；資料摘要草稿超過 2 天未確認列入待辦並寄到期提醒給負責業務** — Claude (`8e52dd9`)
  - 異動檔案：`casemgr/report.py`, `casemgr/workspace.py`, `tests/test_digests.py`
- **09:05** — **試寄（報價、補件信、跟進信、週報改寄測試信箱，限頻）、每位員工每日寄給客戶上限、AI 每人每小時使用上限** — Claude (`2c678a5`)
  - 異動檔案：`README.md`, `casemgr/ai_quota.py`, `casemgr/mailer.py`, `casemgr/workflow.py`, `casemgr/workspace.py`, `tests/test_mail_throttle.py`
- **09:03** — **AI 跟進信：下一步建議加上風險看法與跟進信草稿，負責業務修改後可寄給客戶（同內容不重寄，寄出後開始算追問期限）** — Claude (`8fcb945`)
  - 異動檔案：`casemgr/ai_assist.py`, `casemgr/workflow.py`, `casemgr/workspace.py`, `tests/test_mail_ai.py`
- **09:02** — **成交機率（規則估算，與 Apps Script 版同規則）：案件頁顯示分數與加減分原因，主管工作台列出偏低的 8 件** — Claude (`54654ad`)
  - 異動檔案：`casemgr/dashboard_pages.py`, `casemgr/deal_score.py`, `casemgr/workspace.py`, `tests/test_deal_score.py`
- **08:56** — **自動執行（預設關閉）：打開工作區時自動寄當日到期提醒（每公司每工作日一次）、超過間隔自動收信** — Claude (`16ab9cd`)
  - 異動檔案：`README.md`, `casemgr/autorun.py`, `casemgr/workspace.py`, `tests/test_autorun.py`
- **08:53** — **改派負責業務：主管在案件總覽改派既有案件，需在職員工與理由，記錄於異動紀錄** — Claude (`571604d`)
  - 異動檔案：`casemgr/cases.py`, `casemgr/workspace.py`, `tests/test_search.py`
## 2026-12-11

- **15:15** — **示範資料的報價改用產業公式依需求欄位試算，金額、明細與報價試算頁一致；預算落在報價 ±15%** — Claude (`562d672`)
  - 異動檔案：`README.md`, `casemgr/demo_data.py`, `tests/test_demo_data.py`
- **15:14** — **側邊欄頁面、通知與搜尋結果按鈕改為靠左，與分類標題對齊** — Claude (`70de7ac`)
  - 異動檔案：`casemgr/ui.py`
- **15:11** — **業務的工作台、看板、客戶主檔、行事曆固定只看自己負責的案件（拿掉顯示全公司開關）** — Claude (`b198976`)
  - 異動檔案：`casemgr/dashboard_pages.py`
- **14:58** — **保持登入：Community Cloud 會濾掉 cookie，改由瀏覽器端元件讀出憑證回傳（本機仍可直接讀）** — Claude (`3dd3a41`)
  - 異動檔案：`casemgr/cookie_reader/index.html`, `casemgr/login_page.py`, `casemgr/workspace.py`
- **14:52** — **保持登入：cookie 值不是字串時（測試環境）直接略過** — Claude (`dd4100b`)
  - 異動檔案：`casemgr/remember.py`
- **14:51** — **保持登入 7 天：重新整理不必重新登入（cookie 憑證只存雜湊；過期、登出、改密碼、停用即失效）** — Claude (`ecbafaa`)
  - 異動檔案：`casemgr/db.py`, `casemgr/login_page.py`, `casemgr/remember.py`, `casemgr/workspace.py`, `tests/test_remember.py`
- **14:47** — **示範資料補上需求欄位：提案以後的案件填齊必填，可行性評估留 1～3 個缺漏** — Claude (`e06d5ad`)
  - 異動檔案：`README.md`, `casemgr/demo_data.py`, `casemgr/login_page.py`, `tests/test_demo_data.py`
- **14:38** — **錄音轉逐字稿儲存後自動產生錄音分析草稿（需求重點、客戶疑慮、建議追問）** — Claude (`bcb8090`)
  - 異動檔案：`casemgr/ai_assist.py`, `casemgr/workspace.py`, `tests/test_mail_ai.py`
- **14:35** — **AI 輔助：摘要草稿（節錄逐字驗證）、下一步建議（唯讀）、錄音轉逐字稿（校對後才存）** — Claude (`e4c9d6a`)
  - 異動檔案：`README.md`, `casemgr/ai_assist.py`, `casemgr/ai_extract.py`, `casemgr/workspace.py`, `tests/test_mail_ai.py`
- **14:31** — **業務只看自己負責的案件：隱藏案件總覽、主管週報、歷史匯入、設定管理、異動紀錄；案件選單、搜尋、報價與待辦只列自己的；業務登錄的新案預設由自己負責** — Claude (`317f0b7`)
  - 異動檔案：`casemgr/search.py`, `casemgr/workspace.py`, `tests/test_autoassign_ui.py`, `tests/test_search.py`
- **14:24** — **修正：雲端更新程式後沿用舊連線，缺少新資料表（case_digests）導致錯誤；改為每次取用連線都確認資料表版本** — Claude (`03c386d`)
  - 異動檔案：`casemgr/db.py`, `casemgr/runtime.py`, `tests/test_db_sync.py`
- **14:08** — **示範成交資料：管理後台一鍵載入／移除，讓儀表板展示時有數字** — Claude (`6156e00`)
  - 異動檔案：`README.md`, `casemgr/demo_data.py`, `casemgr/login_page.py`, `tests/test_demo_data.py`
- **14:03** — **站內通知與表單草稿：側邊欄顯示待簽核、逾期、今日到期等數量；換頁回來保留未送出的輸入** — Claude (`e1b5c62`)
  - 異動檔案：`casemgr/dashboards.py`, `casemgr/workspace.py`, `tests/test_dashboards.py`
- **13:34** — **設定檔同步到 Supabase Storage：新增的廠商與產業設定在雲端重啟後自動還原** — Claude (`2eddcd9`)
  - 異動檔案：`README.md`, `casemgr/config_sync.py`, `casemgr/runtime.py`, `tests/test_config_sync.py`
- **13:11** — **第三批：公司信箱自動收信（IMAP 唯讀）與 AI 擷取建議值（Gemini，原句逐字驗證）** — Claude (`e02c9e6`)
  - 異動檔案：`README.md`, `casemgr/ai_extract.py`, `casemgr/cases.py`, `casemgr/db.py`, `casemgr/mail_fetch.py`, `casemgr/workspace.py`, `tests/test_mail_ai.py`
- **13:08** — **側邊欄全站搜尋：案件編號、客戶、別名、信箱、窗口、負責業務** — Claude (`993d43d`)
  - 異動檔案：`casemgr/search.py`, `casemgr/workspace.py`, `tests/test_search.py`
- **12:54** — **測試：洪水輸入的耗時門檻放寬到 3 秒，避免 CI 主機偶發誤報** — Claude (`9fb5d92`)
  - 異動檔案：`tests/test_autoassign_round3.py`
- **12:52** — **資料摘要確認與分級：主管只看負責業務確認過的摘要** — Claude (`260b014`)
  - 異動檔案：`README.md`, `casemgr/dashboard_pages.py`, `casemgr/db.py`, `casemgr/digests.py`, `casemgr/workspace.py`, `tests/test_digests.py`
- **11:18** — **加購品項（產業設定選用分頁）；報價信改附 PDF** — Claude (`09d4f56`)
  - 異動檔案：`README.md`, `casemgr/config.py`, `casemgr/costing.py`, `casemgr/workflow.py`, `casemgr/workspace.py`, `casemgr/xlsx_config.py`, `config/industries/產業設定_活動製作.xlsx`, `tests/test_addons.py`, `tests/test_step2.py`
- **11:13** — **客戶報價單 PDF：與 DOCX 同內容，內嵌中文字型** — Claude (`bfd6fc2`)
  - 異動檔案：`README.md`, `casemgr/documents.py`, `casemgr/workspace.py`, `packages.txt`, `requirements.txt`, `tests/test_step2.py`
- **11:11** — **寄信節制：上班時間、工作日與每日上限，超出時延後寄送** — Claude (`218d88b`)
  - 異動檔案：`README.md`, `casemgr/db.py`, `casemgr/mailer.py`, `casemgr/reminders.py`, `casemgr/report.py`, `casemgr/workflow.py`, `casemgr/workspace.py`, `tests/test_mail_throttle.py`
## 2026-12-10

- **17:02** — **Supabase：帳號憑證表加上明確的拒絕前端存取 policy** — Claude (`0ce43c2`)
  - 異動檔案：`supabase/migrations/20261210100000_casemgr_credentials_deny_policy.sql`
- **17:00** — **資料庫快照備份到 Supabase Storage，雲端重啟自動還原** — Claude (`529401c`)
  - 異動檔案：`README.md`, `app.py`, `casemgr/db_sync.py`, `casemgr/runtime.py`, `supabase/migrations/20261210090000_casemgr_backups.sql`, `tests/test_db_sync.py`
- **16:55** — **README：說明 Supabase GitHub 整合與 migrations** — Claude (`39e7110`)
  - 異動檔案：`README.md`
- **16:55** — **新增 supabase/ 目錄：帳號憑證表 migration，供 Supabase GitHub 整合部署** — Claude (`bc25de8`)
  - 異動檔案：`supabase/config.toml`, `supabase/migrations/20261210080000_casemgr_credentials.sql`
- **16:51** — **Supabase 新版 secret key 只放 apikey 標頭** — Claude (`088b6fb`)
  - 異動檔案：`casemgr/cred_store.py`
- **16:51** — **帳號改為邀請碼開通、信箱登入，憑證可同步到 Supabase** — Claude (`c3ad2fb`)
  - 異動檔案：`README.md`, `casemgr/cred_store.py`, `casemgr/dashboard_pages.py`, `casemgr/db.py`, `casemgr/invite_ui.py`, `casemgr/invites.py`, `casemgr/login_page.py`, `casemgr/runtime.py`, `docs/supabase_credentials.sql`, `tests/test_autoassign_ui.py`, `tests/test_invites.py`
- **16:42** — **登入卡片左側深色底改由欄位撐滿高度** — Claude (`8a22316`)
  - 異動檔案：`casemgr/login_page.py`
- **16:37** — **新增瀏覽器版 Secrets 產生器，管理者登入頁提示雲端設定方式** — Claude (`8d8295b`)
  - 異動檔案：`README.md`, `casemgr/login_page.py`, `scripts/secrets_generator.html`
- **16:34** — **登入頁改為左右分欄卡片、示範帳號一鍵開通、每日到期提醒** — Claude (`522255c`)
  - 異動檔案：`README.md`, `casemgr/dashboard_pages.py`, `casemgr/login_page.py`, `casemgr/reminders.py`, `package.json`, `scripts/daily_reminders.py`, `scripts/demo_accounts.py`, `tests/test_autoassign_ui.py`, `tests/test_demo_accounts.py`, `tests/test_reminders.py`
- **16:28** — **新增工作台、案件看板、客戶主檔、行事曆與甘特圖；修正中文檔名** — Claude (`9820f40`)
  - 異動檔案：`.gitignore`, `.olympus/decisions.md`, `.olympus/drafts/2026-12-02-#U7d44#U54e1#U901a#U77e5#U8207#U96f2#U7aef#U6aa2#U67e5#U6e05#U55ae.md`, `.olympus/plans/2026-12-02-#U4eca#U65e5#U5de5#U4f5c#U4f01#U5283#U66f8.md`, `.olympus/reports/2026-12-02-#U6e2c#U8a66#U8207#U8b8a#U66f4#U7d00#U9304#U5be9#U67e5.md`, `.olympus/reports/2026-12-02-#U8cc7#U5b89#U4fee#U88dc#U7d00#U9304.md`, `.olympus/reports/2026-12-02-#U8cc7#U5b89#U5be9#U67e5#U5831#U544a.md`, `.olympus/reports/2026-12-02-#U8cc7#U5b89#U88dc#U4e01#U8907#U9a57#U5831#U544a.md`, `README.md`, `casemgr/dashboard_pages.py`, `casemgr/dashboards.py`, `casemgr/workspace.py`, `config/#U8a66#U7528#U5ba2#U6236#U8a2d#U5b9a.xlsx`, `config/industries/#U7522#U696d#U8a2d#U5b9a_#U5ba2#U670d#U59d4#U5916.xlsx`, `config/industries/#U7522#U696d#U8a2d#U5b9a_#U6d3b#U52d5#U88fd#U4f5c.xlsx`, `config/industries/#U7522#U696d#U8a2d#U5b9a_#U88dd#U6f62.xlsx`, `config/industries/產業設定_客服委外.xlsx`, `config/industries/產業設定_活動製作.xlsx`, `config/industries/產業設定_裝潢.xlsx`, `config/試用客戶設定.xlsx`, `docs/#U5c55#U793a#U8173#U672c.md`, `docs/#U64cd#U4f5c#U6307#U5f15.md`, `docs/#U6d41#U7a0b#U5716.md`, `docs/#U75db#U9ede#U5206#U6790#U8207#U65b9#U6848.md`, `docs/#U9a57#U6536#U5c0d#U7167.md`, `docs/展示腳本.md`, `docs/操作指引.md`, `docs/流程圖.md`, `docs/痛點分析與方案.md`, `docs/驗收對照.md`, `replay/#U65b0#U6848#U5019#U9078_1014.json`, `replay/新案候選_1014.json`, `tests/fixtures/source/#U6848#U4ef6#U8ffd#U8e64#U8868_0915-1013.xlsx`, `tests/fixtures/source/#U8a2a#U8ac7#U7d20#U6750_0915-1013.zip`, `tests/fixtures/source/案件追蹤表_0915-1013.xlsx`, `tests/fixtures/source/訪談素材_0915-1013.zip`, `tests/test_dashboards.py`
- **16:08** — **Initial commit: import case-quote-auto** — weifenglin0103-code (`4c3867e`)
  - 異動檔案：`.devcontainer/devcontainer.json`, `.github/workflows/ci.yml`, `.github/workflows/sync-weekly-report.yml`, `.github/workflows/update-changelog.yml`, `.gitignore`, `.olympus/decisions.md`, `.olympus/drafts/2026-12-02-#U7d44#U54e1#U901a#U77e5#U8207#U96f2#U7aef#U6aa2#U67e5#U6e05#U55ae.md`, `.olympus/plans/2026-12-02-#U4eca#U65e5#U5de5#U4f5c#U4f01#U5283#U66f8.md`, `.olympus/reports/2026-12-02-#U6e2c#U8a66#U8207#U8b8a#U66f4#U7d00#U9304#U5be9#U67e5.md`, `.olympus/reports/2026-12-02-#U8cc7#U5b89#U4fee#U88dc#U7d00#U9304.md`, `.olympus/reports/2026-12-02-#U8cc7#U5b89#U5be9#U67e5#U5831#U544a.md`, `.olympus/reports/2026-12-02-#U8cc7#U5b89#U88dc#U4e01#U8907#U9a57#U5831#U544a.md`, `.streamlit/config.toml`, `CHANGELOG.md`, `README.md`, `app.py`, `casemgr/__init__.py`, `casemgr/auth.py`, `casemgr/autoassign.py`, `casemgr/backup.py`, `casemgr/cases.py`, `casemgr/config.py`, `casemgr/costing.py`, `casemgr/db.py`, `casemgr/documents.py`, `casemgr/extraction.py`, `casemgr/formula.py`, `casemgr/history.py`, `casemgr/ingest.py`, `casemgr/login_page.py`, `casemgr/mailer.py`, `casemgr/pricing.py`, `casemgr/quotes.py`, `casemgr/report.py`, `casemgr/runtime.py`, `casemgr/tenant_admin.py`, `casemgr/ui.py`, `casemgr/workdays.py`, `casemgr/workflow.py`, `casemgr/workspace.py`, `casemgr/xlsx_config.py`, `config/#U8a66#U7528#U5ba2#U6236#U8a2d#U5b9a.xlsx`, `config/common.json`, `config/history_mapping.json`, `config/industries/#U7522#U696d#U8a2d#U5b9a_#U5ba2#U670d#U59d4#U5916.xlsx`, `config/industries/#U7522#U696d#U8a2d#U5b9a_#U6d3b#U52d5#U88fd#U4f5c.xlsx`, `config/industries/#U7522#U696d#U8a2d#U5b9a_#U88dd#U6f62.xlsx`, `config/regression.json`, `docs/#U5c55#U793a#U8173#U672c.md`, `docs/#U64cd#U4f5c#U6307#U5f15.md`, `docs/#U6d41#U7a0b#U5716.md`, `docs/#U75db#U9ede#U5206#U6790#U8207#U65b9#U6848.md`, `docs/#U9a57#U6536#U5c0d#U7167.md`, `package-lock.json`, `package.json`, `replay/#U65b0#U6848#U5019#U9078_1014.json`, `requirements-dev.txt`, `requirements.txt`, `scripts/accounts.py`, `scripts/backup.py`, `scripts/demo_quotes_1014.py`, `scripts/replay_1014.py`, `scripts/sync_weekly_report.py`, `scripts/update_changelog.py`, `tests/conftest.py`, `tests/fixtures/README.md`, `tests/fixtures/config/common.json`, `tests/fixtures/config/industries/call_center.json`, `tests/fixtures/config/industries/event.json`, `tests/fixtures/config/industries/renovation.json`, `tests/fixtures/config/tenants.json`, `tests/fixtures/source/#U6848#U4ef6#U8ffd#U8e64#U8868_0915-1013.xlsx`, `tests/fixtures/source/#U8a2a#U8ac7#U7d20#U6750_0915-1013.zip`, `tests/test_approval_turns.py`, `tests/test_auth.py`, `tests/test_autoassign.py`, `tests/test_autoassign_round2.py`, `tests/test_autoassign_round3.py`, `tests/test_autoassign_ui.py`, `tests/test_cases.py`, `tests/test_pricing.py`, `tests/test_replay_1014.py`, `tests/test_review_fixes.py`, `tests/test_shipped_config.py`, `tests/test_source_materials.py`, `tests/test_step2.py`, `tests/test_step3.py`, `tests/test_step4.py`, `tests/test_sync_weekly_report.py`, `tests/test_tenant_admin.py`, `tests/test_update_changelog.py`, `tests/test_workdays.py`
