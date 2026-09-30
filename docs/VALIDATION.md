# 验证状态

记录对象：Learning OS 本地源码的**最新整合版**。下面每个数字都来自实际执行的命令输出；「写了测试」不等于「测试通过」，没能运行的项目单独列在最后。

## 最新一轮完整验证（全部实际执行）

| 检查 | 命令 | 结果 |
|---|---|---|
| 后端测试 | `cd backend && uv run --frozen pytest -o addopts="" -q` | **2049 passed**，137 秒 |
| 后端 lint | `uv run --frozen ruff check .` | All checks passed |
| 后端格式 | `ruff format --check .` | 105 files already formatted |
| 前端类型 | `cd frontend && node_modules/.bin/tsc --noEmit` | 无错误 |
| 前端测试 | `node_modules/.bin/vitest run` | **20 files, 322 tests passed** |
| 生产构建 | `npm run build` | 成功（164 modules） |
| 端到端 | `node_modules/.bin/playwright test`（系统 Chrome；桌面 + 375px） | **40 passed** |

说明：

- 后端测试使用真实 SQLite 与真实 uvicorn 进程（临时数据目录、空闲端口），不 mock 核心存储和业务逻辑；`scripts/*.sh`（start/stop/demo/open/e2e-server）的测试也是运行真实脚本。这部分需要真实套接字和超时，所以整套约 2 分钟多，请不要与其他重负载同时运行。
- E2E 每次使用新建的临时数据库和随机端口，不碰真实 `data/`；构建失败时 `scripts/test.sh --e2e` 会跳过 E2E，不会拿旧 `dist` 充数。
- 复验命令：`make test`（后端 pytest + ruff，前端 tsc + vitest）、`make e2e`（以上 + 构建 + Playwright）。

## 从零安装与启动（在 /tmp 的干净副本里实际执行）

副本不含 `node_modules`、`.venv`、`dist`、`data`，用完已删除；真实项目的 `frontend/dist`、`node_modules` 和 `data/` 没有被动过。

| 步骤 | 结果 |
|---|---|
| `bash scripts/setup.sh`（联网） | 通过：`uv sync --frozen` 按 `uv.lock` 装好后端，`npm ci` 按 `package-lock.json` 装了 142 个包，`npm run build` 成功，退出码 0 |
| `scripts/start.sh`（`LEARNING_OS_NO_OPEN=1`） | 通过：监听 `127.0.0.1:8765`（只有回环地址），`/api/v1/health` 200，`GET /` 由后端同源返回前端，未登录访问 `/api/v1/today` 为 401，脚本打印一次性登录链接 |
| `scripts/stop.sh` | 通过：运行中和未运行两种情况退出码都是 0，stderr 为空 |
| `scripts/dev.sh`（`make dev`） | 通过：后端 8765 与 Vite 5173 都起来，经 Vite 代理访问 `/api/v1/health` 为 200、未登录 `today` 为 401；发送 SIGTERM 后两个端口在 2 秒内释放，没有残留进程 |

这一步没有重跑整套测试：它验证的是「按锁文件从零安装并启动」，测试套件已在上面的完整验证里跑过。

## 这一轮发现并修改的问题

1. **上一轮遗留：** 前端 11 个类型错误与 2 个 Vitest 失败——已确认修好（tsc 无错误，vitest 全部通过）。
2. **lint：** 三个脚本测试模块把 fixture 导入后又当参数使用，触发 33 个 `F811`；改为在 `tests/conftest.py` 统一注册，`ruff check` 通过。
3. **对照规格的独立审计：** 7 名只读审计员（计划模板与预算、记录/计时/effort、周计划与版本、AI 提案与 API、安全与备份、热力图与今日页、文档与交付物）用真实探针共执行 **203 项检查：180 通过、20 失败、3 无法验证**。每个失败项由另一名审阅者尝试反驳：12 项确认属实（全部为 minor，无 blocker/major），8 项被反驳。确认属实并已修改的：
   - 今日页在计划范围之外（开始前/超过生成范围）显示「除了固定课程…」等不准确文案 → 现在说明计划范围并指向周计划。
   - 计时器一直有心跳、连续运行很久时从不提示核对 → 现在超过 8 小时给出不阻塞、不改变计时口径的「请检查记录」提示（阈值是前端常量，见下）。
   - 热力图按四舍五入后的分钟分档 → 现在按未取整的分钟分档（如 59.75 分钟仍属「少于 60」）。
   - 「待确认的课表模板」提示在今日页被拆成三行 → 已修正。
   - `update_template` 的生效日早于计划起始日会「成功但什么都不改」→ 现在明确拒绝并说明可选日期；周计划里的模板对话框默认日期与最小日期同步跟随计划起始日。
   - 模板时段落在夏令时不存在/有歧义的本地时间时被静默创建 → 现在和一次性任务一样拒绝。
   - 弹性时段被修剪/拆分产生的变更记录带的是最后一个操作的原因 → 现在带触发它的那个操作的原因。
   - 恢复备份时不像正常写入那样校验设置值和记录（可以恢复出让 `/settings`、记录创建返回 500 的备份）→ 现在 inspect 和 restore 共用与 `PUT /settings`、`POST /records` 相同的规则，拒绝时数据库保持不变；`plan` 标记也做形状校验。
   - `stop.sh`/`make stop`/`make restart` 在没有运行时向 stderr 打印多余错误 → 根因在 `scripts/_common.sh` 的 `lo_lock_holder_pid`，已修。
   - README 未说明种子模板文件；`docs/AGENT_API.md` 的示例输出与命令表有错 → 已改，并加了表格结构测试。
   - 附带处理：提交的 `frontend/src/api/types.ts` 落后于后端 OpenAPI（缺少健康检查 `proof`/`challenge` 及几处接口说明）。审阅者复现了这个差异，但认为规格并不要求生成的类型文件保持最新，所以没有算作确认的问题（无功能影响，前端未使用这些字段）；仍然用 `npm run gen:types` 重新生成了。`schemas/*.json` 有漂移测试保护，`types.ts` 没有，这是尚未补上的卫生缺口。
4. 每项修改都有会在旧行为下失败的回归测试（真实存储/真实路由）；每个修改集合由另一名审阅者对照修改前快照的 diff 独立复现原问题、运行相关测试并检查越界修改后才被接受。

## 尚未验证 / 已知边界

- **没有在真实 `data/` 上运行过 `make start`。** 启动/停止在临时数据目录里验证（见上），脚本行为另有使用临时数据目录和空闲端口的真实进程测试覆盖。
- **`make dev` 里真正按 Ctrl+C 没有测过**（这里没有终端）：只验证了 SIGTERM 会让两个服务干净退出；脚本对 INT 和 TERM 的处理写法相同，但这不等于实测。
- **8 小时以上的真实计时没有挂钟验证。** 长时间提示由伪造时间的单元/组件测试与浏览器探针（仅模拟计时接口）覆盖；阈值是前端常量，API/CLI 客户端没有等价信号。
- **夏令时校验只检查端点**（与 `add_block` 相同）：跨越切换点的时段（如周日 00:30–03:30）两端都存在，会通过。已存在于种子文件手工修改、旧备份或撤销后的模板里的坏时段，在生成计划块时不会再次被拒绝。
- **恢复更严格了，且没有覆盖开关：** 含重叠记录或未来已完成记录的备份会被拒绝（与 `POST /records` 一致）；在系统时钟落后的机器上恢复真实备份可能因此被拒。伪造文件里极端年份（如 0001/9999）的时间戳会让 inspect 返回 500（修改前就存在）。
- `PUT /settings` 的 `timer_stale_minutes` 仍限制在 5–240，但 OpenAPI 里不再带 `minimum/maximum` 提示。
- 与真实外部聊天服务的人工提案往返无法在本机验证（应用不内置模型，也不让远程服务访问本机 API）。
- 仅在 macOS 上验证；E2E 需要本机安装 Google Chrome。
- 这一轮中某个修复子任务在共享的 `/tmp` 里执行过 `rm -rf /tmp/*.bak`，超出了它的任务范围；项目目录、`data/` 与审计/基线文件未受影响，但 `/tmp` 里其他同名临时备份是否被清掉无法确认。
- 原生移动端、MCP、多用户、推送和公网部署不在当前范围内。
- 仓库只有本地提交（`main` 上的第一个提交），没有配置远程仓库，没有进行 `git push` 或公开发布。
