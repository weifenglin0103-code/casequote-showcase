import base64
import json

from casemgr import supabase_check as SC


def jwt(role):
    p = base64.urlsafe_b64encode(json.dumps({"role": role}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJIUzI1NiJ9.{p}.sig"


def test_key_kinds():
    assert SC.key_kind(None) == ("未設定", False)
    assert SC.key_kind("sb_secret_abc")[1] is True
    assert SC.key_kind("sb_publishable_abc")[1] is False
    assert SC.key_kind(jwt("service_role"))[1] is True
    assert "anon" in SC.key_kind(jwt("anon"))[0] and SC.key_kind(jwt("anon"))[1] is False


def test_url_checks_without_network():
    rows = SC.run(lambda k: None)
    assert [r["ok"] for r in rows] == [False, False, False] and "未設定" in rows[0]["結果"]
    rows = SC.run({"SUPABASE_URL": "https://abc.supabase.co/rest/v1", "SUPABASE_SERVICE_ROLE_KEY": "sb_secret_x"}.get)
    assert "格式不對" in rows[0]["結果"]
    assert SC.project_ref("https://fhjyjjkpvlvcokfyfbtn.supabase.co") == SC.EXPECTED_REF


class FakeResp:
    def __init__(self, code, body=None, headers=None):
        self.status_code, self._b, self.headers = code, body, headers or {}

    def json(self):
        return self._b


class FakeSession:
    def __init__(self, code):
        self.code, self.headers = code, {}

    def post(self, url, **kw):
        return FakeResp(self.code, [] if self.code < 300 else {"message": "Invalid Compact JWS"})

    def get(self, url, **kw):
        return FakeResp(self.code, [], {"content-range": "0-0/3"})


def test_calls_report_status():
    sec = {"SUPABASE_URL": "https://fhjyjjkpvlvcokfyfbtn.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "sb_secret_x"}.get
    ok = SC.run(sec, FakeSession(200))
    assert all(r["ok"] for r in ok) and "共 3 筆" in ok[3]["結果"]
    bad = SC.run(sec, FakeSession(403))
    assert "HTTP 403 Invalid Compact JWS" in bad[2]["結果"] and not bad[2]["ok"]
