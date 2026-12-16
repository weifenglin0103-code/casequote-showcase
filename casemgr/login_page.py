"""登入、註冊與帳號開通畫面（Streamlit）。帳號規則在 casemgr/auth.py。"""
from __future__ import annotations

import json
import re

from typing import Optional

import streamlit as st

from . import auth as A
from . import invites as I
from . import remember as R
from .autoassign import safe_text
from .cases import CaseError
from .runtime import registration_open, save_staff

_VIEW = "auth_view"
_FLASH = "auth_flash"
_ADMIN_SESSION = "admin_portal_authenticated"

_ENTRY_STYLE = """
<style>
/* 登入卡片：左側深色品牌區＋右側表單（與 Apps Script 版一致），窄螢幕改為上下排列 */
.st-key-auth_entry { max-width: 56rem; margin: clamp(1rem, 6vh, 4rem) auto 0; }
.st-key-auth_card [data-testid="stHorizontalBlock"] {
    gap: 0; border-radius: 1rem; overflow: hidden; background: var(--workspace-surface, #fff);
    border: 1px solid var(--workspace-line, #dce5ec); box-shadow: 0 12px 32px rgba(23, 43, 61, .10);
}
.st-key-auth_card [data-testid="stColumn"] { align-self: stretch; }
.st-key-auth_card [data-testid="stColumn"]:first-child { background: #172036; display: flex; flex-direction: column; justify-content: center; }
.st-key-auth_entry .st-key-auth_hero {
    min-height: 20rem; justify-content: center;
    padding: clamp(1.5rem, 4vw, 2.75rem);
}
.st-key-auth_hero h1 { color: #f8fafc; font-size: clamp(1.8rem, 4vw, 2.5rem); padding: 0; }
.st-key-auth_hero p, .st-key-auth_hero strong { color: #c9d3e3; }
.st-key-auth_entry .st-key-auth_panel { padding: clamp(1.25rem, 3.5vw, 2.25rem); }
.st-key-auth_panel h2 { font-size: 1.5rem; padding-top: 0; }
@media (max-width: 700px) {
    .st-key-auth_card [data-testid="stHorizontalBlock"] { flex-wrap: wrap; }
    .st-key-auth_card [data-testid="stColumn"] { flex-basis: 100% !important; min-width: 0; }
    .st-key-auth_entry .st-key-auth_hero { min-height: 0; }
}
</style>
"""


def _go(view: str) -> None:
    """切換員工入口畫面並清除設定管理的驗證。"""
    st.session_state[_VIEW] = view
    st.session_state.pop("admin", None)


def render(conn, tenants: list[dict]) -> None:
    """企業員工登入與申請：一張卡片，左側品牌、右側表單。"""
    view = st.session_state.get(_VIEW, "login")
    if st.session_state.pop("_clear_cookie", False):      # 剛登出：清掉這台裝置的保持登入與這個分頁的憑證
        set_cookie("", 0)
        set_tab_token("")
    st.markdown(_ENTRY_STYLE, unsafe_allow_html=True)
    with st.container(key="auth_entry"):
        flash = st.session_state.pop(_FLASH, None)
        if flash:
            st.success(flash)
        with st.container(key="auth_card"):
            hero, panel = st.columns([5, 6])
        with hero:
            with st.container(key="auth_hero"):
                st.title("業務案件系統")
                st.markdown("千早數位集團・案件管理")
                st.markdown("管理客戶需求、報價與簽核進度。")
        with panel:
            with st.container(key="auth_panel"):
                if view == "register":
                    _register(conn, tenants, registration_open())
                elif view == "invite":
                    _invite(conn, tenants)
                else:
                    _login(conn, tenants, registration_open())


def _home(register_open: bool) -> None:
    """舊版入口頁（保留給外部連結），直接導向登入。"""
    _go("login")


_reader = None


def read_tokens() -> Optional[dict]:
    """讀這個分頁的憑證（sessionStorage）與保持登入的 cookie。回傳 None＝瀏覽器端還沒回報。"""
    import os

    import streamlit.components.v1 as components
    global _reader
    if _reader is None:
        _reader = components.declare_component(
            "cq_cookie_reader", path=os.path.join(os.path.dirname(__file__), "cookie_reader"))
    val = _reader(key="cq_cookie_reader", default=None)
    if isinstance(val, dict):
        return {"tab": val.get("tab") or "", "cookie": val.get("cookie") or ""}
    if isinstance(val, str):            # 舊版元件
        return {"tab": "", "cookie": val}
    return None


def set_tab_token(token: str) -> None:
    """把分頁憑證寫進這個分頁的 sessionStorage（空字串＝清掉）。"""
    from .ui import run_js
    if token and not re.fullmatch(r"[A-Za-z0-9_-]{20,200}", token):
        return
    js = (f"w.sessionStorage.setItem('cq_tab','{token}');" if token else "w.sessionStorage.removeItem('cq_tab');")
    run_js("<script>(function(){try{var w=(window.frameElement&&window.parent)?window.parent:window;" + js
           + "}catch(e){}})();</script>")


def read_cookie() -> Optional[str]:
    """讀保持登入的 cookie。先看伺服器收到的（本機可用）；Community Cloud 會濾掉 cookie，
    改由瀏覽器端元件回傳。回傳 None＝元件還沒回報；空字串＝沒有。"""
    import os

    import streamlit.components.v1 as components
    global _reader
    try:
        tok = st.context.cookies.get(R.COOKIE)
    except Exception:  # noqa: BLE001
        tok = None
    if isinstance(tok, str) and tok:
        return tok
    if _reader is None:
        _reader = components.declare_component(
            "cq_cookie_reader", path=os.path.join(os.path.dirname(__file__), "cookie_reader"))
    val = _reader(key="cq_cookie_reader", default=None)
    return val if isinstance(val, str) else None


def set_cookie(token: str, max_age: int) -> None:
    """在瀏覽器寫入（或清掉）保持登入的 cookie。token 只含英數與 -_，可安全放進 JS 字串。"""
    from .ui import run_js
    if token and not re.fullmatch(r"[A-Za-z0-9_-]{20,200}", token):
        return
    run_js("<script>(function(){var w=(window.frameElement&&window.parent)?window.parent:window;"
           f"w.document.cookie='{R.COOKIE}={token}; path=/; max-age={int(max_age)}; samesite=strict; secure';"
           "})();</script>")


def _remember(conn, user: dict, keep: bool) -> None:
    """登入成功：這個分頁一定發一組分頁憑證；勾保持登入才另外寫 cookie。"""
    st.session_state["_set_tab"] = R.issue(conn, user["id"])
    st.session_state.pop("_offer", None)
    if keep:
        st.session_state["_set_cookie"] = R.issue(conn, user["id"])


def _continue_as(conn) -> None:
    """這台裝置保持登入的帳號：新分頁要按一下確認才會使用，不會自動套用。"""
    offer = st.session_state.get("_offer")
    if not offer:
        return
    u = offer["user"]
    with st.container(border=True):
        st.markdown(f"這台裝置保持登入的帳號：**{u['name']}**（{u['role']}）")
        st.caption("每個分頁各自登入。按下繼續後只套用在這個分頁；要用其他帳號請在下方登入。")
        if st.button(f"以 {u['name']} 身分繼續", type="primary", width="stretch", key="continue_as"):
            u2 = R.resume(conn, offer["cookie"])
            if u2:
                st.session_state["_set_tab"] = R.issue(conn, u2["id"])
                st.session_state["user"] = u2
            st.session_state.pop("_offer", None)
            st.rerun()


def _finish(conn, user: dict, keep: bool) -> None:
    _remember(conn, user, keep)
    st.session_state["user"] = user
    st.session_state.pop("admin", None)
    st.rerun()


def _login(conn, tenants: list[dict], register_open: bool) -> None:
    st.header("登入")
    from . import security_ui as SU
    if SU.second_step(conn, lambda u, k: _finish(conn, u, k)):   # 已啟用雙重驗證：密碼後再輸入驗證碼
        return
    _continue_as(conn)
    st.caption("請輸入公司信箱與密碼。首次使用或忘記密碼，請向管理者或業務主管索取邀請碼，"
               "再用下方「使用邀請碼」自行設定密碼。連續輸錯多次會暫時鎖定。")
    with st.form("login", border=False):
        username = st.text_input("公司信箱或帳號")
        password = st.text_input("密碼", type="password")
        keep = st.checkbox(f"保持登入 {R.DAYS} 天（公用電腦請勿勾選）", value=True)
        submitted = st.form_submit_button("登入", type="primary", use_container_width=True)
    if submitted:
        try:
            user = A.authenticate(conn, I.login_name(conn, username), password)
            if user["tenant_id"] not in {t["id"] for t in tenants}:
                raise CaseError("此帳號所屬的公司已不在試用名單，請洽系統管理者。")
            from . import totp as T
            if T.enabled(conn, user["id"]):
                st.session_state["_pending_2fa"] = {"user": user, "keep": keep}
                st.rerun()
            _finish(conn, user, keep)
        except CaseError as e:
            st.error(str(e))
    st.button("首次登入／重設密碼：使用邀請碼", width="stretch", on_click=_go, args=("invite",))
    if register_open:
        st.button("申請員工帳號", width="stretch", on_click=_go, args=("register",))


def _invite(conn, tenants: list[dict]) -> None:
    st.header("首次登入／重設密碼")
    st.caption("輸入公司信箱與管理者或業務主管提供的邀請碼，設定你自己的密碼（至少 8 個字元）。邀請碼用過即失效。")
    with st.form("invite", border=False):
        email = st.text_input("公司信箱")
        code = st.text_input("邀請碼", placeholder="XXXX-XXXX-XXXX")
        pw1 = st.text_input("新密碼", type="password")
        pw2 = st.text_input("再輸入一次新密碼", type="password")
        submitted = st.form_submit_button("設定密碼並登入", type="primary", use_container_width=True)
    if submitted:
        try:
            if pw1 != pw2:
                raise CaseError("兩次輸入的密碼不一致")
            user = I.redeem_invite(conn, email, code, pw1)
            if user["tenant_id"] not in {t["id"] for t in tenants}:
                raise CaseError("此帳號所屬的公司已不在試用名單，請洽系統管理者。")
            warn = save_staff(conn, user["id"])
            if warn:
                st.session_state[_FLASH] = warn
            _remember(conn, user, True)
            st.session_state["user"] = user
            st.session_state.pop("admin", None)
            st.rerun()
        except CaseError as e:
            st.error(str(e))
    st.button("返回登入", on_click=_go, args=("login",))


def _register(conn, tenants: list[dict], register_open: bool) -> None:
    st.header("申請員工帳號")
    if not register_open:   # 伺服器端 A.register 也會拒絕，這裡只是不顯示表單
        st.info(A.REGISTRATION_CLOSED + "。")
        st.button("返回登入", on_click=_go, args=("login",))
        return
    st.caption("請填寫公司登記的姓名。千早數位管理者確認並開通後，即可使用員工帳號登入。")
    if not tenants:
        st.warning("目前沒有試用公司。")
    else:
        companies = {tenant["id"]: tenant["name"] for tenant in tenants}
        tenant_id = st.selectbox("公司", list(companies), format_func=companies.__getitem__, key="reg_tenant")
        has_staff = conn.execute(
            "SELECT 1 FROM staff WHERE tenant_id=? AND active=1 LIMIT 1", (tenant_id,)).fetchone()
        if not has_staff:
            st.warning("此公司的人員名單待提供，暫時無法註冊。請系統管理者在「試用客戶設定.xlsx」的「人員」分頁填入。")
        else:
            with st.form("register", border=False):
                name = st.text_input("姓名", key=f"reg_name_{tenant_id}").strip()
                username = st.text_input("帳號", help="3 到 32 個字元：英文字母、數字、底線、點或減號；不分大小寫")
                password = st.text_input("密碼", type="password", help=f"至少 {A.MIN_PASSWORD_LEN} 個字元")
                again = st.text_input("再輸入一次密碼", type="password")
                submitted = st.form_submit_button("送出開通申請", type="primary", use_container_width=True)
            if submitted:
                try:
                    if not name:
                        raise CaseError("請輸入你的姓名")
                    if password != again:
                        raise CaseError("兩次輸入的密碼不一致")
                    st.session_state[_FLASH] = A.register(conn, tenant_id, name, username, password,
                                                          open_registration=register_open)
                    st.session_state[_VIEW] = "login"
                    st.rerun()
                except CaseError as e:
                    st.error(str(e))
    st.button("返回登入", on_click=_go, args=("login",))


def admin_gate(conn, admin_hash: Optional[str], *, session_key: str = "admin") -> bool:
    """系統管理者驗證。已驗證回傳 True，否則顯示驗證欄位。"""
    if st.session_state.get(session_key):
        return True
    if not admin_hash:
        st.info("尚未設定管理者密碼（CASEMGR_ADMIN_PASSWORD_HASH）。\n\n"
                "雲端（Streamlit Community Cloud）：用瀏覽器開啟 repo 內的 scripts/secrets_generator.html 產生雜湊，"
                "貼到 App 的 Settings → Secrets。本機：執行 python scripts/accounts.py hash，"
                "把結果寫進 .streamlit/secrets.toml。")
        return False
    with st.form(f"admin_login_{session_key}", border=False):
        account = st.text_input("管理者帳號（信箱）", placeholder="主管理者留空",
                                help="主管理者（密碼在 Secrets）留空；其他管理者填自己的信箱")
        password = st.text_input("管理者密碼", type="password")
        submitted = st.form_submit_button("驗證管理者", type="primary", use_container_width=True)
    if submitted:
        from . import admins as AD
        try:
            st.session_state["admin_who"] = AD.login(conn, account, password, admin_hash)
            st.session_state[session_key] = True
            st.rerun()
        except CaseError as e:
            st.error(str(e))
    return False


def _admin_actor() -> dict:
    """目前登入的管理者（主管理者或其他管理者）。"""
    return st.session_state.get("admin_who") or {"name": A.ADMIN_NAME, "primary": True}


def _admin_setup(conn) -> None:
    """其他管理者第一次用設定碼設定密碼。"""
    from . import admins as AD
    with st.expander("首次設定密碼：使用設定碼"):
        with st.form("admin_setup", border=False):
            email = st.text_input("信箱")
            code = st.text_input("設定碼", placeholder="XXXX-XXXX-XXXX")
            pw = st.text_input("新密碼", type="password")
            pw2 = st.text_input("再輸入一次", type="password")
            go = st.form_submit_button("設定密碼")
        if go:
            if pw != pw2:
                st.error("兩次輸入的密碼不一樣")
            else:
                try:
                    AD.setup_password(conn, email, code, pw)
                    from .runtime import save_admin
                    save_admin(conn, email)
                    st.success("已設定密碼，請用信箱與新密碼登入。")
                except CaseError as e:
                    st.error(str(e))


def render_admin(conn, admin_hash: Optional[str]) -> None:
    """管理入口使用獨立的驗證狀態。"""
    st.markdown(_ENTRY_STYLE, unsafe_allow_html=True)
    with st.container(key="auth_entry"):
        from . import admins as AD
        if st.session_state.get(_ADMIN_SESSION) and not AD.still_active(conn, _admin_actor()):
            st.session_state.pop(_ADMIN_SESSION, None)
            st.session_state.pop("admin_who", None)
        if st.session_state.get(_ADMIN_SESSION):
            with st.container(key="auth_console"):
                title, actions = st.columns([4, 1], vertical_alignment="center")
                title.title(admin_title())
                if actions.button("登出管理者", width="stretch"):
                    st.session_state.pop(_ADMIN_SESSION, None)
                    st.session_state.pop("admin_who", None)
                    st.rerun()
                _account_list(conn)
        else:
            with st.container(key="auth_panel"):
                st.caption("千早數位集團")
                st.title("管理者登入")
                admin_gate(conn, admin_hash, session_key=_ADMIN_SESSION)
                _admin_setup(conn)


def _account_list(conn) -> None:
    pending = A.list_accounts(conn, A.PENDING)
    active = A.list_accounts(conn, A.ACTIVE)
    if st.session_state.get("admin_sync_warn"):
        st.warning(st.session_state.pop("admin_sync_warn"))
    from . import admin_ops as AO
    me = _admin_actor()
    scope_code = me.get("tenant_code") if AO.scope_of(me) == "公司" else None
    if scope_code:      # 公司管理者只看自己公司（A-15）
        pending = [a for a in pending if a.get("tenant_code") == scope_code]
        active = [a for a in active if a.get("tenant_code") == scope_code]
    # 測試資料分類屬企業營運，移到前台主管的管理中心；平台不再看到案號與分類預覽（A5-02、A5-05）
    names = ["總覽", "邀請碼", f"待開通（{len(pending)}）", f"已開通（{len(active)}）", "公司管理", "服務方案",
             "系統狀態", "維運", "技術支援", "操作稽核", "管理者"]
    shown = AO.allowed_tabs(me, names)
    sel = _admin_nav(conn, shown)          # 左側導覽取代九個橫向分頁（A2 首頁提案）
    env_badge(conn)
    st.caption(f"權限：{AO.scope_of(me)}（{AO.SCOPES[AO.scope_of(me)]}）" + (f"｜公司 {scope_code}" if scope_code else ""))
    tabs = {sel: st.container()}
    dummy = st.empty()
    overview_tab = tabs.get("總覽", dummy)
    invites = tabs.get("邀請碼", dummy)
    requests = tabs.get(names[2], dummy)
    accounts = tabs.get(names[3], dummy)
    companies = tabs.get("公司管理", dummy)
    status = tabs.get("系統狀態", dummy)
    ops_tab = tabs.get("維運", dummy)
    audit_tab = tabs.get("操作稽核", dummy)
    admins_tab = tabs.get("管理者", dummy)
    if "總覽" in tabs:
        with overview_tab:
            _admin_overview(conn)
    if "維運" in tabs:
        with ops_tab:
            _ops_panel(conn)
    if "操作稽核" in tabs:
        with audit_tab:
            _audit_panel(conn)
    if "邀請碼" in tabs:
        with invites:
            from .invite_ui import invite_panel
            invite_panel(conn, {"admin": True, "name": _admin_actor()["name"]}, key="admin_inv")
            _invite_tracking(conn, scope_code)
    if names[2] not in tabs and names[3] not in tabs:
        return _rest_tabs(conn, tabs, names, companies, status, admins_tab)
    if names[2] in tabs:
        with requests:
            if pending:
                st.info("開通前請向員工本人確認申請。開通後即取得名單上的職務權限。")
            else:
                st.info("目前沒有待開通的申請。")
            for a in pending:
                with st.container(border=True):
                    st.text(f"{a['name']}（{a['role']}）｜{a['tenant_name']}")
                    st.caption(f"帳號：{a['username']}　申請時間（UTC）：{a['requested_at']}")
                    approve, reject = st.columns(2)
                    key = f"{a['staff_id']}_{a['username']}"
                    if approve.button("開通", type="primary", key=f"ok_{key}"):
                        _act(lambda: A.approve_account(conn, a["staff_id"], a["username"]), conn, a["staff_id"])
                    if reject.button("拒絕", key=f"no_{key}"):
                        _act(lambda: A.remove_account(conn, a["staff_id"]), conn, a["staff_id"])
    if names[3] in tabs:
        with accounts:
            if not active:
                st.info("目前沒有已開通的帳號。")
            f1, f2, f3 = st.columns(3)        # 員工搜尋（A-17）
            kw = f1.text_input("搜尋姓名或帳號", key="acc_kw")
            comp = f2.selectbox("公司", ["全部"] + sorted({a["tenant_name"] for a in active}), key="acc_c")
            role = f3.selectbox("職務", ["全部"] + sorted({a["role"] for a in active}), key="acc_r")
            flt = [a for a in active if (not kw or kw in a["name"] or kw in (a["username"] or ""))
                   and comp in ("全部", a["tenant_name"]) and role in ("全部", a["role"])]
            st.caption(f"符合 {len(flt)}／{len(active)} 個帳號")
            for a in flt:
                _account_card(conn, a)
    _rest_tabs(conn, tabs, names, companies, status, admins_tab)


ADMIN_GROUPS = (("平台總覽", ("總覽",)), ("組織管理", ("公司管理",)),
                ("帳號與權限", ("邀請碼", "待開通", "已開通", "管理者")), ("服務監控", ("系統狀態", "服務方案")),
                ("資料與維運", ("維運", "技術支援")), ("操作稽核", ("操作稽核",)))
ADMIN_ICONS = {"總覽": "dashboard", "公司管理": "apartment", "邀請碼": "key", "待開通": "person_add", "已開通": "group",
               "管理者": "admin_panel_settings", "系統狀態": "monitor_heart", "維運": "backup", "服務方案": "contract", "技術支援": "support_agent",
               "操作稽核": "fact_check"}


def admin_title() -> str:
    """後台名稱（A2-10）：品牌名＋平台管理中心；品牌名由 Secrets 的 BRAND_NAME 設定（未設定用千早數位）。"""
    from .runtime import secret
    return f"{secret('BRAND_NAME') or '千早數位'}・平台管理中心"


def _admin_nav(conn, shown: list[str]) -> str:
    """左側導覽：依功能分組，數字徽章沿用分頁名稱上的件數；記住目前選取的頁面。"""
    bases = {x: next((i for _, its in ADMIN_GROUPS for i in its if x.startswith(i)), x) for x in shown}
    want = st.session_state.get("admin_section")          # 存分頁基本名稱，件數變動也不會跳頁
    cur = next((x for x, b in bases.items() if b == want), shown[0])
    st.session_state["admin_section"] = bases[cur]
    with st.sidebar:
        st.markdown(f"**{admin_title()}**")
        for group, items in ADMIN_GROUPS:
            mine = [x for x in shown if any(x.startswith(i) for i in items)]
            if not mine:
                continue
            st.caption(group)
            for x in mine:
                base = next(i for i in items if x.startswith(i))
                st.button(x, key=f"anav_{base}", icon=f":material/{ADMIN_ICONS[base]}:", width="stretch",
                          type="primary" if x == cur else "tertiary",
                          on_click=lambda v=base: st.session_state.update(admin_section=v))
        from .runtime import environment
        env = environment(conn)
        st.caption(f"{env['環境']}環境｜{env['寄信影響']}")
    return cur


def _rest_tabs(conn, tabs, names, companies, status, admins_tab) -> None:
    if "公司管理" in tabs:
        with companies:
            _company_admin(conn)
    if "系統狀態" in tabs:
        with status:
            _system_status(conn)
    if "服務方案" in tabs:
        with tabs["服務方案"]:
            _plans_panel(conn)
    if "技術支援" in tabs:
        with tabs["技術支援"]:
            _support_panel(conn)
    if "管理者" in tabs:
        with admins_tab:
            _admins_panel(conn)


def _account_card(conn, a) -> None:
    """帳號編輯（A-05）：員工 ID、停權／復權、交接，停用前先看影響（A-07）。"""
    from . import admin_ops as AO
    with st.container(border=True):
        details, action = st.columns([4, 1], vertical_alignment="center")
        details.text(f"{a['name']}（{a['role']}）｜{a['tenant_name']}")
        note = "" if a["active"] else "　已離職，不能登入"
        details.caption(f"員工 ID {a['staff_id']}｜帳號：{a['username']}{note}")
        with action.popover("編輯", width="stretch"):
            st.caption("姓名、職務、信箱在「公司管理 → 修改／停用」的人員名單修改；改名會保留同一個員工 ID，帳號與舊紀錄不會失效。")
            st.button("前往此員工的公司資料（改名、職務、信箱）", key=f"goedit_{a['staff_id']}",       # A3-06
                      on_click=lambda c=a.get("tenant_code"): st.session_state.update(admin_section="公司管理",
                                                                                     admin_edit_code=c))
            tid = conn.execute("SELECT tenant_id FROM staff WHERE id=?", (a["staff_id"],)).fetchone()["tenant_id"]
            imp = AO.staff_impact(conn, tid, a["name"])
            st.caption(f"影響：進行中案件 {len(imp['進行中案件'])} 件、待核准報價 {imp['待核准報價']}、未結交辦 {imp['未結交辦']}"
                       "（平台只看筆數；交接對象由企業主管決定）")
            others = [r["name"] for r in conn.execute("SELECT name FROM staff WHERE tenant_id=? AND active=1 AND role='業務'"
                                                      " AND name!=? ORDER BY name", (tid, a["name"]))]
            if imp["進行中案件"] and others:
                to = st.selectbox("交接給", others, key=f"ho_to_{a['staff_id']}")
                why = st.text_input("交接原因", key=f"ho_why_{a['staff_id']}")
                if st.button("交接進行中案件", key=f"ho_go_{a['staff_id']}"):
                    from . import team as TM
                    try:
                        n = TM.handover(conn, tid, a["name"], to, _admin_actor()["name"], "總經理", why or "管理後台交接")
                        st.session_state[_FLASH] = f"已把 {n} 件案件交接給 {to}"
                        st.rerun()
                    except CaseError as e:
                        st.error(str(e))
            sure = st.checkbox("我已看過影響，確定停權", key=f"rm_sure_{a['staff_id']}")
            if st.button("停權（不能登入）", key=f"rm_{a['staff_id']}_{a['username']}", disabled=not sure):
                _act(lambda: A.remove_account(conn, a["staff_id"]), conn, a["staff_id"])


def _invite_tracking(conn, scope_code) -> None:
    """邀請寄送追蹤（A-10）：發碼時間、到期、是否已首次登入；重發不顯示舊碼。"""
    import pandas as pd
    rows = []
    for r in conn.execute("SELECT s.*, t.code, t.name AS tn FROM staff s JOIN tenants t ON t.id=s.tenant_id WHERE s.active=1"
                          + (" AND t.code=?" if scope_code else "") + " ORDER BY t.id, s.name",
                          (scope_code,) if scope_code else ()):
        if not (r["invite_expires_at"] or r["account_status"]):
            continue
        issued = conn.execute("SELECT MAX(at) FROM events WHERE tenant_id=? AND kind='產生邀請碼' AND detail LIKE ?",
                              (r["tenant_id"], f'%"{r["name"]}"%')).fetchone()[0]
        first = conn.execute("SELECT MIN(at) FROM events WHERE tenant_id=? AND kind='登入成功' AND actor=?",
                             (r["tenant_id"], r["name"])).fetchone()[0]
        exp = r["invite_expires_at"] or ""
        rows.append({"公司": r["tn"], "姓名": r["name"], "發碼時間（UTC）": (issued or "")[:16],
                     "到期（UTC）": exp[:16].replace("T", " "), "帳號狀態": r["account_status"] or "未開通",
                     "首次登入（UTC）": (first or "尚未登入")[:16]})
    if rows:
        st.markdown("**邀請追蹤**")
        st.caption("邀請碼只在產生當下顯示一次；重發會產生新碼並使舊碼失效，不會再顯示舊碼。")
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")


def _admin_overview(conn) -> None:
    """後台總覽（A-01、A2-01～A2-03）：先列需要處理的事項，再看公司、帳號核對、服務四級狀態與上線健檢。"""
    import pandas as pd

    from . import admin_ops as AO
    from . import app_settings as AS2
    from .runtime import environment, secret
    sb = bool(secret("SUPABASE_URL") and secret("SUPABASE_SERVICE_ROLE_KEY"))
    configured = {"Supabase": sb, "帳號同步": sb, "備份還原演練": sb, "Gemini": bool(secret("GEMINI_API_KEY"))}
    ov = AO.overview(conn, configured, secret("mailboxes") or {})
    sm = ov["狀態統計"]
    st.caption(f"檢查時間：{AO.local_time(ov['檢查時間'])}｜服務與收信：正常 {sm['正常']}、設定不完整 {sm['設定不完整']}、"
               f"異常 {sm['異常']}、未檢查 {sm['未檢查']}｜未解除異常紀錄 {ov['未解除異常']} 件"
               "（只反映已記錄的異常，不代表其他服務正常）")
    env = environment(conn)
    rows = AO.launch_checklist(conn, ov, AS2.mail_settings(conn).mode, env["環境"],
                               bool(secret("CASEMGR_ADMIN_PASSWORD_HASH")))
    n_ok = sum(r["結果"] == "通過" for r in rows)
    n_un = sum(r["結果"] == "未檢查" for r in rows)
    tot = next((r for r in ov["公司"] if r["公司"] == "合計"), {})
    # 平台首頁只放企業數、席次與服務狀態，不放案件量（A5-06）；未檢查與健檢表同一口徑（含寄信模式）
    cards = [("公司", len([r for r in ov["公司"] if r["公司"] != "合計"]), "公司管理"),
             ("在職員工", tot.get("在職", "—"), "已開通"), ("已開通帳號", tot.get("已開通", "—"), "已開通"),
             ("健檢通過", f"{n_ok}／{len(rows)}", "系統狀態"), ("健檢未檢查", n_un, "系統狀態"),
             ("異常", sm["異常"] + ov["未解除異常"], "維運")]
    for col, (label, val, page) in zip(st.columns(len(cards)), cards):     # 統計卡片可點入（A3-13）
        col.button(f"{label}\n\n**{val}**", key=f"ovc_{label}", width="stretch",
                   on_click=lambda p_=page: st.session_state.update(admin_section=p_))
    todo = AO.todo_summary(ov, rows)
    st.markdown("**需要處理**")
    if todo:
        for i, t in enumerate(todo):     # 事項＋處理入口（A2 首頁提案）
            c1, c2 = st.columns([4, 1], vertical_alignment="center")
            c1.markdown(f"{safe_text(t['事項'])}")
            c2.button(t["處理"], key=f"ov_todo_{i}", width="stretch",
                      on_click=lambda p=t["分頁"]: st.session_state.update(admin_section=p))
    else:
        st.success("目前沒有待處理事項。")
    st.markdown("**公司總覽**（已開通／待開通與分頁同一條件；收信：正常／設定不完整／異常／未檢查／已關閉）")
    st.dataframe(pd.DataFrame(ov["公司"]), hide_index=True, width="stretch")
    ac = ov["帳號核對"]
    (st.caption if ac["一致"] else st.warning)("帳號核對：" + ac["說明"])
    if ac["差額明細"]:
        st.dataframe(pd.DataFrame(ac["差額明細"]), hide_index=True, width="stretch")
    if ac["跨公司信箱"]:
        st.markdown("跨公司使用同一信箱")
        st.dataframe(pd.DataFrame(ac["跨公司信箱"]), hide_index=True, width="stretch")
    st.markdown("**服務狀態**（依最近一次實際檢查與設定，不從按鈕存在推論）")
    _sv = [{"服務": k, **v, "距今": AO.age_text(v.get("最後檢查"))} for k, v in ov["服務"].items()]
    st.dataframe(pd.DataFrame(AO.localize_rows(_sv)), hide_index=True, width="stretch")
    with st.expander("上線健檢（未執行的項目標為「未檢查」，不算通過）", expanded=True):
        me = _admin_actor()
        if st.button("一鍵健檢（非破壞性：不寄信、不改帳號資料、不還原正式資料）", key="hc_all", type="primary"):
            with st.spinner("逐項檢查中…"):
                st.session_state["hc_last"] = AO.run_health(conn, secret, me["name"])
            st.rerun()
        if st.session_state.get("hc_last"):        # 單項耗時、原因與重試（A3-03）
            last = st.session_state["hc_last"]
            st.markdown("**本次健檢**")
            for i, r in enumerate(last):
                a, b = st.columns([6, 1], vertical_alignment="center")
                (a.success if r["結果"] == "通過" else a.error)(f"{r['項目']}：{r['結果']}｜{r['原因']}｜{r['耗時（秒）']} 秒")
                if r["結果"] != "通過" and b.button("重試", key=f"hc_re_{i}"):
                    one = AO.run_health(conn, secret, me["name"], [r["項目"]])[0]
                    last[i] = one
                    st.session_state["hc_last"] = last
                    st.rerun()
        for r in rows:
            r["最後檢查"] = AO.local_time(r["最後檢查"]) if r["最後檢查"] else ""
        st.progress(n_ok / len(rows), text=f"通過 {n_ok}／{len(rows)} 項｜未通過 {len(rows) - n_ok - n_un}｜未檢查 {n_un}")  # A3-14
        st.table(pd.DataFrame(rows).set_index("項目"))      # st.table 會自動換行，不截斷（A3-04）
        st.download_button("下載健檢報告 PDF", AO.health_pdf(rows, f"{admin_title()} 上線健檢"), "上線健檢.pdf",
                           "application/pdf", key="hc_pdf")
        hist = AO.health_history(conn)
        if hist:
            st.markdown("**歷次健檢**")
            st.dataframe(pd.DataFrame(hist), hide_index=True, width="stretch")
    with st.expander("資料品質健檢（只列筆數；個案由各企業在前台處理）"):   # A4-09、A5-11
        st.caption("平台只確認檢查機制正常執行，不查看案號、客戶或金額。標示「企業」的項目請通知該企業管理者處理。")
        st.table(pd.DataFrame(AO.data_quality_checks(conn)).drop(columns=["說明"]).set_index("項目"))
    with st.expander("帳號生命週期（未邀請、邀請未使用、已過期、待開通、已啟用、停權、離職）"):   # A3-05
        lc = AO.lifecycle_summary(conn)
        cnt: dict = {}
        for r in lc:
            cnt[r["帳號狀態"]] = cnt.get(r["帳號狀態"], 0) + 1
        st.caption("｜".join(f"{k} {v}" for k, v in cnt.items()))
        st.dataframe(pd.DataFrame(lc), hide_index=True, width="stretch")
    st.caption(f"示範工具 {'開啟' if str(secret('DEMO_TOOLS') or 'true').lower() != 'false' else '關閉'}")


def env_badge(conn, where=st) -> None:
    """固定顯示環境與實際寄信模式（A2-09）：預覽模式直接寫「不會寄出」。"""
    from .runtime import environment
    env = environment(conn)
    where.badge(env["標籤"], color=env["色"],
                icon=":material/warning:" if env["真實客戶"] else ":material/science:")


def _ops_panel(conn) -> None:
    """維運（A-11、A-12、A-21、A-22、A-25、A-27、A-30）。"""
    import pandas as pd

    from . import admin_ops as AO
    st.markdown("**資料存放位置**")
    st.dataframe(pd.DataFrame(AO.PERSISTENCE), hide_index=True, width="stretch")
    from . import platform_policy as PP
    st.markdown("**資料層隔離檢查**（A5-10：在記憶體副本上檢查，正式資料不變；只回報檢查結果，不顯示企業資料）")
    if st.button("執行隔離檢查", key="iso_run"):
        res = PP.isolation_audit(conn)
        AO.syslog(conn, "資料隔離檢查", _admin_actor()["name"], passed=sum(r["結果"] == "通過" for r in res), total=len(res))
        conn.commit()
        st.session_state["iso_res"] = res
    if st.session_state.get("iso_res"):
        res = st.session_state["iso_res"]
        bad = [r for r in res if r["結果"] != "通過"]
        (st.error if bad else st.success)(f"通過 {len(res) - len(bad)}／{len(res)} 項")
        st.dataframe(pd.DataFrame(bad or res), hide_index=True, width="stretch")
    st.markdown("**效能監控**（A5-18：近 7 天頁面耗時與部署版本；不含案件內容）")
    perf = PP.perf_summary(conn)
    st.caption(f"目前版本 {PP.app_version() or '未知'}。外部監控請另用 UptimeRobot 等服務監看網址，平台故障時仍能告警。")
    st.dataframe(pd.DataFrame(perf), hide_index=True, width="stretch") if perf else st.caption("尚無耗時紀錄。")
    st.markdown("**備份還原演練**")
    st.caption("從 Supabase 下載 latest.db 還原成暫存副本（不動正式資料），逐表比對帳號、案件、報價、核准與附件筆數。")
    if st.button("執行還原演練", key="drill"):
        from .runtime import db_syncer, get_conn
        sy = db_syncer()
        try:
            if sy.store is None:
                raise CaseError("沒有 Supabase 設定，無法下載備份")
            from .db_sync import LATEST
            rows = AO.restore_drill(get_conn(), sy.store.download(LATEST) or b"")
            ok = all(r["結果"] != "不一致" for r in rows)
            AO.record_check(conn, "備份還原演練", ok, "逐表比對完成" if ok else "有資料表筆數不一致",
                            _admin_actor()["name"])
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        except (CaseError, Exception) as e:  # noqa: BLE001
            AO.record_check(conn, "備份還原演練", False, f"{type(e).__name__}: {e}"[:200], _admin_actor()["name"])
            st.error(f"演練失敗：{e}")
    st.caption("最近一次演練：" + " ".join(f"{k} {v}" for k, v in AO.last_check(conn, "備份還原演練").items() if v))
    st.markdown("**系統異常**（相同來源合併計數）")
    inc = AO.incidents(conn)
    if inc:
        st.dataframe(pd.DataFrame(inc).drop(columns=["id"]), hide_index=True, width="stretch")
        open_inc = [i for i in inc if not i["解除時間"]]
        if open_inc:
            c1, c2, c3 = st.columns([2, 3, 1], vertical_alignment="bottom")
            pick = c1.selectbox("異常", open_inc, format_func=lambda r: f"#{r['id']} {r['來源']}", key="inc_pick")
            note = c2.text_input("處理說明", key="inc_note")
            if c3.button("標記解除", key="inc_ok"):
                try:
                    AO.resolve_incident(conn, pick["id"], _admin_actor()["name"], note)
                    st.rerun()
                except CaseError as e:
                    st.error(str(e))
    else:
        st.caption("目前沒有異常紀錄。")
    st.markdown("**排程執行歷程**")
    st.dataframe(pd.DataFrame(AO.localize_rows(AO.schedule_history(conn))), hide_index=True, width="stretch")
    st.markdown("**AI 用量**（Gemini；模型由 Secrets 的 GEMINI_MODEL 設定，每人每小時上限見 AI_HOURLY_LIMIT）")
    _ai = AO.ai_usage(conn)                  # 分公司用量、估算費用、月額度與超額警示（A2-19）
    st.dataframe(pd.DataFrame(_ai).drop(columns=["tenant_id"]), hide_index=True, width="stretch")
    for r in _ai:
        if r["狀態"] in ("已超額", "接近上限"):
            st.warning(f"{r['公司']} AI 用量{r['狀態']}：本月 {r['本月次數']} 次／額度 {r['月額度']}")
    st.caption(f"估算費用以每次 NT$ {AO.ai_cost_per_call():g} 計（AI_COST_PER_CALL），實際以 Google 帳單為準。")
    a1, a2, a3 = st.columns([2, 1, 1], vertical_alignment="bottom")
    _t = a1.selectbox("公司", _ai, format_func=lambda r: r["公司"], key="ai_lim_t")
    _v = a2.number_input("每月 AI 次數上限（0＝不限）", 0, 100000,
                         int(_t["月額度"]) if _t and _t["月額度"] != "不限" else 0, key="ai_lim_v")
    if a3.button("設定額度", key="ai_lim_go") and _t:
        try:
            AO.set_ai_limit(conn, _t["tenant_id"], int(_v), _admin_actor()["name"])
            st.rerun()
        except CaseError as e:
            st.error(str(e))
    st.markdown("**維護模式**")
    mt = AO.maintenance(conn)
    if mt:
        st.warning(f"維護中：{mt['服務']}｜預計恢復 {mt['預計恢復'] or '未定'}（{mt['設定人']}）")
    m1, m2, m3 = st.columns([2, 2, 1], vertical_alignment="bottom")
    svc = m1.text_input("影響服務", value=(mt or {}).get("服務", ""), key="mt_s", placeholder="例如：收信與週報同步")
    eta = m2.text_input("預計恢復時間", value=(mt or {}).get("預計恢復", ""), key="mt_e", placeholder="例如：今天 18:00")
    if m3.button("結束維護" if mt else "開始維護", key="mt_go"):
        try:
            AO.set_maintenance(conn, not mt, svc, eta, _admin_actor()["name"])
            st.rerun()
        except CaseError as e:
            st.error(str(e))
    st.markdown("**公司活躍度**（近 30 天）")
    from datetime import date, timedelta
    st.dataframe(pd.DataFrame(AO.activity(conn, date.today() - timedelta(days=30), date.today())), hide_index=True,
                 width="stretch")
    st.markdown("**版本與更新紀錄**")
    from pathlib import Path
    cl = Path(__file__).resolve().parent.parent / "CHANGELOG.md"
    if cl.exists():
        st.caption("最近的更新（白話說明與影響角色；回復版本請在 GitHub 還原對應提交後重新部署）")
        log = AO.plain_changelog(cl.read_text(encoding="utf-8"))
        for r in log:
            st.markdown(f"**{r['日期']} {r['時間']}**　:gray[影響：{r['影響角色']}]  \n{safe_text(r['說明'])}")
        with st.expander("技術細節（提交編號與異動檔案）"):
            st.dataframe(pd.DataFrame([{k: r[k] for k in ("日期", "時間", "提交", "檔案")} for r in log]),
                         hide_index=True, width="stretch")
    rep = AO.ops_report(conn)
    st.download_button("下載維運報告（JSON）", json.dumps(rep, ensure_ascii=False, indent=2, default=str),
                       "維運報告.json", "application/json")


def _audit_panel(conn) -> None:
    """平台稽核（A5-19）：只查平台自己的管理操作；企業內部日誌在各企業的管理中心。分頁查詢，不受 500 筆限制。"""
    import pandas as pd

    from . import admin_ops as AO
    st.caption("只列平台人員的管理操作（方案、權限、支援、授權拒絕、維運）。企業員工的操作紀錄留在各企業，由企業自行查閱。")
    c1, c2, c3, c4 = st.columns(4)
    kinds = AO.platform_audit(conn, days=3650, per_page=1)["動作"]
    k = c1.selectbox("類別", ["全部", *kinds], key="au_g")
    who = c2.text_input("操作者", key="au_w")
    days = c3.number_input("最近幾天", 1, 3650, 30, key="au_d")
    pg = c4.number_input("頁", 1, 100000, 1, key="au_p")
    res = AO.platform_audit(conn, "" if k == "全部" else k, who, int(days), int(pg))
    st.caption(f"共 {res['總筆數']} 筆，第 {res['頁']}／{res['頁數']} 頁（每頁 200 筆）")
    if res["資料"]:
        df = pd.DataFrame(AO.localize_rows(res["資料"]))
        st.dataframe(df, hide_index=True, width="stretch")
        me = _admin_actor()
        if AO.scope_of(me) in ("平台", "稽核"):           # 授權匯出：只有平台與稽核權限
            st.download_button("匯出本頁 CSV", df.to_csv(index=False).encode("utf-8-sig"), "平台稽核.csv", "text/csv",
                               key="au_csv", on_click=lambda: AO.syslog(conn, "匯出平台稽核", me["name"], page=res["頁"]))


def _plans_panel(conn) -> None:
    """服務方案與席次（A5-04、A5-17）：平台只管方案、席次上限、服務狀態與到期日，看不到員工姓名或營運資料。"""
    import pandas as pd

    from . import platform_policy as PP
    me = _admin_actor()
    ts = [dict(r) for r in conn.execute("SELECT id, code, name FROM tenants ORDER BY id")]
    rows = []
    for t in ts:
        p, se = PP.plan(conn, t["id"]), PP.seats(conn, t["id"])
        rows.append({"公司": f"{t['name']}（{t['code']}）", "方案": p["方案"], "服務狀態": p["狀態"],
                     "到期日": p["到期日"] or "未設定", "席次": se["說明"]})
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    if not ts:
        return
    t = st.selectbox("調整公司", ts, format_func=lambda r: f"{r['name']}（{r['code']}）", key="pl_t")
    p = PP.plan(conn, t["id"])
    c1, c2, c3, c4 = st.columns(4)
    name = c1.text_input("方案", value=p["方案"], key=f"pl_n_{t['id']}")
    lim_on = c2.checkbox("限制席次", value=p["席次上限"] is not None, key=f"pl_lo_{t['id']}")
    lim = c2.number_input("席次上限", 0, 10000, int(p["席次上限"] or PP.seats(conn, t["id"])["已用"] or 1),
                          key=f"pl_l_{t['id']}", disabled=not lim_on)
    stt = c3.radio("服務狀態", PP.PLAN_STATES[:2], index=0 if p["狀態"] != "暫停" else 1, key=f"pl_s_{t['id']}")
    from datetime import date as _d
    exp = c4.date_input("到期日", value=_d.fromisoformat(p["到期日"]) if p["到期日"] else None, key=f"pl_e_{t['id']}")
    why = ""
    if stt == "暫停" and p["狀態"] == "服務中":
        imp = PP.stop_impact(conn, t["id"])
        st.warning(f"影響：{imp['影響']}。{imp['不會變動']}。復原：{imp['復原方式']}。")
        why = st.text_input("暫停原因（必填，企業會看到）", key=f"pl_w_{t['id']}")
    if st.button("儲存方案", key=f"pl_go_{t['id']}", type="primary"):
        try:
            PP.set_plan(conn, t["id"], name, int(lim) if lim_on else None, stt, exp or None, me["name"], why)
            st.session_state[_FLASH] = f"已更新 {t['name']} 的服務方案"
            st.rerun()
        except CaseError as e:
            st.error(str(e))


def _support_panel(conn) -> None:
    """技術支援（A5-07、A5-08）：授權只能由企業核准；平台在有效期限內依授權範圍唯讀檢視，每次存取都記錄。"""
    import pandas as pd

    from . import platform_policy as PP
    me = _admin_actor()
    st.caption("預設沒有任何企業的存取權。企業的總經理或業務主管在前台「管理中心 → 技術支援授權」核准指定人員、用途、"
               f"資料範圍與期限（最長 {PP.MAX_GRANT_DAYS} 天），可隨時撤銷，到期自動失效。平台不能修改企業資料。")
    gs = PP.grants(conn)
    if gs:
        st.dataframe(pd.DataFrame(gs).drop(columns=["id", "tenant_id"]), hide_index=True, width="stretch")
    else:
        st.caption("目前沒有任何企業授權。")
    mine = [g for g in gs if g["狀態"] == "有效" and g["支援人員"] == me["name"]]
    if mine:
        g = st.selectbox("以授權身分唯讀檢視", mine, format_func=lambda g: f"#{g['id']} {g['公司']}｜{g['資料範圍']}｜到期 {g['到期']}",
                         key="sp_pick")
        if st.button("開啟（會記錄在企業的支援紀錄）", key="sp_open"):
            try:
                st.session_state["sp_rows"] = PP.support_view(conn, {"kind": "platform", "name": me["name"],
                                                                     "scope": me.get("scope")}, g["tenant_id"])
            except CaseError as e:
                st.error(str(e))
        if st.session_state.get("sp_rows") is not None:
            st.dataframe(pd.DataFrame(st.session_state["sp_rows"]), hide_index=True, width="stretch")
    elif gs:
        st.caption(f"你（{me['name']}）目前沒有有效授權；授權須由企業指定你的名字。")
    with st.expander("支援存取紀錄（含被拒絕的嘗試）"):
        log = PP.support_log(conn)
        st.dataframe(pd.DataFrame(log), hide_index=True, width="stretch") if log else st.caption("尚無紀錄。")


def _admins_panel(conn) -> None:
    """新增、撤銷其他管理者（只有主管理者能操作）。"""
    import pandas as pd

    from . import admins as AD
    me = _admin_actor()
    st.caption("主管理者的密碼在 Secrets（CASEMGR_ADMIN_PASSWORD_HASH），登入時帳號留空。其他管理者由主管理者新增："
               "產生的設定碼只顯示一次，請當面或電話交給本人，7 天內到登入頁「首次設定密碼」設定自己的密碼。")
    rows = AD.listing(conn)
    if rows:
        st.dataframe(pd.DataFrame(rows).drop(columns=["id"]), hide_index=True, width="stretch")
    else:
        st.caption("目前只有主管理者。")
    if st.button("同步管理者到 Supabase", key="admin_sync",
                 help="把只在本機的管理者寫進 casemgr_admins（已在 Supabase 的以 Supabase 為準）。App 重新啟動時也會自動做。"):
        from . import admin_store
        from .runtime import secret
        store = admin_store.from_secrets(secret)
        if store is None:
            st.warning("沒有讀到 SUPABASE_URL／SUPABASE_SERVICE_ROLE_KEY，無法同步。")
        else:
            try:
                pulled, pushed = admin_store.sync_on_start(conn, store)
                st.success(f"已同步：寫入 Supabase {pushed} 位、從 Supabase 還原 {pulled} 位。")
            except Exception as e:  # noqa: BLE001
                st.error(f"同步失敗：{type(e).__name__}（請確認已建立 casemgr_admins 資料表）")
    if not me.get("primary"):
        st.info("你是一般管理者，可以使用其他分頁；新增或撤銷管理者只有主管理者能做。")
        return
    with st.form("admin_add", border=False):
        c1, c2 = st.columns(2)
        name = c1.text_input("姓名")
        email = c2.text_input("信箱（登入帳號）")
        go = st.form_submit_button("新增並產生設定碼", type="primary")
    if go:
        try:
            code, exp = AD.create(conn, name, email, me)
            st.success(f"設定碼：{code}（到期 {exp[:16].replace('T', ' ')} UTC）。只顯示這一次。")
            from .runtime import save_admin
            warn = save_admin(conn, email)
            if warn:
                st.warning(warn)
        except CaseError as e:
            st.error(str(e))
    act = [r for r in rows if r["狀態"] != "已撤銷"]
    if act:
        from . import admin_ops as AO
        st.markdown("**管理者權限分級**")
        st.caption("；".join(f"{k}：{v}" for k, v in AO.SCOPES.items()))
        c1, c2, c3, c4 = st.columns([2, 1, 1, 1], vertical_alignment="bottom")
        who = c1.selectbox("管理者", act, format_func=lambda r: f"{r['姓名']}（{r['信箱']}）", key="sc_who")
        sc = c2.selectbox("權限", list(AO.SCOPES), key="sc_scope")
        codes = [r["code"] for r in conn.execute("SELECT code FROM tenants ORDER BY id")]
        tc = c3.selectbox("公司（公司管理者）", [""] + codes, key="sc_code", disabled=sc != "公司")
        if c4.button("套用權限", key="sc_go"):
            try:
                AO.set_scope(conn, who["id"], sc, tc, me)
                st.session_state[_FLASH] = f"已設定 {who['姓名']} 為{sc}管理者（下次登入生效）"
                st.rerun()
            except CaseError as e:
                st.error(str(e))
        pick = st.selectbox("撤銷管理者", act, format_func=lambda r: f"{r['姓名']}（{r['信箱']}）", key="admin_rv")
        sure = st.checkbox(f"確定撤銷 {pick['姓名']}", key=f"admin_rv_sure_{pick['id']}")
        if st.button("撤銷", disabled=not sure, key="admin_rv_go"):
            AD.revoke(conn, pick["id"], me)
            from .runtime import save_admin
            warn = save_admin(conn, pick["信箱"])
            if warn:
                st.session_state["admin_sync_warn"] = warn
            st.rerun()


def _config_dir():
    import os
    from pathlib import Path

    from .config import CONFIG_DIR
    return Path(os.environ["CASEMGR_CONFIG"]) if os.environ.get("CASEMGR_CONFIG") else CONFIG_DIR


def _apply_new_tenants(conn, entries, industries, clear_draft: bool = False) -> None:
    """寫入試用客戶設定、同步資料庫並記錄。"""
    from . import cases as C
    from . import tenant_admin as T
    from .config import load_config
    cfg_dir = _config_dir()
    added, path = T.add_tenants(entries, industries, cfg_dir)
    C.seed_tenants(conn, load_config(cfg_dir))
    for t in added:
        tid = conn.execute("SELECT id FROM tenants WHERE code=?", (t["code"],)).fetchone()["id"]
        C.log_event(conn, tid, None, "新增試用公司", _admin_actor()["name"], code=t["code"], name=t["name"],
                    industry=t["industry"], file=str(path))
    conn.commit()
    st.session_state[_FLASH] = ("已新增：" + "、".join(f"{t['name']}（{t['code']}）" for t in added) +
                                "。已寫入「試用客戶設定.xlsx」（舊版備份在 config/history/），員工現在可以申請帳號。")
    if clear_draft:                       # 從批次匯入檔成功寫入後清掉草稿
        conn.execute("DELETE FROM admin_drafts WHERE kind='tenant_import'")
        conn.commit()
    st.rerun()


def _bulk_panel(conn, cfg) -> None:
    """跨公司素材批次歸檔：依員工信箱、筆記作者、錄音者判斷公司，依候選值檔建案、指定負責業務，原檔存為案件附件。"""
    import json as _json

    import pandas as pd

    from . import bulk_import as B
    from .runtime import attachment_store
    with st.expander("素材批次歸檔（跨公司）", icon=":material/folder_managed:"):
        st.caption("【展示用，正式上線請在 Secrets 設 DEMO_TOOLS = false 隱藏】一次上傳多家公司的 .eml／.txt，系統依收寄件人信箱、筆記檔名、錄音者判斷公司，走既有的匯入規則；"
                   "再依候選值檔建立或歸入案件、指定負責業務，原始檔另存為案件附件（依公司、案件分開存放）。")
        files = st.file_uploader("素材檔（可多選）", type=["eml", "txt", "md"], accept_multiple_files=True, key="bulk_files")
        use_default = st.checkbox("使用內建的 10/14 候選值檔（replay/新案候選_1014.json）", value=True, key="bulk_default")
        cand_up = None if use_default else st.file_uploader("候選值檔（JSON，可不上傳）", type=["json"], key="bulk_cand")
        if files and st.button(f"歸檔 {len(files)} 個檔案", key="bulk_go", type="primary"):
            try:
                cand = B.load_default_candidates() if use_default else (
                    _json.loads(cand_up.getvalue().decode("utf-8")) if cand_up else None)
                with st.spinner("歸檔中…"):
                    r = B.run(conn, cfg, [(f.name, f.getvalue()) for f in files], "管理者", attachment_store(), cand)
                st.success(f"完成：{len(r['files'])} 個檔案、{len(r['cases'])} 個案件。資料約 20 秒內備份到 Supabase。")
                if r["cases"]:
                    st.markdown("**案件**")
                    st.dataframe(pd.DataFrame(r["cases"]), hide_index=True, width="stretch")
                st.markdown("**檔案**")
                st.dataframe(pd.DataFrame(r["files"]), hide_index=True, width="stretch")
                for s_ in r["skipped"]:
                    st.warning("略過：" + s_)
            except Exception as e:  # noqa: BLE001
                st.error(f"歸檔失敗：{e}")


def _demo_panel(conn, cfg) -> None:
    """展示用：載入或移除示範成交資料（客戶名稱以「示範｜」開頭，可一鍵移除）。"""

    from . import demo_data as DD
    with st.expander("示範成交資料（展示用）", icon=":material/science:"):
        st.caption("每家建立 14 件示範案件（8 件簽約、2 件未成交、4 件進行中），成交日期分散在基準日前 6 個月，"
                   "讓工作台、成交排行與趨勢圖有數字。客戶名稱都以「示範｜」開頭，不寄任何信，可隨時移除。")
        rows = {r["code"]: r for r in conn.execute("SELECT * FROM tenants")}
        codes = [t["code"] for t in cfg.tenants if t["code"] in rows]
        pick = st.multiselect("公司", codes, default=codes, key="demo_codes",
                              format_func=lambda c: f"{rows[c]['name']}（{c}）・示範案件 {len(DD.demo_case_ids(conn, rows[c]['id']))} 件")
        from .workdate import work_today
        as_of = work_today(conn, cfg)
        c1, c2 = st.columns(2)
        if c1.button("載入（已載入的會重建）", key="demo_load", disabled=not pick):
            done = [f"{rows[c]['name']} 簽約 {DD.load_demo(conn, rows[c]['id'], as_of, cfg)['簽約']} 件" for c in pick]
            st.session_state[_FLASH] = "已載入示範資料：" + "、".join(done)
            st.rerun()
        if c2.button("全部移除", key="demo_remove", disabled=not pick):
            n = sum(DD.remove_demo(conn, rows[c]["id"]) for c in pick)
            st.session_state[_FLASH] = f"已移除 {n} 件示範案件，真實資料不受影響。"
            st.rerun()


def _system_status(conn) -> None:
    """Supabase 連線檢查（不顯示金鑰內容）與立即備份。"""
    from .runtime import db_syncer, get_conn, secret
    from .supabase_check import run
    st.caption("檢查 Streamlit 與 Supabase 的連線：Secrets 是否設定、金鑰種類、Storage 與帳號資料表能否讀寫。不會顯示任何金鑰內容。")
    if st.button("開始檢查", key="sb_check", type="primary"):
        with st.spinner("檢查中…"):
            rows = run(secret)
        for r in rows:
            (st.success if r["ok"] else st.error)(f"{r['項目']}：{r['結果']}")
        from . import admin_ops as AO
        bad = [r["項目"] for r in rows if not r["ok"]]
        AO.record_check(conn, "Supabase", not bad, "全部通過" if not bad else "未通過：" + "、".join(bad), _admin_actor()["name"])
    from . import admin_ops as AO
    st.caption("最近檢查：" + "｜".join(f"{k} {v}" for k, v in AO.last_check(conn, "Supabase").items() if v))
    st.markdown("**帳號同步**")
    st.caption("把本機有密碼、但 Supabase 帳號資料表還沒有的帳號寫上去（已在 Supabase 的不覆蓋）。App 啟動時也會自動做。")
    if st.button("把帳號寫入 Supabase", key="sb_push"):
        from . import cred_store
        from .runtime import credential_store
        try:
            n = cred_store.push_missing(get_conn(), credential_store())
            st.success(f"已寫入 {n} 個帳號。" if n else "Supabase 已有全部帳號，沒有需要寫入的。")
            AO.record_check(conn, "帳號同步", True, f"寫入 {n} 個帳號", _admin_actor()["name"])
        except Exception as e:  # noqa: BLE001
            st.error(f"寫入失敗：{type(e).__name__}")
            AO.record_check(conn, "帳號同步", False, type(e).__name__, _admin_actor()["name"])
    _gemini_check(secret)
    _mail_admin(conn, secret)
    _date_and_rules_admin(conn)
    syncer = db_syncer()
    st.markdown("**資料庫備份**")
    if syncer.store is None:
        st.warning("沒有讀到 Supabase 設定，資料庫不會備份；App 重啟後資料會消失。")
    else:
        st.caption(f"上次成功備份：{getattr(syncer, 'last_ok', None) or '這次啟動後還沒備份過'}")
        if getattr(syncer, "last_error", None):
            st.error(f"上次備份失敗：{syncer.last_error}")
        if st.button("立即備份", key="sb_backup"):
            try:
                syncer.maybe_upload(get_conn(), force=True)
                from datetime import datetime, timezone
                syncer.last_ok = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                syncer.last_error = None
                st.success("已上傳 latest.db 與今日備份。")
            except Exception as e:  # noqa: BLE001
                syncer.last_error = f"{type(e).__name__}: {e}"[:300]
                st.error(f"備份失敗：{syncer.last_error}")


def _gemini_check(secret) -> None:
    """送一段固定字串給 Gemini，確認金鑰與模型可用（不送任何客戶資料）。"""
    import time

    from . import ai_extract as AX
    st.markdown("**AI（Gemini）連線**")
    key = secret("GEMINI_API_KEY")
    model = secret("GEMINI_MODEL") or AX.DEFAULT_MODEL
    if not key:
        st.caption("Secrets 沒有 GEMINI_API_KEY，AI 功能不會出現。")
        return
    st.caption(f"設定的模型：{model}（找不到時自動改用 {'、'.join(AX.FALLBACK_MODELS)}）。測試只送固定字串。")
    if st.button("測試 Gemini 連線", key="gm_check"):
        t = time.monotonic()
        try:
            with st.spinner("測試中…"):
                out = AX.call_gemini("請只回答 OK 兩個字母。", key, model, timeout=30, as_json=False)
            used = AX._working.get(model, model)
            from . import admin_ops as AO
            AO.record_check(get_conn_safe(), "Gemini", True, f"模型 {used}", _admin_actor()["name"])
            st.success(f"連線正常：模型 {used}，回應「{out.strip()[:20]}」，耗時 {time.monotonic() - t:.1f} 秒。"
                       + ("" if used == model else f"設定的 {model} 不能用，建議把 GEMINI_MODEL 改成 {used} 或刪掉。"))
        except CaseError as e:
            st.error(str(e))
            from . import admin_ops as AO
            AO.record_check(get_conn_safe(), "Gemini", False, str(e)[:200], _admin_actor()["name"])


def get_conn_safe():
    from .runtime import get_conn
    return get_conn()


def _date_and_rules_admin(conn) -> None:
    """工作基準日模式（展示／正式）與跟進提醒規則（各公司可調）。"""
    from . import todo_rules as TR
    from . import workdate as WD
    from .runtime import app_config
    cfg = app_config()
    st.markdown("**工作基準日**")
    cur = WD.mode(conn, cfg)
    st.caption(f"展示版使用題目的模擬日期（{cfg.common.base_date or '未設定'}），畫面會標示「展示模擬日期」；"
               f"正式版依公司時區 {WD.tz_name()} 取今天（目前 {WD.real_today()}）。")
    modes = list(WD.MODES)
    pick = st.radio("日期模式", modes, index=modes.index(cur), horizontal=True, format_func=WD.MODES.__getitem__,
                    key="date_mode_pick")
    if pick != cur:
        st.info(f"切換差異：所有待辦、逾期、週報與預測的基準日會從 {WD.MODES[cur]} 改為 {WD.MODES[pick]}，"
                "逾期天數與提醒會重新計算；資料本身不變。")
    if pick != cur and st.button("套用日期模式", key="date_mode_go", type="primary"):
        try:
            WD.set_mode(conn, pick, _admin_actor()["name"])
            conn.commit()
            st.session_state[_FLASH] = "已切換日期模式：" + WD.MODES[pick]
            st.rerun()
        except Exception as e:  # noqa: BLE001
            st.error(str(e))
    st.markdown("**跟進提醒規則**")
    st.caption("建議初始值：首次聯絡 24 小時、報價寄出後 3 天、效期剩 3 天、停滯 7 天、重要客戶 14 天、成交後 30 天。")
    tenants = [dict(r) for r in conn.execute("SELECT id, name FROM tenants ORDER BY id")]
    if not tenants:
        return
    t = st.selectbox("公司", tenants, format_func=lambda r: r["name"], key="rule_tenant")
    with st.form("rules_form", border=False):
        cols = st.columns(3)
        vals = {}
        for i, (k, label) in enumerate(TR.LABELS.items()):
            vals[k] = cols[i % 3].number_input(label, min_value=1, max_value=999,
                                               value=TR.rule_days(conn, t["id"], k), step=1, key=f"rule_{t['id']}_{k}")
        if st.form_submit_button("儲存提醒規則", type="primary"):
            try:
                TR.set_rules(conn, t["id"], vals, _admin_actor()["name"])
                conn.commit()
                st.session_state[_FLASH] = f"已更新 {t['name']} 的提醒規則"
                st.rerun()
            except Exception as e:  # noqa: BLE001
                st.error(str(e))
    others = [x for x in tenants if x["id"] != t["id"]]
    if others:
        with st.expander(f"把 {t['name']} 的規則套用到其他公司（先預覽差異）"):
            from . import admin_ops as AO
            dst = st.multiselect("套用到", others, format_func=lambda r: r["name"], key="rule_dst")
            if dst:
                diff = AO.preview_rules(conn, t["id"], [d["id"] for d in dst])
                if diff:
                    import pandas as pd
                    st.dataframe(pd.DataFrame(diff), hide_index=True, width="stretch")
                else:
                    st.caption("規則都相同，不需要套用。")
                if diff and st.button(f"確認套用到 {len(dst)} 家", key="rule_apply"):
                    AO.apply_rules(conn, t["id"], [d["id"] for d in dst], _admin_actor()["name"])
                    st.session_state[_FLASH] = "已套用；未選的公司保留原設定"
                    st.rerun()


def _mail_admin(conn, secret) -> None:
    """寄信模式（全系統）與各公司收信信箱。帳密仍放 Secrets，這裡只調開關與參數。"""
    from . import app_settings as AS
    from .mail_fetch import mask_address
    with st.expander("信箱設定步驟（收信缺設定時看這裡）", icon=":material/help:"):     # A3-08
        st.markdown("""1. **選服務商**：Gmail／Google Workspace 用 imap.gmail.com、Outlook 用 outlook.office365.com。
2. **安全授權**：開啟兩步驟驗證後建立「應用程式密碼」，不要用登入密碼；只給收信需要的信箱。
3. **寫進 Secrets**：在 Streamlit 的 Secrets 加上該公司代碼的 `[mailboxes.<代碼>]`，填 host、user、password（本頁不會顯示密碼）。
4. **測試**：回到下方公司區塊按「測試收信連線」，成功會記錄「最後成功」時間。
5. **撤銷**：到信箱服務商刪除應用程式密碼，再從 Secrets 移除該段設定；之後狀態會顯示「設定不完整」。""")
        st.caption("帳號只顯示遮罩（例如 s***@example.com），密碼一律不顯示。")
    st.markdown("**寄信模式**")
    cur = AS.mail_settings(conn).mode
    who = AS.updated(conn, "mail_mode")
    st.caption("切到「測試」需要 SMTP 與 MAIL_TEST_TO；切到「正式」需要 SMTP 與 MAIL_FROM（都在 Secrets）。"
               + (f"上次由 {who['updated_by']} 於 {who['updated_at']} UTC 修改。" if who else "目前沿用 Secrets 的 MAIL_MODE。"))
    modes = list(AS.MAIL_MODES)
    pick = st.radio("寄信模式", modes, index=modes.index(cur) if cur in modes else 0, horizontal=True,
                    format_func=AS.MAIL_MODES.__getitem__, key="mail_mode_pick")
    if pick != cur:       # 切換前顯示差異（A-14）
        who_gets = {"dryrun": "不寄出，只產生預覽", "test": "只寄到 Secrets 的測試信箱 MAIL_TEST_TO",
                    "live": "寄給客戶本人（正式）"}
        st.info(f"切換差異：寄件對象「{who_gets.get(cur, cur)}」→「{who_gets.get(pick, pick)}」；"
                "影響全部公司，排程自動寄送也會跟著改。")
    if pick == "live" and cur != "live":
        st.warning("正式寄出會真的寄給客戶。")
    if pick != cur:     # 切換前說明影響範圍（A2-09）
        (st.warning if pick == "live" else st.info)(
            f"切換後：{AS.MAIL_EFFECT[pick]}。影響全部公司的報價寄送、跟進信與提醒信；員工重新整理頁面後生效。")
    if pick != cur and st.button("套用寄信模式", key="mail_mode_go", type="primary"):
        try:
            AS.set_mail_mode(conn, pick, _admin_actor()["name"])
            st.success(f"已切換為「{AS.MAIL_MODES[pick]}」。員工重新整理頁面後生效。")
        except CaseError as e:
            st.error(f"沒有切換：{e}")
    st.markdown("**收信信箱**")
    boxes = secret("mailboxes") or {}
    tenants = conn.execute("SELECT id, code, name FROM tenants ORDER BY id").fetchall()
    for t in tenants:
        raw = boxes.get(t["code"]) if hasattr(boxes, "get") else None
        with st.container(border=True):
            box, why = AS.mailbox_for(conn, t["id"], raw)
            base = raw if raw and raw.get("user") and raw.get("app_password") else None
            st.markdown(f"**{t['name']}**（{t['code']}）" + (f"　{mask_address(str(base['user']))}" if base else ""))
            if base is None:
                st.caption(f"Secrets 尚未設定 [mailboxes.{t['code']}] 的 user 與 app_password，無法收信。")
                continue
            c1, c2, c3, c4 = st.columns([1, 2, 1, 1])
            on = c1.toggle("收信", value=box is not None, key=f"mb_on_{t['id']}")
            folder = c2.text_input("資料夾", value=AS.get(conn, "mailbox_folder", t["id"]) or str(base.get("folder") or "INBOX"),
                                   key=f"mb_folder_{t['id']}")
            days = c3.number_input("首次往回收（天）", 1, 60, int(AS.get(conn, "mailbox_days", t["id"]) or base.get("days") or 7),
                                   key=f"mb_days_{t['id']}")
            mins = c4.number_input("自動收信間隔（分，0＝關）", 0, 1440,
                                   int(AS.auto_fetch_minutes(conn, t["id"], secret("AUTO_FETCH_MINUTES")) or 0),
                                   key=f"mb_min_{t['id']}")
            b1, b2 = st.columns(2)
            if b1.button("儲存", key=f"mb_save_{t['id']}"):
                try:
                    AS.set_mailbox(conn, t["id"], on, folder, int(days), int(mins), _admin_actor()["name"])
                    st.success("已儲存。")
                except CaseError as e:
                    st.error(str(e))
            from . import admin_ops as AO
            if b2.button("測試收信連線", key=f"mb_test_{t['id']}", disabled=box is None,
                         help="只登入信箱再登出，不下載信件" if box else "收信未開啟"):
                from .mail_fetch import _connect
                try:
                    im = _connect(box)
                    im.logout()
                    AO.record_check(conn, "收信", True, "登入成功", _admin_actor()["name"], t["id"])
                    st.success("收信連線正常。")
                except Exception as e:  # noqa: BLE001
                    AO.record_check(conn, "收信", False, type(e).__name__, _admin_actor()["name"], t["id"])
                    st.error(f"收信連線失敗：{type(e).__name__}")
            lc = AO.last_check(conn, "收信", t["id"])
            st.caption(f"收信狀態：{lc['狀態']}" + (f"｜最後檢查 {lc['最後檢查']}｜最後成功 {lc['最後成功']}" if lc["最後檢查"] else "")
                       + "｜展示與測試模式不寄正式郵件")


def _company_admin(conn) -> None:
    """新增試用公司：畫面輸入一家，或上傳 Excel 一次匯入多家。"""
    import pandas as pd

    from . import tenant_admin as T
    from .config import load_config

    flash = st.session_state.pop(_FLASH, None)
    if flash:
        st.success(flash)
    cfg_dir = _config_dir()
    try:
        cfg = load_config(cfg_dir)
    except Exception as e:  # noqa: BLE001 - 設定檔壞掉時仍顯示管理畫面
        st.error(f"讀不到設定檔：{e}")
        return
    industries = {name: ind.source_file for name, ind in cfg.industries.items()}

    st.subheader("目前的試用公司")
    counts = {r["code"]: r["n"] for r in conn.execute(
        "SELECT t.code, COUNT(c.id) AS n FROM tenants t LEFT JOIN cases c ON c.tenant_id=t.id GROUP BY t.code")}
    st.dataframe(pd.DataFrame([{"客戶代碼": t["code"], "公司名稱": t["name"], "產業": t["industry"],
                                "信箱網域": t["email_domain"], "人員數": len(t["staff"]),
                                "案件數": counts.get(t["code"], 0)} for t in cfg.tenants]),
                 hide_index=True, width="stretch")
    from .runtime import demo_tools_enabled
    if demo_tools_enabled():          # 展示用：正式上線在 Secrets 設 DEMO_TOOLS = false 即隱藏
        _demo_panel(conn, cfg)
        _bulk_panel(conn, cfg)
    if not industries:
        st.warning("還沒有任何產業設定檔，請先到員工工作區「設定管理」上傳產業設定檔。")
        return
    st.caption("新增的公司會寫進「試用客戶設定.xlsx」，舊版自動備份。新產業請先上傳該產業的設定檔。"
               "週報同步在「修改／停用」直接開關，不需要改 GitHub 變數；沒有案件的公司也能先開啟（同步時寫入空白週報）。")

    manual, upload, edit = st.tabs(["逐筆輸入", "上傳 Excel 匯入", "修改／停用"])
    with manual:
        with st.form("add_tenant", border=False):
            c1, c2 = st.columns(2)
            code = c1.text_input("客戶代碼", max_chars=8, help="英文大寫開頭，2 到 8 個英文大寫或數字，例如 XY")
            name = c2.text_input("公司名稱")
            c3, c4 = st.columns(2)
            industry = c3.selectbox("產業", list(industries))
            domain = c4.text_input("信箱網域（選填）", placeholder="example.com.tw",
                                   help="用來辨認客戶來信屬於哪家公司")
            st.markdown("**人員名單**（至少一位業務主管）")
            staff = st.data_editor(
                pd.DataFrame([{"姓名": "", "職務": "業務主管", "信箱": ""},
                              {"姓名": "", "職務": "業務", "信箱": ""}]),
                num_rows="dynamic", hide_index=True, width="stretch", key="new_staff",
                column_config={"職務": st.column_config.SelectboxColumn("職務", options=list(T.ROLES), required=True)})
            submitted = st.form_submit_button("新增公司", type="primary")
        if submitted:
            people = [{"name": r.get("姓名"), "role": r.get("職務"), "email": r.get("信箱")}
                      for r in staff.fillna("").to_dict("records")]
            try:
                _apply_new_tenants(conn, [({"code": code, "name": name, "industry": industry,
                                            "email_domain": domain}, people)], industries)
            except ValueError as e:
                st.error(f"沒有新增：{e}")

    with upload:
        st.write("用範本填好公司與人員後上傳，可一次新增多家。上傳後會逐列檢查，可選擇全部通過才匯入，或只匯入通過的公司。")
        st.download_button("下載匯入範本", T.import_template(), "新增公司匯入範本.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        up = st.file_uploader("上傳匯入檔（.xlsx）", type=["xlsx"], key="tenant_import")
        draft = conn.execute("SELECT * FROM admin_drafts WHERE kind='tenant_import'").fetchone()
        src_name, src_bytes = (up.name, up.getvalue()) if up is not None else (None, None)
        if draft is not None:
            with st.container(border=True):
                st.caption(f"草稿：{draft['filename']}（{draft['saved_by']}，{draft['saved_at'][:16]} UTC）")
                d1, d2 = st.columns(2)
                if up is None and d1.toggle("用草稿預覽", value=True, key="tenant_draft_use"):
                    src_name, src_bytes = draft["filename"], bytes(draft["content"])
                if d2.button("刪除草稿", key="tenant_draft_del"):
                    conn.execute("DELETE FROM admin_drafts WHERE kind='tenant_import'")
                    conn.commit()
                    st.rerun()
        if up is not None and st.button("存成草稿（先不匯入）", key="tenant_draft_save"):
            conn.execute("INSERT INTO admin_drafts (kind, filename, content, saved_by) VALUES ('tenant_import',?,?,?)"
                         " ON CONFLICT(kind) DO UPDATE SET filename=excluded.filename, content=excluded.content,"
                         " saved_by=excluded.saved_by, saved_at=datetime('now')",
                         (up.name[:200], up.getvalue(), _admin_actor()["name"]))
            conn.commit()
            st.success("已存成草稿，之後可回來預覽再匯入（只保留最新一份）。")
        if src_bytes is not None:
            try:
                entries = T.read_import(src_bytes)
            except ValueError as e:
                st.error(str(e))
            else:
                from . import admin_ops as AO
                good, report = AO.check_import(entries, industries, list(cfg.tenants))
                bad = [r for r in report if r["結果"] == "錯誤"]
                st.markdown(f"**逐列檢查**：通過 {len(good)} 家、錯誤 {len(bad)} 家")
                st.dataframe(pd.DataFrame(report), hide_index=True, width="stretch")
                if bad:
                    st.warning("有錯誤的列請修正 Excel 後重新上傳（或存成草稿稍後再改）；也可以只匯入通過的公司。")
                how = st.radio("匯入方式", ["全部通過才匯入", "只匯入通過的公司"], horizontal=True, key="imp_how",
                               disabled=not good)
                n = len(entries) if how == "全部通過才匯入" else len(good)
                if st.button(f"確認匯入 {n} 家公司", type="primary", disabled=(how == "全部通過才匯入" and bool(bad)) or not good):
                    try:
                        _apply_new_tenants(conn, entries if how == "全部通過才匯入" else good, industries, clear_draft=True)
                    except ValueError as e:
                        st.error(f"沒有匯入：{e}")

    with edit:
        _edit_tenant(conn, cfg, industries, counts)
    _quota_panel(conn)


def _quota_panel(conn) -> None:
    """每家公司每月的素材匯入額度：看用量、調整上限。"""
    import pandas as pd

    from . import quota as Q
    with st.expander("每月素材匯入額度", icon=":material/data_usage:"):
        st.caption("上傳 .eml／.txt、zip 內的檔案與公司信箱收信都算一份；畫面手動登錄不算。用量即時從資料庫計算，"
                   f"每月 1 日（UTC）歸零。未設定時用 Secrets 的 IMPORT_MONTHLY_LIMIT，再沒有就是 {Q.DEFAULT_LIMIT} 份。")
        ts = [dict(r) for r in conn.execute("SELECT id, code, name FROM tenants ORDER BY id")]
        st.dataframe(pd.DataFrame([{"公司": f"{t['name']}（{t['code']}）", "本月已匯入": Q.used(conn, t["id"]),
                                    "額度": Q.limit(conn, t["id"]), "剩餘": Q.remaining(conn, t["id"])} for t in ts]),
                     hide_index=True, width="stretch")
        from datetime import date as _d
        nxt = (_d.today().replace(day=1) + __import__("datetime").timedelta(days=32)).replace(day=1)
        st.caption(f"下次重置：{nxt}（UTC）")
        for x in ts:
            lim, rem = Q.limit(conn, x["id"]), Q.remaining(conn, x["id"])
            if lim and rem <= max(1, lim // 10):
                st.warning(f"{x['name']} 本月額度接近上限：剩 {rem}／{lim} 份")
        c1, c2, c3 = st.columns([2, 1, 1], vertical_alignment="bottom")
        t = c1.selectbox("公司", ts, format_func=lambda r: f"{r['name']}（{r['code']}）", key="quota_t")
        v = c2.number_input("每月額度（份）", 0, 100000, Q.limit(conn, t["id"]), key=f"quota_v_{t['id']}")
        if c3.button("儲存額度", key="quota_save"):
            try:
                Q.set_limit(conn, t["id"], int(v), _admin_actor()["name"])
                st.success("已儲存。")
                st.rerun()
            except CaseError as e:
                st.error(str(e))
        if st.button("重新計算用量", key="quota_recalc"):
            st.rerun()


def _edit_tenant(conn, cfg, industries, counts) -> None:
    """修改公司資料與人員名單，或停用（從試用名單移除，資料保留）。"""
    import pandas as pd

    from . import cases as C
    from . import tenant_admin as T
    from .config import load_config

    names = {t["code"]: f"{t['name']}（{t['code']}）" for t in cfg.tenants}
    _want = st.session_state.pop("admin_edit_code", None)
    if _want in names:
        st.session_state["edit_tenant_code"] = _want
        st.info("請在下方人員名單修改這位員工；改姓名會保留員工 ID 與帳號。", icon=":material/badge:")
    code = st.selectbox("選擇公司", list(names), format_func=names.__getitem__, key="edit_tenant_code")
    t = next(x for x in cfg.tenants if x["code"] == code)
    n_cases = counts.get(code, 0)
    cfg_dir = _config_dir()

    def done(message, **detail):
        C.seed_tenants(conn, load_config(cfg_dir))
        tid = conn.execute("SELECT id FROM tenants WHERE code=?", (code,)).fetchone()["id"]
        C.log_event(conn, tid, None, message, _admin_actor()["name"], code=code, **detail)
        conn.commit()
        st.session_state[_FLASH] = f"{t['name']}（{code}）已{message[:2]}。設定檔舊版備份在 config/history/。"
        st.rerun()

    from . import admin_ops as AO
    tid0 = conn.execute("SELECT id FROM tenants WHERE code=?", (code,)).fetchone()
    tid0 = tid0["id"] if tid0 else None
    with st.container(border=True):
        sync_on = code in AO.sheets_codes(conn)
        v = st.toggle("主管週報同步到 Google 試算表", value=sync_on, key=f"sync_{code}",
                      help="排程會依這個開關決定要同步哪些公司；沒有案件時寫入空白週報，不會讓同步失敗")
        if v != sync_on:
            AO.set_sheets_sync(conn, code, v, _admin_actor()["name"])
            st.rerun()
        with st.expander("初始化進度"):
            st.dataframe(pd.DataFrame(AO.init_progress(conn, cfg, code)), hide_index=True, width="stretch")
    ids = AO.staff_ids(conn, tid0) if tid0 else {}
    with st.form(f"edit_tenant_{code}", border=False):
        c1, c2 = st.columns(2)
        name = c1.text_input("公司名稱", value=t["name"])
        options = list(industries)
        industry = c2.selectbox("產業", options, index=options.index(t["industry"]) if t["industry"] in options else 0,
                                disabled=bool(n_cases),
                                help=f"已有 {n_cases} 件案件，不能更換產業" if n_cases else None)
        domain = st.text_input("信箱網域（選填）", value=t["email_domain"])
        st.markdown("**人員名單**")
        st.caption("每位員工有固定的員工 ID：直接修改姓名即為改名，帳號、密碼、案件、業績與核准紀錄都會保留。"
                   "刪掉整列的人會改為離職，不能再登入或核准（儲存前會先列出影響）。")
        staff = st.data_editor(
            pd.DataFrame([{"員工ID": ids.get(p["name"]), "姓名": p["name"], "職務": p["role"], "信箱": p["email"] or ""}
                          for p in t["staff"]] or [{"員工ID": None, "姓名": "", "職務": "業務主管", "信箱": ""}]),
            num_rows="dynamic", hide_index=True, width="stretch", key=f"edit_staff_{code}",
            column_config={"職務": st.column_config.SelectboxColumn("職務", options=list(T.ROLES), required=True),
                           "員工ID": st.column_config.NumberColumn("員工ID", disabled=True, help="新增的人儲存後才會有 ID")})
        sure = st.checkbox("我已確認上方列出的離職影響", key=f"edit_sure_{code}")
        saved = st.form_submit_button("儲存修改", type="primary")
    recs = staff.fillna("").to_dict("records")
    by_id = {int(r["員工ID"]): str(r["姓名"]).strip() for r in recs
             if r.get("員工ID") not in ("", None) and str(r.get("姓名") or "").strip()}
    renames = {sid: nm for sid, nm in by_id.items() if nm and nm != next((k for k, v in ids.items() if v == sid), nm)}
    removed = [p["name"] for p in t["staff"] if ids.get(p["name"]) not in by_id]
    if renames:
        inv = {v: k for k, v in ids.items()}
        st.info("改名（保留員工 ID）：" + "、".join(f"{inv.get(i)} → {n}" for i, n in renames.items()))
    if removed and tid0:
        for nm in removed:
            imp = AO.staff_impact(conn, tid0, nm)
            st.warning(f"{nm} 將改為離職：進行中案件 {len(imp['進行中案件'])} 件、待核准報價 {imp['待核准報價']}、"
                       f"未結交辦 {imp['未結交辦']}。" + ("建議先到「已開通」交接案件。" if imp["進行中案件"] else ""))
    if saved:
        if removed and not sure:
            st.error("有人會改為離職，請先勾選「我已確認上方列出的離職影響」再儲存。")
            return
        people = [{"name": r.get("姓名"), "role": r.get("職務"), "email": r.get("信箱")} for r in recs]
        try:
            for sid, nm in renames.items():          # 先在資料庫改名，再寫設定檔（設定檔以姓名比對）
                AO.rename_staff(conn, tid0, sid, nm, _admin_actor()["name"])
            T.update_tenant(code, {"name": name, "industry": t["industry"] if n_cases else industry,
                                   "email_domain": domain}, people, industries, cfg_dir, n_cases)
            for sid in renames:
                warn = save_staff(conn, sid)
                if warn:
                    st.session_state["admin_sync_warn"] = warn
            done("修改試用公司", name=name, renamed=len(renames), removed=removed)
        except (ValueError, CaseError) as e:
            st.error(f"沒有儲存：{e}")

    with st.expander("停用這家公司"):
        st.warning(f"停用後 {t['name']} 會從試用名單移除，員工無法登入。資料庫裡的 {n_cases} 件案件與紀錄都會保留；"
                   "之後用相同客戶代碼重新新增即可恢復。停用時會自動關閉週報同步。")
        if tid0:
            imp = AO.tenant_impact(conn, tid0)
            st.dataframe(pd.DataFrame([{"項目": k, "數量": v} for k, v in imp.items()]), hide_index=True, width="stretch")
        sure = st.checkbox(f"我確定要停用 {t['name']}（{code}）", key=f"sure_{code}")
        if st.button("停用", disabled=not sure, key=f"remove_{code}"):
            try:
                T.remove_tenant(code, industries, cfg_dir)
                AO.set_sheets_sync(conn, code, False, _admin_actor()["name"])
                done("停用試用公司", cases_kept=n_cases)
            except ValueError as e:
                st.error(f"沒有停用：{e}")


def _act(action, conn=None, staff_id=None) -> None:
    try:
        action()
    except CaseError as e:
        st.error(str(e))
    else:
        if staff_id is not None:          # 帳號變動同步到 Supabase，否則 App 重啟時會被雲端舊資料蓋回
            warn = save_staff(conn, staff_id)
            if warn:
                st.session_state["admin_sync_warn"] = warn
        st.rerun()
