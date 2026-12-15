"""測試／示範案件與正式業績分開（S4-04、M4-04、G4-01，前台第四輪）。

- 測試案件：案件頁手動標記（cases.is_test=1），或客戶名稱以「示範｜」「測試｜」開頭（示範資料、展示預演）。
- 經營指標（成交、有效報價、預估成交、個人業績、週報、預測）預設只算正式案件；
  畫面上的「納入測試／示範資料」切換打開時才一併計入，並在指標旁顯示明顯標籤。
- 清單（待辦、決策、核准）照常列出測試案件，但標上「測試」，避免誤當正式案件處理。

切換值放在 ContextVar：Streamlit 每次執行頁面都會依畫面切換重新設定；排程與腳本維持預設（排除）。
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

from .cases import CaseError, get_case, log_event

PREFIXES = ("示範｜", "測試｜")
CLASSES = ("正式", "展示", "測試")
# 疑似測試的名稱線索（只提示、不自動排除，需人工確認分類）
SUSPECT = ("（測試）", "(測試)", "測試", "示範", "演練", "test", "demo", "範例")
LABEL = "測試"
_INCLUDE: ContextVar[bool] = ContextVar("casemgr_include_test", default=False)


def including() -> bool:
    return _INCLUDE.get()


def set_including(flag: bool) -> None:
    _INCLUDE.set(bool(flag))


@contextmanager
def include_test(flag: bool = True):
    tok = _INCLUDE.set(bool(flag))
    try:
        yield
    finally:
        _INCLUDE.reset(tok)


def real_sql(alias: str = "") -> str:
    """接在 WHERE 後面的條件；目前設定為納入測試資料時回傳空字串。"""
    if including():
        return ""
    p = f"{alias}." if alias else ""
    likes = " AND ".join(f"{p}company_name NOT LIKE '{x}%'" for x in PREFIXES)
    return f" AND COALESCE({p}is_test,0)=0 AND COALESCE({p}data_class,'正式')='正式' AND {likes}"


def is_test(case) -> bool:
    keys = case.keys() if hasattr(case, "keys") else ()
    flag = case["is_test"] if "is_test" in keys else 0
    cls = case["data_class"] if "data_class" in keys else None
    name = case["company_name"] if "company_name" in keys else ""
    return bool(flag) or (cls or "正式") != "正式" or any((name or "").startswith(x) for x in PREFIXES)


def class_of(case) -> str:
    keys = case.keys() if hasattr(case, "keys") else ()
    cls = case["data_class"] if "data_class" in keys else None
    if cls:
        return cls
    name = case["company_name"] if "company_name" in keys else ""
    if (name or "").startswith("示範｜"):
        return "展示"
    if (case["is_test"] if "is_test" in keys else 0) or (name or "").startswith("測試｜"):
        return "測試"
    return "正式"


def is_suspect(case) -> bool:
    """名稱像測試、但還沒分類的案件：列入待確認清單，不自動排除。"""
    keys = case.keys() if hasattr(case, "keys") else ()
    if (case["data_class"] if "data_class" in keys else None) or is_test(case):
        return False
    name = (case["company_name"] if "company_name" in keys else "") or ""
    return any(x.lower() in name.lower() for x in SUSPECT)


def counts(conn, tenant_id: int) -> dict:
    """畫面提示用：本公司有幾件測試／示範案件被排除。"""
    rows = conn.execute("SELECT * FROM cases WHERE tenant_id=?", (tenant_id,)).fetchall()
    ex = [r for r in rows if is_test(r)]
    from .dashboards import case_amount
    amt = sum(case_amount(conn, r["id"]) or 0 for r in ex)
    return {"測試案件": len(ex), "排除金額": amt, "疑似未分類": sum(is_suspect(r) for r in rows),
            "已納入": including()}


def scope_note(conn, tenant_id: int) -> str:
    """指標旁的口徑說明；沒有測試案件時回傳空字串。"""
    c = counts(conn, tenant_id)
    n = c["測試案件"]
    sus = f"；另有疑似測試、尚未分類 {c['疑似未分類']} 件（仍計入，請主管確認）" if c["疑似未分類"] else ""
    if not n:
        return sus.lstrip("；")
    amt = f"、報價 NT$ {c['排除金額']:,}" if c["排除金額"] else ""
    if including():
        return f"⚠ 含測試／示範資料 {n} 件{amt}（展示用，非正式業績）" + sus
    return f"已排除測試／示範案件 {n} 件{amt}" + sus


def mark(conn, tenant_id: int, case_id: int, flag: bool, actor: str, role: str, reason: str = "") -> None:
    """標記或取消測試案件：負責業務、業務主管、總經理可以操作；取消標記要寫原因（會回到正式業績）。"""
    c = get_case(conn, tenant_id, case_id)
    if role not in ("業務主管", "總經理") and actor != c["owner"]:
        raise CaseError("只有負責業務或主管可以標記測試案件")
    if not flag and not (reason or "").strip():
        raise CaseError("取消測試標記會讓案件計入正式業績，請寫明原因")
    conn.execute("UPDATE cases SET is_test=? WHERE id=?", (1 if flag else 0, case_id))
    log_event(conn, tenant_id, case_id, "標記測試案件" if flag else "取消測試標記", actor, reason=(reason or "").strip())
    conn.commit()


# ---------- 分類、批次預覽與復原（S5-01、M5-01、G5-01、A3-01） ----------
def listing(conn, tenant_id=None) -> list[dict]:
    sql = ("SELECT c.*, t.name AS tenant_name FROM cases c JOIN tenants t ON t.id=c.tenant_id"
           + (" WHERE c.tenant_id=?" if tenant_id else "") + " ORDER BY c.tenant_id, c.case_no")
    rows = conn.execute(sql, (tenant_id,) if tenant_id else ()).fetchall()
    from .dashboards import case_amount
    out = []
    for r in rows:
        out.append({"id": r["id"], "tenant_id": r["tenant_id"], "公司": r["tenant_name"], "案號": r["case_no"],
                    "客戶": r["company_name"], "目前分類": class_of(r),
                    "狀態": "疑似測試・待確認" if is_suspect(r) else ("已分類" if r["data_class"] else "依名稱或標記判定"),
                    "報價金額": case_amount(conn, r["id"]) or 0, "階段": r["stage"]})
    return out


def preview(conn, case_ids: list[int], cls: str) -> dict:
    """批次分類前的影響：幾件會從正式統計移出或移入、涉及多少報價金額。"""
    if cls not in CLASSES:
        raise CaseError("分類只能是：" + "、".join(CLASSES))
    rows = [r for r in listing(conn) if r["id"] in set(case_ids)]
    out_ = [r for r in rows if r["目前分類"] == "正式" and cls != "正式"]
    in_ = [r for r in rows if r["目前分類"] != "正式" and cls == "正式"]
    return {"件數": len(rows), "移出正式統計": len(out_), "移入正式統計": len(in_),
            "影響報價金額": sum(r["報價金額"] for r in out_ + in_),
            "明細": [{**{k: r[k] for k in ("公司", "案號", "客戶", "目前分類")}, "改為": cls} for r in rows]}


def classify(conn, case_ids: list[int], cls: str, actor: str, reason: str, tenant_id=None) -> str:
    """批次分類；保存每件原本的分類，可用批次編號整批復原。tenant_id 有值時只能改該公司的案件。"""
    import uuid
    if cls not in CLASSES:
        raise CaseError("分類只能是：" + "、".join(CLASSES))
    if not (reason or "").strip():
        raise CaseError("請寫明分類原因（會留在稽核紀錄）")
    batch = uuid.uuid4().hex[:8]
    for cid in case_ids:
        r = conn.execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone()
        if r is None or (tenant_id and r["tenant_id"] != tenant_id):
            raise CaseError("包含不屬於本公司的案件")
        conn.execute("UPDATE cases SET data_class=?, is_test=? WHERE id=?", (cls, 0 if cls == "正式" else 1, cid))
        log_event(conn, r["tenant_id"], cid, "資料分類", actor, batch=batch, before=class_of(r),
                  before_flag=r["is_test"], before_class=r["data_class"], after=cls, reason=reason.strip())
    conn.commit()
    return batch


def undo(conn, batch: str, actor: str) -> int:
    import json
    rows = conn.execute("SELECT * FROM events WHERE kind='資料分類' AND detail LIKE ?", (f'%"batch": "{batch}"%',)).fetchall()
    if not rows:
        raise CaseError("找不到這批分類")
    for e in rows:
        d = json.loads(e["detail"])
        conn.execute("UPDATE cases SET data_class=?, is_test=? WHERE id=?",
                     (d.get("before_class"), d.get("before_flag") or 0, e["case_id"]))
        log_event(conn, e["tenant_id"], e["case_id"], "復原資料分類", actor, batch=batch)
    conn.commit()
    return len(rows)


def batches(conn, tenant_id=None) -> list[dict]:
    import json
    sql = "SELECT * FROM events WHERE kind='資料分類'" + (" AND tenant_id=?" if tenant_id else "") + " ORDER BY id DESC"
    out: dict = {}
    for e in conn.execute(sql, (tenant_id,) if tenant_id else ()):
        d = json.loads(e["detail"])
        b = out.setdefault(d["batch"], {"批次": d["batch"], "時間": e["at"][:16], "操作者": e["actor"], "改為": d["after"],
                                       "件數": 0, "原因": d.get("reason", "")})
        b["件數"] += 1
    undone = {json.loads(e["detail"])["batch"] for e in conn.execute("SELECT detail FROM events WHERE kind='復原資料分類'")}
    return [{**b, "狀態": "已復原" if b["批次"] in undone else "有效"} for b in out.values()]
