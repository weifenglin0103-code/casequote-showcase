"""主管審查補強的畫面：變更單（案件頁）、催收與會計匯出（財務頁）、審查規則（管理中心）。"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st

from . import controls as CT
from .cases import CaseError, get_tenant


def _flash(msg: str) -> None:
    st.session_state["_flash"] = msg
    st.rerun()


def change_order_panel(conn, cfg, tid: int, case, me: dict, today: date) -> None:
    rows = CT.change_orders(conn, tid, case["id"])
    base = CT.base_quote(conn, tid, case["id"])
    with st.expander(f"追加需求（變更單）· {len(rows)} 張", icon=":material/post_add:"):
        st.caption("報價寄出後客戶追加需求，請開變更單：連回原報價、註明客戶依據，主管核准後自動加一筆「追加」應收。"
                   "追加後合約總額達總經理門檻，或追加達原報價 20% 以上，另需總經理核准。")
        if rows:
            st.dataframe(pd.DataFrame([{"#": r["id"], "項目": r["title"], "工時": r["hours"],
                                        "未稅": f"NT$ {r['amount_ex_tax']:,}", "含稅": f"NT$ {r['total_incl_tax']:,}",
                                        "客戶依據": r["customer_ref"], "狀態": r["status"], "建立": r["created_by"],
                                        "簽核": r["decided_by"] or "", "說明": r["note"] or ""} for r in rows]),
                         width="stretch", hide_index=True)
        need = {"業務主管": "待主管核准", "總經理": "待總經理核准"}.get(me["role"])
        todo = [r for r in rows if r["status"] == need and r["created_by"] != me["name"]]
        for r in todo:
            with st.form(f"co_dec_{r['id']}", border=True):
                st.markdown(f"**簽核變更單 #{r['id']}：{r['title']}**（含稅 NT$ {r['total_incl_tax']:,}）")
                st.caption(f"原因：{r['reason']}｜客戶依據：{r['customer_ref']}")
                note = st.text_input("意見（退回必填）", key=f"co_note_{r['id']}")
                c1, c2 = st.columns(2)
                ok = c1.form_submit_button("核准", type="primary")
                back = c2.form_submit_button("退回")
                if ok or back:
                    try:
                        s = CT.decide_change_order(conn, tid, r["id"], me["name"], ok, note, today)
                        _flash(f"變更單 #{r['id']}：{s}")
                    except CaseError as e:
                        st.error(str(e))
        if base is None:
            st.caption("此案還沒有寄出的報價；寄出前要改範圍，請直接建立新版報價。")
            return
        if me["name"] != case["owner"] and me["role"] not in CT.MANAGER_ROLES:
            return
        with st.form("co_new", border=True):
            st.markdown(f"**新增變更單**（原報價 {base['quote_no']}，含稅 NT$ {base['total_incl_tax']:,}）")
            title = st.text_input("追加項目", placeholder="例：新增 3 間分店的系統導入")
            reason = st.text_area("原因與範圍", height=70)
            c1, c2 = st.columns(2)
            hours = c1.number_input("追加工時（小時）", min_value=0.0, step=1.0)
            amt = c2.number_input("追加金額（未稅，元）", min_value=0, step=1000)
            ref = st.text_input("客戶提出依據", placeholder="例：12/15 客戶來信、12/16 會議紀錄")
            if st.form_submit_button("送出變更單", type="primary"):
                try:
                    cid = CT.create_change_order(conn, cfg, tid, case["id"], me["name"], title, reason, hours, int(amt), ref)
                    _flash(f"已建立變更單 #{cid}，等待主管核准")
                except CaseError as e:
                    st.error(str(e))


def finance_extras(conn, cfg, tid: int, me: dict, today: date) -> None:
    dl = CT.dunning(conn, tid, today)
    with st.expander(f"催收清單 · 逾期 {len(dl)} 筆", icon=":material/notifications_active:", expanded=bool(dl)):
        if not dl:
            st.caption("目前沒有逾期款項。")
        else:
            st.caption("1–30 天第一次提醒、31–60 天正式催收、60 天以上主管介入；此客戶的新報價會自動送總經理核准。"
                       "催收信只產生草稿，由負責業務確認後寄出。")
            st.dataframe(pd.DataFrame([{k: v for k, v in r.items() if k != "id"} for r in dl]),
                         width="stretch", hide_index=True)
            pick = st.selectbox("產生催收信草稿", dl, key="dun_pick",
                                format_func=lambda r: f"{r['案號']} {r['客戶']} {r['款項']}｜逾期 {r['逾期天數']} 天")
            st.text_area("草稿（可複製）", CT.dunning_letter(pick, get_tenant(conn, tid)["name"]), height=220,
                         key=f"dun_txt_{pick['id']}")
    with st.expander("匯出給會計／ERP（CSV）", icon=":material/download:"):
        c1, c2 = st.columns(2)
        start = c1.date_input("應收日起", value=today.replace(day=1) - timedelta(days=90), key="acc_s")
        end = c2.date_input("應收日迄", value=today + timedelta(days=90), key="acc_e")
        rows = CT.accounting_rows(conn, cfg, tid, start, end)
        st.caption(f"{len(rows)} 筆；欄位：{'、'.join(CT.ACCOUNTING_HEADER)}。UTF-8（含 BOM），Excel 與多數會計軟體可直接匯入，"
                   "財務不必重新輸入。")
        st.download_button("下載 CSV", CT.accounting_csv(rows), f"應收匯出_{start}_{end}.csv", "text/csv",
                           disabled=not rows, key="acc_dl")


def settings_panel(conn, tid: int, me: dict, today: date) -> None:
    p = CT.policy(conn, tid)
    is_gm = me["role"] == "總經理"
    st.markdown("**審查補強規則**（防拆單、成本表效期、收款風險）")
    rv = p.get("cost_reviewed_on")
    if not rv:
        st.warning("成本表尚未登記確認日。")
    else:
        age = (today - date.fromisoformat(rv)).days
        (st.error if age > int(p["cost_valid_days"]) else st.caption)(
            f"成本表最後確認：{rv}（{p.get('cost_reviewed_by') or ''}），距今 {age} 天，效期 {p['cost_valid_days']} 天")
    if st.button("我已核對成本表單價，登記今天為確認日", disabled=me["role"] not in CT.MANAGER_ROLES, key="ct_rv"):
        CT.mark_cost_reviewed(conn, tid, me["name"], today)
        _flash("已登記成本表確認日")
    with st.form("ct_set", border=True):
        c1, c2, c3 = st.columns(3)
        win = c1.number_input("防拆單累計期間（天）", 1, 3650, int(p["split_window_days"]), disabled=not is_gm)
        cv = c2.number_input("成本表效期（天）", 1, 3650, int(p["cost_valid_days"]), disabled=not is_gm)
        od = c3.number_input("逾期幾天送總經理", 1, 3650, int(p["overdue_gm_days"]), disabled=not is_gm)
        names = [r[0] for r in conn.execute("SELECT DISTINCT company_name FROM cases WHERE tenant_id=? ORDER BY 1", (tid,))]
        df = pd.DataFrame([{"客戶": n, "信用額度（含稅）": p["credit_limits"].get(n)} for n in names]
                          + [{"客戶": k, "信用額度（含稅）": v} for k, v in p["credit_limits"].items() if k not in names])
        df["信用額度（含稅）"] = [int(v) if v not in (None, "") and pd.notna(v) else 0 for v in df["信用額度（含稅）"]]   # 0＝不設
        ed = st.data_editor(df, hide_index=True, width="stretch", disabled=not is_gm or ["客戶"], key="ct_credit",
                            column_config={"信用額度（含稅）": st.column_config.NumberColumn(
                                min_value=0, step=10000, format="localized", help="0＝不設額度")})
        if st.form_submit_button("儲存", type="primary", disabled=not is_gm):
            lim = {r["客戶"]: int(r["信用額度（含稅）"]) for _, r in ed.iterrows()
                   if pd.notna(r["信用額度（含稅）"]) and int(r["信用額度（含稅）"]) > 0}
            try:
                CT.set_policy(conn, tid, {"split_window_days": win, "cost_valid_days": cv, "overdue_gm_days": od,
                                          "credit_limits": lim}, me["name"])
                _flash("已更新審查補強規則；之後建立的報價版本套用")
            except CaseError as e:
                st.error(str(e))
    if not is_gm:
        st.caption("規則由總經理調整；成本表確認可由業務主管登記。")
