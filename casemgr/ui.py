"""Shared visual styles for the Streamlit workspace."""

from html import escape

import streamlit as st


_STYLES = """
<style>
:root {
    --workspace-ink: #18283b;
    --workspace-muted: #516477;
    --workspace-navy: #11263d;
    --workspace-teal: #08756d;
    --workspace-line: #d7e1eb;
    --workspace-surface: #fff;
    --workspace-bg: #f4f7fb;
    --workspace-glow: #e9f5f3;
    --workspace-sidebar: #fbfdff;
    --workspace-hover: #edf4f8;
    --workspace-nav-bg: #deeeec;
    --workspace-nav-border: #adcfca;
    --workspace-nav-ink: #095e58;
    --workspace-nav-hover: #cce5e1;
}

[data-testid="stAppViewContainer"] {
    background: radial-gradient(ellipse at 86% 0%, var(--workspace-glow) 0, transparent 36%), var(--workspace-bg);
}

[data-testid="stMainBlockContainer"] {
    max-width: 89rem;
    padding-top: clamp(2.75rem, 5vw, 4.25rem);
    padding-inline: clamp(1rem, 4vw, 3.25rem);
    padding-bottom: 3.5rem;
}

[data-testid="stSidebar"] {
    background: var(--workspace-sidebar);
    border-right: 1px solid var(--workspace-line);
}

[data-testid="stSidebarUserContent"] {
    padding: 1.1rem 1rem 1.5rem;
}

[data-testid="stSidebar"] [class*="st-key-nav_"] button {
    min-height: 2.25rem;
    justify-content: flex-start;
    text-align: left;
    padding: .25rem .65rem;
}

/* 按鈕裡面還包一層置中的 div，要一起靠左，才會跟分類標題對齊 */
[data-testid="stSidebar"] [class*="st-key-nav_"] button > div,
[data-testid="stSidebar"] [class*="st-key-note_"] button > div,
[data-testid="stSidebar"] [class*="st-key-hit_"] button > div {
    justify-content: flex-start;
    width: 100%;
}

[data-testid="stSidebar"] [class*="st-key-nav_"] button[kind="tertiary"]:hover {
    background: var(--workspace-hover);
    color: var(--workspace-ink);
}

[data-testid="stSidebar"] [class*="st-key-nav_"] button[kind="primary"] {
    background: var(--workspace-nav-bg);
    border-color: var(--workspace-nav-border);
    color: var(--workspace-nav-ink);
    font-weight: 700;
}

[data-testid="stSidebar"] [class*="st-key-nav_"] button[kind="primary"]:hover {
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
    border-radius: .85rem;
}

[data-testid="stForm"],
[data-testid="stExpander"] details {
    box-shadow: 0 2px 5px rgba(17, 38, 61, .04);
}

[data-testid="stMetric"] {
    background: var(--workspace-surface);
    border: 1px solid var(--workspace-line);
    border-radius: .85rem;
    padding: .95rem 1.1rem;
    min-height: 5.5rem;
}

[data-testid="stMetricLabel"] {
    color: var(--workspace-muted);
    font-weight: 600;
}

[data-testid="stMetricValue"] {
    color: var(--workspace-ink);
    font-size: clamp(1.35rem, 2.7vw, 2rem);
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
    background: linear-gradient(112deg, #11263d, #123950 72%, #144d53);
    color: #fff;
    border: 1px solid #234357;
    border-radius: 1rem;
    box-shadow: 0 10px 24px rgba(17, 38, 61, .10);
    padding: clamp(1.3rem, 4vw, 2.2rem) clamp(1.2rem, 4vw, 2.5rem);
    margin: 0 0 .5rem;
}

.workspace-page-heading::after {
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

@media (max-width: 640px) {
    [data-testid="stMainBlockContainer"] {
        padding-inline: .9rem;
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
    --workspace-ink: #e6edf5;
    --workspace-muted: #9fb1c3;
    --workspace-teal: #2bb3a5;
    --workspace-line: #2a3a4d;
    --workspace-surface: #16202d;
    --workspace-bg: #0f1722;
    --workspace-glow: #13302e;
    --workspace-sidebar: #121b27;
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
    """執行一小段頁面 JavaScript。新版用 st.html(unsafe_allow_javascript=True)（不建 iframe）；
    舊版 Streamlit 沒有這個參數時才退回已過時的 components.html。"""
    try:
        # 加一個隱藏元素：只有 <script>／<style> 的內容會被放到事件容器，腳本不會執行
        st.html('<span hidden aria-hidden="true"></span>' + script_html, unsafe_allow_javascript=True)
    except TypeError:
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
