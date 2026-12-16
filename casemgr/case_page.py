"""案件頁：固定表頭（客戶、案號、階段、負責、下一步）＋分頁（總覽／需求／溝通／報價／附件／歷程）。

從待辦、看板、搜尋進來都會開到對應分頁；處理完可回到原本的待辦篩選與位置。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import pandas as pd
import streamlit as st

from . import contacts as K
from . import quote_tools as QT
from . import todo_ui as TU
from .autoassign import safe_text
from .cases import CaseError, field_views, get_case
from .report import todo_items

TABS = ("總覽", "需求", "溝通", "報價", "附件", "歷程")
STATUS_TONE = {"已確認": "green", "建議值": "orange", "衝突": "red", "缺漏": "red"}


from .display import value_text  # noqa: E402  中文狀態與單位（S4-07、S4-08）


def _fmt(v) -> str:
    if v is None or v == "":
        return ""
    if isinstance(v, list):
        return "、".join(map(str, v))
    return str(v)


def render(conn, cfg, tid: int, me: dict, today: date, is_sales: bool, case_picker, gemini_key: str = "",
           gemini_model: str = ""):
    actor = me["name"]
    from . import insights as IN
    mk = IN.marks(conn, tid, actor, actor if is_sales else None)
    if mk["收藏"] or mk["最近"]:
        with st.container(horizontal=True):
            for r in (mk["收藏"] + [x for x in mk["最近"] if x not in mk["收藏"]])[:6]:
                cur_ = st.session_state.get("focus_case") == r["case_id"]
                st.button(("目前 · " if cur_ else "收藏 · " if r["starred"] else "最近 · ") + f"{r['case_no']} {r['company_name']}",
                          key=f"mk_{r['case_id']}",
                          type="tertiary", on_click=TU.open_case, args=(r["case_id"], "總覽"))
    case = case_picker("cp")
    cid = case["id"]
    IN.mark_viewed(conn, tid, actor, cid)
    conn.commit()
    st.session_state["focus_case"] = cid
    case = get_case(conn, tid, cid)
    from .controls import assert_case_access
    try:                                   # 伺服器端檢查：業務只能開自己負責或協辦的案件
        assert_case_access(conn, tid, case, me)
    except CaseError as e:
        st.error(str(e))
        st.stop()
    can_edit = case["owner"] == actor
    todos = [t for t in TU.T.enrich(todo_items(conn, cfg, tid, today), today) if t["case_id"] == cid]
    groups = TU.T.by_case(todos)
    primary = TU.for_viewer(conn, tid, actor, groups[0]["primary"]) if groups else None
    cnt = TU.T.split_counts(todos, actor, TU.managers_of(conn, tid))
    waiting = [t for t in todos if t["分類"] == TU.T.WAITING]

    # ---------- 固定表頭 ----------
    with st.container(border=True, key="case_header"):
        h1, h2 = st.columns([3, 2], vertical_alignment="center")
        starred = conn.execute("SELECT starred FROM case_marks WHERE tenant_id=? AND staff=? AND case_id=?",
                               (tid, actor, cid)).fetchone()
        hh1, hh2 = h1.columns([6, 1])
        hh1.markdown(f"### {safe_text(case['company_name'])}")
        if hh2.button("★" if starred and starred["starred"] else "☆", key="star", help="收藏／取消收藏"):
            IN.toggle_star(conn, tid, actor, cid)
            st.rerun()
        from .cases import needs_breakdown
        nb = needs_breakdown(conn, cfg, tid, cid)
        budget = next((v.confirmed if v.status == "已確認" else v.suggested for v in field_views(conn, cfg, tid, cid)
                       if v.field.code in ("budget", "budget_ex_tax")), None)
        from .workhub import case_header as _ch       # 固定摘要加入報價版本（S7-13）
        h1.caption(f"{safe_text(case['case_no'])}｜階段 **{case['stage']}**｜負責 {safe_text(TU.owner_label(conn, cid))}"
                   f"｜報價 {_ch(conn, tid, cid, todos)['報價版本']}"
                   + ("" if can_edit else "｜唯讀（非負責業務）"))
        h1.caption(f"預算 {budget_text(budget, case)}｜下次聯絡 {case['next_followup_on'] or '未排定'}"
                   f"｜待辦：我的 {cnt['我的']}、主管 {cnt['主管']}" + (f"、其他 {cnt['其他']}" if cnt["其他"] else "")
                   + f"，全案 {cnt['全案']} 項｜必填：缺漏 {len(nb['缺漏'])}、待確認 {len(nb['待確認'])}、衝突 {len(nb['衝突'])}",
                   help="「我的」與工作台一致，只算你負責的；全案另含主管核對等其他人的事項。")
        # 流程下一步與主按鈕共用同一判斷（S4-02）；到期或逾期的待辦另列在下方，不取代流程狀態
        from .flow import flow_state
        fl = flow_state(conn, cfg, tid, case)
        h2.markdown(f"**下一步**　{safe_text(fl['下一步'])}")
        urgent = primary if primary and primary["分類"] in ("逾期", "今日") else None
        if not fl["完成"]:
            h2.button(fl["處理"], key="ch_flow", type="secondary" if urgent else "primary",
                      on_click=TU.open_todo, args=(fl,), help=fl["依據"] or None)
        if urgent:
            h2.markdown(f":{TU.TONE[urgent['分類']]}-badge[{TU.BUCKET_LABEL[urgent['分類']]}] "
                        f"{urgent['事件']}：{safe_text(urgent['下一步'])}")
            h2.button(urgent["處理"], key="ch_go", type="primary", on_click=TU.open_todo, args=(urgent,))
        elif waiting:
            h2.caption(f"等待客戶回覆（{waiting[0]['期限']} 起追蹤）")
        elif case["next_followup_on"]:
            h2.caption(f"下次跟進 {case['next_followup_on']}：{safe_text(case['next_followup_note'] or '')}")
    TU.back_button("cp_back")
    TU.flash()
    if can_edit and case["needs_review"]:
        st.info("你是**暫定負責人**：可以照常聯絡客戶、記錄溝通、安排跟進、確認需求與建立報價草稿；"
                "**送審、寄出報價、變更負責人與結案**須等主管核對後（或主管授權）才能進行。", icon=":material/badge:")
    if me["role"] in ("業務主管", "總經理") and not can_edit:
        st.caption(":material/lock: 業務資料（需求、聯絡、報價草稿）為唯讀；主管可在「總覽」指定負責人、調整分工、交辦或標記風險，"
                   "在「核准與寄送」審核報價。")
    if st.session_state.get("case_focus") in ("分工", "交辦", "進度"):
        st.session_state["case_tab"] = "總覽"

    if st.session_state.get("case_tab") not in TABS:
        st.session_state["case_tab"] = "總覽"
    tab = st.segmented_control("分頁", TABS, key="case_tab", label_visibility="collapsed") or "總覽"

    if tab == "總覽":
        _overview(conn, cfg, tid, case, groups, waiting, today, actor, can_edit, me)
    elif tab == "需求":
        _needs(conn, cfg, tid, case)
    elif tab == "溝通":
        _comms(conn, cfg, tid, case, today, actor, can_edit, gemini_key, gemini_model)
    elif tab == "報價":
        _quotes(conn, cfg, tid, case, today, actor, can_edit)
    elif tab == "附件":
        _attachments(conn, tid, case, actor, can_edit)
    else:
        _history(conn, tid, case)


def _overview(conn, cfg, tid, case, groups, waiting, today, actor, can_edit, me):
    st.markdown("**待辦**")
    if groups:
        TU.priority_list(conn, tid, actor, groups, today, "cv", "案件頁", can_act=can_edit, show_primary=False)
    else:
        st.caption("這個案件目前沒有待辦。")
    for w in waiting:
        st.caption(f"等待回覆：{safe_text(w['原因'])}")
    info = TU.contact_info(conn, cfg, tid, case["id"])
    st.markdown("**窗口**")
    st.caption(" ｜ ".join(f"{k} {safe_text(v)}" for k, v in info.items() if v) or "尚未登記窗口資料")
    TU.contact_links(info, "cv_links")
    from .deal_score import score_case
    sc = score_case(conn, cfg, tid, case["id"], today)
    st.markdown(f"**成交機率** {sc['score']}%（{sc['level']}，規則估算，以 {today} 資料計算）")   # M4-07
    st.caption("；".join(sc["factors"]))
    tips = _score_tips(conn, cfg, tid, case, sc)
    if tips:
        st.caption("可改善：" + "；".join(tips))
    from . import ai_insights as AIN
    from . import ai_ui
    cid = case["id"]
    if actor == case["owner"]:        # 業務：預算分析、方案推薦、成交建議（S4-18～20）
        ai_ui.panel(conn, tid, actor, f"ai_s_{cid}", [
            ("預算分析", lambda: AIN.budget_facts(conn, cfg, tid, cid)),
            ("方案推薦", lambda: AIN.plan_facts(conn, cfg, tid, cid)),
            ("成交建議", lambda: AIN.deal_facts(conn, cfg, tid, cid, today))])
    elif me["role"] in ("業務主管", "總經理"):    # 主管：商機策略、毛利分析（M4-18、M4-19）
        ai_ui.panel(conn, tid, actor, f"ai_m_{cid}", [
            ("商機策略", lambda: {**AIN.deal_facts(conn, cfg, tid, cid, today),
                              "預算對照": AIN.budget_facts(conn, cfg, tid, cid).get("預算對照")}),
            ("毛利分析", lambda: AIN.margin_facts(conn, cfg, tid, cid))])
    if actor == case["owner"]:
        _budget_status(conn, tid, case, actor)
        _help_box(conn, tid, case, today, actor)
    elif me["role"] in ("業務主管", "總經理"):
        _progress_box(conn, tid, case, today, me)
    _test_flag(conn, tid, case, me)
    _people(conn, cfg, tid, case, today, me)
    _assignments(conn, tid, case, today, me)
    if can_edit:
        imp = st.toggle("重要客戶（久未聯絡會提醒關係維護）", value=bool(case["important"]), key=f"imp_{case['id']}")
        if imp != bool(case["important"]):
            conn.execute("UPDATE cases SET important=? WHERE id=?", (int(imp), case["id"]))
            conn.commit()
            st.rerun()
    st.markdown("**常用操作**")
    TU.quick_actions("cv", case["id"])


def _needs(conn, cfg, tid, case):
    rows = []
    for v in field_views(conn, cfg, tid, case["id"]):
        val = v.confirmed if v.status == "已確認" else v.suggested
        rows.append({"欄位": v.field.label, "必填": "是" if v.field.required else "", "狀態": v.status,
                     "內容": value_text(val, v.field), "說明": v.note or ""})
    df = pd.DataFrame(rows)
    pending = df[(df["狀態"] != "已確認") & (df["必填"] == "是")]
    if len(pending):
        st.warning(f"還有 {len(pending)} 個必填欄位待確認：" + "、".join(pending["欄位"]))
    else:
        st.success("必填需求都已確認。")
    st.dataframe(df, width="stretch", hide_index=True)
    st.button("前往確認需求與補件", type="primary", icon=":material/fact_check:",
              on_click=lambda: st.session_state.update(workspace_page="需求確認與補件"))


def _comms(conn, cfg, tid, case, today, actor, can_edit, gemini_key, gemini_model):
    pc = K.precall(conn, cfg, tid, case["id"])
    with st.container(border=True):       # 聯絡前摘要（S3-09）
        st.markdown("**聯絡前摘要**")
        st.caption(f"上次聯絡：{safe_text(pc['上次聯絡'])}  \n上次約定：{safe_text(pc['上次約定'])}｜待補預算：{pc['待補預算']}"
                   f"｜偏好管道／時段：{safe_text(pc['偏好'])}")
        if pc["本次應詢問"]:
            st.caption("本次應詢問：" + "、".join(safe_text(x) for x in pc["本次應詢問"]))
        info = TU.contact_info(conn, cfg, tid, case["id"])
        with st.expander("快速複製（只含案號、客戶與窗口，不含內部備註）"):     # S3-15
            c1, c2, c3 = st.columns(3)
            c1.code(case["case_no"], language=None)
            c2.code(case["company_name"], language=None)
            c3.code(" ".join(x for x in (info["窗口"], info["電話"], info["信箱"]) if x) or "（未登記窗口）", language=None)
        if can_edit:
            with st.expander("客戶聯絡偏好"):        # S3-13
                p1, p2, p3 = st.columns([1, 2, 1], vertical_alignment="bottom")
                ch = p1.selectbox("偏好管道", ["", *K.CHANNELS], index=([""] + list(K.CHANNELS)).index(case["pref_channel"] or ""),
                                  key=f"pfc_{case['id']}")
                tm = p2.text_input("偏好時段", value=case["pref_time"] or "", key=f"pft_{case['id']}",
                                   placeholder="例如：平日下午 2–5 點，避開週一")
                if p3.button("儲存偏好", key=f"pfs_{case['id']}"):
                    conn.execute("UPDATE cases SET pref_channel=?, pref_time=? WHERE id=?", (ch or None, tm.strip() or None,
                                                                                         case["id"]))
                    conn.commit()
                    st.rerun()
    st.markdown("**記錄這次聯絡**")
    TU.contact_form(conn, cfg, tid, case["id"], actor, today, "cf", can_edit, gemini_key, gemini_model)
    from . import workhub_ui as WU
    me_ = {"name": actor}
    with st.expander("AI 溝通摘要（需求變更、客戶疑慮、承諾、下次聯絡）", icon=":material/auto_awesome:"):   # S7-19
        WU.comms_ai(conn, tid, me_, case["id"], can_edit)
    tl = K.timeline(conn, case["id"])        # 溝通時間軸（S3-11）
    scope = st.segmented_control("時間軸範圍", ["本案", "同客戶所有案件"], default="本案", key=f"tl_scope_{case['id']}")
    if scope == "同客戶所有案件":            # 客戶互動時間軸（S7-14）
        st.markdown("**客戶互動時間軸**（電話、郵件、會議、來信、報價、補件與附件合併）")
        WU.timeline(conn, tid, case["id"])
        return
    st.markdown(f"**溝通時間軸**（{len(tl)}，電話、郵件、附件與交辦回報依時間排序）")
    if tl:
        st.dataframe(pd.DataFrame(tl), width="stretch", hide_index=True)


def _quotes(conn, cfg, tid, case, today, actor, can_edit):
    from .controls_ui import change_order_panel
    me = conn.execute("SELECT name, role FROM staff WHERE tenant_id=? AND name=? AND active=1", (tid, actor)).fetchone()
    change_order_panel(conn, cfg, tid, case, dict(me) if me else {"name": actor, "role": ""}, today)
    vers = QT.versions(conn, tid, case["id"])
    rej = QT.latest_rejection(conn, tid, case["id"])
    if rej:
        st.error(f"報價 v{rej['version']} 被 {rej['approver']}（{rej['role']}）退回：{rej['note']}"
                 + (f"\n\n需修改：{'、'.join(rej['labels'])}" if rej["labels"] else ""))
    with st.container(horizontal=True):
        st.button("建立新版報價", type="primary", icon=":material/add:", disabled=not can_edit,
                  on_click=lambda: st.session_state.update(workspace_page="報價試算", qt_copy_from=None))
        if vers:
            st.button(f"以 v{vers[0]['version']} 為基礎建立新版", icon=":material/content_copy:", disabled=not can_edit,
                      on_click=lambda: st.session_state.update(workspace_page="報價試算", qt_copy_from=vers[0]["id"]))
    if not vers:
        st.info("尚未建立報價。需求確認並進入提案階段後即可建立。")
        return
    st.dataframe(pd.DataFrame([{"版本": f"v{q['version']}", "單號": q["quote_no"], "狀態": q["status"],
                                "報價日": q["quote_date"], "未稅": q["price_ex_tax"], "含稅": q["total_incl_tax"],
                                "寄出": q["sent_on"] or "", "客戶回應": q["customer_decision"] or "",
                                "建立": q["created_by"]} for q in vers]), width="stretch", hide_index=True)
    with st.expander("報價簽核時間軸（送審、退回、改價、加簽、核准）"):     # G7-16
        from . import workhub_ui as WU
        WU.approval_timeline(conn, tid, case["id"])
    with st.expander("查看舊版內容"):
        pick = st.selectbox("版本", vers, format_func=lambda q: f"v{q['version']}｜{q['status']}", key="qv_pick")
        st.dataframe(pd.DataFrame([{"品項": i["label"], "說明": i.get("desc", ""), "金額": i["amount"]}
                                   for i in QT.items_of(pick)]), width="stretch", hide_index=True)
    if len(vers) >= 2:
        with st.expander("多方案比較（各版本並列，不互相覆蓋）"):     # S3-14
            rows = []
            for q in vers:
                its = QT.items_of(q)
                rows.append({"版本": f"v{q['version']}", "狀態": q["status"], "品項數": len(its),
                             "服務範圍": "、".join(i["label"] for i in its)[:80],
                             "未稅": f"NT$ {q['price_ex_tax']:,}", "含稅": f"NT$ {q['total_incl_tax']:,}",
                             "成本": f"NT$ {q['cost']:,}", "毛利率": f"{float(q['margin']):.1%}" if q["margin"] else ""})
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
        with st.expander("版本比較"):
            c1, c2 = st.columns(2)
            a = c1.selectbox("舊版", vers[1:], format_func=lambda q: f"v{q['version']}", key="qd_a")
            b = c2.selectbox("新版", vers, format_func=lambda q: f"v{q['version']}", key="qd_b")
            if a["id"] != b["id"]:
                d = QT.diff(conn, tid, a["id"], b["id"])
                st.dataframe(pd.DataFrame(d["items"]), width="stretch", hide_index=True)
                st.dataframe(pd.DataFrame(d["totals"]), width="stretch", hide_index=True)
    latest = vers[0]
    if latest["status"] == "已核准":
        st.markdown("**寄送前預覽**")
        p = QT.send_preview(conn, cfg, tid, latest["id"])
        probs = p.pop("問題")
        st.dataframe(pd.DataFrame([{"項目": k, "內容": f"NT$ {v:,}" if isinstance(v, int) else v} for k, v in p.items()]),
                     width="stretch", hide_index=True)
        if probs:
            st.warning("寄送前需處理：" + "；".join(probs))
        st.button("前往寄送", on_click=lambda: st.session_state.update(workspace_page="核准與寄送"), type="primary")
    sent = next((q for q in vers if q["status"] == "已寄出"), None)
    if sent:
        rec = QT.sent_record(conn, case["id"])
        if rec:
            st.markdown("**寄送紀錄**")
            st.dataframe(pd.DataFrame(rec), width="stretch", hide_index=True)
        if not sent["customer_decision"] and can_edit:
            st.markdown(f"**客戶對 v{sent['version']} 的回應**")
            with st.form("cust_dec", border=False):
                dec = st.radio("回應", QT.DECISIONS, horizontal=True)
                note = st.text_input("說明", placeholder="客戶確認依據，或要求的價格／範圍")
                if st.form_submit_button("記錄回應", type="primary"):
                    try:
                        stage = QT.customer_decision(conn, cfg, tid, sent["id"], dec, actor, note, on=today)
                        msg = f"已記錄：{dec}"
                        if dec == "客戶確認":
                            msg += f"，案件已推進到「{stage}」"
                        elif dec == "客戶要求改價":
                            msg += "。請以舊版為基礎建立新版報價"
                        st.session_state["_flash"] = msg
                        st.rerun()
                    except CaseError as e:
                        st.error(str(e))
        elif sent["customer_decision"]:
            st.caption(f"客戶回應：{sent['customer_decision']}（{sent['replied_on'] or ''}）")


def _attachments(conn, tid, case, actor, can_edit):
    from . import attachments as ATT
    from .runtime import attachment_store
    rows = ATT.list_for(conn, tid, case["id"])
    if rows:
        st.dataframe(pd.DataFrame(rows)[["name", "size", "uploaded_by", "uploaded_at"]]
                     .rename(columns={"name": "檔名", "size": "大小", "uploaded_by": "上傳者", "uploaded_at": "時間"}),
                     width="stretch", hide_index=True)
    else:
        st.caption("尚無附件。")
    st.caption("下載、轉為來源或刪除請到「資料摘要」頁的附件區。")
    if not can_edit:
        return
    up = st.file_uploader("上傳附件", type=sorted(ATT.TYPES), key=f"cp_up_{case['id']}")
    cam = st.camera_input("拍照上傳（手機可用相機）", key=f"cp_cam_{case['id']}") if st.toggle("拍照", key="cp_cam_on") else None
    for f, name in ((up, up.name if up else ""), (cam, f"現場照片_{datetime.now():%Y%m%d_%H%M%S}.jpg")):
        if f is not None and st.button(f"儲存 {name}", key=f"cp_save_{name}", type="primary"):
            try:
                ATT.upload(conn, attachment_store(), tid, case["id"], name, f.getvalue(), actor)
                st.session_state["_flash"] = f"已上傳 {name}"
                st.rerun()
            except CaseError as e:
                st.error(str(e))


def _history(conn, tid, case):
    from .admin_ops import local_time as _lt
    rows = []
    for r in conn.execute("SELECT at, kind, actor, detail FROM events WHERE case_id=? ORDER BY id DESC LIMIT 300",
                          (case["id"],)):
        try:
            d = json.loads(r["detail"] or "{}")
            detail = "；".join(f"{k}={v}" for k, v in d.items() if v not in (None, "", [], {}))
        except ValueError:
            detail = r["detail"] or ""
        rows.append({"時間": _lt(r["at"], seconds=True), "事件": r["kind"], "操作者": r["actor"], "內容": detail[:200]})
    if rows:
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    else:
        st.caption("尚無紀錄。")


def _people(conn, cfg, tid, case, today, me):
    """案件相關人與分工：建立人、記錄人、暫定／正式負責人、協辦、督導；主管可在這裡完成分派。"""
    from . import team as TM
    p = TM.people(conn, tid, case["id"])
    st.markdown(f"**分工**　:{'green' if p['負責狀態'] == '正式' else 'orange'}-badge[{p['負責狀態']}]")
    st.dataframe(pd.DataFrame([{"項目": k, "內容": v} for k, v in p.items() if k != "負責狀態" and v]),
                 width="stretch", hide_index=True)
    card = TM.case_card(conn, cfg, tid, case, today)
    st.caption(f"進入「{case['stage']}」{card['進入階段']}，已停留 {card['停留天數']} 天｜最後聯絡 {card['最後聯絡']}"
               + (f"（{card['最後聯絡來源']}）" if card["最後聯絡來源"] else "")
               + ""
               f"｜必填：{card['必填摘要']}｜金額 {card['金額']:,}（{card['金額依據']}）"
               f"｜成交機率 {card['成交機率']}%（{card['機率依據']}）")
    is_mgr = me["role"] in TM.MANAGER_ROLES
    if not (is_mgr or me["name"] == case["owner"]):
        return
    focus = st.session_state.get("case_focus") == "分工"
    if focus:
        st.session_state.pop("case_focus", None)
        st.info("請在下方「調整分工」確認新舊案與窗口，再指定正式負責人。", icon=":material/assignment_ind:")
    with st.expander("調整分工" + ("（主管）" if is_mgr else "（預計日期）"), expanded=focus):
        names = [r["name"] for r in conn.execute("SELECT name FROM staff WHERE tenant_id=? AND role='業務' AND active=1"
                                                 " ORDER BY name", (tid,))]
        if is_mgr and p["負責狀態"] != "正式":
            st.markdown("**完成核對並指定正式負責人**")
            c1, c2 = st.columns(2)
            own = c1.selectbox("正式負責人", names, index=names.index(case["owner"]) if case["owner"] in names else 0,
                               key=f"po_{case['id']}")
            note = c2.text_input("核對說明", key=f"pon_{case['id']}", placeholder="例如：確認為新案，窗口鄭博文")
            sim = TM.simulate_move(conn, cfg, tid, case["id"], own, today)
            if sim:
                st.caption("負荷預覽（不改資料）：" + "；".join(f"{r['業務']} {r['異動前']} → {r['異動後']}" for r in sim))
            b1, b2 = st.columns(2)
            if b1.button("確認正式負責人", key=f"pob_{case['id']}", type="primary"):
                try:
                    TM.confirm_owner(conn, tid, case["id"], own, me["name"], me["role"], note)
                    st.session_state["_flash"] = f"已指定 {own} 為正式負責人"
                    st.rerun()
                except CaseError as e:
                    st.error(str(e))
            nf = date.fromisoformat(case["next_followup_on"]) if case["next_followup_on"] else None
            dflt = min(today + timedelta(days=2), nf) if nf and nf >= today else today + timedelta(days=2)
            vd = b2.date_input("或先設定核對期限", value=dflt, min_value=today, key=f"pvd_{case['id']}")
            if nf and vd > nf:
                b2.warning(f"核對期限晚於下次跟進日 {nf}；若核對是跟進的前提，請提前。")
            if b2.button("設定核對期限", key=f"pvb_{case['id']}"):
                TM.set_verify_due(conn, tid, case["id"], vd, me["name"], me["role"])
                st.session_state["_flash"] = f"核對期限設為 {vd}"
                st.rerun()
        with st.form(f"pd_{case['id']}", border=False):
            if is_mgr:
                c1, c2, c3 = st.columns(3)
                assist = c1.multiselect("協辦", [n for n in names if n != case["owner"]],
                                        default=[a for a in json.loads(case["assist"] or "[]") if a != case["owner"]])
                pri = c2.selectbox("優先順序", TM.PRIORITIES, index=TM.PRIORITIES.index(case["priority"] or "中"))
                cx = c3.selectbox("難度（工作量點數）", list(TM.COMPLEXITY), index=(case["complexity"] or 2) - 1,
                                  format_func=lambda k: f"{k}｜{TM.COMPLEXITY[k]}")
            d1, d2 = st.columns(2)
            adv = d1.date_input("預計推進日", value=date.fromisoformat(case["expected_advance_on"])
                                if case["expected_advance_on"] else today + timedelta(days=7))
            cls = d2.date_input("預計成交日", value=date.fromisoformat(case["expected_close_on"])
                                if case["expected_close_on"] else today + timedelta(days=30))
            if st.form_submit_button("儲存分工"):
                try:
                    if is_mgr:
                        TM.set_details(conn, tid, case["id"], me["name"], me["role"], assist=assist, priority=pri,
                                       complexity=cx, expected_advance_on=adv, expected_close_on=cls)
                    else:
                        TM.set_details(conn, tid, case["id"], me["name"], me["role"], expected_advance_on=adv,
                                       expected_close_on=cls)
                    st.session_state["_flash"] = "已更新分工"
                    st.rerun()
                except CaseError as e:
                    st.error(str(e))
        hist = TM.owner_history(conn, tid, case["id"])
        if hist:
            st.markdown("**負責人異動歷程**")
            st.dataframe(pd.DataFrame(hist), width="stretch", hide_index=True)


def _assignments(conn, tid, case, today, me):
    from . import assignments as AS
    from . import manager_pages as MP
    rows = [a for a in AS.listing(conn, tid, today, open_only=False) if a["case_id"] == case["id"]]
    is_mgr = me["role"] in AS.MANAGER_ROLES
    open_rows = [a for a in rows if a["status"] != "已結案"]
    if open_rows or is_mgr:
        st.markdown(f"**交辦與風險追蹤**（未結 {len(open_rows)}）")
    MP.assignment_list(conn, tid, me, today, open_rows, f"ca{case['id']}", is_mgr, me["name"])
    if is_mgr:
        focus = st.session_state.pop("case_focus", None) == "交辦"
        with st.expander("要求回報／標記風險", expanded=focus):
            MP._new_assignment(conn, tid, me, today, f"ca_new_{case['id']}", case["id"])
    helps = [a for a in rows if a["kind"] == AS.HELP]
    for h in helps[-3:]:
        if h["status"] == "已結案":
            st.caption(f":material/forum: 求助「{safe_text(h['title'])}」— {safe_text(h['owner'])} 回覆：{safe_text(h['report'] or '')}")


def _test_flag(conn, tid, case, me):
    """測試案件標記（S4-04）：標記後不計入正式業績、預估成交與週報；取消要寫原因。"""
    from . import datascope as DS
    from .cases import CaseError
    if me["name"] != case["owner"] and me["role"] not in ("業務主管", "總經理"):
        return
    cls = DS.class_of(case)
    if DS.is_suspect(case):
        st.warning("客戶名稱像測試資料，但尚未分類：目前仍計入正式業績與預估。請確認分類。", icon=":material/science:")
    elif cls != "正式":
        st.info(f"{cls}案件：不計入正式業績、預估成交與週報（切換「納入測試／示範資料」才會一併計入）",
                icon=":material/science:")
    mine = DS.requests(conn, tid, case_id=case["id"])
    if mine and mine[0]["status"] != "待確認" and mine[0]["requested_by"] == me["name"]:
        st.caption(f"你的分類申請（改為{mine[0]['to_class']}）{mine[0]['status']}"
                   + (f"：{mine[0]['note']}" if mine[0]["note"] else "") + f"（{mine[0]['decided_by']}）")
    is_mgr = me["role"] in ("業務主管", "總經理")
    with st.popover(f"資料分類：{cls}", icon=":material/science:"):     # 正式／展示／測試轉換入口（S5-01）
        from .datascope_ui import reason_input
        pend = [r for r in mine if r["status"] == "待確認"]
        if pend and not is_mgr:
            st.info(f"已申請改為「{pend[0]['to_class']}」，等待主管確認（{pend[0]['created_at'][:16]} UTC）")
            return
        to = st.radio("改為", DS.CLASSES, index=DS.CLASSES.index(cls), horizontal=True, key=f"tst_c_{case['id']}")
        reason = reason_input(f"tst_{case['id']}")
        if to != cls:
            pv = DS.preview(conn, [case["id"]], to)
            st.caption(f"影響：移出正式統計 {pv['移出正式統計']} 件、移入 {pv['移入正式統計']} 件，"
                       f"報價金額 NT$ {pv['影響報價金額']:,}")
        label = "確認分類" if is_mgr else "送主管確認"    # 業務提出申請，主管確認後才生效（S6-01、M6-02）
        if st.button(label, key=f"tst_b_{case['id']}", type="primary", disabled=to == cls or not reason):
            try:
                if is_mgr:
                    DS.classify(conn, [case["id"]], to, me["name"], reason, tenant_id=tid)
                else:
                    if me["name"] != case["owner"]:
                        raise CaseError("只有負責業務可以申請分類")
                    DS.request(conn, tid, case["id"], to, me["name"], reason)
                st.rerun()
            except CaseError as e:
                st.error(str(e))


BUDGET_STATUS = ("已提供", "客戶拒絕透露", "客戶尚未決定", "客戶要求先報價")


def budget_text(budget, case) -> str:
    """金額一律 NT$ 千分位並標稅別與來源（M3-05）；沒有預算時顯示預算狀態。"""
    status = case["budget_status"] if "budget_status" in case.keys() else None
    if budget in (None, ""):
        return f"未取得（{status}）" if status and status != "已提供" else "未取得"
    try:
        n = int(float(str(budget).replace(",", "")))
    except ValueError:
        return _fmt(budget)
    return f"NT$ {n:,}（客戶預算，未稅與否以需求單為準）"


def _budget_status(conn, tid, case, actor):
    """客戶沒給預算時標記原因，報價改依成本與服務量試算（S3-02）。"""
    cur = case["budget_status"] or "已提供"
    v = st.selectbox("預算狀態", BUDGET_STATUS, index=BUDGET_STATUS.index(cur) if cur in BUDGET_STATUS else 0,
                     key=f"bs_{case['id']}", help="客戶拒絕透露、尚未決定或要求先報價時，仍可依成本與服務量建立報價")
    if v != cur:
        conn.execute("UPDATE cases SET budget_status=? WHERE id=?", (v, case["id"]))
        from .cases import log_event
        log_event(conn, tid, case["id"], "更新預算狀態", actor, status=v)
        conn.commit()
        st.rerun()
    if v == "已提供":       # 預算期間（S4-13）：月預算、年預算會換算成合約總額再與報價比較
        from .pricing import BUDGET_PERIODS
        curp = case["budget_period"] or "合約總額"
        p = st.selectbox("預算期間", BUDGET_PERIODS, index=BUDGET_PERIODS.index(curp) if curp in BUDGET_PERIODS else 0,
                         key=f"bp_{case['id']}", help="客戶說的是每月或每年預算時請選對，報價比較會依合約月數換算")
        if p != curp:
            conn.execute("UPDATE cases SET budget_period=? WHERE id=?", (p, case["id"]))
            from .cases import log_event
            log_event(conn, tid, case["id"], "更新預算期間", actor, period=p)
            conn.commit()
            st.rerun()
    if v != "已提供":
        st.caption("公司政策：未取得預算仍可報價，依成本試算與服務量建立；報價單備註會註明「客戶未提供預算」，"
                   "成交機率的預算項目列為待補、不另外扣分。")


def _progress_box(conn, tid, case, today, me):
    """主管、總經理的案件進度：最後聯絡、下次跟進、最後回報與未結交辦；總經理預設唯讀，必要時授權介入（G3-02）。"""
    from . import assignments as AS
    last = conn.execute("SELECT contacted_at, actor, summary FROM contact_logs WHERE case_id=? ORDER BY contacted_at DESC"
                        " LIMIT 1", (case["id"],)).fetchone()
    open_a = [a for a in AS.listing(conn, tid, today) if a["case_id"] == case["id"]]
    rep = conn.execute("SELECT a.title, a.report, a.owner, l.at FROM assignments a JOIN assignment_log l ON l.assignment_id=a.id"
                       " WHERE a.case_id=? AND l.action='回報' ORDER BY l.at DESC LIMIT 1", (case["id"],)).fetchone()
    focus = st.session_state.get("case_focus") == "進度"
    if focus:
        st.session_state.pop("case_focus", None)
    with st.container(border=True):
        st.markdown("**進度**" + ("　:gray[（從待辦「查看進度」開啟）]" if focus else ""))
        from .contacts import last_contact_info
        li = last_contact_info(conn, case["id"])      # 顯示日期來源與記錄人（M4-01、S4-09）
        st.caption("最後聯絡：" + (f"{li['時間']}｜來源 {li['來源']}｜{safe_text(li['記錄人'])} 記錄於 {li['記錄時間']}"
                                  + ("（補登）" if li["補登"] else "") + f"｜{safe_text(li['內容'])}" if li else "無紀錄"))
        if li and li["ref"][0] == "contact":
            st.button("開啟這筆聯絡紀錄", key=f"li_{case['id']}", type="tertiary",
                      on_click=lambda: st.session_state.update(case_tab="溝通"))
        st.caption(f"下次跟進：{case['next_followup_on'] or '未排定'}　{safe_text(case['next_followup_note'] or '')}")
        st.caption(f"最後回報：{(rep['at'][:16] + ' ' + rep['owner'] + '｜' + safe_text(rep['report'] or '')[:40]) if rep else '尚無'}"
                   f"　未結交辦 {len(open_a)} 筆")
        if me["role"] == "總經理":
            with st.expander("授權介入（會留下紀錄並通知主管）"):
                st.caption("預設只查看；介入時請寫明責任、原因與影響。介入方式會建立交辦並記錄原主管、介入者與前後內容。")
                mgr = case["supervisor"] or next((r["name"] for r in conn.execute(
                    "SELECT name FROM staff WHERE tenant_id=? AND role='業務主管' AND active=1 ORDER BY id", (tid,))), "")
                how = st.radio("介入方式", ("要求主管回報", "直接交辦負責業務"), horizontal=True, key=f"iv_how_{case['id']}")
                reason = st.text_input("原因", key=f"iv_r_{case['id']}", placeholder="例如：大額案件逾期兩天未回報")
                impact = st.text_input("影響", key=f"iv_i_{case['id']}", placeholder="例如：150 萬預算案件可能流失")
                due = st.date_input("回報期限", value=today + timedelta(days=1), min_value=today, key=f"iv_d_{case['id']}")
                if st.button("確認介入", key=f"iv_b_{case['id']}", type="primary"):
                    from . import team as TM
                    try:
                        to = mgr if how == "要求主管回報" else case["owner"]
                        TM.intervene(conn, tid, case["id"], me["name"], me["role"], how, to, reason, impact, due, today)
                        st.session_state["_flash"] = f"已介入：{how}（{to}，期限 {due}），已留下介入紀錄"
                        st.rerun()
                    except CaseError as e:
                        st.error(str(e))


def _score_tips(conn, cfg, tid, case, sc) -> list[str]:
    """把扣分項目轉成下一通電話可以做的事。"""
    from .cases import needs_breakdown
    nb = needs_breakdown(conn, cfg, tid, case["id"])
    tips = []
    if nb["缺漏"]:
        tips.append("向客戶問到：" + "、".join(nb["缺漏"][:4]))
    if nb["待確認"]:
        tips.append(f"核對 {len(nb['待確認'])} 項建議值（可在需求頁批次確認）")
    if nb["衝突"]:
        tips.append("釐清衝突：" + "、".join(nb["衝突"][:3]))
    if any("逾期" in f for f in sc["factors"]):
        tips.append("處理逾期的跟進")
    if not any("近期" in f or "7 天內" in f for f in sc["factors"]):
        tips.append("7 天內聯絡一次")
    return tips


def _help_box(conn, tid, case, today, actor):
    """向主管求助：帶入案號，寫問題與需要回覆的期限。"""
    from . import assignments as AS
    with st.expander("向主管求助"):
        q = st.text_area("問題", key=f"hq_{case['id']}", height=70,
                         placeholder="例如：這筆是新案還是舊案的延續？請協助確認正式負責人",
                         value="請協助核對新舊案與正式負責人（我已排好跟進，聯絡照常進行）" if case["needs_review"] else "")
        due = st.date_input("需要回覆的期限", value=today + timedelta(days=1), min_value=today, key=f"hd_{case['id']}")
        if st.button("送出求助", key=f"hb_{case['id']}"):
            try:
                AS.ask_help(conn, tid, case["id"], actor, q, due, today)
                st.session_state["_flash"] = "已送出，主管回覆後會顯示在這裡"
                st.rerun()
            except CaseError as e:
                st.error(str(e))
