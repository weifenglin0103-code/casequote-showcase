"""設定檔同步到 Supabase Storage（假 Storage）：雲端改過的檔案重啟後還原，只改 repo 的檔案照常生效。"""
import json
import shutil
from pathlib import Path

import pytest

from casemgr.config import CONFIG_DIR, load_config
from casemgr.config_sync import MANIFEST, ConfigSync


class FakeStore:
    def __init__(self):
        self.objects = {}

    def download(self, name):
        return self.objects.get(name)

    def upload(self, name, data):
        assert name.isascii(), name          # Supabase Storage 的檔名只能用英數字
        self.objects[name] = data


@pytest.fixture
def repo(tmp_path):
    d = tmp_path / "config"
    shutil.copytree(CONFIG_DIR, d)
    return d


def fresh_container(repo_dir, tmp_path, n):
    """模擬雲端重啟：磁碟回到 repo 版。"""
    d = tmp_path / f"boot{n}"
    shutil.copytree(repo_dir, d)
    return d


def test_unchanged_repo_files_not_uploaded(repo):
    store = FakeStore()
    cs = ConfigSync(store, repo)
    cs.restore()
    assert cs.sync() == [] and store.objects == {}


def test_app_upload_survives_restart(repo, tmp_path):
    store = FakeStore()
    boot1 = fresh_container(repo, tmp_path, 1)
    cs = ConfigSync(store, boot1)
    cs.restore()
    ind = boot1 / "industries" / "產業設定_裝潢.xlsx"
    new_ind = boot1 / "industries" / "產業設定_測試業.xlsx"
    new_ind.write_bytes(ind.read_bytes())                     # 新增產業（內容沿用，只看檔案同步）
    tenants = boot1 / "試用客戶設定.xlsx"
    tenants.write_bytes(tenants.read_bytes() + b"")           # 沒變：不上傳
    assert cs.sync("管理者") == ["industries/產業設定_測試業.xlsx"]
    m = json.loads(store.objects[MANIFEST])
    assert m["history"][-1]["by"] == "管理者"
    assert cs.sync() == []                                    # 沒再變動就不重傳

    boot2 = fresh_container(repo, tmp_path, 2)
    assert not (boot2 / "industries" / "產業設定_測試業.xlsx").exists()
    cs2 = ConfigSync(store, boot2)
    assert cs2.restore() == ["industries/產業設定_測試業.xlsx"]
    assert (boot2 / "industries" / "產業設定_測試業.xlsx").read_bytes() == new_ind.read_bytes()
    assert cs2.sync() == []


def test_cloud_edit_wins_over_repo_and_repo_only_edit_applies(repo, tmp_path):
    from openpyxl import load_workbook
    store = FakeStore()
    boot1 = fresh_container(repo, tmp_path, 1)
    cs = ConfigSync(store, boot1)
    cs.restore()
    p = boot1 / "試用客戶設定.xlsx"
    wb = load_workbook(p)
    wb.active["Z1"] = "雲端改過"
    wb.save(p)
    assert cs.sync() == ["試用客戶設定.xlsx"]
    edited = p.read_bytes()

    # repo 只改了另一個檔案：重啟後雲端檔案還原、repo 的改動照常生效
    rp = repo / "industries" / "產業設定_裝潢.xlsx"
    wb = load_workbook(rp)
    wb["說明"]["A20"] = "repo 改過"
    wb.save(rp)
    boot2 = fresh_container(repo, tmp_path, 2)
    cs2 = ConfigSync(store, boot2)
    assert cs2.restore() == ["試用客戶設定.xlsx"]
    assert (boot2 / "試用客戶設定.xlsx").read_bytes() == edited
    assert (boot2 / "industries" / "產業設定_裝潢.xlsx").read_bytes() == rp.read_bytes()
    assert cs2.sync() == []
    load_config(boot2)                                        # 還原後的設定讀得起來


def test_no_upload_when_manifest_unreadable(repo):
    class Down(FakeStore):
        def download(self, name):
            raise OSError("offline")
    cs = ConfigSync(Down(), repo)
    with pytest.raises(OSError):
        cs.restore()
    (repo / "industries" / "x.xlsx").write_bytes(b"x")
    assert cs.sync() == []          # 沒讀到雲端紀錄前不上傳，避免蓋掉 manifest


def test_tampered_manifest_cannot_escape(repo, tmp_path):
    store = FakeStore()
    store.objects[MANIFEST] = json.dumps({"files": {"../evil.xlsx": {"key": "k", "sha": "0"}}}).encode()
    ConfigSync(store, repo).restore()
    assert not (repo.parent / "evil.xlsx").exists()


def test_corrupt_blob_keeps_local(repo):
    store = FakeStore()
    store.objects[MANIFEST] = json.dumps({"files": {"試用客戶設定.xlsx": {"key": "config/blob/a.xlsx", "sha": "abc"}}}).encode()
    store.objects["config/blob/a.xlsx"] = b"garbage"
    before = (repo / "試用客戶設定.xlsx").read_bytes()
    assert ConfigSync(store, repo).restore() == []
    assert (repo / "試用客戶設定.xlsx").read_bytes() == before
