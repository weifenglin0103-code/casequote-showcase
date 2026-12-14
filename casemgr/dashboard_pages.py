"""工作台、案件看板、客戶主檔、行事曆與甘特圖的畫面（資料來自 dashboards.py）。

三種職等看到的工作台不同：
- 業務：自己的待辦、自己的 KPI 與漏斗。
- 業務主管：全公司 KPI、待我處理（逾期／今日到期／待核對）、人員工作量、漏斗與成交趨勢。
- 總經理：全公司 KPI、需決策與重大異常、成交趨勢、業務成交排行（只有總經理看得到）。
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta

import pandas as pd
import streamlit as st

from .ui import is_dark

from . import dashboards as D
from .autoassign import safe_text
from .cases import LOST, STAGES
from .mailer import MailSettings
from .reminders import due_items, is_workday, send_daily
from .report import todo_items

PAGES = {
    "工作台": ("space_dashboard", "依登入職等顯示今日待辦、關鍵數字與圖表。"),
    "案件看板": ("view_kanban", "依階段分欄檢視案件，逾期案件排在最前面。"),
    "客戶主檔": ("contacts", "同一客戶的案件依公司網域與名稱（含別名）自動歸戶。"),
    "行事曆與甘特圖": ("calendar_month", "把補件追問、報價效期等期限排進週／月曆，並看各案時程。"),
}

_MONEY = "NT$ {:,.0f}"


def _metrics(k: dict, role: str):
    items = [("進行中案件", k["進行中案件"]), ("今日與逾期", k["今日與逾期"]), ("報價待核准", k["報價待核准"]),
             ("報價快到期", k["報價快到期"]), ("本月成交", f"{k['本月成交件數']} 件｜{_MONEY.format(k['本月成交金額'])}")]
    for col, (label, value) in zip(st.columns(len(items)), items):
        col.metric(label, value, border=True)


def _todo_table(rows: list[dict], empty: str):
    if not rows:
        st.success(empty)
        return
    df = pd.DataFrame(rows)[["狀態", "期限", "案號", "客戶", "責任人", "事件", "原因", "下一步"]]
    st.dataframe(df, width="stretch", hide_index=True)


def _funnel(rows: list[dict]):
    df = pd.DataFrame([{**r, "轉換率": "" if r["轉換率"] is None else f"{r['轉換率']:.0%}"} for r in rows])
    top = max([r["件數"] for r in rows] + [1])
    st.dataframe(df, width="stretch", hide_index=True, column_config={
        "件數": st.column_config.ProgressColumn("件數", min_value=0, max_value=top, format="%d 件")})


def _won_trend(conn, tid, today):
    data = D.monthly_won(conn, tid, today)
    st.bar_chart(pd.DataFrame(data).set_index("月份")["金額"], height=220)
    st.caption("含稅金額，依推進到「簽約」的日期歸月。" + ("" if any(r["金額"] for r in data) else "目前尚無成交金額。"))


def _mine_toggle(me, label: str) -> bool:
    """業務固定只看自己的；主管與總經理可切換只看自己。"""
    if me["role"] not in (D.ROLE_MANAGER, D.ROLE_GM):
        return True
    return st.toggle(label, value=False)


def _workbench(conn, cfg, tid, me, today):
    role, name = me["role"], me["name"]
    is_sales = role not in (D.ROLE_MANAGER, D.ROLE_GM)
    owner = name if is_sales else None          # 業務只看自己負責的案件
    _metrics(D.kpis(conn, cfg, tid, today, owner), role)
    todos = [t for t in todo_items(conn, cfg, tid, today) if owner is None or t["責任人"] == owner]
    urgent = [t for t in todos if t["狀態"] in D.OVERDUE | D.DUE_TODAY or t["狀態"] in ("待處理", "待查核")]

    if is_sales:
        from . import supervision as SV
        rems = SV.open_reminders(conn, tid, name)
        if rems:
            st.subheader("主管提醒")
            for r in rems:
                with st.container(border=True):
                    st.markdown(f"**{r['case_no']}　{r['company_name']}**")
                    st.text(r["message"])
                    c1, c2 = st.columns([4, 1], vertical_alignment="center")
                    c1.caption(f"{r['sent_by']}・{r['sent_at'][:16]} UTC")
                    if c2.button("已讀", key=f"ack_{r['id']}", type="primary"):
                        SV.acknowledge(conn, tid, r["id"], name)
                        st.rerun()
        st.subheader("今日待辦")
        st.caption(f"基準日 {today:%Y-%m-%d}｜逾期與今天到期的排在前面")
        urgent.sort(key=lambda t: (t["狀態"] not in D.OVERDUE, t["狀態"] not in D.DUE_TODAY, t["期限"] or "9999"))
        _todo_table(urgent or todos, "今天沒有待辦。")
        from . import digests as DG
        n = DG.pending_count(conn, tid, name)
        if n:
            st.info(f"你有 {n} 份資料摘要還是草稿，確認後主管才看得到（「資料摘要」頁）。")
        st.subheader("我的階段漏斗")
        _funnel(D.stage_funnel(conn, tid, owner))
        return

    left, right = st.columns([3, 2])
    with left:
        st.subheader("需決策與重大異常" if role == D.ROLE_GM else "待我處理")
        pick = [t for t in urgent if role != D.ROLE_GM or t["狀態"] in D.OVERDUE or t["事件"] in ("可疑來信", "報價核准", "歷史異常")]
        _todo_table(pick, "目前沒有需要處理的異常。")
    with right:
        st.subheader("人員工作量")
        st.dataframe(pd.DataFrame(D.owner_workload(conn, cfg, tid, today)), width="stretch", hide_index=True)
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("各階段漏斗")
        st.caption("曾到達該階段的件數，括號為相對前一階段的轉換率")
        _funnel(D.stage_funnel(conn, tid))
    with c2:
        st.subheader("近 6 個月成交金額")
        _won_trend(conn, tid, today)
    st.subheader("待業務確認")
    st.caption("需求欄位由負責業務向客戶核對後確認；這裡列出各業務還沒確認的建議值、衝突與必填缺漏，"
               "「最久擱置」從來源匯入系統那天起算。")
    pend = D.pending_confirmations(conn, cfg, tid, today)
    if pend:
        st.dataframe(pd.DataFrame(pend), width="stretch", hide_index=True)
    else:
        st.caption("目前沒有待確認的需求欄位。")
    from . import deal_score as DS
    st.subheader("成交機率偏低（規則估算）")
    st.caption("依規則估算、非統計預測，進行中案件分數最低的 8 件；到「需求確認與補件」看完整加減分原因與 AI 建議。")
    low = DS.low_list(conn, cfg, tid, today)
    if low:
        st.dataframe(pd.DataFrame(low).drop(columns=["_id"]), width="stretch", hide_index=True,
                     column_config={"成交機率": st.column_config.ProgressColumn("成交機率", format="%d%%",
                                                                              min_value=0, max_value=100)})
    else:
        st.caption("目前沒有進行中的案件。")
    if role in (D.ROLE_MANAGER, D.ROLE_GM):
        with st.expander("員工帳號與邀請碼" if role == D.ROLE_MANAGER else "主管與業務帳號（邀請碼）"):
            st.caption("只能替職等在你之下的人員開通或重設密碼；" +
                       ("業務主管與總經理的帳號由總經理或管理者開通。" if role == D.ROLE_MANAGER else "總經理帳號由管理者開通。"))
            from .invite_ui import invite_panel
            invite_panel(conn, {"role": role, "tenant_id": me["tenant_id"], "name": name}, tid, key="mgr_inv")
            if role == D.ROLE_GM:
                from .invite_ui import revoke_panel
                st.divider()
                revoke_panel(conn, {"role": role, "tenant_id": me["tenant_id"], "name": name}, tid, key="gm_rv")
    with st.expander("每日到期提醒"):
        items = due_items(conn, cfg, tid, today)
        st.caption("每天由排程（npm run reminders）寄給負責業務，並寄彙總給業務主管；週末與假日不寄，"
                   "逾期項目第一次提醒後每 7 天重寄。寄信模式依 MAIL_MODE。")
        if not is_workday(today, cfg):
            st.info("基準日不是工作日，排程不會寄出提醒。")
        if items:
            st.dataframe(pd.DataFrame(items)[["責任人", "案號", "客戶", "事件", "狀態", "期限"]], width="stretch", hide_index=True)
            if st.button("立即寄出今日提醒", key="send_reminders"):
                try:
                    from .app_settings import mail_settings
                    r = send_daily(conn, cfg, mail_settings(conn), tid, today, actor=name)
                    st.success("；".join(f"{x['to']}：{x['status']}" for x in r.get("results", [])) or r.get("skipped", "完成"))
                except Exception as e:  # noqa: BLE001
                    st.error(str(e))
        else:
            st.success("今天沒有需要提醒的項目（已提醒過的逾期項目 7 天後才會重寄）。")
    if role == D.ROLE_GM:
        st.subheader("業務成交排行")
        rank = D.sales_ranking(conn, tid)
        if rank:
            st.dataframe(pd.DataFrame(rank), width="stretch", hide_index=True,
                         column_config={"金額": st.column_config.NumberColumn("金額（含稅）", format="NT$ %d")})
        else:
            st.info("目前沒有簽約案件。")


def _board(conn, cfg, tid, me, today):
    mine = _mine_toggle(me, "只看我的案件")
    cols = D.board(conn, cfg, tid, today, me["name"] if mine else None)
    show_lost = st.checkbox("顯示未成交", value=False)
    stages = STAGES + ([LOST] if show_lost else [])
    for col, stage in zip(st.columns(len(stages)), stages):
        cards = cols.get(stage, [])
        col.markdown(f"**{stage}**　{len(cards)}")
        for c in cards:
            with col.container(border=True):
                flag = "🔴 逾期　" if c["逾期"] else ""
                st.markdown(f"{flag}**{safe_text(c['案號'])}**  \n{safe_text(c['客戶'])}")
                st.caption(f"{c['負責人']}" + (f"｜期限 {c['最近期限']}" if c["最近期限"] else "") +
                           (f"｜待辦 {c['待辦']}" if c["待辦"] else ""))


def _customers(conn, tid, me):
    mine = _mine_toggle(me, "只看我負責的客戶")
    rows = D.customers(conn, tid, me["name"] if mine else None)
    q = st.text_input("搜尋客戶、網域或窗口", placeholder="例如 senguo 或 森果").strip().casefold()
    rows = [r for r in rows if not q or any(q in str(r[k]).casefold() for k in ("客戶", "網域", "窗口", "案號"))]
    if not rows:
        st.info("沒有符合的客戶。")
        return
    st.caption("免費信箱（Gmail 等）以公司名稱歸戶；公司別名可在「案件總覽」維護。")
    st.dataframe(pd.DataFrame(rows)[["客戶", "網域", "窗口", "負責人", "案件數", "進行中", "成交", "未成交", "成交金額", "最近建立", "案號"]],
                 width="stretch", hide_index=True,
                 column_config={"成交金額": st.column_config.NumberColumn("成交金額（含稅）", format="NT$ %d")})


def _calendar(conn, cfg, tid, me, today):
    mine = _mine_toggle(me, "只看我的事件")
    owner = me["name"] if mine else None
    view, day = st.columns(2)
    mode = view.segmented_control("檢視", ["週", "月"], default="週") or "週"
    pick = day.date_input("日期", value=today)
    if mode == "週":
        start, end = D.week_range(pick)
    else:
        start = pick.replace(day=1)
        end = pick.replace(day=calendar.monthrange(pick.year, pick.month)[1])
    events = D.calendar_events(conn, cfg, tid, today, start, end, owner)
    st.caption(f"{start:%Y-%m-%d} 至 {end:%Y-%m-%d}｜{len(events)} 項事件")
    by_day = {}
    for e in events:
        by_day.setdefault(e["日期"], []).append(e)
    first = start - timedelta(days=start.weekday())
    d = first
    while d <= end:
        for col, wd in zip(st.columns(7), "一二三四五六日"):
            cur = d
            with col.container(border=True):
                mark = "　**今天**" if cur == today else ""
                st.markdown(f"{wd}　{cur:%m/%d}{mark}" if start <= cur <= end else f":gray[{cur:%m/%d}]")
                for e in by_day.get(cur, []):
                    tone = "red" if e["狀態"] in D.OVERDUE else "orange" if e["狀態"] in D.DUE_TODAY else "blue"
                    st.markdown(f":{tone}[{e['事件']}・{e['狀態']}]  \n{safe_text(e['客戶'])}｜{e['責任人']}")
            d += timedelta(days=1)

    st.subheader("甘特圖：案件時程")
    rows = D.gantt_rows(conn, cfg, tid, today, owner, include_closed=st.checkbox("包含已結案", value=False))
    if not rows:
        st.info("沒有進行中的案件。")
        return
    spec = {
        "height": max(120, 34 * len(rows)),
        "layer": [
            {"mark": {"type": "bar", "cornerRadius": 3, "height": 18},
             "encoding": {"y": {"field": "案件", "type": "nominal", "sort": None, "title": None},
                          "x": {"field": "開始", "type": "temporal", "title": None},
                          "x2": {"field": "結束"},
                          "color": {"field": "階段", "type": "nominal", "scale": {"domain": STAGES + [LOST]}},
                          "tooltip": [{"field": "案件"}, {"field": "階段"}, {"field": "負責人"}, {"field": "最近期限"}]}},
            {"transform": [{"filter": "datum['最近期限'] != ''"}],
             "mark": {"type": "tick", "thickness": 3, "size": 22},
             "encoding": {"y": {"field": "案件", "type": "nominal", "sort": None},
                          "x": {"field": "最近期限", "type": "temporal"},
                          "color": {"condition": {"test": "datum['逾期']", "value": "#e05a4b"},
                                    "value": "#e6edf5" if is_dark() else "#172036"}}},
        ],
    }
    st.vega_lite_chart(pd.DataFrame(rows), spec, width="stretch")
    st.caption("色條＝首次聯繫到今天，顏色為目前階段；直線＝最近期限，紅色表示已逾期。")


def render(page: str, conn, cfg, tid: int, me: dict, today: date) -> None:
    if page == "工作台":
        _workbench(conn, cfg, tid, me, today)
    elif page == "案件看板":
        _board(conn, cfg, tid, me, today)
    elif page == "客戶主檔":
        _customers(conn, tid, me)
    elif page == "行事曆與甘特圖":
        _calendar(conn, cfg, tid, me, today)
