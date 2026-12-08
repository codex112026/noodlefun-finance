# NFF 邮件发送修复说明（Microsoft 365 / Graph，HTTP 403）

## 1. HTTP 403 根因分析

**现象**：36 个文件、8.6 MB 的 ZIP 发送失败，`HTTP 403: Access is denied. Check credentials and try again.`；登录成功、打包成功。

**根因（已在代码测试中复现，见 `test_root_cause_original_code_gets_403_with_send_only_token`）**

1. 8.6 MB > `INLINE_MAX`（2,500,000）→ 走「创建草稿 → 创建上传会话 → 分块上传 → 发送草稿」。
2. 其中 `POST /me/messages`（创建草稿）、`createUploadSession`、`DELETE /me/messages/{id}`（失败清理）在 Graph 里都要求委托权限 **Mail.ReadWrite**；`/me/sendMail` 和 `/send` 只要 Mail.Send。
3. 旧代码 `SCOPES = ["…/Mail.Send"]`，**登录和静默刷新都只申请 Mail.Send**。所以在 Entra 里加了 Mail.ReadWrite 也没有用：应用从来没有请求它。
4. 旧代码用 `acquire_token_silent(SCOPES)`：本机缓存里是只含 Mail.Send 的旧令牌，一直被直接复用，不会弹出新的授权页。
5. 带着只有 Mail.Send 的令牌去创建草稿，Exchange 返回 `403 ErrorAccessDenied: Access is denied. Check credentials and try again.`
6. 这也解释了为什么「普通 / 小附件可以发送、大附件 403」。

**其他可能导致同样 403 的情况（代码无法替你判断，错误提示里已列出）**：租户管理员没有同意 Mail.ReadWrite；发件邮箱没有 Exchange Online 许可，或是没授权的共享邮箱；条件访问策略限制。

## 2. 修改文件清单

| 文件 | 修改 |
|---|---|
| `nffinance/graph.py` | 重点修改（保留 `GraphAuth`、`send(...)` 的原有接口；`send` 只增加可选参数 `progress / session / sleep`，`attachment_path` 可为 `None` = 无附件邮件） |
| `nffinance/mail_ui.py` | 小改：进度显示、失败时清除旧令牌并提示重新授权、登录后显示已授权权限、旧缓存缺权限时登录状态提示、诊断日志文件 |
| `nffinance/i18n.py` | 新增 / 更新邮件相关中英（德）文字；`graph_hint` 增加 Mail.ReadWrite、User.Read |
| `tests/`（新增） | `test_graph_mail.py`（32 项）、`fake_graph.py`（本地假 Graph 服务器）、`legacy/graph_v1_original.py`（修改前的 graph.py，仅用于复现 403） |
| `docs/邮件修复说明.md`（新增） | 本文档 |

**没有改动**：Client ID / Tenant ID（程序里没有硬编码，由「邮件」窗口填写并保存）、Entra 应用注册和已有权限、`mailer.py`（打包 / SMTP / 收件人 / 主题 / 正文模板）、月报提醒、财务计算逻辑。

## 3. OAuth 授权流程

1. 请求的 scopes：`Mail.Send`、`Mail.ReadWrite`、`User.Read`；`offline_access`、`openid`、`profile` 由 MSAL **自动附加**（它们是保留 scope，手工写进 `scopes=` 会被 MSAL 拒绝），因此仍然有刷新令牌，不用每次登录。
2. `token()`：有登录记录 → `acquire_token_silent`；读取返回令牌里**实际授予的权限名**（MSAL 结果的 `scope`，没有则读 JWT 的 `scp`，不校验签名，只用于诊断）。
3. 缺 `Mail.Send` 或 `Mail.ReadWrite` → 记录警告 → `sign_out()` 清除旧登录记录（旧令牌不再被使用）→ 打开浏览器登录并重新授权。
4. 登录完成后再次检查实际权限；仍缺权限（例如租户没有同意）→ 抛 `GraphError(MissingScopes)`，**不带着残缺令牌继续发送**。
5. 登录成功时窗口显示「已授权的权限：…」（只显示权限名），并把权限名保存到设置 `mail_graph_scopes`；旧版本登录留下的缓存缺权限时，登录状态会直接显示「已登录，但缺少权限（Mail.ReadWrite）：请重新授权」。
6. 发送时若出现 401 / 403 / 缺权限：自动清除缓存令牌（相当于退出登录），提示重新登录。
7. 「登录 / 退出登录」功能保留；令牌缓存仍用 Windows DPAPI 加密存在本机；日志和错误信息里**不出现**访问令牌、刷新令牌、上传地址里的凭证。

## 4. 大附件上传流程（按 Graph 上传会话协议）

小附件（≤ 2,500,000 字节）和无附件：一次 `POST /me/sendMail`（附件 base64，约 3.3 MB，低于 4 MB 请求上限）。

大附件：

1. 本地预检：令牌权限里没有 Mail.ReadWrite → 直接报缺权限，不产生草稿。
2. `POST /me/messages` 创建草稿。
3. `POST /me/messages/{id}/attachments/createUploadSession`（`AttachmentItem`：file、name、size）→ 取得 `uploadUrl`。
4. 分块 `PUT uploadUrl`：**不带 Authorization**（上传地址自带凭证），`Content-Length`、`Content-Range: bytes a-b/总大小`；块大小 3,276,800 字节（320 KiB 的 10 倍，小于 4 MB 上限）。服务端返回 200 + `nextExpectedRanges`（以它为准），最后一块返回 201。
5. 任一块失败：429 / 5xx / 网络中断 → 等待（Retry-After 优先）→ `GET uploadUrl` 取得服务端的续传位置 → 从该位置继续；最多重试 4 次。
6. 全部上传后 `GET /me/messages/{id}/attachments` 确认附件已挂到草稿（找不到附件则取消发送；大小不一致只记警告）。
7. `POST /me/messages/{id}/send` 发送草稿。
8. 失败：取消上传会话、删除草稿（已发出的邮件不会被删），然后抛出带诊断信息的错误。

**避免重复发送**：发送类请求（`sendMail`、发送草稿）只在 429 / 503（服务器明确没处理）时重试；500 / 502 / 504 和网络中断**不自动重试**。若在发送确认前网络中断，错误提示明确说「邮件可能已经发出，请先检查已发送邮件，不要立刻重复发送」。界面发送期间按钮被禁用。

## 5. 错误诊断

错误信息 = 中文 / 德文说明 + 一行诊断：`[stage=… | HTTP … | code=… | message=… | request-id=… | client-request-id=… | scopes=Mail.Send,User.Read]`。
每个请求带 `client-request-id`，响应里的 `request-id` 可以交给微软支持查询。
阶段：`login`、`send_mail`、`create_draft`、`create_upload_session`、`upload`、`verify`、`send_draft`。
对 401 / 403 / 404 / 413 / 429 / 5xx、缺权限、网络中断、附件未挂上，各有明确提示。
诊断日志文件：`%APPDATA%\NoodleFunFinance\graph.log`（只含上述诊断字段，不含令牌；上传地址只记录主机名）。

## 6. 自动化测试结果（代码测试，不是真实 Microsoft 365）

运行：`python -m unittest discover -s tests -v`；结果：**32 项全部通过**。

| 要求的测试项目 | 对应测试 | 结果 |
|---|---|---|
| 普通邮件（无附件） | `test_no_attachment` | 通过（sendMail，无附件） |
| 小附件 1 MB | `test_small_1mb_inline` | 通过（走 sendMail，不建草稿） |
| 阈值附近 2.5 MB | `test_threshold_exactly_inline_max_uses_sendmail` / `…plus_one_byte_uses_upload_session` | 通过（2,500,000 → sendMail；2,500,001 → 上传会话） |
| 大附件 8.6 MB | `test_large_8_6mb` | 通过（3 块，Content-Range 连续，内容 SHA-256 一致，上传请求无 Authorization，进度到 100%） |
| 较大附件 20 MB | `test_large_20mb` | 通过（7 块） |
| 无效 Token | `test_invalid_token_401_asks_relogin` | 通过（401，提示重新登录） |
| 缺少权限 | `test_missing_mail_readwrite_detected_before_calling_graph` 等 | 通过（提示缺 Mail.ReadWrite，且不发出任何请求） |
| 复现原 403 | `test_root_cause_original_code_gets_403_with_send_only_token` | 通过：旧代码 + 只有 Mail.Send 的令牌 + 大附件 → `HTTP 403: Access is denied…`；小附件同令牌可成功 |
| 其他 | 429 / Retry-After、429 重试耗尽、503 重试、502 不重试、发送时断线不重发、分块断线续传、分块 503 重试、上传失败清理草稿和会话、附件未挂上则不发、413 / 404 / 5xx 提示、网络不可达、日志无令牌和上传凭证、令牌缓存缺权限时丢弃并重新登录等 | 全部通过 |

**这些测试跑在本地假 Graph 服务器上，验证的是代码逻辑和协议流程，不能说明真实 Microsoft 365 发送已经成功。**

## 7. 真实环境测试（需要在你的 Windows 电脑和 office@noodlefun.at 上做）

1. 安装依赖：`pip install -r requirements.txt`（含 `msal`、`requests`、`pypdf`），或使用新打包的安装程序。
2. 打开程序 →「文件 → 月底打包发送邮件…」：Client ID、Tenant ID 保持不变；发送方式选 Microsoft 365。
3. 如果登录状态显示「缺少权限」，点「退出登录」，再点「登录 Microsoft 365」，在授权页面点**接受**（需要同意 Mail.Send、Mail.ReadWrite、User.Read）。如果出现「需要管理员批准」，请让租户管理员在 Entra 里「授予管理员同意」。
4. 登录成功的提示里应出现：`Mail.Send, Mail.ReadWrite, User.Read`。
5. 测试：先发一封只有一个小文件的 ZIP（< 2.5 MB）；再发 8.6 MB 左右的 ZIP；最后试 20 MB 左右（受邮箱 / 租户的最大邮件大小限制，Exchange Online 默认约 35 MB，实际以你们租户设置为准）。
6. 发送期间窗口底部显示「正在上传附件 xx%」。到收件箱确认邮件和附件；发件邮箱的「已发送邮件」里也应有一份。
7. 失败时把错误提示最后一行方括号里的诊断信息（stage、HTTP、code、request-id）发给我；也可以发 `%APPDATA%\NoodleFunFinance\graph.log`。

## 8. 发现的其他相关问题（未擅自修改）

- 令牌缓存和邮箱密码依赖 Windows DPAPI；在非 Windows 环境（如测试机）无法保存，只会每次重新登录。
- 租户可能限制「用户同意」，这种情况只能由管理员在 Entra 授予同意，代码无法绕过。
- `mail_ui` 在发送前会打包 ZIP 到临时目录，发送后没有删除临时 ZIP（`nff_mail_*`），长期使用会占磁盘。这与本次问题无关，未改动。
