"""業務主管與總經理的管理頁：經營總覽、風險與交辦、團隊、財務收款、每週會議週報、管理中心。"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st

from . import assignments as AS
from . import management as M
from . import team as TM
from . import todo_ui as TU
from . import workdate as WD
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
    """依動作直接開到對應操作區：案件頁的分工或交辦區、需求確認頁、核准頁。"""
    if row.get("定位"):
        st.session_state["case_focus"] = row["定位"]
        if row["定位"] == "交辦" and row.get("case_id"):    # 帶入交辦草稿（M4-12）
            st.session_state["assign_prefill"] = {"case_id": row["case_id"], "title": "", "detail": row.get("原因", ""),
                                                  "類型": row.get("類型", ""), "嚴重度": row.get("嚴重度", 2),
                                                  "金額意義": row.get("金額意義", "")}
    if row.get("case_id"):
        TU.remember_return(back, None, row["case_id"])
        if row.get("處理頁") and row["處理頁"] != "案件頁":
            st.session_state["focus_case"] = row["case_id"]
            for k in ("rq", "dg", "qt", "cp"):
                st.session_state.pop(k, None)
            st.session_state["workspace_page"] = row["處理頁"]
        else:
            TU.open_case(row["case_id"], "總覽", back)
    elif row.get("處理頁"):
        st.session_state["workspace_page"] = row["處理頁"]


def _meeting_credibility(conn, cfg, tid, today, fs):
    """例會可信度（G6-02）與納入／排除疑似測試案的比較（G6-01、M6-06）。"""
    from datetime import datetime, timezone

    from . import admin_ops as AO
    from . import datascope as DS
    sus = [r["id"] for r in DS.listing(conn, tid) if r["狀態"].startswith("疑似")]
    sus_amt = sum(r["報價金額"] for r in DS.listing(conn, tid) if r["id"] in sus)
    st.caption(f"可信度：{fs['涵蓋']}，可納入期間預測 {fs['可納入期間預測占比']}｜疑似測試未分類 {len(sus)} 件"
               f"（報價 {money(sus_amt)}）｜基準日 {today}｜更新 {AO.local_time(datetime.now(timezone.utc))}")
    if sus:
        with DS.scenario(out_ids=sus):
            fs2 = M.forecast_state(M.expected_won(conn, cfg, tid, today))
        st.caption(f"若排除疑似測試案：預估成交 {fs2['顯示']}（{fs2['涵蓋']}）。分類確認前，請以兩個數字並看。")


def _decision_tracking(conn, tid, me, today):
    """決策成果追蹤（G3-14）：決策、執行人、預期成果，結案時填實際成果與後續改善。"""
    log = M.decisions_log(conn, tid)
    with st.expander(f"決策追蹤 · 追蹤中 {sum(d['狀態'] == '追蹤中' for d in log)}"):
        if log:
            st.dataframe(pd.DataFrame(log).drop(columns=["id"]), width="stretch", hide_index=True)
        c1, c2, c3 = st.columns(3)
        t = c1.text_input("決策", key="dc_t", placeholder="例如：晨熙旅行社改由陳郁婷主談")
        o = c2.selectbox("執行人", _sales_names(conn, tid) + [me["name"]], key="dc_o")
        e = c3.text_input("預期成果", key="dc_e", placeholder="例如：10/20 前取得預算")
        if st.button("記錄決策", key="dc_go"):
            try:
                M.add_decision(conn, tid, t, o, e, me["name"], me["role"])
                st.rerun()
            except CaseError as err:
                st.error(str(err))
        open_d = [d for d in log if d["狀態"] == "追蹤中"]
        if open_d:
            d1, d2, d3, d4 = st.columns([2, 2, 2, 1], vertical_alignment="bottom")
            pick = d1.selectbox("結案的決策", open_d, format_func=lambda d: d["決策"][:20], key="dc_pick")
            act = d2.text_input("實際成果", key="dc_a")
            fu = d3.text_input("後續改善", key="dc_f")
            if d4.button("結案", key="dc_close"):
                try:
                    M.close_decision(conn, tid, pick["id"], act, fu, me["name"])
                    st.rerun()
                except CaseError as err:
                    st.error(str(err))


# ---------- 經營總覽 ----------
def decisions(conn, cfg, tid, me, today, key: str, limit: int = 12, back: str = "經營總覽"):
    raw = M.decision_list(conn, cfg, tid, me, today)
    items = M.merge_by_case(raw)          # 同案合併（M4-06、G4-13），保留各個原因
    is_gm = me["role"] == "總經理"
    tiers = list(M.GM_TIERS) if is_gm else ["待我核准", "待我處理"]
    top = ("待我核准", "重大異常", "待我處理")
    counts = {t: sum(d["層級"] == t for d in items) for t in tiers}
    cs = M.count_summary(raw)
    st.subheader("需要決策")
    st.caption("｜".join(f"{t} {counts[t]}" for t in tiers)
               + f"　共 {cs['事項筆數']} 筆事項、涉及 {cs['案件數']} 件案件（同案已合併）"
               + f"｜逾期依工作基準日 {today}" + ("（展示模擬日期）" if today != WD.real_today() else "（今天）"))
    if not items:
        st.success("目前沒有需要決策的事項。")
        return
    from . import app_settings as _AS        # 排序方式（M5-02）：記住每位主管的選擇
    _pref_key = f"decision_sort:{me['name']}"
    _opts = ["嚴重度", "金額", "逾期天數", "期限"]
    _saved = _AS.get(conn, _pref_key, tid) or "嚴重度"
    _sort = st.segmented_control("排序", _opts, default=_saved if _saved in _opts else "嚴重度", key=f"{key}_sort") or _saved
    st.caption("排序依據：嚴重度＝風險等級（重大異常 3、需處理 2、關注 1）；金額＝報價、客戶預算或影響金額中最大者；"
               "逾期天數＝工作基準日減期限；期限＝最早到期在前。同分時依原本的嚴重度順序。")     # M6-05
    if _sort != _saved:
        _AS.put(conn, _pref_key, _sort, me["name"], tid)
        conn.commit()

    def _od(d):
        try:
            return max(0, (today - date.fromisoformat(str(d.get("期限"))[:10])).days)
        except ValueError:
            return 0
    if _sort == "金額":
        items.sort(key=lambda d: -(d.get("金額") or 0))
    elif _sort == "逾期天數":
        items.sort(key=lambda d: -_od(d))
    elif _sort == "期限":
        items.sort(key=lambda d: str(d.get("期限") or "9999"))
    shown = 0
    for tier in tiers:
        rows = [d for d in items if d["層級"] == tier]
        if not rows:
            continue
        with st.expander(f"{tier} · {len(rows)}", expanded=tier in top):
            if tier == "主管處理中":
                st.caption("一般分派、來信查核由業務主管處理，這裡只供追蹤；逾期且達重大門檻的才會升到「重大異常」。")
            if tier == "重大異常":
                st.caption("先看影響程度，再依金額與期限排序；每項可選要求查核、交辦主管或持續追蹤。")
            for i, d in enumerate(rows):
                if shown >= limit and tier not in top:
                    st.caption(f"另有 {len(rows) - i} 項，請到「風險與交辦」查看。")
                    break
                shown += 1
                with st.container(border=True):
                    a, b = st.columns([5, 1], vertical_alignment="center")
                    tone = "red" if d["嚴重度"] >= 3 else "orange"
                    a.markdown(f":{tone}-badge[{safe_text(d['類型'])}] **{safe_text(d['客戶'])}** :gray[{safe_text(d['案號'])}]　"
                               f"{safe_text(d['原因'])}  \n:gray["
                               + (f"{d.get('金額意義') or '金額'} {money(d['金額'])}" if d['金額'] else
                                  "影響金額：尚未評估（查核或交辦回報後補上）")     # G6-04：不顯示 0 元
                               +
                               f"｜期限 {d['期限'] or '未設定'}｜負責主管 {safe_text(d['負責主管'])}｜{safe_text(d['建議行動'])}]")
                    if d["追蹤"]:
                        a.caption(f"追蹤中：{safe_text(d['追蹤'])}")
                    if d["歷程"]:
                        a.caption(f"主管處理歷程：{safe_text(d['歷程'])}")
                    esc = d.get("升級")
                    if esc:
                        a.caption(f"升級門檻：{esc['門檻']}｜已符合：{esc['已符合']}｜尚缺：{esc['尚缺']}｜上次處理：{safe_text(esc['上次處理'])}")
                    row = dict(d)
                    if is_gm and tier not in ("待我核准", "重大異常"):   # 總經理對日常事項預設查看進度（G3-01）
                        row.update(動作="查看進度", 處理頁="案件頁", 定位="進度")
                    elif d["關聯交辦數"] and row.get("定位") == "交辦":   # 已有交辦就不再新建，改看追蹤（G3-05）
                        row["動作"] = f"查看交辦（{d['關聯交辦數']}）"
                    b.button(row["動作"], key=f"{key}_{tier}_{i}", type="primary", width="stretch", on_click=_open,
                             args=(row, back))
                    if d.get("決策選項") and d.get("case_id"):
                        _gm_options(conn, tid, me, today, d, f"{key}_{tier}_{i}")


def _forecast_panels(conn, cfg, tid, me, today):
    """預測完整度、高價值跟進安排率、報價漏斗、交辦成效與重大風險金額（G4-10～G4-12、G4-14、G4-15、G4-17）。"""
    fc = M.forecast_completeness(conn, cfg, tid, today)
    fr = M.followup_rate(conn, cfg, tid, today)
    ae = M.assignment_effect(conn, tid, today)
    from . import datascope as DS
    _ok = DS.real_ids(conn, tid)      # 重大風險金額只算正式案件（測試／展示另列，S5／G6-01）
    _sev = [d for d in M.decision_list(conn, cfg, tid, me, today) if d["嚴重度"] >= 3]
    ra = M.risk_amount([d for d in _sev if not d.get("case_id") or d["case_id"] in _ok])
    _ex = M.risk_amount([d for d in _sev if d.get("case_id") and d["case_id"] not in _ok])
    c = st.columns(4)
    c[0].metric("預測完整度", "—" if fc["完整度%"] is None else f"{fc['完整度%']}%",
                f"缺報價 {fc['缺報價']}｜缺成交日 {fc['缺預計成交日']}｜缺機率依據 {fc['缺機率依據']}（共 {fc['進行中']} 件）",
                delta_color="off", border=True)
    c[1].metric("高價值跟進安排率", "—" if fr["占比%"] is None else f"{fr['占比%']}%",
                f"{fr['已排跟進']}／{fr['高價值案件']} 件（門檻 {money(fr['門檻'])}）", delta_color="off", border=True)
    if ae["狀態"] == "可計算":
        c[2].metric("交辦完成率", f"{ae['完成率%']}%",
                    f"逾期率 {ae['逾期率%']}%｜平均回報 "
                    f"{ae['平均回報天數'] if ae['平均回報天數'] is not None else '尚無回報'} 天（{ae['期間']}）",
                    delta_color="off", border=True)
    else:       # 無法計算時不顯示空白百分比，改給原因與入口（G6-09）
        c[2].metric("交辦成效", ae["狀態"], delta=None, border=True)
        c[2].button("前往建立交辦", key="ae_go", type="tertiary",
                    on_click=lambda: st.session_state.update(workspace_page="風險與交辦"))
    c[3].metric("重大風險涉及金額", money(ra["去重金額"]),
                f"{ra['案件數']} 件，同案只算一次（未去重 {money(ra['未去重加總'])}）", delta_color="off", border=True,
                help="不是實際損失：金額性質不同，依下方拆分閱讀")
    if ra["性質"] or ra["尚未評估"]:
        st.caption("風險金額拆分：" + "｜".join(f"{k} {money(v)}" for k, v in ra["性質"].items())
                   + (f"｜尚未評估金額 {ra['尚未評估']} 件" if ra["尚未評估"] else "")
                   + "　（商機預算不等於成交或損失金額）"
                   + (f"｜已排除測試／展示案件 {money(_ex['去重金額'])}" if _ex["去重金額"] else ""))
    fs = M.forecast_state(M.expected_won(conn, cfg, tid, today))
    st.caption(f"可估算金額占比 {fs['可估算金額占比']}（{fs['可估']}／{fs['總件數']} 件）｜可納入期間預測占比 "
               f"{fs['可納入期間預測占比']}　ⓘ {fs['公式']}")
    with st.expander("報價漏斗、缺漏案件與交辦成效明細"):
        st.markdown("**報價漏斗**（每案取最新一版，金額含稅）")
        st.dataframe(pd.DataFrame(M.quote_funnel(conn, tid)), width="stretch", hide_index=True)
        if ra["依據"]:
            st.caption("風險金額依據：" + "；".join(f"{k} {money(v)}" for k, v in ra["依據"].items()))
        if fc["缺漏案件"]:
            st.markdown("**預測缺漏案件**")
            st.dataframe(pd.DataFrame(fc["缺漏案件"]).drop(columns=["case_id"]), width="stretch", hide_index=True)
        if fr["未排"]:
            st.markdown("**高價值但未排跟進**")
            st.dataframe(pd.DataFrame(fr["未排"]).drop(columns=["case_id"]), width="stretch", hide_index=True)
        if ae["負責人"]:
            st.markdown("**交辦成效（各負責人）**")
            st.dataframe(pd.DataFrame(ae["負責人"]), width="stretch", hide_index=True)


def _todo_reconcile(conn, cfg, tid, today, key):
    """待辦對帳（G7-05、M7-01）：團隊表只算業務本人可執行的待辦；主管、等企業管理者與未分派的事項逐筆列出。"""
    rc = TM.todo_reconcile(conn, cfg, tid, today)
    st.caption("待辦對帳：" + rc["說明"] + "。團隊表的「待辦」只算業務本人可執行，「等待他人」另計。")
    with st.expander(f"待辦逐筆對帳（{rc['全部']} 筆，依當前責任）"):
        pick = st.segmented_control("當前責任", ["全部", *TM.RESP_TYPES], default="全部", key=key) or "全部"
        rows = [r for r in rc["明細"] if pick == "全部" or r["當前責任"] == pick]
        if rows:
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
        else:
            st.caption("沒有這類待辦。")


def _gm_options(conn, tid, me, today, d, key):
    """重大案件的決策選項（G4-03）：要求查核、交辦主管、持續追蹤；都會留下紀錄。"""
    c = st.columns(3)
    mgr = d.get("負責主管") or ""
    due = today + timedelta(days=2)
    if c[0].button("要求查核", key=f"{key}_chk", width="stretch"):
        try:
            AS.create(conn, tid, d["case_id"], "交辦", f"查核：{d['原因'][:80]}", mgr, due, me["name"], me["role"],
                      detail=AS.draft_text(d, due)["detail"], today=today)
            st.session_state["_flash"] = f"已要求 {mgr} 查核，期限 {due}"
            st.rerun()
        except CaseError as e:
            st.error(str(e))
    if c[1].button("交辦主管", key=f"{key}_asg", width="stretch"):
        try:
            dt = AS.draft_text(d, due)
            AS.create(conn, tid, d["case_id"], "交辦", dt["title"], mgr, due, me["name"], me["role"], detail=dt["detail"],
                      impact=d.get("金額") or None, today=today)
            st.session_state["_flash"] = f"已交辦 {mgr}，期限 {due}"
            st.rerun()
        except CaseError as e:
            st.error(str(e))
    if c[2].button("持續追蹤", key=f"{key}_trk", width="stretch"):
        try:
            M.add_decision(conn, tid, f"持續追蹤 {d['案號']} {d['客戶']}：{d['類型']}", mgr or me["name"],
                           "下次例會回報進度", me["name"], me["role"])
            st.session_state["_flash"] = "已列入決策追蹤"
            st.rerun()
        except CaseError as e:
            st.error(str(e))


def kpi_panel(conn, cfg, tid, me, today, owner: str | None = None):
    ov = M.overview(conn, cfg, tid, today, owner)
    st.caption(f"期間：{ov['期間']}｜範圍：{ov['範圍']}｜成交依簽約日歸月，金額為最新已核准／已寄出報價含稅")
    if ov["資料範圍"]:
        (st.warning if "含測試" in ov["資料範圍"] else st.caption)(ov["資料範圍"])
    c = st.columns(4)
    wp = ov["工作日進度"]
    c[0].metric("本月成交", money(ov["成交金額"]), f"{ov['成交件數']} 件｜上月同期 {money(ov['上月同期'])}",
                delta_color="off", border=True)
    c[1].metric("目標達成率", "未設定目標" if ov["達成率"] is None else f"{ov['達成率']}%",
                (f"工作日已過 {wp['已過']}／{wp['總數']}（{wp['比例']}%）"
                 + ("" if ov["目標"] is None else f"｜目標 {money(ov['目標'])}｜差 {money(ov['目標差額'])}")
                 + f"｜剩 {ov['剩餘工作日']} 工作日"), delta_color="off", border=True)
    if ov["目標"] is None and me["role"] in ("業務主管", "總經理"):    # 未設定不顯示為 0%（G3-09）
        c[1].button("前往設定目標", key=f"kpi_tg_{owner or 'all'}", type="tertiary", icon=":material/flag:",
                    on_click=lambda: st.session_state.update(workspace_page="管理中心"))
    c[2].metric("預估毛利率", ov["毛利狀態"] or (f"{ov['毛利率']}%" if ov["毛利率"] is not None else "暫無資料"),
                "" if ov["毛利狀態"] else f"毛利 {money(ov['毛利'])}"
                + (f"｜{len(ov['毛利資料不全'])} 件資料不全" if ov["毛利資料不全"] else ""),
                delta_color="off", border=True)
    cov = ov["預估涵蓋"]
    c[3].metric("預估成交", ov["預估狀態"] or money(ov["預估成交"]["合計"]),
                f"可估 {cov['可估']}／{cov['總件數']} 件（涵蓋 {cov['比例'] if cov['比例'] is not None else '—'}%）"
                f"｜有效報價 {money(ov['有效報價金額'])}", delta_color="off", border=True)
    if ov["預估成交"]["明細"] or ov["有效報價"]:     # 兩個指標的納入範圍（M4-05）
        st.caption("口徑對照：" + ov["口徑對照"])
    if ov["預估狀態"] == "無法估算":
        st.warning(f"預估成交無法估算：{cov['總件數']} 件進行中案件都還沒有報價。補上報價後才會計入（明細見下方「預估成交」）。")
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


def overview_page(conn, cfg, tid, me, today, gemini_key: str = "", gemini_model: str = ""):
    from . import insights as IN
    from . import workhub as W
    from . import workhub_ui as WU
    scope_caption(me, None)
    try:                     # 每日預測快照，日後對照預測偏差（G7-18）；失敗不影響畫面
        W.snapshot_forecast(conn, cfg, tid, today)
    except Exception:  # noqa: BLE001
        pass
    is_gm = me["role"] == "總經理"
    m1, m2 = st.columns(2)
    meeting = m1.toggle("經營例會模式", key="ov_meeting", help="放大管理指標、隱藏操作按鈕，會後追蹤清單保留在下方")  # G3-19
    project = m2.toggle("投影模式", key="ov_project", help="隱藏側欄與非會議功能，放大主要數值並全螢幕呈現圖表")   # G7-17
    if project:
        WU.projection(conn, cfg, tid, me, today)
        return
    if meeting:
        ov = M.overview(conn, cfg, tid, today)
        fs = M.forecast_state(ov["預估成交"])
        st.markdown(f"## 本月成交 {money(ov['成交金額'])}｜{ov['成交件數']} 件")
        st.markdown(f"## 達成率 {'未設定目標' if ov['達成率'] is None else str(ov['達成率']) + '%'}｜預估成交 {fs['顯示']}（{fs['涵蓋']}）")
        _meeting_credibility(conn, cfg, tid, today, fs)
        items = M.decision_list(conn, cfg, tid, me, today)
        st.markdown(f"### 待決策 {sum(d['層級'] in ('重大異常', '待我核准') for d in items)} 件、"
                    f"風險訊號 {len(M.risk_signals(conn, cfg, tid, today))} 筆")
        _decision_tracking(conn, tid, me, today)
        return

    def _health():
        st.subheader("經營健康度")
        h = IN.health(conn, cfg, tid, today)
        st.caption(("綜合 " + str(h["綜合"]) + " 分｜" if h["綜合"] is not None else "") + h["說明"])
        st.dataframe(pd.DataFrame(h["構面"]), width="stretch", hide_index=True)
        fixes = {"業績進度": ("設定本月目標", "管理中心"), "毛利": ("補齊報價與成本", "報價試算"),
                 "回款": ("建立收款排程", "財務收款"), "預測可靠度": ("為進行中案件建立報價", "報價試算")}
        gaps = [d for d in h["構面"] if d["狀態"] == "資料不足" and d["構面"] in fixes]
        if gaps:      # 缺漏明細與修正入口（G3-08）
            st.caption("無法給綜合分數，缺少：" + "；".join(f"{d['構面']}（{d['依據']}）" for d in gaps))
            with st.container(horizontal=True):
                for d in gaps:
                    label, page = fixes[d["構面"]]
                    st.button(label, key=f"hfix_{d['構面']}", on_click=lambda p=page: st.session_state.update(workspace_page=p))

    def _future():
        st.subheader("未來 7／30／90 天")
        st.caption("成交預測只計有預計成交日且有報價的案件（金額 × 成交機率）；收款為到期未收款項。"
                   "無法估算時寫明缺少的資料，不以 0 元表示。")
        st.dataframe(pd.DataFrame(IN.forecast(conn, cfg, tid, today)), width="stretch", hide_index=True)
        with st.expander("情境比較（保守／基準／樂觀）"):        # G3-17、G7-07、G7-12
            WU.scenario_chart(conn, cfg, tid, today)

    def _quality():
        st.subheader("資料完整度")                                # G7-13
        WU.completeness(conn, cfg, tid, today)
        dq = M.data_quality(conn, cfg, tid, today)
        with st.expander(f"資料可信度 · {len(dq)} 件缺資料"):     # G3-15
            st.caption("缺報價、成本、正式負責人、下次跟進或收款排程的案件；補齊後預測與毛利才可信。")
            for i, r in enumerate(dq):
                a_, b_ = st.columns([5, 1], vertical_alignment="center")
                a_.caption(f"{safe_text(r['案號'])} {safe_text(r['客戶'])}：缺 {r['缺少']}")
                b_.button("開啟", key=f"dq_{i}", on_click=TU.open_case, args=(r["case_id"], "總覽", "經營總覽"))

    def _customers():
        with st.expander("客戶流失風險與獲利"):
            st.caption("風險依成交機率低於 30% 或有逾期待辦；獲利只計有成本資料的成交案件，供主管覆核。")
            st.dataframe(pd.DataFrame(IN.customers(conn, cfg, tid, today)), width="stretch", hide_index=True)
        if gemini_key:
            if st.button("AI 經營建議", icon=":material/auto_awesome:"):
                try:
                    with st.spinner("產生中…"):
                        st.session_state["ov_ai"] = IN.ai_business(conn, cfg, tid, today, gemini_key, gemini_model)
                except Exception as e:  # noqa: BLE001
                    st.error(f"AI 經營建議失敗：{type(e).__name__}")
            if st.session_state.get("ov_ai"):
                with st.container(border=True):
                    st.markdown("**AI 經營建議（草稿：事實／推估／建議，數字都來自上方表格；不會執行任何動作）**")
                    st.text(st.session_state["ov_ai"])

    def _team():
        st.subheader("團隊負荷")
        st.dataframe(pd.DataFrame(TM.workload(conn, cfg, tid, today)), width="stretch", hide_index=True)
        _todo_reconcile(conn, cfg, tid, today, "ov_rc")

    def _board():
        st.subheader("高價值商機看板")                           # M7-15
        WU.opportunity_board(conn, cfg, tid, today)

    def _ai_gm():
        from . import ai_insights as AIN
        from . import ai_ui
        ai_ui.panel(conn, tid, me["name"], "ai_gm", [            # G4-18～20、G7-18～20
            ("預測可靠度", lambda: AIN.forecast_facts(conn, cfg, tid, today)),
            ("預測偏差", lambda: W.bias_facts(conn, tid, today)),
            ("風險預警", lambda: W.risk_facts(conn, cfg, tid, today)),
            ("商機流失", lambda: AIN.lost_facts(conn, tid, today)),
            ("決策成效", lambda: W.decision_effect_facts(conn, cfg, tid, today))], title="AI 經營分析")

    def _mgr_table():
        st.subheader("主管責任表")                                # G7-14
        WU.manager_table(conn, tid, today)

    def _anomaly():
        st.subheader("重大異常面板")                              # G7-15
        WU.anomaly_panel(conn, cfg, tid, me, today)

    sections = {"需要決策": lambda: decisions(conn, cfg, tid, me, today, "ov"),
                "業績與獲利": lambda: (st.subheader("業績與獲利"), kpi_panel(conn, cfg, tid, me, today),
                                    _forecast_panels(conn, cfg, tid, me, today)),
                "經營健康度": _health, "未來預測與情境": _future, "資料完整度": _quality}
    if is_gm:
        sections.update({"重大異常面板": _anomaly, "主管責任表": _mgr_table})
    sections.update({"決策追蹤": lambda: _decision_tracking(conn, tid, me, today), "客戶與 AI 建議": _customers,
                     "高價值商機看板": _board, "團隊負荷": _team})
    if is_gm:
        sections["AI 經營分析"] = _ai_gm
    # 個人化儀表板（M7-17、G7-11）：每位登入者各自的區塊順序與顯示，可還原預設
    WU.render_sections(conn, tid, me["name"], "layout_overview", sections)


# ---------- 風險與交辦 ----------
def _new_assignment(conn, tid, me, today, key, case_id=None, kind="交辦", title="", impact=None):
    """建立交辦／要求回報：帶入案號、負責人、督導重點與期限，送出前先預覽（M3-11）。"""
    pre = st.session_state.get("assign_prefill") or {}
    if case_id is not None and pre.get("case_id") == case_id:
        title = title or pre.get("title", "")
    cases = [dict(r) for r in conn.execute("SELECT id, case_no, company_name, owner FROM cases WHERE tenant_id=?"
                                           " ORDER BY case_no", (tid,))]
    if case_id is None:
        pick = st.selectbox("案件", cases, format_func=lambda r: f"{r['case_no']} {r['company_name']}", key=f"{key}_c")
    else:
        pick = next(c for c in cases if c["id"] == case_id)
    k = st.radio("類型", AS.KINDS, index=AS.KINDS.index(kind), horizontal=True, key=f"{key}_k")
    # 同案未結工作（M4-11）：先列出，可直接補充既有交辦，不另開一筆
    existing = AS.open_for_case(conn, tid, pick["id"]) if pick else []
    if existing:
        with st.container(border=True):
            st.markdown(f"**這個案件已有 {len(existing)} 筆未結工作**")
            for e in existing:
                st.caption(f"#{e['id']} {e['kind']}・{e['status']}「{safe_text(e['title'])}」"
                           f"｜{safe_text(e['owner'])}｜期限 {e['due_on']}")
            ex = st.selectbox("補充到既有交辦", existing, format_func=lambda e: f"#{e['id']} {e['title'][:20]}",
                              key=f"{key}_ex")
            ex_note = st.text_input("補充內容", key=f"{key}_exn")
            ex_due = st.date_input("同時調整期限（選填）", value=None, min_value=today, key=f"{key}_exd")
            if st.button("補充既有交辦", key=f"{key}_exgo"):
                try:
                    AS.amend(conn, tid, ex["id"], me["name"], me["role"], ex_note, ex_due)
                    st.session_state.pop("assign_prefill", None)
                    st.session_state["_flash"] = f"已補充交辦 #{ex['id']}"
                    st.rerun()
                except CaseError as e:
                    st.error(str(e))
            st.caption("確定要另開新交辦，再填下方表單。")
    sev = int(pre.get("嚴重度") or (3 if pre else 2))
    choices = AS.due_choices(today, sev)                 # 依急迫程度提供期限選項（M4-10）
    c1, c2 = st.columns(2)
    pick_due = c1.radio("期限", [c[0] for c in choices] + ["自訂日期"], horizontal=True, key=f"{key}_dq")
    due = (c2.date_input("自訂期限", value=today + timedelta(days=3), min_value=today, key=f"{key}_due")
           if pick_due == "自訂日期" else dict(choices)[pick_due])
    draft = AS.draft_text({"類型": pre.get("類型", ""), "原因": pre.get("detail", ""), "金額": impact,
                           "金額意義": pre.get("金額意義", "")}, due) if pre.get("case_id") == case_id else {}
    t = st.text_input("要求", value=title or draft.get("title", ""), placeholder="例如：說明停滯原因並安排下次聯絡",
                      key=f"{key}_t")
    detail = st.text_area("工作內容、預期成果與回報期限（可修改）", value=draft.get("detail", ""), height=100, key=f"{key}_d")
    names = _sales_names(conn, tid)
    own = st.selectbox("負責人", names, index=names.index(pick["owner"]) if pick and pick["owner"] in names else 0,
                       key=f"{key}_o")
    imp = st.number_input("影響金額（風險可填）", min_value=0, value=int(impact or 0), step=10000, key=f"{key}_imp")
    if pick and (t or "").strip():
        st.caption(f"預覽：{k}給 **{safe_text(own)}**｜{safe_text(pick['case_no'])} {safe_text(pick['company_name'])}｜"
                   f"「{safe_text(t)}」｜期限 {due}" + (f"｜影響 {money(imp)}" if imp else ""))
    if st.button("送出", type="primary", key=f"{key}_go"):
        try:
            AS.create(conn, tid, pick["id"], k, t, own, due, me["name"], me["role"], detail=detail, impact=imp or None,
                      today=today)
            st.session_state.pop("assign_prefill", None)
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
            nudges = [h for h in a.get("log", []) if h["動作"] == "催辦"]
            if nudges:
                st.caption(f"已催辦 {len(nudges)} 次，最近 {nudges[-1]['時間'][:16]}")
            if can_review and a["status"] == "進行中" and st.button("催辦", key=f"{key}_ng_{a['id']}"):
                try:
                    AS.nudge(conn, tid, a["id"], me["name"], me["role"])
                    st.session_state["_flash"] = f"已催辦 {a['owner']}"
                    st.rerun()
                except CaseError as e:
                    st.error(str(e))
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
    from . import workhub_ui as WU
    WU.shortcut_bar(conn, cfg, tid, me, today, "rk_sc")         # 主管快捷列（M7-16）
    st.subheader("決策中心")                                    # M7-11
    st.caption("待核准、重大異常、待複核、待分派集中在這裡；同案多事項合併，每項原因都保留。「交辦」在側邊視窗開啟，關閉後列表位置不變。")
    WU.decision_center(conn, cfg, tid, me, today, "rk_dc")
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
    od = [a for a in rows if a["status"] == "進行中" and a["逾期天數"]]
    if od and st.button(f"催辦全部逾期交辦（{len(od)}）", key="nudge_all"):      # M3-12
        n = AS.nudge_overdue(conn, tid, today, me["name"], me["role"])
        st.session_state["_flash"] = f"已催辦 {n} 筆逾期交辦"
        st.rerun()
    iv = TM.interventions(conn, tid)
    if iv:
        with st.expander(f"越級介入紀錄 · {len(iv)}"):           # G3-13
            st.dataframe(pd.DataFrame(iv), width="stretch", hide_index=True)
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
    from . import ai_insights as AIN
    from . import ai_ui
    from . import workhub as W
    from . import workhub_ui as WU
    ai_ui.panel(conn, tid, me["name"], "ai_team", [("團隊摘要", lambda: AIN.team_facts(conn, cfg, tid, today)),
                                                   ("團隊報告", lambda: W.team_report_facts(conn, cfg, tid, today))],
                title="AI 團隊摘要與報告")                       # M7-20
    TU.flash()
    st.subheader("待辦責任分布")                                 # M7-13
    WU.responsibility_chart(conn, cfg, tid, today, "tm_rsp")
    st.subheader("工作負荷熱力圖")                               # M7-14
    WU.heatmap(conn, cfg, tid, today, "tm_hm")
    with st.expander("AI 分派建議（成交經驗、同客戶經驗、工作量、逾期）", icon=":material/auto_awesome:"):   # M7-18
        WU.assign_ai(conn, cfg, tid, me, today, "tm_aai")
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
    from . import insights as IN
    sug = IN.team_suggestions(conn, cfg, tid, today)
    st.subheader("人力平衡（規則）")
    if sug:
        st.dataframe(pd.DataFrame(sug), width="stretch", hide_index=True)
    else:
        st.caption("人力負荷不需要調整（依點數、逾期、退件規則判斷）。這不代表案件沒有風險，請看下方。")
    st.subheader("需介入的案件風險")      # 人力與案件風險分列（M5-05）
    _rs = [r for r in M.risk_signals(conn, cfg, tid, today) if r["嚴重度"] >= 2]
    if _rs:
        st.dataframe(pd.DataFrame([{"負責人": r.get("負責", ""), "案號": r.get("案號", ""),
                                    "客戶": r.get("客戶", ""), "訊號": r["訊號"], "原因": r["原因"]} for r in _rs]),
                     width="stretch", hide_index=True)
    else:
        st.caption("目前沒有需要主管介入的案件風險。")
    st.subheader("分派與交接")
    sugg = TM.suggest_owner(conn, cfg, tid, today)
    if sugg:
        st.caption(f"分派建議（規則）：{sugg['業務']}｜{sugg['依據']}。僅供參考，由主管決定。")
    _cs = [dict(r) for r in conn.execute("SELECT id, case_no, company_name FROM cases WHERE tenant_id=?"
                                         " AND stage NOT IN ('簽約','未成交') ORDER BY case_no", (tid,))]
    if _cs:
        with st.expander("比較候選負責人（多因素）"):
            cc = st.selectbox("案件", _cs, format_func=lambda r: f"{r['case_no']} {r['company_name']}", key="cand_case")
            st.dataframe(pd.DataFrame(IN.candidates(conn, cfg, tid, cc["id"], today)), width="stretch", hide_index=True)
            st.caption("排序：近 7 天可用 → 同客戶經驗 → 工作量點數 → 逾期。產業經驗以成交經驗代替（同公司同產業）。")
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
        with st.form("bill_rcpt", border=True):
            st.markdown("**登錄入帳（可分多次；退款填負數並寫原因）**")
            b = st.selectbox("款項", f["明細"], format_func=lambda r: f"#{r['id']} {r['案號']} {r['kind']} 應收 {money(r['amount'])}"
                             f"｜已收 {money(r['received_amount'] or 0)}｜未收 {money(r['amount'] - (r['received_amount'] or 0))}",
                             key="rc_b")
            c1, c2, c3 = st.columns(3)
            ramt = c1.number_input("金額", step=10000, value=0, key="rc_amt")
            rday = c2.date_input("入帳日", value=today, key="rc_day")
            rnote = c3.text_input("說明", key="rc_note")
            if st.form_submit_button("登錄入帳", type="primary"):
                try:
                    M.add_receipt(conn, tid, b["id"], int(ramt), rday, me["name"], rnote)
                    st.session_state["_flash"] = "已登錄"
                    st.rerun()
                except CaseError as e:
                    st.error(str(e))
        ag = M.aging(conn, tid, today)
        if ag:
            st.markdown("**應收帳齡**")
            st.dataframe(pd.DataFrame(ag), width="stretch", hide_index=True)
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
            c3.caption("入帳請用上方「登錄入帳」，可分多次")
            if st.form_submit_button("更新"):
                try:
                    M.update_billing(conn, tid, b["id"], me["name"], accepted_on=today if acc else None,
                                     invoiced_on=today if inv else None, invoice_no=inv)
                    st.session_state["_flash"] = "已更新"
                    st.rerun()
                except CaseError as e:
                    st.error(str(e))
        with st.form("bill_adj", border=True):
            st.markdown("**折讓或取消**（降低應收並留下原因；已收超過新應收時須先退款）")
            b2 = st.selectbox("款項", f["明細"], format_func=lambda r: f"#{r['id']} {r['案號']} {r['kind']} {money(r['amount'])}",
                              key="adj_b")
            c1, c2, c3 = st.columns(3)
            kind = c1.radio("類型", ("折讓", "取消"), horizontal=True)
            amt2 = c2.number_input("折讓金額", min_value=0, step=10000)
            why = c3.text_input("原因")
            if st.form_submit_button("確認調整"):
                try:
                    M.adjust_billing(conn, tid, b2["id"], kind, int(amt2), me["name"], why)
                    st.session_state["_flash"] = f"已{kind}"
                    st.rerun()
                except CaseError as e:
                    st.error(str(e))
        st.markdown("**合約對帳**（逐筆核對合約、排程、開票、入帳與未收餘額）")
        cids = sorted({(r["case_id"], r["案號"], r["客戶"]) for r in f["明細"]})
        pick = st.selectbox("案件", cids, format_func=lambda r: f"{r[1]} {r[2]}", key="ledger_case")
        if pick:
            lg = M.contract_ledger(conn, tid, pick[0], today)
            st.caption(f"合約 {money(lg['合約金額']) if lg['合約金額'] else '無報價'}｜排程合計 {money(lg['排程合計'])}｜"
                       f"已收 {money(lg['已收'])}｜合約未收 {money(lg['合約未收餘額']) if lg['合約未收餘額'] is not None else '—'}｜"
                       f"逾期未收 {money(lg['逾期未收'])}" + (f"｜排程與合約差 {money(lg['差異'])}" if lg["差異"] else ""))
            st.dataframe(pd.DataFrame(lg["明細"]), width="stretch", hide_index=True)
    else:
        st.info("尚未建立任何收款排程。簽約後在上方新增訂金、分期或尾款。")
    from .controls_ui import finance_extras          # 催收清單與會計匯出：沒有收款資料時也顯示
    finance_extras(conn, cfg, tid, me, today)
    st.subheader("實際毛利結算")
    stl = M.settlement(conn, tid)
    if stl:
        st.dataframe(pd.DataFrame(stl), width="stretch", hide_index=True)
        with st.form("cost_add", border=False):
            won2 = [dict(r) for r in conn.execute("SELECT id, case_no, company_name FROM cases WHERE tenant_id=? AND stage='簽約'",
                                                  (tid,))]
            cs = st.selectbox("案件", won2, format_func=lambda r: f"{r['case_no']} {r['company_name']}", key="ct_case")
            c1, c2 = st.columns(2)
            item = c1.text_input("實際成本項目", key="ct_item")
            amt = c2.number_input("金額（未稅）", min_value=0, step=10000, key="ct_amt")
            if st.form_submit_button("登錄實際成本"):
                try:
                    M.add_cost(conn, tid, cs["id"], item, int(amt), today, me["name"])
                    st.session_state["_flash"] = "已登錄實際成本"
                    st.rerun()
                except CaseError as e:
                    st.error(str(e))
    else:
        st.caption("沒有簽約案件可結算。")
    if f["實際毛利"]:
        st.markdown("**依已收款比例攤算的毛利**")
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
    c1, c2 = st.columns(2)
    brief = c1.toggle("總經理精簡版", value=me["role"] == "總經理", key="wk_brief")
    cmp_mode = c2.segmented_control("比較基準", ["上週同期", "前一等長期間"], default="上週同期", key="wk_cmp") or "上週同期"
    from . import workdate as WD
    r = W.meeting_report(conn, cfg, tid, start, end, today, cmp_mode,
                         demo_date=today if WD.is_demo(conn, cfg) else None)
    ai_key = f"wk_ai_{start}_{end}"
    if st.session_state.get(ai_key):
        r["ai_summary"] = st.session_state[ai_key]
    view = W.gm_brief(r) if brief else r
    st.caption(f"統計期間 {r['start']} ～ {r['end']}｜比較 {r['prev']}｜基準 {r['basis']}｜產生時間 {r['cutoff']}"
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
            nos = sorted({x.get("案號") for x in s["rows"] if x.get("案號")})
            if nos and me["role"] in ("業務主管", "總經理"):
                o1, o2 = st.columns([3, 1])
                pick = o1.selectbox("從這一節開啟案件", nos, key=f"wk_open_{s['title']}", label_visibility="collapsed")
                if o2.button("開啟案件／交辦", key=f"wk_go_{s['title']}", width="stretch"):
                    cid = conn.execute("SELECT id FROM cases WHERE tenant_id=? AND case_no=?", (tid, pick)).fetchone()
                    if cid:
                        st.session_state["case_focus"] = "交辦"
                        TU.open_case(cid["id"], "總覽", "主管週報")
                        st.rerun()
        else:
            st.caption("（無）")
    with st.expander("歷史版本"):
        vs = W.versions(conn, tid)
        if not vs:
            st.caption("尚未保存任何版本。")
        else:
            st.dataframe(pd.DataFrame(vs), width="stretch", hide_index=True)
            fmt = lambda x: f"#{x['id']} {x['period_start']}～{x['period_end']}（{x['created_by']}，{x['cutoff']}）"  # noqa: E731
            v = st.selectbox("版本", vs, format_func=fmt)
            old = W.load_version(conn, tid, v["id"])
            st.download_button("下載此版 PDF", W.to_pdf(old), f"weekly-v{v['id']}.pdf", "application/pdf")
            if v["manager_note"]:
                st.caption(f"主管批註：{v['manager_note']}（{v['note_by']}，{v['note_at']}）")
            if me["role"] == "業務主管":
                note = st.text_area("主管批註與下週安排（送交總經理前填寫）", value=v["manager_note"] or "", key=f"wk_note_{v['id']}")
                if st.button("儲存批註", key=f"wk_nb_{v['id']}"):
                    W.set_note(conn, tid, v["id"], note, me["name"], me["role"])
                    st.session_state["_flash"] = "已儲存批註"
                    st.rerun()
            if len(vs) >= 2:
                st.markdown("**版本比較**")
                other = st.selectbox("與這一版比較", [x for x in vs if x["id"] != v["id"]], format_func=fmt, key="wk_cmpv")
                a, b = sorted([v, other], key=lambda x: x["id"])
                diff = W.compare_versions(W.load_version(conn, tid, a["id"]), W.load_version(conn, tid, b["id"]))
                st.caption(f"#{a['id']} → #{b['id']}")
                if diff:
                    st.dataframe(pd.DataFrame(diff), width="stretch", hide_index=True)
                else:
                    st.caption("兩版內容相同。")
    with st.expander("寄送（原主管週報）"):
        legacy(start, end)


# ---------- 管理中心 ----------
def _support_grants(conn, tid, me):
    """企業自行核准、撤銷平台的臨時技術支援，並查閱自己的支援紀錄（A5-07、A5-08）。"""
    from . import platform_policy as PP
    p, se = PP.plan(conn, tid), PP.seats(conn, tid)
    st.caption(f"服務方案：{p['方案']}｜{p['狀態']}｜到期 {p['到期日'] or '未設定'}｜帳號席次 {se['說明']}")
    st.caption("平台預設看不到本公司的案件與報價。需要平台協助查問題時，在這裡核准指定人員、用途、資料範圍與期限；"
               "授權只能唯讀，可隨時撤銷，到期自動失效。")
    gs = PP.grants(conn, tid)
    if gs:
        st.dataframe(pd.DataFrame(gs).drop(columns=["id", "tenant_id", "公司"]), width="stretch", hide_index=True)
    if me["role"] in PP.GRANT_ROLES:
        with st.form("sg_new", clear_on_submit=True):
            a, b = st.columns(2)
            who = a.text_input("平台支援人員（姓名須與平台管理者名稱相同）")
            why = b.text_input("用途", placeholder="例如：報價單 PDF 缺字，請協助查看")
            c, d, e = st.columns(3)
            scope = c.selectbox("資料範圍", PP.DATA_SCOPES)
            act = d.selectbox("允許動作", PP.ACTIONS)
            days = e.number_input("期限（天）", 1, PP.MAX_GRANT_DAYS, 1)
            if st.form_submit_button("核准支援", type="primary"):
                try:
                    PP.create_grant(conn, tid, me, who, why, scope, act, int(days))
                    st.session_state["_flash"] = f"已核准 {who} 的技術支援，{int(days)} 天後自動失效"
                    st.rerun()
                except CaseError as err:
                    st.error(str(err))
        live = [g for g in gs if g["狀態"] == "有效"]
        if live:
            x, y = st.columns([3, 1], vertical_alignment="bottom")
            g = x.selectbox("撤銷授權", live, format_func=lambda g: f"#{g['id']} {g['支援人員']}｜{g['資料範圍']}", key="sg_rv")
            if y.button("撤銷", key="sg_rv_go"):
                PP.revoke_grant(conn, tid, g["id"], me)
                st.rerun()
    st.markdown("**本公司的支援紀錄**（平台每次存取與被拒絕的嘗試；不含內容）")
    log = PP.support_log(conn, tid)
    if log:
        st.dataframe(pd.DataFrame(log).drop(columns=["公司"]), width="stretch", hide_index=True)
    else:
        st.caption("尚無紀錄。")


def admin_center(conn, cfg, tid, me, today):
    from . import approval_policy as AP
    TU.flash()
    role = me["role"]
    t1, t2, t3, t4, t5, t6, t7 = st.tabs(["帳號與邀請碼", "業績目標", "分級授權規則", "異動紀錄", "測試資料",
                                          "技術支援授權", "個資與安全"])
    with t7:
        from .security_ui import admin_tab
        admin_tab(conn, cfg, tid, me, today)
    with t6:
        _support_grants(conn, tid, me)
    with t5:       # 主管查看與重新分類測試案（M5-01）
        from .datascope_ui import panel
        st.caption("正式統計只算「正式」案件；測試與展示案件照常列在待辦與清單中，並標示「測試」。")
        from .datascope_ui import requests_box
        requests_box(conn, tid, me, key="mc_rq")
        panel(conn, me["name"], tid, key="mc_ds", cfg=cfg, today=today)
        from . import admin_ops as AO      # 資料品質由企業自己看明細並處理（A5-11）
        with st.expander("本公司資料品質"):
            st.caption("只查本公司資料；平台端只看得到筆數，看不到案號。")
            st.table(pd.DataFrame(AO.data_quality_checks(conn, tid)).drop(columns=["權責"]).set_index("項目"))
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
        if len(month) == 7:
            al = M.target_allocation(conn, tid, month)
            st.caption(f"分配：團隊 {money(al['團隊目標']) if al['團隊目標'] is not None else '未設定'}｜個人合計 "
                       f"{money(al['個人合計'])}｜{al['說明']}")
            for per in (month[:4] + f"-Q{(int(month[5:7]) - 1) // 3 + 1}", month[:4]):
                a2 = M.target_allocation(conn, tid, per)
                st.caption(f"{per}：團隊 {money(a2['團隊目標']) if a2['團隊目標'] is not None else '未設定'}，"
                           f"個人合計 {money(a2['個人合計'])}，{a2['說明']}")
        with st.form("tg_set", border=False):
            who = st.selectbox("對象", names)
            amt = st.number_input("目標金額（含稅）", min_value=0, step=100000)
            why = st.text_input("調整原因（修改既有目標時必填）")
            if st.form_submit_button("儲存目標", type="primary"):
                try:
                    M.set_target(conn, tid, month, int(amt), me["name"], role, "" if who == "（團隊）" else who, why)
                    st.session_state["_flash"] = f"已設定 {month} {who} 目標 {money(amt)}"
                    st.rerun()
                except (CaseError, ValueError) as e:
                    st.error(str(e) or "月份格式需為 YYYY-MM")
        hist = M.target_history(conn, tid)
        if hist:
            st.markdown("**目標調整歷程**")
            st.dataframe(pd.DataFrame(hist), width="stretch", hide_index=True)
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
        st.divider()
        from .controls_ui import settings_panel
        settings_panel(conn, tid, me, today)
    with t4:
        ev = conn.execute("SELECT e.at, c.case_no, e.kind, e.actor, e.detail FROM events e LEFT JOIN cases c ON c.id=e.case_id"
                          " WHERE e.tenant_id=? ORDER BY e.id DESC LIMIT 500", (tid,)).fetchall()
        st.dataframe(pd.DataFrame([dict(r) for r in ev]), hide_index=True, width="stretch")
