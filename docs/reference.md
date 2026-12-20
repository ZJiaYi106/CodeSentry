# 部署与接口

[返回首页](../README.md) · [账号与存储](#账号与存储) · [模型连接](#模型连接) · [执行与审批](#执行与审批) · [接口索引](#接口索引)

## 端口与部署

本地开发从[快速开始](../README.md#快速开始)进入。需要覆盖默认值时，参考 [`.env.example`](../.env.example) 在仓库根目录创建 `.env`。保留已有配置，不要提交密钥或账号目录。

| 设置                | 默认行为                                          |
| :------------------ | :------------------------------------------------ |
| `BACKEND_HOST`      | 后端监听 `127.0.0.1`                              |
| `BACKEND_PORT`      | 本地服务与容器端口映射默认使用 `8000`             |
| `VITE_API_BASE_URL` | 根据后端端口推导接口根地址                        |
| `CORS_ORIGINS`      | 见[配置示例](../.env.example)，多个来源以逗号分隔 |
| `SESSION_HOURS`     | 会话有效期为 168 小时                             |
| `SESSION_SECURE`    | 默认为 `false`，使用 HTTPS 时设为 `true`          |

例如，前端改用 `5174`、后端改用 `8002` 时，可以在 `.env` 中写入以下配置。

```dotenv
BACKEND_PORT=8002
CORS_ORIGINS=http://127.0.0.1:5174
```

从 `frontend` 目录执行 `npm run dev -- --host 127.0.0.1 --port 5174`，同时重启后端。若设置过 `VITE_API_BASE_URL`，请同步更新或移除该项。前端和接口应同站部署，浏览器使用的协议、主机和前端端口需要与允许的来源一致。

### Docker Compose

在仓库根目录执行以下命令。健康检查使用默认端口。

```bash
docker compose up -d --build
curl http://127.0.0.1:8000/health
```

[开发编排](../docker-compose.yml)包含前端、后端、PostgreSQL、Redis 和 ChromaDB，端口绑定到回环地址。账号数据保存在 `account_data` 卷。默认编排不启用网页任务的测试容器。需要此功能时，按[任务验收](../README.md#任务验收)在宿主机运行后端，避免将 Docker 套接字挂进网页容器。

每个账号数据库只启动一个后端工作进程。正在执行的任务、实时事件和待审批请求由该进程管理。进程中断后可以从保留的检查点手动继续任务。

开发环境开放注册，适合在可信网络中使用。公开部署前应限制注册和请求频率，设置存储配额，更换开发凭据，并保护备份。

## 账号与存储

网页通过 `HttpOnly`、`SameSite=Strict` 会话 Cookie 登录，密码以 Argon2 摘要保存。同一浏览器配置的标签页共享会话。切换账号时会关闭旧连接并清空草稿，同时登录多个账号请使用不同浏览器配置。

默认数据目录为 `~/.codesentry`，可通过 `CODESENTRY_DATA_DIR` 修改。请将它放在仓库和静态文件目录之外。

| 路径               | 内容                                             |
| :----------------- | :----------------------------------------------- |
| `accounts.sqlite3` | 账号、会话、模型配置、任务记录、检查点与加密附件 |
| `model.key`        | 模型密钥与图片附件使用的加密密钥                 |
| `projects/`        | 按账号和项目分开的文件副本                       |

请一起备份数据库、密钥和项目目录。丢失 `model.key` 会导致已存密钥和图片无法解密。能读取整个目录的管理员也能读取其中的数据。接口只返回是否已配置密钥，编辑时留空可沿用原密钥，变更地址或协议后需重新填写。

### 图片与历史

- 提交前图片留在浏览器。服务端校验静态 PNG、JPEG 和 WebP，拒绝远程链接、动画、长边超过 8,192 像素或总像素超过 2,400 万的图片。
- 服务端移除图片元数据，把长边限制在 3,072 像素内，再加密保存。仅发送图片时，工作台会请求分析图片。常规追问不会重发附件，恢复任务时需要模型配置版本保持一致。
- 追问限于原项目，默认沿用原目录，最多引用最近六轮的部分问答与工具记录。历史列表、任务详情和事件流只包含图片数量，图片内容通过专用接口读取。

| 设置                     | 每个账号的默认上限      |
| :----------------------- | :---------------------- |
| `TASK_RETENTION_SECONDS` | 604800 秒（7 天）       |
| `TASK_HISTORY_LIMIT`     | 100 条已完成记录        |
| `TASK_HISTORY_BYTES`     | 67108864 字节（64 MiB） |

系统在访问或完成任务时清理旧记录。过长的事件记录会被压缩，优先保留回复与最终状态。活跃任务和待审批请求独立于已完成记录。PostgreSQL 审计日志另行保存。

## 模型连接

网页用户在「模型设置」中管理各自的配置。填写服务根地址，避免再次拼接完整的生成接口路径。

| 协议      | 地址示例                       |
| :-------- | :----------------------------- |
| 聊天补全  | `https://example.org/v1`       |
| Anthropic | `https://example.org`          |
| Hermes    | `http://127.0.0.1:8080/v1`     |

以上仅为格式示例，第三行需要管理员启用本地服务。使用聊天补全协议时，新增的公网裸域名可自动补全 `/v1`。服务商使用无版本路径时取消勾选。聊天补全和 Hermes 在根地址后追加 `/chat/completions`。Anthropic 协议会处理末尾的 `/v1`，生成请求使用 `/v1/messages`。

- **公网中转站**　账号可自行配置 HTTPS 地址。后端在连接前检查所有解析结果，使用通过检查的地址，并保留原主机名进行 TLS 校验。客户端不跟随重定向，不读取系统代理环境变量。
- **代理占位地址**　当域名的所有解析结果都落在 `198.18.0.0/15` 时，默认通过 Cloudflare 的加密 DNS 查询 A 和 AAAA 记录，再检查返回的地址。查询只携带域名和记录类型。设置 `MODEL_FAKE_IP_DNS=false` 可关闭此查询，此时代理需为模型域名返回真实地址。
- **本机服务**　默认阻止本机、内网和保留地址。管理员可在 `MODEL_EXTRA_ORIGINS` 中填写精确的后端回环来源，例如 `http://127.0.0.1:8080`，多个来源以逗号分隔。重启后端后，此例外对所有账号生效。共享部署建议留空。

地址校验逻辑见[模型地址检查](../backend/app/security/model_endpoints.py)和[请求传输](../backend/app/models/transport.py)。

### 指标与推荐规则

「拉取模型」仅查询模型目录，会过滤常见的向量、语音和图像模型。目录中的模型仍可能受权限或额度限制。服务商没有列表接口时，可手动填写模型 ID，再测试连接。

「测速对比」按顺序向每个模型发送相同的短计数请求。点击停止后会取消排队的请求并尝试断开当前连接。服务商仍可能对已经处理的请求收费。

| 指标             | 计算方式                                                |
| :--------------- | :------------------------------------------------------ |
| 响应延迟         | 后端发出请求至收到响应头                                |
| 首字延迟（TTFT） | 发出请求至第一段可见正文，忽略心跳和独立的思考内容      |
| 生成速度（TPS）  | 可见输出 token 数减一，除以首段到末段正文的时间差（秒） |
| 总耗时           | 发出请求至响应结束                                      |

优先使用服务商统计并扣除明确报告的思考 token。`≈` 表示估算，`—` 表示数据不足。非流式响应没有首字和生成速度，只有一段正文或间隔过短时也无法计算生成速度。

- **响应快**　使用 24 小时内的成功记录。优先比较预计生成 100 个 token 的用时，即 `首字秒数 + 99 / TPS`。没有完整样本时依次比较首字延迟和总耗时。速度无法反映价格或答案质量。
- **项目推荐**　只比较同账号、同项目、同模式且匹配模型配置版本和已保存思考强度的验收记录。至少两个配置各有三次有效记录，且第一名通过率高于第二名时才推荐。未验收、环境受阻、暂停和执行中的任务不参与排名。
- **思考强度**　「自动」不附加思考参数。其他档位根据协议使用 `reasoning_effort`、`output_config.effort` 或思考预算。模型拒绝参数时可切回自动。输入框中的选择只影响当前对话，新建任务时恢复配置默认值。

连接状态来自上一次检测。更换模型、地址、密钥或思考强度后，请重新测速。参见[服务端测量](../backend/app/models/diagnostics.py)和[前端推荐规则](../frontend/src/lib/models.ts)。

## 执行与审批

任务提交时会固定项目、模型和思考强度。Ask 仅使用读取工具。修改任务由多角色分工或单智能体按计划执行，共用同一套审批、候选文件和验收流程。意图不明确时默认只读。

| 角色     | 可调用工具                                           |
| :------- | :--------------------------------------------------- |
| 仓库分析 | `list_files`、`search_code`、`read_file`、`git_diff` |
| 代码修改 | `read_file`、`write_patch`                           |
| 代码审查 | `read_file`、`git_diff`、`run_tests`                 |

默认 `AUTO_APPROVE_RISK_LEVEL=low`，只读工具自动通过，测试为中风险，写入为高风险。可选 `none`、`low`、`medium`、`high`。`none` 表示所有工具都要审批。网页任务总时限为 300 秒，单次审批最长等待 280 秒。

1. 控制器在修改前识别 pytest、npm、Go、Cargo 测试，与手动指定的命令去重合并。每条附加命令最多 300 个字符，命令范围见[测试工具](../backend/app/tools/run_tests.py)。
2. 局部替换需要在当前候选版本中唯一匹配原文。已有文件另存为候选，新文件使用请求的路径。读取和审查以本轮最新候选为准。
3. 测试在临时项目副本中进行，跳过符号链接、版本库元数据、缓存和依赖目录。默认[测试镜像](../sandbox/Dockerfile)含 Python、pytest、Node.js 和 npm，其他工具需要另行预装。
4. 每次验收记录命令、目标、退出码和版本摘要。只对同一版本汇总结果。缺少必要检查时不能标记为通过，环境受阻、拒绝操作、候选不再变化或预算用尽时停止。

执行入口见[任务编排](../backend/app/agents/orchestrator.py)与[验收判定](../backend/app/agents/goals.py)。

### 调用预算与记忆

默认模型调用额度为 15 次（`MAX_ITERATIONS`），各阶段、重试和最终回复共享额度。上下文压缩阈值由 `CONTEXT_COMPRESSION_THRESHOLD_TOKENS` 指定，默认为 8,000 个 token。

| 设置                       | 默认行为                           |
| :------------------------- | :--------------------------------- |
| `PROMPT_CACHE_ENABLED`     | 启用提示缓存                       |
| `PROMPT_CACHE_TTL_SECONDS` | 缓存保留 3,600 秒                  |
| `CHROMA_EMBEDDING_ENABLED` | 启用向量检索，首次使用可能下载模型 |

任务状态由进程内记录和 SQLite 检查点共同维护。Redis 用于缓存，ChromaDB 用于长期记忆。只有成功通过验收的改动才会写入长期记忆。设置 `CHROMA_EMBEDDING_ENABLED=false` 可以跳过向量模型下载，使用关键词检索。

### 本地演示

直接运行 Python 脚本时，`MODEL_PROVIDER`、`MODEL_NAME`、`MODEL_BASE_URL`、`MODEL_API_KEY` 和 `WORKSPACE_ROOT` 控制模型与工作目录。网页账号使用自己的配置。未配置可用密钥时可运行规则流程。

激活后端虚拟环境后，在仓库根目录运行以下演示。直接调用编排器默认自动批准工具，命令可能以本机用户权限执行，请只运行可信项目。

```bash
python demos/demo1_fix_typo/run_demo.py
python demos/demo2_add_docstring/run_demo.py
python demos/demo3_refactor/run_demo.py
```

## 接口索引

启动后端后，可在[本地接口文档](http://127.0.0.1:8000/docs)查看请求与响应结构。`GET /health` 提供健康检查。下表中的路径均以 `/api/v1` 开头。

登录和注册会设置会话 Cookie。写请求使用 JSON 或附带 `X-CodeSentry: 1` 请求头。工作台还会发送 `X-CodeSentry-Account` 指定预期账号，以识别登录状态已变化的标签页。

| 路径                   | 可用操作                    |
| :--------------------- | :-------------------------- |
| `/auth/register`       | POST 注册                   |
| `/auth/login`          | POST 登录                   |
| `/auth/logout`         | POST 退出                   |
| `/auth/session`        | GET 查询会话                |
| `/auth/me`             | GET 获取当前用户            |
| `/models`              | GET 列出模型，POST 添加模型 |
| `/models/{id}`         | PUT 编辑，DELETE 删除       |
| `/models/{id}/default` | PUT 设为默认模型            |
| `/models/discover`     | POST 拉取模型               |
| `/models/test`         | POST 测试草稿               |
| `/models/{id}/test`    | POST 测试已保存配置         |
| `/projects`            | GET 列出项目，POST 导入项目 |
| `/projects/{id}/files` | GET 列出项目文件            |
| `/projects/{id}/file`  | GET 按 `path` 参数预览文件  |
| `/browse`              | GET 浏览项目子目录          |
| `/runner`              | GET 检查测试镜像            |
| `/tasks`               | GET 列出任务，POST 提交任务 |
| `/tasks/{id}`          | GET 查询任务结果            |
| `/tasks/{id}/images`   | GET 读取任务附件            |
| `/tasks/{id}/stream`   | GET 订阅或重放事件流        |
| `/tasks/{id}/approve`  | POST 批准或拒绝操作         |
| `/tasks/{id}/pause`    | POST 暂停任务               |
| `/tasks/{id}/resume`   | POST 继续任务               |
| `/tasks/{id}/cancel`   | POST 取消任务               |

### 提交任务

下面的请求使用账号首个项目，执行离线只读分析。

```json
{
  "task": "列出项目结构",
  "mode": "ask",
  "model_id": ""
}
```

`mode` 可选 `ask`、`agent` 或 `single`。省略 `model_id` 时使用账号默认模型，传入空字符串选择离线模式。`project_id` 指定项目，`workspace_root` 为项目内相对路径，`followup_of` 指向同一项目中的上一轮任务。

`checks` 为额外验收命令数组，`reasoning_effort` 可覆盖本轮思考强度。`images` 接收内嵌 Base64 数据地址。审批提交 `approval_id` 与 `action`，后者取 `approve` 或 `reject`。

### 读取结果

| 字段           | 可选值                                                        |
| :------------- | :------------------------------------------------------------ |
| `status`       | `running`、`paused`、`completed`、`failed`                    |
| `outcome`      | `success`、`degraded`、`partial`、`failed`                    |
| `verification` | `not_applicable`、`unverified`、`blocked`、`passed`、`failed` |

`status` 表示任务是否结束，`outcome` 表示处理结果，`verification` 表示验收结论。`degraded` 表示使用规则分析，`partial` 表示任务未完全完成但保留了部分进展。事件流使用 SSE，最终以 `done` 或 `error` 结束。使用现有任务 ID 重连只会重放事件，不会重复提交任务。
