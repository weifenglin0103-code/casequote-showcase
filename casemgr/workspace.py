"""Employee portal and case management workspace."""
import json
import re
import os
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

from casemgr import digests as DG
from casemgr import search as SR
from casemgr import ai_quota as AQ
from casemgr import auth as A
from casemgr import cases as C
from casemgr import dashboard_pages, login_page
from casemgr import todo_ui as TU
from casemgr import workdate as WD
from casemgr.config import CONFIG_DIR, load_config, pending_items
from casemgr.pricing import PricingError, budget_position, calculate_quote
from casemgr.backup import make_backup
from casemgr.costing import addon_items, case_items, case_scope, confirmed_values, item_descriptions
from casemgr.history import FIELDS as HIST_FIELDS, import_history, load_mapping, mark_anomaly_fixed, read_sheet, save_mapping
from casemgr.extraction import import_candidates
from casemgr.autoassign import safe_text
from casemgr.ingest import (assign_source, case_sources, cases_signature, ingest_file, ingest_zip, suggest_for_source,
                            unassign_source, unassigned_source_ids, unassigned_sources)
from casemgr.xlsx_config import validate_and_save, validate_and_save_tenants
from casemgr.documents import build_quote_docx, build_quote_pdf, build_quote_xlsx, customer_quote_data
from casemgr.mailer import DEFERRED, PREVIEW
from casemgr.quotes import (approve_quote, approver_role_for, pending_for, pending_role, save_quote_version,
                            sendable_problems)
from casemgr.report import render_report_html, send_weekly_report, weekly_report
from casemgr.runtime import app_config, get_conn, secret
from casemgr.ui import page_heading
from casemgr.workflow import send_ai_followup, trial_followup_letter, trial_quote, trial_text, resolve_uncertain, send_followup, send_quote

CFG = app_config()
_PENDING_MAX = 50   # 待歸案畫面一次最多顯示幾筆（每筆都要即時算建議）
conn = get_conn()
from casemgr.app_settings import mail_settings as _mail_settings
MAIL = _mail_settings(conn)

# ---------- 登入：身分與所屬公司只認帳號 ----------
_codes = [t["code"] for t in CFG.tenants]
tenants = sorted([dict(r) for r in conn.execute("SELECT * FROM tenants") if r["code"] in _codes],
                 key=lambda r: _codes.index(r["code"]))
ADMIN_HASH = secret("CASEMGR_ADMIN_PASSWORD_HASH")
# 所有功能都要登入：只看得到自己公司的資料，所有操作都記在登入者名下（建立者、確認者、核准者）
from casemgr import remember as R
if "user" not in st.session_state and not st.session_state.get("_cookie_checked"):
    _toks = login_page.read_tokens()          # 這個分頁自己的憑證；保持登入的 cookie 只提供「以某某身分繼續」
    if _toks is not None:
        st.session_state["_cookie_checked"] = True
        _u = R.resume(conn, _toks["tab"]) if _toks["tab"] else None
        if _u:
            st.session_state["user"] = _u
            st.session_state["_tab_token"] = _toks["tab"]
        elif _toks["cookie"]:
            _c = R.resume(conn, _toks["cookie"])
            if _c:
                st.session_state["_offer"] = {"user": _c, "cookie": _toks["cookie"]}
                st.session_state["_cookie_token"] = _toks["cookie"]
me = A.current_user(conn, st.session_state.get("user"))
# 身分核對：這個分頁的憑證被登出、改密碼、停用或換成別的帳號時，停止所有操作並要求重新登入
if me and st.session_state.get("_tab_token") and not R.check(conn, st.session_state["_tab_token"], me["id"]):
    _lost = me["name"]
    for k in list(st.session_state):
        del st.session_state[k]
    st.session_state[login_page._FLASH] = f"{_lost} 的登入已失效（可能已登出、改密碼或停用），未完成的操作已停止，請重新登入。"
    st.session_state["_cookie_checked"] = True
    me = None
tenant = next((t for t in tenants if me and t["id"] == me["tenant_id"]), None)
if tenant is None:
    if "user" in st.session_state:   # 登入已失效（停用、離職）：清掉畫面上殘留的資料
        for k in list(st.session_state):
            if k not in (login_page._FLASH,):
                del st.session_state[k]
    login_page.render(conn, tenants)
    st.stop()
if "_set_cookie" in st.session_state:       # 剛登入且勾了保持登入：寫入 cookie
    st.session_state["_cookie_token"] = st.session_state.pop("_set_cookie")
    login_page.set_cookie(st.session_state["_cookie_token"], R.DAYS * 86400)
if "_set_tab" in st.session_state:          # 剛登入：寫入這個分頁的憑證
    st.session_state["_tab_token"] = st.session_state.pop("_set_tab")
    login_page.set_tab_token(st.session_state["_tab_token"])
elif not st.session_state.get("_tab_token"):  # 更新前就登入的分頁：補發分頁憑證
    st.session_state["_tab_token"] = R.issue(conn, me["id"])
    login_page.set_tab_token(st.session_state["_tab_token"])
from casemgr import security_ui as _SU
_SU.enforce(conn, me)        # 公司要求此職務啟用雙重驗證、本人尚未設定：先設定才能使用
TID = tenant["id"]
ACTOR = me["name"]
n_mine = len(pending_for(conn, TID, me["name"]))
PENDING = pending_items(CFG)

WORKSPACE = {
    "我的工作": dashboard_pages.PAGES,
    "案件與報價": {
        "案件頁": ("work", "一個畫面看案件全貌：客戶、階段、下一步，以及需求、溝通、報價、附件與歷程。"),
        "案件總覽": ("dashboard", "掌握案件進度、待補資料與需要人工核對的案件。"),
        "登錄單筆來源": ("add_notes", "登錄新詢價，或將來信、逐字稿與業務筆記歸入既有案件。"),
        "需求確認與補件": ("fact_check", "確認需求依據、處理資料衝突，並向客戶追補缺漏。"),
        "資料摘要": ("summarize", "負責業務整理並確認來源摘要；主管與總經理只看確認過的摘要與節錄。"),
        "報價試算": ("calculate", "依已確認的需求試算成本、售價與應送核的報價。"),
        "核准與寄送": ("outgoing_mail", "處理待簽核的報價版本、寄送正式報價與核對寄送紀錄。"),
    },
    "追蹤與報表": {
        "待辦與期限": ("event_upcoming", "檢查需補件、待核准、即將到期及逾期的工作。"),
        "主管週報": ("bar_chart", "檢視指定期間的案件與報價摘要，並下載或寄給主管。"),
    },
    "資料與設定": {
        "批次匯入與歸案": ("upload_file", "批次匯入來信與訪談素材，並處理待確認的來源。"),
        "歷史匯入": ("history", "匯入既有案件追蹤表，保留歷史報價及寄送資料。"),
        "設定管理": ("settings", "查閱產業規則、待提供事項與系統設定。"),
        "異動紀錄": ("receipt_long", "查閱目前公司的操作紀錄。"),
    },
}

# 業務只看自己負責的案件；全公司總覽、週報與資料、設定類頁面只給業務主管與總經理
IS_SALES = me["role"] not in ("業務主管", "總經理")
MANAGER_ONLY = {"案件總覽", "主管週報", "歷史匯入", "設定管理", "異動紀錄"}
from casemgr import manager_pages as MP
if IS_SALES:
    WORKSPACE = {sec: {n: v for n, v in pages.items() if n not in MANAGER_ONLY} for sec, pages in WORKSPACE.items()}
    WORKSPACE = {sec: pages for sec, pages in WORKSPACE.items() if pages}
else:
    _ALL = {n: v for pages in WORKSPACE.values() for n, v in pages.items()} | MP.PAGES
    _ALL["主管週報"] = ("bar_chart", "本期與上期比較、重大案件、個人產出、退件與折扣、未完成交辦、下週預計成交；可存版本與下載 PDF／Excel。")
    if me["role"] == "總經理":         # 總經理：經營總覽、核准中心、風險、案件、客戶、團隊、財務、週報；帳號與紀錄集中在管理中心
        _ORDER = {"經營": ["經營總覽", "核准與寄送", "風險與交辦"],
                  "案件與客戶": ["案件看板", "案件頁", "案件總覽", "客戶主檔", "行事曆與甘特圖", "待辦與期限"],
                  "團隊與財務": ["團隊", "財務收款", "主管週報"],
                  "案件作業": ["工作台", "需求確認與補件", "資料摘要", "報價試算", "登錄單筆來源"],
                  "資料與設定": ["管理中心", "批次匯入與歸案", "歷史匯入", "設定管理"]}
    else:
        _ORDER = {"我的工作": ["工作台", "案件看板", "客戶主檔", "行事曆與甘特圖"],
                  "管理": ["經營總覽", "風險與交辦", "團隊", "財務收款", "主管週報"],
                  "案件與報價": ["案件頁", "案件總覽", "登錄單筆來源", "需求確認與補件", "資料摘要", "報價試算", "核准與寄送"],
                  "追蹤": ["待辦與期限"],
                  "資料與設定": ["管理中心", "批次匯入與歸案", "歷史匯入", "設定管理"]}
    if me["role"] == "總經理" and not st.session_state.get("gm_full_nav"):   # 精簡導覽：預設只顯示經營與核准入口
        _ORDER = {"經營": ["經營總覽", "核准與寄送", "風險與交辦"], "團隊與財務": ["團隊", "財務收款", "主管週報"],
                  "設定": ["管理中心"]}
        _cur = st.session_state.get("workspace_page")
        if _cur and not any(_cur in v for v in _ORDER.values()) and _cur in _ALL:   # 從決策卡開到其他頁時暫時加入
            _ORDER["目前頁面"] = [_cur]
    WORKSPACE = {sec: {n: _ALL[n] for n in names} for sec, names in _ORDER.items()}

GEMINI_KEY = secret("GEMINI_API_KEY")
GEMINI_MODEL = secret("GEMINI_MODEL") or "gemini-3.8-flash"


def show_trial(fn, *args):
    """試寄：一律寄到測試信箱（dryrun 只存預覽），不推進狀態。"""
    try:
        r = fn(*args)
    except C.CaseError as e:
        st.error(str(e))
        return
    if r["status"] == PREVIEW:
        st.info("寄信模式是 dryrun：試寄只存成預覽，沒有寄出。")
    elif r["status"] == "已寄出":
        st.success(f"已試寄到測試信箱 {MAIL.test_to}。")
    else:
        st.warning(f"試寄結果：{r['status']} {r.get('error') or ''}")


def open_page(name):
    st.session_state["workspace_page"] = name


from casemgr import display as _DSP  # noqa: E402


def _fmt_val(v):
    if isinstance(v, list):
        return "、".join(map(str, v))
    if isinstance(v, bool):
        return "是" if v else "否"
    return "" if v is None else str(v)


def _field_input(f, default, key):
    """依欄位型別給輸入元件：日期、數字、是否、選項、複選、文字；不需要輸入 JSON。"""
    label = "確認值" + (f"（{f.unit}）" if f.unit else "")
    if f.type == "date":
        try:
            d0 = date.fromisoformat(str(default)) if default else None
        except ValueError:
            d0 = None
        d = st.date_input(label, value=d0, key=key)
        return d.isoformat() if d else None
    if f.type == "number":
        try:
            n0 = float(default) if default not in (None, "") else None
        except (TypeError, ValueError):
            n0 = None
        n = st.number_input(label, value=n0, key=key, step=1.0)
        return None if n is None else (int(n) if float(n).is_integer() else n)
    if f.type == "bool":
        opts = ["是", "否"]
        r = st.radio(label, opts, index=None if default is None else (0 if default else 1), key=key, horizontal=True)
        return None if r is None else r == "是"
    if f.type == "enum" and f.options and not f.options_pending:
        idx = list(f.options).index(default) if default in f.options else None
        return st.selectbox(label, list(f.options), index=idx, key=key)
    if f.type == "multi" and f.options and not f.options_pending:
        dv = [x for x in (default or []) if x in f.options] if isinstance(default, list) else []
        return st.multiselect(label, list(f.options), default=dv, key=key)
    if f.type == "multi" or isinstance(default, list):
        t = st.text_input(label + "（多個值用「、」分開）", value=_fmt_val(default), key=key)
        return [x.strip() for x in re.split(r"[、，,]", t) if x.strip()]
    return st.text_input(label, value=_fmt_val(default), key=key)


def keep(key, default=""):
    """表單草稿：換頁後回來，還沒送出的輸入會保留（Streamlit 換頁時會清掉元件狀態）。
    回傳要傳給元件的參數；配合 on_change=remember。"""
    drafts = st.session_state.setdefault("_drafts", {})
    if key in st.session_state:
        drafts[key] = st.session_state[key]
        return {"on_change": remember, "args": (key,)}
    if key in drafts:
        st.session_state[key] = drafts[key]
        return {"on_change": remember, "args": (key,)}
    return {"value": default, "on_change": remember, "args": (key,)}


def remember(key):
    st.session_state.setdefault("_drafts", {})[key] = st.session_state.get(key)


def forget(*keys):
    """送出成功後清掉草稿。"""
    drafts = st.session_state.setdefault("_drafts", {})
    for k in keys:
        drafts.pop(k, None)
        st.session_state.pop(k, None)


CASE_PAGES = ("案件頁", "需求確認與補件", "資料摘要", "報價試算")
PICKER_KEYS = ("rq", "dg", "qt", "cp")


def focus_case(case_id):
    """搜尋結果：選定案件後開到需求確認頁（目前在可選案件的頁面就留在原頁）。"""
    st.session_state["focus_case"] = case_id
    st.session_state["global_search"] = ""
    for k in PICKER_KEYS:
        st.session_state.pop(k, None)
    if st.session_state.get("workspace_page") not in CASE_PAGES:
        st.session_state["workspace_page"] = "案件頁"
        st.session_state["case_tab"] = "總覽"


WORK_TODAY = WD.work_today(conn, CFG)
DEMO_DATE = WD.is_demo(conn, CFG)
_HOME = "經營總覽" if me["role"] == "總經理" else "工作台"
page = st.session_state.get("workspace_page", _HOME)
if not any(page in pages for pages in WORKSPACE.values()):
    page = st.session_state["workspace_page"] = _HOME
with st.sidebar:
    from casemgr.ui import run_js as _run_js
    # 手機（寬度 < 768）：點側邊欄的頁面、通知或搜尋結果後自動收起選單，不用每次手動關（展開區裡的表單按鈕除外）
    _run_js("""<script>(function(){var w=window.parent,d=w.document;if(w.__navCollapse)return;w.__navCollapse=1;
d.addEventListener('click',function(e){var sb=d.querySelector('[data-testid=stSidebar]');if(!sb||!sb.contains(e.target))return;
var b=e.target.closest('button');if(!b||w.innerWidth>=768)return;
if(b.closest('[data-testid=stSidebarCollapseButton],[data-testid=stExpander],[data-testid=stForm]'))return;
setTimeout(function(){var c=d.querySelector('[data-testid=stSidebarCollapseButton] button');if(c)c.click();},400);},true);})();</script>""")
    st.title("千早數位")
    st.caption("案件與報價管理")
    with st.container(border=True):
        st.markdown(f"**{tenant['name']}**")
        st.caption(f"{me['name']} · {me['role']}")
        from casemgr.login_page import env_badge as _env_badge
        _env_badge(conn)
    _notes = dashboard_pages.D.notifications(conn, CFG, TID, me, WORK_TODAY)
    if _notes:
        with st.container(border=True):
            st.caption(f"通知 · {sum(n['count'] for n in _notes)}")
            _icon = {"error": ":material/error:", "warning": ":material/schedule:", "info": ":material/info:"}
            for i, n in enumerate(_notes):
                if n.get("filter"):
                    st.button(f"{n['label']}　{n['count']}", key=f"note_{i}", icon=_icon[n["level"]], type="tertiary",
                              width="stretch", on_click=TU.open_filter, args=(n["filter"],))
                else:
                    st.button(f"{n['label']}　{n['count']}", key=f"note_{i}", icon=_icon[n["level"]], type="tertiary",
                              width="stretch", on_click=open_page, args=(n["page"],))
    found_q = st.text_input("搜尋案件", key="global_search", placeholder="案件編號、客戶、信箱、窗口…",
                            label_visibility="collapsed", icon=":material/search:")
    if found_q:
        hits = SR.search_cases(conn, TID, found_q, owner=ACTOR if IS_SALES else None)
        if not hits:
            st.caption("找不到符合的案件")
        for h in hits:
            st.button(safe_text(f"{h['case_no']}　{h['company_name']}"), key=f"hit_{h['id']}", width="stretch",
                      help=f"{h['stage']}｜{h['owner'] or '未指派'}｜符合：{'、'.join(h['matched'])}",
                      on_click=focus_case, args=(h["id"],))
    for section, pages in WORKSPACE.items():
        st.caption(section)
        for name, (icon, _) in pages.items():
            label = f"{name} · {n_mine}" if name == "核准與寄送" and n_mine else name
            st.button(label, key=f"nav_{name}", icon=f":material/{icon}:", width="stretch",
                      type="primary" if page == name else "tertiary", on_click=open_page, args=(name,),
                      help=f"{n_mine} 份報價等候你簽核" if label != name else None)
    if DEMO_DATE:
        st.warning(f"展示模擬日期：{WORK_TODAY:%Y-%m-%d}　\n實際今天 {WD.real_today():%Y-%m-%d}", icon=":material/event:")
    from casemgr import datascope as _DS
    _dc = _DS.counts(conn, TID)
    _ntest = _dc["測試案件"]
    _np = (len(_DS.requests(conn, TID, "待確認")) if me["role"] in ("業務主管", "總經理") and hasattr(_DS, "requests")
           else 0)
    if (_dc["疑似未分類"] or _np) and me["role"] in ("業務主管", "總經理"):
        st.warning(f"疑似測試、尚未分類 {_dc['疑似未分類']} 件（仍計入正式統計）"
                   + (f"；待確認分類申請 {_np} 件" if _np else "") + "，可在「管理中心 → 測試資料」確認",
                   icon=":material/science:")
    _DS.set_including(st.toggle(f"納入測試／示範資料（{_ntest} 件）", key="include_test_data", value=False,
                                disabled=not _ntest,
                                help="預設只算正式案件。打開後業績、預估成交與週報會一併計入測試／示範案件，"
                                     "指標旁會標示「含測試資料」。"))
    if _DS.including():
        st.warning("目前業績指標含測試／示範資料，非正式業績", icon=":material/science:")
    if me["role"] == "總經理":
        st.toggle("顯示完整功能", key="gm_full_nav", help="預設只顯示經營、核准、風險、團隊、財務與週報入口")
    _SU.account_box(conn, me)
    with st.expander("工作環境"):
        today = st.date_input("工作基準日", value=WORK_TODAY, key="work_day",
                              help=("展示版使用模擬日期；正式版依公司時區（" + WD.tz_name() + "）取今天。"
                                    "可暫時切換日期回看當日的期限與週報。"))
        st.caption("日期模式 · " + WD.MODES[WD.mode(conn, CFG)])
        mail_label = {"dryrun": "僅預覽（保存成 .eml）", "test": f"測試（改寄 {MAIL.test_to}）",
                      "live": "正式寄送"}.get(MAIL.mode, MAIL.mode)
        st.caption(f"寄信模式 · {mail_label}")
    if st.button("登出", icon=":material/logout:", type="tertiary"):
        C.log_event(conn, TID, None, "登出", me["name"])
        conn.commit()
        R.revoke(conn, st.session_state.get("_tab_token"))
        R.revoke(conn, st.session_state.get("_cookie_token"))
        for key in list(st.session_state):
            del st.session_state[key]
        st.session_state["_clear_cookie"] = True
        st.rerun()

# ---------- 手機：常用導覽固定在底部（寬度 640px 以下才顯示） ----------
st.html("""<style>
.st-key-bottom_nav { display: none; }
.st-key-case_header { position: sticky; top: 3.2rem; z-index: 20; background: var(--background-color, inherit); }
@media (max-width: 640px) {
  .st-key-bottom_nav { display: flex; position: fixed; left: 0; right: 0; bottom: 0; z-index: 1000;
    padding: 6px 8px calc(6px + env(safe-area-inset-bottom)); gap: 4px;
    background: var(--cq-surface, #fff); border-top: 1px solid rgba(128,128,128,.25); }
  [data-cq-theme="dark"] .st-key-bottom_nav { background: #10141c; }
  .st-key-bottom_nav button { min-height: 44px; padding: 2px 4px; font-size: 12px; }
  .stMainBlockContainer, .block-container { padding-bottom: 96px !important; padding-left: .8rem; padding-right: .8rem; }
  .st-key-case_header { position: static; }
  [data-testid="stHorizontalBlock"]:has(> div [data-testid="stMetric"]) { flex-wrap: wrap; gap: 8px; }
  [data-testid="stHorizontalBlock"]:has(> div [data-testid="stMetric"]) > div { min-width: calc(50% - 8px) !important; flex: 1 1 calc(50% - 8px) !important; }
  .workspace-page-heading { padding: 14px 16px !important; }
  .workspace-page-heading p { display: none; }
  .stButton button { min-height: 44px; }
}
</style>""")
with st.container(key="bottom_nav", horizontal=True):
    for _n, _i in (("工作台", "space_dashboard"), ("待辦與期限", "event_upcoming"), ("案件頁", "work"),
                   ("案件看板", "view_kanban"), ("報價試算", "calculate")):
        if any(_n in _p for _p in WORKSPACE.values()):
            st.button({"待辦與期限": "待辦", "案件頁": "案件", "案件看板": "看板", "報價試算": "報價"}.get(_n, _n),
                      key=f"bn_{_n}", icon=f":material/{_i}:", width="stretch",
                      type="primary" if page == _n else "tertiary", on_click=open_page, args=(_n,))

section = next(group for group, pages in WORKSPACE.items() if page in pages)
page_heading(page, WORKSPACE[section][page][1], section)
from casemgr import admin_ops as _AO
_mt = _AO.maintenance(conn)
if _mt:     # 維護模式（A-28）
    st.warning(f"系統維護中：{_mt['服務']}｜預計恢復 {_mt['預計恢復'] or '未定'}", icon=":material/construction:")
if DEMO_DATE:
    st.caption(f":orange-badge[:material/event: 展示模擬日期 {WORK_TODAY:%Y-%m-%d}]　期限與待辦以此日期計算；"
               f"正式版會改用公司時區的今天（{WD.real_today():%Y-%m-%d}）。")


def case_picker(key):
    sql, args = "SELECT * FROM cases WHERE tenant_id=?", [TID]
    if IS_SALES:
        sql += " AND owner=?"
        args.append(ACTOR)
    rows = [dict(r) for r in conn.execute(sql + " ORDER BY id DESC", args)]
    if not rows and IS_SALES:
        st.info("目前沒有你負責的案件。新詢價請到「登錄單筆來源」登錄；指派給你的案件會出現在這裡。")
        st.button("登錄一筆新詢價", on_click=open_page, args=("登錄單筆來源",), type="primary")
        st.stop()
    if not rows:
        st.info("此公司尚無案件，請先到「登錄單筆來源」建立。")
        st.button("登錄一筆新詢價", on_click=open_page, args=("登錄單筆來源",), type="primary")
        st.stop()
    focus = st.session_state.get("focus_case")
    index = next((i for i, r in enumerate(rows) if r["id"] == focus), 0)
    return st.selectbox("案件", rows, key=key, index=index,
                        format_func=lambda r: safe_text(f"{r['case_no']}　{r['company_name']}　{r['stage']}"))


# ---------- 自動執行（雲端沒有排程：有人打開工作區時順便做，預設關閉） ----------
_auto_key = f"_auto_done_{TID}_{today}"
if not st.session_state.get(_auto_key):
    st.session_state[_auto_key] = True          # 每個登入階段只檢查一次，換頁不重跑
    from casemgr import autorun as AUTO
    try:
        _msg = AUTO.run_reminders(conn, CFG, MAIL, TID, WORK_TODAY, secret("AUTO_REMINDERS"))
        if _msg:
            st.toast(_msg, icon=":material/notifications:")
        from casemgr import app_settings as _AS
        _boxes = secret("mailboxes") or {}
        _box, _ = _AS.mailbox_for(conn, TID, _boxes.get(tenant["code"]) if hasattr(_boxes, "get") else None)
        _msg = AUTO.run_fetch(conn, CFG, TID, _box, _AS.auto_fetch_minutes(conn, TID, secret("AUTO_FETCH_MINUTES")), today)
        if _msg:
            st.toast(_msg, icon=":material/mail:")
        AUTO.run_isolation(conn)        # 每天一次的資料隔離檢查（結果只在後台顯示）
    except Exception as e:  # noqa: BLE001  自動執行失敗不影響使用
        print(f"自動執行失敗：{type(e).__name__}: {e}")

# ---------- 工作台、看板、客戶主檔、行事曆與甘特圖 ----------
if page in dashboard_pages.PAGES:
    dashboard_pages.render(page, conn, CFG, TID, me, today)
    st.stop()

# ---------- 管理頁 ----------
if page in MP.PAGES:
    if page == "經營總覽":
        MP.overview_page(conn, CFG, TID, me, today, GEMINI_KEY, GEMINI_MODEL)
    else:
        {"風險與交辦": MP.risks_page, "團隊": MP.team_page, "財務收款": MP.finance_page,
         "管理中心": MP.admin_center}[page](conn, CFG, TID, me, today)
    st.stop()

# ---------- 案件頁 ----------
if page == "案件頁":
    from casemgr import case_page
    case_page.render(conn, CFG, TID, me, today, IS_SALES, case_picker, GEMINI_KEY, GEMINI_MODEL)
    st.stop()

# ---------- 案件總覽 ----------
if page == "案件總覽":
    from casemgr.flow import flow_state as _flow
    rows = conn.execute("SELECT * FROM cases WHERE tenant_id=? ORDER BY id DESC", (TID,)).fetchall()
    from casemgr import supervision as SV
    _flags = SV.flags(conn, TID)
    data = []
    for r in rows:
        miss = C.missing_items(conn, CFG, TID, r["id"])
        status, _ = C.lead_status(conn, CFG, TID, r["id"])
        data.append({"案號": r["case_no"], "客戶": r["company_name"], "登記信箱": r["contact_email"] or "（無）",
                     "負責業務": r["owner"] or "", "階段": r["stage"], "資料完整度": status,
                     "待補": sum(m["status"] == "待補" for m in miss),
                     "待確認": sum(m["status"] == "待確認" for m in miss),
                     "人工核對": r["review_note"] or ("" if not r["needs_review"] else "待核對"),
                     "督導": "高風險" if r["id"] in _flags else "",
                     "下一步": _flow(conn, CFG, TID, r)["下一步"],      # 與案件頁表頭同一判斷（S4-02）
                     "下次跟進": r["next_followup_on"] or ""})
    review = [r for r in rows if r["needs_review"]]
    for column, (label, value) in zip(st.columns(4), [
        ("案件總數", len(rows)),
        ("待補資料", sum(row["待補"] > 0 for row in data)),
        ("待人工核對", len(review)),
        ("待我簽核", n_mine),
    ]):
        column.metric(label, value, border=True)
    header, action = st.columns([3, 1], vertical_alignment="center")
    header.subheader("案件清單")
    action.button("登錄新詢價", icon=":material/add:", type="primary", width="stretch",
                  on_click=open_page, args=("登錄單筆來源",))
    if data:
        search, stage_picker = st.columns([2, 1])
        query = search.text_input("搜尋案件", placeholder="客戶名稱、案號、業務或信箱").strip().casefold()
        stage = stage_picker.selectbox("案件階段", sorted({row["階段"] for row in data}),
                                      index=None, placeholder="全部階段")
        visible = [
            row for row in data
            if (stage is None or row["階段"] == stage)
            and any(query in str(row[field]).casefold() for field in ("案號", "客戶", "負責業務", "登記信箱"))
        ]
        if visible:
            st.dataframe(pd.DataFrame(visible), width="stretch", hide_index=True)
        else:
            st.info("沒有符合條件的案件。")
    else:
        st.info("目前還沒有案件。登錄第一筆詢價，或從「批次匯入與歸案」批次建立。")
    if review:
        st.subheader("待人工核對歸案")
        for r in review:
            with st.expander(safe_text(f"{r['case_no']} {r['company_name']}：{r['review_note']}")):
                owner = st.text_input("指定負責業務", key=f"o{r['id']}")
                note = st.text_input("核對說明", key=f"n{r['id']}")
                if st.button("完成核對", key=f"b{r['id']}"):
                    C.resolve_review(conn, TID, r["id"], ACTOR, owner, note)
                    st.rerun()
    if rows:
        with st.expander("改派負責業務", icon=":material/swap_horiz:"):
            st.caption("報價、摘要、待辦都跟著案件轉給新負責人；原負責人之後看不到這個案件。改派會記在異動紀錄。")
            staff_names = [r[0] for r in conn.execute(
                "SELECT name FROM staff WHERE tenant_id=? AND active=1 AND role=? ORDER BY id", (TID, C.ASSIGNABLE_ROLES[0]))]
            rc = st.selectbox("案件", [dict(r) for r in rows], key="ra_case",
                              format_func=lambda r: safe_text(f"{r['case_no']} {r['company_name']}（{r['owner'] or '未指派'}）"))
            ro = st.selectbox("新負責業務", staff_names, key="ra_owner",
                              help="只能派給業務；主管與總經理不承接個案。")
            rr = st.text_input("改派理由", key="ra_reason", placeholder="例如：原負責人休假、客戶指定窗口")
            if st.button("改派", key="ra_go"):
                try:
                    old = C.reassign_owner(conn, TID, rc["id"], ro, ACTOR, rr)
                    st.success(f"已由 {old or '未指派'} 改派給 {ro}。")
                except C.CaseError as e:
                    st.error(str(e))
        with st.expander("督導與提醒", icon=":material/flag:"):
            st.caption("標記高風險會顯示在案件總覽與案件頁；提醒會出現在負責業務的通知與工作台，業務按「已讀」才算收到。")
            sc = st.selectbox("案件", [dict(r) for r in rows], key="sv_case",
                              format_func=lambda r: safe_text(f"{r['case_no']} {r['company_name']}（{r['owner'] or '未指派'}）"
                                                              + ("　高風險" if r["id"] in _flags else "")))
            cur = _flags.get(sc["id"])
            risk = st.checkbox("高風險", value=bool(cur), key=f"sv_risk_{sc['id']}")
            why = st.text_input("標記原因", value=(cur or {}).get("reason") or "", key=f"sv_why_{sc['id']}",
                                placeholder="例如：客戶預算砍半、競爭對手報價較低")
            if st.button("儲存標記", key="sv_flag"):
                try:
                    SV.set_flag(conn, TID, sc["id"], risk, why, ACTOR, me["role"])
                    st.success("已儲存案件標記。")
                    st.rerun()
                except C.CaseError as e:
                    st.error(str(e))
            st.divider()
            msg = st.text_area(f"提醒負責人：{sc['owner'] or '（未指派）'}", key=f"sv_msg_{sc['id']}", max_chars=SV.MAX_REMINDER,
                               placeholder="例如：客戶週五前要回覆預算，請今天先電話確認")
            if st.button("送出提醒", key="sv_send", type="primary"):
                try:
                    SV.send_reminder(conn, TID, sc["id"], msg, ACTOR, me["role"])
                    st.success("已送出站內提醒。")
                except C.CaseError as e:
                    st.error(str(e))
            hist = SV.case_reminders(conn, TID, sc["id"])
            if hist:
                st.dataframe(pd.DataFrame([{"送出": h["sent_at"][:16], "提醒人": h["sent_by"], "收件": h["recipient"],
                                            "內容": h["message"], "已讀": (h["ack_at"] or "")[:16] or "未讀"} for h in hist]),
                             hide_index=True, width="stretch")
        with st.expander("維護公司別名"):
            a = st.text_input("別名"); c = st.text_input("正式公司名稱")
            if st.button("新增別名") and a and c:
                C.add_alias(conn, TID, a, c, ACTOR); st.success("已新增")

# ---------- 登錄單筆來源 ----------
elif page == "登錄單筆來源":
    fields = CFG.all_fields(tenant["industry"])
    if GEMINI_KEY:
        with st.expander("錄音轉逐字稿（AI）", icon=":material/mic:"):
            st.caption("上傳訪談錄音，AI 轉成逐字稿後填進下方「原文」，請先校對再儲存。錄音內容（含個資）會送到 Gemini，"
                       "請確認客戶已同意錄音與使用；15 MB 以內，較長的錄音請先剪段。")
            audio = st.file_uploader("音檔", type=["mp3", "wav", "m4a", "aac", "ogg", "flac"], key="src_audio")
            consent = st.checkbox("已取得受訪者同意錄音，並同意將錄音送 AI 轉寫", key="src_consent")
            if audio is not None and st.button("轉成逐字稿", key="src_transcribe", disabled=not consent):
                from casemgr import ai_assist as AIA
                with st.spinner("轉逐字稿中，較長的錄音可能要一兩分鐘…"):
                    try:
                        AQ.take(conn, TID, ACTOR, "錄音轉逐字稿")
                        st.session_state["src_body"] = AIA.transcribe(audio.getvalue(), audio.name, GEMINI_KEY, GEMINI_MODEL)
                        st.session_state["src_kind"] = "錄音逐字稿"
                        st.session_state["src_ref"] = audio.name
                        st.session_state["src_from_audio"] = audio.name
                        C.log_event(conn, TID, None, "AI錄音轉逐字稿", ACTOR, file=audio.name, model=GEMINI_MODEL,
                                    consent=True)
                        conn.commit()
                        st.success("已填入下方「原文」，請校對錄音日期、說話者與數字後再儲存。")
                    except C.CaseError as e:
                        st.error(str(e))
    with st.form("src"):
        c1, c2, c3 = st.columns(3)
        company = c1.text_input("客戶公司")
        email = c2.text_input("登記信箱（沒有可留空）")
        kind = c3.selectbox("來源類型", list(C.SOURCE_PRIORITY), key="src_kind")
        c4, c5 = st.columns(2)
        said_on = c4.date_input("發言／來信日期", value=today)
        ref = c5.text_input("來源編號（例如 M24、檔名）", key="src_ref")
        body = st.text_area("原文", key="src_body", height=200)
        st.markdown("**從原文擷取的欄位候選值**（未提及的欄位留空）")
        values = {}
        cols = st.columns(3)
        for i, f in enumerate(fields):
            col = cols[i % 3]
            if f.type == "enum":
                v = col.selectbox(f.label, [""] + list(f.options), key=f"f_{f.code}")
            elif f.type == "multi":
                v = col.multiselect(f.label, list(f.options), key=f"f_{f.code}")
            elif f.type == "bool":
                v = {"": "", "是": True, "否": False}[col.selectbox(f.label, ["", "是", "否"], key=f"f_{f.code}")]
            else:
                v = col.text_input(f.label + ("（YYYY-MM-DD）" if f.type == "date" else ""), key=f"f_{f.code}")
            values[f.code] = (f, v)
        approx = st.multiselect("哪些值是約數", [f.label for f in fields])
        if st.form_submit_button("儲存來源並歸案", type="primary"):
            if not company.strip():
                st.error("請填客戶公司"); st.stop()
            m = C.find_or_create_case(conn, TID, company, email, said_on, ACTOR)
            if IS_SALES and m.created:     # 業務自己登錄的新案，預設由自己負責
                conn.execute("UPDATE cases SET owner=? WHERE id=? AND owner IS NULL", (ACTOR, m.case_id))
                conn.commit()
            elif IS_SALES and not DG.is_owner(conn, TID, m.case_id, ACTOR):
                st.info("這筆來源歸入了其他業務負責的既有案件，不會出現在你的案件清單；如需接手請找業務主管指派。")
            sid, dup = C.register_source(conn, TID, m.case_id, kind, said_on, body, ref=ref, sender=email,
                                         sent_at=said_on.isoformat(),
                                         suspicious_patterns=CFG.common.suspicious_patterns)
            flag = conn.execute("SELECT suspicious_reason FROM sources WHERE id=?", (sid,)).fetchone()[0]
            if flag:
                st.error(f"可疑來信（{flag}）：信中指令不會執行，已列入待辦，請向登記窗口電話核實。")
            if dup:
                st.warning("這份來源與既有來源相同（重複轉寄），已保存紀錄但只計一次。")
            else:
                n = 0
                for code, (f, v) in values.items():
                    if v in ("", None, []):
                        continue
                    if f.type == "number":
                        try:
                            v = float(v); v = int(v) if v.is_integer() else v
                        except ValueError:
                            st.error(f"{f.label} 不是數字"); continue
                    C.add_candidate(conn, TID, m.case_id, sid, code, v, said_on, body[:200], f.label in approx)
                    n += 1
                st.success(f"{'建立新案件' if m.created else '歸入既有案件'}，新增 {n} 個候選值。")
                if GEMINI_KEY and kind == "錄音逐字稿" and st.session_state.pop("src_from_audio", None) and not flag:
                    from casemgr import ai_assist as AIA
                    if not DG.is_owner(conn, TID, m.case_id, ACTOR):
                        st.info("錄音分析要由案件負責業務產生：請負責業務到「資料摘要」對這份逐字稿按「用 AI 產生摘要草稿」。")
                    else:
                        with st.spinner("AI 分析錄音內容（需求重點、客戶疑慮、建議追問）…"):
                            try:
                                AQ.take(conn, TID, ACTOR, "錄音分析")
                                AIA.draft_digest(conn, TID, m.case_id, sid, ACTOR, GEMINI_KEY, GEMINI_MODEL, recording=True)
                                st.success("已產生錄音分析草稿，請到「資料摘要」校對後確認，主管才看得到。")
                            except C.CaseError as e:
                                st.warning(f"逐字稿已儲存，但錄音分析沒有產生：{e}")
            if m.needs_review:
                st.warning(f"待人工核對：{m.note}")

# ---------- 需求確認與補件 ----------
elif page == "需求確認與補件":
    case = case_picker("rq")
    RO = not DG.is_owner(conn, TID, case["id"], ACTOR)    # 非負責業務（主管）只能看
    from casemgr import supervision as SV
    _flag = SV.flags(conn, TID).get(case["id"])
    if _flag:
        st.error(f"主管標記為高風險：{_flag['reason']}（{_flag['flagged_by']}）", icon=":material/flag:")
    for _r in SV.open_reminders(conn, TID, ACTOR):
        if _r["case_id"] == case["id"]:
            c1, c2 = st.columns([5, 1], vertical_alignment="center")
            c1.warning(f"{_r['sent_by']} 提醒：{_r['message']}", icon=":material/campaign:")
            if c2.button("已讀", key=f"ack_case_{_r['id']}"):
                SV.acknowledge(conn, TID, _r["id"], ACTOR)
                st.rerun()
    if not RO:
        with st.expander("下次跟進" + (f"：{case['next_followup_on']}" if case["next_followup_on"] else "（未排）"),
                         icon=":material/event:"):
            _d = st.date_input("下次跟進日", value=date.fromisoformat(case["next_followup_on"]) if case["next_followup_on"] else None,
                               min_value=today, key=f"nf_d_{case['id']}")
            _n = st.text_input("要做什麼", value=case["next_followup_note"] or "", key=f"nf_n_{case['id']}",
                               placeholder="例如：電話確認預算", max_chars=200)
            c1, c2 = st.columns(2)
            if c1.button("儲存", key=f"nf_s_{case['id']}", type="primary"):
                try:
                    SV.set_next_followup(conn, TID, case["id"], _d, _n, ACTOR, today); st.rerun()
                except C.CaseError as e:
                    st.error(str(e))
            if case["next_followup_on"] and c2.button("清除", key=f"nf_c_{case['id']}"):
                SV.set_next_followup(conn, TID, case["id"], None, "", ACTOR, today); st.rerun()
    elif case["next_followup_on"]:
        st.caption(f"下次跟進：{case['next_followup_on']}　{case['next_followup_note'] or ''}")
    if RO:
        st.info(f"需求確認與補件由負責業務「{case['owner'] or '未指定'}」處理，你在這頁只能檢視。"
                "要換人處理，請到「案件總覽」的「改派負責業務」。", icon=":material/visibility:")
    from casemgr import deal_score as DS
    _sc = DS.score_case(conn, CFG, TID, case["id"], today)
    with st.expander(f"成交機率（規則估算）：{_sc['score']}%・{_sc['level']}", icon=":material/speed:"):
        st.progress(_sc["score"] / 100)
        for f in _sc["factors"]:
            st.markdown(f"- {safe_text(f)}")
        st.caption("階段基準分乘上各項係數，限制在 1～99%；只用於排序與警示，不是預測。")
    gemini_key = None if RO else GEMINI_KEY
    if gemini_key:
        with st.expander("下一步建議與跟進信（AI）", icon=":material/lightbulb:"):
            st.caption("依本案階段、成交機率、已確認需求、缺漏與待辦，給最多 3 條建議、風險看法與跟進信草稿；"
                       "建議只供參考，跟進信要你修改確認後才寄。")
            _nk = f"ai_next_out_{case['id']}"
            if st.button("產生建議", key=f"ai_next_{case['id']}"):
                from casemgr import ai_assist as AIA
                with st.spinner("思考中…"):
                    try:
                        AQ.take(conn, TID, ACTOR, "下一步建議")
                        out = AIA.next_steps(conn, CFG, TID, case["id"], today, ACTOR, gemini_key, GEMINI_MODEL)
                        st.session_state[_nk] = out
                        st.session_state[f"fu_subj_{case['id']}"] = out["email"]["subject"]
                        st.session_state[f"fu_body_{case['id']}"] = out["email"]["body"]
                    except C.CaseError as e:
                        st.error(str(e))
            out = st.session_state.get(_nk)
            if out:
                for i, x in enumerate(out["steps"], 1):
                    st.markdown(f"**{i}. {safe_text(x['action'])}**")
                    st.text(x["reason"])
                if out["risk"]:
                    st.caption("風險：" + out["risk"])
                if out["email"]["body"]:
                    st.markdown("**跟進信草稿**")
                    subj = st.text_input("主旨", key=f"fu_subj_{case['id']}")
                    body = st.text_area("內文", key=f"fu_body_{case['id']}", height=220)
                    if not case["contact_email"]:
                        st.info("本案沒有登記信箱，請改用電話跟進。")
                    elif not DG.is_owner(conn, TID, case["id"], ACTOR):
                        st.caption("只有負責業務可以寄出跟進信。")
                    else:
                        _nf = st.date_input("寄出後下次跟進（選填）", value=None, min_value=today,
                                            key=f"fu_nf_{case['id']}")
                        if st.button("試寄到測試信箱", key=f"fu_trial_{case['id']}"):
                            show_trial(trial_text, conn, MAIL, TID, case["id"], "跟進信", subj, body, ACTOR,
                                       [case["contact_email"]])
                        elif st.button("寄給客戶", key=f"fu_send_{case['id']}", type="primary"):
                            try:
                                r = send_ai_followup(conn, CFG, MAIL, TID, case["id"], subj, body, today, ACTOR)
                                if _nf and r["status"] in ("已寄出", PREVIEW):
                                    SV.set_next_followup(conn, TID, case["id"], _nf, "跟進信寄出後跟進", ACTOR, today)
                                if r["status"] == "已寄出":
                                    st.success(f"已寄出，追問期限 {r.get('due_on')}。")
                                elif r["status"] == PREVIEW:
                                    st.warning("寄信模式是 dryrun：只存成預覽，尚未寄出。")
                                elif r["status"] == "已寄過":
                                    st.info("同一份內容已經寄過。")
                                else:
                                    st.warning(f"{r['status']}：{r.get('error') or ''}")
                            except C.CaseError as e:
                                st.error(str(e))
    if gemini_key:
        with st.expander("AI 擷取建議值（Gemini）", icon=":material/auto_awesome:"):
            st.caption("對本案還沒跑過的來源請 AI 找需求值。只會新增「建議值」，每個值都附逐字原句，仍要你逐欄確認；"
                       "送出前會遮罩信箱與電話，可疑來信不送。")
            if st.button("開始擷取", key="ai_run"):
                from casemgr import ai_extract as AI
                bar = st.progress(0.0, text="送出來源給 AI…")

                def _prog(i, n, secs):
                    bar.progress(i / n, text=f"第 {i}／{n} 份來源完成（{secs:.1f} 秒）")
                try:
                    AQ.take(conn, TID, ACTOR, "擷取建議值")
                    r = AI.extract_case(conn, CFG, TID, case["id"], ACTOR, gemini_key,
                                        secret("GEMINI_MODEL") or AI.DEFAULT_MODEL, progress=_prog)
                    bar.empty()
                    st.success(f"處理 {r['來源數']} 份來源，新增 {r['新增']} 個建議值。"
                               + ("" if r["來源數"] else "（本案來源都跑過了）"))
                    if r["來源數"]:
                        st.caption(f"耗時 {r['耗時']} 秒（最慢一份 {r['最慢']} 秒）・模型 {r['模型']}")
                    if r["丟掉"]:
                        st.caption("沒採用：" + "；".join(r["丟掉"][:10]))
                except C.CaseError as e:
                    bar.empty()
                    st.error(str(e))
    views = C.field_views(conn, CFG, TID, case["id"])
    # 需求進度摘要：各狀態數量加總等於欄位數，可篩選
    _cnt = {s_: sum(v.status == s_ for v in views) for s_ in ("已確認", "建議值", "衝突", "缺漏")}
    st.caption(f"共 {len(views)} 欄：已確認 {_cnt['已確認']}、待確認（建議值）{_cnt['建議值']}、衝突 {_cnt['衝突']}、缺漏 {_cnt['缺漏']}"
               f"｜必填優先、衝突與缺漏排前面")
    # 需求完成進度分開看（S3-06）：資料取得（含建議值）、業務核實、報價準備（必填已確認）
    _n = len(views) or 1
    _got = sum(v.status in ("已確認", "建議值", "衝突") for v in views)
    _req = [v for v in views if v.field.required]
    _req_ok = sum(v.status == "已確認" for v in _req)
    # 「必填已填寫」與「必填已確認」分開標示（S4-01）：有值不代表業務已向客戶核實
    _req_filled = sum(v.status in ("已確認", "建議值", "衝突") for v in _req)
    st.caption(f"資料取得 {_got}／{len(views)}（{_got / _n:.1%}）｜業務核實 {_cnt['已確認']}／{len(views)}"
               f"（{_cnt['已確認'] / _n:.1%}）｜必填已填寫 {_req_filled}／{len(_req)}｜必填已確認 {_req_ok}／{len(_req)}")
    _flt = st.segmented_control("顯示", ["必填未確認", "全部", "已確認", "建議值", "衝突", "缺漏"],
                                default="必填未確認", key=f"rqf_{case['id']}",
                                help="必填未確認：必填欄位中還沒按「確認」的（含已有建議值、衝突、缺漏），不含已確認欄位。"
                                     "已確認：業務已核實。建議值：系統從來源擷取、待業務確認。衝突：來源說法不一。"
                                     "缺漏：還沒有任何資料。") or "全部"
    _sugg = [v for v in views if v.status == "建議值"]
    _visible = [v for v in _sugg if (v.field.required if _flt == "必填未確認" else _flt in ("全部", "建議值"))]
    if _sugg and not RO:
        with st.expander(f"批次確認建議值 · 可見 {len(_visible)}／全部 {len(_sugg)}", icon=":material/done_all:"):
            st.caption("先選範圍，再勾選要確認的欄位；只會確認勾選的欄位，沒勾的保留原狀。衝突與缺漏請逐欄處理。")
            _scope = st.radio("範圍", [f"目前篩選可見的 {len(_visible)} 項", f"全部建議值 {len(_sugg)} 項"],
                              horizontal=True, key=f"bats_{case['id']}")
            _pool = _visible if _scope.startswith("目前") else _sugg
            _pick = st.multiselect("已向客戶核對、可直接確認的欄位", [v.field.code for v in _pool],
                                   format_func=lambda c_: next(f"{v.field.label}：{_DSP.value_text(v.suggested, v.field)}" for v in _pool
                                                               if v.field.code == c_), key=f"bat_{case['id']}_{len(_pool)}")
            if _pick:
                st.caption(f"預覽：將確認 {len(_pick)} 欄（" + "、".join(v.field.label for v in _pool if v.field.code in _pick)
                           + f"），其餘 {len(_sugg) - len(_pick)} 項建議值不變。")
            if st.button("確認勾選的欄位", key=f"batb_{case['id']}", type="primary", disabled=not _pick):
                try:
                    n_ = C.confirm_many(conn, CFG, TID, case["id"], _pick, ACTOR)
                    st.success(f"已確認 {n_} 個欄位")
                    st.rerun()
                except C.CaseError as e:
                    st.error(str(e))
    _order = {"衝突": 0, "缺漏": 1, "建議值": 2, "已確認": 3}
    views = sorted(views, key=lambda v: (not v.field.required, _order[v.status]))
    if _flt == "必填未確認":     # 必填都確認後顯示空清單與完成提示，不再退回列出已確認項目（S4-01）
        views = [v for v in views if v.field.required and v.status != "已確認"]
        if not views:
            st.success(f"必填 {len(_req)} 欄都已確認，可以推進階段或試算報價。選「全部」可檢視所有欄位。")
    elif _flt != "全部":
        views = [v for v in views if v.status == _flt]
    for v in views:
        f = v.field
        badge = {"已確認": "✅", "建議值": "🟡", "衝突": "🔴", "缺漏": "⚪"}[v.status]
        title = f"{badge} {f.label}{'（必填）' if f.required else ''}：{v.status}"
        if v.status == "已確認":
            title += f" → {_DSP.value_text(v.confirmed, f)}"
        with st.expander(title, expanded=v.status == "衝突"):
            if v.note:
                st.caption(v.note)
            if v.candidates:
                st.table(pd.DataFrame([{"值": _DSP.value_text(c["value"], f), "來源": c["kind"] + ("（AI）" if c.get("extractor") == "AI" else ""),
                                        "編號": c["ref"], "日期": c["said_on"],
                                        "約數": "是" if c["approximate"] else "", "原句": c["quote"]}
                                       for c in v.candidates]))
            if RO:
                continue
            default = v.confirmed if v.status == "已確認" else v.suggested
            val = _field_input(f, default, f"cv_{case['id']}_{f.code}")
            reason = st.text_input("採用理由", key=f"cr_{case['id']}_{f.code}", **keep(f"cr_{case['id']}_{f.code}"))
            _b1, _b2 = st.columns(2)
            if v.status == "已確認" and _b2.button("復原上一版", key=f"cu_{f.code}", help="撤回最新一次確認，回到前一版"):
                try:
                    C.undo_confirm(conn, CFG, TID, case["id"], f.code, ACTOR)
                    st.rerun()
                except C.CaseError as e:
                    st.error(str(e))
            if _b1.button("確認此欄位", key=f"cb_{f.code}"):
                try:
                    C.confirm_field(conn, CFG, TID, case["id"], f.code, val, ACTOR, reason, v.suggested_candidate_id)
                    st.rerun()
                except C.CaseError as e:
                    st.error(str(e))

    st.subheader("補件信預覽")
    letter = C.render_followup_letter(conn, CFG, TID, case["id"])
    if not letter["items"]:
        _nb = C.needs_breakdown(conn, CFG, TID, case["id"])
        if _nb["待確認"]:
            st.success("必填資料都已取得，請確認建議值後推進到提案。")
        elif case["stage"] in ("新進", "需求確認", "可行性評估"):
            st.success("必填資料都已確認，可以推進到提案。")
        else:      # 已過需求階段：只顯示現行步驟（S5-02）
            st.success(f"需求已完成，目前在「{case['stage']}」階段：下一步請到報價或核准與寄送處理。")
    elif letter["phone_todo"]:
        st.warning("沒有登記信箱，不可寄信。請改走電話待辦：" + "、".join(i["label"] for i in letter["items"]))
    else:
        st.text(f"收件：{letter['to']}　副本：{letter['cc'] or '（負責業務）'}\n主旨：{letter['subject']}")
        st.text_area("內容", letter["body"], height=220, disabled=RO)
    if letter["items"] and not letter["phone_todo"] and not RO:
        sent_on = st.date_input("補件信寄出日", value=today)
        nf_after = st.date_input("寄出後下次跟進（選填）", value=None, min_value=today, key=f"nf_after_{case['id']}")
        if st.button("試寄補件信到測試信箱", key="trial_letter"):
            show_trial(trial_followup_letter, conn, CFG, MAIL, TID, case["id"], ACTOR)
        if st.button("寄出補件信"):
            try:
                r = send_followup(conn, CFG, MAIL, TID, case["id"], sent_on, ACTOR)
                if nf_after and r["status"] in ("已寄出", PREVIEW):
                    SV.set_next_followup(conn, TID, case["id"], nf_after, "補件信寄出後跟進", ACTOR, today)
                if r["status"] == "已寄出":
                    st.success(f"已寄出（投遞：{', '.join(r['delivered_to'])}），追問期限 {r['due_on']}")
                elif r["status"] == PREVIEW:
                    st.warning("寄信模式是 dryrun：只存成 .eml 預覽，尚未實際寄出，也還沒開始算追問期限。")
                elif r["status"] == "已寄過":
                    st.info(r["note"])
                elif r["status"] == DEFERRED:
                    st.warning(f"延後寄送：{r['error']}。信沒有送出，之後再按一次即可。")
                else:
                    st.error(f"寄送{r['status']}：{r['error']}")
            except C.CaseError as e:
                st.error(str(e))
    if not RO and conn.execute("SELECT 1 FROM followups WHERE case_id=? AND resolved_on IS NULL", (case["id"],)).fetchone():
        st.caption("此案有待追問的補件信。收到客戶實質回覆（不含休假自動回覆）後請標記：")
        if st.button("客戶已實質回覆"):
            C.resolve_followup(conn, TID, case["id"], today, ACTOR); st.rerun()

    sus = conn.execute("SELECT * FROM sources WHERE case_id=? AND tenant_id=? AND suspicious=1", (case["id"], TID)).fetchall()
    if sus:
        st.subheader("可疑來信")
        for srow in sus:
            st.error(f"{srow['received_on']} {srow['ref'] or ''}：{srow['suspicious_reason']}\n\n{srow['body']}")
            if RO:
                continue
            note = st.text_input("查核說明（例如：已電話向登記窗口確認）", key=f"sus{srow['id']}")
            if st.button("標記已查核", key=f"susb{srow['id']}"):
                try:
                    C.clear_suspicious(conn, TID, srow["id"], ACTOR, note); st.rerun()
                except C.CaseError as e:
                    st.error(str(e))

    srcs = case_sources(conn, TID, case["id"])
    if srcs and RO:
        with st.expander(f"此案件的來源（{len(srcs)}）"):
            for srow in srcs:
                st.text(f"{srow['received_on']}　{srow['kind']}　{safe_text(srow['ref'] or '')}")
    elif srcs:
        with st.expander(f"此案件的來源（{len(srcs)}）與解除歸案"):
            st.caption("歸錯案時，可把來源放回待歸案。尚未被需求確認採用的候選值會一併作廢；已被採用的會擋住並提示。")
            for srow in srcs:
                tag = "　【系統自動歸入】" if srow["auto"] else ""
                st.text(f"{srow['received_on']}　{srow['kind']}　{safe_text(srow['ref'] or '')}{tag}")
                ok = st.checkbox("確認要解除這份來源的歸案（已手動擷取、尚未被需求確認採用的候選值會被刪除）", key=f"uok{srow['id']}")
                if st.button("解除歸案", key=f"ub{srow['id']}", disabled=not ok):
                    try:
                        unassign_source(conn, TID, srow["id"], ACTOR)
                        st.rerun()
                    except C.CaseError as e:
                        st.error(str(e))

    st.subheader("階段推進")
    st.write(f"目前階段：**{case['stage']}**")
    if RO:
        st.stop()
    c1, c2 = st.columns(2)
    to = c1.selectbox("推進到", C.STAGES[1:] + [C.LOST])
    why = c2.text_input("原因／依據")
    if st.button("推進"):
        try:
            C.advance_stage(conn, CFG, TID, case["id"], to, ACTOR, why); st.rerun()
        except C.CaseError as e:
            st.error(str(e))

# ---------- 報價試算 ----------
elif page == "資料摘要":
    case = case_picker("dg")
    owner = DG.is_owner(conn, TID, case["id"], ACTOR)
    if owner:
        st.caption("你是本案負責業務：可以看原文、撰寫摘要。按「確認」後，主管與總經理才看得到摘要與節錄；確認後再修改會退回草稿。")
    else:
        st.info(f"本案負責業務是 {case['owner'] or '（未指派）'}。你只看得到確認過的摘要與節錄，原始來信、逐字稿與筆記不顯示。")
    from casemgr import attachments as ATT
    from casemgr.runtime import attachment_store
    _atts = ATT.list_for(conn, TID, case["id"])
    with st.expander(f"案件附件（{len(_atts)}）", icon=":material/attach_file:", expanded=owner and not _atts):
        if not owner:
            st.caption("原檔只有負責業務看得到；內容請看下方確認過的摘要。")
        for att in _atts:
            a1, a2 = st.columns([3, 2])
            a1.markdown(safe_text(f"{att['name']}　{att['size'] / 1024:,.0f} KB　{att['uploaded_by']}・{att['uploaded_at'][:10]}")
                        + ("　（已轉成來源）" if att["source_id"] else ""))
            if owner:
                b1, b2, b3 = a2.columns(3)
                if b1.button("載入", key=f"att_get_{att['id']}", help="從雲端取回檔案後才能下載"):
                    try:
                        st.session_state[f"att_data_{att['id']}"] = ATT.download(conn, attachment_store(), TID, att["id"], ACTOR)
                    except C.CaseError as e:
                        st.error(str(e))
                got = st.session_state.get(f"att_data_{att['id']}")
                if got:
                    b1.download_button("下載", got[2], got[0], got[1], key=f"att_dl_{att['id']}")
                if not att["source_id"] and ATT._ext(att["name"]) in ATT.TEXT_TYPES and b2.button(
                        "轉成來源", key=f"att_src_{att['id']}", help="取出文字存成本案來源，之後可用 AI 擷取或寫摘要"):
                    try:
                        ATT.to_source(conn, CFG, attachment_store(), TID, att["id"], ACTOR, today)
                        st.rerun()
                    except C.CaseError as e:
                        st.error(str(e))
                if b3.button("刪除", key=f"att_del_{att['id']}"):
                    ATT.delete(conn, attachment_store(), TID, att["id"], ACTOR)
                    st.rerun()
        if owner:
            up = st.file_uploader("上傳附件（PDF、Word、Excel、文字、EML、圖片，15 MB 以內）",
                                  type=sorted(set(ATT.TYPES)), key=f"att_up_{case['id']}")
            if up is not None and st.button("上傳", key=f"att_go_{case['id']}", type="primary"):
                try:
                    ATT.upload(conn, attachment_store(), TID, case["id"], up.name, up.getvalue(), ACTOR)
                    st.rerun()
                except C.CaseError as e:
                    st.error(str(e))
    for d in DG.list_digests(conn, TID, case["id"], ACTOR):
        src = f"{d['source_kind']}・{d['source_ref'] or ''}" if d.get("source_kind") else "整案摘要"
        badge = "✅ 已確認" if d["status"] == DG.CONFIRMED else "📝 草稿"
        with st.container(border=True):
            st.markdown(f"**{safe_text(d['title'])}**　{badge}　<span style='color:gray'>{safe_text(src)}</span>",
                        unsafe_allow_html=True)
            if d.get("hidden"):
                st.caption("負責業務尚未確認，內容暫不開放。")
                continue
            if not owner:
                st.write(d["summary"])
                for x in d["excerpts"]:
                    st.markdown(f"> {safe_text(x)}")
                st.caption(f"{d['confirmed_by']} 確認於 {d['confirmed_at']}")
                continue
            summ = st.text_area("摘要", key=f"dgs_{d['id']}", max_chars=DG.MAX_SUMMARY, **keep(f"dgs_{d['id']}", d["summary"]))
            exc = st.text_area("相關節錄（一行一句，最多 6 句）", key=f"dge_{d['id']}",
                               **keep(f"dge_{d['id']}", "\n".join(d["excerpts"])))
            b1, b2, b3 = st.columns(3)
            for col, label, action in ((b1, "存草稿", "save"), (b2, "確認（主管可看）", "confirm"), (b3, "刪除", "delete")):
                if col.button(label, key=f"dg{action}_{d['id']}", type="primary" if action == "confirm" else "secondary"):
                    try:
                        DG.update_digest(conn, TID, d["id"], ACTOR, action, summ, exc.splitlines())
                        forget(f"dgs_{d['id']}", f"dge_{d['id']}")
                        st.rerun()
                    except C.CaseError as e:
                        st.error(str(e))
    if owner:
        st.subheader("新增摘要")
        sources = DG.case_sources(conn, TID, case["id"])
        pick = st.selectbox("對應來源", [None] + sources, key="dg_src",
                            format_func=lambda r: "整案摘要" if r is None else
                            safe_text(f"{r['kind']}・{r['ref'] or ''}・{r['received_on']}"))
        if pick:
            with st.expander("原文（只有負責業務看得到）"):
                st.text((pick["body"] or "")[:5000])
            if GEMINI_KEY and st.button("用 AI 產生摘要草稿", key=f"ai_dg_{pick['id']}", icon=":material/auto_awesome:",
                                        help="AI 寫摘要並挑逐字節錄，存成草稿；你確認後主管才看得到。"):
                from casemgr import ai_assist as AIA
                with st.spinner("AI 摘要中…"):
                    try:
                        AQ.take(conn, TID, ACTOR, "摘要草稿")
                        AIA.draft_digest(conn, TID, case["id"], pick["id"], ACTOR, GEMINI_KEY, GEMINI_MODEL,
                                         recording=pick["kind"] == "錄音逐字稿")
                        st.rerun()
                    except C.CaseError as e:
                        st.error(str(e))
        sk = f"{case['id']}_{pick['id'] if pick else 0}"
        title = st.text_input("標題", key=f"dg_title_{sk}",
                              **keep(f"dg_title_{sk}", "" if pick is None else f"{pick['kind']} {pick['ref'] or ''}".strip()))
        summ = st.text_area("摘要", key=f"dg_summary_{sk}", max_chars=DG.MAX_SUMMARY, **keep(f"dg_summary_{sk}"))
        default_exc = "\n".join(DG.suggested_excerpts(conn, TID, pick["id"])) if pick else ""
        exc = st.text_area("相關節錄（一行一句，最多 6 句；已帶入此來源擷取到的原句）", key=f"dg_exc_{sk}",
                           **keep(f"dg_exc_{sk}", default_exc))
        if st.button("新增為草稿", type="primary"):
            try:
                DG.add_digest(conn, TID, case["id"], ACTOR, title, summ, exc.splitlines(), pick["id"] if pick else None)
                forget(f"dg_title_{sk}", f"dg_summary_{sk}", f"dg_exc_{sk}")
                st.success("已新增草稿，確認後主管才看得到。")
                st.rerun()
            except C.CaseError as e:
                st.error(str(e))

elif page == "報價試算":
    st.caption("內部試算視圖")
    case = case_picker("qt")
    ind = CFG.industries[tenant["industry"]]
    pct = lambda v: "待提供" if v is None else f"{v:.0%}"  # noqa: E731
    st.caption(f"{ind.name} 設定：管理費率 {pct(ind.mgmt_fee_rate)}、目標毛利 {pct(ind.target_margin)}、"
               f"底價毛利 {pct(ind.min_margin)}、稅率 {CFG.common.tax_rate:.0%}")
    seed_key = f"items_seed_{case['id']}"
    from casemgr import quote_tools as QT
    TU.back_button("qt_back")
    _rej = QT.latest_rejection(conn, TID, case["id"])
    if _rej:
        st.error(f"v{_rej['version']} 被 {_rej['approver']}（{_rej['role']}）退回：{_rej['note']}"
                 + (f"\n\n請修改：**{'、'.join(_rej['labels'])}**" if _rej["labels"] else ""), icon=":material/undo:")

    def _load_base(base, label):
        rows = []
        notes = base.get("notes", {})
        lab = {}
        for qv in QT.versions(conn, TID, case["id"]):
            for it in QT.items_of(qv):
                lab.setdefault(it["code"], (it["label"], it["amount"]))
        src_items = {}
        if base.get("_quote_id"):
            src_items = {i["code"]: i for i in QT.items_of(get_quote_row(base["_quote_id"]))}
        if base.get("rows"):
            src_items = {r["代碼"]: {"label": r["項目"], "amount": r["金額"]} for r in base["rows"]}
        for c in base["codes"]:
            it = src_items.get(c)
            rows.append({"代碼": c, "項目": it["label"] if it else lab.get(c, (c, 0))[0],
                         "金額": int(it["amount"]) if it else int(lab.get(c, ("", 0))[1])})
        st.session_state[seed_key] = pd.DataFrame(rows or [{"代碼": "item1", "項目": "", "金額": 0}])
        st.session_state[seed_key + "_notes"] = notes
        st.session_state[seed_key + "_v"] = st.session_state.get(seed_key + "_v", 0) + 1
        st.session_state[f"inc_{case['id']}"] = "\n".join(base.get("included", []))
        st.session_state[f"exc_{case['id']}"] = "\n".join(base.get("excluded", []))
        if base.get("manual"):
            st.session_state[f"manual_{case['id']}"] = str(base["manual"])
        st.session_state[seed_key + "_from"] = label

    def get_quote_row(qid):
        return conn.execute("SELECT * FROM quotes WHERE id=?", (qid,)).fetchone()

    _copy = st.session_state.pop("qt_copy_from", None)
    if _copy:
        _b = QT.copy_base(conn, TID, _copy)
        _load_base({**_b, "_quote_id": _copy, "manual": _b["price_ex_tax"]}, f"複製自 v{_b['from_version']}")
    _draft = QT.load_draft(conn, case["id"], ACTOR)
    if _draft and seed_key not in st.session_state and not _copy:
        st.session_state[seed_key] = pd.DataFrame(_draft.get("rows") or [{"代碼": "item1", "項目": "", "金額": 0}])
        st.session_state[seed_key + "_notes"] = _draft.get("notes") or {}
        st.session_state[seed_key + "_v"] = st.session_state.get(seed_key + "_v", 0) + 1
        st.session_state[f"inc_{case['id']}"] = _draft.get("inc", "")
        st.session_state[f"exc_{case['id']}"] = _draft.get("exc", "")
        st.session_state[f"manual_{case['id']}"] = _draft.get("manual", "")
        st.session_state[seed_key + "_from"] = f"已恢復 {_draft['_saved_at'][:16]} UTC 自動保存的草稿"
    if st.session_state.get(seed_key + "_from"):
        st.info(st.session_state[seed_key + "_from"], icon=":material/history:")
    _vers0 = QT.versions(conn, TID, case["id"])
    if _vers0:      # 標明目前是草稿、最新版本在哪（S5-06）
        _lv = max(_vers0, key=lambda q_: q_["version"])
        st.caption(f":material/edit_note: 下方是**{'草稿（' + st.session_state[seed_key + '_from'] + '）' if st.session_state.get(seed_key + '_from') else '新的空白試算'}**，"
                   f"不是已存的報價。最新版本 v{_lv['version']}：{_lv['status']}、未稅 {_lv['price_ex_tax']:,}。")
        _c1, _c2 = st.columns(2)
        if _c1.button(f"載入最新版 v{_lv['version']} 為新草稿", key=f"qt_latest_{case['id']}"):
            _b = QT.copy_base(conn, TID, _lv["id"])
            _load_base({**_b, "_quote_id": _lv["id"], "manual": _b["price_ex_tax"]}, f"複製自 v{_b['from_version']}")
            st.rerun()
        if _c2.button("改用空白試算", key=f"qt_blank_{case['id']}"):
            for _k in (seed_key, seed_key + "_from", f"manual_{case['id']}"):
                st.session_state.pop(_k, None)
            st.rerun()
    with st.expander("從舊版或範本開始"):
        _vers = QT.versions(conn, TID, case["id"])
        _tpls = QT.templates(conn, TID)
        _opts = [("v", q["id"], f"報價 v{q['version']}（{q['status']}，未稅 {q['price_ex_tax']:,}）") for q in _vers] + \
                [("t", t["id"], f"範本：{t['name']}") for t in _tpls]
        if _opts:
            _o = st.selectbox("起始內容", _opts, format_func=lambda o: o[2], key=f"qt_base_{case['id']}")
            if st.button("帶入", key=f"qt_base_go_{case['id']}"):
                if _o[0] == "v":
                    _b = QT.copy_base(conn, TID, _o[1])
                    _load_base({**_b, "_quote_id": _o[1], "manual": _b["price_ex_tax"]}, f"複製自 v{_b['from_version']}")
                else:
                    _t = next(t for t in _tpls if t["id"] == _o[1])
                    _load_base(_t, f"套用範本「{_t['name']}」")
                st.rerun()
        else:
            st.caption("還沒有舊版或範本。")
        if _draft and st.button("捨棄自動保存的草稿", key=f"qt_drop_{case['id']}"):
            QT.clear_draft(conn, case["id"], ACTOR)
            for _k in (seed_key, seed_key + "_from", seed_key + "_notes"):
                st.session_state.pop(_k, None)
            st.rerun()
    if st.button("依已確認需求帶入計價項目（產業設定公式）"):
        try:
            derived, auto = case_items(conn, CFG, TID, case["id"])
            st.session_state[seed_key] = pd.DataFrame([{"代碼": c, "項目": l, "金額": int(a)} for c, l, a in auto])
            st.session_state[seed_key + "_derived"] = {k: str(v) for k, v in derived.items()}
            st.session_state[seed_key + "_v"] = st.session_state.get(seed_key + "_v", 0) + 1
            st.session_state[seed_key + "_notes"] = item_descriptions(
                ind, confirmed_values(conn, CFG, TID, case["id"]), derived)
            inc0, exc0, und0 = case_scope(conn, CFG, TID, case["id"])
            st.session_state[seed_key + "_undecided"] = und0
            st.session_state[f"inc_{case['id']}"] = "\n".join(inc0)
            st.session_state[f"exc_{case['id']}"] = "\n".join(exc0)
        except PricingError as e:
            st.warning(f"無法自動帶入：{e}。請先在「需求確認與補件」確認相關欄位，或手動輸入。")
    if st.session_state.get(seed_key + "_derived"):
        st.caption("衍生值：" + "、".join(f"{k}={v}" for k, v in st.session_state[seed_key + "_derived"].items()))
    seed = st.session_state.get(seed_key, pd.DataFrame([{"代碼": "item1", "項目": "", "金額": 0}]))
    _ql, _qr = st.columns([3, 2])      # 雙欄報價（S7-15）：左編輯品項、右固定摘要；窄螢幕自動上下排列
    with _ql:
        items = st.data_editor(seed, num_rows="dynamic", use_container_width=True, key=f"items_{case['id']}_{st.session_state.get(seed_key + '_v', 0)}")
        st.caption("自動帶入的金額可以手動修改；任何修改都會在建立報價版本時保存，並需重新核准。")
    picks = {}
    if ind.addons:
        with st.expander(f"加購品項（{len(ind.addons)} 項，依產業設定「加購品項」分頁）", expanded=False):
            for a in ind.addons:
                cc1, cc2 = st.columns([3, 1])
                # 品項名稱與備註來自上傳的產業設定檔：去掉 HTML／Markdown 特殊字元再顯示，避免設定檔夾帶指令碼
                cc1.markdown(f"**{safe_text(a['label'])}**　單位成本 {a['unit_cost']:,} 元／{safe_text(a['unit'] or '個')}"
                             + (f"　<span style='color:gray'>{safe_text(a['note'])}</span>" if a["note"] else ""),
                             unsafe_allow_html=True)
                picks[a["code"]] = cc2.number_input("數量", min_value=0, step=1, key=f"addon_{case['id']}_{a['code']}",
                                                    label_visibility="collapsed")
    c1, c2 = st.columns(2)
    manual = c1.text_input("人工改價（未稅，可留空）", key=f"manual_{case['id']}")
    budget_v = next((v.confirmed for v in C.field_views(conn, CFG, TID, case["id"])
                     if v.field.code == "budget" and v.status == "已確認"), None)
    budget = c2.text_input("客戶預算（未稅）", value="" if budget_v is None else str(budget_v))
    try:
        extra, extra_notes = addon_items(ind, picks)
        q = calculate_quote([(r["代碼"], r["項目"], r["金額"]) for _, r in items.iterrows()] + extra,
                            ind.mgmt_fee_rate, ind.target_margin, ind.min_margin, CFG.common.tax_rate, manual or None)
        with _qr:
            from casemgr import workhub_ui as _WU
            _WU.quote_summary(q, budget)
        m = st.columns(6)
        for col, (k, v) in zip(m, [("成本", q.cost), ("管理費", q.mgmt_fee), ("未稅建議", q.suggested_ex_tax),
                                   ("未稅底價", q.floor_ex_tax), ("採用未稅", q.price_ex_tax), ("含稅總價", q.total_incl_tax)]):
            col.metric(k, f"{v:,}")
        from casemgr import approval_policy as _AP
        _t1, _t2 = st.columns(2)
        _special = _t1.text_input("特殊條款（有填會送總經理）", key=f"spt_{case['id']}", **keep(f"spt_{case['id']}"))
        _pay = _t2.text_input("付款條件", key=f"pay_{case['id']}", placeholder="例如：簽約付 30%，驗收後 70%",
                              **keep(f"pay_{case['id']}"))
        _ev = _AP.evaluate(conn, CFG, TID, case["industry"] if "industry" in case.keys() else tenant["industry"],
                           price_ex_tax=q.price_ex_tax, total_incl_tax=q.total_incl_tax, cost=q.cost, mgmt_fee=q.mgmt_fee,
                           suggested_ex_tax=q.suggested_ex_tax, special_terms=_special)
        st.write(f"毛利率：**{q.margin:.2%}**（公司標準 {_ev['standard']['標準毛利率']:.0%}）　所需核准：**{'、'.join(_ev['roles'])}**")
        for _r in _ev["reasons"][1:]:
            (st.warning if _r["層級"] == "總經理" else st.info)(f"{_r['規則']}：{_r['說明']}" +
                                                               ("（送總經理）" if _r["層級"] == "總經理" else ""))
        _zero = _AP.missing_costs(q.items)
        if _zero:
            st.caption("金額為 0 的品項：" + "、".join(_zero) + "。若是不適用可忽略；若是成本漏填，請補上再送審。")
        if budget:
            label, diff = budget_position(budget, q)
            (st.error if label == "預算低於底價" else st.info)(f"{label}：差額 {diff:,} 元")
            from casemgr.pricing import budget_gap as _bgap
            from casemgr import management as _M
            _bx = _M.budget_context(conn, CFG, TID, case["id"])
            _bg = _bgap(budget, q.price_ex_tax, _bx["期間"], _bx["月數"])   # 預算與報價並列、標出倍數（S4-03、S4-13）
            _bc = st.columns(3)
            _bc[0].metric("客戶預算（未稅，換算合約期間）" if _bg["換算"] else "客戶預算（未稅）", f"{_bg['預算']:,}")
            _bc[1].metric("採用未稅報價", f"{_bg['報價']:,}")
            _bc[2].metric("差額", f"{_bg['差額']:,}", f"{_bg['倍數']:g} 倍" if _bg["倍數"] else None, delta_color="off")
            (st.warning if _bg["需核對"] else st.caption)(_bg["提示"])
        else:      # 客戶未提供預算仍可報價（S3-02）
            _bs = case["budget_status"] if "budget_status" in case.keys() else None
            st.info(f"客戶未提供預算（{_bs or '尚未標記原因，可在案件頁總覽選擇預算狀態'}）："
                    "公司政策允許依成本試算與服務量建立報價，送審時主管會看到這項說明；不需要先問到預算才能報價。")
        c3, c4 = st.columns(2)
        if st.session_state.get(seed_key + "_undecided"):
            st.warning("以下範圍項目的條件用到尚未確認的欄位，無法判斷包含與否，請確認需求或手動列入："
                       + "、".join(st.session_state[seed_key + "_undecided"]))
        inc = c3.text_area("範圍包含（依設定檔「範圍項目」帶入，可加上本案需求單特別講的項目）", key=f"inc_{case['id']}",
                           **keep(f"inc_{case['id']}"))
        exc = c4.text_area("範圍不包含（依設定檔「範圍項目」帶入，可加上本案特別講的項目）", key=f"exc_{case['id']}",
                           **keep(f"exc_{case['id']}"))
        _rows = [{"代碼": str(r["代碼"]), "項目": str(r["項目"]), "金額": int(r["金額"] or 0)} for _, r in items.iterrows()]
        _dd = {"rows": _rows, "manual": manual, "inc": inc, "exc": exc,
               "notes": st.session_state.get(seed_key + "_notes") or {}}
        _sig = json.dumps(_dd, ensure_ascii=False, sort_keys=True, default=str)
        if st.session_state.get(f"qt_sig_{case['id']}") != _sig and any(r["金額"] for r in _rows):
            QT.save_draft(conn, case["id"], ACTOR, _dd)           # 自動保存：中斷後回來可恢復
            st.session_state[f"qt_sig_{case['id']}"] = _sig
        st.caption("草稿已自動保存。")
        _notes_all = {**(st.session_state.get(seed_key + "_notes") or {}), **extra_notes}
        _issues = QT.check(conn, CFG, TID, case["id"], q.price_ex_tax, q.floor_ex_tax, [i.code for i in q.items],
                           _notes_all)
        if _issues:
            with st.expander(f"送核前檢查 · {len(_issues)} 項提示（只提示、不阻擋）"):
                st.dataframe(pd.DataFrame(_issues), width="stretch", hide_index=True)
        if _rej and _rej["items"]:
            _still = [c for c in _rej["items"] if c in {r["代碼"] for r in _rows}]
            if _still:
                st.caption("被退回的品項：" + "、".join(_rej["labels"]) + "（請確認已修改金額或說明）")
        _submit = st.text_input("送審原因（給主管看，例如為何折讓或低於標準）", key=f"sbn_{case['id']}",
                                **keep(f"sbn_{case['id']}"))
        _std_m = _ev["standard"]["標準毛利率"]
        _low = _ev["standard"].get("低於標準", _ev["standard"]["毛利率"] < _std_m)
        if _low:      # 低毛利要寫理由才能送出（S4-14）；主管與總經理在審核摘要看到同一段文字
            st.warning(f"毛利率 {_ev['standard']['毛利率']:.1%} 低於公司標準 {_std_m:.0%}"
                       f"（差 {(_std_m - _ev['standard']['毛利率']) * 100:.1f} 個百分點）：請在「送審原因」寫明例外理由")
        b1, b2 = st.columns([1, 1])
        if b1.button("建立報價版本", type="primary", disabled=_low and not (_submit or "").strip(),
                     help="低於標準毛利率時需先填送審原因" if _low else None):
            try:
                save_quote_version(conn, CFG, TID, case["id"], q, today, ACTOR,
                                   [x.strip() for x in inc.splitlines() if x.strip()],
                                   [x.strip() for x in exc.splitlines() if x.strip()], _notes_all,
                                   special_terms=_special, payment_terms=_pay, submit_note=_submit)
                QT.clear_draft(conn, case["id"], ACTOR)
                st.session_state.pop(seed_key + "_from", None)
                st.success("已建立，狀態：待送核。請到「核准與寄送」送主管核准。")
            except C.CaseError as e:
                st.error(str(e))
        with b2.popover("存成報價範本"):
            _tn = st.text_input("範本名稱", key=f"tpl_name_{case['id']}")
            if st.button("儲存範本", key=f"tpl_save_{case['id']}"):
                try:
                    QT.save_template(conn, TID, _tn, {"codes": [r["代碼"] for r in _rows], "notes": _notes_all, "rows": _rows,
                                                       "included": [x.strip() for x in inc.splitlines() if x.strip()],
                                                       "excluded": [x.strip() for x in exc.splitlines() if x.strip()]},
                                     ACTOR)
                    st.success(f"已存成範本「{_tn}」")
                except C.CaseError as e:
                    st.error(str(e))
    except PricingError as e:
        # 報價錯誤引導：說明哪裡擋住、照順序修正，並列出目前的計價項目與未稅總額
        _rows_now = [{"代碼": str(r["代碼"]), "項目": str(r["項目"]), "金額": int(r["金額"] or 0)}
                     for _, r in items.iterrows()] if "items" in dir() else []
        _tot = sum(r["金額"] for r in _rows_now)
        _manual = str(st.session_state.get(f"manual_{case['id']}") or "").strip()
        _blank = _tot <= 0 and not _manual
        if _blank:      # 還沒輸入時是起始狀態，不顯示錯誤（S6-07）
            st.info("這是空白試算。請選一種方式開始：按上方「依已確認需求帶入計價項目」、用「載入最新版」或"
                    "「從舊版或範本開始」複製上一版，或直接在計價表新增品項與金額。", icon=":material/add_circle:")
        else:
            st.error(f"無法試算：{e}", icon=":material/block:")
        if not _blank:
            st.markdown("**請依序修正**")
        _steps = []
        if not _rows_now or _tot <= 0:
            _steps.append("1. 按上方「依已確認需求帶入計價項目」，或在計價表填入各項成本金額（目前成本合計 0）")
        if C.needs_breakdown(conn, CFG, TID, case["id"])["缺漏"]:
            _steps.append(f"{len(_steps) + 1}. 需求還有缺漏（{'、'.join(C.needs_breakdown(conn, CFG, TID, case['id'])['缺漏'])}），"
                          "公式會算出 0；先到「需求確認與補件」補齊")
        if "人工" in str(e) or "未稅報價" in str(e):
            _steps.append(f"{len(_steps) + 1}. 若有填「人工改價」，請改成正數或清空")
        _steps.append(f"{len(_steps) + 1}. 修正後畫面會自動重算；只有阻擋原因才會停止建立版本，提醒不會")
        if not _blank:
            st.markdown("\n".join(_steps))
        if _rows_now:
            st.dataframe(pd.DataFrame(_rows_now), width="stretch", hide_index=True)
            st.caption(f"目前成本合計 {_tot:,} 元")
        st.button("前往需求確認與補件", key="qt_go_rq", on_click=open_page, args=("需求確認與補件",))
    qs = conn.execute("SELECT version, quote_date, price_ex_tax, total_incl_tax, margin, required_roles, status"
                      " FROM quotes WHERE case_id=? ORDER BY version DESC", (case["id"],)).fetchall()
    if qs:
        st.subheader("報價版本")
        st.dataframe(pd.DataFrame([dict(r) for r in qs]), hide_index=True, use_container_width=True)
        st.button("在案件頁比較版本、查看舊版", type="tertiary",
                  on_click=TU.open_case, args=(case["id"], "報價"))

# ---------- 核准與寄送 ----------
elif page == "核准與寄送":
    def _show_review(q, roles):
        """審核摘要：客戶、負責人、總額、成本、毛利、折扣、付款條件、效期、送審原因、主管意見、前版差異、歷史。"""
        from casemgr import approval_policy as AP
        from casemgr import quote_tools as QT
        from casemgr.quotes import approval_history, quote_valid_until
        cs = conn.execute("SELECT * FROM cases WHERE id=?", (q["case_id"],)).fetchone()
        base = int(q["cost"]) + int(q["mgmt_fee"])
        disc = (int(q["suggested_ex_tax"]) - int(q["price_ex_tax"])) / int(q["suggested_ex_tax"]) * 100 if int(q["suggested_ex_tax"]) else 0
        summary = {"客戶": cs["company_name"], "案名／案號": cs["case_no"], "負責人": cs["owner"] or "未指派",
                   "版本": f"v{q['version']}（{q['created_by']} 建立）", "未稅": f"{q['price_ex_tax']:,}",
                   "含稅總額": f"{q['total_incl_tax']:,}", "成本＋管理費": f"{base:,}",
                   "毛利": f"{int(q['price_ex_tax']) - base:,}（{float(q['margin']):.1%}）",
                   "較建議價折讓": f"{disc:.1f}%", "付款條件": q["payment_terms"] or "未填",
                   "特殊條款": q["special_terms"] or "無", "效期至": quote_valid_until(CFG, tenant["industry"], q).isoformat(),
                   "需核准": roles, "送審原因": q["submit_note"] or "未填"}
        # 毛利例外與預算對照（M4-03、M4-09、G4-05）：差距、標準與送審原因放在同一張摘要
        from casemgr import datascope as _DS
        from casemgr import management as _M
        from casemgr.pricing import budget_gap as _bgap
        _std = float(CFG.industries[tenant["industry"]].target_margin)
        _mg = float(q["margin"])
        summary["毛利 vs 公司標準"] = (f"{_mg:.1%}／標準 {_std:.0%}，" + (f"低 {(_std - _mg) * 100:.1f} 個百分點" if _mg < _std
                                                                    else "已達標"))
        _bx = _M.budget_context(conn, CFG, TID, cs["id"])
        _bg = _bgap(_bx["預算"], int(q["price_ex_tax"]), _bx["期間"], _bx["月數"])
        summary["客戶預算（未稅）"] = ("未提供" if _bg["預算"] is None else f"{_bg['預算']:,}") + f"｜{_bg['提示']}"
        if _DS.is_test(cs):
            summary["資料性質"] = "測試案件：不計入正式業績與預估成交"
        st.dataframe(pd.DataFrame([{"項目": k, "內容": v} for k, v in summary.items()]), width="stretch", hide_index=True)
        if _bg["需核對"]:
            st.warning("預算差距過大：" + _bg["提示"])
        reasons = AP.quote_reasons(q)
        for r in reasons:
            if r["層級"] == "總經理":
                st.warning(f"升級總經理：{r['規則']}｜{r['說明']}")
            elif r["層級"] == "提示":
                st.info(f"{r['規則']}：{r['說明']}")
        if int(q["cost"]) <= 0:
            st.error("成本缺漏：不可當成零成本核准")
        appr = conn.execute("SELECT role AS 關卡, approver AS 簽核人, decision AS 決定, COALESCE(note,'') AS 意見, at AS 時間"
                            " FROM approvals WHERE quote_id=?", (q["id"],)).fetchall()
        if appr:
            st.markdown("**本版簽核（含主管意見）**")
            from casemgr.admin_ops import local_time as _lt
            st.dataframe(pd.DataFrame([{**dict(a), "時間": _lt(a["時間"], seconds=True)} for a in appr]),
                         width="stretch", hide_index=True)
        prev = conn.execute("SELECT id FROM quotes WHERE case_id=? AND version<? ORDER BY version DESC LIMIT 1",
                            (q["case_id"], q["version"])).fetchone()
        if prev:
            d = QT.diff(conn, TID, prev["id"], q["id"])
            st.caption("版本差異：" + d["摘要"])
            with st.expander("與前一版差異"):
                st.dataframe(pd.DataFrame(d["items"]), width="stretch", hide_index=True)
                st.dataframe(pd.DataFrame(d["totals"]), width="stretch", hide_index=True)
        from casemgr.quotes import status_trail as _trail
        _tr = _trail(conn, TID, q["case_id"])
        if _tr:
            with st.expander(f"報價狀態異動紀錄 · {len(_tr)}（版本、時間、操作者、異動後狀態）"):
                st.dataframe(pd.DataFrame(_tr), width="stretch", hide_index=True)
        hist = [h for h in approval_history(conn, TID, q["case_id"]) if h["版本"] != q["version"]]
        if hist:
            with st.expander(f"歷史簽核與退件原因 · {len(hist)}"):
                st.dataframe(pd.DataFrame(hist), width="stretch", hide_index=True)
        if st.toggle("簽核時間軸（各版送審、退回、改價、加簽、核准）", key=f"atl_{q['id']}"):     # G7-16
            from casemgr import workhub_ui as _WU
            _WU.approval_timeline(conn, TID, q["case_id"])

    st.caption(f"以 {me['name']}／{me['role']} 身分操作。核准只認登入者在人員名單中的在職角色，且不可核准自己建立的報價。")
    mine = {p["id"] for p in pending_for(conn, TID, me["name"])}
    qs = conn.execute("SELECT q.*, c.case_no, c.company_name, c.is_test FROM quotes q JOIN cases c ON c.id=q.case_id"
                      " WHERE c.tenant_id=? AND q.status != '作廢'" + (" AND c.owner=?" if IS_SALES else "")
                      + " ORDER BY q.id DESC", (TID, ACTOR) if IS_SALES else (TID,)).fetchall()
    if not qs:
        st.info("目前沒有報價版本。")
    for q in qs:
        roles = "、".join(json.loads(q["required_roles"]))
        from casemgr import datascope as _DS
        _tag = "【測試】" if _DS.is_test(q) else ""
        with st.expander(safe_text(f"{_tag}{q['quote_no'] or ''}　v{q['version']}　{q['company_name']}"
                                   f"　未稅 {q['price_ex_tax']:,}　{q['status']}"),
                         expanded=q["status"] in ("待送核", "待加簽", "已核准")):
            _show_review(q, roles)
            if q["status"] in ("待送核", "待加簽"):
                stage = pending_role(conn, q)
                need = approver_role_for(conn, TID, q, stage)
                st.write(f"等待：**{need}**" + (f"（業務主管自建的報價，「{stage}」這一關由{need}核准）" if need != stage else ""))
                if q["id"] not in mine:
                    st.caption("目前不是輪到你簽核" + ("（自己建立的報價需由他人核准）" if q["created_by"] == ACTOR else "") + "。")
                else:
                    _decs = ["核准", "附條件核准", "退回", "拒絕"] + (["升級總經理"] if stage == "業務主管" and need == "業務主管" else [])
                    dec = st.radio("決定", _decs, horizontal=True, key=f"ad{q['id']}")
                    from casemgr.quotes import exception_reasons as _exr
                    _exc = _exr(q)
                    if _exc:      # 例外核准摘要（M5-07、G5-02）
                        st.warning("例外報價，核准需寫意見：" + "；".join(_exc)
                                   + (f"｜送審理由：{safe_text(q['submit_note'])}" if q["submit_note"] else "｜送審理由：未填"),
                                   icon=":material/report:")
                    note = st.text_input("意見（例外報價的核准、退回、拒絕、升級必填）" if _exc else "理由（退回、拒絕、升級必填）",
                                         key=f"an{q['id']}", **keep(f"an{q['id']}"))
                    conds, flag = [], []
                    if dec == "附條件核准":
                        conds = st.text_area("條件（一行一項；全部完成前不可寄送）", key=f"ac{q['id']}").splitlines()
                    if dec == "退回":
                        _its = json.loads(q["items"] or "[]")
                        flag = st.multiselect("標出要修改的品項（業務在報價頁會看到）", [i["code"] for i in _its],
                                              format_func=lambda c: next((safe_text(i["label"]) for i in _its
                                                                          if i["code"] == c), c), key=f"af{q['id']}")
                    st.caption(f"送出前會再次核對：登入者 {ACTOR}（{me['role']}）、報價 v{q['version']}。")
                    if st.button(f"送出：{dec}", key=f"ago{q['id']}", type="primary"):
                        _who = A.current_user(conn, st.session_state.get("user"))
                        if (not _who or _who["name"] != ACTOR or not R.check(conn, st.session_state.get("_tab_token"), _who["id"])):
                            st.error("登入身分已改變或失效，已停止送出，請重新登入後再確認。")
                        else:
                            try:
                                approve_quote(conn, TID, q["id"], ACTOR, dec, note, items=flag, conditions=conds,
                                              expected_version=q["version"])
                                st.rerun()
                            except C.CaseError as e:
                                st.error(str(e))
            try:
                data = customer_quote_data(conn, CFG, TID, q["id"])
                d1, d2, d3 = st.columns(3)
                d1.download_button("下載客戶報價單 PDF", build_quote_pdf(data), f"{data['quote_no']}.pdf",
                                   "application/pdf", key=f"dlp{q['id']}")
                d2.download_button("下載 Excel", build_quote_xlsx(data), f"{data['quote_no']}.xlsx",
                                   "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key=f"dlx{q['id']}")
                d3.download_button("下載 DOCX", build_quote_docx(data), f"{data['quote_no']}.docx",
                                   key=f"dl{q['id']}")
            except Exception as e:  # noqa: BLE001
                st.warning(f"無法產生報價單：{e}")
            if q["status"] != "作廢" and st.button("試寄報價到測試信箱", key=f"tq{q['id']}"):
                show_trial(trial_quote, conn, CFG, MAIL, TID, q["id"], ACTOR)
            from casemgr.quotes import complete_condition, conditions as _conds
            for _c in _conds(conn, q["id"]):
                if _c["done_at"]:
                    st.caption(f"✓ 條件：{safe_text(_c['text'])}（{_c['done_by']} 完成：{safe_text(_c['done_note'] or '')}）")
                else:
                    st.warning(f"核准條件未完成：{_c['text']}（{_c['set_by']} 設定）")
                    if ACTOR in (q["created_by"], conn.execute("SELECT owner FROM cases WHERE id=?", (q["case_id"],)).fetchone()[0]):
                        _n = st.text_input("如何完成", key=f"cd{_c['id']}")
                        if st.button("回報條件已完成", key=f"cdb{_c['id']}"):
                            try:
                                complete_condition(conn, TID, _c["id"], ACTOR, _n)
                                st.rerun()
                            except C.CaseError as e:
                                st.error(str(e))
            if q["status"] == "已核准":
                from casemgr.quotes import send_checklist as _sc
                _chk = _sc(conn, CFG, TID, q["id"], today, MAIL.mode, MAIL.test_to)   # 寄送前逐項核對（S4-11、S4-12）
                st.markdown("**寄送前檢查**")
                st.dataframe(pd.DataFrame(_chk["項目"]), hide_index=True, width="stretch")
                (st.warning if _chk["真實寄出"] else st.info)("寄送方式：" + _chk["寄送方式"])
                _btn = {"dryrun": "產生寄送預覽（不會寄出）", "test": "寄到測試信箱", "live": "寄給客戶"}.get(MAIL.mode, "寄出報價")
                if not _chk["可寄送"]:
                    st.error("寄送前檢查未通過，請先處理標示 ✗ 的項目")
                elif st.button(_btn, key=f"s{q['id']}", type="primary" if _chk["真實寄出"] else "secondary"):
                    try:
                        r = send_quote(conn, CFG, MAIL, TID, q["id"], today, ACTOR)
                        if r["status"] == PREVIEW:
                            st.warning("寄信模式是 dryrun：只存成 .eml 預覽，報價尚未寄出，狀態維持已核准。")
                        elif r["status"] == DEFERRED:
                            st.warning(f"延後寄送：{r['error']}。報價維持已核准，之後再按一次即可。")
                        else:
                            (st.success if r["status"] in ("已寄出", "已寄過") else st.error)(f"寄送結果：{r['status']} {r.get('error') or ''}")
                    except C.CaseError as e:
                        st.error(str(e))
    st.subheader("寄送紀錄")
    ob = conn.execute("SELECT o.id, o.at, c.case_no, o.send_type, o.doc_version, o.to_addr, o.delivered_to, o.status, o.error"
                      " FROM outbox o LEFT JOIN cases c ON c.id=o.case_id WHERE o.tenant_id=? ORDER BY o.id DESC", (TID,)).fetchall()
    if ob:
        st.dataframe(pd.DataFrame([dict(r) for r in ob]), hide_index=True, use_container_width=True)
    for o in [r for r in ob if r["status"] in ("結果不明", "寄送中")]:
        with st.expander(f"人工核對寄送 #{o['id']}（{o['send_type']} {o['doc_version']}）"):
            note = st.text_input("核對說明", key=f"un{o['id']}")
            b1, b2 = st.columns(2)
            if b1.button("確認對方已收到", key=f"uy{o['id']}"):
                resolve_uncertain(conn, CFG, TID, o["id"], True, today, ACTOR, note); st.rerun()
            if b2.button("確認未送達（可重寄）", key=f"un2{o['id']}"):
                resolve_uncertain(conn, CFG, TID, o["id"], False, today, ACTOR, note); st.rerun()

# ---------- 批次匯入與歸案 ----------
elif page == "批次匯入與歸案":
    with st.container(border=True):
        st.markdown("**可匯入**　來信（.eml）、業務筆記或錄音逐字稿（.txt），或把多個檔案壓成一個 .zip 上傳。")
        st.markdown("**匯入後**　能確定是哪個案件的會自動歸入；不確定的列在下方「待歸案」，由你確認歸到哪一案或建立新案。"
                    "電子報、自動回覆與重複的信不會建案。")
    with st.expander("詳細規則"):
        st.markdown("- 寄件人信箱對上窗口信箱，或內文公司名稱明確唯一，才會自動歸入既有案件；其餘附建議放在待歸案，不會自動歸入。\n"
                    "- 電子報與自動回覆會隔離不建案；重複轉寄只計一次。\n"
                    "- 文字檔的來源類型與日期從檔名與內容判斷：`筆記_業務_MMDD.txt`、`錄音_MMDD_HHMM.txt`，或內文的「錄音日期：」。\n"
                    "- .zip 內若依公司分資料夾，只會匯入資料夾名稱與目前公司相同的檔案。")
    from casemgr import mail_fetch as MF
    from casemgr import app_settings as _AS
    _boxes = secret("mailboxes") or {}
    box, _why = _AS.mailbox_for(conn, TID, _boxes.get(tenant["code"]) if hasattr(_boxes, "get") else None)
    if not IS_SALES:   # 公司信箱收進來的信由主管歸案
        with st.container(border=True):
            if box is None:
                st.caption(f"公司信箱自動收信：未啟用（{_why}）。")
            else:
                st.markdown(f"**公司信箱自動收信**　{MF.mask_address(box.user)}／{box.folder}")
                last = conn.execute("SELECT at, detail FROM events WHERE tenant_id=? AND kind=? ORDER BY id DESC LIMIT 1",
                                    (TID, MF.EVENT_KIND)).fetchone()
                st.caption("只讀取、不會標成已讀；收進來的信和上傳 .eml 走同一套隔離、去重與歸案規則。"
                           + (f"上次收信 {last['at']} UTC，收到 {json.loads(last['detail']).get('count', 0)} 封。" if last else "尚未收過信。"))
                if st.button("立即收信", icon=":material/mail:"):
                    with st.spinner("收信中…"):
                        r = MF.fetch_new(conn, CFG, TID, box, ACTOR, today)
                    if r["錯誤"]:
                        st.error(r["錯誤"])
                    if r["收到"] or not r["錯誤"]:
                        st.success(f"收到 {r['收到']} 封新信。")
                    if r["結果"]:
                        st.dataframe(pd.DataFrame(r["結果"]).drop(columns=["來源ID"]), hide_index=True)
    c1, c2 = st.columns(2)
    kind_opt = c1.selectbox("文字檔來源類型", ["自動判斷", "業務筆記", "錄音逐字稿"])
    date_opt = c2.date_input("檔名沒有日期時使用的發言日期", value=None)
    from casemgr import quota as _Q
    st.caption(f"本公司本月已匯入 {_Q.used(conn, TID)}／{_Q.limit(conn, TID)} 份素材（額度由系統管理者設定）。")
    files = st.file_uploader("選擇檔案（可多選）", type=["eml", "txt", "zip"], accept_multiple_files=True)
    if files and st.button(f"匯入 {len(files)} 個檔案"):
        results = []
        for f in files:
            if f.name.lower().endswith(".zip"):
                results += ingest_zip(conn, CFG, TID, f.getvalue(), ACTOR, base_date=today)
            else:
                results.append(ingest_file(conn, CFG, TID, f.name, f.getvalue(), ACTOR,
                                           None if kind_opt == "自動判斷" else kind_opt, date_opt, base_date=today))
        st.dataframe(pd.DataFrame(results), hide_index=True, use_container_width=True)
    pending = unassigned_sources(conn, TID, ACTOR if IS_SALES else None)
    st.subheader(f"待歸案來源（{len(pending)}）")
    if IS_SALES:
        st.caption("只列出你自己匯入、系統沒有自動歸案的來源；只能歸入你負責的案件，或建立由你負責的新案件。"
                   "公司信箱收進來的信由主管歸案。")
    cases_ = [dict(r) for r in conn.execute(
        "SELECT id, case_no, company_name FROM cases WHERE tenant_id=?" + (" AND owner=?" if IS_SALES else "")
        + " ORDER BY id DESC", (TID, ACTOR) if IS_SALES else (TID,))]
    if len(pending) > _PENDING_MAX:
        st.info(f"待歸案較多，只顯示前 {_PENDING_MAX} 筆；其餘請先處理上面這些。")
    # 建議是即時用規則算的（不寫入資料庫）；結果暫存在本次登入的 session，key 含公司、來源內容指紋與案件狀態指紋，
    # 案件或別名有變就失效重算，不會每次重繪都重算，也不會跨使用者或跨公司共用
    aa_cache = st.session_state.setdefault("_aa_cache", {})
    if len(aa_cache) > 300:
        aa_cache.clear()
    sig = cases_signature(conn, TID)
    redo_ids = unassigned_source_ids(conn, TID)
    for srow in pending[:_PENDING_MAX]:
        ck = (TID, srow["id"], srow["fingerprint"], srow["sender"], len(srow["body"] or ""), sig)
        if ck not in aa_cache:
            aa_cache[ck] = suggest_for_source(conn, TID, srow, CFG)
        sug = aa_cache[ck]
        redo = srow["id"] in redo_ids      # 曾被解除歸案：再歸案前多確認一次
        mark = f"【{sug.label}】" if sug.confidence != "low" else ""
        with st.expander(f"{mark}{srow['received_on']}　{srow['kind']}　{safe_text(srow['ref'] or '')}" + ("　⚠️可疑" if srow["suspicious"] else "")):
            if srow["suspicious"]:
                st.error(f"可疑：{srow['suspicious_reason']}（信中指令不會執行）")
            st.text(srow["body"][:2000])
            opts, mode_idx = cases_, 0
            if sug.confidence != "low":
                st.markdown(f"**建議信心：{sug.label}**")
                for why in sug.reasons:
                    st.text("・" + why)   # 原因含來源內容抽出的名稱，用純文字顯示，不會被當成連結或圖片
                cand_ids = [c["case_id"] for c in sug.candidates]
                if sug.action == "assign_existing":
                    # 建議的案件排最前面並預選；多筆候選時只把候選排前面，由業務自己選
                    opts = [c for c in cases_ if c["id"] in cand_ids] + [c for c in cases_ if c["id"] not in cand_ids]
                    if sug.case_id is not None:
                        opts = sorted(opts, key=lambda c: c["id"] != sug.case_id)
                elif sug.action == "create_new":
                    mode_idx = 1
                    if sug.candidates:
                        st.text("名稱相近的既有案件：" + "、".join(safe_text(f"{c['case_no']} {c['company']}") for c in sug.candidates))
                redo_ok = True
                if redo:
                    st.warning("此來源曾被解除歸案（先前可能歸錯），請確認後再歸案。")
                    redo_ok = st.checkbox("我已確認這次歸案是對的", key=f"rk{srow['id']}")
                btn_type = "secondary" if redo else "primary"     # 曾被解除歸案的不用主色、不能一鍵按回
                if sug.action == "assign_existing" and sug.case_id is not None:
                    if st.button(f"採用建議：歸入 {safe_text(sug.case_no)} {safe_text(sug.company)}", key=f"ad{srow['id']}",
                                 type=btn_type, disabled=not redo_ok):
                        try:
                            assign_source(conn, TID, srow["id"], ACTOR, case_id=sug.case_id, as_sales=IS_SALES); st.rerun()
                        except C.CaseError as e:
                            st.error(str(e))
                elif sug.action == "create_new":
                    if st.button(f"採用建議：建立新案件「{safe_text(sug.company)}」", key=f"ad{srow['id']}", type=btn_type,
                                 disabled=not redo_ok):
                        try:
                            assign_source(conn, TID, srow["id"], ACTOR, company=sug.company,
                                          contact_email=sug.contact_email, as_sales=IS_SALES); st.rerun()
                        except C.CaseError as e:
                            st.error(str(e))
            mode = st.radio("歸案方式", ["歸入既有案件", "建立新案件"], index=mode_idx, key=f"m{srow['id']}", horizontal=True)
            try:
                if mode == "歸入既有案件" and cases_:
                    target = st.selectbox("案件", opts, key=f"c{srow['id']}",
                                          format_func=lambda r: safe_text(f"{r['case_no']} {r['company_name']}"))
                    if st.button("歸案", key=f"b{srow['id']}"):
                        assign_source(conn, TID, srow["id"], ACTOR, case_id=target["id"], as_sales=IS_SALES); st.rerun()
                else:
                    comp = st.text_input("客戶公司", value=sug.company if sug.action == "create_new" else "", key=f"co{srow['id']}")
                    em = st.text_input("登記信箱（沒有可留空）", value=sug.contact_email if sug.action == "create_new" else "",
                                       key=f"em{srow['id']}")
                    if st.button("建立並歸案", key=f"nb{srow['id']}"):
                        assign_source(conn, TID, srow["id"], ACTOR, company=comp, contact_email=em, as_sales=IS_SALES); st.rerun()
            except C.CaseError as e:
                st.error(str(e))
    st.caption("歸案後，到「需求確認與補件」或「登錄單筆來源」把信中的需求填成欄位候選值。")
    if IS_SALES:
        st.stop()
    st.subheader("匯入擷取候選值檔（JSON）")
    st.caption("欄位由業務從素材擷取（每個值附原句），系統負責歸案、依來源優先排序、標出衝突與約數、列缺漏與補件信。"
               "匯入後仍要在「需求確認與補件」逐欄確認才能試算。格式見 replay/新案候選_1014.json。")
    cand_file = st.file_uploader("候選值檔", type=["json"], key="cand_up")
    if cand_file is not None and st.button("匯入候選值"):
        try:
            plan = json.loads(cand_file.getvalue().decode("utf-8-sig")).get("tenants", {})
            specs = plan.get(tenant["code"], [])
            if not specs:
                st.warning(f"檔案裡沒有 {tenant['code']}（{tenant['name']}）的資料；其他公司的資料不會匯入。")
            else:
                res = import_candidates(conn, CFG, TID, specs, ACTOR)
                st.dataframe(pd.DataFrame(res).drop(columns=["case_id"]), hide_index=True, use_container_width=True)
        except (ValueError, KeyError, C.CaseError) as e:
            st.error(f"匯入失敗：{e}")

# ---------- 歷史匯入 ----------
elif page == "歷史匯入":
    st.caption("歷史紀錄保留原狀：已寄但未送核會標為歷史異常並列入修正待辦；只有寄送日時，報價日標示「以寄送日代入」；"
               "同案件同報價單號只計一次，重複匯入不會重複計算。")
    mapping = load_mapping()
    up = st.file_uploader("上傳案件追蹤表（.xlsx）", type=["xlsx"])
    if up is not None:
        try:
            sheet, header, rows = read_sheet(up.getvalue(), mapping.get("sheet"))
            st.write(f"工作表「{sheet}」，{len(rows)} 列。請確認每個系統欄位對照到追蹤表的欄名（沒有就留空）：")
            cols = {}
            grid = st.columns(3)
            for i, (k, label) in enumerate(HIST_FIELDS.items()):
                cur = mapping["columns"].get(k)
                opts = [""] + header
                cols[k] = grid[i % 3].selectbox(label + ("（必填）" if k == "company" else ""), opts,
                                                index=opts.index(cur) if cur in opts else 0, key=f"hm_{k}") or None
            new_map = {"sheet": sheet, "columns": cols}
            c1, c2 = st.columns(2)
            if c1.button("儲存欄位對照"):
                save_mapping(new_map); st.success("已儲存到 config/history_mapping.json")
            if c2.button("匯入"):
                stats = import_history(conn, TID, up.getvalue(), new_map, up.name, ACTOR,
                                       (CFG.common.gm_margin_below, CFG.common.gm_total_incl_tax_at_least))
                from casemgr import history_archive as HA
                from casemgr.runtime import attachment_store
                try:
                    HA.archive(conn, attachment_store(), TID, up.name, up.getvalue(), stats, ACTOR)
                except Exception as e:  # noqa: BLE001  封存失敗不影響已匯入的資料
                    st.warning(f"原始檔封存失敗：{type(e).__name__}，資料已匯入。")
                st.success(f"讀取 {stats['rows']} 列：新建案件 {stats['cases_created']}、歷史報價 {stats['quotes']}"
                           f"（重複 {stats['duplicates']}）、歷史異常 {stats['anomalies']}、追問 {stats['followups']}")
                for err in stats["errors"]:
                    st.warning(err)
        except C.CaseError as e:
            st.error(str(e))
    from casemgr import history_archive as HA
    _arch = HA.listing(conn, TID)
    if _arch:
        with st.expander(f"已封存的原始追蹤表（{len(_arch)}）", icon=":material/inventory_2:"):
            st.caption("每次匯入的原始檔另外封存，和可編輯的案件資料分開；同一份檔案只存一次。")
            from casemgr.runtime import attachment_store
            for a in _arch:
                c1, c2 = st.columns([4, 1], vertical_alignment="center")
                c1.markdown(safe_text(f"**{a['filename']}**　{a['imported_at'][:16]} UTC・{a['imported_by']}・"
                                      f"{a['size'] // 1024 + 1} KB・{a['summary']}"))
                _k = f"ha_data_{a['id']}"
                if _k in st.session_state:
                    if st.session_state[_k]:
                        c2.download_button("下載", st.session_state[_k], a["filename"], key=f"ha_{a['id']}")
                    else:
                        c2.caption("檔案不在儲存區")
                elif c2.button("取得檔案", key=f"ha_get_{a['id']}"):
                    st.session_state[_k] = HA.read(conn, attachment_store(), TID, a["id"])
                    st.rerun()
    hist = conn.execute("SELECT h.*, c.case_no, c.company_name FROM history_quotes h JOIN cases c ON c.id=h.case_id"
                        " WHERE h.tenant_id=? ORDER BY h.sent_on DESC", (TID,)).fetchall()
    if hist:
        st.subheader("已匯入的歷史報價")
        st.dataframe(pd.DataFrame([{"案號": h["case_no"], "客戶": h["company_name"], "報價單號": h["quote_no"],
                                    "報價日": h["quote_date"], "口徑": h["quote_date_basis"], "寄送日": h["sent_on"],
                                    "核准": h["approval"] or "", "未稅": h["price_ex_tax"], "異常": h["anomaly"] or "",
                                    "已處理": h["fixed_on"] or ""} for h in hist]), hide_index=True, use_container_width=True)
        for h in [x for x in hist if x["anomaly"] and not x["fixed_on"]]:
            with st.expander(safe_text(f"處理歷史異常：{h['quote_no']} {h['company_name']}")):
                note = st.text_input("處理說明（原紀錄保留不改）", key=f"hf{h['id']}")
                if st.button("標記已處理", key=f"hb{h['id']}"):
                    try:
                        mark_anomaly_fixed(conn, TID, h["id"], ACTOR, note); st.rerun()
                    except C.CaseError as e:
                        st.error(str(e))

# ---------- 設定管理 ----------
elif page == "設定管理":
    st.caption("系統直接讀題目格式的「產業設定_<產業>.xlsx」（需求欄位、試算參數、衍生計算、計價項目、範圍項目、提醒設定）。"
               "上傳新的或修改後的設定檔時，會檢查代碼、型別、率值、公式白名單與前後順序，並重跑試算說明的已知算例，"
               "全部通過才生效；舊版自動備份到 config/industries/history/。換產業只換設定檔，不改程式。")
    with st.expander("系統管理者（千早數位）：備份與上傳設定檔", expanded=bool(st.session_state.get("admin"))):
        if login_page.admin_gate(conn, ADMIN_HASH):
            st.success("已驗證管理者身分。")
    ADMIN = bool(st.session_state.get("admin"))
    db_path = os.environ.get("CASEMGR_DB", "data/casemgr.db")
    if ADMIN and os.path.exists(db_path):
        st.download_button("下載完整備份（三家資料庫＋設定檔）", make_backup(db_path),
                           f"backup-{date.today():%Y%m%d}.zip", "application/zip")
        st.caption("備份含三家所有資料，只限管理者下載。還原請關閉系統後執行：python scripts/backup.py restore <備份檔.zip>")
    st.subheader("待提供事項")
    st.caption("以下是題目素材裡查不到的資料。系統不會自行填值。")
    st.dataframe(pd.DataFrame(PENDING), hide_index=True, use_container_width=True)
    ind = CFG.industries[tenant["industry"]]
    src = Path(os.environ.get("CASEMGR_CONFIG") or "config") / "industries" / ind.source_file
    if ind.source_file and src.exists():
        st.download_button(f"下載目前的「{ind.source_file}」", src.read_bytes(), ind.source_file)
    st.subheader(f"{ind.name} 需求欄位（{ind.source_file or '設定檔'}）")
    st.table(pd.DataFrame([{"代碼": f.code, "名稱": f.label, "型別": f.type, "單位": f.unit,
                            "必填": "是" if f.required else "否", "線索三要素": f.lead_role,
                            "選項": "、".join(f.options), "說明": f.note} for f in ind.fields]))
    st.write(f"追問 {ind.followup_workdays} 個工作天；報價有效 {ind.quote_valid_days} 天，到期前 {ind.quote_remind_days} 天提醒。")
    if ind.scope_items:
        st.subheader("範圍項目")
        st.table(pd.DataFrame([{"項目": x["label"], "條件": x["condition"], "條件成立時": x["if_true"],
                                "條件不成立時": x["if_false"]} for x in ind.scope_items]))
    st.subheader("計價公式")
    formulas = ([{"類別": "衍生值", "代碼": c, "名稱": l, "公式": f} for c, l, f in ind.derived] +
                [{"類別": "計價項目", "代碼": c, "名稱": l, "公式": f} for c, l, f in ind.pricing_items])
    if formulas:
        st.table(pd.DataFrame(formulas))
        st.write("參數：" + "、".join(f"{k}={v}" for k, v in ind.params.items()))
    else:
        st.info("尚未設定計價公式（待企業提供）。報價試算需手動輸入計價項目金額。")
    up = st.file_uploader("上傳產業設定檔（產業設定_<產業>.xlsx，限管理者）", type=["xlsx"], disabled=not ADMIN)
    if up is not None and ADMIN:
        try:
            if st.button(f"檢查並套用「{up.name}」"):
                cfg_dir = Path(os.environ["CASEMGR_CONFIG"]) if os.environ.get("CASEMGR_CONFIG") else CONFIG_DIR
                new, path = validate_and_save(up.getvalue(), up.name, cfg_dir)
                C.log_event(conn, TID, None, "更新產業設定", ACTOR, industry=new.code, file=up.name)
                conn.commit()
                st.success(f"設定檢查與算例回歸通過，已儲存到 {path}。重新整理頁面後生效。")
        except ValueError as e:
            st.error(f"設定未通過，沒有套用：{e}")

    st.subheader("試用客戶設定（客戶、產業設定檔、人員名單）")
    tpath = (Path(os.environ["CASEMGR_CONFIG"]) if os.environ.get("CASEMGR_CONFIG") else CONFIG_DIR) / "試用客戶設定.xlsx"
    if ADMIN and tpath.exists():  # 含三家人員名單，只限管理者
        st.download_button("下載目前的「試用客戶設定.xlsx」", tpath.read_bytes(), "試用客戶設定.xlsx")
    st.caption("換第四產業：先上傳新的產業設定檔，再上傳在「客戶」分頁指定該產業的試用客戶設定。人員名單上移除的人會改為離職，不能再登入或核准。")
    tup = st.file_uploader("上傳試用客戶設定.xlsx（限管理者）", type=["xlsx"], disabled=not ADMIN, key="tenants_up")
    if tup is not None and ADMIN and st.button("檢查並套用試用客戶設定"):
        try:
            cfg_dir = Path(os.environ["CASEMGR_CONFIG"]) if os.environ.get("CASEMGR_CONFIG") else CONFIG_DIR
            new_t, path = validate_and_save_tenants(tup.getvalue(), set(CFG.industries), cfg_dir)
            C.seed_tenants(conn, load_config(cfg_dir))
            C.log_event(conn, TID, None, "更新試用客戶設定", ACTOR, tenants=[t["code"] for t in new_t]); conn.commit()
            st.success(f"已套用 {len(new_t)} 家試用客戶，人員名單已同步。")
        except ValueError as e:
            st.error(f"設定未通過，沒有套用：{e}")

# ---------- 待辦與期限 ----------
elif page == "待辦與期限":
    from casemgr import todos as TD
    owner_f = ACTOR if IS_SALES else None
    _split = "全部"
    if not IS_SALES:       # 主管分列：我的管理工作／團隊執行事項（M3-08）
        _split = st.segmented_control("範圍", ["全部", "我的管理工作", "團隊執行事項"], default="全部", key="todo_split") or "全部"
    todo = dashboard_pages.D._todos(conn, CFG, TID, today, owner_f)
    if _split == "我的管理工作":
        todo = [t for t in todo if t["責任人"] == ACTOR]
    elif _split == "團隊執行事項":
        todo = [t for t in todo if t["責任人"] != ACTOR]
    sm = TD.summary(todo)
    flt = st.session_state.get("todo_filter") or "全部"
    st.caption(f"工作基準日 · {today:%Y/%m/%d}" + ("｜只顯示你負責的案件" if IS_SALES else ""))
    TU.summary_bar(sm, "tp", flt)
    c1, c2 = st.columns([2, 3])
    flt = c1.segmented_control("分類", ["全部", *TD.BUCKETS, TD.WAITING], key="todo_filter",
                               format_func=lambda b: TU.BUCKET_LABEL.get(b, b)) or "全部"
    events = sorted({t["事件"] for t in todo})
    ev = c2.multiselect("事件類型", events, placeholder="全部事件")
    rows = [t for t in todo if (flt == "全部" or t["分類"] == flt) and (not ev or t["事件"] in ev)]
    st.caption(f"顯示 {len(rows)} 筆，共 {len(todo)} 筆（等待回覆 {sm[TD.WAITING]} 筆另計）")
    TU.scroll_target()
    view = st.segmented_control("檢視", ["依案件", "表格"], default="依案件", key="todo_view") or "依案件"
    if flt == "無期限" and not IS_SALES and rows:
        with st.expander("批次設定處理期限（主管）", icon=":material/event_available:"):
            _open = [t for t in rows if not TD.intentionally_open(t)]
            st.caption("勾選要設期限的事項；確定不需要期限的，可記錄原因，之後批次設定會自動排除。")
            _sel = st.multiselect("事項", _open, format_func=lambda t: f"{t['案號']} {t['客戶']}｜{t['事件']}",
                                  key="due_sel")
            _d1, _d2 = st.columns(2)
            _due = _d1.date_input("處理期限", value=today + timedelta(days=3), min_value=today, key="due_day")
            if _d1.button("設定期限", type="primary", disabled=not _sel):
                try:
                    TD.set_due(conn, TID, [(t["case_id"], t["事件"]) for t in _sel], ACTOR, me["role"], _due)
                    st.rerun()
                except C.CaseError as e:
                    st.error(str(e))
            _why = _d2.text_input("刻意不設期限的原因", key="due_why")
            if _d2.button("記錄不設期限", disabled=not _sel):
                try:
                    TD.set_due(conn, TID, [(t["case_id"], t["事件"]) for t in _sel], ACTOR, me["role"], None, _why)
                    st.rerun()
                except C.CaseError as e:
                    st.error(str(e))
    if flt == TD.WAITING:
        if rows:
            TU.todo_table(rows)
            for t in rows:
                st.button(f"記錄回覆：{t['客戶']}（{t['案號']}）", key=f"wt_{t['case_id']}_{t['事件']}",
                          on_click=TU.open_todo, args=(t, "待辦與期限", flt), type="tertiary")
        else:
            st.success("沒有等待回覆的事項。")
    elif view == "表格":
        TU.todo_table(rows) if rows else st.success("沒有符合的待辦。")
    else:
        TU.priority_list(conn, TID, ACTOR, TD.by_case(rows), today, "main", "待辦與期限", flt,
                         can_act=True)

# ---------- 主管週報 ----------
elif page == "主管週報":
    def _legacy(start, end):
        r = weekly_report(conn, CFG, TID, start, end)
        html = render_report_html(r)
        b1, b2 = st.columns(2)
        if b1.button("試寄週報到測試信箱"):
            from casemgr.mailer import Attachment as _Att
            show_trial(trial_text, conn, MAIL, TID, None, "週報", f"{r['tenant']} 主管週報 {r['start']}～{r['end']}",
                       f"主管週報（{r['start']}～{r['end']}），詳見附件。", ACTOR, ["（業務主管）"],
                       _Att(f"weekly-{r['start']}_{r['end']}.html", html.encode("utf-8"), "text/html"))
        if b2.button("寄給業務主管"):
            try:
                res = send_weekly_report(conn, CFG, MAIL, TID, start, end, ACTOR)
                st.info(f"寄送結果：{res['status']} {res.get('note') or res.get('error') or ''}")
            except C.CaseError as e:
                st.error(str(e))
    MP.weekly_page(conn, CFG, TID, me, today, GEMINI_KEY, GEMINI_MODEL, _legacy)

# ---------- 異動紀錄 ----------
else:
    ev = conn.execute("SELECT e.at, c.case_no, e.kind, e.actor, e.detail FROM events e LEFT JOIN cases c ON c.id=e.case_id"
                      " WHERE e.tenant_id=? ORDER BY e.id DESC LIMIT 500", (TID,)).fetchall()
    st.dataframe(pd.DataFrame([dict(r) for r in ev]), hide_index=True, use_container_width=True)
