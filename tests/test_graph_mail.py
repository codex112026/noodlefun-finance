"""邮件发送修复的自动化测试（代码测试）。

重要：这些测试跑在本地「假 Graph 服务器」上（tests/fake_graph.py），验证请求顺序、权限检查、Content-Range、
重试、清理等逻辑。它们不是真实的 Microsoft 365 发送；真实账号测试见 docs/邮件修复说明.md 的「真实环境测试」。

运行：python -m unittest discover -s tests -v
"""
import hashlib
import importlib.util
import io
import logging
import math
import os
import sys
import tempfile
import unittest

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    import msal  # noqa: F401
except ImportError:                      # 开发机没装 msal 时用空壳（GraphAuth 的测试用 FakeApp 替身，不会用到真实 MSAL）
    import types
    _m = types.ModuleType("msal")
    _m.SerializableTokenCache = object
    _m.PublicClientApplication = object
    sys.modules["msal"] = _m
from nffinance import graph as G  # noqa: E402
from tests.fake_graph import FakeGraph, UPLOAD_SECRET, make_token  # noqa: E402

FULL = make_token("Mail.Send", "Mail.ReadWrite", "User.Read")
SEND_ONLY = make_token("Mail.Send", "User.Read")      # 旧版本登录得到的令牌


def make_file(size):
    d = tempfile.mkdtemp(prefix="nfftest_")
    p = os.path.join(d, "NoodleFun_2026-11.zip")
    with open(p, "wb") as f:
        f.write(os.urandom(size))
    return p


def sha(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self.fg = FakeGraph().__enter__()
        self.st = self.fg.state
        self.sleeps = []
        self.logbuf = io.StringIO()
        self.h = logging.StreamHandler(self.logbuf)
        G.log.addHandler(self.h)
        G.log.setLevel(logging.DEBUG)
        G.set_language("zh")

    def tearDown(self):
        G.log.removeHandler(self.h)
        self.fg.__exit__()

    def send(self, token, path, **kw):
        return G.send(token, ["ye.kangkang3@gmail.com"], "Noodle Fun 11/2026", "Test body", path, base=self.fg.base,
                      sleep=self.sleeps.append, **kw)

    def calls(self, method, suffix=""):
        return [r for r in self.st.requests if r[0] == method and r[1].endswith(suffix)]


class TestSending(Base):
    def test_no_attachment(self):
        self.send(FULL, None)
        self.assertEqual(len(self.st.sent), 1)
        self.assertNotIn("attachments", self.st.sent[0])
        self.assertEqual(len(self.calls("POST", "/me/messages")), 0)

    def test_small_1mb_inline(self):
        p = make_file(1_000_000)
        self.send(FULL, p)
        self.assertEqual(len(self.st.sent), 1)
        self.assertEqual(len(self.st.sent[0]["attachments"]), 1)
        self.assertEqual(len(self.calls("POST", "/me/messages")), 0)   # 没有走草稿

    def test_threshold_exactly_inline_max_uses_sendmail(self):
        self.send(FULL, make_file(G.INLINE_MAX))
        self.assertEqual(len(self.calls("POST", "/sendMail")), 1)
        self.assertEqual(len(self.calls("POST", "/me/messages")), 0)

    def test_threshold_plus_one_byte_uses_upload_session(self):
        p = make_file(G.INLINE_MAX + 1)
        self.send(FULL, p)
        self.assertEqual(len(self.calls("POST", "/sendMail")), 0)
        self.assertEqual(len(self.calls("POST", "/me/messages")), 1)
        self.assertEqual(len(self.st.sent), 1)

    def _big(self, size):
        p = make_file(size)
        seen = []
        self.send(FULL, p, progress=lambda s, d, t: seen.append((s, d, t)))
        self.assertEqual(len(self.st.sent), 1)
        got = bytes(self.st.sessions["s1"]["buf"])
        self.assertEqual(hashlib.sha256(got).hexdigest(), sha(p))                   # 内容逐字节一致
        puts = self.calls("PUT", "/upload/s1")
        self.assertEqual(len(puts), math.ceil(size / G.CHUNK))                      # 分块数
        for _m, _p, hdr in puts:
            self.assertNotIn("authorization", hdr)                                  # 上传地址不带 Authorization
            self.assertRegex(hdr["content-range"], r"^bytes \d+-\d+/%d$" % size)
        ups = [x for x in seen if x[0] == "upload"]
        self.assertEqual(ups[-1], ("upload", size, size))                           # 进度到 100%
        self.assertEqual([x[1] for x in ups], sorted(x[1] for x in ups))             # 进度单调增加
        self.assertEqual(seen[0][0], "create_draft")
        self.assertEqual(self.st.deleted, [])                                       # 成功不删草稿
        return puts

    def test_large_8_6mb(self):
        puts = self._big(8_600_000)
        self.assertEqual(len(puts), 3)

    def test_large_20mb(self):
        puts = self._big(20 * 1024 * 1024)
        self.assertEqual(len(puts), math.ceil(20 * 1024 * 1024 / G.CHUNK))


class TestPermissionsAndAuthErrors(Base):
    def test_invalid_token_401_asks_relogin(self):
        with self.assertRaises(G.GraphError) as c:
            self.send("not-a-token", make_file(1000))
        e = c.exception
        self.assertEqual(e.status, 401)
        self.assertTrue(e.needs_relogin)
        self.assertIn("重新登录", str(e))
        self.assertIn("stage=send_mail", str(e))
        self.assertIn("code=InvalidAuthenticationToken", str(e))

    def test_missing_mail_readwrite_detected_before_calling_graph(self):
        with self.assertRaises(G.GraphError) as c:
            self.send(SEND_ONLY, make_file(8_600_000))
        e = c.exception
        self.assertEqual(e.code, "MissingScopes")
        self.assertIn("Mail.ReadWrite", str(e))
        self.assertIn("scopes=Mail.Send,User.Read", str(e))
        self.assertEqual(self.st.requests, [])                                      # 没发出任何请求，也没产生草稿

    def test_403_from_server_reports_stage_scopes_and_ids(self):
        """绕过本地预检（模拟令牌读不出权限的情况）：由服务器返回 403，要给出阶段、错误码、request-id 和明确提示。"""
        orig = G.missing_scopes
        G.missing_scopes = lambda granted: []
        try:
            with self.assertRaises(G.GraphError) as c:
                self.send(SEND_ONLY, make_file(8_600_000))
        finally:
            G.missing_scopes = orig
        e = c.exception
        self.assertEqual((e.status, e.code, e.stage), (403, "ErrorAccessDenied", "create_draft"))
        self.assertIn("Mail.ReadWrite", str(e))
        self.assertIn("request-id=req-ErrorAccessDenied", str(e))
        self.assertIn("client-request-id=", str(e))
        self.assertIn("scopes=Mail.Send,User.Read", str(e))

    def test_root_cause_original_code_gets_403_with_send_only_token(self):
        """复现 HTTP 403：旧代码 + 只有 Mail.Send 的令牌 + 大附件 → Access is denied。"""
        spec = importlib.util.spec_from_file_location("graph_v1_original", os.path.join(os.path.dirname(__file__), "legacy", "graph_v1_original.py"))
        legacy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(legacy)
        with self.assertRaises(RuntimeError) as c:
            legacy.send(SEND_ONLY, ["a@b.c"], "s", "b", make_file(8_600_000), base=self.fg.base)
        self.assertIn("HTTP 403: Access is denied. Check credentials and try again.", str(c.exception))
        # 同样的令牌，小附件走 sendMail（只需要 Mail.Send）是成功的：这正是「普通邮件可以、大附件 403」
        legacy.send(SEND_ONLY, ["a@b.c"], "s", "b", make_file(100_000), base=self.fg.base)
        self.assertEqual(len(self.st.sent), 1)

    def test_scopes_helpers(self):
        self.assertEqual(G.token_scopes(FULL), ["Mail.Send", "Mail.ReadWrite", "User.Read"])
        self.assertEqual(G.token_scopes({"scope": "https://graph.microsoft.com/Mail.Send User.Read"}), ["Mail.Send", "User.Read"])
        self.assertEqual(G.missing_scopes(["Mail.Send"]), ["Mail.ReadWrite"])
        self.assertEqual(G.missing_scopes(["mail.send", "mail.readwrite"]), [])
        self.assertEqual(G.token_scopes("opaque"), [])

    def test_german_messages(self):
        G.set_language("de")
        with self.assertRaises(G.GraphError) as c:
            self.send(SEND_ONLY, make_file(8_600_000))
        self.assertIn("Berechtigungen fehlen", str(c.exception))


class TestReliability(Base):
    def test_429_retry_after_honoured(self):
        self.st.faults["create_draft"] = [("status", 429, {"Retry-After": "7"})]
        self.send(FULL, make_file(3_000_000))
        self.assertEqual(self.sleeps, [7])
        self.assertEqual(len(self.st.sent), 1)

    def test_429_exhausted_gives_clear_message_and_no_send(self):
        self.st.faults["create_draft"] = [("status", 429, {"Retry-After": "1"})] * 10
        with self.assertRaises(G.GraphError) as c:
            self.send(FULL, make_file(3_000_000))
        self.assertEqual(c.exception.status, 429)
        self.assertIn("限流", str(c.exception))
        self.assertEqual(len(self.sleeps), G.MAX_RETRY)
        self.assertEqual(self.st.sent, [])

    def test_sendmail_503_is_retried_but_502_is_not(self):
        self.st.faults["sendMail"] = [("status", 503, {"Retry-After": "2"})]
        self.send(FULL, None)
        self.assertEqual(len(self.st.sent), 1)
        self.st.faults["sendMail"] = [("status", 502)]
        with self.assertRaises(G.GraphError) as c:
            self.send(FULL, None)
        self.assertEqual(c.exception.status, 502)
        self.assertEqual(len(self.st.sent), 1)                                      # 502 不自动重试 → 没有重复发送

    def test_no_duplicate_send_when_connection_drops_after_processing(self):
        self.st.faults["sendMail"] = [("process_then_drop",)]
        with self.assertRaises(G.GraphError) as c:
            self.send(FULL, make_file(10_000))
        self.assertTrue(c.exception.ambiguous)
        self.assertIn("已发送邮件", str(c.exception))
        self.assertEqual(len(self.st.sent), 1)                                      # 服务器收到 1 封，客户端没有重发

    def test_send_draft_drop_is_not_retried(self):
        self.st.faults["send_draft"] = [("process_then_drop",)]
        with self.assertRaises(G.GraphError) as c:
            self.send(FULL, make_file(3_000_000))
        self.assertTrue(c.exception.ambiguous)
        self.assertEqual(len(self.st.sent), 1)

    def test_chunk_network_drop_resumes_from_server_position(self):
        p = make_file(8_600_000)
        self.st.faults["put"] = [("drop_after_store",)]     # 第 1 块已写入服务器，但连接断了 → 要从服务器报告的位置续传
        self.send(FULL, p)
        self.assertEqual(hashlib.sha256(bytes(self.st.sessions["s1"]["buf"])).hexdigest(), sha(p))
        self.assertEqual(len(self.st.sent), 1)
        self.assertEqual(len(self.sleeps), 1)

    def test_chunk_503_retry_then_success(self):
        p = make_file(8_600_000)
        self.st.faults["put"] = [("status", 503, {"Retry-After": "3"})]
        self.send(FULL, p)
        self.assertEqual(self.sleeps, [3])
        self.assertEqual(hashlib.sha256(bytes(self.st.sessions["s1"]["buf"])).hexdigest(), sha(p))

    def test_upload_failure_cleans_up_draft_and_session(self):
        self.st.faults["put"] = [("status", 503)] * 20
        with self.assertRaises(G.GraphError) as c:
            self.send(FULL, make_file(8_600_000))
        self.assertEqual(c.exception.stage, "upload")
        self.assertEqual(self.st.sent, [])
        self.assertEqual(self.st.deleted, ["draft1"])                               # 草稿已清理
        self.assertTrue(self.st.sessions["s1"]["cancelled"])                        # 上传会话已取消

    def test_attachment_not_on_draft_aborts_without_sending(self):
        self.st.hide_attachments = True
        with self.assertRaises(G.GraphError) as c:
            self.send(FULL, make_file(3_000_000))
        self.assertEqual(c.exception.code, "AttachmentNotFound")
        self.assertEqual(self.st.sent, [])
        self.assertEqual(self.st.deleted, ["draft1"])

    def test_attachment_size_mismatch_only_warns(self):
        orig = self.st.drafts
        p = make_file(3_000_000)
        self.send(FULL, p)                       # 正常发送
        self.assertEqual(len(self.st.sent), 1)
        self.st.sent.clear()
        # 草稿里的附件大小和本地不同：上传协议已保证完整，只记警告，不阻止发送
        import nffinance.graph as g
        real = g._call

        def patched(ctx, method, url, stage, ok, **kw):
            r = real(ctx, method, url, stage, ok, **kw)
            if stage == "verify":
                data = r.json()
                data["value"][0]["size"] += 100
                r.json = lambda: data
            return r
        g._call = patched
        try:
            self.send(FULL, p)
        finally:
            g._call = real
        self.assertEqual(len(self.st.sent), 1)
        self.assertIn("differs", self.logbuf.getvalue())
        _ = orig

    def test_413_message(self):
        self.st.faults["create_upload_session"] = [("status", 413)]
        with self.assertRaises(G.GraphError) as c:
            self.send(FULL, make_file(3_000_000))
        self.assertEqual(c.exception.status, 413)
        self.assertIn("太大", str(c.exception))
        self.assertEqual(self.st.deleted, ["draft1"])

    def test_404_and_5xx_messages(self):
        self.st.faults["create_upload_session"] = [("status", 404)]
        with self.assertRaises(G.GraphError) as c:
            self.send(FULL, make_file(3_000_000))
        self.assertIn("找不到", str(c.exception))
        self.st.faults["create_upload_session"] = [("status", 500)] * 10
        with self.assertRaises(G.GraphError) as c:
            self.send(FULL, make_file(3_000_000))
        self.assertIn("暂时不可用", str(c.exception))

    def test_connection_refused_is_clear(self):
        with self.assertRaises(G.GraphError) as c:
            G.send(FULL, ["a@b.c"], "s", "b", make_file(1000), base="http://127.0.0.1:9/v1.0", sleep=lambda s: None)
        self.assertIn("网络", str(c.exception))

    def test_no_secrets_in_logs_or_errors(self):
        self.st.faults["put"] = [("status", 503)] * 20
        with self.assertRaises(G.GraphError) as c:
            self.send(FULL, make_file(8_600_000))
        logs = self.logbuf.getvalue()
        for secret in (FULL, FULL.split(".")[2], UPLOAD_SECRET, "authtoken"):
            self.assertNotIn(secret, logs)
            self.assertNotIn(secret, str(c.exception))


class FakeApp:
    """替身 MSAL 应用：验证 GraphAuth.token 对缺权限旧令牌的处理。"""
    def __init__(self, silent_scopes, interactive_scopes):
        self.accounts = [{"username": "office@noodlefun.at"}]
        self.silent_scopes, self.interactive_scopes = silent_scopes, interactive_scopes
        self.removed, self.interactive_called, self.requested = 0, 0, None

    def get_accounts(self):
        return list(self.accounts)

    def acquire_token_silent(self, scopes, account):
        self.requested = scopes
        return {"access_token": "t", "scope": self.silent_scopes} if self.silent_scopes else None

    def acquire_token_interactive(self, scopes, login_hint=None, timeout=0):
        self.interactive_called += 1
        self.requested = scopes
        if self.interactive_scopes is None:
            return {"error": "access_denied", "error_description": "AADSTS65001: consent required"}
        return {"access_token": "t2", "scope": self.interactive_scopes}

    def remove_account(self, acc):
        self.removed += 1
        self.accounts.remove(acc)


class TestAuthScopes(unittest.TestCase):
    def auth(self, silent, interactive):
        a = G.GraphAuth.__new__(G.GraphAuth)
        a.app = FakeApp(silent, interactive)
        return a

    def test_requested_scopes_include_readwrite(self):
        s = " ".join(G.SCOPES)
        for need in ("Mail.Send", "Mail.ReadWrite", "User.Read"):
            self.assertIn(need, s)
        self.assertNotIn("offline_access", s)   # MSAL 自动附加，手工传入会报错

    def test_old_cached_token_without_readwrite_is_discarded(self):
        a = self.auth("Mail.Send User.Read", "Mail.Send Mail.ReadWrite User.Read")
        self.assertIsNone(a.token(interactive=False))
        self.assertEqual(a.app.removed, 1)                                          # 旧登录记录被清除，不再使用旧令牌

    def test_old_cached_token_triggers_interactive_reauth(self):
        a = self.auth("Mail.Send User.Read", "Mail.Send Mail.ReadWrite User.Read")
        r = a.token(interactive=True)
        self.assertEqual(a.app.interactive_called, 1)
        self.assertEqual(G.token_scopes(r), ["Mail.Send", "Mail.ReadWrite", "User.Read"])

    def test_good_cached_token_is_reused(self):
        a = self.auth("Mail.Send Mail.ReadWrite User.Read", None)
        self.assertEqual(a.token(interactive=True)["access_token"], "t")
        self.assertEqual(a.app.interactive_called, 0)

    def test_login_without_consent_to_readwrite_raises(self):
        a = self.auth(None, "Mail.Send User.Read")
        with self.assertRaises(G.GraphError) as c:
            a.token(interactive=True)
        self.assertEqual(c.exception.code, "MissingScopes")
        self.assertIn("Mail.ReadWrite", str(c.exception))

    def test_login_error_reported(self):
        a = self.auth(None, None)
        with self.assertRaises(G.GraphError) as c:
            a.token(interactive=True)
        self.assertIn("AADSTS65001", str(c.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
