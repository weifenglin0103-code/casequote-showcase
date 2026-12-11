"""設定檔（試用客戶設定、產業設定）同步到 Supabase Storage，雲端重啟後自動還原。

Streamlit Community Cloud 重啟或重新部署後，磁碟會回到 GitHub repo 的版本；在「設定管理」或管理後台
新增的廠商、上傳的產業設定若沒有另外保存就會消失。啟用後：
- 啟動時（讀設定之前）：依 config/manifest.json 把雲端保存的設定檔寫回本機。雲端版優先於 repo 版。
- 每次畫面執行完：設定檔跟 repo 版或上次保存的不同，就上傳一份並更新 manifest。
  和 repo 版相同、也從沒在雲端改過的檔案不上傳，所以只改 repo 的檔案照常生效。
- Storage 的檔名只能用英數字，實際檔案以內容雜湊命名（config/blob/<sha256>.xlsx），
  manifest 記錄「設定檔路徑 → 檔案」與歷史版本，舊版不會被覆蓋，可手動回復。
- 若在雲端改過某個檔案，之後又改了 repo 的同一個檔案，仍以雲端版為準；要改用 repo 版請在畫面重新上傳。
用的是 db_sync 的 bucket「casemgr-backups」與同一組 SUPABASE_URL、SUPABASE_SERVICE_ROLE_KEY，不需要新的 SQL。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

MANIFEST = "config/manifest.json"
HISTORY_MAX = 200


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def config_files(config_dir: Path) -> dict[str, Path]:
    """要同步的設定檔：試用客戶設定與各產業設定（不含 history/ 與 Excel 暫存檔）。"""
    out = {}
    for p in [config_dir / "試用客戶設定.xlsx", *sorted((config_dir / "industries").glob("*.xlsx"))]:
        if p.exists() and not p.name.startswith("~$"):
            out[p.relative_to(config_dir).as_posix()] = p
    return out


class ConfigSync:
    def __init__(self, store, config_dir: Path):
        self.store, self.dir = store, Path(config_dir)
        # 還原之前的檔案就是 repo 版：記下來，未在雲端改過的檔案不用上傳
        self.repo = {rel: _sha(p.read_bytes()) for rel, p in config_files(self.dir).items()}
        self.manifest: Optional[dict] = None     # None＝還沒成功讀到雲端狀態，此時不上傳，避免蓋掉別人的紀錄
        self.known: dict[str, str] = {}
        self.restored: list[str] = []

    def restore(self) -> list[str]:
        """把雲端保存的設定檔寫回本機，回傳有寫回的路徑。"""
        if self.store is None:
            return []
        raw = self.store.download(MANIFEST)
        manifest = json.loads(raw) if raw else {"files": {}, "history": []}
        for rel, entry in manifest.get("files", {}).items():
            if ".." in Path(rel).parts or Path(rel).is_absolute():
                continue                                   # manifest 被竄改時不寫到設定資料夾以外
            target = self.dir / rel
            if target.exists() and _sha(target.read_bytes()) == entry["sha"]:
                continue
            data = self.store.download(entry["key"])
            if data is None or _sha(data) != entry["sha"]:
                continue                                   # 檔案遺失或內容不符：保留本機版本
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            self.restored.append(rel)
        self.manifest = manifest
        self.known = {rel: _sha(p.read_bytes()) for rel, p in config_files(self.dir).items()}
        return self.restored

    def sync(self, actor: str = "") -> list[str]:
        """上傳有變動的設定檔，回傳上傳的路徑。"""
        if self.store is None or self.manifest is None:
            return []
        files = self.manifest.setdefault("files", {})
        uploaded = []
        for rel, p in config_files(self.dir).items():
            data = p.read_bytes()
            sha = _sha(data)
            if sha == self.known.get(rel):
                continue
            if rel not in files and sha == self.repo.get(rel):
                self.known[rel] = sha
                continue
            key = f"config/blob/{sha}{p.suffix}"
            self.store.upload(key, data)
            at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            files[rel] = {"key": key, "sha": sha, "at": at, "repo_sha": self.repo.get(rel)}
            hist = self.manifest.setdefault("history", [])
            hist.append({"path": rel, "key": key, "at": at, "by": actor})
            del hist[:-HISTORY_MAX]
            self.known[rel] = sha
            uploaded.append(rel)
        if uploaded:
            self.store.upload(MANIFEST, json.dumps(self.manifest, ensure_ascii=False, indent=1).encode())
        return uploaded
