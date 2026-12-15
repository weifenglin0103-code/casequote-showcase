"""待辦與跟進的共用畫面元件：工作摘要、優先待辦、常用操作、快速聯絡紀錄、個人業績。

工作台、待辦頁、看板與案件頁都用這裡的元件，分類與數字才會一致。
"""
from __future__ import annotations

import urllib.parse
from datetime import date, datetime, timedelta

import pandas as pd
import streamlit as st

from . import contacts as K
from . import todos as T
from .autoassign import safe_text
from .cases import CaseError, field_views, get_case

BUCKET_LABEL = {"逾期": "逾期", "今日": "今日", "未來3天": "未來 3 天", "之後": "之後", "無期限": "無期限",
                T.WAITING: "等待回覆"}
TONE = {"逾期": "red", "今日": "orange", "未來3天": "blue", "之後": "gray", "無期限": "violet", T.WAITING: "green"}


# ---------- 導覽 ----------
def _set(**kv):
    for k, v in kv.items():
        if v is None:
            st.session_state.pop(k, None)
        else:
            st.session_state[k] = v


def remember_return(page: str, flt: str | None = None, case_id: int | None = None):
    st.session_state["return_to"] = {"page": page, "filter": flt, "case_id": case_id}


def open_case(case_id: int, tab: str = "總覽", back_page: str | None = None, back_filter: str | None = None):
    if back_page:
        remember_return(back_page, back_filter, case_id)
    _set(focus_case=case_id, case_tab=tab, workspace_page="案件頁")
    for k in ("rq", "dg", "qt", "cp"):
        st.session_state.pop(k, None)


def open_todo(t: dict, back_page: str | None = None, back_filter: str | None = None):
    """依待辦的處理頁開啟：案件頁直接開到對應分頁；其他頁面帶入案件。"""
    if back_page:
        remember_return(back_page, back_filter, t["case_id"])
    st.session_state["focus_case"] = t["case_id"]
    for k in ("rq", "dg", "qt", "cp"):
        st.session_state.pop(k, None)
    if t.get("定位"):
        st.session_state["case_focus"] = t["定位"]
        if t["定位"] == "交辦":      # 主管要求回報：帶入待辦的原因與期限（M3-02、M3-11）
            st.session_state["assign_prefill"] = {
                "case_id": t["case_id"], "title": f"請回報「{t['事件']}」處理進度",
                "detail": f"{t['原因']}；下一步：{t['下一步']}", "owner": t.get("責任人")}
    if t["處理頁"] == "案件頁":
        _set(case_tab=t["分頁"], workspace_page="案件頁")
    else:
        st.session_state["workspace_page"] = t["處理頁"]


def open_filter(bucket: str):
    _set(todo_filter=bucket, workspace_page="待辦與期限")


def go_back():
    r = st.session_state.pop("return_to", None)
    if not r:
        return
    st.session_state["workspace_page"] = r["page"]
    if r.get("filter"):
        st.session_state["todo_filter"] = r["filter"]
    st.session_state["scroll_to_case"] = r.get("case_id")


def back_button(key: str):
    """處理完後回到原本的待辦篩選與位置。"""
    r = st.session_state.get("return_to")
    if r:
        label = f"回到{r['page']}" + (f"（{BUCKET_LABEL.get(r['filter'], r['filter'])}）" if r.get("filter") else "")
        st.button(label, key=key, icon=":material/arrow_back:", on_click=go_back)


def scroll_target():
    """回到清單時捲到剛處理的案件。"""
    cid = st.session_state.pop("scroll_to_case", None)
    if not cid:
        return
    from .ui import run_js
    run_js(f"""<script>setTimeout(function(){{var d=(window.parent||window).document;
      var el=d.querySelector('.st-key-todo_{int(cid)}'); if(el) el.scrollIntoView({{behavior:'smooth',block:'center'}});}},400);</script>""")


# ---------- 工作摘要 ----------
def summary_bar(sm: dict, key: str, current: str | None = None):
    """逾期／今日／未來 3 天／無期限／等待回覆，點數字開啟對應清單。等待回覆另計、不重複加總。"""
    cols = st.columns(5)
    for col, b in zip(cols, ("逾期", "今日", "未來3天", "無期限", T.WAITING)):
        with col:
            st.button(f"{BUCKET_LABEL[b]}\n\n**{sm.get(b, 0)}**", key=f"{key}_{b}", width="stretch",
                      type="primary" if current == b else "secondary", on_click=open_filter, args=(b,),
                      help="寄出後等待客戶回覆中的事項，可能跨越各期限分類，另外計算" if b == T.WAITING else
                      f"點開查看「{BUCKET_LABEL[b]}」的待辦")
    tot = sum(sm.get(b, 0) for b in ("逾期", "今日", "未來3天", "無期限"))
    if tot and sm.get("無期限"):      # 無期限比例與統計範圍（M5-04）
        st.caption(f"以上是待辦「筆數」（共 {tot} 筆，不含等待回覆）；未設期限 {sm['無期限']}／{tot}＝"
                   f"{sm['無期限'] / tot:.1%}，可在待辦頁篩「無期限」後批次設定期限。決策清單以「事項／案件」計，數字不同屬正常。")


def due_text(t: dict) -> str:
    if not t["期限"]:
        return "未設定期限"
    if t["逾期天數"]:
        return f"{t['期限']}（逾期 {t['逾期天數']} 天）"
    left = t.get("剩餘天數")       # 相對時間旁一律附日期，跨日後依工作基準日重算（S4-10）
    if left == 0:
        return f"{t['期限']}（今天）"
    if left:
        return f"{t['期限']}（剩 {left} 天）"
    return t["期限"]


# ---------- 優先待辦（同案合併） ----------
def owner_label(conn, case_id: int) -> str:
    """負責人顯示：暫定負責人加註「（暫定）」，確認後顯示正式負責人。"""
    c = conn.execute("SELECT owner, needs_review FROM cases WHERE id=?", (case_id,)).fetchone()
    if c is None or not c["owner"]:
        return "未分派"
    return f"{c['owner']}（暫定）" if c["needs_review"] else c["owner"]


def viewer_role(conn, tid: int, actor: str) -> str:
    r = conn.execute("SELECT role FROM staff WHERE tenant_id=? AND name=?", (tid, actor)).fetchone()
    return r["role"] if r else ""


def managers_of(conn, tid: int) -> set[str]:
    return {r["name"] for r in conn.execute("SELECT name FROM staff WHERE tenant_id=? AND role IN ('業務主管','總經理')",
                                            (tid,))}


def for_viewer(conn, tid: int, actor: str, t: dict) -> dict:
    """依檢視者角色換成可完成的動作。"""
    c = conn.execute("SELECT owner FROM cases WHERE id=?", (t["case_id"],)).fetchone()
    return T.role_action(t, viewer_role(conn, tid, actor), bool(c and c["owner"] == actor))


def priority_list(conn, tid: int, actor: str, groups: list[dict], today: date, key: str, page: str,
                  flt: str | None = None, limit: int | None = None, can_act: bool = True, show_primary: bool = True):
    shown = groups[:limit] if limit else groups
    if not shown:
        st.success("沒有需要處理的待辦。")
        return
    for g in shown:
        p = for_viewer(conn, tid, actor, g["primary"])
        with st.container(border=True, key=f"todo_{g['case_id']}" if key == "main" else None):
            top, btn = st.columns([5, 2], vertical_alignment="center")
            top.markdown(f"**{safe_text(g['客戶'])}**　:gray[{safe_text(g['案號'])}・負責 {safe_text(owner_label(conn, g['case_id']))}]")
            if show_primary:
                btn.button(p["處理"], key=f"{key}_go_{g['case_id']}", type="primary", width="stretch",
                           icon=":material/arrow_forward:", on_click=open_todo, args=(p, page, flt))
            if g.get("前置條件"):
                st.caption(f":material/link: {safe_text(g['前置條件'])}")
            rv = conn.execute("SELECT needs_review FROM cases WHERE id=?", (g["case_id"],)).fetchone()
            if rv and rv["needs_review"] and p["事件"] != "人工核對":
                st.caption(":material/info: 正式負責人由主管核對中；不影響聯絡客戶，跟進照常進行。")
            for t in g["items"]:
                b = t["分類"]
                st.markdown(f":{TONE[b]}-badge[{BUCKET_LABEL[b]}] **{t['事件']}**　{safe_text(t['原因'])}  \n"
                            f":gray[期限 {due_text(t)}｜下一步：{safe_text(t['下一步'])}]")
            nodue = [t for t in g["items"] if not t["期限"]]
            if can_act and nodue:      # 無期限快捷設定（S6-08）與不設期限原因（M6-04）
                with st.popover(f"設定期限（{len(nodue)} 項未設）", icon=":material/event:"):
                    opt = st.radio("期限", ["今天", "明天", "三天內", "下週", "自訂日期", "暫不設定"], horizontal=True,
                                   key=f"{key}_dq_{g['case_id']}")
                    days = {"今天": 0, "明天": 1, "三天內": 3, "下週": 7}.get(opt)
                    d_ = None
                    why = ""
                    if opt == "自訂日期":
                        d_ = st.date_input("日期", value=today + timedelta(days=2), min_value=today, key=f"{key}_dqd_{g['case_id']}")
                    elif days is not None:
                        d_ = today + timedelta(days=days)
                    else:
                        why = st.selectbox("不設期限的原因", T.NO_DUE_REASONS, key=f"{key}_dqr_{g['case_id']}")
                    if st.button("套用", key=f"{key}_dqok_{g['case_id']}", type="primary"):
                        try:
                            T.set_due(conn, tid, [(g["case_id"], t["事件"]) for t in nodue], actor,
                                      viewer_role(conn, tid, actor), d_, f"刻意不設期限：{why}" if why else "")
                            st.rerun()
                        except CaseError as e:
                            st.error(str(e))
            if show_primary and len(g["items"]) > 1:    # 說明為什麼主按鈕先做這件（S5-03）
                st.caption(f":material/help: 先「{p['處理']}」：「{p['事件']}」期限最早、影響最大；其他事項可用下方按鈕處理。")
            if can_act:
                a1, a2, a3 = st.columns(3)
                other = next((t for t in g["items"] if t["事件"] != p["事件"]), None)
                if other is not None:      # 第二件事用具體名稱，不再出現與主按鈕重複的「立即處理」
                    o = for_viewer(conn, tid, actor, other)
                    a1.button(f"{o['處理']}（{o['事件']}）", key=f"{key}_now_{g['case_id']}", width="stretch",
                              on_click=open_todo, args=(o, page, flt))
                elif not show_primary:
                    a1.button(p["處理"], key=f"{key}_now_{g['case_id']}", width="stretch", on_click=open_todo,
                              args=(p, page, flt))
                with a2.popover("稍後提醒", width="stretch"):
                    until = st.date_input("到這天再提醒", value=today + timedelta(days=1), min_value=today + timedelta(days=1),
                                          key=f"{key}_sz_{g['case_id']}")
                    evs = [t["事件"] for t in g["items"]]
                    which = st.multiselect("哪些事項", evs, default=evs, key=f"{key}_szw_{g['case_id']}")
                    if st.button("確定", key=f"{key}_szok_{g['case_id']}", type="primary"):
                        for e in which:
                            K.snooze(conn, tid, g["case_id"], e, until, actor)
                        st.toast(f"已延到 {until} 再提醒")
                        st.rerun()
                a3.button("安排下次跟進", key=f"{key}_nf_{g['case_id']}", width="stretch", on_click=open_case,
                          args=(g["case_id"], "溝通", page, flt))


def todo_table(rows: list[dict]):
    df = pd.DataFrame(rows)
    df["期限"] = [due_text(t) for t in rows]
    st.dataframe(df[["分類", "期限", "案號", "客戶", "責任人", "事件", "原因", "下一步"]], width="stretch",
                 hide_index=True)


# ---------- 常用操作 ----------
def quick_actions(key: str, case_id: int | None = None):
    """新增案件、客戶、跟進紀錄、報價、資料匯入。從案件進來會帶入該案。"""
    def go(page, tab=None):
        if case_id:
            st.session_state["focus_case"] = case_id
            for k in ("rq", "dg", "qt", "cp"):
                st.session_state.pop(k, None)
        if tab:
            st.session_state["case_tab"] = tab
        st.session_state["workspace_page"] = page

    items = [("新增案件", "add_notes", "登錄單筆來源", None), ("客戶", "contacts", "客戶主檔", None),
             ("跟進紀錄", "call", "案件頁", "溝通"), ("報價", "calculate", "報價試算", None),
             ("資料匯入", "upload_file", "批次匯入與歸案", None)]
    with st.container(horizontal=True):
        for label, icon, page, tab in items:
            st.button(label, key=f"{key}_qa_{label}", icon=f":material/{icon}:", on_click=go, args=(page, tab))


# ---------- 案件資訊 ----------
def contact_info(conn, cfg, tid: int, case_id: int) -> dict:
    vals = {}
    for v in field_views(conn, cfg, tid, case_id):
        val = v.confirmed if v.status == "已確認" else v.suggested
        if val not in (None, ""):
            vals[v.field.code] = val
    case = get_case(conn, tid, case_id)
    return {"窗口": vals.get("contact_name") or "", "電話": vals.get("contact_phone") or "",
            "信箱": vals.get("contact_email") or case["contact_email"] or "",
            "地點": vals.get("site_address") or vals.get("venue") or ""}


def contact_links(info: dict, key: str):
    """手機上一鍵撥號、開地圖、寄信。"""
    with st.container(horizontal=True):
        if info["電話"]:
            tel = "".join(ch for ch in str(info["電話"]) if ch.isdigit() or ch == "+")
            st.link_button(f"撥號 {info['電話']}", f"tel:{tel}", icon=":material/call:")
        if info["地點"]:
            st.link_button("開啟地圖", "https://www.google.com/maps/search/?api=1&query=" +
                           urllib.parse.quote(str(info["地點"])), icon=":material/map:")
        if info["信箱"]:
            st.link_button("寫信", f"mailto:{info['信箱']}", icon=":material/mail:")


# ---------- 快速聯絡紀錄 ----------
def contact_form(conn, cfg, tid: int, case_id: int, actor: str, today: date, key: str, can_edit: bool,
                 gemini_key: str = "", gemini_model: str = ""):
    """一個畫面完成：記錄客戶回覆、安排下次聯絡、同步待辦與行事曆。重新整理或重送不會重複新增。"""
    if not can_edit:
        st.caption("只有負責業務可以新增聯絡紀錄。")
        return
    info = contact_info(conn, cfg, tid, case_id)
    tok_key = f"{key}_token_{case_id}"
    if tok_key not in st.session_state:
        st.session_state[tok_key] = K.new_token()
    from zoneinfo import ZoneInfo
    from .workdate import tz_name
    when = datetime.combine(today, datetime.now(ZoneInfo(tz_name())).time().replace(second=0, microsecond=0))
    st.caption(f"窗口：{safe_text(info['窗口'] or '（未登記）')}　時間：{when:%Y-%m-%d %H:%M}（自動帶入，依工作基準日與台北時間）")
    contact_links(info, f"{key}_links")
    sum_key = f"{key}_summary_{case_id}"
    if gemini_key and hasattr(st, "audio_input"):
        audio = st.audio_input("語音輸入（轉成文字後請先核對再儲存）", key=f"{key}_audio_{case_id}")
        if audio is not None and st.button("轉成文字", key=f"{key}_stt_{case_id}", icon=":material/mic:"):
            from .ai_assist import transcribe
            try:
                with st.spinner("轉換中…"):
                    st.session_state[sum_key] = transcribe(audio.getvalue(), "voice.wav", gemini_key, gemini_model)
                st.info("已轉成文字，請核對後再儲存。")
            except CaseError as e:
                st.error(str(e))
            except Exception as e:  # noqa: BLE001
                st.error(f"語音轉文字失敗：{type(e).__name__}")
    with st.form(f"{key}_form_{case_id}", clear_on_submit=False, border=False):
        ch = st.segmented_control("管道", K.CHANNELS, default="電話", key=f"{key}_ch_{case_id}")
        summary = st.text_area("溝通摘要", key=sum_key, height=100, placeholder="客戶說了什麼、確認了哪些事")
        c1, c2 = st.columns(2)
        intent = c1.selectbox("客戶意願", K.INTENTS, index=3, key=f"{key}_intent_{case_id}")
        result = c2.selectbox("結果", K.RESULTS, key=f"{key}_result_{case_id}")
        n1, n2 = st.columns([1, 2])
        plan = n1.checkbox("安排下次跟進", value=True, key=f"{key}_plan_{case_id}")
        nxt = n1.date_input("下次跟進日", value=today + timedelta(days=1), min_value=today, key=f"{key}_next_{case_id}")
        note = n2.text_input("下次要做什麼", key=f"{key}_note_{case_id}", placeholder="例如：明天下午再撥")
        force = n2.checkbox("有排程提醒也照樣儲存", key=f"{key}_force_{case_id}")
        ok = st.form_submit_button("儲存聯絡紀錄", type="primary", icon=":material/save:")
    _quick_result(conn, cfg, tid, case_id, actor, today, when, key)
    if ok and plan and not force:        # 重複聯絡、休假或晚於報價到期時先提示（S3-10）
        warns = K.schedule_conflicts(conn, cfg, tid, case_id, actor, nxt)
        if warns:
            for w in warns:
                st.warning(w)
            st.info("請調整下次跟進日，或勾選「有排程提醒也照樣儲存」後再按儲存。")
            return
    if ok:
        try:
            rid = K.log_contact(conn, tid, case_id, actor, ch or "電話", summary, result, intent=intent, contacted_at=when,
                                token=st.session_state[tok_key], next_on=nxt if plan else None, next_note=note,
                                today=today)
        except CaseError as e:
            st.error(str(e))
            return
        st.session_state[tok_key] = K.new_token()      # 下一筆用新的識別碼
        for k in (sum_key, f"{key}_note_{case_id}"):
            st.session_state.pop(k, None)
        msg = "已記錄" if rid else "這筆已經存過了，沒有重複新增"
        if rid and plan:
            msg += f"；{nxt} 的跟進已排入待辦與行事曆"
        st.session_state["_flash"] = msg
        st.rerun()


def _quick_result(conn, cfg, tid, case_id, actor, today, when, key):
    """快速聯絡結果（S3-08）：未接聽或客戶要改期，選好提醒時間確認後才建立。"""
    with st.container(horizontal=True):
        for label, result, days, note in (("未接聽", "未接聽", 1, "再撥一次"), ("客戶要改期", "約定再聯絡", 3, "依客戶約定時間聯絡")):
            with st.popover(label, icon=":material/schedule:"):
                d = st.date_input("提醒日期", value=today + timedelta(days=days), min_value=today, key=f"{key}_q{result}_d_{case_id}")
                t = st.selectbox("時段", ["上午", "下午", "傍晚"], index=1, key=f"{key}_q{result}_t_{case_id}")
                for w in K.schedule_conflicts(conn, cfg, tid, case_id, actor, d):
                    st.caption(f":material/warning: {w}")
                if st.button("確認建立", key=f"{key}_q{result}_ok_{case_id}", type="primary"):
                    try:
                        K.log_contact(conn, tid, case_id, actor, "電話", f"{label}", result, contacted_at=when,
                                      token=K.new_token(), next_on=d, next_note=f"{t}{note}", today=today)
                        st.session_state["_flash"] = f"已記錄{label}；{d} {t}的提醒已排入待辦"
                        st.rerun()
                    except CaseError as e:
                        st.error(str(e))


def flash():
    msg = st.session_state.pop("_flash", None)
    if msg:
        st.success(msg)


# ---------- 個人業績 ----------
def performance(conn, cfg, tid: int, owner: str | None, today: date, key: str):
    from . import performance as P
    period = st.segmented_control("期間", P.PERIODS, default="本月", key=f"{key}_period") or "本月"
    r = P.personal(conn, cfg, tid, owner, today, period)
    st.caption(f"期間：{r['期間']}" + ("（全公司）" if owner is None else f"（{owner}）"))
    from . import datascope as DS
    _scope = DS.scope_note(conn, tid)
    if _scope:
        (st.warning if DS.including() else st.caption)(_scope)
    cols = st.columns(4)
    cols[0].metric(f"{period}成交", f"{r['成交件數']} 件", f"NT$ {r['成交金額']:,}", delta_color="off",
                   help=P.DEFINITIONS["成交"], border=True)
    from . import management as M
    fs = M.forecast_state(M.expected_won(conn, cfg, tid, today, owner))
    cols[1].metric("預估成交金額", fs["顯示"], fs["涵蓋"], delta_color="off",
                   help=P.DEFINITIONS["預估成交金額"] + "；沒有報價的案件列為無法估算，不當作 0 元", border=True)
    with st.expander(f"預估案件：全部 {fs['總件數']}、可估 {fs['可估']}、不可估 {fs['不可估']}"):    # S5-04
        st.caption(fs["公式"])
        if fs["逐案"]:
            st.dataframe(pd.DataFrame(fs["逐案"]), width="stretch", hide_index=True)
    cols[2].metric("成交率", "—" if r["成交率"] is None else f"{r['成交率']}%", f"結案 {r['結案件數']} 件",
                   delta_color="off", help=P.DEFINITIONS["成交率"], border=True)
    cols[3].metric("平均成交天數", "—" if r["平均成交天數"] is None else f"{r['平均成交天數']} 天",
                   help=P.DEFINITIONS["平均成交天數"], border=True)
    with st.expander("定義與案件明細"):
        for k, v in P.DEFINITIONS.items():
            st.markdown(f"- **{k}**：{v}")
        for name, rows in r["明細"].items():
            st.markdown(f"**{name}**（{len(rows)}）")
            if rows:
                st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    risk = P.churn_risk(conn, cfg, tid, owner, today)
    if risk:
        with st.expander(f"流失預警 · {len(risk)}"):
            st.caption("成交機率偏低或跟進逾期的進行中案件，依據列在右欄；僅供參考，不會自動寄出任何內容。")
            st.dataframe(pd.DataFrame(risk)[["案號", "客戶", "階段", "成交機率", "本階段天數", "依據"]],
                         width="stretch", hide_index=True)
