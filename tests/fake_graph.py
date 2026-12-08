"""本地假 Microsoft Graph 服务器（只用于代码测试，不是真实的 Microsoft 365）。
按真实协议校验：令牌里的权限（scp）、上传会话的 Content-Range、草稿 / 附件 / 发送 / 删除；可注入 429 / 5xx / 断网等故障。"""
import base64
import json
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPLOAD_SECRET = "SECRETUPLOAD123"


def make_token(*scopes):
    """没有签名的测试令牌：header.payload.sig，payload 里有 scp。"""
    b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{b({'alg': 'none'})}.{b({'scp': ' '.join(scopes), 'upn': 'office@noodlefun.at'})}.sig-DO-NOT-LOG"


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.drafts, self.sessions, self.sent, self.deleted, self.requests = {}, {}, [], [], []
        self.faults = {}               # key -> [故障, ...]，每次命中弹出一个
        self.counter = 0
        self.hide_attachments = False  # 模拟：附件没有真正挂到草稿上

    def fault(self, key):
        with self.lock:
            q = self.faults.get(key)
            return q.pop(0) if q else None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    # ---- 工具 ----
    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def reply(self, code, obj=None, headers=None):
        data = json.dumps(obj).encode() if obj is not None else b""
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        if obj is not None:
            self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def drop(self):
        self.close_connection = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def err(self, code, graph_code, message):
        self.reply(code, {"error": {"code": graph_code, "message": message,
                                    "innerError": {"request-id": "req-" + graph_code, "date": "2026-12-07T10:00:00"}}},
                   {"request-id": "req-" + graph_code, "client-request-id": self.headers.get("client-request-id", "")})

    def scopes(self):
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        tok = auth[7:]
        try:
            p = tok.split(".")[1]
            p += "=" * (-len(p) % 4)
            return json.loads(base64.urlsafe_b64decode(p)).get("scp", "").split()
        except Exception:
            return None

    def need(self, *wanted):
        sc = self.scopes()
        if sc is None:
            self.err(401, "InvalidAuthenticationToken", "Access token is empty or invalid.")
            return False
        if not any(w in sc for w in wanted):
            self.err(403, "ErrorAccessDenied", "Access is denied. Check credentials and try again.")
            return False
        return True

    def injected(self, key):
        f = self.server.state.fault(key)
        if not f:
            return False
        kind = f[0]
        if kind == "status":
            self.reply(f[1], {"error": {"code": "Injected", "message": "injected"}}, f[2] if len(f) > 2 else None)
        elif kind == "drop":
            self.drop()
        return True

    def route(self):
        st = self.server.state
        path = self.path.split("?")[0]
        st.requests.append((self.command, path, {k.lower(): v for k, v in self.headers.items()}))
        return st, path

    # ---- 方法 ----
    def do_POST(self):
        st, path = self.route()
        data = self.body()
        if path == "/v1.0/me/sendMail":
            if not self.need("Mail.Send"):
                return
            f = st.fault("sendMail")
            if f:
                if f[0] == "status":
                    return self.reply(f[1], {"error": {"code": "Injected", "message": "injected"}}, f[2] if len(f) > 2 else None)
                if f[0] == "process_then_drop":
                    st.sent.append(json.loads(data)["message"])
                    return self.drop()
                if f[0] == "drop":
                    return self.drop()
            st.sent.append(json.loads(data)["message"])
            return self.reply(202)
        if path == "/v1.0/me/messages":
            if not self.need("Mail.ReadWrite"):
                return
            if self.injected("create_draft"):
                return
            st.counter += 1
            mid = f"draft{st.counter}"
            st.drafts[mid] = {"msg": json.loads(data), "attachments": []}
            return self.reply(201, {"id": mid})
        m = re.fullmatch(r"/v1.0/me/messages/(\w+)/attachments/createUploadSession", path)
        if m:
            if not self.need("Mail.ReadWrite"):
                return
            if self.injected("create_upload_session"):
                return
            item = json.loads(data)["AttachmentItem"]
            sid = f"s{len(st.sessions) + 1}"
            st.sessions[sid] = {"mid": m.group(1), "name": item["name"], "size": item["size"], "buf": bytearray(), "cancelled": False}
            return self.reply(201, {"uploadUrl": f"http://127.0.0.1:{self.server.server_port}/upload/{sid}?authtoken={UPLOAD_SECRET}",
                                    "expirationDateTime": "2026-12-08T10:00:00Z", "nextExpectedRanges": ["0-"]})
        m = re.fullmatch(r"/v1.0/me/messages/(\w+)/send", path)
        if m:
            if not self.need("Mail.Send"):
                return
            f = st.fault("send_draft")
            if f:
                if f[0] == "status":
                    return self.reply(f[1], {"error": {"code": "Injected", "message": "injected"}})
                if f[0] == "process_then_drop":
                    st.sent.append(st.drafts.pop(m.group(1)))
                    return self.drop()
            d = st.drafts.pop(m.group(1), None)
            if d is None:
                return self.err(404, "ErrorItemNotFound", "The specified object was not found in the store.")
            st.sent.append(d)
            return self.reply(202)
        self.err(404, "NotFound", path)

    def do_GET(self):
        st, path = self.route()
        m = re.fullmatch(r"/upload/(\w+)", path)
        if m:
            s = st.sessions[m.group(1)]
            return self.reply(200, {"nextExpectedRanges": [f"{len(s['buf'])}-{s['size'] - 1}"]})
        m = re.fullmatch(r"/v1.0/me/messages/(\w+)/attachments", path)
        if m:
            if not self.need("Mail.ReadWrite", "Mail.Read"):
                return
            d = st.drafts.get(m.group(1))
            files = [] if st.hide_attachments or d is None else d["attachments"]
            return self.reply(200, {"value": files})
        self.err(404, "NotFound", path)

    def do_PUT(self):
        st, path = self.route()
        m = re.fullmatch(r"/upload/(\w+)", path)
        data = self.body()
        if not m or UPLOAD_SECRET not in self.path:
            return self.err(401, "Unauthorized", "bad upload url")
        if "authorization" in {k.lower() for k in self.headers.keys()}:
            return self.err(401, "Unauthorized", "Authorization header must not be sent to the upload URL")
        s = st.sessions[m.group(1)]
        f = st.fault("put")
        if f and f[0] == "status":
            return self.reply(f[1], {"error": {"code": "Injected", "message": "injected"}}, f[2] if len(f) > 2 else None)
        if f and f[0] == "drop":
            return self.drop()
        cr = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", self.headers.get("Content-Range", ""))
        if not cr:
            return self.err(400, "InvalidRange", "bad Content-Range")
        a, b, total = map(int, cr.groups())
        if a != len(s["buf"]) or b - a + 1 != len(data) or total != s["size"]:
            return self.reply(416, {"error": {"code": "InvalidRange", "message": f"expected {len(s['buf'])}"}})
        s["buf"] += data
        if f and f[0] == "drop_after_store":
            return self.drop()
        if len(s["buf"]) >= s["size"]:
            st.drafts[s["mid"]]["attachments"].append({"name": s["name"], "size": len(s["buf"])})
            return self.reply(201, {"id": "att1", "name": s["name"], "size": len(s["buf"])})
        return self.reply(200, {"expirationDateTime": "2026-12-08T10:00:00Z", "nextExpectedRanges": [f"{len(s['buf'])}-{s['size'] - 1}"]})

    def do_DELETE(self):
        st, path = self.route()
        m = re.fullmatch(r"/upload/(\w+)", path)
        if m:
            st.sessions[m.group(1)]["cancelled"] = True
            return self.reply(204)
        m = re.fullmatch(r"/v1.0/me/messages/(\w+)", path)
        if m:
            if not self.need("Mail.ReadWrite"):
                return
            st.drafts.pop(m.group(1), None)
            st.deleted.append(m.group(1))
            return self.reply(204)
        self.err(404, "NotFound", path)


class FakeGraph:
    def __enter__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.state = State()
        self.state = self.server.state
        self.base = f"http://127.0.0.1:{self.server.server_port}/v1.0"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()
