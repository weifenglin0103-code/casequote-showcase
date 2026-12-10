-- 明確寫出「前端角色不可存取」：只有 service role（Streamlit 後端）能讀寫帳號憑證表。
-- 效果與「開 RLS 不建 policy」相同，但意圖寫在資料庫裡，也讓 Security Advisor 不再提示 RLS Enabled No Policy。
drop policy if exists casemgr_credentials_no_client_access on public.casemgr_credentials;
create policy casemgr_credentials_no_client_access on public.casemgr_credentials
  as restrictive for all to anon, authenticated
  using (false) with check (false);
