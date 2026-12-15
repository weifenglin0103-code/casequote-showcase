"""業務主管與總經理的管理頁：經營總覽、風險與交辦、團隊、財務收款、每週會議週報、管理中心。"""
from __future__ import annotations

from datetime import timedelta

import pandas as pd
import streamlit as st

from . import assignments as AS
from . import management as M
from . import team as TM
from . import todo_ui as TU
from .autoassign import safe_text
from .cases import CaseError

MONEY = "NT$ {:,.0f}"
PAGES = {
    "經營總覽": ("insights", "先看需要決策的事項，再看業績、獲利、有效報價與預估成交；每個數字都能展開明細。"),
    "風險與交辦": ("crisis_alert", "異常與交辦都指定負責人、要求與期限；回報後由主管確認結案，逾期的重大風險升級總經理。"),
    "團隊": ("groups", "工作量、成交率、成交速度與趨勢；分派、協辦、請假代理與交接都留下紀錄。"),
    "財務收款": ("payments", "分開呈現成交、認列營收與實收；追蹤開票、應收與逾期款。"),
    "管理中心": ("admin_panel_settings", "帳號與邀請碼、業績目標、分級授權規則與異動紀錄集中管理。"),
}


def money(v) -> str:
    return "—" if v is None else MONEY.format(v)


def scope_caption(me: dict, owner: str | None):
    st.caption(f":blue-badge[統計範圍] {'你負責的案件' if owner else '全公司'}（{me['name']}・{me['role']}）")


def _sales_names(conn, tid):
    return [r["name"] for r in conn.execute("SELECT name FROM staff WHERE tenant_id=? AND role='業務' AND active=1"
                                            " ORDER BY name", (tid,))]


def _open(row: dict, back: str):
    if row.get("case_id"):
        if row.get("處理頁") and row["處理頁"] != "案件頁":
            st.session_state["focus_case"] = row["case_id"]
            st.session_state["workspace_page"] = row["處理頁"]
        else:
            TU.open_case(row["case_id"], "總覽", back)
    elif row.get("處理頁"):
        st.session_state["workspace_page"] = row["處理頁"]


# ---------- 經營總覽 ----------
def decisions(conn, cfg, tid, me, today, key: str, limit: int = 12):
    items = M.decision_list(conn, cfg, tid, me, today)
    st.subheader(f"需要決策 · {len(items)}")
    st.caption("排序：嚴重度 → 影響金額 → 期限。點「處理」直接進入對應頁面。")
    if not items:
        st.success("目前沒有需要決策的事項。")
        return
    for i, d in enumerate(items[:limit]):
        with st.container(border=True):
            a, b = st.columns([5, 1], vertical_alignment="center")
            tone = "red" if d["嚴重度"] >= 3 else "orange"
            a.markdown(f":{tone}-badge[{d['類型']}] **{safe_text(d['客戶'])}** :gray[{safe_text(d['案號'])}]　"
                       f"{safe_text(d['原因'])}  \n:gray[影響 {money(d['金額']) if d['金額'] else '—'}"
                       f"｜期限 {d['期限'] or '未設定'}｜負責主管 {safe_text(d['負責主管'])}｜建議：{safe_text(d['建議行動'])}]")
            b.button("處理", key=f"{key}_d{i}", type="primary", width="stretch", on_click=_open, args=(d, "經營總覽"))
    if len(items) > limit:
        st.caption(f"另有 {len(items) - limit} 項，請到「風險與交辦」查看。")


def kpi_panel(conn, cfg, tid, me, today, owner: str | None = None):
    ov = M.overview(conn, cfg, tid, today, owner)
    st.caption(f"期間：{ov['期間']}｜範圍：{ov['範圍']}｜成交依簽約日歸月，金額為最新已核准／已寄出報價含稅")
    c = st.columns(4)
    c[0].metric("本月成交", money(ov["成交金額"]), f"{ov['成交件數']} 件｜上月同期 {money(ov['上月同期'])}",
                delta_color="off", border=True)
    c[1].metric("目標達成率", "未設定目標" if ov["達成率"] is None else f"{ov['達成率']}%",
                "" if ov["目標"] is None else f"目標 {money(ov['目標'])}｜差 {money(ov['目標差額'])}｜剩 {ov['剩餘工作日']} 工作日",
                delta_color="off", border=True)
    c[2].metric("預估毛利率", "無資料" if ov["毛利率"] is None else f"{ov['毛利率']}%",
                f"毛利 {money(ov['毛利'])}" + (f"｜{len(ov['毛利資料不全'])} 件資料不全" if ov["毛利資料不全"] else ""),
                delta_color="off", border=True)
    c[3].metric("有效報價／預估成交", money(ov["有效報價金額"]), f"預估成交 {money(ov['預估成交']['合計'])}",
                delta_color="off", border=True)
    if ov["零成交說明"]:
        st.info(ov["零成交說明"])
    with st.expander("成交明細與定義"):
        st.markdown("- **成交**：期間內推進到「簽約」的案件。\n- **達成率**：成交金額 ÷ 同期間目標；未設定目標不計算。\n"
                    f"- **上月同期**：{ov['上月同期期間']}；**去年同期**：{money(ov['去年同期'])}。\n"
                    "- **預估毛利**：未稅報價 − 成本 − 管理費；只有歷史報價的案件成本未知，列為資料不全。")
        if ov["成交明細"]:
            st.dataframe(pd.DataFrame(ov["成交明細"]).drop(columns=["case_id"]), width="stretch", hide_index=True)
    with st.expander(f"有效報價 · {len(ov['有效報價'])}"):
        st.caption("每案只取最新一版、已寄出、未過效期且案件仍進行中的正式報價；已失效或被新版取代的不算。")
        if ov["有效報價"]:
            st.dataframe(pd.DataFrame(ov["有效報價"]).drop(columns=["case_id"]), width="stretch", hide_index=True)
    with st.expander(f"預估成交 · {len(ov['預估成交']['明細'])} 件可估算／{len(ov['預估成交']['無法估算'])} 件無法估算"):
        st.caption(ov["預估成交"]["規則"])
        if ov["預估成交"]["明細"]:
            st.dataframe(pd.DataFrame(ov["預估成交"]["明細"]).drop(columns=["case_id"]), width="stretch", hide_index=True)
        if ov["預估成交"]["無法估算"]:
            st.markdown("**無法估算**")
            st.dataframe(pd.DataFrame(ov["預估成交"]["無法估算"]).drop(columns=["case_id"]), width="stretch", hide_index=True)


def overview_page(conn, cfg, tid, me, today):
    scope_caption(me, None)
    decisions(conn, cfg, tid, me, today, "ov")
    st.subheader("業績與獲利")
    kpi_panel(conn, cfg, tid, me, today)
    st.subheader("團隊負荷")
    st.dataframe(pd.DataFrame(TM.workload(conn, cfg, tid, today)), width="stretch", hide_index=True)


# ---------- 風險與交辦 ----------
def _new_assignment(conn, tid, me, today, key, case_id=None, kind="交辦", title="", impact=None):
    with st.form(key, border=False):
        cases = [dict(r) for r in conn.execute("SELECT id, case_no, company_name, owner FROM cases WHERE tenant_id=?"
                                               " ORDER BY case_no", (tid,))]
        if case_id is None:
            pick = st.selectbox("案件", cases, format_func=lambda r: f"{r['case_no']} {r['company_name']}")
        else:
            pick = next(c for c in cases if c["id"] == case_id)
        k = st.radio("類型", AS.KINDS, index=AS.KINDS.index(kind), horizontal=True)
        t = st.text_input("要求", value=title, placeholder="例如：說明停滯原因並安排下次聯絡")
        names = _sales_names(conn, tid)
        own = st.selectbox("負責人", names, index=names.index(pick["owner"]) if pick and pick["owner"] in names else 0)
        due = st.date_input("期限", value=today + timedelta(days=3), min_value=today)
        imp = st.number_input("影響金額（風險可填）", min_value=0, value=int(impact or 0), step=10000)
        if st.form_submit_button("建立", type="primary"):
            try:
                AS.create(conn, tid, pick["id"], k, t, own, due, me["name"], me["role"], impact=imp or None, today=today)
                st.session_state["_flash"] = f"已建立{k}給 {own}，期限 {due}"
                st.rerun()
            except CaseError as e:
                st.error(str(e))


def assignment_list(conn, tid, me, today, rows, key, can_review: bool, can_report_as: str | None = None):
    for a in rows:
        with st.container(border=True):
            tone = "red" if a["升級"] or a["逾期天數"] else ("green" if a["status"] == "待複核" else "blue")
            st.markdown(f":{tone}-badge[{a['kind']}・{a['status']}] **{safe_text(a['title'])}**　"
                        f":gray[{safe_text(a['case_no'] or '')} {safe_text(a['company_name'] or '')}]  \n"
                        f":gray[負責 {safe_text(a['owner'])}｜期限 {a['due_on']}"
                        + (f"（逾期 {a['逾期天數']} 天）" if a["逾期天數"] else "")
                        + (f"｜影響 {money(a['impact'])}" if a["impact"] else "")
                        + ("｜已升級總經理" if a["升級"] else "") + f"｜交辦人 {safe_text(a['created_by'])}]")
            if a["review_note"]:
                st.caption(f"主管意見：{safe_text(a['review_note'])}")
            if a["report"]:
                st.caption(f"回報：{safe_text(a['report'])}")
            if can_report_as and a["owner"] == can_report_as and a["status"] == "進行中":
                txt = st.text_area("回報處理結果", key=f"{key}_rp_{a['id']}", height=80)
                if st.button("送出回報", key=f"{key}_rpb_{a['id']}", type="primary"):
                    try:
                        AS.report(conn, tid, a["id"], can_report_as, txt)
                        st.session_state["_flash"] = "已回報，等待主管確認"
                        st.rerun()
                    except CaseError as e:
                        st.error(str(e))
            if can_review and a["status"] == "待複核":
                note = st.text_input("複核意見（退回必填）", key=f"{key}_rv_{a['id']}")
                c1, c2 = st.columns(2)
                for col, ok, label in ((c1, True, "接受結案"), (c2, False, "退回補充")):
                    if col.button(label, key=f"{key}_rv{ok}_{a['id']}", width="stretch"):
                        try:
                            AS.review(conn, tid, a["id"], me["name"], me["role"], ok, note,
                                      None if ok else today + timedelta(days=2))
                            st.session_state["_flash"] = "已結案" if ok else "已退回，期限延 2 天"
                            st.rerun()
                        except CaseError as e:
                            st.error(str(e))
            with st.expander("處理歷程"):
                st.dataframe(pd.DataFrame(AS.history(conn, a["id"])), width="stretch", hide_index=True)


def risks_page(conn, cfg, tid, me, today):
    TU.flash()
    sig = M.risk_signals(conn, cfg, tid, today)
    st.subheader(f"風險訊號 · {len(sig)}")
    st.caption("規則：14 天未更新、大額報價 7 天內失效、重要客戶 14 天未聯絡、未分派或負責人待核對、成本缺漏、"
               "近 12 個月單一客戶占成交過半、業績進度落後（需先設定目標）。")
    if sig:
        df = pd.DataFrame(sig).drop(columns=["case_id", "嚴重度"])
        st.dataframe(df, width="stretch", hide_index=True)
        with st.popover("把訊號建立成風險追蹤", width="stretch"):
            pick = st.selectbox("訊號", [s for s in sig if s["case_id"]],
                                format_func=lambda s: f"{s['訊號']}｜{s['案號']} {s['客戶']}", key="rk_pick")
            if pick:
                _new_assignment(conn, tid, me, today, "rk_new", pick["case_id"], "風險",
                                f"{pick['訊號']}：{pick['建議']}", pick["金額"])
    else:
        st.success("目前沒有風險訊號。")
    st.subheader("交辦與風險追蹤")
    with st.expander("新增交辦"):
        _new_assignment(conn, tid, me, today, "as_new")
    rows = AS.listing(conn, tid, today)
    esc = [a for a in rows if a["升級"]]
    if esc:
        st.error(f"有 {len(esc)} 筆風險逾期未處理，已升級總經理。")
    tabs = st.tabs([f"待複核 {sum(a['status'] == '待複核' for a in rows)}", f"進行中 {sum(a['status'] == '進行中' for a in rows)}",
                    "已結案"])
    with tabs[0]:
        assignment_list(conn, tid, me, today, [a for a in rows if a["status"] == "待複核"], "rv", True)
    with tabs[1]:
        assignment_list(conn, tid, me, today, [a for a in rows if a["status"] == "進行中"], "ip", True)
    with tabs[2]:
        done = [a for a in AS.listing(conn, tid, today, open_only=False) if a["status"] == "已結案"]
        assignment_list(conn, tid, me, today, done[-30:], "dn", False)


# ---------- 團隊 ----------
def team_page(conn, cfg, tid, me, today):
    TU.flash()
    months = st.segmented_control("比較期間", [3, 6, 12], default=3, format_func=lambda m: f"近 {m} 個月",
                                  key="team_months") or 3
    st.subheader("團隊比較")
    st.caption("點數＝每案難度（預設 2：標準報價）加總，高風險另加 2；可在案件頁調整難度。成交率＝成交 ÷（成交＋未成交）。")
    st.dataframe(pd.DataFrame(M.team_stats(conn, cfg, tid, today, months)), width="stretch", hide_index=True)
    tr = M.trend(conn, tid, today, months)
    st.markdown(f"**近 {months} 個月成交金額趨勢**")
    df = pd.DataFrame(tr).set_index("月份")
    if df.to_numpy().sum():
        st.line_chart(df)
    else:
        st.caption("期間內沒有成交，趨勢為 0（零成交，不是資料缺漏）。")
    st.subheader("個人分析")
    names = _sales_names(conn, tid)
    if names:
        who = st.selectbox("業務", names, key="pa_who")
        pa = M.personal_analysis(conn, cfg, tid, who, today, months)
        if pa["限制"]:
            st.caption(pa["限制"])
        st.dataframe(pd.DataFrame([{"指標": k, "數值": "—" if v is None else v} for k, v in pa.items() if k != "限制"]),
                     width="stretch", hide_index=True)
    st.subheader("分派與交接")
    sugg = TM.suggest_owner(conn, cfg, tid, today)
    if sugg:
        st.caption(f"分派建議（規則）：{sugg['業務']}｜{sugg['依據']}。僅供參考，由主管決定。")
    cases = [dict(r) for r in conn.execute("SELECT id, case_no, company_name, owner, needs_review FROM cases"
                                           " WHERE tenant_id=? AND stage NOT IN ('簽約','未成交') ORDER BY case_no", (tid,))]
    with st.form("batch_assign", border=True):
        st.markdown("**單筆或批次分派**")
        pick = st.multiselect("案件", cases, format_func=lambda r: f"{r['case_no']} {r['company_name']}（"
                              f"{r['owner'] or '未分派'}{'・待核對' if r['needs_review'] else ''}）")
        to = st.selectbox("新負責人", names) if names else None
        why = st.text_input("原因", placeholder="例如：完成人工核對／平衡工作量")
        if st.form_submit_button("分派", type="primary"):
            try:
                n = TM.assign(conn, tid, [p["id"] for p in pick], to, me["name"], me["role"], why)
                st.session_state["_flash"] = f"已分派 {n} 件給 {to}"
                st.rerun()
            except CaseError as e:
                st.error(str(e))
    c1, c2 = st.columns(2)
    with c1.form("handover", border=True):
        st.markdown("**離職／調職交接**")
        f = st.selectbox("原負責人", names, key="ho_from")
        t = st.selectbox("交接給", names, key="ho_to")
        why = st.text_input("原因", key="ho_why")
        if st.form_submit_button("交接進行中案件"):
            try:
                n = TM.handover(conn, tid, f, t, me["name"], me["role"], why)
                st.session_state["_flash"] = f"已把 {n} 件交接給 {t}，聯絡紀錄保留在案件上"
                st.rerun()
            except CaseError as e:
                st.error(str(e))
    with c2.form("away", border=True):
        st.markdown("**請假代理**")
        who = st.selectbox("請假人", names, key="aw_who")
        rng = st.date_input("期間", value=(today, today + timedelta(days=2)), key="aw_rng")
        dl = st.selectbox("代理人", names, key="aw_dl")
        if st.form_submit_button("設定代理"):
            try:
                a, b = (rng if isinstance(rng, (list, tuple)) and len(rng) == 2 else (rng, rng))
                TM.set_away(conn, tid, who, a, b, dl, me["name"], me["role"])
                st.session_state["_flash"] = f"{who} 請假期間由 {dl} 代理，待辦會出現在 {dl} 的清單"
                st.rerun()
            except CaseError as e:
                st.error(str(e))
    away = TM.away_list(conn, tid, today)
    if away:
        st.dataframe(pd.DataFrame(away), width="stretch", hide_index=True)


# ---------- 財務收款 ----------
def finance_page(conn, cfg, tid, me, today):
    TU.flash()
    f = M.finance(conn, tid, today)
    c = st.columns(5)
    for col, label in zip(c, ("今年成交（含稅）", "已認列營收", "已開票", "實收", "應收未收")):
        col.metric(label, money(f[label]), border=True)
    st.caption("成交依簽約日；認列營收＝已完成交付驗收的款項；實收＝實際入帳金額。三者分開，不互相替代。")
    if f["逾期應收"]:
        st.error(f"逾期應收 {len(f['逾期應收'])} 筆，合計 {money(sum(r['amount'] for r in f['逾期應收']))}")
    won = [dict(r) for r in conn.execute("SELECT id, case_no, company_name FROM cases WHERE tenant_id=? AND stage='簽約'",
                                         (tid,))]
    with st.expander("新增收款排程（簽約案件）"):
        if not won:
            st.caption("目前沒有簽約案件。")
        else:
            with st.form("bill_new", border=False):
                cs = st.selectbox("案件", won, format_func=lambda r: f"{r['case_no']} {r['company_name']}")
                k = st.radio("款項", M.BILL_KINDS, horizontal=True)
                amt = st.number_input("金額（含稅）", min_value=0, step=10000)
                due = st.date_input("應收日", value=today + timedelta(days=30))
                if st.form_submit_button("新增", type="primary"):
                    try:
                        M.add_billing(conn, tid, cs["id"], k, int(amt), due, me["name"])
                        st.session_state["_flash"] = "已新增收款排程"
                        st.rerun()
                    except CaseError as e:
                        st.error(str(e))
    if f["明細"]:
        df = pd.DataFrame(f["明細"])[["id", "案號", "客戶", "kind", "amount", "due_on", "accepted_on", "invoiced_on",
                                     "invoice_no", "received_on", "received_amount"]]
        st.dataframe(df.rename(columns={"kind": "款項", "amount": "應收", "due_on": "應收日", "accepted_on": "驗收日",
                                        "invoiced_on": "開票日", "invoice_no": "發票號碼", "received_on": "入帳日",
                                        "received_amount": "實收"}), width="stretch", hide_index=True)
        with st.form("bill_upd", border=True):
            st.markdown("**更新款項進度**")
            b = st.selectbox("款項", f["明細"], format_func=lambda r: f"#{r['id']} {r['案號']} {r['kind']} {money(r['amount'])}")
            c1, c2, c3 = st.columns(3)
            acc = c1.checkbox("已交付驗收")
            inv = c2.text_input("發票號碼")
            rec = c3.number_input("實收金額（0＝未收）", min_value=0, step=10000)
            if st.form_submit_button("更新"):
                try:
                    M.update_billing(conn, tid, b["id"], me["name"], accepted_on=today if acc else None,
                                     invoiced_on=today if inv else None, invoice_no=inv,
                                     received_on=today if rec else None, received_amount=int(rec) if rec else None)
                    st.session_state["_flash"] = "已更新"
                    st.rerun()
                except CaseError as e:
                    st.error(str(e))
    else:
        st.info("尚未建立任何收款排程。簽約後在上方新增訂金、分期或尾款。")
    if f["實際毛利"]:
        st.markdown("**實際毛利（依已收款比例攤算）**")
        st.dataframe(pd.DataFrame(f["實際毛利"]), width="stretch", hide_index=True)


# ---------- 每週會議週報 ----------
def weekly_page(conn, cfg, tid, me, today, gemini_key: str, gemini_model: str, legacy):
    from . import weekly as W
    TU.flash()
    preset = st.segmented_control("期間", ["本週", "上週", "本月", "自訂"], default="本週", key="wk_preset") or "本週"
    mon = today - timedelta(days=today.weekday())
    if preset == "本週":
        start, end = mon, today
    elif preset == "上週":
        start, end = mon - timedelta(days=7), mon - timedelta(days=1)
    elif preset == "本月":
        start, end = today.replace(day=1), today
    else:
        c1, c2 = st.columns(2)
        start = c1.date_input("統計起日", value=today - timedelta(days=6))
        end = c2.date_input("統計迄日（含當日）", value=today)
        if start > end:
            st.error("統計起日須早於或等於迄日。")
            return
    brief = st.toggle("總經理精簡版", value=me["role"] == "總經理", key="wk_brief")
    r = W.meeting_report(conn, cfg, tid, start, end, today)
    ai_key = f"wk_ai_{start}_{end}"
    if st.session_state.get(ai_key):
        r["ai_summary"] = st.session_state[ai_key]
    view = W.gm_brief(r) if brief else r
    st.caption(f"期間 {r['start']} ～ {r['end']}｜比較 {r['prev']}｜資料截止 {r['cutoff']}"
               "｜標記：事實＝系統紀錄、推估＝規則估算、建議＝需人判斷")
    b = st.columns(5)
    b[0].download_button("PDF 摘要", W.to_pdf(view), f"weekly-{start}_{end}.pdf", "application/pdf", width="stretch")
    b[1].download_button("Excel 明細", W.to_excel(r), f"weekly-{start}_{end}.xlsx",
                         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", width="stretch")
    b[2].download_button("HTML", W.to_html(view).encode("utf-8"), f"weekly-{start}_{end}.html", "text/html", width="stretch")
    if b[3].button("保存這一版", width="stretch"):
        vid = W.save_version(conn, tid, r, me["name"])
        st.session_state["_flash"] = f"已保存週報版本 #{vid}"
        st.rerun()
    if b[4].button("AI 摘要", width="stretch", disabled=not gemini_key,
                   help=None if gemini_key else "尚未設定 GEMINI_API_KEY"):
        try:
            with st.spinner("產生摘要中…"):
                st.session_state[ai_key] = W.ai_summary(r, gemini_key, gemini_model)
            st.rerun()
        except Exception as e:  # noqa: BLE001
            st.error(f"AI 摘要失敗：{type(e).__name__}")
    if r.get("ai_summary"):
        with st.container(border=True):
            st.markdown("**AI 摘要（草稿，需人確認；不會執行任何核准或寄送）**")
            st.text(r["ai_summary"])
    for s in view["sections"]:
        tone = {"事實": "gray", "推估": "orange", "建議": "violet"}[s["type"]]
        st.markdown(f"#### {s['title']} :{tone}-badge[{s['type']}]")
        if s.get("note"):
            st.caption(s["note"])
        if s["rows"]:
            st.dataframe(pd.DataFrame(s["rows"]), width="stretch", hide_index=True)
        else:
            st.caption("（無）")
    with st.expander("歷史版本"):
        vs = W.versions(conn, tid)
        if not vs:
            st.caption("尚未保存任何版本。")
        else:
            st.dataframe(pd.DataFrame(vs), width="stretch", hide_index=True)
            v = st.selectbox("下載版本", vs, format_func=lambda x: f"#{x['id']} {x['period_start']}～{x['period_end']}"
                             f"（{x['created_by']}，截止 {x['cutoff']}）")
            old = W.load_version(conn, tid, v["id"])
            st.download_button("下載此版 PDF", W.to_pdf(old), f"weekly-v{v['id']}.pdf", "application/pdf")
    with st.expander("寄送（原主管週報）"):
        legacy(start, end)


# ---------- 管理中心 ----------
def admin_center(conn, cfg, tid, me, today):
    from . import approval_policy as AP
    TU.flash()
    role = me["role"]
    t1, t2, t3, t4 = st.tabs(["帳號與邀請碼", "業績目標", "分級授權規則", "異動紀錄"])
    with t1:
        st.caption("只能替職等在你之下的人員開通或重設密碼；" +
                   ("業務主管與總經理的帳號由總經理或管理者開通。" if role == "業務主管" else "總經理帳號由管理者開通。"))
        from .invite_ui import invite_panel
        invite_panel(conn, {"role": role, "tenant_id": me["tenant_id"], "name": me["name"]}, tid, key="ac_inv")
        if role == "總經理":
            from .invite_ui import revoke_panel
            st.divider()
            revoke_panel(conn, {"role": role, "tenant_id": me["tenant_id"], "name": me["name"]}, tid, key="ac_rv")
    with t2:
        month = st.text_input("月份（YYYY-MM）", value=today.strftime("%Y-%m"), key="tg_m")
        names = ["（團隊）"] + _sales_names(conn, tid)
        rows = []
        for n in names:
            v = M.target(conn, tid, month, "" if n == "（團隊）" else n) if len(month) == 7 else None
            rows.append({"對象": n, "目標（含稅）": v})
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
        with st.form("tg_set", border=False):
            who = st.selectbox("對象", names)
            amt = st.number_input("目標金額（含稅）", min_value=0, step=100000)
            if st.form_submit_button("儲存目標", type="primary"):
                try:
                    M.set_target(conn, tid, month, int(amt), me["name"], role, "" if who == "（團隊）" else who)
                    st.session_state["_flash"] = f"已設定 {month} {who} 目標 {money(amt)}"
                    st.rerun()
                except (CaseError, ValueError) as e:
                    st.error(str(e) or "月份格式需為 YYYY-MM")
    with t3:
        p = AP.policy(conn, cfg, tid)
        st.caption("所有報價都要業務主管核准；觸及以下任一規則另需總經理核准（多項取最高層級）。"
                   "另外會標出低於產業設定標準毛利率的報價並算出達標最低報價。")
        with st.form("ap_set", border=False):
            vals = {}
            for k, label in AP.LABELS.items():
                vals[k] = st.number_input(label, min_value=0.0, value=float(p[k]), step=1.0 if "pct" in k or "margin" in k
                                          else 100000.0, disabled=role != "總經理")
            if st.form_submit_button("儲存規則", type="primary", disabled=role != "總經理"):
                try:
                    AP.set_policy(conn, tid, vals, me["name"])
                    st.session_state["_flash"] = "已更新分級授權規則；之後建立的報價版本套用新規則"
                    st.rerun()
                except CaseError as e:
                    st.error(str(e))
        if role != "總經理":
            st.caption("規則由總經理調整。")
    with t4:
        ev = conn.execute("SELECT e.at, c.case_no, e.kind, e.actor, e.detail FROM events e LEFT JOIN cases c ON c.id=e.case_id"
                          " WHERE e.tenant_id=? ORDER BY e.id DESC LIMIT 500", (tid,)).fetchall()
        st.dataframe(pd.DataFrame([dict(r) for r in ev]), hide_index=True, width="stretch")
