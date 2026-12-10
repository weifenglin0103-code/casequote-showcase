"""客戶報價單（DOCX）。對外欄位採白名單：成本、管理費、毛利率、底價絕不寫入客戶文件。"""
from __future__ import annotations

import io
import json

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt

from .cases import get_case, get_tenant
from .config import Config
from .quotes import get_quote, quote_valid_until

# 客戶文件只能使用以下欄位（報價單範本的欄位；不含成本、管理費、毛利率與公司底價）
CUSTOMER_FIELDS = ("vendor", "quote_no", "quote_date", "valid_until", "valid_days", "company", "contact_name",
                   "contact_email", "owner_name", "owner_email", "services", "included", "excluded",
                   "price_ex_tax", "tax", "total_incl_tax")


def customer_quote_data(conn, cfg: Config, tenant_id: int, quote_id: int) -> dict:
    from .costing import confirmed_values
    q = get_quote(conn, tenant_id, quote_id)
    case = get_case(conn, tenant_id, q["case_id"])
    tenant = get_tenant(conn, tenant_id)
    vals = confirmed_values(conn, cfg, tenant_id, case["id"])
    owner = conn.execute("SELECT email FROM staff WHERE tenant_id=? AND name=? AND active=1",
                         (tenant_id, case["owner"] or "")).fetchone()
    data = {
        "vendor": tenant["name"],
        "quote_no": q["quote_no"] or f"v{q['version']}",
        "quote_date": q["quote_date"],
        "valid_until": quote_valid_until(cfg, tenant["industry"], q).isoformat(),
        "valid_days": cfg.industries[tenant["industry"]].quote_valid_days,
        "company": str(vals.get("client_company") or case["company_name"]),
        "contact_name": str(vals.get("contact_name") or ""),
        "contact_email": case["contact_email"] or "",
        "owner_name": case["owner"] or "",
        "owner_email": owner["email"] if owner and owner["email"] else "",
        "services": [{"label": i["label"], "desc": i.get("desc", "")} for i in json.loads(q["items"])
                     if i["label"] and i["amount"] > 0],
        "included": json.loads(q["included"] or "[]"),
        "excluded": json.loads(q["excluded"] or "[]"),
        "price_ex_tax": q["price_ex_tax"],
        "tax": q["total_incl_tax"] - q["price_ex_tax"],
        "total_incl_tax": q["total_incl_tax"],
    }
    assert set(data) <= set(CUSTOMER_FIELDS), "客戶文件出現白名單以外的欄位"
    return data


def _grid(doc, rows, header=None):
    t = doc.add_table(rows=0, cols=2)
    t.style = "Table Grid"
    if header:
        c = t.add_row().cells
        c[0].text, c[1].text = header
        for cell in c:
            for r in cell.paragraphs[0].runs:
                r.bold = True
    for k, v in rows:
        c = t.add_row().cells
        c[0].text, c[1].text = str(k), str(v)
    return t


def build_quote_docx(data: dict) -> bytes:
    """依試用客戶提供的報價單範本排版。"""
    doc = Document()
    style = doc.styles["Normal"]
    style.font.size = Pt(11)
    style.font.name = "Microsoft JhengHei"
    h = doc.add_heading("報　價　單", level=1)
    h.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p = doc.add_paragraph(data["vendor"])
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    who = lambda n, e: "／".join(x for x in (n, e) if x)  # noqa: E731
    _grid(doc, [("報價單號", data["quote_no"]), ("報價日", data["quote_date"]), ("有效期限", data["valid_until"]),
                ("客戶名稱", data["company"]), ("窗口", who(data["contact_name"], data["contact_email"])),
                ("負責業務", who(data["owner_name"], data["owner_email"]))], ("欄位", "內容"))

    doc.add_heading("項目明細", level=2)
    _grid(doc, [(s["label"], s["desc"]) for s in data["services"]], ("項目", "數量與說明"))
    doc.add_paragraph()
    t = _grid(doc, [("未稅合計", f"{data['price_ex_tax']:,}"), ("營業稅 5%", f"{data['tax']:,}"),
                    ("含稅總價", f"{data['total_incl_tax']:,}")], ("", "金額（元）"))
    for row in t.rows:
        row.cells[1].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT

    doc.add_heading("範圍包含", level=2)
    for s in data["included"]:
        doc.add_paragraph(s, style="List Bullet")
    doc.add_heading("範圍不包含", level=2)
    for s in data["excluded"]:
        doc.add_paragraph(s, style="List Bullet")
    doc.add_heading("備註", level=2)
    doc.add_paragraph(f"本報價單自報價日起 {data['valid_days']} 日內有效。")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
