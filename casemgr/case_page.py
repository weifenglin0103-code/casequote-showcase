"""案件頁：固定表頭（客戶、案號、階段、負責、下一步）＋分頁（總覽／需求／溝通／報價／附件／歷程）。

從待辦、看板、搜尋進來都會開到對應分頁；處理完可回到原本的待辦篩選與位置。
"""
from __future__ import annotations

import json
from datetime import date, datetime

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


def _fmt(v) -> str:
    if v is None or v == "":
        return ""
    if isinstance(v, list):
        return "、".join(map(str, v))
    return str(v)


def render(conn, cfg, tid: int, me: dict, today: date, is_sales: bool, case_picker, gemini_key: str = "",
           gemini_model: str = ""):
    actor = me["name"]
    case = case_picker("cp")
    cid = case["id"]
    st.session_state["focus_case"] = cid
    case = get_case(conn, tid, cid)
    can_edit = case["owner"] == actor
    todos = [t for t in TU.T.enrich(todo_items(conn, cfg, tid, today), today) if t["case_id"] == cid]
    groups = TU.T.by_case(todos)
    primary = groups[0]["primary"] if groups else None
    waiting = [t for t in todos if t["分類"] == TU.T.WAITING]

    # ---------- 固定表頭 ----------
    with st.container(border=True, key="case_header"):
        h1, h2 = st.columns([3, 2], vertical_alignment="center")
        h1.markdown(f"### {safe_text(case['company_name'])}")
        h1.caption(f"{safe_text(case['case_no'])}｜階段 **{case['stage']}**｜負責 {safe_text(case['owner'] or '未指派')}"
                   + ("" if can_edit else "｜唯讀（非負責業務）"))
        if primary:
            h2.markdown(f"**下一步**　:{TU.TONE[primary['分類']]}-badge[{TU.BUCKET_LABEL[primary['分類']]}] "
                        f"{primary['事件']}  \n{safe_text(primary['下一步'])}")
            h2.button(primary["處理"], key="ch_go", type="primary", on_click=TU.open_todo, args=(primary,))
        elif waiting:
            h2.markdown(f"**下一步**　等待客戶回覆（{waiting[0]['期限']} 起追蹤）")
        elif case["next_followup_on"]:
            h2.markdown(f"**下一步**　{case['next_followup_on']} 跟進：{safe_text(case['next_followup_note'] or '')}")
        else:
            h2.markdown("**下一步**　未設定（可在「溝通」安排下次跟進）")
    TU.back_button("cp_back")
    TU.flash()

    if st.session_state.get("case_tab") not in TABS:
        st.session_state["case_tab"] = "總覽"
    tab = st.segmented_control("分頁", TABS, key="case_tab", label_visibility="collapsed") or "總覽"

    if tab == "總覽":
        _overview(conn, cfg, tid, case, groups, waiting, today, actor, can_edit)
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


def _overview(conn, cfg, tid, case, groups, waiting, today, actor, can_edit):
    st.markdown("**待辦**")
    if groups:
        TU.priority_list(conn, tid, actor, groups, today, "cv", "案件頁", can_act=can_edit)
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
    st.markdown(f"**成交機率** {sc['score']}%（{sc['level']}）")
    st.caption("；".join(sc["factors"]))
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
                     "內容": _fmt(val), "說明": v.note or ""})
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
    st.markdown("**記錄這次聯絡**")
    TU.contact_form(conn, cfg, tid, case["id"], actor, today, "cf", can_edit, gemini_key, gemini_model)
    logs = K.list_for(conn, tid, case["id"])
    st.markdown(f"**聯絡紀錄**（{len(logs)}）")
    if logs:
        st.dataframe(pd.DataFrame(logs)[["contacted_at", "channel", "result", "intent", "summary", "next_on", "actor"]]
                     .rename(columns={"contacted_at": "時間", "channel": "管道", "result": "結果", "intent": "意願",
                                      "summary": "摘要", "next_on": "下次跟進", "actor": "記錄人"}),
                     width="stretch", hide_index=True)
    mails = [dict(r) for r in conn.execute(
        "SELECT at AS 時間, send_type AS 類型, doc_version AS 版本, to_addr AS 收件人, status AS 狀態 FROM outbox"
        " WHERE case_id=? ORDER BY id DESC", (case["id"],))]
    if mails:
        st.markdown(f"**寄信紀錄**（{len(mails)}）")
        st.dataframe(pd.DataFrame(mails), width="stretch", hide_index=True)


def _quotes(conn, cfg, tid, case, today, actor, can_edit):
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
    with st.expander("查看舊版內容"):
        pick = st.selectbox("版本", vers, format_func=lambda q: f"v{q['version']}｜{q['status']}", key="qv_pick")
        st.dataframe(pd.DataFrame([{"品項": i["label"], "說明": i.get("desc", ""), "金額": i["amount"]}
                                   for i in QT.items_of(pick)]), width="stretch", hide_index=True)
    if len(vers) >= 2:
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
    rows = []
    for r in conn.execute("SELECT at, kind, actor, detail FROM events WHERE case_id=? ORDER BY id DESC LIMIT 300",
                          (case["id"],)):
        try:
            d = json.loads(r["detail"] or "{}")
            detail = "；".join(f"{k}={v}" for k, v in d.items() if v not in (None, "", [], {}))
        except ValueError:
            detail = r["detail"] or ""
        rows.append({"時間（UTC）": r["at"], "事件": r["kind"], "操作者": r["actor"], "內容": detail[:200]})
    if rows:
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    else:
        st.caption("尚無紀錄。")
