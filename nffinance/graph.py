"""通过 Microsoft Graph 发信（Microsoft 365 / Exchange Online）：登录一次（支持二次验证），令牌本机加密缓存。

修复说明（HTTP 403 "Access is denied. Check credentials and try again."）：
大附件走「创建草稿 → 上传会话 → 发送草稿」，其中 POST /me/messages、createUploadSession、DELETE 草稿
都需要 Mail.ReadWrite（委托权限），只有 Mail.Send 的令牌会被 Exchange 拒绝（403 ErrorAccessDenied）。
旧代码只申请 Mail.Send，且静默刷新会一直返回缓存里只有 Mail.Send 的旧令牌，所以即使在 Entra 里加了
Mail.ReadWrite 也没有用。现在：登录时申请全部所需权限；每次取得令牌都检查实际授予的权限，
缺权限就丢弃旧令牌并重新登录授权；错误信息带上阶段、状态码、Graph 错误码、request-id、权限名。
"""
import base64
import json
import logging
import os
import time
import uuid
from urllib.parse import urlsplit

import msal
import requests

log = logging.getLogger("nff.graph")

# MSAL 会自动附加 openid / profile / offline_access（有刷新令牌），这几个不能手工写进 scopes。
SCOPES = [
    "https://graph.microsoft.com/Mail.Send",
    "https://graph.microsoft.com/Mail.ReadWrite",
    "https://graph.microsoft.com/User.Read",
]
REQUIRED_SCOPES = ("Mail.Send", "Mail.ReadWrite")   # 缺任何一个都必须重新授权
GRAPH = "https://graph.microsoft.com/v1.0"
INLINE_MAX = 2_500_000          # 不超过此大小的附件直接随邮件发送（base64 后约 3.3 MB，低于 sendMail 的 4 MB 请求上限）
CHUNK = 10 * 327680             # 上传分块 3,276,800 字节（320 KiB 的倍数，小于 Outlook 上传会话的 4 MB 上限）
MAX_RETRY = 4                   # 每个请求最多重试次数
MAX_WAIT = 120                  # 单次等待上限（秒）
LANG = "zh"


def set_language(lang: str):
    global LANG
    LANG = lang if lang in ("zh", "de") else "zh"


def enable_file_log(path: str):
    """把诊断日志写到文件（只含阶段、状态码、错误码、request-id、权限名，不含令牌和上传地址里的凭证）。"""
    from logging.handlers import RotatingFileHandler
    if any(isinstance(h, RotatingFileHandler) and getattr(h, "baseFilename", "") == os.path.abspath(path) for h in log.handlers):
        return
    h = RotatingFileHandler(path, maxBytes=500_000, backupCount=2, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)


# ------------------------------------------------------------------ 令牌与权限
def token_scopes(token_or_result) -> list:
    """令牌里实际授予的权限名（只返回权限名，如 ['Mail.Send','User.Read']）。
    优先用 MSAL 结果里的 scope；否则读访问令牌（JWT）payload 里的 scp。不校验签名，只用于诊断。"""
    names = []
    if isinstance(token_or_result, dict):
        sc = token_or_result.get("scope")
        if isinstance(sc, str):
            names = sc.split()
        elif isinstance(sc, (list, tuple)):
            names = list(sc)
        tok = token_or_result.get("access_token", "")
    else:
        tok = token_or_result or ""
    if not names and tok.count(".") >= 2:
        try:
            payload = tok.split(".")[1]
            payload += "=" * (-len(payload) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload.encode()))
            names = str(claims.get("scp", "")).split()
        except Exception:
            names = []
    return [n.rsplit("/", 1)[-1] for n in names]


def missing_scopes(granted) -> list:
    have = {s.lower() for s in granted}
    return [s for s in REQUIRED_SCOPES if s.lower() not in have]


class GraphAuth:
    def __init__(self, client_id: str, tenant_id: str, cache_text=None):
        self.cache = msal.SerializableTokenCache()
        if cache_text:
            try:
                self.cache.deserialize(cache_text)
            except Exception:
                pass
        self.app = msal.PublicClientApplication(
            client_id.strip(), authority=f"https://login.microsoftonline.com/{tenant_id.strip()}",
            token_cache=self.cache)

    def account(self):
        accs = self.app.get_accounts()
        return accs[0] if accs else None

    def token(self, interactive=False, login_hint=None):
        """先静默刷新；令牌缺少 Mail.Send / Mail.ReadWrite（例如旧缓存只有 Mail.Send）就丢弃旧登录记录。
        没有可用令牌且 interactive=True 时打开浏览器登录并同意授权。返回 MSAL 结果（含 access_token）。"""
        acc = self.account()
        if acc:
            r = self.app.acquire_token_silent(SCOPES, account=acc)
            if r and "access_token" in r:
                miss = missing_scopes(token_scopes(r))
                if not miss:
                    return r
                log.warning("cached token lacks scopes %s (granted: %s) -> sign out and re-authorize",
                            miss, token_scopes(r))
                self.sign_out()                      # 不再使用缺权限的旧令牌
        if not interactive:
            return None
        r = self.app.acquire_token_interactive(SCOPES, login_hint=login_hint or None, timeout=240)
        if "access_token" not in r:
            raise GraphError("login", code=str(r.get("error", "")),
                             message=str(r.get("error_description") or r.get("error") or r)[:300])
        miss = missing_scopes(token_scopes(r))
        if miss:
            # 登录成功但租户 / 用户没有同意这些权限：不要带着残缺的令牌继续发信
            raise GraphError("login", code="MissingScopes", scopes=token_scopes(r),
                             message="missing: " + ", ".join(miss))
        log.info("login ok, granted scopes: %s", token_scopes(r))
        return r

    def username(self) -> str:
        acc = self.account()
        return acc["username"] if acc else ""

    def cache_text(self):
        return self.cache.serialize() if self.cache.has_state_changed else None

    def sign_out(self):
        for acc in self.app.get_accounts():
            self.app.remove_account(acc)


# ------------------------------------------------------------------ 错误
_MSG = {
    "zh": {
        401: "登录已失效或令牌无效。请点「退出登录」，再点「登录 Microsoft 365」重新登录。",
        403: "没有权限。{need}可能原因：令牌里缺少权限（请退出登录后重新登录，并在授权页面点「接受」）；"
             "租户管理员未同意该权限；发件邮箱没有 Exchange Online 许可或是未授权的共享邮箱；条件访问策略限制。",
        404: "找不到邮件或上传会话（可能已过期或已被删除）。请重试一次。",
        413: "附件或邮件太大，超过了 Microsoft Graph 或邮箱的限制。请减少文件数量，或只打包本月修改过的文件。",
        429: "Microsoft 限流（请求太频繁），已按 Retry-After 等待并重试仍失败。请几分钟后再试。",
        5: "Microsoft 服务暂时不可用（{status}），已自动重试仍失败。请稍后再试。",
        "network": "网络中断或超时。邮件尚未确认发出，请检查网络后重试。",
        "network_send": "发送确认前网络中断。邮件可能已经发出：请先到「已发送邮件」确认，不要立刻重复发送。",
        "scopes": "登录成功，但缺少权限：{miss}。请联系 Microsoft 365 管理员同意这些权限，或确认应用注册里已添加并授予。",
        "verify": "草稿里没有找到刚上传的附件，已取消发送（未发出任何邮件）。",
        "need_scopes": "缺少权限 Mail.ReadWrite / Mail.Send。",
    },
    "de": {
        401: "Anmeldung abgelaufen oder Token ungültig. Bitte „Abmelden“ und erneut bei Microsoft 365 anmelden.",
        403: "Keine Berechtigung. {need}Mögliche Ursachen: Berechtigung fehlt im Token (abmelden, neu anmelden und „Akzeptieren“ klicken); "
             "Administrator hat die Berechtigung nicht erteilt; Postfach ohne Exchange-Online-Lizenz oder nicht freigegebenes gemeinsames Postfach; "
             "Richtlinie für bedingten Zugriff.",
        404: "E-Mail oder Upload-Sitzung nicht gefunden (abgelaufen oder gelöscht). Bitte erneut versuchen.",
        413: "Anhang oder E-Mail zu groß (Grenze von Microsoft Graph oder Postfach). Weniger Dateien packen.",
        429: "Microsoft drosselt (zu viele Anfragen); nach Retry-After erneut versucht, ohne Erfolg. In einigen Minuten erneut versuchen.",
        5: "Microsoft-Dienst vorübergehend nicht verfügbar ({status}); automatisch wiederholt, ohne Erfolg. Später erneut versuchen.",
        "network": "Netzwerk unterbrochen oder Zeitüberschreitung. Die E-Mail ist noch nicht bestätigt gesendet; Netzwerk prüfen und erneut versuchen.",
        "network_send": "Netzwerk unterbrochen, bevor der Versand bestätigt war. Die E-Mail wurde evtl. gesendet: zuerst „Gesendete Elemente“ prüfen, nicht sofort erneut senden.",
        "scopes": "Anmeldung erfolgreich, aber Berechtigungen fehlen: {miss}. Bitte vom Microsoft-365-Administrator genehmigen lassen bzw. in der App-Registrierung prüfen.",
        "verify": "Der hochgeladene Anhang wurde im Entwurf nicht gefunden; Versand abgebrochen (es wurde nichts gesendet).",
        "need_scopes": "Berechtigung Mail.ReadWrite / Mail.Send fehlt.",
    },
}
_DRAFT_STAGES = ("create_draft", "create_upload_session", "upload", "verify", "send_draft", "cleanup")


class GraphError(RuntimeError):
    """Graph 调用失败。str(e) = 给用户看的说明 + 一行诊断信息（不含令牌和上传地址里的凭证）。"""

    def __init__(self, stage, status=None, code="", message="", request_id="", client_request_id="", scopes=None,
                 ambiguous=False):
        self.stage, self.status, self.code, self.message = stage, status, code, message
        self.request_id, self.client_request_id = request_id, client_request_id
        self.scopes = list(scopes or [])
        self.ambiguous = ambiguous
        super().__init__(self.user_message() + "\n\n" + self.diagnostics())

    @property
    def needs_relogin(self):
        return self.status in (401, 403) or self.code in ("MissingScopes", "InvalidAuthenticationToken")

    def user_message(self):
        m = _MSG[LANG]
        if self.code == "MissingScopes":
            return m["scopes"].format(miss=self.message.replace("missing: ", ""))
        if self.code in ("NetworkError", "Timeout"):
            return m["network_send"] if self.ambiguous else m["network"]
        if self.code == "AttachmentNotFound":
            return m["verify"]
        s = self.status
        if s == 403:
            return m[403].format(need=(m["need_scopes"] + " ") if self.stage in _DRAFT_STAGES else "")
        if s in (401, 404, 413, 429):
            return m[s]
        if s and s >= 500:
            return m[5].format(status=s)
        return self.message or str(self.code) or "error"

    def diagnostics(self):
        parts = [f"stage={self.stage}"]
        if self.status:
            parts.append(f"HTTP {self.status}")
        if self.code:
            parts.append(f"code={self.code}")
        if self.message:
            parts.append(f"message={self.message}")
        if self.request_id:
            parts.append(f"request-id={self.request_id}")
        if self.client_request_id:
            parts.append(f"client-request-id={self.client_request_id}")
        if self.scopes:
            parts.append("scopes=" + ",".join(self.scopes))
        return "[" + " | ".join(parts) + "]"


def _error_from_response(r, stage, client_id, scopes) -> GraphError:
    code = msg = rid = ""
    try:
        e = r.json().get("error", {})
        code, msg = str(e.get("code", "")), str(e.get("message", ""))
        inner = e.get("innerError") or e.get("innererror") or {}
        rid = inner.get("request-id") or ""
    except Exception:
        msg = (r.text or "")[:200]
    rid = r.headers.get("request-id") or r.headers.get("x-ms-request-id") or rid
    cid = r.headers.get("client-request-id") or client_id
    err = GraphError(stage, r.status_code, code, msg[:300], rid, cid, scopes)
    log.error("graph error %s", err.diagnostics())
    return err


def _retry_after(r, attempt):
    try:
        v = float(r.headers.get("Retry-After", "")) if r is not None else 0
    except ValueError:
        v = 0
    return min(v if v > 0 else min(2 ** attempt, 30), MAX_WAIT)


def _safe_host(url):
    return urlsplit(url).netloc


class _Ctx:
    def __init__(self, token, scopes, session, sleep, progress):
        self.token, self.scopes, self.session, self.sleep, self.progress = token, scopes, session, sleep, progress


_GRAPH_HDRS = ("Authorization", "client-request-id", "return-client-request-id")


def _call(ctx, method, url, stage, ok, *, idempotent=True, **kw):
    """带重试的 Graph 请求。429 / 503 一律按 Retry-After 重试（服务器明确没处理）；
    500 / 502 / 504 和网络错误只对幂等请求重试（发送类请求不自动重试，避免重复发信）。"""
    attempt = 0
    base_headers = dict(kw.pop("headers", None) or {})
    while True:
        cid = str(uuid.uuid4())
        headers = dict(base_headers)
        headers.update({"Authorization": f"Bearer {ctx.token}", "client-request-id": cid, "return-client-request-id": "true"})
        try:
            r = ctx.session.request(method, url, headers=headers, **kw)
        except (requests.ConnectionError, requests.Timeout) as e:
            if idempotent and attempt < MAX_RETRY:
                attempt += 1
                wait = min(2 ** attempt, 30)
                log.warning("stage=%s network error (%s), retry %d in %ss", stage, type(e).__name__, attempt, wait)
                ctx.sleep(wait)
                continue
            raise GraphError(stage, code="Timeout" if isinstance(e, requests.Timeout) else "NetworkError",
                             message=type(e).__name__, client_request_id=cid, scopes=ctx.scopes,
                             ambiguous=not idempotent) from None
        if r.status_code in ok:
            return r
        retryable = r.status_code in (429, 503) or (idempotent and r.status_code in (500, 502, 504))
        if retryable and attempt < MAX_RETRY:
            attempt += 1
            wait = _retry_after(r, attempt)
            log.warning("stage=%s HTTP %s, retry %d in %ss", stage, r.status_code, attempt, wait)
            ctx.sleep(wait)
            continue
        raise _error_from_response(r, stage, cid, ctx.scopes)


# ------------------------------------------------------------------ 大附件上传会话
def _upload(ctx, url, path, size):
    """按 Graph 上传会话协议分块上传：PUT uploadUrl（不带 Authorization），Content-Range: bytes a-b/total。
    服务端以 nextExpectedRanges 为准；中途失败先 GET 上传地址取得续传位置再继续。最后一块返回 201。"""
    pos, fails = 0, 0
    with open(path, "rb") as f:
        while pos < size:
            f.seek(pos)
            chunk = f.read(CHUNK)
            end = pos + len(chunk) - 1
            hdr = {"Content-Length": str(len(chunk)), "Content-Range": f"bytes {pos}-{end}/{size}"}
            err = None
            try:
                r = ctx.session.put(url, data=chunk, headers=hdr, timeout=300)
            except (requests.ConnectionError, requests.Timeout) as e:
                r = None
                err = GraphError("upload", code="Timeout" if isinstance(e, requests.Timeout) else "NetworkError",
                                 message=type(e).__name__, scopes=ctx.scopes)
            if r is not None and r.status_code in (200, 201, 202):
                nxt = None
                try:
                    rng = (r.json() or {}).get("nextExpectedRanges") or []
                    if rng:
                        nxt = int(str(rng[0]).split("-")[0])
                except Exception:
                    nxt = None
                if r.status_code == 201:
                    pos = size
                else:
                    pos = nxt if nxt is not None else end + 1
                ctx.progress("upload", min(pos, size), size)
                fails = 0
                continue
            if r is not None and r.status_code not in (429, 500, 502, 503, 504):
                raise _error_from_response(r, "upload", "", ctx.scopes)
            # 可恢复的失败：限流 / 服务端暂时错误 / 网络中断
            fails += 1
            if fails > MAX_RETRY:
                raise err or _error_from_response(r, "upload", "", ctx.scopes)
            wait = _retry_after(r, fails)
            log.warning("upload chunk %d-%d failed (%s), retry %d in %ss", pos, end,
                        r.status_code if r is not None else err.code, fails, wait)
            ctx.sleep(wait)
            try:  # 向服务端确认续传位置
                s = ctx.session.get(url, timeout=60)
                if s.status_code == 200:
                    rng = (s.json() or {}).get("nextExpectedRanges") or []
                    if rng:
                        pos = int(str(rng[0]).split("-")[0])
            except Exception:
                pass


def _cancel_upload(ctx, url):
    try:
        ctx.session.delete(url, timeout=30)
    except Exception:
        pass


# ------------------------------------------------------------------ 发送
def send(access_token: str, recipients, subject: str, body: str, attachment_path, base=None,
         progress=None, session=None, sleep=time.sleep):
    """发送邮件（以登录用户的身份）。无附件 / 小附件：一次 sendMail；大附件：草稿 + 上传会话 + 验证 + 发送草稿。
    progress(stage, done, total) 可选，用于显示进度。失败抛 GraphError；失败时清理草稿。"""
    base = base or GRAPH
    ctx = _Ctx(access_token, token_scopes(access_token), session or requests.Session(), sleep,
               progress or (lambda *_a: None))
    msg = {
        "subject": subject,
        "body": {"contentType": "Text", "content": body},
        "toRecipients": [{"emailAddress": {"address": a}} for a in recipients],
    }
    size = os.path.getsize(attachment_path) if attachment_path else 0
    name = os.path.basename(attachment_path) if attachment_path else ""
    if size <= INLINE_MAX:
        if attachment_path:
            with open(attachment_path, "rb") as f:
                msg["attachments"] = [{"@odata.type": "#microsoft.graph.fileAttachment", "name": name,
                                       "contentType": "application/zip",
                                       "contentBytes": base64.b64encode(f.read()).decode()}]
        ctx.progress("send", 0, 1)
        _call(ctx, "POST", f"{base}/me/sendMail", "send_mail", (200, 202, 204), idempotent=False,
              json={"message": msg, "saveToSentItems": True}, timeout=120)
        ctx.progress("send", 1, 1)
        log.info("sendMail ok (%d bytes attachment)", size)
        return
    # ---- 大附件：必须有 Mail.ReadWrite ----
    if ctx.scopes and "Mail.ReadWrite" in missing_scopes(ctx.scopes):
        raise GraphError("create_draft", code="MissingScopes", scopes=ctx.scopes,
                         message="missing: " + ", ".join(missing_scopes(ctx.scopes)))
    ctx.progress("create_draft", 0, 1)
    r = _call(ctx, "POST", f"{base}/me/messages", "create_draft", (200, 201), json=msg, timeout=60)
    mid = r.json()["id"]
    upload_url, sent = None, False
    try:
        r = _call(ctx, "POST", f"{base}/me/messages/{mid}/attachments/createUploadSession", "create_upload_session",
                  (200, 201), json={"AttachmentItem": {"attachmentType": "file", "name": name, "size": size,
                                                       "contentType": "application/zip"}}, timeout=60)
        upload_url = r.json()["uploadUrl"]
        log.info("upload session created on %s (%d bytes, chunk %d)", _safe_host(upload_url), size, CHUNK)
        _upload(ctx, upload_url, attachment_path, size)
        r = _call(ctx, "GET", f"{base}/me/messages/{mid}/attachments?$select=name,size", "verify", (200,), timeout=60)
        files = [a for a in r.json().get("value", []) if a.get("name") == name]
        if not files:     # 附件没有挂到草稿上：取消发送（上传协议保证了字节完整，所以大小不一致只记警告，不阻止发送）
            raise GraphError("verify", code="AttachmentNotFound", message="attachment not found on draft", scopes=ctx.scopes)
        if int(files[0].get("size", size)) != size:
            log.warning("attachment size on draft (%s) differs from local file (%s)", files[0].get("size"), size)
        ctx.progress("send", 0, 1)
        _call(ctx, "POST", f"{base}/me/messages/{mid}/send", "send_draft", (200, 202, 204), idempotent=False, timeout=60)
        sent = True
        ctx.progress("send", 1, 1)
        log.info("draft sent (%d bytes attachment)", size)
    except Exception:
        if not sent:
            if upload_url:
                _cancel_upload(ctx, upload_url)
            try:  # 失败时清理草稿（已发出的邮件不会被删除）
                ctx.session.request("DELETE", f"{base}/me/messages/{mid}",
                                    headers={"Authorization": f"Bearer {ctx.token}"}, timeout=30)
            except Exception:
                log.warning("draft cleanup failed")
        raise
