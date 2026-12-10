-- 業務案件系統（Streamlit）帳號憑證表：只存帳號名稱、密碼雜湊、帳號狀態與邀請碼雜湊，不存明碼。
-- 在 Supabase → SQL Editor 執行一次即可。開啟 RLS 且不建任何 policy：只有 service_role 金鑰能讀寫。
create table if not exists public.casemgr_credentials (
  staff_key         text primary key,          -- 公司代碼.姓名，例如 LY.林佑廷
  tenant_code       text not null,
  staff_name        text not null,
  email             text,
  username          text,
  password_hash     text,
  account_status    text,
  invite_hash       text,
  invite_expires_at text,
  updated_at        timestamptz not null default now()
);
alter table public.casemgr_credentials enable row level security;
revoke all on public.casemgr_credentials from anon, authenticated;
