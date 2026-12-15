"""AI 分析的共用畫面：按鈕 → 先顯示程式整理的事實與缺項，再顯示 AI 草稿（ai_insights）。"""
from __future__ import annotations

from typing import Callable

import streamlit as st

from . import ai_insights as AI
from .autoassign import safe_text
from .cases import CaseError


def _key():
    from .runtime import secret
    from .ai_extract import DEFAULT_MODEL
    return secret("GEMINI_API_KEY") or "", secret("GEMINI_MODEL") or DEFAULT_MODEL


def panel(conn, tid: int, actor: str, key: str, features: list[tuple[str, Callable[[], dict]]], title: str = "AI 分析"):
    """features：[(功能名稱, 產生事實的函式)]。結果存在 session，換頁回來仍看得到。"""
    api, model = _key()
    with st.expander(title, icon=":material/auto_awesome:"):
        st.caption("先由系統整理事實（數字可追溯），資料不足會列出缺項；有設定 AI 金鑰才會產生建議草稿。"
                   "AI 只提供建議，不會修改資料或寄出任何東西。" + ("" if api else "　目前未設定 GEMINI_API_KEY。"))
        cols = st.columns(len(features))
        for col, (name, facts_fn) in zip(cols, features):
            if col.button(name, key=f"{key}_{name}", width="stretch"):
                try:
                    with st.spinner(f"{name}中…"):
                        st.session_state[f"{key}_res"] = (name, AI.run(conn, tid, actor, name, facts_fn(), api, model))
                except CaseError as e:
                    st.error(str(e))
                except Exception as e:  # noqa: BLE001
                    st.error(f"{name}失敗：{type(e).__name__}")
        res = st.session_state.get(f"{key}_res")
        if res:
            name, r = res
            st.markdown(f"**{name}**　:gray[{r['狀態']}]")
            if r["缺項"]:
                st.warning("缺項：" + "；".join(r["缺項"]))
            if r["草稿"]:
                with st.container(border=True):
                    st.markdown(safe_text(r["草稿"]).replace("\n", "  \n"))
            with st.popover("查看系統整理的事實"):
                st.json(r["事實"], expanded=1)
