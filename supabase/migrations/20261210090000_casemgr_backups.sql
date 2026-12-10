-- 業務案件系統：資料庫快照備份用的私有 Storage bucket（casemgr/db_sync.py）。
-- 不建立任何 storage.objects policy：只有 service role 金鑰能讀寫，anon／authenticated 一律無權限。
insert into storage.buckets (id, name, public, file_size_limit)
values ('casemgr-backups', 'casemgr-backups', false, 52428800)
on conflict (id) do update set public = false;

-- 帳號憑證表：每次更新自動記錄時間
create or replace function public.casemgr_touch_updated_at()
returns trigger language plpgsql set search_path = '' as $$
begin
  new.updated_at := now();
  return new;
end;
$$;
revoke execute on function public.casemgr_touch_updated_at() from public, anon, authenticated;

drop trigger if exists casemgr_credentials_touch on public.casemgr_credentials;
create trigger casemgr_credentials_touch
  before update on public.casemgr_credentials
  for each row execute function public.casemgr_touch_updated_at();
