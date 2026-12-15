"""每週會議週報：本期與上期比較、重大案件、個人產出、停滯與客戶風險、折扣與退件、未完成交辦、下週預計成交與待決策。

- 每一節標明性質：事實（系統紀錄）、推估（規則估算）、建議（系統依規則提出，需人判斷）。
- 每列都附案號，可回到案件追查。
- 每次產生都保存一個版本（含資料截止時間），可下載 PDF 摘要、Excel 明細；另有總經理精簡版。
- AI 摘要只根據週報的數字撰寫，缺漏要標「待確認」，不會執行任何核准或寄送。
"""
from __future__ import annotations

import io
import json
from datetime import date, datetime, timedelta
from typing import Callable, Optional

from . import assignments as AS
from . import datascope as DS
from . import management as M
from .report import weekly_report


def _period_won(conn, tid, s, e):
    won = M.won_cases(conn, tid, s, e)
    gp = [w for w in won if w["毛利"] is not None]
    ex = sum(w["未稅"] for w in gp)
    return {"成交件數": len(won), "成交金額": sum(w["含稅"] for w in won), "毛利": sum(w["毛利"] for w in gp),
            "毛利率%": round(sum(w["毛利"] for w in gp) / ex * 100, 1) if ex else None, "明細": won}


def compare_period(start: date, end: date, mode: str = "上週同期") -> tuple[date, date]:
    """比較期間：預設上週相同星期（週一至週三比上週一至週三）；也可選前一等長期間。"""
    days = (end - start).days + 1
    if mode == "前一等長期間" or days > 7:
        return start - timedelta(days=days), start - timedelta(days=1)
    return start - timedelta(days=7), end - timedelta(days=7)


def taipei_now() -> str:
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y-%m-%d %H:%M（台北時間）")


def meeting_report(conn, cfg, tenant_id: int, start: date, end: date, as_of: Optional[date] = None,
                   compare: str = "上週同期", demo_date: Optional[date] = None) -> dict:
    as_of = as_of or end
    cmp_mode = compare
    ps, pe = compare_period(start, end, cmp_mode)
    base = weekly_report(conn, cfg, tenant_id, start, end)
    prev = weekly_report(conn, cfg, tenant_id, ps, pe)
    cur_w, prev_w = _period_won(conn, tenant_id, start, end), _period_won(conn, tenant_id, ps, pe)
    rej_cur = M.rejection_reasons(conn, tenant_id, start, end)
    rej_prev = M.rejection_reasons(conn, tenant_id, ps, pe)
    compare = []
    for label, a, b in (("新進案件", len(base["new_cases"]), len(prev["new_cases"])),
                        ("已寄報價", base["sent_count"], prev["sent_count"]),
                        ("成交件數", cur_w["成交件數"], prev_w["成交件數"]),
                        ("成交金額（含稅）", cur_w["成交金額"], prev_w["成交金額"]),
                        ("毛利（未稅）", cur_w["毛利"], prev_w["毛利"]),
                        ("退件", len(rej_cur), len(rej_prev))):
        compare.append({"項目": label, "本期": a, "上期": b, "差異": a - b})
    ov = M.overview(conn, cfg, tenant_id, as_of)
    signals = M.risk_signals(conn, cfg, tenant_id, as_of)
    from .todo_rules import rule_days
    stale_d, stall_d = rule_days(conn, tenant_id, "stale_days"), rule_days(conn, tenant_id, "stall_days")
    names = [r["name"] for r in conn.execute("SELECT name FROM staff WHERE tenant_id=? AND role='業務' AND active=1"
                                             " ORDER BY name", (tenant_id,))]
    personal = []
    for n in names:
        personal.append({
            "業務": n,
            "新進": sum(1 for c in base["new_cases"] if c["owner"] == n),
            "寄出報價": conn.execute("SELECT COUNT(*) FROM quotes q JOIN cases c ON c.id=q.case_id WHERE c.tenant_id=?"
                                    " AND c.owner=? AND q.status='已寄出' AND q.sent_on BETWEEN ? AND ?",
                                    (tenant_id, n, start.isoformat(), end.isoformat())).fetchone()[0],
            "聯絡紀錄": conn.execute("SELECT COUNT(*) FROM contact_logs WHERE tenant_id=? AND actor=? AND"
                                    " substr(contacted_at,1,10) BETWEEN ? AND ?",
                                    (tenant_id, n, start.isoformat(), end.isoformat())).fetchone()[0],
            "成交": sum(1 for w in cur_w["明細"] if w["負責"] == n),
        })
    disc = M.discount_analysis(conn, tenant_id)
    exp = M.expected_won(conn, cfg, tenant_id, as_of)
    nxt_end = as_of + timedelta(days=7)
    next_week = [{"案號": c["case_no"], "客戶": c["company_name"], "負責": c["owner"] or "", "預計成交日": c["expected_close_on"]}
                 for c in conn.execute("SELECT * FROM cases WHERE tenant_id=? AND expected_close_on BETWEEN ? AND ?"
                                       " AND stage NOT IN ('簽約','未成交')" + DS.real_sql(), (tenant_id, as_of.isoformat(), nxt_end.isoformat()))]
    next_week += [{"案號": r["案號"], "客戶": r["客戶"], "負責": "", "預計成交日": f"成交機率 {r['成交機率']}%（推估）"}
                  for r in exp["明細"] if r["成交機率"] >= 60 and r["案號"] not in {x["案號"] for x in next_week}]
    help_needed = [t for t in base["todos"] if t["事件"] in ("人工核對", "報價核准", "交辦待複核", "風險待複核")]
    return {
        "tenant": base["tenant"], "start": start.isoformat(), "end": end.isoformat(),
        "prev": f"{ps} ～ {pe}（{cmp_mode if (end - start).days < 7 else '前一等長期間'}）", "cutoff": taipei_now(),
        "basis": f"展示模擬日期 {demo_date}" if demo_date else f"今天 {as_of}",
        "sections": [
            {"title": "本期與上期比較", "type": "事實", "rows": compare},
            {"title": "本月業績與目標", "type": "事實", "rows": [{
                "期間": ov["期間"], "成交金額": ov["成交金額"], "目標": ov["目標"] if ov["目標"] is not None else "未設定",
                "達成率%": ov["達成率"] if ov["達成率"] is not None else "未設定目標", "上月同期": ov["上月同期"],
                "毛利率%": ov["毛利率"] if ov["毛利率"] is not None else "無資料", "剩餘工作日": ov["剩餘工作日"]}],
             "note": ov["零成交說明"]},
            {"title": "本期成交與毛利", "type": "事實", "rows": [
                {k: w[k] for k in ("案號", "客戶", "負責", "簽約日", "含稅", "毛利率", "資料")} for w in cur_w["明細"]]},
            {"title": "重大案件與風險", "type": "建議", "rows": [
                {"案號": s["案號"], "客戶": s["客戶"], "訊號": s["訊號"], "原因": s["原因"], "影響金額": s["金額"],
                 "建議": s["建議"]} for s in signals if s["嚴重度"] >= 2]},
            {"title": "個人產出", "type": "事實", "rows": personal},
            {"title": "停滯案件", "type": "事實", "rows": [
                {"案號": t["案號"], "客戶": t["客戶"], "負責": t["責任人"], "分級": t["事件"], "原因": t["原因"]}
                for t in base["todos"] if t["事件"] in ("進度落後", "案件停滯")],
             "note": f"與待辦頁同一規則：{stale_d} 天沒有進度列「進度落後」，{stall_d} 天升為「案件停滯」（風險中心只列停滯）。"},
            {"title": "客戶風險", "type": "建議", "rows": [
                {"客戶": s["客戶"], "訊號": s["訊號"], "原因": s["原因"]}
                for s in signals if s["訊號"] in ("重要客戶久未聯絡", "營收集中")]},
            {"title": "退件分析", "type": "事實", "rows": rej_cur},
            {"title": "折扣分析", "type": "事實", "rows": disc},
            {"title": "未完成交辦", "type": "事實", "rows": [
                {"案號": a["case_no"] or "", "類型": a["kind"], "要求": a["title"], "負責": a["owner"], "期限": a["due_on"],
                 "狀態": a["status"], "逾期天數": a["逾期天數"]} for a in AS.listing(conn, tenant_id, as_of)]},
            {"title": "下週預計成交", "type": "推估", "rows": next_week},
            {"title": "待主管協助", "type": "事實", "rows": [
                {"案號": t["案號"], "客戶": t["客戶"], "事件": t["事件"], "原因": t["原因"]} for t in help_needed]},
            {"title": "預估成交", "type": "推估", "rows": [
                {k: r[k] for k in ("案號", "客戶", "階段", "含稅", "成交機率", "預估")} for r in exp["明細"]],
             "note": exp["規則"] + (f"；另有 {len(exp['無法估算'])} 件尚無報價、無法估算" if exp["無法估算"] else "")},
        ],
    }


GM_SECTIONS = ("本期與上期比較", "本月業績與目標", "重大案件與風險", "下週預計成交")


def gm_brief(r: dict) -> dict:
    return {**r, "sections": [s for s in r["sections"] if s["title"] in GM_SECTIONS], "brief": True}


def to_html(r: dict) -> str:
    import html as H
    parts = [f"<h2>{H.escape(r['tenant'])} {'總經理精簡版' if r.get('brief') else '每週會議週報'}"
             f"（{r['start']} ～ {r['end']}）</h2>",
             f"<p>統計期間：{r['start']} ～ {r['end']}　比較期間：{H.escape(r['prev'])}　基準：{H.escape(r.get('basis', ''))}"
             f"　產生時間：{H.escape(r['cutoff'])}</p>"]
    if r.get("manager_note"):
        parts.append(f"<h3>主管批註與下週安排</h3><p>{H.escape(r['manager_note'])}</p>")
    if r.get("ai_summary"):
        parts.append(f"<h3>AI 摘要（草稿，需人確認）</h3><p>{H.escape(r['ai_summary']).replace(chr(10), '<br>')}</p>")
    for s in r["sections"]:
        parts.append(f"<h3>{H.escape(s['title'])}　<small>[{H.escape(s['type'])}]</small></h3>")
        if s.get("note"):
            parts.append(f"<p>{H.escape(s['note'])}</p>")
        rows = s["rows"]
        if not rows:
            parts.append("<p>（無）</p>")
            continue
        head = "".join(f"<th>{H.escape(str(k))}</th>" for k in rows[0])
        body = "".join("<tr>" + "".join(f"<td>{H.escape('' if v is None else str(v))}</td>" for v in row.values())
                       + "</tr>" for row in rows)
        parts.append(f"<table border='1' cellpadding='4' cellspacing='0'><tr>{head}</tr>{body}</table>")
    return "<html><head><meta charset='utf-8'></head><body>" + "".join(parts) + "</body></html>"


def to_pdf(r: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from .documents import _pdf_font
    font = _pdf_font()
    h = ParagraphStyle("h", fontName=font, fontSize=13, leading=18, spaceBefore=8)
    p = ParagraphStyle("p", fontName=font, fontSize=9, leading=13)
    cell = ParagraphStyle("c", fontName=font, fontSize=8, leading=10)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=28, rightMargin=28, topMargin=28, bottomMargin=28)
    story = [Paragraph(f"{r['tenant']} {'總經理精簡版' if r.get('brief') else '每週會議週報'}（{r['start']} ～ {r['end']}）", h),
             Paragraph(f"統計期間 {r['start']} ～ {r['end']}　比較期間 {r['prev']}　基準 {r.get('basis', '')}　產生時間 {r['cutoff']}", p)]
    if r.get("manager_note"):
        story += [Paragraph("主管批註與下週安排", h), Paragraph(r["manager_note"], p)]
    if r.get("ai_summary"):
        story += [Paragraph("AI 摘要（草稿，需人確認）", h), Paragraph(r["ai_summary"].replace("\n", "<br/>"), p)]
    for s in r["sections"]:
        story.append(Paragraph(f"{s['title']}　[{s['type']}]", h))
        if s.get("note"):
            story.append(Paragraph(s["note"], p))
        rows = s["rows"][:40]
        if not rows:
            story.append(Paragraph("（無）", p))
            continue
        data = [[Paragraph(str(k), cell) for k in rows[0]]] + \
               [[Paragraph("" if v is None else str(v)[:120], cell) for v in row.values()] for row in rows]
        t = Table(data, repeatRows=1)
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
                               ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef3")),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story += [t, Spacer(1, 6)]
        if len(s["rows"]) > 40:
            story.append(Paragraph(f"另有 {len(s['rows']) - 40} 列，詳見 Excel 明細。", p))
    doc.build(story)
    return buf.getvalue()


def to_excel(r: dict) -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    wb.remove(wb.active)
    for s in r["sections"]:
        ws = wb.create_sheet(s["title"][:31])
        ws.append([f"{s['title']}（{s['type']}）", f"{r['start']} ～ {r['end']}", f"資料截止 {r['cutoff']}"])
        if s.get("note"):
            ws.append([s["note"]])
        if s["rows"]:
            ws.append(list(s["rows"][0].keys()))
            for row in s["rows"]:
                ws.append(["" if v is None else v for v in row.values()])
        else:
            ws.append(["（無）"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def compare_versions(old: dict, new: dict) -> list[dict]:
    """兩個週報版本的差異：新增／移除的案件、金額異動、已解除的風險、已完成的待辦。"""
    def rows(r, title):
        sec = next((x for x in r["sections"] if x["title"] == title), {"rows": []})
        return sec["rows"]

    out = []
    for title, key in (("重大案件與風險", "案號"), ("待主管協助", "案號"), ("未完成交辦", "要求"), ("預估成交", "案號")):
        a = {(x.get(key), x.get("訊號") or x.get("事件") or ""): x for x in rows(old, title)}
        b = {(x.get(key), x.get("訊號") or x.get("事件") or ""): x for x in rows(new, title)}
        for k in b.keys() - a.keys():
            out.append({"區塊": title, "變化": "新增", "項目": " ".join(map(str, k)).strip()})
        for k in a.keys() - b.keys():
            out.append({"區塊": title, "變化": "已解除／完成" if title != "預估成交" else "移出", "項目": " ".join(map(str, k)).strip()})
        if title == "預估成交":
            for k in a.keys() & b.keys():
                if a[k].get("預估") != b[k].get("預估"):
                    out.append({"區塊": title, "變化": f"金額 {a[k].get('預估')} → {b[k].get('預估')}",
                                "項目": " ".join(map(str, k)).strip()})
    ca = next((x for x in old["sections"] if x["title"] == "本期與上期比較"), {"rows": []})["rows"]
    cb = next((x for x in new["sections"] if x["title"] == "本期與上期比較"), {"rows": []})["rows"]
    for x, y in zip(ca, cb):
        if x["本期"] != y["本期"]:
            out.append({"區塊": "本期數字", "變化": f"{x['本期']} → {y['本期']}", "項目": x["項目"]})
    return out


def set_note(conn, tenant_id: int, vid: int, note: str, actor: str, role: str) -> None:
    """主管批註與下週安排：送交總經理前加上，記錄作者與時間。"""
    from .cases import CaseError
    if role not in ("業務主管", "總經理"):
        raise CaseError("只有主管可以加批註")
    if not conn.execute("SELECT 1 FROM weekly_reports WHERE id=? AND tenant_id=?", (vid, tenant_id)).fetchone():
        raise CaseError("找不到這個週報版本")
    conn.execute("UPDATE weekly_reports SET manager_note=?, note_by=?, note_at=? WHERE id=?",
                 (note.strip()[:2000], actor, taipei_now(), vid))
    conn.commit()


def save_version(conn, tenant_id: int, r: dict, actor: str) -> int:
    cur = conn.execute("INSERT INTO weekly_reports (tenant_id, period_start, period_end, cutoff, data, ai_summary, created_by)"
                       " VALUES (?,?,?,?,?,?,?)", (tenant_id, r["start"], r["end"], r["cutoff"],
                                                   json.dumps(r, ensure_ascii=False, default=str), r.get("ai_summary"), actor))
    conn.commit()
    return cur.lastrowid


def versions(conn, tenant_id: int) -> list[dict]:
    return [dict(x) for x in conn.execute(
        "SELECT id, period_start, period_end, cutoff, created_by, created_at, ai_summary IS NOT NULL AS has_ai,"
        " manager_note, note_by, note_at"
        " FROM weekly_reports WHERE tenant_id=? ORDER BY id DESC LIMIT 100", (tenant_id,))]


def load_version(conn, tenant_id: int, vid: int) -> dict:
    from .cases import CaseError
    x = conn.execute("SELECT data, manager_note, note_by, note_at FROM weekly_reports WHERE id=? AND tenant_id=?",
                     (vid, tenant_id)).fetchone()
    if x is None:
        raise CaseError("找不到這個週報版本")
    r = json.loads(x["data"])
    if x["manager_note"]:
        r["manager_note"] = f"{x['manager_note']}（{x['note_by']}，{x['note_at']}）"
    return r


AI_PROMPT = ("你是業務部門的會議助理。以下是一份週報的 JSON（每節有 title、type、rows）。請用繁體中文寫 250 字內的摘要給業務主管與總經理："
             "【本週重點】【需要決策】【資料限制】三段。規則：只能使用 JSON 內的數字與案號，每個數字後面用（節名）標出來源；"
             "type 為「推估」的內容要寫明是推估；資料缺漏、沒有目標或為 0 的地方要寫「待確認」，不可自行補數字；"
             "只能提出建議，不可表示已核准、已寄出或已執行任何動作。")


def ai_summary(r: dict, api_key: str, model: str, caller: Optional[Callable] = None) -> str:
    from .ai_extract import call_gemini, mask
    payload = json.dumps({"period": [r["start"], r["end"]], "sections": [
        {"title": s["title"], "type": s["type"], "note": s.get("note", ""), "rows": s["rows"][:30]} for s in r["sections"]]},
        ensure_ascii=False, default=str)
    call = caller or (lambda prompt: call_gemini(prompt, api_key, model, as_json=False, timeout=90))
    text = call(AI_PROMPT + "\n\n" + mask(payload))
    return (text or "").strip()[:3000]
