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
from .reminders import due_items, is_workday, send_daily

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
    from .todo_ui import todo_table
    todo_table(rows)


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
    from . import todo_ui as TU
    from . import todos as TD
    role, name = me["role"], me["name"]
    is_sales = role not in (D.ROLE_MANAGER, D.ROLE_GM)
    owner = name if is_sales else None          # 業務只看自己負責的案件
    k = D.kpis(conn, cfg, tid, today, owner)
    todos = D._todos(conn, cfg, tid, today, owner)
    urgent = [t for t in todos if t["分類"] in ("逾期", "今日") or t["狀態"] in ("待處理", "待查核")]

    if is_sales:
        from . import workhub_ui as WU
        sections = {}

        def _reminders():
            from . import supervision as SV
            rems = SV.open_reminders(conn, tid, name)
            if rems:
                st.subheader("主管提醒")
                for r in rems:
                    with st.container(border=True):
                        st.markdown(f"**{safe_text(r['case_no'])}　{safe_text(r['company_name'])}**")
                        st.text(r["message"])
                        c1, c2 = st.columns([4, 1], vertical_alignment="center")
                        c1.caption(f"{r['sent_by']}・{r['sent_at'][:16]} UTC")
                        if c2.button("已讀", key=f"ack_{r['id']}", type="primary"):
                            SV.acknowledge(conn, tid, r["id"], name)
                            st.rerun()
        sections["主管提醒"] = _reminders

        def _summary():
            st.caption(":blue-badge[統計範圍] 你負責的案件（含代理期間）")
            st.subheader("工作摘要")
            st.caption(f"基準日 {today:%Y-%m-%d}｜點數字查看清單；等待回覆另外計算，不和期限分類重複")
            TU.summary_bar(k["分類"], "wb")
        sections["工作摘要"] = _summary

        def _priority():
            st.subheader("優先待辦")
            shown = WU.quick_filter(conn, tid, name, todos, "wb_qf")      # 快速篩選（S7-12）
            groups = TD.by_case(shown)
            st.caption("同一案件的待辦合併顯示；主按鈕指向該先做的一項（需求確認優先於報價）。")
            TU.priority_list(conn, tid, name, groups, today, "wb", "工作台", limit=6)
            if len(groups) > 6:
                st.button(f"查看全部 {len(groups)} 件", on_click=TU.open_filter, args=("全部",), type="tertiary")
        sections["優先待辦"] = _priority

        def _plan():
            with st.expander("每日規劃（依期限、階段與客戶回覆排序）", icon=":material/event_note:"):
                WU.daily_plan(conn, tid, me, todos, today, "wb_dp")
        sections["每日規劃"] = _plan

        def _daily():
            from . import insights as IN
            from .runtime import secret
            with st.expander("今日摘要", icon=":material/wb_sunny:"):
                its = IN.daily_items(todos)
                gk = secret("GEMINI_API_KEY")
                if st.button("產生今日摘要" + ("（AI）" if gk else ""), key="daily_sum"):
                    try:
                        st.session_state["daily_sum_txt"] = IN.daily_summary(its, gk or "", secret("GEMINI_MODEL") or "gemini-3.8-flash")
                    except Exception as e:  # noqa: BLE001
                        st.session_state["daily_sum_txt"] = IN.daily_summary(its) + f"\n（AI 失敗：{type(e).__name__}，改用規則清單）"
                if st.session_state.get("daily_sum_txt"):
                    st.text(st.session_state["daily_sum_txt"])
                for x in its:
                    st.button(f"{x['案號']} {x['事件']}（{x['期限'] or '未設'}）", key=f"ds_{x['case_id']}_{x['事件']}",
                              type="tertiary", on_click=TU.open_case, args=(x["case_id"], "總覽", "工作台"))
        sections["今日摘要"] = _daily

        def _mobile():
            with st.expander("手機快速工作台", icon=":material/smartphone:"):
                WU.mobile_quick(conn, tid, me, todos, "wb_mq")
        sections["手機快速工作台"] = _mobile

        def _recent():
            st.subheader("最近使用案件")
            WU.recent(conn, tid, me, todos, name, "wb_rc")
        sections["最近使用案件"] = _recent

        def _drafts():
            with st.expander("草稿復原中心", icon=":material/restore_page:"):
                WU.drafts(conn, tid, me, "wb_dr")
        sections["草稿復原中心"] = _drafts

        def _actions():
            st.subheader("常用操作")
            TU.quick_actions("wb")
            from . import digests as DG
            n = DG.pending_count(conn, tid, name)
            if n:
                st.info(f"你有 {n} 份資料摘要還是草稿，確認後主管才看得到（「資料摘要」頁）。")
        sections["常用操作"] = _actions

        def _perf():
            st.subheader("個人業績")
            TU.performance(conn, cfg, tid, name, today, "wb")
            with st.expander("我的階段漏斗"):
                _funnel(D.stage_funnel(conn, tid, owner))
        sections["個人業績"] = _perf
        WU.render_sections(conn, tid, name, "layout_sales_wb", sections)      # 個人版面（S7-11）
        return

    from . import manager_pages as MP
    from . import team as TM
    MP.scope_caption(me, None)
    _metrics(k, role)
    st.caption("點數字查看清單；可疑來信查核、人工核對都計入期限分類（未設期限的列「無期限」），等待回覆另計。")
    TU.summary_bar(k["分類"], "wbm")
    MP.decisions(conn, cfg, tid, me, today, "wb", limit=6, back="工作台")
    left, right = st.columns([3, 2])
    with left:
        st.subheader("待我處理")
        _todo_table([t for t in urgent if t["責任人"] in (name, "未指定") or t["事件"] in
                     ("人工核對", "可疑來信", "交辦待複核", "風險待複核")], "目前沒有需要處理的事項。")
    with right:
        st.subheader("人員工作量")
        st.dataframe(pd.DataFrame(TM.workload(conn, cfg, tid, today)), width="stretch", hide_index=True)
        MP._todo_reconcile(conn, cfg, tid, today, "wb_rc")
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
    st.caption("員工帳號、邀請碼、業績目標與異動紀錄已移到「管理中心」。")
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
    from . import todo_ui as TU
    mine = _mine_toggle(me, "只看我的案件")
    cols = D.board(conn, cfg, tid, today, me["name"] if mine else None)
    show_lost = st.checkbox("顯示未成交", value=False)
    from . import team as TM
    is_mgr = me["role"] in TM.MANAGER_ROLES
    crow = {r["id"]: r for r in conn.execute("SELECT * FROM cases WHERE tenant_id=?", (tid,))}
    TU.flash()
    stages = STAGES + ([LOST] if show_lost else [])
    TU.scroll_target()
    for col, stage in zip(st.columns(len(stages)), stages):
        cards = cols.get(stage, [])
        col.markdown(f"**{stage}**　{len(cards)}")
        for c in cards:
            with col.container(border=True, key=f"todo_{c['id']}"):
                flag = ":red-badge[逾期] " if c["逾期"] else ""
                st.markdown(f"{flag}**{safe_text(c['案號'])}**  \n{safe_text(c['客戶'])}")
                st.caption(f"{safe_text(c['負責人'])}" + (f"｜下次聯絡 {c['下次跟進']}" if c["下次跟進"] else ""))
                cd = TM.case_card(conn, cfg, tid, crow[c["id"]], today)
                st.caption(f"停留 {cd['停留天數']} 天（{cd['進入階段']} 起）｜最後聯絡 {cd['最後聯絡']}"
                           + f"｜必填：{cd['必填摘要']}"
                           + (f"｜預計推進 {cd['預計推進日']}" if cd["預計推進日"] else "")
                           + (f"｜{cd['負責狀態']}負責人" if cd["負責狀態"] != "正式" else ""))
                if cd["金額"]:
                    st.caption(f"金額 {cd['金額']:,}（{cd['金額依據']}）｜成交機率 {cd['成交機率']}%")
                p = c["primary"]
                if p:
                    for t in c["items"][:3]:
                        st.markdown(f":{TU.TONE[t['分類']]}[{t['事件']}]　{safe_text(t['原因'])[:60]}  \n"
                                    f":gray[{TU.due_text(t)}]")
                    if len(c["items"]) > 3:
                        st.caption(f"另有 {len(c['items']) - 3} 項")
                    st.caption(f"下一步：{safe_text(p['下一步'])}")
                    st.button(p["處理"], key=f"bd_{c['id']}", type="primary", width="stretch",
                              on_click=TU.open_todo, args=(p, "案件看板"))
                elif c["等待回覆"]:
                    w = c["等待回覆"][0]
                    st.caption(f"等待客戶回覆（{w['期限']} 起追蹤）")
                    st.button("開啟案件", key=f"bd_{c['id']}", width="stretch", on_click=TU.open_case,
                              args=(c["id"], "總覽", "案件看板"))
                else:
                    st.button("開啟案件", key=f"bd_{c['id']}", width="stretch", type="tertiary",
                              on_click=TU.open_case, args=(c["id"], "總覽", "案件看板"))
                if is_mgr:
                    _board_actions(conn, cfg, tid, me, today, c)


def _board_actions(conn, cfg, tid, me, today, c):
    """主管在看板上直接要求回報、標記風險或重新分派。"""
    from . import todo_ui as TU
    from . import supervision as SV
    from . import team as TM
    from .cases import CaseError
    with st.popover("主管動作", width="stretch"):
        st.button("要求回報（建立交辦）", key=f"ba_rq_{c['id']}", width="stretch",
                  on_click=TU.open_case, args=(c["id"], "總覽", "案件看板"))
        why = st.text_input("風險原因", key=f"ba_rk_{c['id']}")
        if st.button("標記高風險", key=f"ba_rkb_{c['id']}", width="stretch"):
            try:
                SV.set_flag(conn, tid, c["id"], True, why, me["name"], me["role"])
                st.session_state["_flash"] = f"已標記 {c['案號']} 為高風險"
                st.rerun()
            except CaseError as e:
                st.error(str(e))
        names = [r["name"] for r in conn.execute("SELECT name FROM staff WHERE tenant_id=? AND role='業務' AND active=1"
                                                 " ORDER BY name", (tid,))]
        to = st.selectbox("重新分派給", names, key=f"ba_to_{c['id']}")
        r2 = st.text_input("分派原因", key=f"ba_why_{c['id']}")
        if st.button("重新分派", key=f"ba_asb_{c['id']}", width="stretch"):
            try:
                n = TM.assign(conn, tid, [c["id"]], to, me["name"], me["role"], r2)
                st.session_state["_flash"] = f"已分派給 {to}" if n else "負責人沒有變更"
                st.rerun()
            except CaseError as e:
                st.error(str(e))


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
