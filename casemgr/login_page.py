"""登入、註冊與帳號開通畫面（Streamlit）。帳號規則在 casemgr/auth.py。"""
from __future__ import annotations

import re

from typing import Optional

import streamlit as st

from . import auth as A
from . import invites as I
from . import remember as R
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


def _login(conn, tenants: list[dict], register_open: bool) -> None:
    st.header("登入")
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
            _remember(conn, user, keep)
            st.session_state["user"] = user
            st.session_state.pop("admin", None)
            st.rerun()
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
                title.title("員工帳號管理")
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
    invites, requests, accounts, companies, status, admins_tab = st.tabs(
        ["邀請碼", f"待開通（{len(pending)}）", f"已開通（{len(active)}）", "公司管理", "系統狀態", "管理者"])
    with invites:
        from .invite_ui import invite_panel
        invite_panel(conn, {"admin": True, "name": _admin_actor()["name"]}, key="admin_inv")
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
    with accounts:
        if not active:
            st.info("目前沒有已開通的帳號。")
        for a in active:
            with st.container(border=True):
                details, action = st.columns([4, 1], vertical_alignment="center")
                details.text(f"{a['name']}（{a['role']}）｜{a['tenant_name']}")
                note = "" if a["active"] else "　已離職，不能登入"
                details.caption(f"帳號：{a['username']}{note}")
                if action.button("停用", key=f"rm_{a['staff_id']}_{a['username']}"):
                    _act(lambda: A.remove_account(conn, a["staff_id"]), conn, a["staff_id"])
    with companies:
        _company_admin(conn)
    with status:
        _system_status(conn)
    with admins_tab:
        _admins_panel(conn)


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
    from datetime import date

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
    st.markdown("**帳號同步**")
    st.caption("把本機有密碼、但 Supabase 帳號資料表還沒有的帳號寫上去（已在 Supabase 的不覆蓋）。App 啟動時也會自動做。")
    if st.button("把帳號寫入 Supabase", key="sb_push"):
        from . import cred_store
        from .runtime import credential_store
        try:
            n = cred_store.push_missing(get_conn(), credential_store())
            st.success(f"已寫入 {n} 個帳號。" if n else "Supabase 已有全部帳號，沒有需要寫入的。")
        except Exception as e:  # noqa: BLE001
            st.error(f"寫入失敗：{type(e).__name__}")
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
            st.success(f"連線正常：模型 {used}，回應「{out.strip()[:20]}」，耗時 {time.monotonic() - t:.1f} 秒。"
                       + ("" if used == model else f"設定的 {model} 不能用，建議把 GEMINI_MODEL 改成 {used} 或刪掉。"))
        except CaseError as e:
            st.error(str(e))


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


def _mail_admin(conn, secret) -> None:
    """寄信模式（全系統）與各公司收信信箱。帳密仍放 Secrets，這裡只調開關與參數。"""
    from . import app_settings as AS
    from .mail_fetch import mask_address
    st.markdown("**寄信模式**")
    cur = AS.mail_settings(conn).mode
    who = AS.updated(conn, "mail_mode")
    st.caption("切到「測試」需要 SMTP 與 MAIL_TEST_TO；切到「正式」需要 SMTP 與 MAIL_FROM（都在 Secrets）。"
               + (f"上次由 {who['updated_by']} 於 {who['updated_at']} UTC 修改。" if who else "目前沿用 Secrets 的 MAIL_MODE。"))
    modes = list(AS.MAIL_MODES)
    pick = st.radio("寄信模式", modes, index=modes.index(cur) if cur in modes else 0, horizontal=True,
                    format_func=AS.MAIL_MODES.__getitem__, key="mail_mode_pick")
    if pick == "live" and cur != "live":
        st.warning("正式寄出會真的寄給客戶。")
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
            if st.button("儲存", key=f"mb_save_{t['id']}"):
                try:
                    AS.set_mailbox(conn, t["id"], on, folder, int(days), int(mins), _admin_actor()["name"])
                    st.success("已儲存。")
                except CaseError as e:
                    st.error(str(e))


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
               "要讓主管週報同步到 Google 試算表，還要把客戶代碼加進 GitHub 變數 SHEETS_TENANT_CODE"
               "（公司有案件後再加，否則同步驗證會失敗）。")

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
        st.write("用範本填好公司與人員後上傳，可一次新增多家。任何一家有錯就全部不寫入。")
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
                st.dataframe(pd.DataFrame([{"客戶代碼": t["code"], "公司名稱": t["name"], "產業": t["industry"],
                                            "信箱網域": t["email_domain"],
                                            "人員": "、".join(f"{p['name']}（{p['role']}）" for p in s)}
                                           for t, s in entries]), hide_index=True, width="stretch")
                if st.button(f"確認匯入 {len(entries)} 家公司", type="primary"):
                    try:
                        _apply_new_tenants(conn, entries, industries, clear_draft=True)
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

    with st.form(f"edit_tenant_{code}", border=False):
        c1, c2 = st.columns(2)
        name = c1.text_input("公司名稱", value=t["name"])
        options = list(industries)
        industry = c2.selectbox("產業", options, index=options.index(t["industry"]) if t["industry"] in options else 0,
                                disabled=bool(n_cases),
                                help=f"已有 {n_cases} 件案件，不能更換產業" if n_cases else None)
        domain = st.text_input("信箱網域（選填）", value=t["email_domain"])
        st.markdown("**人員名單**")
        st.caption("刪掉的人會改為離職，不能再登入或核准；改名等於刪掉舊名、新增新名（舊帳號會失效）。")
        staff = st.data_editor(
            pd.DataFrame([{"姓名": p["name"], "職務": p["role"], "信箱": p["email"] or ""} for p in t["staff"]]
                         or [{"姓名": "", "職務": "業務主管", "信箱": ""}]),
            num_rows="dynamic", hide_index=True, width="stretch", key=f"edit_staff_{code}",
            column_config={"職務": st.column_config.SelectboxColumn("職務", options=list(T.ROLES), required=True)})
        saved = st.form_submit_button("儲存修改", type="primary")
    if saved:
        people = [{"name": r.get("姓名"), "role": r.get("職務"), "email": r.get("信箱")}
                  for r in staff.fillna("").to_dict("records")]
        try:
            T.update_tenant(code, {"name": name, "industry": t["industry"] if n_cases else industry,
                                   "email_domain": domain}, people, industries, cfg_dir, n_cases)
            done("修改試用公司", name=name)
        except ValueError as e:
            st.error(f"沒有儲存：{e}")

    with st.expander("停用這家公司"):
        st.warning(f"停用後 {t['name']} 會從試用名單移除，員工無法登入。資料庫裡的 {n_cases} 件案件與紀錄都會保留；"
                   "之後用相同客戶代碼重新新增即可恢復。若代碼在 GitHub 變數 SHEETS_TENANT_CODE 裡，請一併移除，"
                   "否則週報同步會失敗。")
        sure = st.checkbox(f"我確定要停用 {t['name']}（{code}）", key=f"sure_{code}")
        if st.button("停用", disabled=not sure, key=f"remove_{code}"):
            try:
                T.remove_tenant(code, industries, cfg_dir)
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
