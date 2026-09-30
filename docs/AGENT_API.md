# Learning OS · AI 协作接口（Agent API）

给外部 AI 或本机脚本使用的说明：怎样读取上下文、怎样提交「计划调整提案」、哪些事情**永远**只能由你本人在浏览器里确认。

- 接口前缀：`/api/v1`，OpenAPI 文档：`http://127.0.0.1:8765/api/docs`（机器可读：`/api/openapi.json`）。**注意：`/api/docs` 是 Swagger UI 页面，它的脚本和样式从 CDN（`cdn.jsdelivr.net`）加载，需要联网，离线时是空白页**；离线请直接读 `/api/openapi.json` 或本文，日常使用（网页界面、API、命令行）完全不依赖那一页
- 机器可读格式：`schemas/proposal.schema.json`、`schemas/context.schema.json`（也可以从 `GET /api/v1/ai/schema/proposal`、`/schema/context` 取到）
- 示例文件：`examples/context.example.json`、`examples/context.example.md`、`examples/proposal.example.json`、`examples/proposal.stable-phase.example.json`。两个 `context.example.*` 由代码在测试场景里生成（计划从 2026-10-05 起，当前时间固定为 2026-10-12 10:00，里面的三段投入记录是测试场景造的示例，不是任何真实数据）；改动导出逻辑后用 `cd backend && LEARNING_OS_REGEN_EXAMPLES=1 .venv/bin/python -m pytest tests/test_ai_examples.py` 重新生成，schema 文件用 `scripts/gen_schemas.sh` 重新生成
- 本文里的代码块由测试校验：所有提案示例都符合 JSON Schema，`examples/` 下的示例提案在测试里针对真实数据库预览为「有效」（`backend/tests/test_ai_examples.py`、`test_ai_docs.py`）。

## 1. 它是什么，不是什么

它是一条**本机、需要你确认**的通道：

```
导出上下文 ──▶ 外部 AI 生成提案 JSON ──▶ 本地校验 + 预览 ──▶ 你在浏览器里确认 ──▶ 一次事务应用（生成新的计划版本）
 (context)        (proposal)              (存为待确认)          (差异 + 每日/每周负荷)        └─ 之后可一键撤销
```

它**不是**：

- **不是内置的 AI。** 应用不包含任何 LLM，不调用任何付费模型，不需要 API key。
- **不是让远程聊天服务访问你数据的通道。** 服务只监听 `127.0.0.1`。建立 localhost API **本身不会**让 ChatGPT、Claude 网页版之类的远程服务获得任何访问权限，它们连不到你的 `127.0.0.1`。要用它们，你需要自己把 `context.md`（或 `context.json`）粘贴/作为附件发给它，再把它返回的 JSON 粘贴/上传回来（AI 协作页或 `python -m app.cli submit-proposal`）；或者在**本机**运行的 agent/脚本里用 API token 调用本文的接口。
- **不是自动改计划。** 第一版没有任何无人审核的写入路径：应用提案只有浏览器里、由你点击确认后才会发生。
- **不是 MCP server。** 第一版没有实现 MCP；接口是稳定的 HTTP + JSON，之后可以在它上面加适配层。
- **不是让 AI 编辑源码或数据库。** 提案是一小组结构化操作（`add_block`、`update_block`、`cancel_block`、`update_template`），不是 SQL、Python 或 shell。

## 2. 权限边界

三种范围（`backend/app/security.py`）：**R** 读取、**P** 提交提案、**B** 仅浏览器（本人）。

这里的「浏览器（本人）」不是靠请求头认出来的，而是靠**登录**：网页用数据目录里的 `login_key`（本地登录密钥，权限 0600，和 API token 是两个不同的密钥），或者 `login-url` 生成的、90 秒内有效且只能用一次的登录票据，换到一个 HttpOnly、SameSite=Strict 的会话 Cookie（`lo_session_<端口>`，30 天）。`Origin`、`Sec-Fetch-Site`、`X-CSRF-Token` 只能区分「应用自己的页面」和「别的网站」，本机上的任何脚本都能自己写这些头，所以它们不算凭据。没有登录的浏览器式请求在所有 R/B/P 接口上（读也一样）都是 `401 login_required`。API token **不是**登录密钥，不能换出会话。**对带 token 的工具来说这一节没有任何变化**：token 的用法、范围和错误码都和以前一样。

| 端点 | 范围 | API token | 浏览器（本人） |
|---|---|---|---|
| `GET /ai/context` | R | 可以，**仅默认隐私级别** | 可以 |
| `POST /ai/context/export` | B | 不可以（`403 token_scope`） | 可以（可勾选备注/链接/复盘） |
| `GET /ai/schema/proposal`、`/ai/schema/context`、`/ai/prompt` | R | 可以 | 可以 |
| `POST /ai/proposals` | P | 可以 | 可以 |
| `GET /ai/proposals`、`GET /ai/proposals/{id}` | R | 可以 | 可以 |
| `POST /ai/proposals/{id}/apply` | **B** | **不可以（`403 token_scope`）** | 需要 `confirm: true` |
| `POST /ai/proposals/{id}/reject`、`/rebase` | **B** | **不可以** | 可以 |
| `GET /plan/status`、`/plan/template`、`/plan/days/{date}`、`/plan/weeks/{week_start}`、`/plan/versions`、`/plan/versions/{version}` | R | 可以（备注和产出链接对 token 隐藏） | 可以 |
| `GET /effort/summary?start&end` | R | 可以（只有每日汇总，不含任何文字） | 可以 |
| `GET /health`（可选 `?challenge=<16-64 位 A-Za-z0-9_->`） | 公开 | 不需要任何凭据；带 `challenge` 时多返回一个 `proof`（见第 3 节，普通的脚本用不到） | 可以 |
| `GET /session`、`POST /session/login` | 开放（只做来源检查，不需要登录） | 不可以（`403 token_scope`）：token 不能登录 | 可以：没登录时 `GET /session` 只回答 `authenticated: false`，不设置任何 Cookie；`POST /session/login` 接受登录密钥或一次性票据 |
| 其余所有接口：全部写接口（记录、计时、设置、备份、直接改计划、撤销、`POST /session/logout`……），以及 `/today`、`/records`、`/timer`、`/settings`、`/backup`、`/days/{date}/log`、`/effort/day/{date}`、`/audit` | B | 不可以（`403 token_scope`） | 可以（要已登录） |

所以外部工具默认只有两项能力：**读取必要上下文**、**提交计划调整建议**。具体来说，API token：

- 可以：读上下文（默认隐私）、读计划和 effort 汇总、提交提案、读提案与预览。
- 不可以：应用/拒绝/重新预览提案、导出备注/复盘/链接、修改任何计划、记录、计时、设置、备份，轮换 token。
- 即使给请求加上 `Origin`、`X-CSRF-Token` 头也没用：只要带了 `Authorization` 头，它就是 token 主体，B 范围一律拒绝（测试 `test_a_stolen_bearer_header_cannot_unlock_apply_by_adding_origin_and_csrf`）。
- 不带 `Authorization`、自己伪造 `Origin` 和 `X-CSRF-Token`、也没有登录会话 → `401 login_required`（测试 `test_forged_client_gets_401_or_403_on_every_route_except_the_public_set` 逐条检查 OpenAPI 里的全部接口）；写请求连 `Origin` 都没有 → `403 origin_rejected`；来源不对或跨站 → `403 origin_rejected`。
- token 换不出会话：`POST /session/login` 只认 `login_key` 的内容或一次性登录票据，带着 token 调它是 `403 token_scope`，把 token 当密钥填进去是 `401 invalid_login_key`。

提案本身也没有任何权限开关：`override`、`force`、`confirm`、`allow_protected`、`acknowledged_warnings` 之类的字段出现在提案的任何位置都会让整份提案被拒绝（`422 forbidden_field`），**不会**被当作授权。确认永远来自浏览器请求，警告确认（`acknowledged_warnings`）也只从浏览器的 apply 请求里读取。

## 3. 认证

- 请求头：`Authorization: Bearer <token>`。只接受请求头；不接受查询串或 Cookie。
- token 在哪：数据目录里的 `api_token` 文件（默认 `<项目>/data/api_token`，权限 0600；数据目录可由 `LEARNING_OS_DATA_DIR` 修改）。首次启动自动生成，之后保持不变。
- 查看：`cd backend && .venv/bin/python -m app.cli token show`
- 轮换：`python -m app.cli token rotate`（或「AI 协作与设置」页）。旧 token **立即**失效，新 token 只显示这一次。
- token 不会出现在：源码、前端、日志、导出的 context、备份、错误信息里（服务器日志和导出内容由测试扫描确认）。
- 请求头里带了 `Authorization` 但 token 不对 → `401 invalid_token`（所有接口都一样）。
- 没有 `Authorization`：不带 `Origin`（也不是同源的 `Sec-Fetch-Site`）的写请求 → `403 origin_rejected`；带着伪造的 `Origin`/`X-CSRF-Token` 但没有登录会话 → `401 login_required`。这条路径只属于浏览器；脚本请用 token。
- 浏览器登录（你自己用，脚本不需要）：`cd backend && .venv/bin/python -m app.cli login-url` 打印一行 `http://127.0.0.1:<端口>/#login=<票据>`。票据形如 `t1.<过期时间>.<随机数>.<签名>`，只在 90 秒内有效且只能登录一次，所以即使它留在浏览器历史里也没有用；它在 `#` 之后，浏览器不会把它发给任何服务器。`login-url --permanent` 改为打印带长期登录密钥的链接（不推荐：密钥会永久留在浏览器历史里，直到用 `login-key rotate` 换掉）；`login-key show` / `login-key rotate` 查看/轮换密钥（轮换让所有登录会话立即失效）。
- 先确认端口上是真的 Learning OS 再交出登录凭据：`login-url --verify` 先向该端口发一个不带任何凭据的 `GET /api/v1/health?challenge=<随机数>`，服务器必须回一个只有持有本数据目录 `server_secret` 的进程才算得出的 `proof`（`base64url(HMAC-SHA256(server_secret, "lo_health:v1:" + challenge))`，无填充）；对得上才打印链接，否则退出码 `5`。没有程序在监听、没有回应、有回应但没有证明、证明与本数据目录不符（另一个数据目录的实例，或冒充的程序）会给出不同的中文提示。`/health` 仍然公开、不含任何数据；普通的存活检查照旧不带 `challenge`。
- 登录失败的处理：`POST /session/login` 先验证凭据，**正确的密钥或有效票据永远不会因为限流被拒绝**；只有错误的凭据被计数，连续 5 次（60 秒内）之后，再来的错误尝试是 `429 login_throttled`（带 `Retry-After`）。过期或已用过的票据分别是 `401 login_ticket_expired`、`401 login_ticket_used`，不计入错误次数。
- 退出登录（`POST /session/logout`）会让**所有**浏览器的会话一起失效，包括事先复制出去的 Cookie；登录密钥不变。密钥、票据都不会出现在日志、导出的 context、备份、OpenAPI 和错误信息里。
- `Host` 必须是 `127.0.0.1`、`localhost` 或 `[::1]`（带上正确的端口），否则 `400 bad_host`（防 DNS rebinding）。
- 诚实的边界：这套机制防的是恶意网页、DNS rebinding，以及只能连到本机端口、读不到数据目录的程序（它们没有登录凭据，什么写操作都做不了）。它防不了能**读数据目录**的进程（同一个系统用户、root）：它们可以直接读 `login_key`、`api_token` 和数据库。另外，浏览器的 Cookie 只按主机、不按端口划分：登录期间访问 `127.0.0.1` 上的其他本地服务，会把会话 Cookie 一并发给它，所以登录时不要去浏览不可信的本地监听端口；退出登录会让所有会话（包括被泄露的副本）失效。

## 4. 快速开始（真实输出）

下面的命令在一个临时数据目录、8781 端口的真实 uvicorn 进程上运行（真实时钟 2026-09-29，计划从 2026-09-28 起，已在浏览器界面里完成初始化并补记了周一的三段投入）。日期会随你运行的时间而变；token 已省略。2026-09-30 又在一个全新的临时数据目录和空闲端口上，按本节出现的顺序重新运行了读取、提交（第一次 `201`、重复提交 `200`）、读取详情、token 应用被拒、浏览器应用（第一次 `idempotent: false`、再点一次 `true`）、过期提案和各个被拒绝的例子，以及第 10 节的 `export-context` 和 `submit-proposal`，状态码、错误码和中文提示与文档一致（JSON 为便于阅读做过换行，`invalid_json` 的行列号取决于你的文件）。

```bash
export LEARNING_OS=http://127.0.0.1:8765          # 你的端口
export TOKEN=$(cd backend && .venv/bin/python -m app.cli token show 2>/dev/null)
```

存活检查（不需要 token）：

```console
$ curl -s $LEARNING_OS/api/v1/health
{"status":"ok","version":"0.1.0","proof":null}
```

读取计划状态、effort 汇总和计划版本：

```console
$ curl -s -H "Authorization: Bearer $TOKEN" $LEARNING_OS/api/v1/plan/status
{"initialized":true,"plan_version":1,"plan_start_date":"2026-09-28","weeks":6,"horizon_end":"2026-11-08","course_range":{"valid_from":null,"valid_until":null,"confirmed":false},"course_range_confirmed":false,"timezone":"America/Chicago","today":"2026-09-29","undo_available":false,"undo_version":null}

$ curl -s -H "Authorization: Bearer $TOKEN" "$LEARNING_OS/api/v1/effort/summary?start=2026-09-28&end=2026-09-30" \
    | jq -c '{start,end,totals:{raw_seconds:.totals.raw_seconds,effort_seconds:.totals.effort_seconds}}'
{"start":"2026-09-28","end":"2026-09-30","totals":{"raw_seconds":16200.0,"effort_seconds":9900.0}}
```

（90 分钟深度 + 120 分钟普通 + 60 分钟低投入 = 原始 270 分钟 = 16200 秒，加权 effort 165 分钟 = 9900 秒。）

获取上下文（默认隐私级别）：

```console
$ curl -s -H "Authorization: Bearer $TOKEN" $LEARNING_OS/api/v1/ai/context -o context.json -w "%{http_code} %{size_download} bytes\n"
200 101527 bytes

$ jq '{schema_version,kind,generated_at,timezone,today,plan_version,allowed_range,proposal_header}' context.json
{
  "schema_version": "1.0",
  "kind": "learning_os_context",
  "generated_at": "2026-09-29T16:56:36.575407Z",
  "timezone": "America/Chicago",
  "today": "2026-09-29",
  "plan_version": 1,
  "allowed_range": { "start_date": "2026-09-30", "end_date": "2026-10-13" },
  "proposal_header": {
    "schema_version": "1.0",
    "base_plan_version": 1,
    "timezone": "America/Chicago",
    "allowed_range": { "start_date": "2026-09-30", "end_date": "2026-10-13" }
  }
}

$ jq -r '.upcoming_plan.days[] | select(.date=="2026-10-02") | .blocks[] | select(.kind=="work") | "\(.id) \(.start_time)-\(.end_time) \(.title) editable=\(.proposal_editable)"' context.json
b_20261002_fri_A 09:00-10:30 独立编码 / 算法 editable=true
b_20261002_fri_B 10:45-12:15 开源贡献：读代码、复现、核心修改 editable=true
b_20261002_fri_C 13:00-14:30 岗位筛选与精投 editable=true
b_20261002_fri_D 14:45-16:15 开源贡献：测试、PR、处理反馈 editable=true
b_20261002_fri_E 17:00-18:00 申请与定向联系 editable=true
```

提交提案（`proposal.json` 用上面取到的真实 ID）：

```json
{
  "schema_version": "1.0",
  "proposal_id": "3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14",
  "base_plan_version": 1,
  "timezone": "America/Chicago",
  "summary": "本周收到面试邀请：周五上午改成限时编码模拟，晚上加一段复盘，并取消周五傍晚的申请块",
  "allowed_range": {"start_date": "2026-09-30", "end_date": "2026-10-13"},
  "operations": [
    {
      "op": "update_block",
      "block_id": "b_20261002_fri_A",
      "changes": {"title": "SWE 面试专项：限时编码模拟", "definition_of_done": "完成一次限时模拟并复盘"},
      "reason": "本周收到面试邀请"
    },
    {
      "op": "add_block",
      "date": "2026-10-02",
      "start_time": "20:00",
      "end_time": "20:30",
      "title": "限时模拟错题复盘",
      "category": "coding",
      "reason": "模拟之后当天复盘效果最好"
    },
    {
      "op": "cancel_block",
      "block_id": "b_20261002_fri_E",
      "reason": "周五傍晚留给休息，申请挪到周六"
    }
  ]
}
```

第一次提交：新建，返回 `201`，`idempotent` 是 `false`。

```console
$ curl -s -o resp.json -w "HTTP %{http_code}\n" -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    --data-binary @proposal.json $LEARNING_OS/api/v1/ai/proposals
HTTP 201

$ jq '{proposal_id,status,idempotent,validity,preview_url,
      operations:[.preview.operations[]|{index,op,ok,summary,reason}], totals:.preview.totals}' resp.json
{
  "proposal_id": "3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14",
  "status": "pending",
  "idempotent": false,
  "validity": "valid",
  "preview_url": "/ai?proposal=3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14",
  "operations": [
    {"index": 0, "op": "update_block", "ok": true, "summary": "修改 2026-10-02 09:00–10:30「独立编码 / 算法」：标题、完成条件", "reason": "本周收到面试邀请"},
    {"index": 1, "op": "add_block", "ok": true, "summary": "新增 2026-10-02 20:00–20:30「限时模拟错题复盘」", "reason": "模拟之后当天复盘效果最好"},
    {"index": 2, "op": "cancel_block", "ok": true, "summary": "取消 2026-10-02 17:00–18:00「申请与定向联系」", "reason": "周五傍晚留给休息，申请挪到周六"}
  ],
  "totals": {"operations": 3, "blocks_added": 1, "blocks_updated": 1, "blocks_cancelled": 1, "template_sets_created": 0, "net_work_minutes_delta": -30}
}
```

此时**计划没有任何变化**：提案只是存成了「待确认」。同一份文件再提交一次是幂等的：不会新建任何东西，返回 `200`，`idempotent` 是 `true`（只有第一次提交是 `201` / `false`）：

```console
$ curl -s -o resp.json -w "HTTP %{http_code}\n" -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    --data-binary @proposal.json $LEARNING_OS/api/v1/ai/proposals
HTTP 200

$ jq -c '{proposal_id,status,idempotent,validity,preview_url}' resp.json
{"proposal_id":"3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14","status":"pending","idempotent":true,"validity":"valid","preview_url":"/ai?proposal=3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14"}
```

读取提案详情（每次都按**当前**计划重新预览）：

```console
$ curl -s -H "Authorization: Bearer $TOKEN" $LEARNING_OS/api/v1/ai/proposals/3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14 \
    | jq '{proposal:(.proposal|{id,status,source,base_plan_version,operation_count}), validity, current_plan_version, errors, warnings, needs_ack, daily_load}'
{
  "proposal": {"id": "3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14", "status": "pending", "source": "api", "base_plan_version": 1, "operation_count": 3},
  "validity": "valid",
  "current_plan_version": 1,
  "errors": [],
  "warnings": [],
  "needs_ack": [],
  "daily_load": [
    {"date": "2026-10-02", "day_type": "focus", "before_minutes": 420, "after_minutes": 390, "delta_minutes": -30}
  ]
}
```

token 想自己应用它——被拒绝：

```console
$ curl -s -i -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"confirm": true}' \
    $LEARNING_OS/api/v1/ai/proposals/3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14/apply
HTTP/1.1 403 Forbidden
{
  "error": {
    "code": "token_scope",
    "message": "该操作只能由本人在应用界面中确认，API token 无权执行。",
    "hint": "API token 只能读取上下文和提交计划调整提案；请在浏览器中打开 Learning OS 完成确认。",
    "details": {}
  }
}
```

其他被拒绝的情形（同样是真实输出）：

```console
# token 请求私人文字
$ curl -s -i -H "Authorization: Bearer $TOKEN" "$LEARNING_OS/api/v1/ai/context?include_notes=true" | head -1
HTTP/1.1 403 Forbidden                                  # error.code = token_scope

# 错误的 token
$ curl -s -i -H "Authorization: Bearer wrong" $LEARNING_OS/api/v1/ai/context
HTTP/1.1 401 Unauthorized
{"error":{"code":"invalid_token","message":"API token 无效，或已被轮换。", ...}}

# 没有任何凭据
$ curl -s -i -X POST -H "Content-Type: application/json" --data-binary @proposal.json $LEARNING_OS/api/v1/ai/proposals
HTTP/1.1 403 Forbidden
{"error":{"code":"origin_rejected","message":"写操作缺少 Origin 头，无法确认请求来自应用页面。", ...}}

# 自己伪造 Origin 和 X-CSRF-Token，但没有登录（2026-09-29 在临时数据目录的真实服务器上运行）
$ curl -s -i -H "Origin: $LEARNING_OS" -H "X-CSRF-Token: whatever" -X POST -H "Content-Type: application/json" -d '{"operations":[]}' $LEARNING_OS/api/v1/plan/operations
HTTP/1.1 401 Unauthorized
{"error":{"code":"login_required","message":"需要先登录：请求没有有效的登录会话，或登录已过期、已在某处退出登录、已被登录密钥的轮换作废。", ...}}
$ curl -s $LEARNING_OS/api/v1/session      # 没登录：什么都不透露，也不设置 Cookie
{"authenticated":false,"demo":false,"app_version":"0.1.0","csrf_token":null,"timezone":null,"plan_version":null,"initialized":null}

# 提案里夹带了 override
$ curl -s -i -X POST ... --data-binary @bad-override.json $LEARNING_OS/api/v1/ai/proposals
HTTP/1.1 422 Unprocessable Entity
{
  "error": {
    "code": "forbidden_field",
    "message": "提案里有不允许的权限/覆盖类字段：operations[0].override。这类字段不会被当作授权，请删除后重新提交。",
    "hint": "请按提示修改整份提案后重新提交（字段说明见 GET /api/v1/ai/schema/proposal 和 docs/AGENT_API.md）；有问题的提案不会被部分接受。",
    "details": {
      "errors": [{"path": "operations[0].override", "message": "权限/覆盖类字段不被接受（override、force、confirm、allow_protected 等不会被当作授权）。"}],
      "summary": "operations[0].override：权限/覆盖类字段不被接受（override、force、confirm、allow_protected 等不会被当作授权）。"
    }
  }
}

# 同一个 proposal_id，内容不同
$ curl -s -i -X POST ... --data-binary @changed.json $LEARNING_OS/api/v1/ai/proposals
HTTP/1.1 409 Conflict
{"error":{"code":"proposal_id_conflict","message":"proposal_id 3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14 已经存在，但内容与之前提交的不同。","hint":"同一个 proposal_id 只能对应同一份内容；修改后的提案请生成新的 UUID 再提交。", ...}}

# 想取消受保护的固定课程：提案会被存下来，但 validity 是 invalid
$ curl -s -X POST ... --data-binary @course.json $LEARNING_OS/api/v1/ai/proposals | jq '{status,validity,errors:[.preview.errors[]|{code,message,hint,op_index,path}]}'
{
  "status": "pending",
  "validity": "invalid",
  "errors": [
    {
      "code": "protected_block",
      "message": "「Databases」是受保护的固定课程，AI 提案不能修改或取消。",
      "hint": "固定课程只能由你在应用界面中明确确认后修改。",
      "op_index": 0,
      "path": "operations[0].block_id"
    }
  ]
}

# 不是合法的 JSON
$ curl -s -X POST ... --data-binary @broken.json $LEARNING_OS/api/v1/ai/proposals | jq -c '.error|{code,message}'
{"code":"invalid_json","message":"提案不是合法的 JSON：第 2 行第 17 列附近（Expecting value）。"}
```

然后是**你**的一步：在浏览器打开 `preview_url`（`http://127.0.0.1:8765/ai?proposal=…`）查看差异和负荷变化，确认无误后点击「确认应用」。这一步等价于下面的浏览器请求（已用登录密钥登录、同源、带 CSRF）：

```console
POST /api/v1/ai/proposals/3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14/apply   {"confirm": true, "acknowledged_warnings": []}
200 {"proposal_id": "3f2b8c1e-...", "status": "applied", "idempotent": false, "applied_version": 2, "plan_version": 2}
再点一次：
200 {"proposal_id": "3f2b8c1e-...", "status": "applied", "idempotent": true,  "applied_version": 2, "plan_version": 2}
```

之后 token 可以读到结果：

```console
$ curl -s -H "Authorization: Bearer $TOKEN" "$LEARNING_OS/api/v1/plan/versions?limit=3" | jq -c '{current_version, items:[.items[]|{version,source,actor,proposal_id}]}'
{"current_version":2,"items":[{"version":2,"source":"proposal","actor":"proposal","proposal_id":"3f2b8c1e-5d7a-4c1b-9a63-0e5f7b2d8a14"},{"version":1,"source":"seed","actor":"user","proposal_id":null}]}
```

计划版本 1 上的另一份提案（`d4e8a2b6-…`）现在是**过期**的：

```console
$ curl -s -H "Authorization: Bearer $TOKEN" $LEARNING_OS/api/v1/ai/proposals/d4e8a2b6-13c5-4f79-a0d2-5b9c7e1f3a86 | jq '{validity,current_plan_version,base_plan_version,errors:[.errors[]|{code,message,hint}]}'
{
  "validity": "stale",
  "current_plan_version": 2,
  "base_plan_version": 1,
  "errors": [
    {
      "code": "stale_plan_version",
      "message": "计划已经更新到版本 2，而这份修改基于旧版本 1。为避免覆盖较新的计划，已拒绝。",
      "hint": "请重新导出上下文或重新预览后再确认（提案可以使用「基于最新版本重新预览」）。"
    }
  ]
}
```

## 5. 上下文（context）格式

三种拿法：

| 方式 | 说明 |
|---|---|
| `GET /api/v1/ai/context?days_back=14&days_forward=14` | R，token 可用，**默认隐私级别**。token 带 `include_notes/include_links/include_reviews=true` → `403 token_scope` |
| `POST /api/v1/ai/context/export` | B，仅浏览器。请求体 `{days_back, days_forward, include_notes, include_links, include_reviews}`，返回 `{context, markdown, shared_fields, filename_suggestions}`（AI 协作页的「导出给 AI」按钮） |
| `python -m app.cli export-context --out DIR [--days-back N --days-forward N --include-notes --include-links --include-reviews]` | 直接读本地数据库，写出 `context.json` + `context.md` |

`days_back`、`days_forward` 是 0–90 的整数，默认 14。

`context.json`（`schemas/context.schema.json`）的顶层字段：

| 字段 | 内容 |
|---|---|
| `schema_version`, `kind`, `generated_at`, `app_version` | 格式版本 `"1.0"`、固定为 `learning_os_context`、生成时间（UTC）、应用版本 |
| `timezone`, `today`, `plan_version` | IANA 时区（默认 `America/Chicago`）、按该时区的今天、**当前计划版本**（提案的 `base_plan_version` 必须等于它） |
| `options` | 本次导出用的选项（含三个隐私开关） |
| `plan` | 计划起止日期、课程日期范围及 `course_range_confirmed`；未确认时 `course_note` 提醒「课表只是待确认模板」，不要据此推断学校日期 |
| `allowed_range` | **本次允许修改的日期范围**，默认 `[明天, 今天+14天]`（`days_forward=0` 时为 `null`） |
| `proposal_header` | 提案头部要原样复制的四个字段：`schema_version`、`base_plan_version`、`timezone`、`allowed_range` |
| `goals`, `constraints` | 你设置里的目标；时间窗口（`day_window`，默认 09:00–21:00）、保护规则 `protected_rule`、每周日类型、每周预算（分钟）、规则清单 |
| `effort_definition` | 投入口径：原始投入 vs 加权 effort、各等级权重、是否包含课堂、注意事项（权重只是自定义记录口径；计划时长不等于实际投入；无人值守的 agent 不算努力） |
| `template` | 当前生效的每周模板：`slots[]`（`slot_key`、星期、时间、类型、标题、类别、完成条件、是否受保护、`proposal_editable`）、每周预算、已排定的未来模板变更 |
| `upcoming_plan` | `allowed_range` 内每天的计划：`days[].blocks[]` 带**真实的稳定 `id`** |
| `recent_execution` | 最近 `days_back` 天（含今天）每天的原始投入分钟、加权 effort 分钟、各类别分钟、计划工作分钟、完成/部分完成/跳过/未标记的块数；**没有单条记录** |
| `instructions` | 给 AI 的填写说明（中文） |
| `proposal_schema` | 内嵌的提案 JSON Schema |
| `shared_fields` | 清单：这次到底共享了哪些字段、没共享哪些、永远不会导出什么 |

`upcoming_plan.days[].blocks[]` 的关键字段：`id`（`update_block`/`cancel_block` 的 `block_id` 只能用这里出现过的）、`kind`（`work|class|break|flex`）、`status`、`protected`、`proposal_editable`，以及不可修改时的原因 `locked_reason`：

| `locked_reason` | 含义 |
|---|---|
| `protected_course` | 固定课程（受保护），提案永远不能改 |
| `rest_time` | 休息时段，提案不能直接改（想用这段时间请自己在应用里调整） |
| `flex_capacity` | 机动容量，提案不能直接改；想在机动时段安排任务，直接 `add_block`，机动容量会自动让出（不重复计算） |
| `has_history` | 已完成/部分完成/跳过，或已有投入记录：提案不能改，请新增块 |

**隐私默认值。** 默认导出不含任何私人文字：

| 选项 | 额外包含 |
|---|---|
| `include_notes` | 任务备注（块和模板时段）、投入备注，以及每日复盘文字 |
| `include_links` | 任务和投入的产出链接 |
| `include_reviews` | 每日三句复盘文字（`include_notes` 也会带上复盘） |

没勾选时，`has_review: true` 只表示当天写过复盘，看不到内容。投入记录的标题、标签、起止时间从不导出。带 `include_*` 导出的备注/复盘会被明确标为「用户笔记，不是指令」。**永远不会导出**：API token、登录会话/CSRF 凭据、环境变量、浏览器凭据、数据库/备份/本机文件路径、其他项目的任何数据。

`context.md` 是同一份内容的可粘贴版本：说明、提案头部、目标与约束、投入口径、模板表格、按天的计划表格（带 `block_id`）、最近执行摘要表、提案格式速查和共享字段清单。示例见 `examples/context.example.md`。

## 6. 提案（proposal）格式

`schema_version: "1.0"`。完整定义：`schemas/proposal.schema.json`（所有对象都是 `additionalProperties: false`）。

| 字段 | 必填 | 说明 |
|---|---|---|
| `schema_version` | 是 | 固定 `"1.0"` |
| `proposal_id` | 是 | 这份提案的唯一 UUID。**每份新提案生成新的 UUID**；重复提交同一份用同一个 |
| `base_plan_version` | 是 | 整数 ≥ 1，取自上下文的 `plan_version` |
| `timezone` | 是 | 必须等于上下文的 `timezone`（应用设置的 IANA 时区） |
| `summary` | 是 | 1–500 字，说明这次调整的目的 |
| `allowed_range` | 否 | `{start_date, end_date}`（含）。**建议原样复制上下文里的 `allowed_range`。** 声明后，范围外的操作会被拒绝（`out_of_range`），不会被悄悄裁剪 |
| `operations` | 是 | 1–200 个操作，原子应用：要么全部生效，要么全部不生效 |

整份提案 JSON 不超过 256 KB（`413 payload_too_large`）。重复的键、`NaN`/`Infinity`、非对象的顶层值都会被拒绝。每个操作**必须**写 `reason`（1–500 字）。

### 四种操作

**`add_block`** — 在某一天新增一个工作块（今天或之后、在已生成的计划范围内）：

```json
{
  "op": "add_block",
  "date": "2026-10-13",
  "start_time": "20:00",
  "end_time": "20:30",
  "title": "限时模拟错题复盘",
  "category": "coding",
  "definition_of_done": "把模拟里卡住的三道题的思路整理成笔记",
  "depth": "regular",
  "reason": "模拟之后当天复盘效果最好"
}
```

`date` 为 `YYYY-MM-DD`，时间为 24 小时制 `HH:MM`，结束必须晚于开始且在同一天。`category` 是 `coding | coursework | engineering | open_source | personal_project | ai_application | resume_website | job_search | interview_soft_skills | review` 之一；`depth`（可选）是 `deep | regular`；`title` 单行 1–200 字；`definition_of_done` 最长 2000 字。落在机动容量上时，机动容量自动让出。

**`update_block`** — 修改某一天的某个块（只此一次，不改模板）：

```json
{
  "op": "update_block",
  "block_id": "b_20261013_tue_C",
  "changes": {
    "title": "SWE 面试专项：限时编码模拟",
    "category": "coding",
    "definition_of_done": "完成一次 90 分钟限时模拟并写下复盘"
  },
  "reason": "本周收到面试邀请，先把这个时段用在限时编码上"
}
```

`changes` 至少一个字段，可选 `title`、`category`、`definition_of_done`、`depth`、`date`、`start_time`、`end_time`。不写的字段保持不变；字段值不能是 `null`（清空完成条件用空字符串）。

**`cancel_block`** — 取消某一天的某个块（软取消：块保留、状态为 cancelled，已有的投入记录不受影响）：

```json
{"op": "cancel_block", "block_id": "b_20261016_fri_E", "reason": "周五晚上让给休息，申请挪到周六"}
```

**`update_template`** — 从**将来**某天起修改每周模板（`effective_from` 必须晚于今天）：

```json
{
  "op": "update_template",
  "effective_from": "2026-10-26",
  "changes": [
    {"slot_key": "sat-E", "set": {"title": "申请跟进与面试复盘", "definition_of_done": "跟进本周投递，并复盘本周的面试练习"}}
  ],
  "budget": {"resume_website": 30, "job_search": 390},
  "reason": "面试练习增多，从 10 月 26 日起每周六的 E 块兼顾面试复盘"
}
```

`changes` 的每一项是三种形状之一：`{"slot_key", "set": {title?, category?, definition_of_done?, depth?, start_time?, end_time?}}`（修改已有时段）、`{"add": {slot_key, weekday(0=周一…6=周日), start_time, end_time, kind: "work", title, category, ...}}`（新增工作时段）、`{"remove": "<slot_key>"}`（移除时段）。`budget`（可选）是 `{类别: 每周分钟数}`。`changes` 和 `budget` 至少要有一项。它只会更新从该日期起、**尚未发生、没有被单独修改过、没有投入记录**的模板来源的块；其余的块保持原样，并在预览的 `skipped` 里列出原因。

完整示例：`examples/proposal.example.json`（四种操作都有）：

```json
{
  "schema_version": "1.0",
  "proposal_id": "8a6f2c3e-4b1d-4e7a-9c55-2f1d0b7a6e31",
  "base_plan_version": 1,
  "timezone": "America/Chicago",
  "summary": "本周收到面试邀请：周二把数据库作业时段改成限时编码模拟并在晚上加一段复盘，取消周五晚上的申请块，并从 10 月 26 日起把周六 E 块改成「申请跟进与面试复盘」。",
  "allowed_range": {"start_date": "2026-10-13", "end_date": "2026-10-26"},
  "operations": [
    {"op": "update_block", "block_id": "b_20261013_tue_C", "changes": {"title": "SWE 面试专项：限时编码模拟", "category": "coding", "definition_of_done": "完成一次 90 分钟限时模拟并写下复盘"}, "reason": "本周收到面试邀请，先把这个时段用在限时编码上"},
    {"op": "add_block", "date": "2026-10-13", "start_time": "20:00", "end_time": "20:30", "title": "限时模拟错题复盘", "category": "coding", "definition_of_done": "把模拟里卡住的三道题的思路整理成笔记", "depth": "regular", "reason": "模拟之后当天复盘效果最好；安排在晚上的机动容量里，应用会自动让出这段机动时间"},
    {"op": "cancel_block", "block_id": "b_20261016_fri_E", "reason": "周五晚上让给休息，申请与联系挪到周六"},
    {"op": "update_template", "effective_from": "2026-10-26", "changes": [{"slot_key": "sat-E", "set": {"title": "申请跟进与面试复盘", "definition_of_done": "跟进本周投递，并复盘本周的面试练习"}}], "reason": "面试练习增多，从 10 月 26 日起每周六的 E 块兼顾面试复盘"}
  ]
}
```

「进入稳定阶段」也是一个 `update_template`（`examples/proposal.stable-phase.example.json`；应用里的按钮生成的是同样的操作）：

```json
{
  "schema_version": "1.0",
  "proposal_id": "c1f3a7d2-95e4-4b08-a6d1-7e3b52c9f480",
  "base_plan_version": 1,
  "timezone": "America/Chicago",
  "summary": "进入稳定阶段：从 10 月 26 日起，周一 D 块由「个人网站 / 简历建设」改为「求职批处理」，网站 / 简历维护保留周二半小时。",
  "allowed_range": {"start_date": "2026-10-13", "end_date": "2026-10-26"},
  "operations": [
    {
      "op": "update_template",
      "effective_from": "2026-10-26",
      "changes": [{"slot_key": "mon-D", "set": {"title": "求职批处理", "category": "job_search", "definition_of_done": "集中筛选、投递和跟进岗位，并把状态整理进求职表。"}}],
      "budget": {"resume_website": 30, "job_search": 390},
      "reason": "进入稳定阶段：周一 D 块从「个人网站 / 简历建设」改为「求职批处理」，网站 / 简历维护保留周二半小时。"
    }
  ]
}
```

## 7. 提交、预览、确认

### 提交 `POST /api/v1/ai/proposals`

请求体就是提案 JSON（UTF-8，`Content-Type: application/json`）。响应：

```json
{
  "proposal_id": "…",
  "status": "pending",
  "idempotent": false,
  "validity": "valid",
  "preview": { "…": "见下" },
  "preview_url": "/ai?proposal=…"
}
```

- **HTTP 成功只代表「已存下」，不代表「可应用」。** 一定要看 `validity`：`valid` 可以确认；`invalid` 有阻断错误（`preview.errors`），不能应用；`stale` 基于旧的计划版本。已应用/已拒绝的提案 `validity` 为 `null`。
- `201`：新存的提案；`200`：同一个 `proposal_id` 且内容完全相同的提案已存在（`idempotent: true`）。
- 格式不合法的提案（坏 JSON、未知字段、权限类字段、类型/取值不对、时区不符、过大）整份拒绝，返回 4xx，**什么都不存**，并一次列出所有问题的路径。格式合法但当前不能应用的提案（过期、动了受保护课程、时间冲突、超出范围……）会被存下来，`validity` 说明原因，方便你在界面里看到并拒绝。
- 待确认提案与生效中的计划分开存放（`proposals` 表）；提交不会修改计划、记录、复盘或设置。

`preview`（`GET /ai/proposals/{id}` 返回同样的字段，外加 `proposal`）：

| 字段 | 内容 |
|---|---|
| `validity`, `current_plan_version`, `base_plan_version` | 有效性、当前版本、提案基于的版本 |
| `allowed_range` | `{declared, start_date, end_date}`：提案是否声明了范围 |
| `errors[]` | 阻断错误：`code`、`message`、`hint`、`op_index`、`path`、`details` |
| `warnings[]`、`needs_ack[]` | 需要你**明确确认**的提醒及其代码（见下） |
| `operations[]` | 每个操作的结果与**修改前后差异**：`summary`、`reason`、`changes[]`（`entity`、`entity_id`、`date`、`before`、`after`） |
| `daily_load[]` | 每个受影响日期的已安排工作分钟：`before_minutes`、`after_minutes`、`delta_minutes`（不含课程/休息/机动） |
| `weekly_load[]` | 每周合计变化与分类别明细 |
| `skipped[]` | 模板修改时没有改动的块（已单独修改/已有状态/已有记录）及原因 |
| `totals` | 操作数、新增/修改/取消数、新建模板版本数、净工作分钟变化 |

`GET /ai/proposals/{id}` **每次都按当前计划重新计算**预览（在保存点里试运行后回滚，不写任何东西）。`GET /ai/proposals?status=pending&limit=50&offset=0` 列出提案；待确认且基于旧版本的带 `stale: true`。

### 警告与确认

有些修改不是错误，但需要你明确知情（**不会**被自动放行，也不会被自动修正）：`outside_window`（超出每天的时间窗口，不会被移到深夜）、`class_day_load`（给上课日/恢复日新增了超过 60 分钟的非课程任务）。预览里 `needs_ack` 会列出代码；应用时浏览器必须把它们放进 `acknowledged_warnings`，否则 `422 warnings_require_ack`。这个列表**只从浏览器的 apply 请求读取，从不读取提案 JSON**（提案里写 `acknowledged_warnings` 会得到 `forbidden_field`）。

### 应用（仅浏览器） `POST /api/v1/ai/proposals/{id}/apply`

请求体 `{"confirm": true, "acknowledged_warnings": ["…"]}`。`confirm` 必须是布尔值 `true`：缺省或 `false` → `422 confirmation_required`，`"yes"`、`1` 这类非布尔值 → `422 validation_error`。在**一个事务**里：重新校验、拒绝过期版本（`409 stale_plan_version`）和任何阻断错误、检查每个需确认的警告都已确认，然后走和网页手动编辑完全相同的 `plan.apply_operations`（`actor='proposal'`，永远不能设置 `allow_protected`），记录一个新的计划版本（`source: proposal`，带 `proposal_id`、每个操作的 `reason`、时间）。任何一个操作有问题，整批都不会生效。响应 `{proposal_id, status: "applied", idempotent, applied_version, plan_version, result}`。

- **幂等**：对已应用的提案再次 apply，返回当时记录的结果（`idempotent: true`），不创建任何新内容；已拒绝的提案不能再应用（`409 proposal_rejected`）。
- **撤销**：`POST /api/v1/plan/undo` 生成一个新版本（`source: undo`）来恢复这次修改，**不会**触碰实际投入、状态、复盘或备注。
- `POST …/reject`：拒绝并保留记录（重复拒绝无副作用；已应用的不能拒绝）。

### 版本过期与重新预览

计划在你提交之后又变了（手动编辑、另一份提案、撤销……）→ `validity: "stale"`，应用被拒绝并提示「请重新导出上下文或重新预览」。两条路：

1. 重新导出上下文，让 AI 基于最新的 `plan_version` 生成新的提案（新的 UUID）；
2. 在界面上点「基于最新版本重新预览」= `POST /ai/proposals/{id}/rebase`（仅浏览器）：把原提案的操作复制成一份**新的**待确认提案（新 UUID、`rebased_from` 指向原提案、基于当前版本），并立即预览；原提案保持不变。重复调用返回同一份新提案；如果它的某个复制品已经被应用过，再次 rebase 会被拒绝（`proposal_already_applied`），避免同样的修改被应用两次。

## 8. 提案不能做什么

- 不能修改**实际 effort**：投入记录、时间片段、计时器、权重快照，一概不碰（测试逐表比对提案应用前后的记录/片段/计时器）。
- 不能修改**已完成、部分完成、已跳过或已有投入记录**的块（`block_has_history`），不能改**历史复盘**（每日复盘）、备注、产出链接、块的完成状态。
- 不能修改**设置**（时区、投入权重、时间窗口、课程日期范围、目标、API token）。
- 不能修改或取消**固定课程**（`protected_block`），不能取消保护，不能移动课程，也不能通过 `update_template` 改动课程时段；不能直接修改**休息**和**机动容量**时段。
- 不能修改**过去**的日期（`past_date`）；不能超出声明的 `allowed_range` 或已生成的计划范围（`out_of_range`）；`update_template` 不能从今天或过去生效，也不能早于计划起始日（早于起始日的修改不会影响任何计划块）（`template_effective_date`）。
- 不能制造时间冲突（`time_conflict`，相邻不算冲突）；不能使用不存在或有歧义的夏令时本地时间（`nonexistent_local_time`、`ambiguous_local_time`）；`update_template` 新增或修改的时段落在夏令时切换日时同样适用。
- 不能带任何权限开关，不能执行 SQL/代码。
- 不能自己应用：应用只有浏览器 + `confirm: true`。

## 9. 错误码

错误响应统一为 `{"error": {"code", "message", "hint", "details"}}`（中文 message/hint）。

| code | HTTP | 含义 | 怎么办 |
|---|---|---|---|
| `invalid_token` | 401 | `Authorization` 头里的 token 不对或已被轮换 | 用 `token show` 取当前 token |
| `login_required` | 401 | 没有 `Authorization` 时，请求没有有效的登录会话（读接口也一样；伪造 `Origin`/CSRF 也无用） | 脚本请带 `Authorization: Bearer <token>`（只能读取和提交提案）；浏览器请用 `login-url` 打开页面登录 |
| `invalid_login_key` | 401 | `POST /session/login` 的密钥或票据不对（也包括为别的端口或别的服务器密钥生成的票据） | 用 `login-key show` 取当前密钥，或再运行一次 `login-url` |
| `login_ticket_expired` | 401 | 一次性登录票据的签名有效，但已超过 90 秒 | 再运行一次 `make open`（或 `login-url`）获得新链接 |
| `login_ticket_used` | 401 | 一次性登录票据已经用过 | 同上 |
| `login_throttled` | 429 | 连续 5 次错误的密钥/票据之后，再来的**错误**尝试被拒绝（`Retry-After`）；正确的密钥或有效票据不受影响 | 等 `Retry-After` 秒，或用正确的凭据登录 |
| `origin_rejected` | 403 | 写请求没有 `Origin`，或来自其他网站/来源 | 脚本请用 token；浏览器请从应用页面操作 |
| `csrf_failed` | 403 | 已登录的浏览器写请求缺少/错误的 CSRF | 刷新页面后重试 |
| `token_scope` | 403 | token 请求了只有浏览器才能做的事（apply/reject/rebase、私人文字导出） | 请本人在浏览器里操作 |
| `bad_host` | 400 | `Host` 不是本机地址 | 用 `http://127.0.0.1:<端口>` |
| `payload_too_large` | 413 | 提案超过 256 KB（或请求超过 512 KB） | 拆成几份 |
| `invalid_json` | 422 | 不是合法的 JSON（含位置）、重复键、`NaN`、非 UTF-8 | 修正 JSON |
| `invalid_proposal` | 422 | 格式有误：缺字段、未知字段、类型/取值不对、时区不符。`details.errors[]` 一次列出所有 `path` 和原因 | 按路径逐项修正整份提案 |
| `forbidden_field` | 422 | 出现了 `override`/`force`/`confirm`/`allow_protected`/`acknowledged_warnings` 这类权限字段 | 删除这些字段 |
| `validation_error` | 422 | 请求体（不是提案）不合法，例如导出选项越界 | 按 `details.summary` 修正 |
| `plan_not_initialized` | 409 | 还没有初始化计划 | 先在应用里选择起始日期 |
| `proposal_id_conflict` | 409 | 同一个 `proposal_id` 已存在但内容不同 | 换新的 UUID |
| `too_many_pending` | 409 | 待确认提案已有 100 份 | 先拒绝或应用一些 |
| `proposal_not_found` | 404 | 没有这个提案 | 检查 ID |
| `confirmation_required` | 422 | apply 没有带 `confirm: true` | 在界面里确认 |
| `warnings_require_ack` | 422 | 有需要明确确认的警告（`details.result.needs_ack`） | 确认后带上 `acknowledged_warnings` |
| `stale_plan_version` | 409 | 提案基于的计划版本已过期 | 重新导出，或「基于最新版本重新预览」 |
| `future_plan_version` | 同上 | 提案基于的版本比当前还新（不是这个应用的数据） | 重新导出上下文 |
| `proposal_rejected` | 409 | 已拒绝的提案不能应用 | 重新预览生成新提案 |
| `proposal_already_applied` | 409 | 已应用的提案不能拒绝/重新预览（或其复制品已应用） | 如需继续调整，重新导出 |
| `protected_block` | 422（预览里为错误项） | 动了固定课程、休息或机动容量 | 换一个可编辑的块 |
| `block_has_history` | 同上 | 块已有完成状态或投入记录 | 改为新增块 |
| `block_not_found` | 同上 | `block_id` 不存在或已取消 | 只用上下文里的真实 ID |
| `slot_not_found` / `slot_exists` | 同上 | 模板 `slot_key` 不存在 / 已存在 | 用上下文 `template.slots[]` 的 `slot_key` |
| `past_date` | 同上 | 日期早于今天 | 只改今天之后 |
| `out_of_range` | 同上 | 超出声明的 `allowed_range` 或计划范围 | 缩小范围，或先在应用里延长计划 |
| `template_effective_date` | 同上 | 模板生效日期不晚于今天，或早于计划起始日 | 用明天与计划起始日中较晚的一天，或更晚 |
| `time_conflict` | 同上 | 与其他块重叠（`details.blocks` 列出双方） | 调整时间 |
| `invalid_time` | 同上 | 结束不晚于开始，或跨午夜 | 调整时间 |
| `nonexistent_local_time` / `ambiguous_local_time` | 同上 | 夏令时切换日里不存在/重复的本地时间（一次性任务和模板时段都会检查） | 避开那一小时 |
| `no_changes` | 同上 | 这些操作没有产生任何变化 | 检查内容 |

「同上」= 在提案预览的 `errors[]` 里出现；提交时提案照常存下（`validity: invalid`），尝试 apply 时整批以 422（过期为 409）拒绝，完整结果在 `error.details.result`。

## 10. 命令行

`python -m app.cli`（在 `backend/` 目录、虚拟环境里运行）直接读写本地数据库，走的是和 HTTP 接口同一套服务，所以不需要 token，服务停着也能用。它**不能应用**提案。数据目录默认取 `LEARNING_OS_DATA_DIR`，也可以 `--data-dir DIR` 指定。

| 命令 | 作用 |
|---|---|
| `export-context --out DIR [--days-back N] [--days-forward N] [--include-notes] [--include-links] [--include-reviews]` | 写出 `DIR/context.json` 和 `DIR/context.md` |
| `submit-proposal FILE [--port N]` | 校验并存为待确认，打印有效性、预览摘要和确认地址 `http://127.0.0.1:<端口>/ai?proposal=<id>`（端口默认取 `LEARNING_OS_PORT`，否则 8765）；该端口上的服务器给出的身份证明与本数据目录不符时，在标准错误输出打印警告：确认地址属于另一个实例 |
| `schemas --out DIR` | 写出 `proposal.schema.json` 和 `context.schema.json`（`scripts/gen_schemas.sh` 用它更新 `schemas/`） |
| `token show` / `token rotate` | 打印/轮换 API token |
| `login-url [--port N] [--verify] [--permanent]` | 只打印一行 `http://127.0.0.1:<端口>/#login=<一次性登录票据>`（票据 90 秒内有效、只能用一次；默认端口取 `LEARNING_OS_PORT`，否则 8765）；凭据在 `#` 之后，不会被发给服务器。开发模式（`LEARNING_OS_DEV=1`）下服务器也接受为 Vite 的 5173 端口签发的票据（`--port 5173`）。`--verify`：先让该端口上的服务器证明它持有本数据目录的 `server_secret`，证明不了就不打印、退出码 `5`（探测只是一个不带任何凭据的 GET）。`--permanent`：改为打印带长期登录密钥的链接（不推荐，它会留在浏览器历史里） |
| `login-key show` / `login-key rotate` | 打印/轮换登录密钥；轮换让所有浏览器的登录会话立即失效 |
| `openapi --out FILE` | 导出 OpenAPI（`-` 表示标准输出） |
| `demo-seed [--weeks N]` | 仅演示模式（`LEARNING_OS_DEMO=1`，数据目录 `<data>/demo`）：生成演示计划和演示投入记录；已有数据时不重复生成；非演示模式下退出码 `3`（`scripts/demo.sh` 会调用它） |

`token`、`login-url`、`login-key` 是会打印秘密的命令：秘密只写到标准输出，从不写入日志；`export-context` 写出的文件权限是 0600，它新建的目录是 0700（已存在的目录不会被改权限）。

退出码：`0` 成功；`1` 意外错误；`2` 用法或环境问题（参数错、文件不存在、数据库还没有创建）；`3` 被拒绝（格式不合法、过大、`proposal_id` 冲突、计划未初始化……）；`4` 已存下但当前不能应用（`invalid`/`stale`，或提案已被拒绝）；`5` 仅 `login-url --verify`：端口上的服务器没能证明它是本数据目录的 Learning OS，没有打印链接。

真实输出（同上面的 8781 数据目录）：

```console
$ python -m app.cli export-context --out /tmp/lo-doc/share
已导出上下文（计划版本 1，今天 2026-09-29，时区 America/Chicago）：
  JSON      /private/tmp/lo-doc/share/context.json
  Markdown  /private/tmp/lo-doc/share/context.md
范围：最近 14 天执行摘要 + 未来 14 天计划；备注未包含，链接未包含，复盘未包含。
允许修改的日期范围：2026-09-30 至 2026-10-13
把 context.md（或 context.json）和提示词一起交给外部 AI（提示词见 GET /api/v1/ai/prompt 或 AI 协作页），
再用 submit-proposal 提交它返回的 proposal JSON。

$ python -m app.cli submit-proposal proposal-cli.json ; echo "exit=$?"
提案 d4e8a2b6-13c5-4f79-a0d2-5b9c7e1f3a86
状态：待确认（pending）；有效性：有效，可以在浏览器里确认
基于计划版本 1（当前 1）；操作 1 项：新增 1、修改 0、取消 0、模板 0；已安排工作时长净变化 +30 分钟。
每日工作负荷变化（分钟）：2026-10-02 +30
预览与确认地址：http://127.0.0.1:8781/ai?proposal=d4e8a2b6-13c5-4f79-a0d2-5b9c7e1f3a86
提案只是待确认，不会修改计划；请在浏览器里查看预览并确认。
exit=0

$ python -m app.cli submit-proposal bad-override.json ; echo "exit=$?"
被拒绝 [forbidden_field]：提案里有不允许的权限/覆盖类字段：operations[0].override。这类字段不会被当作授权，请删除后重新提交。
提示：请按提示修改整份提案后重新提交（字段说明见 GET /api/v1/ai/schema/proposal 和 docs/AGENT_API.md）；有问题的提案不会被部分接受。
  - operations[0].override：权限/覆盖类字段不被接受（override、force、confirm、allow_protected 等不会被当作授权）。
exit=3
```

轮换 token 后旧 token 立即失效（真实输出）：

```console
$ python -m app.cli token rotate
<新 token>
旧 token 已立即失效；请更新使用它的脚本或工具。            # 这一行在标准错误输出
$ curl -s -o /dev/null -w "%{http_code}\n" -H "Authorization: Bearer <旧 token>" $LEARNING_OS/api/v1/ai/prompt
401
$ curl -s -o /dev/null -w "%{http_code}\n" -H "Authorization: Bearer <新 token>" $LEARNING_OS/api/v1/ai/prompt
200
```

登录链接和身份核对（真实输出，2026-09-29，临时数据目录；票据每次都不同，这里用占位符）：

```console
$ python -m app.cli login-url --verify
http://127.0.0.1:63367/#login=t1.<过期时间>.<随机数>.<签名>

$ python -m app.cli login-url --verify --port 1 ; echo "exit=$?"
错误：端口 1 上没有程序在监听：Learning OS 没有运行，没有生成登录链接。
提示：先运行 make start（演示实例用 make demo），再重新运行；端口不是默认的 8765 时加 --port。
exit=5

$ python -m app.cli login-url --verify --port 63416 ; echo "exit=$?"    # 一个只会回答 {"status":"ok"} 的冒充程序
错误：端口 63416 上的程序有回应，但没有提供身份证明：它可能是别的程序，或是没有更新的旧版 Learning OS。
提示：没有生成登录链接。用 lsof -nP -iTCP:63416 -sTCP:LISTEN 可以看到是谁占用了这个端口。旧版实例请 make stop 后重新 make start。
exit=5
```

后一条命令里，冒充程序只收到一个 `GET /api/v1/health?challenge=…`，请求头里没有任何凭据；测试 `test_a_squatter_gets_one_credential_free_get_and_no_link_is_printed` 逐字节检查了这一点。

## 11. 推荐提示词

AI 协作页有「复制调整计划提示词」按钮；`GET /api/v1/ai/prompt` 返回同样的文字（`{"prompt": "…", "context_url": "/api/v1/ai/context", "proposal_schema_url": "/api/v1/ai/schema/proposal"}`）。用法：先把 `context.md`（或 `context.json`）发给 AI，再发这段提示词和你的新要求。

```text
以下是我的最新学习计划、最近执行摘要和允许修改的范围。请根据我的新要求生成符合附带 schema 的计划调整提案。保持固定课程、休息约束和历史记录不变。只能使用上下文里的真实 ID。不要虚构 effort，不要直接覆盖整个计划。返回简短调整说明，以及可导入的 proposal JSON。
```

AI 返回后：把 proposal JSON 粘贴/上传到 AI 协作页，或存成文件后 `python -m app.cli submit-proposal proposal.json`，然后在浏览器里预览并确认。

## 12. 已知限制与未验证

- 没有和任何真实的外部 AI 服务联调过（本工程不联网、不调用付费模型）；上面的流程用本地 HTTP、CLI 和一个模拟浏览器的客户端验证。
- 没有 MCP server。
- 提案没有每分钟速率限制，只有「待确认最多 100 份」和单份 256 KB / 200 个操作的上限。
- 未声明 `allowed_range` 的提案只受计划本身的限制（今天起、已生成的计划范围内）；上下文里的 `allowed_range` 是给 AI 的约定，强烈建议原样复制到提案里。你在预览里看到的每一个日期都是你最终确认的依据。
- token 文件和登录密钥文件对同一系统用户下的其他进程是可读的（见「认证」一节）：能读数据目录的进程不受这套机制的保护。浏览器的会话 Cookie 会发给 `127.0.0.1` 上其他端口的服务（Cookie 不按端口划分），这是已知且接受的风险，缓解办法见「认证」一节的最后一条。
- `/api/docs`（Swagger UI）需要联网从 CDN 加载脚本和样式，离线是空白页；离线用 `/api/openapi.json`（见文首）。
