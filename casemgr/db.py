"""SQLite 資料庫：租戶、客戶、案件、來源證據、需求候選與確認值、報價版本、追問與異動事件。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants (
    id INTEGER PRIMARY KEY,
    code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    industry TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS staff (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    UNIQUE (tenant_id, name)
);
CREATE TABLE IF NOT EXISTS company_aliases (
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    alias_norm TEXT NOT NULL,
    company_norm TEXT NOT NULL,
    PRIMARY KEY (tenant_id, alias_norm)
);
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_no TEXT NOT NULL,
    company_name TEXT NOT NULL,
    company_norm TEXT NOT NULL,
    contact_email TEXT,            -- 登記信箱（歸案鍵之一）
    owner TEXT,                    -- 負責業務
    stage TEXT NOT NULL DEFAULT '可行性評估',
    needs_review INTEGER NOT NULL DEFAULT 0,
    review_note TEXT,
    first_contact_on TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (tenant_id, case_no)
);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER REFERENCES cases(id),
    kind TEXT NOT NULL,            -- 客戶來信 / 錄音逐字稿 / 業務筆記
    ref TEXT,                      -- 原檔名或附錄編號，例如 M24
    received_on TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    duplicate_of INTEGER REFERENCES sources(id),
    body TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_sources_fp ON sources(tenant_id, fingerprint);
CREATE TABLE IF NOT EXISTS login_sessions (
    token_hash TEXT PRIMARY KEY,               -- 只存 SHA-256，資料庫外洩也拿不到可用的登入憑證
    staff_id INTEGER NOT NULL REFERENCES staff(id),
    stamp TEXT NOT NULL,                       -- 發出時密碼雜湊的指紋；改密碼後舊的保持登入全部失效
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    expires_at TEXT NOT NULL,
    last_seen TEXT
);
CREATE TABLE IF NOT EXISTS case_attachments (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER NOT NULL REFERENCES cases(id),
    name TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    storage_key TEXT NOT NULL,                 -- Supabase Storage（或本機資料夾）裡的檔名，只用英數字
    source_id INTEGER REFERENCES sources(id),  -- 轉成文字來源後的來源
    uploaded_by TEXT NOT NULL,
    uploaded_at TEXT NOT NULL DEFAULT (datetime('now')),
    deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_attach_case ON case_attachments(tenant_id, case_id);
CREATE TABLE IF NOT EXISTS case_digests (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER NOT NULL REFERENCES cases(id),
    source_id INTEGER REFERENCES sources(id),   -- 摘要對應的來源；空白＝整案摘要
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    excerpts TEXT NOT NULL DEFAULT '[]',        -- JSON：相關節錄，最多 6 句
    status TEXT NOT NULL DEFAULT '草稿',        -- 草稿 / 已確認；已確認才給主管看內容
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    confirmed_by TEXT,
    confirmed_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_digests_case ON case_digests(tenant_id, case_id);
CREATE TABLE IF NOT EXISTS candidates (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    source_id INTEGER NOT NULL REFERENCES sources(id),
    field TEXT NOT NULL,
    value TEXT NOT NULL,           -- JSON 編碼
    quote TEXT,                    -- 原句
    said_on TEXT NOT NULL,
    approximate INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS requirements (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    field TEXT NOT NULL,
    value TEXT NOT NULL,           -- JSON 編碼
    candidate_id INTEGER REFERENCES candidates(id),
    confirmed_by TEXT NOT NULL,
    reason TEXT,
    version INTEGER NOT NULL,
    confirmed_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS quotes (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    version INTEGER NOT NULL,
    quote_date TEXT NOT NULL,
    cost INTEGER NOT NULL,
    mgmt_fee INTEGER NOT NULL,
    suggested_ex_tax INTEGER NOT NULL,
    floor_ex_tax INTEGER NOT NULL,
    price_ex_tax INTEGER NOT NULL,
    total_incl_tax INTEGER NOT NULL,
    margin TEXT NOT NULL,
    items TEXT NOT NULL,           -- JSON
    required_roles TEXT NOT NULL,  -- JSON
    status TEXT NOT NULL DEFAULT '待送核',  -- 待送核 / 待加簽 / 已核准 / 已寄出 / 作廢
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (case_id, version)
);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY,
    quote_id INTEGER NOT NULL REFERENCES quotes(id),
    role TEXT NOT NULL,            -- 業務主管 / 總經理
    approver TEXT NOT NULL,
    decision TEXT NOT NULL,        -- 核准 / 退回
    note TEXT,
    at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (quote_id, role)
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER REFERENCES cases(id),  -- 週報為 NULL
    dedup_key TEXT UNIQUE NOT NULL,        -- 租戶|案件|類型|版本，重跑不重寄
    send_type TEXT NOT NULL,       -- 報價 / 補件 / 週報
    doc_version TEXT NOT NULL,     -- 報價版次或補件信日期
    to_addr TEXT NOT NULL,
    cc_addr TEXT,
    delivered_to TEXT,             -- 測試模式實際投遞地址
    subject TEXT NOT NULL,
    attachment_sha256 TEXT,
    status TEXT NOT NULL,          -- 寄送中 / 已寄出 / 失敗 / 結果不明 / 未寄出（預覽）/ 延後寄送
    error TEXT,
    actor TEXT NOT NULL,
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS history_quotes (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER NOT NULL REFERENCES cases(id),
    quote_no TEXT,
    quote_date TEXT,
    quote_date_basis TEXT,         -- 報價日 / 以寄送日代入
    sent_on TEXT,
    approval TEXT,                 -- D07 核准欄原值
    approved INTEGER,              -- 1 有核准紀錄 / 0 無
    price_ex_tax INTEGER,
    price_incl_tax INTEGER,
    anomaly TEXT,                  -- 例如：已寄但未送核
    fixed_on TEXT,                 -- 異常已修正（保留原狀，只記錄處理）
    source_file TEXT,
    source_row INTEGER,
    UNIQUE (case_id, quote_no)
);
CREATE TABLE IF NOT EXISTS followups (
    id INTEGER PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    sent_on TEXT NOT NULL,
    due_on TEXT NOT NULL,
    missing_fields TEXT NOT NULL,  -- JSON
    resolved_on TEXT
);
-- 主管督導：高風險標記（每案一筆）與給負責業務的站內提醒
CREATE TABLE IF NOT EXISTS case_flags (
    case_id INTEGER PRIMARY KEY REFERENCES cases(id),
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    high_risk INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    flagged_by TEXT,
    flagged_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS case_reminders (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER NOT NULL REFERENCES cases(id),
    recipient TEXT NOT NULL,       -- 送出當時的負責業務
    message TEXT NOT NULL,
    sent_by TEXT NOT NULL,
    sent_at TEXT NOT NULL DEFAULT (datetime('now')),
    ack_at TEXT
);
-- 其他系統管理者（主管理者的密碼雜湊在 Secrets；這裡的由主管理者新增，用設定碼自行設定密碼）
CREATE TABLE IF NOT EXISTS admins (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    password_hash TEXT,
    setup_hash TEXT,
    setup_expires_at TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    revoked_at TEXT
);
-- 歷史匯入的原始檔封存（檔案本體在附件儲存區，和可編輯的案件資料分開）
CREATE TABLE IF NOT EXISTS history_archives (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    filename TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size INTEGER NOT NULL,
    storage_key TEXT NOT NULL,
    stats TEXT,
    imported_by TEXT NOT NULL,
    imported_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (tenant_id, sha256)
);
-- 管理後台的草稿（例如公司批次匯入檔，先存起來、預覽確認後再送出）
CREATE TABLE IF NOT EXISTS admin_drafts (
    kind TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    content BLOB NOT NULL,
    saved_by TEXT NOT NULL,
    saved_at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 聯絡紀錄（電話、LINE、郵件、面談、視訊）；token 唯一，重新整理不會重複新增
CREATE TABLE IF NOT EXISTS contact_logs (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER NOT NULL REFERENCES cases(id),
    channel TEXT NOT NULL,
    summary TEXT NOT NULL,
    intent TEXT,
    result TEXT NOT NULL,
    contacted_at TEXT NOT NULL,
    next_on TEXT,
    actor TEXT NOT NULL,
    token TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 待辦的「稍後提醒」：until 之前不出現
CREATE TABLE IF NOT EXISTS todo_snoozes (
    case_id INTEGER NOT NULL REFERENCES cases(id),
    event TEXT NOT NULL,
    until TEXT NOT NULL,
    actor TEXT NOT NULL,
    PRIMARY KEY (case_id, event)
);
-- 報價草稿（每人每案一份，自動儲存）與報價範本
CREATE TABLE IF NOT EXISTS quote_drafts (
    case_id INTEGER NOT NULL REFERENCES cases(id),
    actor TEXT NOT NULL,
    data TEXT NOT NULL,
    saved_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (case_id, actor)
);
CREATE TABLE IF NOT EXISTS quote_templates (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    items TEXT NOT NULL,
    included TEXT,
    excluded TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (tenant_id, name)
);
-- 附條件核准的條件：全部完成前不可寄送
CREATE TABLE IF NOT EXISTS quote_conditions (
    id INTEGER PRIMARY KEY,
    quote_id INTEGER NOT NULL REFERENCES quotes(id),
    text TEXT NOT NULL,
    set_by TEXT NOT NULL,
    done_by TEXT,
    done_at TEXT,
    done_note TEXT
);
-- 負責人異動歷程：分派、改派、代理、交接、協辦
CREATE TABLE IF NOT EXISTS owner_changes (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER NOT NULL REFERENCES cases(id),
    kind TEXT NOT NULL,
    from_owner TEXT,
    to_owner TEXT,
    reason TEXT,
    actor TEXT NOT NULL,
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 請假代理
CREATE TABLE IF NOT EXISTS staff_away (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    name TEXT NOT NULL,
    from_on TEXT NOT NULL,
    to_on TEXT NOT NULL,
    delegate TEXT NOT NULL,
    set_by TEXT NOT NULL
);
-- 交辦與風險追蹤：指定負責人、要求與期限；業務回報後由主管接受或退回；逾期的重大風險升級總經理
CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER REFERENCES cases(id),
    kind TEXT NOT NULL,            -- 交辦 / 風險
    title TEXT NOT NULL,
    detail TEXT,
    owner TEXT NOT NULL,
    due_on TEXT NOT NULL,
    impact INTEGER,                -- 影響金額（風險）
    status TEXT NOT NULL DEFAULT '進行中',   -- 進行中 / 待複核 / 已結案
    report TEXT,
    reported_at TEXT,
    review_note TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    closed_by TEXT,
    closed_at TEXT
);
CREATE TABLE IF NOT EXISTS assignment_log (
    id INTEGER PRIMARY KEY,
    assignment_id INTEGER NOT NULL REFERENCES assignments(id),
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    note TEXT,
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 業績目標（owner 空白＝團隊）
CREATE TABLE IF NOT EXISTS sales_targets (
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    month TEXT NOT NULL,           -- YYYY-MM
    owner TEXT NOT NULL DEFAULT '',
    amount INTEGER NOT NULL,
    set_by TEXT NOT NULL,
    PRIMARY KEY (tenant_id, month, owner)
);
-- 收款與開票：每案依合約分期
CREATE TABLE IF NOT EXISTS billing (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER NOT NULL REFERENCES cases(id),
    kind TEXT NOT NULL,            -- 訂金 / 分期 / 尾款
    amount INTEGER NOT NULL,       -- 含稅應收
    due_on TEXT NOT NULL,
    accepted_on TEXT,              -- 交付驗收日（認列營收）
    invoiced_on TEXT,
    invoice_no TEXT,
    received_on TEXT,
    received_amount INTEGER,
    note TEXT,
    created_by TEXT NOT NULL
);
-- 週報版本：每次產生都保留，含資料截止時間
CREATE TABLE IF NOT EXISTS weekly_reports (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    cutoff TEXT NOT NULL,
    data TEXT NOT NULL,            -- JSON
    ai_summary TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 無期限待辦的處理期限（主管批次設定），或刻意不設期限的原因
CREATE TABLE IF NOT EXISTS todo_due (
    case_id INTEGER NOT NULL REFERENCES cases(id),
    event TEXT NOT NULL,
    due TEXT,
    no_due_reason TEXT,
    set_by TEXT NOT NULL,
    PRIMARY KEY (case_id, event)
);
-- 最近瀏覽與收藏的案件
CREATE TABLE IF NOT EXISTS case_marks (
    staff TEXT NOT NULL,
    tenant_id INTEGER NOT NULL,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    starred INTEGER NOT NULL DEFAULT 0,
    viewed_at TEXT,
    PRIMARY KEY (tenant_id, staff, case_id)
);
-- 實際成本（結算用）
CREATE TABLE IF NOT EXISTS case_costs (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER NOT NULL REFERENCES cases(id),
    item TEXT NOT NULL,
    amount INTEGER NOT NULL,
    on_date TEXT NOT NULL,
    created_by TEXT NOT NULL
);
-- 越級介入與授權（總經理介入主管處理中的事項）
CREATE TABLE IF NOT EXISTS interventions (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER REFERENCES cases(id),
    actor TEXT NOT NULL,
    original TEXT,
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    impact TEXT,
    before TEXT,
    after TEXT,
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 決策成果追蹤：決策、執行人、預期與實際成果
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER,
    title TEXT NOT NULL,
    owner TEXT NOT NULL,
    expected TEXT,
    actual TEXT,
    follow_up TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    closed_at TEXT
);
-- 目標調整歷程（保留舊目標、調整人與原因）
CREATE TABLE IF NOT EXISTS target_history (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL,
    month TEXT NOT NULL,
    owner TEXT NOT NULL DEFAULT '',
    old_amount INTEGER,
    new_amount INTEGER,
    reason TEXT,
    actor TEXT NOT NULL,
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 後台服務檢查結果（Supabase、Gemini、各公司收信）與排程執行歷程
CREATE TABLE IF NOT EXISTS service_checks (
    id INTEGER PRIMARY KEY,
    service TEXT NOT NULL,
    tenant_id INTEGER NOT NULL DEFAULT 0,
    ok INTEGER NOT NULL,
    detail TEXT,
    actor TEXT,
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 資料分類申請：業務申請、主管確認或駁回
CREATE TABLE IF NOT EXISTS class_requests (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER NOT NULL REFERENCES cases(id),
    from_class TEXT,
    to_class TEXT NOT NULL,
    reason TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '待確認',
    decided_by TEXT,
    decided_at TEXT,
    note TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 全系統的管理操作（不屬於任何一家公司）：管理者權限、週報同步、異常處理
CREATE TABLE IF NOT EXISTS admin_events (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    actor TEXT NOT NULL,
    detail TEXT,
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 系統異常（相同來源合併；記錄處理人與解除時間）
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    tenant_id INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 1,
    first_at TEXT NOT NULL DEFAULT (datetime('now')),
    last_at TEXT NOT NULL DEFAULT (datetime('now')),
    handler TEXT,
    resolved_at TEXT,
    note TEXT
);
-- 每筆入帳（可多次部分入帳；退款為負數）
CREATE TABLE IF NOT EXISTS billing_receipts (
    id INTEGER PRIMARY KEY,
    bill_id INTEGER NOT NULL REFERENCES billing(id),
    amount INTEGER NOT NULL,
    on_date TEXT NOT NULL,
    note TEXT,
    created_by TEXT NOT NULL
);
-- 畫面上可調的系統設定（寄信模式、收信信箱開關等）；tenant_id=0 為全系統。密碼類一律留在 Secrets
CREATE TABLE IF NOT EXISTS app_settings (
    tenant_id INTEGER NOT NULL DEFAULT 0,
    key TEXT NOT NULL,
    value TEXT,
    updated_by TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (tenant_id, key)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER REFERENCES cases(id),
    kind TEXT NOT NULL,
    actor TEXT NOT NULL,
    detail TEXT,                   -- JSON
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 登入嘗試（含不存在的帳號），用來做連續輸錯鎖定
-- 服務方案與席次（平台管理；A5-17）
CREATE TABLE IF NOT EXISTS service_plans (
    tenant_id INTEGER PRIMARY KEY REFERENCES tenants(id),
    plan TEXT NOT NULL DEFAULT '試用',
    seat_limit INTEGER,
    status TEXT NOT NULL DEFAULT '服務中',
    expires_on TEXT,
    reason TEXT,
    updated_by TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 企業核准的臨時技術支援（A5-07）與支援存取紀錄（A5-08，不含營運內容）
CREATE TABLE IF NOT EXISTS support_grants (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    supporter TEXT NOT NULL,
    purpose TEXT NOT NULL,
    data_scope TEXT NOT NULL,
    actions TEXT NOT NULL DEFAULT '唯讀',
    approved_by TEXT NOT NULL,
    approver_role TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    revoked_by TEXT
);
CREATE TABLE IF NOT EXISTS support_log (
    id INTEGER PRIMARY KEY,
    grant_id INTEGER REFERENCES support_grants(id),
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    result TEXT NOT NULL,
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 頁面耗時（A5-18）：只有頁面名稱、毫秒與版本
CREATE TABLE IF NOT EXISTS perf_samples (
    id INTEGER PRIMARY KEY,
    page TEXT NOT NULL,
    ms INTEGER NOT NULL,
    version TEXT,
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 使用者個人設定（工作台版面、篩選、儀表板配置；S7-11、M7-17、G7-11）
CREATE TABLE IF NOT EXISTS user_prefs (
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    user_name TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (tenant_id, user_name, key)
);
-- 每日預測快照（G7-18）：同一批案件的預測與日後結果對照
CREATE TABLE IF NOT EXISTS forecast_snapshots (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    as_of TEXT NOT NULL,
    case_id INTEGER NOT NULL REFERENCES cases(id),
    amount INTEGER NOT NULL,
    probability INTEGER NOT NULL,
    expected INTEGER NOT NULL,
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS login_attempts (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL,
    ok INTEGER NOT NULL,
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- 變更單：客戶中途追加需求，連回原報價，核准後自動加一筆追加應收
CREATE TABLE IF NOT EXISTS change_orders (
    id INTEGER PRIMARY KEY,
    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
    case_id INTEGER NOT NULL REFERENCES cases(id),
    base_quote_id INTEGER NOT NULL REFERENCES quotes(id),
    title TEXT NOT NULL,
    reason TEXT NOT NULL,
    hours REAL NOT NULL DEFAULT 0,
    amount_ex_tax INTEGER NOT NULL,
    total_incl_tax INTEGER NOT NULL,
    customer_ref TEXT NOT NULL,
    need_gm INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    decided_by TEXT,
    decided_at TEXT,
    note TEXT
);
-- 維護解鎖：有一列時才允許刪除報價、簽核與事件（只給移除示範資料用，用完即清）
CREATE TABLE IF NOT EXISTS maint_unlock (
    reason TEXT NOT NULL,
    by TEXT NOT NULL,
    at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

# 防竄改觸發器（欄位補齊後才建立）：已核准／已寄出報價不能改內容；簽核與事件紀錄不能修改，刪除需維護解鎖。
# 應用程式、企業管理者與平台人員都受同一條規則約束。
# 例外：員工改名（保留同一員工 ID，A-04）可更新簽核人與操作者姓名，其餘欄位一律不能改。
TRIGGERS = """
DROP TRIGGER IF EXISTS trg_event_no_update;   -- 2026-12-16：detail 改由 trg_event_detail_locked 管（去識別化需維護解鎖）
CREATE TRIGGER IF NOT EXISTS trg_quote_locked BEFORE UPDATE OF case_id, version, quote_no, quote_date, cost, mgmt_fee,
    price_ex_tax, total_incl_tax, items, included, excluded, special_terms, payment_terms ON quotes
    WHEN OLD.status IN ('已核准','已寄出')
BEGIN SELECT RAISE(ABORT, '已核准的報價不可修改內容，請建立新版本重新送核'); END;
CREATE TRIGGER IF NOT EXISTS trg_quote_hash_once BEFORE UPDATE OF approved_hash ON quotes
    WHEN OLD.approved_hash IS NOT NULL
BEGIN SELECT RAISE(ABORT, '核准指紋不可變更'); END;
CREATE TRIGGER IF NOT EXISTS trg_quote_no_delete BEFORE DELETE ON quotes
    WHEN NOT EXISTS (SELECT 1 FROM maint_unlock)
BEGIN SELECT RAISE(ABORT, '報價紀錄不可刪除'); END;
CREATE TRIGGER IF NOT EXISTS trg_approval_no_update BEFORE UPDATE OF quote_id, role, decision, note, items, at ON approvals
BEGIN SELECT RAISE(ABORT, '簽核紀錄不可修改'); END;
CREATE TRIGGER IF NOT EXISTS trg_approval_no_delete BEFORE DELETE ON approvals
    WHEN NOT EXISTS (SELECT 1 FROM maint_unlock)
BEGIN SELECT RAISE(ABORT, '簽核紀錄不可刪除'); END;
CREATE TRIGGER IF NOT EXISTS trg_event_no_update BEFORE UPDATE OF tenant_id, case_id, kind, at ON events
BEGIN SELECT RAISE(ABORT, '異動紀錄不可修改'); END;
CREATE TRIGGER IF NOT EXISTS trg_event_detail_locked BEFORE UPDATE OF detail ON events
    WHEN NOT EXISTS (SELECT 1 FROM maint_unlock)
BEGIN SELECT RAISE(ABORT, '異動紀錄不可修改'); END;
CREATE TRIGGER IF NOT EXISTS trg_event_no_delete BEFORE DELETE ON events
    WHEN NOT EXISTS (SELECT 1 FROM maint_unlock)
BEGIN SELECT RAISE(ABORT, '異動紀錄不可刪除'); END;
"""


# 舊資料庫補欄位（CREATE TABLE IF NOT EXISTS 不會新增欄位）
MIGRATIONS = {
    "quotes": {"quote_no": "TEXT", "included": "TEXT", "excluded": "TEXT", "sent_on": "TEXT",
               "replied_on": "TEXT", "customer_decision": "TEXT",   # 客戶回覆日；客戶要求改價／確認
               "special_terms": "TEXT", "payment_terms": "TEXT", "submit_note": "TEXT",  # 特殊條款、付款條件、送審原因
               "approval_reasons": "TEXT",
               "sent_mode": "TEXT",
               "approved_hash": "TEXT"},                            # 最後一關核准時的內容指紋                                # live／test：測試信箱寄出不算客戶已收到                         # 分級授權判斷依據（JSON）
    "weekly_reports": {"manager_note": "TEXT", "note_by": "TEXT", "note_at": "TEXT"},   # 主管批註
    # 帳號資料掛在人員名單上；password_hash 為 PBKDF2 加鹽雜湊。舊版的 pin_hash 欄位保留不動、不再使用
    "staff": {"email": "TEXT", "username": "TEXT", "password_hash": "TEXT", "account_status": "TEXT",
              "account_requested_at": "TEXT", "invite_hash": "TEXT", "invite_expires_at": "TEXT",
              # 雙重驗證：金鑰由伺服器金鑰＋nonce 推導，不直接存；備用碼只存雜湊
              "totp_nonce": "TEXT", "totp_pending": "TEXT", "totp_last_step": "INTEGER", "totp_recovery": "TEXT",
              "totp_enabled_at": "TEXT"},
    "sources": {"suspicious": "INTEGER NOT NULL DEFAULT 0", "suspicious_reason": "TEXT",
                "sender": "TEXT",    # 原寄件人（轉寄信為原寄件人），供歸案建議使用；舊資料為空
                "imported_by": "TEXT"},   # 上傳或匯入的人；業務只看得到自己匯入的待歸案來源
    "candidates": {"extractor": "TEXT"},   # 'AI'＝AI 建議值；空白＝規則或人工登錄
    "cases": {"next_followup_on": "TEXT", "next_followup_note": "TEXT",   # 業務自排的下次跟進日
              "pii_erased_at": "TEXT", "pii_erased_ref": "TEXT",           # 個資去識別化時間與依據
              "important": "INTEGER NOT NULL DEFAULT 0",                   # 重要客戶（關係維護提醒）
              "created_by": "TEXT", "recorder": "TEXT", "supervisor": "TEXT",  # 資料建立人、記錄人、督導主管
              "assist": "TEXT", "priority": "TEXT", "complexity": "INTEGER",     # 協辦（JSON）、優先順序、難度 1–5
              "verify_due": "TEXT", "expected_advance_on": "TEXT", "expected_close_on": "TEXT",
              "budget_status": "TEXT",                                     # 已提供／客戶拒絕透露／尚未決定／要求先報價
              "pref_channel": "TEXT", "pref_time": "TEXT",                 # 客戶偏好聯絡管道與時段
              "is_test": "INTEGER NOT NULL DEFAULT 0",
              "data_class": "TEXT",          # 正式／展示／測試；NULL＝未分類（視為正式）
              "budget_period": "TEXT"},                                    # 預算期間：合約總額／每月／每年（S4-13）                    # 測試案件：不計入正式業績（S4-04）
    "approvals": {"items": "TEXT"},
    "quotes_plan": {},        # 退回時標出要修改的品項代碼（JSON）
}


def _migrate(conn: sqlite3.Connection) -> None:
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for col, decl in cols.items():
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    # 索引要等欄位補齊後才能建立
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_staff_username ON staff(username)")
    conn.executescript(TRIGGERS)
    conn.commit()


def _schema_version() -> int:
    import hashlib
    raw = (SCHEMA + TRIGGERS + repr(sorted((t, sorted(c.items())) for t, c in MIGRATIONS.items()))).encode()
    return int(hashlib.sha256(raw).hexdigest()[:7], 16)


def ensure_schema(conn: sqlite3.Connection, force: bool = False) -> bool:
    """程式更新後補上新資料表與欄位。雲端更新程式碼時不一定重開資料庫連線，所以每次取用連線都要檢查；
    版本號記在 PRAGMA user_version，相同就直接略過。回傳是否有更新。"""
    want = _schema_version()
    if not force and conn.execute("PRAGMA user_version").fetchone()[0] == want:
        return False
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.execute(f"PRAGMA user_version = {want}")
    conn.commit()
    return True


def connect(path: str | Path = "data/casemgr.db") -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    ensure_schema(conn, force=True)     # 開啟時一律完整檢查
    return conn
