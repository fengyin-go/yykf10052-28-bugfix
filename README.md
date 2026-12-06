# 签名网关

接收签名请求并按证书类型分配签名通道，核验签名结果、记录操作审计和证书轮换。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              业务模块配置（20 个资源模块 + 额度日结）
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 证书管理 | `certificate` | 证书 | 证书编号、证书类型、颁发机构 |
| 签名通道 | `channel` | 通道 | 通道编号、通道类型、当前负载 |
| 签名请求 | `request` | 签名请求 | 请求编号、请求摘要、请求时间 |
| 签名结果 | `result` | 签名结果 | 结果编号、签名值、签名时间 |
| 轮换策略 | `rotate` | 轮换 | 轮换编号、旧证书号、新证书号 |
| 审计记录 | `audit` | 审计 | 审计编号、操作时间、操作类型 |
| 证书吊销 | `revoke` | 吊销 | 吊销编号、证书编号、吊销原因 |
| 签名策略 | `policy` | 策略 | 策略名称、算法类型、密钥长度 |
| 频率限制 | `throttle` | 频率 | 限制编号、请求上限、时间窗口 |
| 时间戳服务 | `timestamp` | 时间戳 | 时间戳编号、签章时间、时间戳令牌 |
| 批量签名 | `batch_sign` | 批量签名 | 批次编号、待签数量、完成数量 |
| 证书链 | `chain` | 证书链 | 链编号、根证书号、中间证书 |
| 在线验证 | `ocsp` | 在线验证 | 验证编号、证书编号、验证时间 |
| 加密机状态 | `hsm` | 加密机 | 设备编号、运行状态、密钥槽数 |
| 密钥备份 | `backup` | 密钥备份 | 备份编号、备份日期、备份方式 |
| 租户隔离 | `tenant` | 租户 | 租户编号、租户名称、签章额度 |
| 异常告警 | `alert` | 告警 | 告警编号、告警类型、告警时间 |
| 批量签章 | `batch` | 批量签章 | 批次编号、任务数量、完成条数 |
| 链上存证 | `notarize` | 存证 | 存证编号、交易哈希、存证时间 |
| 额度管理 | `limit` | 额度 | 额度编号、日剩余量、月剩余量 |
| 额度日结 | `settlement` | 日结记录 | 结算编号、日期、受理标识、证书编号、扣减状态 |

## 签名受理与吊销生效边界

证书吊销只有在动作「吊销确认」后才构成**已经生效的停用**（记录 `生效时间` 与单调
`生效序号` 作为生效边界）。`草稿`、`待确认`、`已撤回` 的吊销单一律不得拦截签名请求；
签名请求列表里的异常标记（`abnormal=true`、附注中的「证书已吊销：<吊销编号>…」）
只允许来自 `status=已确认` 的吊销单，且回执引用的是实际生效的那一张吊销单。

签名登记采用「受理 → 完成核销」两阶段，额度日结与签名待办共用同一份受理记录：

1. **受理**：`POST /api/request`（通用登记入口，服务端自动落受理口径）或
   `POST /api/sign/accept`（别名 `/api/sign/register`、`/api/request/accept`）。
   返回稳定的 `受理标识`（`SL-YYYYMMDD-序号`，也可用请求 `id`/`请求编号` 查回），
   同时冻结受理时的吊销边界快照、生成一条 `待核销` 日结行；**此阶段不扣额度**。
2. **完成接办**：`POST /api/request/{id}/actions`（动作 `请求确认`）或
   `POST /api/sign/complete`（别名 `/api/sign/continue`、`/api/sign/retry`、
   `/api/request/complete`），入参用 `accept_id`/`受理标识`/`id`/`请求编号` 定位。
   首次完成按受理标识**幂等**核销一次 `limit.日剩余量`，并把同一条
   `settlement` 日结行置为 `已扣额`（记录扣减前后余量）；回包中断后用同一标识
   重试只回放原回执（`replayed=true`），**不再次扣额度**。
3. **边界口径**：受理资格按事件序号逐次核对——受理早于吊销生效边界的原受理，
   即使管理员随后确认停用，仍可凭原受理标识接办完成；生效之后的新请求按实际
   生效吊销拦截（`受理结论=已停用拦截`），拦截不产生扣额，且无法完成。
4. **查回与核对**：
   - `GET /api/sign/accept/{ref}`（或 `GET /api/sign/lookup?ref=`）：原受理查回；
   - `GET /api/sign/todo?include_done=false`：签名待办（默认只列仍可续办项）；
   - `GET /api/sign/settlement?date=&cert=` 与 `GET /api/settlement/daily`：额度日结；
     历史 `limit` 中非数值的示例余量原样保留、不参与扣减（兼容历史记录）；
   - `GET /api/sign/trace?cert=C7`（别名 `/api/cert-trace/C7`）：把一张证书的
     **登记**、**停用（生效边界）**、**实际额度扣减**三段分别解释，C7 与不相关
     C8 各自独立核对。

`/api/sign/complete` 支持可选 `simulate_interrupt: true`：业务先提交、本次回包
返回 503，用于演练「登记完成回包中断 → 同一标识重试 → 只扣一次额度」。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
