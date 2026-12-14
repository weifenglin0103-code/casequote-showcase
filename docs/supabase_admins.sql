-- 業務案件系統（Streamlit）管理者表：其他管理者的姓名、信箱、密碼雜湊、設定碼雜湊與狀態，不存明碼。
-- 主管理者的密碼雜湊仍只放 Streamlit Secrets（CASEMGR_ADMIN_PASSWORD_HASH），不在這張表。
-- 在 Supabase → SQL Editor 執行一次即可。開啟 RLS 且不建任何 policy：只有 service_role／secret 金鑰能讀寫。
create table if not exists public.casemgr_admins (
  email            text primary key,
  name             text not null,
  password_hash    text,
  setup_hash       text,
  setup_expires_at text,
  active           boolean not null default true,
  created_by       text not null,
  created_at       text,
  revoked_at       text,
  updated_at       timestamptz not null default now()
);
alter table public.casemgr_admins enable row level security;
revoke all on public.casemgr_admins from anon, authenticated;
