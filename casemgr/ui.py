"""Shared visual styles for the Streamlit workspace."""

from html import escape

import streamlit as st


_STYLES = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Noto+Sans+TC:wght@400;500;700&display=swap');
:root {
    /* 狀態色（文字＋圖示一起用，不只靠顏色） */
    --cq-ok: #147348;
    --cq-pending: #995109;
    --cq-danger: #B42318;
    --cq-action-blue: #2563EB;
    --workspace-ink: #18283b;
    --workspace-muted: #516477;
    --workspace-navy: #11263d;
    --workspace-teal: #08756d;
    --workspace-line: #d7e1eb;
    --workspace-surface: #fff;
    --workspace-bg: #f4f7fb;
    --workspace-glow: #e9f5f3;
    --workspace-sidebar: #0f2038;
    --workspace-hover: rgba(255, 255, 255, .08);
    --workspace-nav-bg: rgba(94, 211, 196, .16);
    --workspace-nav-border: rgba(94, 211, 196, .45);
    --workspace-nav-ink: #ffffff;
    --workspace-nav-hover: rgba(94, 211, 196, .24);
    --workspace-sidebar-ink: #c9d6e3;
}

[data-testid="stAppViewContainer"] {
    background: var(--workspace-bg);      /* 減少裝飾性漸層 */
}

[data-testid="stMain"] {
    animation: cq-fade 170ms ease-out;
}

@keyframes cq-fade {
    from { opacity: .4; }
    to { opacity: 1; }
}

[data-testid="stMainBlockContainer"] {
    max-width: 89rem;
    padding-top: clamp(2.75rem, 5vw, 4.25rem);
    padding-inline: clamp(1rem, 4vw, 3.25rem);
    padding-bottom: 3.5rem;
}

[data-testid="stSidebar"] {
    background: var(--workspace-sidebar);
    border-right: 1px solid rgba(255, 255, 255, .06);
}

/* 側欄展開 240px（收合由 Streamlit 處理） */
[data-testid="stSidebar"][aria-expanded="true"] {
    min-width: 240px;
    max-width: 240px;
}

[data-testid="stSidebar"] [class*="st-key-nav_"] button[kind="tertiary"],
[data-testid="stSidebar"] [class*="st-key-anav_"] button[kind="tertiary"] {
    color: var(--workspace-sidebar-ink);
}

[data-testid="stSidebarUserContent"] {
    padding: 1.1rem 1rem 1.5rem;
}

[data-testid="stSidebar"] :is([class*="st-key-nav_"], [class*="st-key-anav_"]) button {
    min-height: 2.25rem;
    justify-content: flex-start;
    text-align: left;
    padding: .25rem .65rem;
}

/* 按鈕裡面還包一層置中的 div，要一起靠左，才會跟分類標題對齊 */
[data-testid="stSidebar"] [class*="st-key-nav_"] button > div,
[data-testid="stSidebar"] [class*="st-key-anav_"] button > div,
[data-testid="stSidebar"] [class*="st-key-note_"] button > div,
[data-testid="stSidebar"] [class*="st-key-hit_"] button > div {
    justify-content: flex-start;
    width: 100%;
}

[data-testid="stSidebar"] :is([class*="st-key-nav_"], [class*="st-key-anav_"]) button[kind="tertiary"]:hover {
    background: var(--workspace-hover);
    color: #ffffff;
}

[data-testid="stSidebar"] :is([class*="st-key-nav_"], [class*="st-key-anav_"]) button[kind="primary"] {
    background: var(--workspace-nav-bg);
    border-color: var(--workspace-nav-border);
    color: var(--workspace-nav-ink);
    font-weight: 700;
}

[data-testid="stSidebar"] :is([class*="st-key-nav_"], [class*="st-key-anav_"]) button[kind="primary"]:hover {
    background: var(--workspace-nav-hover);
}

[data-testid="stHeader"] {
    background: var(--workspace-header, rgba(244, 247, 251, .94));
    border-bottom: 1px solid var(--workspace-line);
}

[data-testid="stForm"],
[data-testid="stVerticalBlockBorderWrapper"],
[data-testid="stExpander"] details {
    background: var(--workspace-surface);
    border-color: var(--workspace-line);
    border-radius: 14px;
}

[data-testid="stForm"],
[data-testid="stExpander"] details {
    box-shadow: 0 2px 5px rgba(17, 38, 61, .04);
}

[data-testid="stMetric"] {
    background: var(--workspace-surface);
    border: 1px solid var(--workspace-line);
    border-radius: 14px;
    padding: 20px;
    min-height: 5.5rem;
    transition: transform 150ms ease, box-shadow 150ms ease;
}

[data-testid="stMetric"]:hover {          /* 卡片輕微上浮 */
    transform: translateY(-2px);
    box-shadow: 0 6px 16px rgba(17, 38, 61, .08);
}

[data-testid="stMetricValue"] > div {      /* 長字（例如「未設定目標」）換行，不截斷 */
    white-space: normal;
    overflow-wrap: anywhere;
    line-height: 1.2;
}

[data-testid="stMetricLabel"] {
    color: var(--workspace-muted);
    font-weight: 600;
}

[data-testid="stMetricValue"] {
    color: var(--workspace-ink);
    font-size: clamp(1.4rem, 2.7vw, 32px);
    font-weight: 680;
    font-variant-numeric: tabular-nums;
}

[data-testid="stDataFrame"] {
    border-radius: .75rem;
}

:is([data-testid="stButton"], [data-testid="stDownloadButton"], [data-testid="stFormSubmitButton"]) button {
    min-height: 2.55rem;
    border-radius: .6rem;
    font-weight: 620;
}

:is(button, a, input, select, textarea):focus-visible {
    outline: 2px solid var(--workspace-teal);
    outline-offset: 2px;
}

.workspace-page-heading {
    position: relative;
    isolation: isolate;
    overflow: hidden;
    background: #0f2038;
    color: #fff;
    border: 1px solid #234357;
    border-radius: 1rem;
    box-shadow: 0 10px 24px rgba(17, 38, 61, .10);
    padding: clamp(1.3rem, 4vw, 2.2rem) clamp(1.2rem, 4vw, 2.5rem);
    margin: 0 0 .5rem;
}

.workspace-page-heading::after {
    display: none;            /* 減少裝飾性圖形 */
    content: "";
    position: absolute;
    z-index: -1;
    width: 22rem;
    height: 22rem;
    right: -4rem;
    top: -12rem;
    border: 1px solid rgba(184, 237, 229, .19);
    border-radius: 50%;
    box-shadow: 0 0 0 1.6rem rgba(184, 237, 229, .06),
                0 0 0 3.3rem rgba(184, 237, 229, .05);
    pointer-events: none;
}

.workspace-page-heading .workspace-page-section {
    display: block;
    color: #aee7db;
    font-size: .82rem;
    font-weight: 660;
    letter-spacing: .09em;
    margin-bottom: .45rem;
}

.workspace-page-heading h1 {
    color: inherit;
    margin: 0;
    padding: 0;
    font-size: clamp(1.55rem, 4vw, 2.5rem);
    line-height: 1.25;
    font-weight: 720;
}

.workspace-page-heading p {
    max-width: 45rem;
    margin: .65rem 0 0;
    color: #e2edf4;
    font-size: .98rem;
    line-height: 1.6;
}

/* 後台：主要操作用藍色（#2563EB），與前台湖水綠區分 */
.st-key-auth_console :is([data-testid="stButton"], [data-testid="stFormSubmitButton"]) button[kind="primary"] {
    background: var(--cq-action-blue);
    border-color: var(--cq-action-blue);
}

@media (prefers-reduced-motion: reduce) {
    *, *::before, *::after {
        animation: none !important;
        transition: none !important;
    }
}

@media (max-width: 640px) {
    [data-testid="stMainBlockContainer"] {
        padding-inline: .9rem;
        overflow-x: hidden;       /* 手機不出現整頁水平捲動 */
    }

    /* 觸控按鈕至少 44px 高 */
    :is([data-testid="stButton"], [data-testid="stDownloadButton"], [data-testid="stFormSubmitButton"]) button {
        min-height: 44px;
    }

    /* 指標卡兩欄 */
    [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] [data-testid="stMetric"]) {
        flex-wrap: wrap;
        gap: .6rem;
    }

    [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] [data-testid="stMetric"]) > [data-testid="stColumn"] {
        flex: 1 1 calc(50% - .6rem) !important;
        min-width: calc(50% - .6rem) !important;
    }

    .workspace-page-heading::after {
        right: -13rem;
    }

    [data-testid="stMetric"] {
        min-height: auto;
        padding: .75rem .85rem;
    }

    [data-testid="stMetricLabel"] p {
        white-space: normal;
        overflow-wrap: anywhere;
    }
}
</style>
"""


# 深色模式：使用者在右上角「⋮ → Settings → Theme」切換（或跟隨系統），這裡依目前主題換一組顏色變數。
# 一律載入：瀏覽器端偵測到深色主題時在 <html> 加上 data-cq-theme="dark"，切換主題不必重新整理。
_DARK = """
<style>
html[data-cq-theme="dark"] {
    /* 深色規格：背景 #0B1220、側欄 #080F1C、卡片 #162235、文字 #F1F5F9、次文字 #94A3B8、邊框 #334155、按鈕 #3B82F6 */
    --workspace-ink: #f1f5f9;
    --workspace-muted: #94a3b8;
    --workspace-teal: #2bb3a5;
    --workspace-line: #334155;
    --workspace-surface: #162235;
    --workspace-bg: #0b1220;
    --workspace-glow: #13302e;
    --workspace-sidebar: #080f1c;
    --cq-action-blue: #3b82f6;
    --workspace-hover: #1d2a3a;
    --workspace-nav-bg: #12423e;
    --workspace-nav-border: #1f6b63;
    --workspace-nav-ink: #8fe3d6;
    --workspace-nav-hover: #165049;
    --workspace-header: rgba(15, 23, 34, .94);
}
</style>
"""


def is_dark() -> bool:
    try:
        return getattr(st.context.theme, "type", None) == "dark"
    except Exception:  # noqa: BLE001  舊版 Streamlit 或測試環境沒有主題資訊
        return False


_THEME_WATCH = r"""
<script>
(function () {
  // 依 Streamlit 主題的實際背景色判斷深淺，標在頁面 <html> 上；每秒檢查一次，切換主題立即生效。
  // st.html 直接在 App 頁面執行（不在 iframe 裡）；舊版 Streamlit 退回 iframe 時用 parent
  var win = (window.frameElement && window.parent) ? window.parent : window;
  var doc = win.document;
  function lum(rgb) {
    var m = (rgb || "").match(/\d+(\.\d+)?/g);
    if (!m) return 1;
    return (0.2126 * m[0] + 0.7152 * m[1] + 0.0722 * m[2]) / 255;
  }
  function check() {
    var app = doc.querySelector(".stApp") || doc.body;
    var dark = lum(getComputedStyle(app).backgroundColor) < 0.5;
    var html = doc.documentElement;
    if ((html.getAttribute("data-cq-theme") === "dark") !== dark) {
      html.setAttribute("data-cq-theme", dark ? "dark" : "light");
    }
  }
  check();
  // 每次重新執行都換成新的檢查（舊的 iframe 會被移除）
  if (win.__cqThemeWatch) { win.clearInterval(win.__cqThemeWatch); }
  win.__cqThemeWatch = win.setInterval(check, 1000);
})();
</script>
"""


def apply_styles() -> None:
    """Apply the shared design to the entire Streamlit page."""
    st.html(_STYLES + _DARK)
    run_js(_THEME_WATCH)


def run_js(script_html: str) -> None:
    """在一個看不見的 iframe 裡執行一小段 JavaScript（腳本透過 window.parent 操作 App 頁面）。
    新版用 st.iframe（官方建議取代 components.html）；舊版沒有 st.iframe 時才用 components.html。"""
    if hasattr(st, "iframe"):
        try:
            st.iframe(script_html, height=1)
            return
        except Exception:  # noqa: BLE001
            pass
    try:
        import streamlit.components.v1 as components
        components.html(script_html, height=0)
    except Exception:  # noqa: BLE001
        pass


def page_heading(title: str, description: str, section: str) -> None:
    """Render a consistent heading for the current workspace view."""
    st.html(f"""
    <section class="workspace-page-heading" aria-label="{escape(title)}">
        <span class="workspace-page-section">{escape(section)}</span>
        <h1>{escape(title)}</h1>
        <p>{escape(description)}</p>
    </section>
    """)
