"""前台第七輪 11～20 項的畫面元件（資料整理在 workhub.py）。"""
from __future__ import annotations

from datetime import date
from typing import Callable

import pandas as pd
import streamlit as st

from . import todo_ui as TU
from . import workhub as W
from .autoassign import safe_text
from .cases import CaseError


def money(v) -> str:
    return "—" if v is None else f"NT$ {int(v):,}"


# ---------- 個人版面（S7-11、M7-17、G7-11） ----------
_SORTABLE = None


def _sortable():
    """拖曳排序元件（casemgr/sortable/index.html，純 HTML／JS，不需額外套件）。"""
    global _SORTABLE
    if _SORTABLE is None:
        import os

        import streamlit.components.v1 as components
        _SORTABLE = components.declare_component("cq_sortable", path=os.path.join(os.path.dirname(__file__), "sortable"))
    return _SORTABLE


def apply_drag(conn, tid: int, user: str, key: str, lay: dict, value) -> bool:
    """拖曳元件回傳的新順序與隱藏；只處理新的回傳值，避免重新整理時覆蓋按鈕或還原的結果。回傳是否有變更。"""
    if not isinstance(value, dict) or value == st.session_state.get(f"{key}_last"):
        return False
    st.session_state[f"{key}_last"] = value
    order = [x for x in value.get("order", []) if x in lay["順序"]]
    if sorted(order) != sorted(lay["順序"]):
        return False
    hidden = [x for x in value.get("hidden", []) if x in order]
    if order == lay["順序"] and sorted(hidden) == sorted(lay["隱藏"]):
        return False
    W.set_pref(conn, tid, user, key, {"order": order, "hidden": hidden})
    return True


def layout_editor(conn, tid: int, user: str, key: str, sections: list[str], label: str = "版面設定") -> list[str]:
    """顯示、隱藏與調整區塊順序；每位登入者各自保存，可還原預設。拖曳「⋮⋮」調整順序，也可用上移／下移按鈕。"""
    lay = W.layout(conn, tid, user, key, sections)
    ver = st.session_state.get(f"{key}_ver", 0)
    with st.popover(label, icon=":material/dashboard_customize:"):
        st.caption("拖曳「⋮⋮」調整順序，勾選決定是否顯示。只影響你自己的畫面，其他人不受影響。")
        val = _sortable()(items=lay["順序"], hidden=lay["隱藏"], key=f"{key}_drag_{ver}", default=None)
        if apply_drag(conn, tid, user, key, lay, val):
            st.rerun()
        with st.expander("用按鈕調整（鍵盤操作）"):
            for i, s_ in enumerate(lay["順序"]):
                a_, b_, c_ = st.columns([5, 1, 1], vertical_alignment="center")
                show = a_.checkbox(s_, value=s_ not in lay["隱藏"], key=f"{key}_v_{s_}_{ver}")
                if show == (s_ in lay["隱藏"]):
                    hidden = [x for x in lay["隱藏"] if x != s_] + ([] if show else [s_])
                    W.set_pref(conn, tid, user, key, {"order": lay["順序"], "hidden": hidden})
                    st.session_state[f"{key}_ver"] = ver + 1
                    st.rerun()
                if b_.button("↑", key=f"{key}_u_{s_}", disabled=i == 0):
                    W.set_pref(conn, tid, user, key, {"order": W.move(lay["順序"], s_, -1), "hidden": lay["隱藏"]})
                    st.session_state[f"{key}_ver"] = ver + 1
                    st.rerun()
                if c_.button("↓", key=f"{key}_d_{s_}", disabled=i == len(lay["順序"]) - 1):
                    W.set_pref(conn, tid, user, key, {"order": W.move(lay["順序"], s_, 1), "hidden": lay["隱藏"]})
                    st.session_state[f"{key}_ver"] = ver + 1
                    st.rerun()
        if st.button("還原預設版面", key=f"{key}_reset", disabled=not lay["自訂"]):
            W.reset_pref(conn, tid, user, key)
            st.session_state[f"{key}_ver"] = ver + 1       # 換新元件，舊的拖曳結果不會再寫回
            st.rerun()
    return lay["顯示"]


def render_sections(conn, tid: int, user: str, key: str, sections: dict[str, Callable[[], None]]) -> None:
    for name in layout_editor(conn, tid, user, key, list(sections)):
        sections[name]()


# ---------- 業務 ----------
def quick_filter(conn, tid: int, user: str, todos: list[dict], key: str) -> list[dict]:
    """快速篩選（S7-12）：今日、逾期、待確認、等待他人、全部；返回工作台時保留上次的篩選。"""
    cnt = W.quick_counts(todos)
    saved = W.pref(conn, tid, user, "wb_filter", "全部")
    pick = st.segmented_control("快速篩選", W.QUICK, default=saved if saved in W.QUICK else "全部", key=key,
                                format_func=lambda f: f"{f} {cnt[f]}") or "全部"
    if pick != saved:
        W.set_pref(conn, tid, user, "wb_filter", pick)
    return W.quick_filter(todos, pick)


def daily_plan(conn, tid: int, me: dict, todos: list[dict], today: date, key: str = "dp") -> None:
    """每日規劃（S7-20）：規則排序並說明原因；等待他人的項目獨立查看；可請 AI 改寫成文字規劃。"""
    p = W.daily_plan(todos, today)
    st.caption("排序依：逾期天數 → 今天到期 → 三天內到期 → 客戶已回覆待更新 → 報價階段。每項附排序原因。")
    if p["今日規劃"]:
        st.dataframe(pd.DataFrame([{k: t[k] for k in ("順序", "案號", "客戶", "事件", "期限", "排序原因")}
                                   for t in p["今日規劃"][:12]]), hide_index=True, width="stretch")
    else:
        st.caption("今天沒有需要你處理的事項。")
    if p["等待他人"]:
        with st.expander(f"等待他人 {len(p['等待他人'])} 項（不算你的工作量）"):
            st.dataframe(pd.DataFrame([{"案號": t["案號"], "事件": t["事件"], "等待": t["等待"], "原因": t["原因"]}
                                       for t in p["等待他人"]]), hide_index=True, width="stretch")
    from . import ai_ui
    facts = {"基準日": p["基準日"], "今日規劃": [{k: t[k] for k in ("順序", "案號", "事件", "期限", "排序原因")}
                                         for t in p["今日規劃"][:12]],
             "等待他人": [{k: t[k] for k in ("案號", "事件", "等待")} for t in p["等待他人"]],
             "缺項": [] if p["今日規劃"] or p["等待他人"] else ["待辦（今天沒有事項）"]}
    ai_ui.panel(conn, tid, me["name"], f"{key}_ai", [("每日規劃", lambda: facts)], title="AI 每日規劃")


def recent(conn, tid: int, me: dict, todos: list[dict], owner_only=None, key: str = "rc") -> None:
    """最近使用案件（S7-16）：分最近開啟、收藏、尚未完成，保留原案號與版本。"""
    r = W.recent_cases(conn, tid, me["name"], todos, owner_only)
    tabs = st.tabs([f"{k} {len(v)}" for k, v in r.items()])
    for tab, (k, rows) in zip(tabs, r.items()):
        with tab:
            if not rows:
                st.caption("沒有案件。")
            for i, x in enumerate(rows):
                st.button(f"{x['案號']} {x['客戶']}｜{x['最新版本']}" + (f"｜待辦 {x['待辦']}" if "待辦" in x else ""),
                          key=f"{key}_{k}_{i}", type="tertiary", on_click=TU.open_case, args=(x["case_id"], "總覽", "工作台"))


def drafts(conn, tid: int, me: dict, key: str = "drc") -> None:
    """草稿復原中心（S7-18）：依案號與版本復原；報價草稿復原後要另存新版本，不覆寫已核准內容。"""
    rows = W.drafts(conn, tid, me["name"])
    if not rows:
        st.caption("沒有自動保存、未完成或中斷的工作。")
        return
    from .admin_ops import local_time
    for i, d in enumerate(rows):
        a, b = st.columns([5, 1], vertical_alignment="center")
        a.markdown(f"**{safe_text(d['類型'])}**　{safe_text(d['案號'])} {safe_text(d['客戶'])}　"
                   f":gray[{safe_text(d['版本'])}{'｜' + local_time(d['時間']) if d['時間'] else ''}]")

        def go(d=d):
            st.session_state["focus_case"] = d["case_id"]
            for k in ("rq", "dg", "qt", "cp"):
                st.session_state.pop(k, None)
            st.session_state["workspace_page"] = d["頁面"]
        b.button("復原", key=f"{key}_{i}", on_click=go)


def mobile_quick(conn, tid: int, me: dict, todos: list[dict], key: str = "mq") -> None:
    """手機快速工作台（S7-17）：單手新增聯絡、安排提醒、查看報價；按鈕放在最上方，下方留白不遮最後一個欄位。"""
    ids = []
    for t in todos:
        if t["case_id"] not in ids:
            ids.append(t["case_id"])
    cases = [dict(r) for r in conn.execute(
        "SELECT id, case_no, company_name FROM cases WHERE tenant_id=? AND owner=? AND stage NOT IN ('簽約','未成交')"
        " ORDER BY id DESC", (tid, me["name"]))]
    cases.sort(key=lambda c: ids.index(c["id"]) if c["id"] in ids else 999)
    if not cases:
        st.caption("目前沒有進行中的案件。")
        return
    c = st.selectbox("案件", cases, format_func=lambda c: f"{c['case_no']} {c['company_name']}", key=f"{key}_c")
    b1, b2, b3 = st.columns(3)
    b1.button("新增聯絡", key=f"{key}_ct", width="stretch", icon=":material/call:",
              on_click=TU.open_case, args=(c["id"], "溝通", "工作台"))
    b2.button("安排提醒", key=f"{key}_rm", width="stretch", icon=":material/alarm:",
              on_click=TU.open_case, args=(c["id"], "總覽", "工作台"))
    if b3.button("查看報價", key=f"{key}_qt", width="stretch", icon=":material/request_quote:"):
        q = conn.execute("SELECT version, status, price_ex_tax, total_incl_tax FROM quotes WHERE case_id=? AND status!='作廢'"
                         " ORDER BY version DESC LIMIT 1", (c["id"],)).fetchone()
        st.info(f"v{q['version']}（{q['status']}）未稅 {q['price_ex_tax']:,}、含稅 {q['total_incl_tax']:,}" if q
                else "這個案件還沒有報價。")
    st.markdown("<div style='height:96px'></div>", unsafe_allow_html=True)    # 底部導覽不遮住最後一個欄位


STICKY_CSS = """<style>
@media (min-width: 900px) {
  .st-key-quote_summary {position: sticky; top: 3.6rem;}
}
</style>"""


def timeline(conn, tid: int, case_id: int, key: str = "ctl") -> None:
    """客戶互動時間軸（S7-14）：同客戶各案件合併；每筆可回到原始紀錄，補登時間清楚標示。"""
    rows = W.customer_timeline(conn, tid, case_id)
    if not rows:
        st.caption("這個客戶還沒有互動紀錄。")
        return
    kinds = sorted({r["類型"] for r in rows})
    pick = st.multiselect("類型", kinds, default=kinds, key=f"{key}_k")
    shown = [r for r in rows if r["類型"] in pick]
    st.dataframe(pd.DataFrame(shown), hide_index=True, width="stretch")
    st.caption("「原始紀錄」是資料表與編號，可在案件歷程或溝通分頁查到原文；補登欄顯示實際記錄時間。")


def comms_ai(conn, tid: int, me: dict, case_id: int, can_edit: bool, key: str = "cai") -> None:
    """AI 溝通摘要（S7-19）：每項結論附原始事件編號；負責業務確認後才採用（寫入案件歷程）。"""
    from . import ai_insights as AI
    from .ai_ui import _key
    facts = W.comms_facts(conn, tid, case_id)
    api, model = _key()
    st.caption("依聯絡紀錄與來信整理需求變更、客戶疑慮、承諾與下次聯絡重點；每項結論都要附事件編號（C＝聯絡、S＝來信）。"
               + ("" if api else "　目前未設定 GEMINI_API_KEY，只顯示事件清單。"))
    if st.button("產生溝通摘要", key=f"{key}_go", icon=":material/auto_awesome:"):
        try:
            st.session_state[f"{key}_{case_id}"] = AI.run(conn, tid, me["name"], "溝通摘要", facts, api, model)
        except CaseError as e:
            st.error(str(e))
        except Exception as e:  # noqa: BLE001
            st.error(f"產生失敗：{type(e).__name__}")
    r = st.session_state.get(f"{key}_{case_id}")
    if r:
        if r["缺項"]:
            st.warning("缺項：" + "；".join(r["缺項"]))
        if r["草稿"]:
            ok, bad = W.cited_ok(r["草稿"], facts)
            with st.container(border=True):
                st.markdown(safe_text(r["草稿"]).replace("\n", "  \n"))
            if not ok:
                st.error("有結論沒有附事件編號，或引用不存在的事件" + (f"：{'、'.join(bad)}" if bad else "") + "，不能採用。")
            elif can_edit and st.button("確認採用（寫入案件歷程）", key=f"{key}_ok", type="primary"):
                W.adopt_summary(conn, tid, case_id, me["name"], r["草稿"], facts)
                st.success("已採用，可在時間軸與歷程查到。")
            elif not can_edit:
                st.caption("只有負責業務可以確認採用。")
        with st.popover("查看事件清單"):
            st.dataframe(pd.DataFrame(facts["事件"]), hide_index=True, width="stretch")


def quote_summary(q, budget: str = "") -> None:
    """雙欄報價的右欄（S7-15）：未稅、含稅、成本、毛利與折扣固定顯示，修改數量後同步更新。"""
    st.markdown(STICKY_CSS, unsafe_allow_html=True)
    with st.container(key="quote_summary", border=True):
        st.markdown("**報價摘要**")
        disc = (q.suggested_ex_tax - q.price_ex_tax) / q.suggested_ex_tax if q.suggested_ex_tax else 0
        rows = [("未稅", f"{q.price_ex_tax:,}"), ("含稅", f"{q.total_incl_tax:,}"), ("成本", f"{q.cost:,}"),
                ("毛利", f"{q.price_ex_tax - q.cost - q.mgmt_fee:,}（{q.margin:.1%}）"),
                ("折扣（對建議價）", f"{disc:.1%}" if disc > 0 else "無")]
        if budget:
            rows.append(("客戶預算", str(budget)))
        for k, v in rows:
            a, b = st.columns([2, 3])
            a.caption(k)
            b.markdown(f"**{v}**")


# ---------- 業務主管 ----------
@st.dialog("交辦", width="large")
def assign_dialog(conn, tid, me, today, case_id=None, title=""):
    """交辦側欄（M7-12）：在原列表上開啟，關閉後列表、排序與捲動位置都保留。"""
    from . import manager_pages as MP
    MP._new_assignment(conn, tid, me, today, f"dlg_{case_id or 'n'}", case_id, "交辦", title)


def decision_center(conn, cfg, tid: int, me: dict, today: date, key: str = "dc") -> None:
    """決策中心（M7-11）：待核准、重大異常、待複核、待分派；同案多事項合併並保留每項原因。"""
    g = W.decision_center(conn, cfg, tid, me, today)
    tabs = st.tabs([f"{k} {len(v)}" for k, v in g.items()])
    for tab, (k, rows) in zip(tabs, g.items()):
        with tab:
            if not rows:
                st.caption("沒有事項。")
            for i, r in enumerate(rows):
                with st.container(border=True):
                    st.markdown(f"**{safe_text(r['案號'])} {safe_text(r['客戶'])}**　{r['事項數']} 項"
                                + (f"　{money(r['金額'])}" if r.get("金額") else "") + (f"　期限 {r['期限']}" if r["期限"] else ""))
                    for x in r["原因"]:
                        st.caption("• " + safe_text(x))
                    with st.container(horizontal=True):
                        if r.get("case_id"):
                            st.button("開啟案件", key=f"{key}_{k}_o_{i}", on_click=TU.open_case,
                                      args=(r["case_id"], "總覽", "風險與交辦"))
                            if st.button("交辦", key=f"{key}_{k}_a_{i}"):
                                assign_dialog(conn, tid, me, today, r["case_id"], r["原因"][0][:40])
                        if r.get("assignment_id") and st.button("檢查回報", key=f"{key}_{k}_c_{i}"):
                            st.session_state[f"{key}_chk"] = r["assignment_id"]
                    if st.session_state.get(f"{key}_chk") == r.get("assignment_id") and r.get("assignment_id"):
                        report_check(conn, tid, me, r["assignment_id"], f"{key}_rc_{i}")


def report_check(conn, tid: int, me: dict, aid: int, key: str) -> None:
    """AI 回報檢查（M7-19）：規則先比對要求與回報，附原文；AI 可補充說明。不會自動結案。"""
    from . import ai_ui
    rc = W.report_check(conn, tid, aid)
    st.markdown("**回報檢查**（只供主管核對，不會自動結案）")
    st.dataframe(pd.DataFrame(rc["逐項"]), hide_index=True, width="stretch")
    if rc["缺漏"]:
        st.warning("可能缺漏：" + "、".join(rc["缺漏"]) + "。可在下方「退回補充」要求補齊。")
    a, b = st.columns(2)
    a.text_area("交辦原文", rc["交辦"]["要求原文"], disabled=True, key=f"{key}_req")
    b.text_area("回報原文", rc["回報原文"] or "（尚未回報）", disabled=True, key=f"{key}_rep")
    ai_ui.panel(conn, tid, me["name"], f"{key}_ai", [("回報檢查", lambda: rc)], title="AI 回報檢查")


def responsibility_chart(conn, cfg, tid: int, today: date, key: str = "rsp") -> None:
    """責任分布圖（M7-13）：業務、主管、企業管理者、等待客戶、未分派；點選後明細合計與整體待辦對帳。"""
    from . import team as TM
    rc = TM.todo_reconcile(conn, cfg, tid, today)
    df = pd.DataFrame({"責任": list(rc["分列"]), "筆數": list(rc["分列"].values())}).set_index("責任")
    st.bar_chart(df, horizontal=True, height=200)
    st.caption(f"合計 {sum(rc['分列'].values())} 筆＝全部待辦 {rc['全部']} 筆。")
    pick = st.segmented_control("查看明細", list(rc["分列"]), key=key,
                                format_func=lambda k: f"{k} {rc['分列'][k]}")
    if pick:
        rows = [r for r in rc["明細"] if r["當前責任"] == pick]
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch") if rows else st.caption("沒有這類待辦。")


def heatmap(conn, cfg, tid: int, today: date, key: str = "hm") -> None:
    """工作負荷熱力圖（M7-14）：顏色搭配數字；選人員與日期查看當日任務。"""
    h = W.heatmap(conn, cfg, tid, today)
    if not h["人員"]:
        st.caption("沒有在職業務。")
        return
    data = {c: [len(h["格"][n][c]) for n in h["人員"]] for c in h["欄"]}
    df = pd.DataFrame(data, index=h["人員"])
    df.columns = [c if len(c) != 10 else c[5:] for c in df.columns]
    top = max(1, int(df.to_numpy().max()))

    def color(v):
        if not v:
            return ""
        a = 0.15 + 0.6 * v / top
        return f"background-color: rgba(220, 80, 60, {a:.2f}); font-weight: 600"
    st.dataframe(df.style.map(color), width="stretch")
    st.caption("數字為待辦筆數，顏色越深越多；「逾期」與「無期限」各自成欄，等待客戶回覆不列入。")
    a, b = st.columns(2)
    who = a.selectbox("人員", h["人員"], key=f"{key}_p")
    col = b.selectbox("日期", h["欄"], key=f"{key}_d")
    rows = h["格"][who][col]
    if rows:
        st.dataframe(pd.DataFrame([{k: t[k] for k in ("案號", "客戶", "事件", "期限", "原因")} for t in rows]),
                     hide_index=True, width="stretch")
    else:
        st.caption(f"{who} 在「{col}」沒有待辦。")


def opportunity_board(conn, cfg, tid: int, today: date) -> None:
    """商機看板（M7-15）：高價值案件依階段分欄，分開列客戶預算與已核准報價。"""
    b = W.opportunity_board(conn, cfg, tid, today)
    st.caption(f"門檻：客戶預算或已核准報價 ≥ {money(b['門檻'])}。預算是客戶說的數字，不等於報價或成交。")
    cols = st.columns(len(b["欄"]))
    for col, (stage, rows) in zip(cols, b["欄"].items()):
        with col:
            st.markdown(f"**{stage}** {len(rows)}")
            for i, r in enumerate(rows):
                with st.container(border=True):
                    st.markdown(f"**{safe_text(r['客戶'])}**  \n{safe_text(r['案號'])}｜{safe_text(r['負責'])}")
                    st.caption(f"客戶預算 {money(r['客戶預算'])}  \n已核准報價 {money(r['已核准報價'])}  \n風險：{safe_text(r['風險'])}")
                    st.button("開啟", key=f"ob_{stage}_{i}", type="tertiary", on_click=TU.open_case,
                              args=(r["case_id"], "總覽", "經營總覽"))


def shortcut_bar(conn, cfg, tid: int, me: dict, today: date, key: str = "sc") -> None:
    """主管快捷列（M7-16）：選定案件後依職權與案件狀態只顯示適用的操作。"""
    cases = [dict(r) for r in conn.execute("SELECT id, case_no, company_name, owner, needs_review FROM cases"
                                           " WHERE tenant_id=? AND stage NOT IN ('簽約','未成交') ORDER BY case_no", (tid,))]
    a, b = st.columns([2, 5], vertical_alignment="bottom")
    c = a.selectbox("快捷操作的案件", [None, *cases], key=f"{key}_c",
                    format_func=lambda r: "（不指定案件）" if r is None else f"{r['case_no']} {r['company_name']}")
    if c is not None:
        c["_review"] = bool(conn.execute("SELECT 1 FROM assignments WHERE case_id=? AND status='待複核'", (c["id"],)).fetchone())
    with b.container(horizontal=True):
        for label, act in W.shortcuts(me["role"], c):
            if st.button(label, key=f"{key}_{act}"):
                if act == "assign":
                    assign_dialog(conn, tid, me, today, c["id"] if c else None)
                elif act == "open":
                    TU.open_case(c["id"], "總覽", "風險與交辦")
                    st.rerun()
                elif act in ("owner", "intervene"):
                    TU.open_case(c["id"], "總覽", "風險與交辦")
                    st.session_state["case_focus"] = "分工"
                    st.rerun()
                elif act == "remind":
                    TU.open_case(c["id"], "總覽", "風險與交辦")
                    st.session_state["case_focus"] = "進度"
                    st.rerun()
                elif act == "review":
                    st.session_state["workspace_page"] = "風險與交辦"
                    st.rerun()


def assign_ai(conn, cfg, tid: int, me: dict, today: date, key: str = "aai") -> None:
    """AI 分派建議（M7-18）：規則分數與原因先列出，AI 可補充理由；主管可調整或不採用。"""
    from . import ai_ui
    from . import team as TM
    cases = [dict(r) for r in conn.execute("SELECT id, case_no, company_name, owner FROM cases WHERE tenant_id=?"
                                           " AND stage NOT IN ('簽約','未成交') ORDER BY case_no", (tid,))]
    if not cases:
        st.caption("沒有進行中案件。")
        return
    c = st.selectbox("案件", cases, key=f"{key}_c", format_func=lambda r: f"{r['case_no']} {r['company_name']}（{r['owner'] or '未分派'}）")
    f = W.assign_facts(conn, cfg, tid, c["id"], today)
    st.caption(f["規則"])
    st.dataframe(pd.DataFrame(f["候選人"]), hide_index=True, width="stretch")
    ai_ui.panel(conn, tid, me["name"], f"{key}_ai_{c['id']}", [("分派建議", lambda: f)], title="AI 分派建議")
    names = [p["業務"] for p in f["候選人"]]
    if names:
        x, y, z = st.columns([2, 3, 1], vertical_alignment="bottom")
        to = x.selectbox("採用或調整", names, key=f"{key}_to")
        why = y.text_input("原因", key=f"{key}_why", placeholder="例如：同客戶經驗、工作量較輕")
        if z.button("分派", key=f"{key}_go"):
            try:
                TM.assign(conn, tid, [c["id"]], to, me["name"], me["role"], why or "依分派建議")
                st.session_state["_flash"] = f"已分派 {c['case_no']} 給 {to}"
                st.rerun()
            except CaseError as e:
                st.error(str(e))


# ---------- 總經理 ----------
def scenario_chart(conn, cfg, tid: int, today: date) -> None:
    """情境比較圖（G7-12）：長條、文字與數字並列，附假設、涵蓋率與資料範圍。"""
    from . import datascope as DS
    from . import management as M
    exp = M.expected_won(conn, cfg, tid, today)
    sus = [r["id"] for r in DS.listing(conn, tid) if r["狀態"].startswith("疑似")]
    excl = None
    if sus:
        with DS.scenario(out_ids=sus):
            excl = M.expected_won(conn, cfg, tid, today)
    sc = M.scenarios(exp, excl)
    if all(r["預估"] is None for r in sc):
        st.info("三種情境都無法估算：沒有已核准報價的進行中案件。")
    else:
        data = {"包含疑似案": [r["預估"] or 0 for r in sc]}
        if excl is not None:
            data["排除疑似案"] = [r["排除疑似案後"] or 0 for r in sc]
        st.bar_chart(pd.DataFrame(data, index=[r["情境"] for r in sc]), stack=False, height=240)
    for r in sc:
        st.caption(f"**{r['情境']}**：{money(r['預估']) if r['預估'] is not None else '無法估算'}"
                   + (f"（排除疑似案 {money(r['排除疑似案後']) if r['排除疑似案後'] is not None else '無法估算'}）"
                      if "排除疑似案後" in r else "") + f"｜{r['假設']}｜{r['涵蓋']}｜{r['排除']}")
    st.caption("資料範圍：本公司進行中的正式案件；金額為最新核准報價含稅 × 成交機率。")


def completeness(conn, cfg, tid: int, today: date) -> None:
    """完整度儀表板（G7-13）：逐項展開分母與未完成案件。"""
    c = W.completeness(conn, cfg, tid, today)
    cols = st.columns(len(c["項目"]))
    for col, r in zip(cols, c["項目"]):
        col.metric(f"{r['項目']}完整率", r["完整率"], f"{r['完成']}／{r['分母']} 件", delta_color="off", border=True)
    for r in c["項目"]:
        if r["未完成案件"]:
            with st.expander(f"缺{r['項目']}：{len(r['未完成案件'])} 件"):
                for i, x in enumerate(r["未完成案件"]):
                    st.button(f"{x['案號']} {x['客戶']}", key=f"cmp_{r['項目']}_{i}", type="tertiary",
                              on_click=TU.open_case, args=(x["case_id"], "總覽", "經營總覽"))


def manager_table(conn, tid: int, today: date) -> None:
    """主管責任表（G7-14）。"""
    rows = W.manager_responsibility(conn, tid, today)
    if not rows:
        st.caption("沒有在職的業務主管。")
        return
    st.dataframe(pd.DataFrame([{k: v for k, v in r.items() if k != "明細"} for r in rows]), hide_index=True, width="stretch")
    for r in rows:
        if r["明細"]:
            with st.expander(f"{r['主管']} 的未完成事項"):
                for x in r["明細"]:
                    st.caption("• " + safe_text(x))


def anomaly_panel(conn, cfg, tid: int, me: dict, today: date) -> None:
    """重大異常面板（G7-15）。"""
    rows = W.anomaly_panel(conn, cfg, tid, me, today)
    if not rows:
        st.success("目前沒有重大異常。")
        return
    for i, r in enumerate(rows):
        with st.container(border=True):
            st.markdown(f"**{safe_text(r['案號'])} {safe_text(r['客戶'])}**　{money(r['金額']) if r['金額'] else '影響金額尚未評估'}"
                        + (f"（{safe_text(r['金額意義'])}）" if r["金額"] else "") + f"　負責主管：{safe_text(r['負責主管'])}")
            a, b, c = st.columns(3)
            a.markdown("**風險摘要**")
            for x in r["風險摘要"]:
                a.caption("• " + safe_text(x))
            b.markdown("**歷史處理**")
            for x in r["歷史處理"] or ["尚無紀錄"]:
                b.caption("• " + safe_text(x))
            c.markdown("**決策與交辦**")
            for x in (r["決策"] + r["交辦"]) or ["尚無"]:
                c.caption("• " + safe_text(x))
            st.caption("操作前提醒：" + r["操作影響"])
            if r["case_id"]:
                st.button("開啟案件處理", key=f"anm_{i}", on_click=TU.open_case, args=(r["case_id"], "總覽", "經營總覽"))


def approval_timeline(conn, tid: int, case_id: int) -> None:
    """報價簽核時間軸（G7-16）。"""
    tl = W.approval_timeline(conn, tid, case_id)
    if not tl:
        st.caption("這個案件還沒有報價簽核紀錄。")
        return
    for v in tl:
        st.markdown(f"**{v['版本']}**" + (f"　未稅 {v['未稅']:,}" if v["未稅"] is not None else ""))
        st.dataframe(pd.DataFrame(v["步驟"]), hide_index=True, width="stretch")


PROJECT_CSS = """<style>
section[data-testid="stSidebar"], header[data-testid="stHeader"] {display: none !important;}
.block-container {max-width: 100% !important; padding-top: 1rem !important;}
[data-testid="stMetricValue"] {font-size: 3rem !important;}
</style>"""


def projection(conn, cfg, tid: int, me: dict, today: date) -> None:
    """投影模式（G7-17）：隱藏側欄與操作，放大主要數值；仍顯示基準日與疑似資料提醒。"""
    from . import datascope as DS
    from . import management as M
    from . import workdate as WD
    st.markdown(PROJECT_CSS, unsafe_allow_html=True)
    ov = M.overview(conn, cfg, tid, today)
    fs = M.forecast_state(ov["預估成交"])
    sus = [r for r in DS.listing(conn, tid) if r["狀態"].startswith("疑似")]
    st.caption(f"基準日 {today}" + ("（展示模擬日期）" if today != WD.real_today() else "（今天）")
               + (f"｜⚠ 疑似測試案 {len(sus)} 件尚未分類，數字可能偏高" if sus else ""))
    c = st.columns(3)
    c[0].metric("本月成交", money(ov["成交金額"]), f"{ov['成交件數']} 件", delta_color="off")
    c[1].metric("達成率", "未設定目標" if ov["達成率"] is None else f"{ov['達成率']}%")
    c[2].metric("預估成交", fs["顯示"], fs["涵蓋"], delta_color="off")
    scenario_chart(conn, cfg, tid, today)
