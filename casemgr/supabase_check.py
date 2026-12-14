"""Supabase 連線檢查：給管理後台「系統狀態」用。只回報是否設定、金鑰種類與各項呼叫的結果，不顯示任何金鑰內容。"""
from __future__ import annotations

import base64
import json
import re
from typing import Callable, Optional

from .cred_store import TABLE
from .db_sync import BUCKET

EXPECTED_REF = "fhjyjjkpvlvcokfyfbtn"     # 「企業解題03」專案


def key_kind(key: Optional[str]) -> tuple[str, bool]:
    """回傳（說明, 可用於伺服器端寫入）。"""
    if not key:
        return "未設定", False
    key = key.strip()
    if key.startswith("sb_secret_"):
        return "新版 secret key（正確）", True
    if key.startswith("sb_publishable_"):
        return "publishable key（錯誤：這是公開金鑰，不能寫入，請改用 secret key）", False
    if key.startswith("eyJ"):
        try:
            part = key.split(".")[1]
            role = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("role")
        except Exception:  # noqa: BLE001
            return "JWT 格式無法解讀", False
        if role == "service_role":
            return "舊版 service_role JWT（可用）", True
        return f"舊版 JWT，角色是 {role}（錯誤：請改用 service_role 或 secret key）", False
    return "格式不明（應以 sb_secret_ 開頭）", False


def project_ref(url: Optional[str]) -> Optional[str]:
    m = re.match(r"^https://([a-z0-9]+)\.supabase\.co/?$", (url or "").strip())
    return m.group(1) if m else None


def run(secret: Callable[[str], Optional[str]], session=None) -> list[dict]:
    """逐項檢查，回傳 [{"項目", "結果", "ok"}]。"""
    out = []
    url, key = secret("SUPABASE_URL"), secret("SUPABASE_SERVICE_ROLE_KEY")
    ref = project_ref(url)
    if not url:
        out.append({"項目": "SUPABASE_URL", "結果": "未設定（Secrets 裡沒有這一行，或放在 [xxx] 區段之後）", "ok": False})
    elif not ref:
        out.append({"項目": "SUPABASE_URL", "結果": "格式不對，應為 https://<專案代碼>.supabase.co（結尾不要加路徑）",
                    "ok": False})
    else:
        same = ref == EXPECTED_REF
        out.append({"項目": "SUPABASE_URL", "結果": f"專案代碼 {ref}" + ("（企業解題03，正確）" if same else
                                                                    f"（不是企業解題03 的 {EXPECTED_REF}）"), "ok": same})
    kind, usable = key_kind(key)
    out.append({"項目": "SUPABASE_SERVICE_ROLE_KEY", "結果": kind, "ok": usable})
    if not (ref and key):
        out.append({"項目": "連線測試", "結果": "略過：上面兩項要先設定", "ok": False})
        return out
    import requests
    s = session or requests.Session()
    s.headers.update({"apikey": key.strip()})
    if key.strip().startswith("eyJ"):
        s.headers["Authorization"] = f"Bearer {key.strip()}"
    base = url.strip().rstrip("/")

    def call(label, fn, ok_text):
        try:
            r = fn()
        except Exception as e:  # noqa: BLE001
            out.append({"項目": label, "結果": f"連不到：{type(e).__name__}", "ok": False})
            return None
        if r.status_code >= 300:
            msg = ""
            try:
                body = r.json()
                msg = body.get("message") or body.get("error") or ""
            except Exception:  # noqa: BLE001
                pass
            out.append({"項目": label, "結果": f"HTTP {r.status_code} {msg}".strip(), "ok": False})
            return None
        out.append({"項目": label, "結果": ok_text(r), "ok": True})
        return r

    call("Storage：casemgr-backups", lambda: s.post(f"{base}/storage/v1/object/list/{BUCKET}",
                                                   json={"prefix": "", "limit": 100}, timeout=20),
         lambda r: f"可讀取，根目錄有 {len(r.json())} 個項目")
    call(f"資料表：{TABLE}", lambda: s.get(f"{base}/rest/v1/{TABLE}", params={"select": "staff_key"},
                                         headers={"Prefer": "count=exact", "Range": "0-0"}, timeout=20),
         lambda r: f"可讀取，共 {r.headers.get('content-range', '*/?').split('/')[-1]} 筆帳號")
    if call("資料表：casemgr_admins", lambda: s.get(f"{base}/rest/v1/casemgr_admins", params={"select": "email"},
                                                  headers={"Prefer": "count=exact", "Range": "0-0"}, timeout=20),
            lambda r: f"可讀取，共 {r.headers.get('content-range', '*/?').split('/')[-1]} 位管理者") is None:
        out[-1]["結果"] += "（請在 SQL Editor 執行 docs/supabase_admins.sql 建表）"
    call("寫入測試（Storage）", lambda: s.post(f"{base}/storage/v1/object/{BUCKET}/health/check.txt", data=b"ok",
                                             headers={"x-upsert": "true", "Content-Type": "text/plain"}, timeout=20),
         lambda r: "可寫入")
    return out
