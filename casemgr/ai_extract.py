"""AI 擷取建議值（Gemini）：只產生候選值，仍由業務在「需求確認與補件」逐欄確認。

防護：
- 送出前遮罩信箱與電話；AI 看不到個資，也不會把個資寫進原句。
- 每個候選值都要附「原句」，且原句必須逐字出現在（遮罩後的）來源內文，否則丟掉，避免 AI 編造。
- 值要符合欄位型別與選項（同人工確認的檢查），不符就丟掉。
- 候選值標記為 AI（candidates.extractor），畫面會註明「AI 建議」；不會自動確認、也不會改來源優先順序。
- 金鑰放 Streamlit Secrets 的 GEMINI_API_KEY；沒設定時整個功能不顯示。
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from datetime import date
from typing import Callable, Optional

from .cases import CaseError, _validate_value, add_candidate, get_case, get_tenant, log_event
from .config import Config

EVENT_KIND = "AI擷取"
DEFAULT_MODEL = "gemini-3.8-flash"
# 指定的模型回 404（停用或新專案不開放舊模型）時依序改用；用成功的會記住，之後直接用
FALLBACK_MODELS = ("gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash")
_working: dict[str, str] = {}
_no_thinking_cfg: set[str] = set()


def _fast_thinking(model: str) -> dict:
    """擷取與草稿不需要長推理：Gemini 3 系列用低思考等級，2.5 系列關掉思考預算，回應快很多。"""
    if model.startswith("gemini-2.5"):
        return {"thinkingBudget": 0}
    return {"thinkingLevel": "low"}
MAX_BODY = 12000
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<!\d)(?:\+?886[-\s]?|0)\d(?:[-\s]?\d){7,9}(?!\d)")
_WS = re.compile(r"\s+")


_NATID = re.compile(r"(?<![A-Za-z0-9])[A-Z][12489]\d{8}(?!\d)")                  # 身分證／居留證
_TAXID = re.compile(r"(統一編號|統編)([:：\s]*)\d{8}(?!\d)")
_CARD = re.compile(r"(?<!\d)\d{4}[-\s]\d{4}[-\s]\d{4}[-\s]\d{2,4}(?!\d)")          # 信用卡號（有分隔）
_ACCT = re.compile(r"(帳號|帳戶|卡號)([:：\s]*)[\d-]{8,20}")


def mask(text: str) -> str:
    """送進 AI 前遮蔽個資：信箱、電話、身分證字號、統編、卡號與帳號；金額與需求內容保留供擷取。"""
    t = _EMAIL.sub("[信箱]", text or "")
    t = _ACCT.sub(r"\1\2[帳號]", t)
    t = _CARD.sub("[卡號]", t)
    t = _TAXID.sub(r"\1\2[統編]", t)
    t = _NATID.sub("[身分證]", t)
    return _PHONE.sub("[電話]", t)


def _norm(s: str) -> str:
    return _WS.sub("", s or "")


def build_prompt(fields, body: str) -> str:
    spec = []
    for f in fields:
        line = f"- {f.code}｜{f.label}｜型別 {f.type}"
        if f.options:
            line += f"｜選項只能是：{'、'.join(f.options)}"
        if f.unit:
            line += f"｜單位 {f.unit}"
        spec.append(line)
    return ("你是業務助理，從客戶來信、逐字稿或業務筆記擷取報價需求。只擷取內文明確提到的資訊，沒提到就不要回傳該欄位，"
            "不要推測。每個值都要附 quote：從內文逐字複製、能證明這個值的一句話（不可改寫）。"
            "數字欄位回傳純數字；日期回傳 YYYY-MM-DD；是否欄位回傳 true/false；多選回傳陣列；"
            "說法是「大約、左右、上下」時 approximate=true。\n\n欄位：\n" + "\n".join(spec)
            + "\n\n內文：\n<<<\n" + body + "\n>>>")


def _schema() -> dict:
    return {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "field": {"type": "STRING"}, "value_json": {"type": "STRING", "description": "值的 JSON 編碼"},
        "quote": {"type": "STRING"}, "approximate": {"type": "BOOLEAN"}},
        "required": ["field", "value_json", "quote"]}}


def call_gemini(prompt: str, api_key: str, model: str = DEFAULT_MODEL, timeout: int = 60,
                schema: Optional[dict] = None, extra_parts: Optional[list] = None, as_json: bool = True,
                thinking: Optional[dict] = None):
    """呼叫 Gemini。預設回傳依 schema 解析的 JSON；as_json=False 回傳純文字。"""
    config = {"temperature": 0}
    if thinking:
        config["thinkingConfig"] = thinking
    if as_json:
        config.update(responseMimeType="application/json", responseSchema=schema or _schema())
    contents = [{"role": "user", "parts": [{"text": prompt}] + list(extra_parts or [])}]
    first = _working.get(model, model)
    tried, data = [], None
    for m in dict.fromkeys([first, model, *FALLBACK_MODELS]):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
        cfg_m = dict(config)
        if "thinkingConfig" not in cfg_m and m not in _no_thinking_cfg:
            cfg_m["thinkingConfig"] = _fast_thinking(m)
        payload = json.dumps({"contents": contents, "generationConfig": cfg_m}).encode()
        req = urllib.request.Request(url, payload, method="POST",
                                     headers={"Content-Type": "application/json", "x-goog-api-key": api_key})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read())
            _working[model] = m
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                tried.append(m)
                continue
            if e.code == 400 and "thinkingConfig" in cfg_m and m not in _no_thinking_cfg:
                _no_thinking_cfg.add(m)          # 這個模型不吃思考設定：拿掉再送一次
                return call_gemini(prompt, api_key, model, timeout, schema, extra_parts, as_json, thinking)
            raise CaseError(f"AI 服務回應錯誤 {e.code}（模型 {m}；請檢查 GEMINI_API_KEY 與用量）") from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise CaseError(f"連不到 AI 服務：{type(e).__name__}") from None
    if data is None:
        raise CaseError("找不到可用的 Gemini 模型（試過 " + "、".join(tried) + "）。"
                        "請在 Secrets 設定 GEMINI_MODEL 為 AI Studio 列出的模型名稱") from None
    try:
        text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        if not as_json:
            return text
        items = json.loads(text)
    except (KeyError, IndexError, ValueError):
        raise CaseError("AI 回傳格式無法解讀，這次沒有新增任何內容") from None
    if schema is None:
        return items if isinstance(items, list) else []
    return items


def vet(fields, items: list[dict], masked_body: str) -> tuple[list[dict], list[str]]:
    """逐筆檢查 AI 回傳：欄位存在、型別正確、原句逐字出現在內文。回傳（通過的, 丟掉的原因）。"""
    by_code = {f.code: f for f in fields}
    body = _norm(masked_body)
    ok, dropped = [], []
    for it in items:
        f = by_code.get(str(it.get("field", "")))
        quote = str(it.get("quote") or "").strip()
        if f is None:
            dropped.append(f"未知欄位 {it.get('field')}")
            continue
        try:
            value = json.loads(it.get("value_json", "null"))
        except (TypeError, ValueError):
            dropped.append(f"{f.label}：值不是合法 JSON")
            continue
        if value in (None, "", []):
            continue
        if not quote or _norm(quote) not in body:
            dropped.append(f"{f.label}：原句不在內文中")
            continue
        try:
            _validate_value(f, value)
        except CaseError as e:
            dropped.append(str(e))
            continue
        from .controls import negation_conflict
        if negation_conflict(f, value, quote):          # 「不含維護」被讀成「含維護」：丟回人工判讀
            dropped.append(f"{f.label}：原句含否定詞（{quote[:40]}），可能讀反，請人工判讀")
            continue
        ok.append({"field": f.code, "value": value, "quote": quote[:300], "approximate": bool(it.get("approximate"))})
    return ok, dropped


def processed_sources(conn, tenant_id: int, case_id: int) -> set[int]:
    return {json.loads(r["detail"]).get("source_id") for r in conn.execute(
        "SELECT detail FROM events WHERE tenant_id=? AND case_id=? AND kind=?", (tenant_id, case_id, EVENT_KIND))}


def extract_case(conn, cfg: Config, tenant_id: int, case_id: int, actor: str, api_key: str,
                 model: str = DEFAULT_MODEL, caller: Optional[Callable[[str], list]] = None,
                 redo: bool = False, progress: Optional[Callable[[int, int, float], None]] = None) -> dict:
    """對本案還沒跑過 AI 的來源擷取建議值。回傳 {"來源數", "新增", "丟掉", "耗時", "最慢", "模型"}。
    progress(完成數, 總數, 該份秒數) 在每份來源回來時呼叫（主執行緒）。"""
    get_case(conn, tenant_id, case_id)
    fields = cfg.all_fields(get_tenant(conn, tenant_id)["industry"])
    done = set() if redo else processed_sources(conn, tenant_id, case_id)
    caller = caller or (lambda p: call_gemini(p, api_key, model))
    out = {"來源數": 0, "新增": 0, "丟掉": []}
    rows = conn.execute("SELECT * FROM sources WHERE tenant_id=? AND case_id=? AND duplicate_of IS NULL"
                        " AND COALESCE(suspicious,0)=0 ORDER BY received_on, id", (tenant_id, case_id)).fetchall()
    rows = [s for s in rows if s["id"] not in done and (s["body"] or "").strip()]
    bodies = {s["id"]: mask(s["body"])[:MAX_BODY] for s in rows}
    # 各來源同時送 AI（最多 4 個並行），結果再依序寫入資料庫
    import time
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def timed(prompt):
        t = time.monotonic()
        res = caller(prompt)
        return res, time.monotonic() - t

    t0, slowest = time.monotonic(), 0.0
    with ThreadPoolExecutor(max_workers=min(4, len(rows) or 1)) as ex:
        futures = {s["id"]: ex.submit(timed, build_prompt(fields, bodies[s["id"]])) for s in rows}
        for i, f in enumerate(as_completed(futures.values()), 1):
            try:
                secs = f.result()[1]
            except Exception:  # noqa: BLE001  錯誤留到下面依序處理
                secs = 0.0
            slowest = max(slowest, secs)
            if progress:
                progress(i, len(rows), secs)
    out["耗時"], out["最慢"] = round(time.monotonic() - t0, 1), round(slowest, 1)
    out["模型"] = _working.get(model, model)
    for s in rows:
        body = bodies[s["id"]]
        ok, dropped = vet(fields, futures[s["id"]].result()[0], body)
        have = {(r["field"], r["value"]) for r in conn.execute(
            "SELECT field, value FROM candidates WHERE source_id=?", (s["id"],))}
        added = 0
        for c in ok:
            key = (c["field"], json.dumps(c["value"], ensure_ascii=False))
            if key in have:
                continue
            cid = add_candidate(conn, tenant_id, case_id, s["id"], c["field"], c["value"],
                                date.fromisoformat(s["received_on"]), c["quote"], c["approximate"])
            conn.execute("UPDATE candidates SET extractor='AI' WHERE id=?", (cid,))
            added += 1
        log_event(conn, tenant_id, case_id, EVENT_KIND, actor, source_id=s["id"], model=model, added=added,
                  dropped=len(dropped))
        conn.commit()
        out["來源數"] += 1
        out["新增"] += added
        out["丟掉"] += [f"{s['ref'] or s['kind']}：{d}" for d in dropped]
    return out
