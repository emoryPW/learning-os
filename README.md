# Learning OS

单人、本机使用的学习与求职计划应用：**安排 → 执行/记录 → 查看 effort → 复盘 → 调整未来计划**。

React + TypeScript + Vite 前端，FastAPI 后端，SQLite 持久化。中文界面、浅色/深色主题，支持手机宽度。默认只监听 `127.0.0.1`，安装后日常使用不需要云服务或 LLM API key。没有自动申请工作、外部账号集成或无人审核的 agent 写入。

> 当前交付状态：四个页面、本地 API/CLI、备份恢复与演示模式均已实现；下面「测试结果」里的数字是本机实际执行的结果（后端 2049、前端 322、端到端 40 全部通过）。没有验证的事项也列在那里，请以 [docs/VALIDATION.md](docs/VALIDATION.md) 为准。

## 安装、启动与停止

在本目录执行。需要 macOS、`uv`、Node.js **≥22.12**、npm；后端使用 Python **3.12/3.13**（uv 可根据 `.python-version` 准备解释器）。安装依赖需要网络，日常使用不需要。

```bash
make setup       # 按 uv.lock / package-lock.json 安装，构建前端
make start       # 后台启动 http://127.0.0.1:8765，并在默认浏览器里打开已登录的页面（一次性登录链接）
```

首次 `make start` 会自动登录，见下面的「登录」。同时运行两个 `make start` 也只会启动一个服务器：后到的会等待，并说明它输给了先到的，不会改动 PID 文件。

停止：

```bash
make stop
```

日志在 `<数据目录>/logs/server.log`；超过 5 MB 时，下一次 `make start` 会把它轮换为 `server.log.1`（最多保留 3 个旧文件：`.1` 到 `.3`）。

没有 make 时使用 `bash scripts/setup.sh`、`bash scripts/start.sh`、`bash scripts/stop.sh`。前台运行（Ctrl+C 停止）：

```bash
bash scripts/start.sh --foreground
```

其他命令：

```bash
make check       # 只检查环境
make open        # 打开已登录的页面（一次性链接，约 90 秒内有效；换浏览器、登录过期或退出登录后）
make dev         # Vite http://127.0.0.1:5173，代理到后端 8765；Ctrl+C 停止两者；同样打开已登录的页面
make restart
make test        # 后端 pytest/ruff + 前端 TypeScript/Vitest
make e2e         # 再构建前端并跑真实后端的 Playwright 测试（需要本机 Google Chrome）
make schemas     # 生成提案与上下文 JSON Schema
make types       # 从 OpenAPI 生成前端类型
```

开发模式使用正常数据目录。需要隔离时，明确指定：

```bash
LEARNING_OS_DATA_DIR="$PWD/data/dev" make dev
```

### 登录

本机上的其他程序也能访问 `127.0.0.1` 的这个端口，并且能伪造浏览器的 Origin 和 CSRF 请求头，所以浏览器要用一个只有你能读到的**登录密钥**登录一次，之后用 30 天有效的 HttpOnly 会话 Cookie。

- **登录链接是一次性的，约 90 秒内有效。** `make start` 和 `make open` 打印并打开 `http://127.0.0.1:8765/#login=t1.…`：`t1.…` 是一张只能用一次的登录票据，不是登录密钥。页面自动登录，并立刻把它从地址栏移除。链接用过一次、或超过约 90 秒之后，再打开它，登录页会提示「已经用过了」或「已过期」：再运行一次 `make open` 得到新链接即可（脚本打印链接后立刻打开浏览器，不要留着等）。所以浏览器历史里留下的旧链接是废的。链接里 `#` 之后的部分不会发送给任何服务器。
- **链接只给确认过身份的服务器。** 生成链接前，脚本（`python -m app.cli login-url --verify`）先向该端口发一个不带任何凭据的 GET，要求服务器用数据目录里的 `server_secret` 证明身份。证明不了（端口上没有程序、程序没有按 Learning OS 的方式应答、没有给出身份证明、或证明来自另一个数据目录）就不打印链接、不打开浏览器，退出码是 5，并说明原因；脚本自己从不向服务器发送任何凭据。这样，恰好占着这个端口的别的程序既拿不到登录密钥，也拿不到票据。
- **换一个浏览器、30 天到期、或点了「退出登录」之后**：运行 `make open`（没有 make：`bash scripts/open.sh`）。也可以在登录页粘贴 `login_key` 文件的全部内容；`cd backend && .venv/bin/python -m app.cli login-key show` 会把它打印出来。
- **只打印、不打开浏览器**：`LEARNING_OS_NO_OPEN=1 make open`（`make start` 同样；要在 90 秒内自己打开）。演示实例用 `make demo-open`。`make start` 已经把服务器启动、却没能生成链接时，服务器保持运行，退出码仍是 0，原因会打印出来，之后运行 `make open` 即可。
- **永久链接（不推荐）**：`cd backend && .venv/bin/python -m app.cli login-url --permanent` 打印带永久登录密钥的链接；浏览器会把它记进历史，密钥不会过期，直到你轮换它。平时不要用。
- **密钥在哪里**：`<数据目录>/login_key`，默认 `data/login_key`，首次启动自动生成，权限 0600，已列入 `.gitignore`。它是本机的管理密钥：不要分享、提交、贴进聊天或发给外部 AI。它和 API token 是两回事：token 只能读取上下文、提交提案；登录密钥才能在浏览器里确认和应用修改。
- **退出登录会让所有浏览器一起退出。** 「AI 协作与设置」里的「退出登录」会推进服务器保存的会话世代（`<数据目录>/session_epoch`）：其他浏览器，以及任何被复制走的登录 Cookie，立即失效；再用 `make open` 登录。登录密钥本身不变。
- **作废所有登录并换密钥**：`cd backend && .venv/bin/python -m app.cli login-key rotate` 会换一把新密钥，所有浏览器立即退出登录，再用 `make open` 登录。
- 连续输错 5 次，之后 60 秒内不再受理**错误**的密钥或链接；正确的登录密钥和新链接从不被这个限制拒绝，随时可以登录。

**已知并接受的风险（LO-RT-1）：本机其他服务会收到会话 Cookie。** 浏览器的 Cookie 只按主机区分，不按端口区分。登录之后，你的浏览器访问 `127.0.0.1` 上的**其他本地服务**（别的开发服务器、不认识的端口）时，会把会话 Cookie（`lo_session_<端口>` 和 `lo_csrf`）一并发给它，那个服务就能拿着它回来访问 Learning OS。这一点无法用 Cookie 解决，也没有在代码里绕开，所以请注意：

- **登录期间不要浏览不可信的本地监听端口。**
- **「退出登录」会让所有会话失效**，包括已经被别处复制走的；拿不准时就退出，再用 `make open` 登录。
- 能读取数据目录的进程本来就能直接读到 `login_key` 和 `api_token`，本应用不防御这一类程序。

### 演示模式

```bash
make demo        # http://127.0.0.1:8766，同样打开已登录的页面
make demo-open   # 之后重新打开已登录的演示页面
make demo-stop
```

演示模式在 **`data/demo/`** 创建独立数据库，并明确标记「演示模式」。只在空的演示数据库初始化演示计划和过去的示例投入，重复执行不重复生成。真实安装不会预填任何实际记录。`LEARNING_OS_DEMO_PORT` 可修改演示端口。不要把演示数据当成自己的历史。

## 3 分钟上手

1. **第 1 分钟：生成计划。** 在「今日」选计划起始日期，默认生成 6 周；6 周不是学校学期长度。课程开始/结束日期不知道就留空，界面会显示「待确认的课表模板」。生成后只有计划，实际投入与 effort 为零。
2. **第 2 分钟：记录真实投入。** 页面上方「现在做什么」显示当前与下一项任务。从任务开始计时，暂停时长不计入；停止后核对并确认，才进入统计。也可用「快速补记」填写实际日期、起止时间、类别与投入等级。标记完成不会自动生成时间。
3. **第 3 分钟：复盘与调整。** 在「Effort 统计」点击一天，看投入、分类、任务状态与复盘；可修改或确认删除误记。在「今日」写三句复盘。明天安排不合理时去「周计划」预览并修改一次，或选择未来生效日期修改每周模板；未完成任务不会自动堆到明天。

## 默认计划与修改方式

- 默认时区 `America/Chicago`，24 小时制，周一开周；实际时间点保存为 UTC，不把 Chicago 固定为 UTC−5/−6。
- 周一、二、五、六、日为主攻日：3 小时深度任务 + 4 小时常规任务；19:00–21:00 是可选机动容量，不是任务。
- 周三、四为上课和恢复日，不复制主攻日模板。
- 课外固定任务 **35 小时/周**；课堂单独 **8 小时 20 分钟/周**；机动容量最多 **10 小时/周**。休息不计入工作。
- 默认周模板是数据文件 `backend/app/seed/default_template.json`，不是写死在页面组件里：`blocks[]` 的每个时段有 `slot_key`、`weekday`（`mon`…`sun`）、`start_time` / `end_time`（`HH:MM`）、`kind`（`work` / `class` / `break` / `flex`）、`title`、`category`、`definition_of_done`、`depth`（`deep` / `regular`，休息和机动容量可为 `null`）、`protected`；`budget_minutes_per_week` 是每周预算；`stable_phase`（`slot_key`、`set`、`reason`）是「进入稳定阶段」要做的改动。
- `category` 取 `coding`、`coursework`、`engineering`、`open_source`、`personal_project`、`ai_application`、`resume_website`、`job_search`、`interview_soft_skills`、`review` 之一（`work` 和 `class` 必填；预算的键同上，但没有 `ai_application`，AI 应用计入 `personal_project`）。
- 直接改这个文件只影响**第一次「生成计划」**：数据库里还没有任何模板时才会读它写入第一份模板，已经生成的计划不会被改写；已有计划请用下面的「修改之后的模板」并选未来生效日期（`stable_phase` 例外：每次进入稳定阶段都会重新读取）。文件有误时生成计划会报 `template_seed_invalid` 并指出出错的位置。更详细的时段清单见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) 第 6 节。

**仅修改这一次**：周视图中点某个计划块的「修改」，可以改标题、类别、完成条件、日期与时间；「取消这一次」软取消计划，保留其实际记录。先预览，确认无冲突再保存。

**修改之后的模板**：展开「每周模板」，选修改/添加/移除时段或调整预算，指定晚于今天的生效日期。既往计划、已有实际记录和已单独调整的块不会被悄悄重写；预览列出保持不变的项目。

**课程日期范围**：在周计划页设置开始/结束日期。未确认时仅作为模板，不会自动打卡。固定课程显示 protected，外部提案不能移动、删除或解除保护。

**稳定阶段**：选择未来生效日期，预览周一 D 块从网站/简历建设改为求职批处理，确认后应用；周二半小时网站/简历维护保留。

**撤销**：周计划页撤销最近一次计划修改会生成新版本，而不是回滚整个数据库；实际投入不随计划撤销而消失。

## 实际投入与 effort

三个数字分开显示：**计划时长**、**确认过的实际投入**、**加权 effort**。

| 等级 | 默认权重 |
|---|---:|
| 深度投入 | 1.0 |
| 普通投入 | 0.5 |
| 低投入 | 0.25 |
| 休息/纯等待 | 0 |

例如 90 分钟深度 + 120 分钟普通 + 60 分钟低投入 = 原始 **270 分钟**，加权 **165 effort 分钟**。每条记录保存当时的权重快照；修改设置不会重新计算旧记录的权重。权重是自定义口径，不是科学生产力评分。

- 单条记录只属于一个主类别；项目与 AI 不重复记分。
- 课堂仅在实际记录并确认后计入，统计可以排除课堂。
- 无人值守运行的 agent 不自动产生个人投入。
- 计时器状态保存在 SQLite，同一时间最多一个活动计时器，跨标签页一致。重载页面不丢失状态。
- 暂停不计入。浏览器挂起、电脑休眠或长时间无心跳的部分会保持待核对，不自动算通宵投入。
- 手动补记支持跨午夜；夏令时重复时刻要求选择第一次/第二次，不存在的时刻会被拒绝。重叠记录与未来的已完成记录不能保存。
- 删除实际记录需要明确确认，并保留审计。历史记录可从热力图当天详情修改/删除。
- 今日三句复盘可将当日标为休息/恢复日；这不会改写计划或投入。

热力图默认最近 16 周，可切换最近一年、原始投入或加权口径、类别与课堂过滤。固定分级为 0、(0,60)、[60,120)、[120,240)、≥240 分钟，不随当期最大值缩放。未来、明确休息与无记录日期有不同状态；键盘方向键可移动，Enter/Space 查看详情。

## AI 协作与命令行

「AI 协作与设置」提供：

1. 导出预览，明确显示将共享的字段。默认最近 14 天执行摘要 + 未来 14 天计划，私人备注、链接、复盘文字默认不分享。
2. 下载 `context.json`、`context.md`，复制调整计划提示词。勾选「任务备注和投入备注」也会导出复盘，界面有明确说明。
3. 手动交给外部 AI，粘贴或上传返回的 proposal JSON。
4. 校验 schema、计划版本、日期范围、冲突、课程保护与日负荷；显示差异与每日/每周负荷变化。
5. **本人确认**后一次事务应用。相同提案重复提交/应用是幂等的，过期提案必须重新导出或重新预览。

本应用不连接外部模型。localhost API **不会让远程聊天服务获得本机访问权限**。不要为此建立公网隧道或分享 token。

完整协议与示例：[docs/AGENT_API.md](docs/AGENT_API.md)。本机 OpenAPI：`http://127.0.0.1:8765/api/docs`。注意：`/api/docs`（Swagger UI）的页面脚本和样式从 `cdn.jsdelivr.net` 加载，**只有联网时才能显示**，离线时是空白页；机器可读的 `http://127.0.0.1:8765/api/openapi.json` 和 `docs/AGENT_API.md` 都在本机，不需要网络。日常使用不依赖这个页面。

```bash
cd backend
.venv/bin/python -m app.cli export-context --out ../data/ai-context
.venv/bin/python -m app.cli submit-proposal ../data/proposal.json
```

CLI 直接调用本地服务层，可以在服务器停止时使用，但不能应用提案；提交后打印浏览器预览地址。示例文件中的日期/ID 仅适用于示例测试场景，真实使用必须从最新 context 取得 ID 与版本。

程序化 HTTP API 使用本机 `api_token`，只允许必要读取和提交建议。token 不能应用提案、操作投入记录、修改设置或恢复备份；这些必须由本地浏览器确认。浏览器写请求验证同源 Origin 和 CSRF。没有宽泛 CORS，也没有多用户账号系统。

## 数据位置与备份

默认全部位于本项目的 `data/`：

```text
data/
  learning_os.sqlite3       计划、模板、记录、复盘、版本、审计与计时器
  learning_os.sqlite3-wal   SQLite 运行时文件（可能存在）
  learning_os.sqlite3-shm
  api_token                程序化 API token
  server_secret            CSRF 签名密钥
  server.pid               启动脚本使用的进程号
  logs/server.log
  backups/                 恢复之前自动生成的逻辑备份
  demo/                    可选的隔离演示数据库
```

可用 `LEARNING_OS_DATA_DIR` 改位置；启动/停止必须使用相同设置。新数据目录采用 0700，数据库与密钥采用 0600。不会替其他项目改目录权限。数据库、备份、token、日志、`.env`、构建产物与依赖目录均列入 `.gitignore`，不要把它们提交到仓库。

**备份**：AI 协作与设置 → 备份与恢复 → 下载完整 JSON 备份。浏览器保存下载文件，包含业务数据但不含 API token、服务密钥或会话。

**恢复**：上传 JSON → 校验并查看摘要 → 明确确认替换。服务器先将当前数据写入 `backups/pre-restore-*.json`，再事务恢复，并生成新的计划版本。密钥不从备份覆盖。请妥善保存备份，其中可能有私人备注和链接。

不要在 SQLite 正在运行时只复制主文件而遗漏 WAL；日常备份使用逻辑 JSON 导出。不会默认上传任何数据。

## 目录与锁文件

```text
backend/
  app/main.py              FastAPI 工厂与同源静态文件服务
  app/security.py          本机认证、Origin/CSRF、Host 与请求体限制
  app/migrations/          顺序 SQL schema migrations
  app/seed/                默认周模板
  app/services/            统一业务校验、事务、版本与审计
  app/routers/             /api/v1 接口
  app/cli.py               context、proposal、schema、token、demo CLI
  tests/                   真实 SQLite 的业务/API/安全测试
  pyproject.toml
  uv.lock
frontend/
  src/api/                 客户端、查询 hooks、OpenAPI 类型
  src/components/records/  补记、计时核对、误记修正
  src/pages/               Today / Week / Effort / Ai
  src/styles/              基础主题和组件样式
  e2e/                     Playwright 实际应用流程
  package.json
  package-lock.json
scripts/                   安装、启动、停止、开发、测试、演示
schemas/                   context / proposal JSON Schema
examples/                  明确标识的协议示例（不导入真实数据库）
docs/AGENT_API.md           API、权限边界、格式与真实示例
```

## 测试结果

详细状态与已知边界：[docs/VALIDATION.md](docs/VALIDATION.md)。**编写了测试不等于测试通过**，下面只写实际执行过的结果。

最近一轮完整执行（本机 macOS）：

| 检查 | 结果 |
|---|---|
| 后端 `pytest`（真实 SQLite 与真实 uvicorn 进程，含 demo、脚本、CLI、安全） | **2049 passed**（约 2 分 17 秒） |
| 后端 `ruff check` / `ruff format --check` | 通过 / 105 files already formatted |
| 前端 `tsc --noEmit` | 无错误 |
| 前端 `vitest run` | **322 passed**（20 个文件） |
| `npm run build` | 成功 |
| Playwright 端到端（系统 Chrome；桌面与 375px 各 20 项） | **40 passed** |

另外做了一轮对照规格的独立审计（203 项检查，真实探针），确认的 12 个小问题已修改并复验，详见 VALIDATION.md。

自己复验：

```bash
make test   # 后端 pytest + ruff，前端 tsc + vitest（后端约 2 分多钟）
make e2e    # 以上 + 构建前端 + Playwright
```

E2E 使用新建临时数据库和随机登录密钥，不使用真实 `data/`；覆盖补记→统计、计时暂停/恢复/多标签页、计划预览→应用、AI 导出→导入→确认、备份往返与 375px 浅深色布局。构建失败时不运行旧 dist 的 E2E。需要本机安装 Google Chrome。

另在 /tmp 的干净副本里验证了从零 `make setup`（按锁文件安装并构建）、`start`/`stop` 和 `make dev`。

**没有验证的**：8 小时以上的真实计时、与真实外部聊天服务的提案往返、macOS 以外的平台、在真实 `data/` 上启动。

## 排错与边界

- **找不到前端**：先 `make setup` 或 `cd frontend && npm run build`。修改源码后必须重新构建生产版本。
- **端口被占用**：先停止已有实例，或 `LEARNING_OS_PORT=8775 make start`；停止时也使用同一数据目录。开发模式端口固定为 8765/5173。
- **登录失败**：`login_ticket_used` / `login_ticket_expired` 表示一次性链接已经用过、或超过约 90 秒，重新运行 `make open`；`invalid_login_key` 是密钥或链接不对；`login_throttled`（429）只针对连续输错的凭据，正确的密钥或新链接仍可登录。`make open` / `make start` 打印的退出码 5 表示该端口上的服务器没能证明自己是本数据目录的实例（信息里写明是没人监听、没有应答、没有身份证明，还是来自另一个数据目录）：用 `lsof -nP -iTCP:<端口> -sTCP:LISTEN` 看是谁占着，`make stop` 后重新 `make start`，**不要在那个端口的页面里输入登录密钥**。
- **401 / token 失效**：本机执行 `.venv/bin/python -m app.cli token show`，或在界面确认轮换；不要把 token 放进 URL、导出上下文或共享聊天。
- **版本过期**：刷新或重新预览，不要改 JSON 的版本号冒充已审阅新计划。
- **计时待核对**：不确认的时间不会进入热力图；根据实际情况修正，而不是为了填色保留挂机时间。
- **Chrome 缺失**：Playwright 配置默认使用系统 Google Chrome。未安装时 E2E 会失败，应明确记录，不等同于通过。
- **模型/执行环境故障**：如果开发助手的命令权限检查不可用，这是开发工具环境问题，不是测试失败。先恢复命令执行，再获取真实测试结果。

当前不包含原生手机 App、MCP server、无人审核自动计划修改、邮箱/招聘网站集成、云部署或系统级活动监控。同一系统用户下的进程可以访问其本地文件；本应用不是用来防御已经拥有该系统账号权限的程序。
