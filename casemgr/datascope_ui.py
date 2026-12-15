"""測試資料中心畫面：主管（只看本公司）與平台管理者（全部公司）共用。"""
from __future__ import annotations

import pandas as pd
import streamlit as st

from . import datascope as DS
from .cases import CaseError


def panel(conn, actor: str, tenant_id=None, key: str = "ds", flash: str = "_flash") -> None:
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
        why = b.text_input("原因（必填）", key=f"{key}_why", placeholder="例如：驗收報價核准流程用的測試案")
        if pick:
            pv = DS.preview(conn, [r["id"] for r in pick], to)
            st.info(f"預覽：{pv['件數']} 件改為「{to}」；移出正式統計 {pv['移出正式統計']} 件、移入 {pv['移入正式統計']} 件，"
                    f"影響報價金額 NT$ {pv['影響報價金額']:,}。業績、預估成交、週報與風險會依新分類重算。")
        if st.button("確認分類", key=f"{key}_go", type="primary", disabled=not pick):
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
        live = [h for h in hist if h["狀態"] == "有效"]
        if live:
            x, y = st.columns([3, 1], vertical_alignment="bottom")
            bt = x.selectbox("復原批次", live, format_func=lambda h: f"{h['批次']} {h['時間']} {h['改為']} {h['件數']} 件",
                             key=f"{key}_ub")
            if y.button("復原", key=f"{key}_u"):
                n = DS.undo(conn, bt["批次"], actor)
                st.session_state[flash] = f"已復原 {n} 件的分類"
                st.rerun()
