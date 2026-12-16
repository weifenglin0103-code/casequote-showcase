"""客戶報價單（DOCX／PDF）。對外欄位採白名單：成本、管理費、毛利率、底價絕不寫入客戶文件。"""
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
                   "price_ex_tax", "tax", "total_incl_tax", "approval_ref")


def customer_quote_data(conn, cfg: Config, tenant_id: int, quote_id: int) -> dict:
    from .costing import confirmed_values
    from .controls import short_ref, tamper_problem
    q = get_quote(conn, tenant_id, quote_id)
    bad = tamper_problem(q)
    if bad:
        from .cases import CaseError
        raise CaseError(bad)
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
        "approval_ref": short_ref(q),          # 核准版識別碼：版本＋核准指紋前 8 碼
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
    _grid(doc, [("報價單號", data["quote_no"]), ("核准版", data.get("approval_ref", "")), ("報價日", data["quote_date"]), ("有效期限", data["valid_until"]),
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


# 會內嵌進 PDF 的 TrueType 中文字型（reportlab 不支援 CFF 外框的 OTF／TTC，例如 Noto CJK）。
# Streamlit Cloud 由 packages.txt 安裝 fonts-wqy-zenhei；其他環境可用 CASEMGR_PDF_FONT 指定字型檔。
PDF_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
    "C:/Windows/Fonts/msjh.ttc",
    "C:/Windows/Fonts/mingliu.ttc",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
)


def _pdf_font() -> str:
    """註冊並回傳字型名稱。找不到可內嵌的字型時退回內建 MSung-Light（不內嵌，部分檢視器會缺字）。"""
    import os

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont

    if "CaseQuoteCJK" in pdfmetrics.getRegisteredFontNames():
        return "CaseQuoteCJK"
    env = os.environ.get("CASEMGR_PDF_FONT", "")
    for path in ([env] if env else []) + list(PDF_FONT_CANDIDATES):
        if path and os.path.exists(path):
            try:
                pdfmetrics.registerFont(TTFont("CaseQuoteCJK", path, subfontIndex=0))
                return "CaseQuoteCJK"
            except Exception:  # noqa: BLE001  CFF 外框或損壞的字型檔，換下一個
                continue
    if "MSung-Light" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont("MSung-Light"))
    return "MSung-Light"


def build_quote_pdf(data: dict) -> bytes:
    """與 DOCX 同內容的 PDF。字型見 _pdf_font()。"""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    font = _pdf_font()
    body = ParagraphStyle("b", fontName=font, fontSize=10.5, leading=15)
    h1 = ParagraphStyle("h1", parent=body, fontSize=20, leading=26, alignment=TA_CENTER)
    sub = ParagraphStyle("s", parent=body, alignment=TA_CENTER, textColor=colors.HexColor("#555555"))
    h2 = ParagraphStyle("h2", parent=body, fontSize=13, leading=18, spaceBefore=10, spaceAfter=4)
    P = lambda t, st=body: Paragraph(escape(str(t)), st)  # noqa: E731
    who = lambda n, e: "／".join(x for x in (n, e) if x)  # noqa: E731

    def grid(rows, header, widths, right=False):
        t = Table([[P(h) for h in header]] + [[P(a), P(b)] for a, b in rows], colWidths=widths)
        style = [("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#999999")),
                 ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EEF1F6")),
                 ("VALIGN", (0, 0), (-1, -1), "TOP")]
        if right:
            style.append(("ALIGN", (1, 0), (1, -1), "RIGHT"))
        t.setStyle(TableStyle(style))
        return t

    w = A4[0] - 40 * mm
    story = [P("報　價　單", h1), P(data["vendor"], sub), Spacer(1, 6 * mm),
             grid([("報價單號", data["quote_no"]), ("核准版", data.get("approval_ref", "")), ("報價日", data["quote_date"]), ("有效期限", data["valid_until"]),
                   ("客戶名稱", data["company"]), ("窗口", who(data["contact_name"], data["contact_email"])),
                   ("負責業務", who(data["owner_name"], data["owner_email"]))], ("欄位", "內容"), [35 * mm, w - 35 * mm]),
             P("項目明細", h2),
             grid([(s["label"], s["desc"]) for s in data["services"]], ("項目", "數量與說明"), [60 * mm, w - 60 * mm]),
             Spacer(1, 4 * mm)]
    totals = grid([("未稅合計", f"{data['price_ex_tax']:,}"), ("營業稅 5%", f"{data['tax']:,}"),
                   ("含稅總價", f"{data['total_incl_tax']:,}")], ("", "金額（元）"), [40 * mm, 40 * mm], right=True)
    totals.hAlign = "RIGHT"
    story.append(totals)
    for title, items in (("範圍包含", data["included"]), ("範圍不包含", data["excluded"])):
        story.append(P(title, h2))
        story += [P(f"・{x}") for x in items] or [P("（無）")]
    story += [P("備註", h2), P(f"本報價單自報價日起 {data['valid_days']} 日內有效。")]

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm,
                      bottomMargin=18 * mm, title=f"報價單 {data['quote_no']}", author=data["vendor"]).build(story)
    return buf.getvalue()


def build_quote_xlsx(data: dict) -> bytes:
    """與 PDF／DOCX 同內容的 Excel 報價單（只用對外白名單欄位）。金額存成數字，方便客戶自行加總。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    wb = Workbook()
    ws = wb.active
    ws.title = "報價單"
    thin = Side(style="thin", color="999999")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    head = PatternFill("solid", fgColor="EEF1F6")
    bold = Font(bold=True)
    ws.column_dimensions["A"].width = 18
    ws.column_dimensions["B"].width = 60

    ws["A1"] = "報　價　單"
    ws["A1"].font = Font(bold=True, size=16)
    ws.merge_cells("A1:B1")
    ws["A1"].alignment = Alignment(horizontal="center")
    ws["A2"] = data["vendor"]
    ws.merge_cells("A2:B2")
    ws["A2"].alignment = Alignment(horizontal="center")

    def who(name, email):
        return "／".join(x for x in (name, email) if x)

    row = 4

    def table(rows, header):
        nonlocal row
        for col, h in enumerate(header, 1):
            c = ws.cell(row, col, h)
            c.font, c.fill, c.border = bold, head, box
        row += 1
        for a, b in rows:
            ws.cell(row, 1, a).border = box
            c = ws.cell(row, 2, b)
            c.border = box
            c.alignment = Alignment(wrap_text=True, vertical="top")
            if isinstance(b, (int, float)):
                c.number_format = "#,##0"
                c.alignment = Alignment(horizontal="right")
            row += 1
        row += 1

    table([("報價單號", data["quote_no"]), ("核准版", data.get("approval_ref", "")), ("報價日", data["quote_date"]), ("有效期限", data["valid_until"]),
           ("客戶名稱", data["company"]), ("窗口", who(data["contact_name"], data["contact_email"])),
           ("負責業務", who(data["owner_name"], data["owner_email"]))], ("欄位", "內容"))
    table([(s["label"], s["desc"]) for s in data["services"]], ("項目", "數量與說明"))
    table([("未稅合計", int(data["price_ex_tax"])), ("營業稅 5%", int(data["tax"])),
           ("含稅總價", int(data["total_incl_tax"]))], ("", "金額（元）"))
    for title, items in (("範圍包含", data["included"]), ("範圍不包含", data["excluded"])):
        ws.cell(row, 1, title).font = bold
        row += 1
        for x in items or ["（無）"]:
            ws.cell(row, 1, "・" + x if items else x)
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=2)
            row += 1
        row += 1
    ws.cell(row, 1, "備註").font = bold
    ws.cell(row + 1, 1, f"本報價單自報價日起 {data['valid_days']} 日內有效。")
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
