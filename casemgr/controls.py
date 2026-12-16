"""主管審查補強（2026-12-16）。

1. 防拆單：同客戶在期間內的報價（含其他案件）累計達總經理門檻，就算單張未達也送總經理。
2. 核准版指紋：最後一關核准時記下內容指紋；寄送與匯出前重算，不一致就擋下。
   資料庫觸發器另外擋住「已核准／已寄出報價改內容」與「修改、刪除簽核與事件紀錄」，平台與企業管理者都一樣。
3. 成本表效期：成本表超過效期未重新確認，新報價送總經理並提示。
4. 收款：信用額度與嚴重逾期未收觸發總經理核准；逾期款項產生催收清單與催收信草稿（不自動寄出）。
5. 變更單：客戶中途追加需求另開變更單，連回原報價，核准後自動加一筆追加應收。
6. AI 關鍵條款：維護、保固、付款、驗收等條款不能批次確認；AI 原句含否定詞卻判為「是」時丟回人工判讀。
7. 會計匯出：應收與發票資料匯出成會計系統可匯入的 CSV。
8. 案件存取：業務只能開啟自己負責或協辦的案件（伺服器端檢查，不只是選單隱藏）。
"""
from __future__ import annotations

import contextlib
import csv
import hashlib
import io
import json
import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from . import app_settings as AS
from .cases import CaseError, get_case, log_event

KEY = "review_controls"
DEFAULTS = {
    "split_window_days": 30,        # 防拆單：同客戶累計期間（天）
    "cost_valid_days": 180,         # 成本表效期（天）
    "cost_reviewed_on": None,       # 成本表最後確認日
    "cost_reviewed_by": None,
    "overdue_gm_days": 60,          # 同客戶有逾期超過此天數的未收款，新報價送總經理
    "credit_limits": {},            # {客戶名稱: 信用額度（含稅，元）}
}
ACTIVE = ("待送核", "待加簽", "已核准", "已寄出")
MANAGER_ROLES = ("業務主管", "總經理")


# ---------- 設定 ----------
def policy(conn, tenant_id: int) -> dict:
    p = dict(DEFAULTS, credit_limits={})
    raw = AS.get(conn, KEY, tenant_id)
    if raw:
        try:
            p.update({k: v for k, v in json.loads(raw).items() if k in DEFAULTS})
        except ValueError:
            pass
    return p


def set_policy(conn, tenant_id: int, values: dict, actor: str) -> dict:
    p = policy(conn, tenant_id)
    for k in ("split_window_days", "cost_valid_days", "overdue_gm_days"):
        if k in values:
            v = int(values[k])
            if v < 1 or v > 3650:
                raise CaseError("天數需介於 1 到 3650")
            p[k] = v
    if "credit_limits" in values:
        clean = {}
        for name, amt in (values["credit_limits"] or {}).items():
            name = str(name or "").strip()
            if not name or amt in (None, ""):
                continue
            if int(amt) < 0:
                raise CaseError("信用額度不能是負數")
            clean[name] = int(amt)
        p["credit_limits"] = clean
    AS.put(conn, KEY, json.dumps(p, ensure_ascii=False), actor, tenant_id)
    return p


def mark_cost_reviewed(conn, tenant_id: int, actor: str, on: date) -> None:
    p = policy(conn, tenant_id)
    p.update(cost_reviewed_on=on.isoformat(), cost_reviewed_by=actor)
    AS.put(conn, KEY, json.dumps(p, ensure_ascii=False), actor, tenant_id)
    log_event(conn, tenant_id, None, "成本表重新確認", actor, on=on.isoformat())
    conn.commit()


def _norm_name(s: str) -> str:
    return re.sub(r"[\s（）()股份有限公司]", "", s or "")


# ---------- 1. 防拆單 ----------
def split_prior(conn, tenant_id: int, company: str, case_id: int, quote_date: date, window: int) -> list[dict]:
    """同客戶（名稱正規化後相同）在期間內、其他案件仍有效的報價。同案舊版會被新版作廢，不重複計算。"""
    since = (quote_date - timedelta(days=window)).isoformat()
    key = _norm_name(company)
    rows = conn.execute(
        "SELECT q.id, q.quote_no, q.total_incl_tax, q.status, q.quote_date, c.case_no, c.company_name"
        " FROM quotes q JOIN cases c ON c.id=q.case_id"
        f" WHERE c.tenant_id=? AND c.id!=? AND q.status IN ({','.join('?' * len(ACTIVE))}) AND q.quote_date>=?"
        " AND COALESCE(c.is_test,0)=0 AND COALESCE(c.data_class,'正式')='正式'",
        (tenant_id, case_id, *ACTIVE, since)).fetchall()
    out, seen = [], set()
    for r in rows:
        if _norm_name(r["company_name"]) != key:
            continue
        newer = conn.execute("SELECT 1 FROM quotes WHERE case_id=(SELECT case_id FROM quotes WHERE id=?) AND version>"
                             "(SELECT version FROM quotes WHERE id=?) AND status!='作廢'", (r["id"], r["id"])).fetchone()
        if newer or r["case_no"] in seen:       # 同一案只算最新有效版本
            continue
        seen.add(r["case_no"])
        out.append(dict(r))
    return out


# ---------- 3、4. 成本效期與收款 ----------
def outstanding(conn, tenant_id: int, company: str, as_of: date) -> dict:
    key = _norm_name(company)
    left = overdue_days = 0
    for r in conn.execute("SELECT b.amount, b.received_amount, b.due_on, c.company_name FROM billing b"
                          " JOIN cases c ON c.id=b.case_id WHERE b.tenant_id=?", (tenant_id,)):
        if _norm_name(r["company_name"]) != key:
            continue
        rest = r["amount"] - (r["received_amount"] or 0)
        if rest <= 0:
            continue
        left += rest
        overdue_days = max(overdue_days, (as_of - date.fromisoformat(r["due_on"])).days)
    return {"未收": left, "最長逾期天數": max(0, overdue_days)}


def extra_reasons(conn, cfg, tenant_id: int, case, total_incl_tax: int, quote_date: date) -> list[dict]:
    """建立報價版本時補上的升級規則（與 approval_policy 的格式相同）。"""
    from . import approval_policy as AP
    p = policy(conn, tenant_id)
    gm_at = int(AP.policy(conn, cfg, tenant_id)["gm_total_incl_tax"])
    out = []
    total = int(total_incl_tax)
    prior = split_prior(conn, tenant_id, case["company_name"], case["id"], quote_date, int(p["split_window_days"]))
    acc = total + sum(int(r["total_incl_tax"]) for r in prior)
    if prior and total < gm_at <= acc:
        out.append({"規則": "疑似拆單", "層級": "總經理",
                    "說明": f"同客戶 {p['split_window_days']} 天內另有 " + "、".join(r["quote_no"] or r["case_no"] for r in prior)
                    + f"，累計含稅 {acc:,} 元，達 {gm_at:,} 元門檻"})
    rv = p.get("cost_reviewed_on")
    if not rv:
        out.append({"規則": "成本表未確認", "層級": "提示", "說明": "成本表尚未登記確認日，請業務主管確認單價仍有效"})
    elif (quote_date - date.fromisoformat(rv)).days > int(p["cost_valid_days"]):
        out.append({"規則": "成本表逾期", "層級": "總經理",
                    "說明": f"成本表最後確認 {rv}，已超過 {p['cost_valid_days']} 天效期；人力或供應商成本可能已調整"})
    o = outstanding(conn, tenant_id, case["company_name"], quote_date)
    if o["最長逾期天數"] >= int(p["overdue_gm_days"]):
        out.append({"規則": "逾期未收", "層級": "總經理",
                    "說明": f"此客戶有款項逾期 {o['最長逾期天數']} 天，未收 {o['未收']:,} 元"})
    lim = next((v for k, v in p["credit_limits"].items() if _norm_name(k) == _norm_name(case["company_name"])), None)
    if lim is not None and o["未收"] + total > int(lim):
        out.append({"規則": "超過信用額度", "層級": "總經理",
                    "說明": f"未收 {o['未收']:,} ＋ 本報價 {total:,} 元，超過信用額度 {int(lim):,} 元"})
    return out


# ---------- 2. 核准版指紋 ----------
FINGERPRINT_FIELDS = ("case_id", "version", "quote_no", "quote_date", "cost", "mgmt_fee", "price_ex_tax",
                      "total_incl_tax", "items", "included", "excluded", "special_terms", "payment_terms")


def fingerprint(q) -> str:
    keys = q.keys() if hasattr(q, "keys") else q
    payload = {k: (q[k] if k in keys else None) for k in FINGERPRINT_FIELDS}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def stamp_approved(conn, quote_id: int) -> str:
    q = conn.execute("SELECT * FROM quotes WHERE id=?", (quote_id,)).fetchone()
    fp = fingerprint(q)
    conn.execute("UPDATE quotes SET approved_hash=? WHERE id=? AND approved_hash IS NULL", (fp, quote_id))
    return fp


def tamper_problem(q) -> Optional[str]:
    """已核准或已寄出的報價內容若和核准時不同，回傳問題說明。舊資料沒有指紋時不判斷。"""
    keys = q.keys()
    if "approved_hash" not in keys or not q["approved_hash"] or q["status"] not in ("已核准", "已寄出"):
        return None
    if fingerprint(q) != q["approved_hash"]:
        return "報價內容與核准時不一致（核准後被改動），不可寄送或匯出，請建立新版本重新送核"
    return None


def short_ref(q) -> str:
    """印在客戶文件上的核准版識別碼：版本＋指紋前 8 碼。"""
    keys = q.keys()
    h = q["approved_hash"] if "approved_hash" in keys and q["approved_hash"] else ""
    return f"v{q['version']}-{h[:8].upper()}" if h else f"v{q['version']}"


@contextlib.contextmanager
def maintenance(conn, tenant_id: Optional[int], actor: str, reason: str):
    """暫時解除刪除保護（只給移除示範資料這類維護動作用），並留下紀錄。"""
    conn.execute("INSERT INTO maint_unlock (reason, by) VALUES (?,?)", (reason, actor))
    try:
        yield
    finally:
        conn.execute("DELETE FROM maint_unlock")


# ---------- 5. 變更單 ----------
CO_STATUSES = ("待主管核准", "待總經理核准", "已核准", "退回")


def base_quote(conn, tenant_id: int, case_id: int):
    get_case(conn, tenant_id, case_id)
    return conn.execute("SELECT * FROM quotes WHERE case_id=? AND status='已寄出' ORDER BY version DESC LIMIT 1",
                        (case_id,)).fetchone()


def change_orders(conn, tenant_id: int, case_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM change_orders WHERE tenant_id=? AND case_id=? ORDER BY id DESC",
                                          (tenant_id, case_id))]


def create_change_order(conn, cfg, tenant_id: int, case_id: int, actor: str, title: str, reason: str,
                        hours: float, amount_ex_tax: int, customer_ref: str) -> int:
    from . import approval_policy as AP
    case = get_case(conn, tenant_id, case_id)
    if actor not in (case["owner"],) and not _is_mgr(conn, tenant_id, actor):
        raise CaseError("只有負責業務或主管可以開變更單")
    base = base_quote(conn, tenant_id, case_id)
    if base is None:
        raise CaseError("此案還沒有寄出的報價；追加需求請直接建立新版報價")
    if not title.strip() or not reason.strip():
        raise CaseError("請填寫追加項目與原因")
    if not customer_ref.strip():
        raise CaseError("請註明客戶提出追加的依據（來信日期、會議紀錄等）")
    if amount_ex_tax < 0 or hours < 0:
        raise CaseError("金額與工時不能是負數")
    rate = Decimal(cfg.common.tax_rate)
    total = int((Decimal(amount_ex_tax) * (1 + rate)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    approved = conn.execute("SELECT COALESCE(SUM(total_incl_tax),0) FROM change_orders WHERE case_id=? AND status='已核准'",
                            (case_id,)).fetchone()[0]
    gm_at = int(AP.policy(conn, cfg, tenant_id)["gm_total_incl_tax"])
    need_gm = int(base["total_incl_tax"]) + approved + total >= gm_at or total * 5 >= int(base["total_incl_tax"])
    cur = conn.execute(
        "INSERT INTO change_orders (tenant_id, case_id, base_quote_id, title, reason, hours, amount_ex_tax,"
        " total_incl_tax, customer_ref, need_gm, status, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (tenant_id, case_id, base["id"], title.strip()[:200], reason.strip()[:500], float(hours), int(amount_ex_tax),
         total, customer_ref.strip()[:300], int(need_gm), "待主管核准", actor))
    log_event(conn, tenant_id, case_id, "建立變更單", actor, change_order=cur.lastrowid, base=base["quote_no"],
              amount_ex_tax=int(amount_ex_tax), hours=float(hours), need_gm=bool(need_gm))
    conn.commit()
    return cur.lastrowid


def _is_mgr(conn, tenant_id, name) -> bool:
    return conn.execute("SELECT 1 FROM staff WHERE tenant_id=? AND name=? AND active=1 AND role IN (?,?)",
                        (tenant_id, name, *MANAGER_ROLES)).fetchone() is not None


def decide_change_order(conn, tenant_id: int, co_id: int, approver: str, approve: bool, note: str,
                        today: date) -> str:
    co = conn.execute("SELECT * FROM change_orders WHERE id=? AND tenant_id=?", (co_id, tenant_id)).fetchone()
    if co is None:
        raise CaseError("找不到變更單")
    need = {"待主管核准": "業務主管", "待總經理核准": "總經理"}.get(co["status"])
    if need is None:
        raise CaseError(f"變更單狀態為「{co['status']}」，不可簽核")
    if approver == co["created_by"]:
        raise CaseError("不可核准自己建立的變更單")
    ok = conn.execute("SELECT 1 FROM staff WHERE tenant_id=? AND name=? AND role=? AND active=1",
                      (tenant_id, approver, need)).fetchone()
    if not ok:
        raise CaseError(f"{approver} 不是本公司在職的「{need}」")
    if not approve and not note.strip():
        raise CaseError("退回需填寫原因")
    if not approve:
        status = "退回"
    elif need == "業務主管" and co["need_gm"]:
        status = "待總經理核准"
    else:
        status = "已核准"
    cur = conn.execute("UPDATE change_orders SET status=?, decided_by=?, decided_at=datetime('now'), note=? "
                       "WHERE id=? AND status=?", (status, approver, note.strip()[:300] or None, co_id, co["status"]))
    if cur.rowcount != 1:
        conn.rollback()
        raise CaseError("變更單狀態已被變更，請重新整理")
    if status == "已核准":
        conn.execute("INSERT INTO billing (tenant_id, case_id, kind, amount, due_on, note, created_by)"
                     " VALUES (?,?,?,?,?,?,?)", (tenant_id, co["case_id"], "追加", int(co["total_incl_tax"]),
                                                (today + timedelta(days=30)).isoformat(),
                                                f"變更單 #{co_id} {co['title']}", approver))
    log_event(conn, tenant_id, co["case_id"], "變更單" + ("核准" if approve else "退回"), approver,
              change_order=co_id, status=status, note=note)
    conn.commit()
    return status


# ---------- 4. 催收 ----------
def dunning(conn, tenant_id: int, as_of: date, min_days: int = 1) -> list[dict]:
    out = []
    for r in conn.execute("SELECT b.*, c.company_name, c.case_no, c.owner, c.contact_email FROM billing b"
                          " JOIN cases c ON c.id=b.case_id WHERE b.tenant_id=?", (tenant_id,)):
        left = r["amount"] - (r["received_amount"] or 0)
        days = (as_of - date.fromisoformat(r["due_on"])).days
        if left <= 0 or days < min_days:
            continue
        level = "第一次提醒" if days <= 30 else "正式催收" if days <= 60 else "主管介入"
        out.append({"id": r["id"], "客戶": r["company_name"], "案號": r["case_no"], "負責業務": r["owner"] or "",
                    "款項": r["kind"], "發票號碼": r["invoice_no"] or "", "到期日": r["due_on"], "未收": left,
                    "逾期天數": days, "階段": level, "信箱": r["contact_email"] or ""})
    return sorted(out, key=lambda x: -x["逾期天數"])


def dunning_letter(row: dict, vendor: str) -> str:
    tone = {"第一次提醒": "可能是作業上的疏漏，敬請協助確認付款進度。",
            "正式催收": "此款項已逾期一段時間，請於收到本信後七日內安排付款，或回覆預計付款日。",
            "主管介入": "此款項已嚴重逾期，若十日內仍未收到款項或回覆，將暫停後續服務並依合約處理。"}[row["階段"]]
    return (f"主旨：【{vendor}】款項付款提醒｜{row['案號']}\n\n{row['客戶']} 您好：\n\n"
            f"本公司 {row['款項']}款" + (f"（發票 {row['發票號碼']}）" if row["發票號碼"] else "")
            + f"，應於 {row['到期日']} 付款，目前尚有 NT$ {row['未收']:,} 元未收（已逾期 {row['逾期天數']} 天）。"
            f"{tone}\n\n若已付款，請回覆匯款日期與末五碼以便對帳，並請忽略本信。\n\n{vendor} {row['負責業務']} 敬上")


# ---------- 6. AI 關鍵條款 ----------
KEY_TERMS = re.compile(r"維護|維修|保固|保養|付款|付費|違約|罰|驗收|退款|保證|授權|保密|續約|SLA")
NEGATION = re.compile(r"不含|不包含|不包括|不需|不用|無需|免|不提供|除外|排除|未含|沒有|不要|另計|另外報價|自理")


def is_key_term(label: str) -> bool:
    return bool(KEY_TERMS.search(label or ""))


def negation_conflict(f, value, quote: str) -> bool:
    """關鍵條款的是否欄位：原句出現否定詞卻判成「是」，視為可能讀反。"""
    return f.type == "bool" and value is True and is_key_term(f.label) and bool(NEGATION.search(quote or ""))


# ---------- 7. 會計匯出 ----------
ACCOUNTING_HEADER = ("客戶名稱", "案號", "款項類別", "發票號碼", "開立日期", "未稅金額", "稅額", "含稅金額",
                     "應收日期", "已收金額", "未收金額", "驗收日期", "備註")


def accounting_rows(conn, cfg, tenant_id: int, start: date, end: date) -> list[dict]:
    rate = Decimal(cfg.common.tax_rate)
    out = []
    for r in conn.execute("SELECT b.*, c.company_name, c.case_no FROM billing b JOIN cases c ON c.id=b.case_id"
                          " WHERE b.tenant_id=? AND b.due_on BETWEEN ? AND ? ORDER BY b.due_on, b.id",
                          (tenant_id, start.isoformat(), end.isoformat())):
        amt = int(r["amount"])
        ex = int((Decimal(amt) / (1 + rate)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        rec = int(r["received_amount"] or 0)
        out.append(dict(zip(ACCOUNTING_HEADER, (r["company_name"], r["case_no"], r["kind"], r["invoice_no"] or "",
                                                r["invoiced_on"] or "", ex, amt - ex, amt, r["due_on"], rec, amt - rec,
                                                r["accepted_on"] or "", r["note"] or ""))))
    return out


def accounting_csv(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=ACCOUNTING_HEADER)
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode("utf-8-sig")       # Excel 與多數會計軟體可直接開啟中文


# ---------- 8. 案件存取 ----------
def assert_case_access(conn, tenant_id: int, case, me: dict) -> None:
    """業務只能看自己負責或協辦的案件；主管與總經理看全公司。每次開案件頁都在伺服器端檢查。"""
    if me.get("role") in MANAGER_ROLES:
        return
    assist = json.loads(case["assist"] or "[]") if "assist" in case.keys() else []
    if case["owner"] != me.get("name") and me.get("name") not in assist:
        log_event(conn, tenant_id, case["id"], "越權存取被拒", me.get("name") or "?", role=me.get("role"))
        conn.commit()
        raise CaseError("你不是這個案件的負責業務或協辦，無權查看")
