

def test_call_gemini_falls_back_on_404(monkeypatch):
    import io
    import urllib.error
    import urllib.request
    from casemgr import ai_extract as AX
    AX._working.clear()
    seen = []

    def fake(req, timeout=0):
        seen.append(req.full_url.split("/models/")[1].split(":")[0])
        if seen[-1] == "old-model":
            raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(b""))
        body = b'{"candidates":[{"content":{"parts":[{"text":"ok"}]}}]}'

        class R(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False
        return R(body)
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    assert AX.call_gemini("hi", "k", "old-model", as_json=False) == "ok"
    assert seen == ["old-model", AX.FALLBACK_MODELS[0]]
    seen.clear()
    AX.call_gemini("hi", "k", "old-model", as_json=False)
    assert seen == [AX.FALLBACK_MODELS[0]]       # 記住可用的模型
