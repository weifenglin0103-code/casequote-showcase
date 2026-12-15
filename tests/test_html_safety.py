"""直接插入 HTML 的地方要列管：新增 unsafe_allow_html／st.html 時，這個測試會提醒重新檢查跳脫。"""
import re
from pathlib import Path

from casemgr.autoassign import safe_text

ROOT = Path(__file__).resolve().parents[1] / "casemgr"
# 已檢查過的位置：靜態樣式、page_heading（html.escape）、摘要標題與加購品項（safe_text）；
# workhub_ui.py 三處皆為固定的 CSS（固定表頭、投影模式）與留白，不含任何使用者資料
REVIEWED = {("login_page.py", 2), ("ui.py", 2), ("workspace.py", 3), ("workhub_ui.py", 3)}


def test_raw_html_sites_are_reviewed():
    found = set()
    for f in ROOT.glob("*.py"):
        n = len(re.findall(r"unsafe_allow_html=True|st\.html\(", f.read_text(encoding="utf-8")))
        if n:
            found.add((f.name, n))
    assert found == REVIEWED, f"直接插入 HTML 的位置有變動，請檢查跳脫後更新清單：{sorted(found)}"


def test_safe_text_strips_html():
    out = safe_text("<img src=x onerror=alert(1)><script>alert(1)</script>")
    assert "<" not in out and ">" not in out
