"""第五批（二）：各角色 AI 分析——先整理事實與缺項，資料不足不呼叫 AI；AI 用量、估算費用與月額度。"""
from datetime import timedelta

import pytest

from casemgr import admin_ops as AO
from casemgr import ai_insights as AI
from casemgr import ai_quota as AQ
from casemgr import cases as C
from test_round4 import CFG, TODAY, approve_all, conn, nixi, proposal, quote  # noqa: F401


class Fake:
    def __init__(self):
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return "【判斷】待確認"


def test_budget_analysis_lists_gaps_without_calling_ai(conn):
    tid, cid = proposal(conn, "沒有預算", budget=None)
    f = AI.budget_facts(conn, CFG, tid, cid)
    assert any("客戶預算" in g for g in f["缺項"])
    fake = Fake()
    r = AI.run(conn, tid, "業務B", "預算分析", f, "", "m", fake)
    assert r["草稿"] == "" and "資料不足" in r["狀態"] and not fake.prompts


def test_budget_and_plan_and_deal_facts_feed_ai(conn):
    tid, cid = proposal(conn, "有預算")
    qid = quote(conn, tid, cid, 60000)
    f = AI.budget_facts(conn, CFG, tid, cid)
    assert f["預算（未稅）"] == 75000 and f["最新報價"]["版本"] == "v1" and "倍數" in f["預算對照"]
    fake = Fake()
    r = AI.run(conn, tid, "業務B", "預算分析", f, "", "m", fake)
    assert r["草稿"].startswith("【判斷】") and "不可表示已核准" in fake.prompts[0] and "75000" in fake.prompts[0]
    p = AI.plan_facts(conn, CFG, tid, cid)
    assert p["成本合計"] == 60000 and p["達標準毛利的未稅價"] and not p["缺項"]
    approve_all(conn, tid, qid)
    d = AI.deal_facts(conn, CFG, tid, cid, TODAY)
    assert d["機率依據"] and "已核准" in d["下一步"] and d["缺項"]      # 沒有聯絡紀錄 → 列缺項
    assert "資料不足" in AI.run(conn, tid, "業務B", "成交建議", d, "", "m", fake)["狀態"]
    ev = [r[0] for r in conn.execute("SELECT detail FROM events WHERE kind='AI使用'")]
    assert len(ev) == 1 and "預算分析" in ev[0]                         # 只有真的呼叫才扣額度


def test_manager_and_gm_facts(conn):
    tid, cid = proposal(conn, "主管分析")
    assert AI.margin_facts(conn, CFG, tid, cid)["缺項"]
    quote(conn, tid, cid, 50000)
    m = AI.margin_facts(conn, CFG, tid, cid)
    assert m["成本"] == 50000 and m["品項占比"][0]["占成本%"] == 100.0 and not m["缺項"]
    t = AI.team_facts(conn, CFG, tid, TODAY)
    assert t["工作量"] and any(r["案號"] for r in t["久未跟進（≥14 天）"])
    fc = AI.forecast_facts(conn, CFG, tid, TODAY)
    assert "無法比對" in fc["歷史預測對照"] and fc["情境"]
    assert AI.lost_facts(conn, tid, TODAY)["缺項"]
    C.advance_stage(conn, CFG, tid, cid, "未成交", "業務B", "預算不足")
    lf = AI.lost_facts(conn, tid, TODAY + timedelta(days=1))
    assert lf["原因統計"] == {"預算不足": 1}
    assert AI.decision_facts(conn, tid, TODAY)["缺項"]
    with pytest.raises(ValueError):
        AI.run(conn, tid, "x", "不存在", {}, "", "m", Fake())


def test_no_key_returns_facts_only(conn):
    tid, cid = proposal(conn, "無金鑰")
    quote(conn, tid, cid)
    r = AI.run(conn, tid, "業務B", "毛利分析", AI.margin_facts(conn, CFG, tid, cid), "", "m")
    assert r["草稿"] == "" and "未設定" in r["狀態"] and r["事實"]["成本"] > 0


def test_ai_usage_cost_and_monthly_limit(conn, monkeypatch):
    monkeypatch.setenv("AI_COST_PER_CALL", "0.5")
    tid = nixi(conn)
    AO.set_ai_limit(conn, tid, 2, "管理者")
    AQ.take(conn, tid, "業務B", "AI 預算分析")
    row = next(r for r in AO.ai_usage(conn) if r["tenant_id"] == tid)
    assert row["本月次數"] == 1 and row["本月估算費用（NT$）"] == 0.5 and row["月額度"] == 2 and row["狀態"] == "正常"
    AQ.take(conn, tid, "業務B", "AI 預算分析")
    assert next(r for r in AO.ai_usage(conn) if r["tenant_id"] == tid)["狀態"] == "接近上限"
    with pytest.raises(C.CaseError):
        AQ.take(conn, tid, "主管B", "AI 毛利分析")
    with pytest.raises(C.CaseError):
        AO.set_ai_limit(conn, tid, -1, "管理者")
