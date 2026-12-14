"""素材批次匯入：EML 來信與文字檔（逐字稿、業務筆記）。

- 電子報、自動回覆（含休假回覆）隔離，不建案。
- 轉寄信取出原寄件人、原發送時間與原文計算指紋，同一封信被反覆轉寄只計一次。
- 依寄件人信箱或內文提到的公司名對到既有案件（規則見 autoassign.py，只有高信心才自動歸入）；其餘放在「待歸案」，附建議由業務確認。
- 文字檔的來源類型與日期從檔名與內容讀（筆記_<業務>_MMDD.txt、錄音_MMDD_HHMM.txt、「錄音日期：」），
  相對日期要以發言日推算，不能用匯入當天（逐字稿 [02:08]）。
- 可直接上傳題目的素材 zip；只匯入資料夾名稱與目前試用公司相同的檔案。
"""
from __future__ import annotations

import re
import json
from datetime import date, datetime
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from typing import Optional

from .autoassign import Suggestion, _clip, suggest_assignment
from .cases import CaseError, find_or_create_case, get_case, log_event, normalize_email, register_source
from .config import Config

_AUTO_SUBJECT = re.compile(r"自動回覆|自动回复|休假|不在辦公室|out of (the )?office|automatic reply|auto(-| )?reply", re.I)
# 量詞都設上限，避免數十萬個連續連字號或空白造成二次方時間
_FWD_MARK = re.compile(r"-{2,20}\s{0,20}(Forwarded message|原始郵件|轉寄郵件|轉寄的郵件|Original Message)\s{0,20}-{2,20}", re.I)
MAX_FILE_BYTES = 2 * 1024 * 1024          # 單一檔案上限
MAX_ZIP_FILES = 500                       # zip 內最多處理的檔案數
MAX_ZIP_TOTAL_BYTES = 50 * 1024 * 1024    # zip 解壓後總量上限
_HDR = re.compile(r"^\s*(From|寄件者|寄件人|Date|Sent|日期|傳送時間|Subject|主旨|To|收件者)\s*[:：]\s*(.*)$", re.I)


def _norm_date(raw: str) -> str:
    raw = (raw or "").strip()
    try:
        return parsedate_to_datetime(raw).strftime("%Y-%m-%dT%H:%M")
    except (TypeError, ValueError, IndexError):
        pass
    m = re.search(r"(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})日?.*?(\d{1,2}):(\d{2})", raw)
    if m:
        y, mo, d, h, mi = map(int, m.groups())
        if re.search(r"下午|PM", raw, re.I) and h < 12:
            h += 12
        return f"{y:04d}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}"
    return raw


def _addr(raw: str) -> str:
    pairs = getaddresses([raw or ""])
    return normalize_email(pairs[0][1]) if pairs and pairs[0][1] else normalize_email(raw) or ""


def _split_forward(body: str) -> Optional[dict]:
    """找出最內層的轉寄原信：回傳原寄件人、原發送時間與原文。"""
    parts = _FWD_MARK.split(body)
    if len(parts) < 3:
        return None
    inner = parts[-1]
    lines = inner.strip("\n").splitlines()
    hdr, i = {}, 0
    while i < len(lines) and (lines[i].strip() == "" or _HDR.match(lines[i])):
        m = _HDR.match(lines[i])
        if m:
            key = m.group(1).lower()
            key = {"寄件者": "from", "寄件人": "from", "日期": "date", "sent": "date", "傳送時間": "date"}.get(key, key)
            hdr[key] = m.group(2)
        i += 1
    if "from" not in hdr:
        return None
    return {"sender": _addr(hdr["from"]), "sent_at": _norm_date(hdr.get("date", "")),
            "body": "\n".join(lines[i:]).strip()}


def parse_eml(content: bytes) -> dict:
    msg = BytesParser(policy=policy.default).parsebytes(content)
    body_part = msg.get_body(preferencelist=("plain", "html"))
    body = body_part.get_content() if body_part else ""
    if body_part is not None and body_part.get_content_type() == "text/html":
        body = re.sub(r"<[^>]+>", " ", body)
    subject = str(msg.get("Subject", ""))
    noise = None
    if msg.get("List-Unsubscribe") or str(msg.get("Precedence", "")).lower() in ("bulk", "list"):
        noise = "電子報"
    elif str(msg.get("Auto-Submitted", "no")).lower() != "no" or msg.get("X-Autoreply") or _AUTO_SUBJECT.search(subject):
        noise = "自動回覆"
    try:
        sent = parsedate_to_datetime(str(msg.get("Date")))
    except (TypeError, ValueError):
        sent = None
    out = {"sender": _addr(str(msg.get("From", ""))), "subject": subject,
           "sent_at": sent.strftime("%Y-%m-%dT%H:%M") if sent else "",
           "received_on": sent.date() if sent else None, "body": body.strip(), "noise": noise,
           "message_id": str(msg.get("Message-ID", "")).strip(), "forwarded": None}
    fwd = _split_forward(out["body"])
    if fwd:
        out["forwarded"] = fwd
    return out


_REC_DATE = re.compile(r"錄音日期\s*[:：]\s*(\d{4})-(\d{1,2})-(\d{1,2})")


def text_meta(filename: str, text: str, base: date) -> tuple[Optional[str], Optional[date]]:
    """從文字檔檔名與內容判斷來源類型與日期。年份取不晚於基準日的那一年。"""
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    kind = "錄音逐字稿" if name.startswith("錄音") else ("業務筆記" if name.startswith("筆記") else None)
    m = _REC_DATE.search(text or "")
    if m:
        return kind or "錄音逐字稿", date(*map(int, m.groups()))
    mm = re.search(r"_(\d{2})(\d{2})(?:_\d{4})?\.(txt|md)$", name)
    if not mm:
        return kind, None
    mo, d = int(mm.group(1)), int(mm.group(2))
    try:
        dt = date(base.year, mo, d)
    except ValueError:
        return kind, None
    return kind, dt if dt <= base else date(base.year - 1, mo, d)


AUTO_ACTOR = "系統自動"


def _auto_assign_note(sug: Suggestion) -> str:
    """寄件人信箱對上窗口信箱是既有行為，維持原本的結果文字；其他線索才在結果中說明原因。"""
    by_sender_email = bool(sug.reasons) and sug.reasons[0].startswith("寄件人信箱")
    return "已歸入既有案件" if by_sender_email else f"已自動歸入既有案件（{sug.reason_text()}）"


def _log_auto_assign(conn, tenant_id: int, sug: Suggestion, source_id: int, ref: str, importer: str) -> None:
    """自動歸案要留痕：異動紀錄的操作者是「系統自動」，並記下匯入者與判斷原因。"""
    log_event(conn, tenant_id, sug.case_id, "來源歸案", AUTO_ACTOR, source_id=source_id, ref=ref,
              auto=True, confidence=sug.confidence, rule=sug.rule, reasons=sug.reasons, imported_by=importer)
    conn.commit()


def suggest_for_source(conn, tenant_id: int, row, cfg: Optional[Config] = None) -> Suggestion:
    """對一筆已入庫的來源（待歸案畫面用）即時計算歸案建議。
    舊資料沒有 sender 欄位值時，客戶來信會再從本文的轉寄標頭找原寄件人。"""
    keys = row.keys() if hasattr(row, "keys") else []
    sender = (row["sender"] if "sender" in keys else None) or ""
    body = row["body"] or ""
    body = _clip(body)   # 與 suggest_assignment 同上限：畫面每次重繪都會呼叫，不能處理超長全文
    fwd = _split_forward(body) if row["kind"] == "客戶來信" else None
    if not sender and fwd:
        sender = fwd["sender"]
    # 客戶來信是外部來信；內文有轉寄標頭時，寄件人無法驗證（只信外層真實 From，而外層 From 沒有存）
    return suggest_assignment(conn, tenant_id, body=body, sender=sender, cfg=cfg,
                              external_mail=row["kind"] == "客戶來信", sender_verified=fwd is None)


def ingest_file(conn, cfg: Config, tenant_id: int, filename: str, content: bytes, actor: str,
                text_kind: Optional[str] = None, text_date: Optional[date] = None,
                base_date: Optional[date] = None) -> dict:
    """匯入一個檔案，回傳 {"檔案", "結果", "案件", "來源ID"}。"""
    res = {"檔案": filename, "結果": "", "案件": "", "來源ID": None}
    if len(content) > MAX_FILE_BYTES:
        res["結果"] = f"檔案過大（上限 {MAX_FILE_BYTES // 1024 // 1024} MB），未匯入"
        return res
    from . import quota
    if quota.remaining(conn, tenant_id) <= 0:
        res["結果"] = f"本月匯入額度（{quota.limit(conn, tenant_id)} 份）已用完，未匯入；請聯絡系統管理者"
        return res
    if filename.lower().endswith(".eml"):
        m = parse_eml(content)
        if m["noise"]:
            res["結果"] = f"已隔離（{m['noise']}），不建案"
            log_event(conn, tenant_id, None, "隔離雜信", actor, file=filename, reason=m["noise"], subject=m["subject"])
            conn.commit()
            return res
        orig = m["forwarded"] or {"sender": m["sender"], "sent_at": m["sent_at"], "body": m["body"]}
        # 轉寄信：原寄件人是主要線索，轉寄人信箱只是弱線索（最多 medium，不自動歸入）
        # 外部來信：只信外層真實 From。轉寄信的原寄件人來自內文標頭、可偽造，所以不當高信心依據
        sug = suggest_assignment(conn, tenant_id, body=m["body"], sender=orig["sender"],
                                 forwarder=m["sender"] if m["forwarded"] else "", cfg=cfg,
                                 external_mail=True, sender_verified=not m["forwarded"])
        case = get_case(conn, tenant_id, sug.case_id) if sug.auto_assignable else None
        sid, dup = register_source(conn, tenant_id, case["id"] if case else None, "客戶來信",
                                   m["received_on"] or text_date or base_date or date.today(), m["body"], ref=filename,
                                   sender=orig["sender"], sent_at=orig["sent_at"], body_for_fingerprint=orig["body"],
                                   suspicious_patterns=cfg.common.suspicious_patterns, imported_by=actor)
        res["來源ID"] = sid
        if dup:
            res["結果"] = "重複轉寄，已保存紀錄但只計一次"
        else:
            res["結果"] = _auto_assign_note(sug) if case else f"待歸案（寄件人 {orig['sender'] or '不明'}）"
            if not case and sug.confidence != "low":
                res["結果"] += f"，建議信心「{sug.label}」：{sug.reason_text()}"
            if case:
                _log_auto_assign(conn, tenant_id, sug, sid, filename, actor)
        res["案件"] = case["case_no"] if case else ""
        return res
    if filename.lower().endswith((".txt", ".md")):
        text = content.decode("utf-8-sig", errors="replace")
        kind, said_on = text_meta(filename, text, base_date or date.today())
        kind = text_kind or kind or "業務筆記"
        said_on = text_date or said_on
        if said_on is None:
            res["結果"] = "無法從檔名或內容判斷日期，請在畫面指定日期後再匯入"
            return res
        # 業務筆記、逐字稿是內部人員上傳（external_mail=False）；內文若貼了外部來信標頭，suggest_assignment 會自動視為外部來信
        sug = suggest_assignment(conn, tenant_id, body=text, cfg=cfg, external_mail=False, sender_verified=False)
        case = get_case(conn, tenant_id, sug.case_id) if sug.auto_assignable else None
        sid, dup = register_source(conn, tenant_id, case["id"] if case else None, kind, said_on, text, ref=filename,
                                   imported_by=actor)
        if dup:
            note = "重複檔案，只計一次"
        elif case:
            note = _auto_assign_note(sug)
            _log_auto_assign(conn, tenant_id, sug, sid, filename, actor)
        else:
            note = "待歸案" + (f"，建議信心「{sug.label}」：{sug.reason_text()}" if sug.confidence != "low" else "")
        res.update({"來源ID": sid, "結果": f"{note}（{kind}，{said_on}）", "案件": case["case_no"] if case else ""})
        return res
    res["結果"] = "不支援的檔案格式（請用 .eml、.txt）"
    return res


def ingest_zip(conn, cfg: Config, tenant_id: int, content: bytes, actor: str,
               base_date: Optional[date] = None) -> list[dict]:
    """匯入題目素材 zip。資料夾以試用公司命名時，只匯入目前公司的檔案。"""
    import io
    import zipfile
    from .cases import get_tenant

    tenant = get_tenant(conn, tenant_id)
    others = {t["name"] for t in cfg.tenants} - {tenant["name"]}
    out = []
    total = 0
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        for info in z.infolist():
            name = info.filename
            if not info.flag_bits & 0x800:
                try:
                    name = name.encode("cp437").decode("utf-8")
                except (UnicodeEncodeError, UnicodeDecodeError):
                    pass
            parts = [p for p in name.split("/") if p]
            if info.is_dir() or not parts or parts[-1].startswith((".", "__")) or "__MACOSX" in parts:
                continue
            if any(p in others for p in parts[:-1]):
                continue
            if not parts[-1].lower().endswith((".eml", ".txt", ".md")):
                continue
            label = "/".join(parts)
            if len(out) >= MAX_ZIP_FILES:
                out.append({"檔案": label, "結果": f"zip 檔案數超過上限 {MAX_ZIP_FILES}，其餘未匯入", "案件": "", "來源ID": None})
                break
            if info.file_size > MAX_FILE_BYTES or total + info.file_size > MAX_ZIP_TOTAL_BYTES:
                out.append({"檔案": label, "結果": "檔案過大或 zip 解壓總量超過上限，未匯入", "案件": "", "來源ID": None})
                continue
            with z.open(info) as fh:
                data = fh.read(MAX_FILE_BYTES + 1)     # 不信任宣告的大小，實際讀取也設上限
            total += len(data)
            out.append(ingest_file(conn, cfg, tenant_id, label, data, actor, base_date=base_date))
    return out


def unassigned_sources(conn, tenant_id: int, imported_by: Optional[str] = None) -> list:
    """待歸案來源；imported_by 有值時只列這個人匯入的（業務檢視）。"""
    sql = "SELECT * FROM sources WHERE tenant_id=? AND case_id IS NULL AND duplicate_of IS NULL"
    args: list = [tenant_id]
    if imported_by is not None:
        sql += " AND imported_by=?"
        args.append(imported_by)
    return conn.execute(sql + " ORDER BY received_on", args).fetchall()


def assign_source(conn, tenant_id: int, source_id: int, actor: str, case_id: Optional[int] = None,
                  company: str = "", contact_email: str = "", as_sales: bool = False) -> int:
    """把待歸案來源指定到既有案件，或以公司＋登記信箱建立／歸入案件。回傳案件 ID。
    as_sales=True（業務）：只能處理自己匯入的來源、只能歸入自己負責的案件；新建的案件由自己負責。"""
    src = conn.execute("SELECT * FROM sources WHERE id=? AND tenant_id=?", (source_id, tenant_id)).fetchone()
    if src is None:
        raise CaseError("找不到來源")
    if as_sales and src["imported_by"] != actor:
        raise CaseError("只能歸案自己匯入的來源；其他來源請主管處理")
    if case_id is not None:
        case = get_case(conn, tenant_id, case_id)
        if as_sales and case["owner"] != actor:
            raise CaseError("只能歸入自己負責的案件")
    else:
        if not company.strip():
            raise CaseError("請選擇既有案件或填寫客戶公司")
        case_id = find_or_create_case(conn, tenant_id, company, contact_email or None,
                                      date.fromisoformat(src["received_on"]), actor).case_id
        if as_sales:
            conn.execute("UPDATE cases SET owner=? WHERE id=? AND owner IS NULL", (actor, case_id))
            if get_case(conn, tenant_id, case_id)["owner"] != actor:
                conn.rollback()
                raise CaseError("這家客戶已有其他業務負責的案件，請主管歸案")
    conn.execute("UPDATE sources SET case_id=? WHERE id=?", (case_id, source_id))
    conn.execute("UPDATE sources SET case_id=? WHERE duplicate_of=?", (case_id, source_id))
    log_event(conn, tenant_id, case_id, "來源歸案", actor, source_id=source_id, ref=src["ref"])
    conn.commit()
    return case_id


# ---------- 解除歸案 ----------

def case_sources(conn, tenant_id: int, case_id: int) -> list[dict]:
    """某案件底下的來源（不含重複轉寄列），並標示是否為「系統自動歸入」（以該來源最後一筆歸案紀錄判斷）。"""
    get_case(conn, tenant_id, case_id)
    last: dict = {}
    for ev in conn.execute("SELECT actor, detail FROM events WHERE tenant_id=? AND case_id=? AND kind='來源歸案'"
                           " ORDER BY id", (tenant_id, case_id)):
        try:
            last[json.loads(ev["detail"]).get("source_id")] = ev["actor"]
        except (ValueError, AttributeError):
            continue
    rows = conn.execute("SELECT * FROM sources WHERE tenant_id=? AND case_id=? AND duplicate_of IS NULL"
                        " ORDER BY received_on, id", (tenant_id, case_id)).fetchall()
    return [dict(r) | {"auto": last.get(r["id"]) == AUTO_ACTOR} for r in rows]


def unassign_source(conn, tenant_id: int, source_id: int, actor: str) -> int:
    """解除歸案：把來源（與其重複轉寄列）放回待歸案。回傳原案件 ID。

    - 只能處理本公司、且已歸案的來源；重複轉寄列會改處理它的原始來源。
    - 該來源已產生、尚未被確認值採用的候選值會一併作廢（刪除）並寫進異動紀錄；
      只要有任何一筆候選值已被「需求確認」採用，就整個擋住並說明，避免確認值默默失去來源。
    """
    src = conn.execute("SELECT * FROM sources WHERE id=? AND tenant_id=?", (source_id, tenant_id)).fetchone()
    if src is None:
        raise CaseError("找不到來源，或無權處理其他公司的來源")
    if src["duplicate_of"] is not None:
        return unassign_source(conn, tenant_id, src["duplicate_of"], actor)
    if src["case_id"] is None:
        raise CaseError("這份來源目前沒有歸案")
    case_id = src["case_id"]
    cands = conn.execute("SELECT id, field FROM candidates WHERE source_id=?", (source_id,)).fetchall()
    used = [c for c in cands if conn.execute("SELECT 1 FROM requirements WHERE candidate_id=?", (c["id"],)).fetchone()]
    if used:
        raise CaseError("這份來源的內容已被需求確認採用（欄位：" + "、".join(sorted({c["field"] for c in used}))
                        + "），不能直接解除歸案；請先到「需求確認與補件」重新確認這些欄位，或請主管處理。")
    conn.execute("DELETE FROM candidates WHERE source_id=?", (source_id,))
    conn.execute("UPDATE sources SET case_id=NULL WHERE id=? OR duplicate_of=?", (source_id, source_id))
    log_event(conn, tenant_id, case_id, "撤銷歸案", actor, source_id=source_id, ref=src["ref"], from_case_id=case_id,
              voided_candidates=[c["field"] for c in cands])
    conn.commit()
    return case_id


def unassigned_source_ids(conn, tenant_id: int) -> set:
    """曾被「解除歸案」的來源 ID（本公司）。畫面用來提醒：這份來源曾經歸錯，再歸案前要多確認一次。"""
    ids = set()
    for ev in conn.execute("SELECT detail FROM events WHERE tenant_id=? AND kind='撤銷歸案'", (tenant_id,)):
        try:
            ids.add(json.loads(ev["detail"]).get("source_id"))
        except (ValueError, AttributeError):
            continue
    return ids


def cases_signature(conn, tenant_id: int) -> str:
    """本公司案件與別名的指紋：案件或別名有變，歸案建議的快取就要失效。"""
    import hashlib
    h = hashlib.sha256()
    for r in conn.execute("SELECT id, company_norm, contact_email, stage, needs_review FROM cases WHERE tenant_id=?"
                          " ORDER BY id", (tenant_id,)):
        h.update(repr(tuple(r)).encode())
    for r in conn.execute("SELECT alias_norm, company_norm FROM company_aliases WHERE tenant_id=? ORDER BY alias_norm",
                          (tenant_id,)):
        h.update(repr(tuple(r)).encode())
    return h.hexdigest()
