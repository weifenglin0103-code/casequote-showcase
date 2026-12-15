"""測試資料中心畫面：主管（只看本公司）與平台管理者（全部公司）共用。"""
from __future__ import annotations

import pandas as pd
import streamlit as st

from . import datascope as DS
from .cases import CaseError


def reason_input(key: str) -> str:
    """常用原因＋自訂；全空白時回傳空字串，按鈕會停用（A4-02）。"""
    pick = st.selectbox("原因（必填）", ["請選擇…", *DS.REASONS, "其他（自行填寫）"], key=f"{key}_rs")
    if pick == "其他（自行填寫）":
        return (st.text_input("自訂原因", key=f"{key}_rc") or "").strip()
    return "" if pick == "請選擇…" else pick


def requests_box(conn, tenant_id: int, me: dict, key: str, flash: str = "_flash") -> None:
    """主管確認或駁回業務的分類申請（M6-02）。"""
    pend = DS.requests(conn, tenant_id, "待確認")
    st.markdown(f"**待確認的分類申請**（{len(pend)}）")
    if not pend:
        st.caption("沒有待確認的申請。")
    for r in pend:
        with st.container(border=True):
            st.markdown(f"{r['case_no']} {r['company_name']}：{r['from_class']} → **{r['to_class']}**　"
                        f":gray[{r['requested_by']} 申請，{r['created_at'][:16]} UTC]  \n原因：{r['reason']}")
            note = st.text_input("回覆（駁回必填）", key=f"{key}_n_{r['id']}")
            a, b = st.columns(2)
            for col, ok, label in ((a, True, "核准並分類"), (b, False, "駁回")):
                if col.button(label, key=f"{key}_{'y' if ok else 'n'}_{r['id']}", type="primary" if ok else "secondary"):
                    try:
                        DS.decide(conn, tenant_id, r["id"], ok, me["name"], me["role"], note)
                        st.session_state[flash] = f"已{'核准' if ok else '駁回'} {r['requested_by']} 的申請"
                        st.rerun()
                    except CaseError as e:
                        st.error(str(e))


def panel(conn, actor: str, tenant_id=None, key: str = "ds", flash: str = "_flash", cfg=None, today=None) -> None:
    rows = DS.listing(conn, tenant_id)
    sus = [r for r in rows if r["狀態"].startswith("疑似")]
    non = [r for r in rows if r["目前分類"] != "正式"]
    c1, c2, c3 = st.columns(3)
    c1.metric("案件", len(rows), border=True)
    c2.metric("測試／展示（已排除）", len(non), f"NT$ {sum(r['報價金額'] for r in non):,}", delta_color="off", border=True)
    c3.metric("疑似測試・待確認", len(sus), border=True, help="名稱像測試但未分類，仍計入正式統計")
    flt = st.segmented_control("顯示", ["疑似待確認", "測試／展示", "全部"], default="疑似待確認" if sus else "全部",
                               key=f"{key}_f") or "全部"
    shown = sus if flt == "疑似待確認" else non if flt == "測試／展示" else rows
    if not shown:
        st.caption("沒有符合的案件。")
    else:
        st.dataframe(pd.DataFrame(shown).drop(columns=["id", "tenant_id"]), hide_index=True, width="stretch")
        pick = st.multiselect("要分類的案件", shown, format_func=lambda r: f"{r['公司']} {r['案號']} {r['客戶']}",
                              key=f"{key}_p")
        a, b = st.columns([1, 2])
        to = a.radio("改為", DS.CLASSES, index=2, horizontal=True, key=f"{key}_to")
        with b:
            why = reason_input(key)
        if pick:
            pv = DS.preview(conn, [r["id"] for r in pick], to)
            st.info(f"預覽：{pv['件數']} 件改為「{to}」；移出正式統計 {pv['移出正式統計']} 件、移入 {pv['移入正式統計']} 件，"
                    f"影響報價金額 NT$ {pv['影響報價金額']:,}。業績、預估成交、週報與風險會依新分類重算。")
            if cfg is not None and today is not None:       # 分類前後完整比較（M6-01、A4-01）
                imp = DS.impact(conn, cfg, [r["id"] for r in pick], to, today, tenant_id=tenant_id)
                st.dataframe(pd.DataFrame([{k: v for k, v in r.items() if not k.startswith("_")} for r in imp]),
                             hide_index=True, width="stretch")
                st.caption("只計本公司正式案件，不含其他企業；畫面為預覽，按「確認分類」前不會寫入。")
        if not why:
            st.caption("請先選擇或填寫原因，才能送出。")
        if st.button("確認分類", key=f"{key}_go", type="primary", disabled=not pick or not why):
            try:
                b_ = DS.classify(conn, [r["id"] for r in pick], to, actor, why, tenant_id=tenant_id)
                st.session_state[flash] = f"已分類 {len(pick)} 件（批次 {b_}，可在下方復原）"
                st.rerun()
            except CaseError as e:
                st.error(str(e))
    hist = DS.batches(conn, tenant_id)
    if hist:
        st.markdown("**分類紀錄**（可整批復原）")
        st.dataframe(pd.DataFrame(hist), hide_index=True, width="stretch")
        live = [h for h in hist if h["狀態"] == "可復原"]
        if live:
            x, y = st.columns([3, 1], vertical_alignment="bottom")
            bt = x.selectbox("復原批次", live, format_func=lambda h: f"{h['批次']} {h['時間']} {h['改為']} {h['件數']} 件",
                             key=f"{key}_ub")
            if y.button("復原", key=f"{key}_u"):
                n = DS.undo(conn, bt["批次"], actor)
                st.session_state[flash] = f"已復原 {n} 件的分類"
                st.rerun()
