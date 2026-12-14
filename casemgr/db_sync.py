"""整個 SQLite 資料庫備份到 Supabase Storage，雲端重啟後自動還原。

Streamlit Community Cloud 的磁碟在 App 重啟或重新部署後會清空。啟用後：
- 啟動時：本機還沒有資料庫檔，就從私有 bucket「casemgr-backups」下載 latest.db 還原。
- 每次畫面執行完：資料有異動且距上次上傳超過 DEBOUNCE 秒，就上傳一份快照覆蓋 latest.db，
  並保留當天的 daily/YYYY-MM-DD.db（可手動回復到某一天）。
快照用 sqlite3 的 backup API 產生，不會拿到寫到一半的檔案。bucket 為私有、不建 policy，只有 service role 金鑰能讀寫。
設定與 cred_store 相同：SUPABASE_URL、SUPABASE_SERVICE_ROLE_KEY（只放 Secrets）。
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time
from datetime import date
from pathlib import Path
from typing import Callable, Optional

BUCKET = "casemgr-backups"
LATEST = "latest.db"
DEBOUNCE = 20          # 秒；避免每次點擊都上傳


class StorageBackup:
    def __init__(self, url: str, key: str, session=None):
        import requests
        self.base = url.rstrip("/") + "/storage/v1/object"
        self.s = session or requests.Session()
        self.s.headers.update({"apikey": key})
        if key.startswith("eyJ"):
            self.s.headers["Authorization"] = f"Bearer {key}"

    def download(self, name: str) -> Optional[bytes]:
        r = self.s.get(f"{self.base}/{BUCKET}/{name}", timeout=30)
        if r.status_code == 404 or (r.status_code == 400 and "not_found" in r.text.replace(" ", "").lower()
                                    or r.status_code == 400 and "notfound" in r.text.replace(" ", "").lower()):
            return None                      # 還沒有任何備份；其他 400（例如金鑰錯誤）要報錯，不能當成沒有備份
        r.raise_for_status()
        return r.content

    def upload(self, name: str, data: bytes) -> None:
        r = self.s.post(f"{self.base}/{BUCKET}/{name}", data=data, timeout=60,
                        headers={"x-upsert": "true", "Content-Type": "application/octet-stream"})
        r.raise_for_status()


    def delete(self, name: str) -> None:
        r = self.s.delete(f"{self.base}/{BUCKET}", json={"prefixes": [name]}, timeout=30)
        r.raise_for_status()


class LocalStore:
    """沒設定 Supabase 時（本機）把檔案存在資料夾，介面同 StorageBackup。"""

    def __init__(self, root):
        from pathlib import Path
        self.root = Path(root)

    def _p(self, name: str):
        p = (self.root / name).resolve()
        if self.root.resolve() not in p.parents:
            raise ValueError("檔名不合法")
        return p

    def download(self, name: str) -> Optional[bytes]:
        p = self._p(name)
        return p.read_bytes() if p.exists() else None

    def upload(self, name: str, data: bytes) -> None:
        p = self._p(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def delete(self, name: str) -> None:
        p = self._p(name)
        if p.exists():
            p.unlink()


def from_secrets(secret: Callable[[str], Optional[str]]) -> Optional[StorageBackup]:
    url, key = secret("SUPABASE_URL"), secret("SUPABASE_SERVICE_ROLE_KEY")
    return StorageBackup(url, key) if url and key else None


def restore_if_missing(db_path: str, store) -> bool:
    """本機沒有資料庫檔時，從 latest.db 還原。回傳是否有還原。"""
    if store is None or db_path == ":memory:" or Path(db_path).exists():
        return False
    data = store.download(LATEST)
    if not data:
        return False
    if not data.startswith(b"SQLite format 3\x00"):
        raise ValueError("備份檔不是 SQLite 資料庫，略過還原")
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(db_path).with_suffix(".restore")
    tmp.write_bytes(data)
    os.replace(tmp, db_path)
    return True


def snapshot(conn: sqlite3.Connection) -> bytes:
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "snap.db"
        dst = sqlite3.connect(path)
        try:
            conn.backup(dst)
        finally:
            dst.close()
        return path.read_bytes()


class Syncer:
    """記錄上次上傳時的異動次數，只在有變動且超過間隔時上傳。"""

    def __init__(self, store, clock=time.monotonic, today=date.today):
        self.store, self.clock, self.today = store, clock, today
        self.synced_changes: Optional[int] = None
        self.last_upload = float("-inf")

    def maybe_upload(self, conn: sqlite3.Connection, force: bool = False) -> bool:
        if self.store is None:
            return False
        changes = conn.total_changes
        if self.synced_changes is None:           # 剛啟動：以目前狀態為基準，不必立即上傳
            self.synced_changes = changes
            return False
        if changes == self.synced_changes and not force:
            return False
        if not force and self.clock() - self.last_upload < DEBOUNCE:
            return False
        data = snapshot(conn)
        self.store.upload(LATEST, data)
        self.store.upload(f"daily/{self.today().isoformat()}.db", data)
        self.synced_changes, self.last_upload = changes, self.clock()
        return True
