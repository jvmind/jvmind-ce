# Integration API（无头分析接口）

面向 **APM / ISV / CI / cron** 的集成入口。把 GC 日志、jstack、heap dump 交给
JVMind，拿回结构化 JSON；不需要网页、不需要会话。

> CE 是单用户本地部署，接口本身无鉴权——**若对外暴露，请放在反向代理/防火墙之后**。

## 端点

```
POST /api/integrations/analyze
Content-Type: application/json
```

### 请求体

| 字段 | 类型 | 说明 |
|---|---|---|
| `type` | `"gc" \| "jstack" \| "heapdump"` | 工件类型（必填） |
| `url` | string | 预签名 URL（OSS/S3/http(s)）；与 `content` 二选一 |
| `content` | string | 直接传原始文本（仅 gc / jstack，小文件） |
| `lang` | `"zh" \| "en"` | 可选，原样回显，供调用方记录 |
| `session_id` | string | 可选，heapdump 报告归属会话；缺省自动用「Integrations」会话 |
| `parse_args` | object | 可选，heapdump 解析参数（`discard_ratio` / `keep_unreachable`） |

**优先用 `url`**：heap dump 常达 GB 级，不要塞进请求体。

### 响应

`gc` / `jstack` 同步返回：

```json
{
  "ok": true,
  "type": "gc",
  "lang": "zh",
  "bytes": 261494,
  "stats": { "collector": "G1", "events_total": 26, "...": "..." }
}
```

`heapdump` 异步入库后返回（worker 稍后解析）：

```json
{
  "ok": true,
  "type": "heapdump",
  "report_id": "hd_1a2b3c4d5e6f",
  "session_id": "sess_xxx",
  "status": "QUEUED",
  "size": 1073741824,
  "poll_url": "/api/heapdump-reports/hd_1a2b3c4d5e6f",
  "progress_url": "/api/heapdump-reports/hd_1a2b3c4d5e6f/progress"
}
```

### 状态码

| 码 | 含义 |
|---|---|
| 200 | 成功（heapdump 为已入队） |
| 400 | 参数错误 / URL 非法 / 解析失败 / 无效 hprof |
| 413 | 超过大小上限 |
| 422 | 未解析出任何事件/线程（多半是格式不对） |
| 502 | 下载失败 |

## 示例

```bash
# GC 日志（预签名 URL）
curl -s http://127.0.0.1:8000/api/integrations/analyze \
  -H 'Content-Type: application/json' \
  -d '{"type":"gc","url":"https://oss.example.com/bucket/app-gc.log?Expires=...&Signature=..."}'

# jstack（直接传文本）
curl -s http://127.0.0.1:8000/api/integrations/analyze \
  -H 'Content-Type: application/json' \
  -d "{\"type\":\"jstack\",\"content\":$(jq -Rs . < jstack.txt)}"
```

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `INTEGRATION_MAX_BYTES` | `134217728` (128MB) | 单文件文本上限 |
| `INTEGRATION_FETCH_TIMEOUT` | `30` | 下载超时（秒） |
| `INTEGRATION_HEAPDUMP_MAX_BYTES` | `8589934592` (8GB) | heap dump 流式下载上限 |
| `INTEGRATION_URL_ALLOW_PRIVATE` | `0` | `1` = 允许内网/回环地址（内网 OSS 场景） |

## APM 集成范式

```
告警触发 ──► APM 收集工件到对象存储 ──► 生成预签名 URL
                                            │
                    POST /api/integrations/analyze {type,url}
                                            │
        gc/jstack: JVMind 拉取 + 解析 ──► 同步返回 stats JSON
        heapdump : 流式落盘 + 建 QUEUED ──► 返回 {report_id, poll_url}
                                            │
            轮询 poll_url / progress_url 取结果，APM 展示 / 触发工单
```

## 参考实现

`scripts/skywalking_bridge.py`（仅标准库）演示把 SkyWalking OAP 告警接到本接口：

```bash
# 一次性分析
python scripts/skywalking_bridge.py analyze --type heapdump \
    --url "https://oss.example.com/app.hprof?Expires=..." \
    --jvmind http://127.0.0.1:8000

# Webhook 服务（把 OAP alarm webhook 指到 /webhook）
JVMIND_BASE_URL=http://127.0.0.1:8000 \
    python scripts/skywalking_bridge.py serve --port 8099
```

SkyWalking 告警默认不带 dump 地址，约定在告警 `tags` 里带预签名 URL（键名：
`heapdump_url` / `gc_log_url` / `jstack_url`），可选带 `callback` 与
`session_id`。bridge 取 URL → 调接口 → heapdump 自动轮询到终态 → 可选回投
`callback`。

## Grafana / SigNoz 接入

Grafana 和 SigNoz 的告警 Webhook 都是 **Alertmanager 格式**（`alerts[].labels`
`annotations` + `commonLabels` / `commonAnnotations`），bridge 用同一套解析。
两种方式：

**A. 直连（适合 gc / jstack）**：用 Webhook contact point 的「自定义 payload
模板」直接输出 `{"type":"gc","url":"https://..."}`，指向
`/api/integrations/analyze`。heapdump 为异步，Grafana 不会轮询，建议用 B。

**B. 经 bridge（推荐，覆盖 heapdump）**：Webhook 指向
`http://<bridge>:8099/webhook`。Grafana unified-alert 的默认 payload 里，
bridge 会从 `alerts[].labels` / `alerts[].annotations`（回退
`commonLabels` / `commonAnnotations`）提取：

| 键 | 含义 |
|---|---|
| `jvmind_artifact_url` | 预签名 URL（配合 `jvmind_type`） |
| `jvmind_type` | `gc` / `jstack` / `heapdump`，缺省按 URL 后缀推断 |
| `jvmind_callback` | 结果回投地址（可选） |
| `jvmind_lang` / `jvmind_session_id` | 可选 |

也可以直接使用 `heapdump_url` / `gc_log_url` / `jstack_url` 作为标签键（类型自动推断）。

Contact point provisioning 片段：

```yaml
type: webhook
settings:
  url: http://jvmind-bridge:8099/webhook
  httpMethod: POST
  maxAlerts: '10'
```

Grafana 告警默认不带 dump 地址，生产环境建议配 **resolver**：设环境变量
`ARTIFACT_RESOLVER_URL`，bridge 在告警里找不到 URL 时会把整个 payload POST 给该
服务，后者按 `service`/`instance`/时间查出 dump 并返回 `{type,url,callback?}`：

```bash
ARTIFACT_RESOLVER_URL=http://127.0.0.1:9000/resolve \
JVMIND_BASE_URL=http://127.0.0.1:8000 \
    python scripts/skywalking_bridge.py serve --port 8099
```

## heapdump 细节

`type=heapdump` 会把预签名 URL **流式下载**到 `HEAPDUMP_STORAGE_ROOT/<report_id>/`
（按魔数落成 `app.hprof` 或 `app.hprof.gz`），然后建一条 `QUEUED` 报告记录，由
`jvmind-worker` 消费解析（需配置 `MAT_HOME`）。随后：

- 轮询 `poll_url`（`/api/heapdump-reports/{id}`）取 `status` / `stats`；
- 或订阅 `progress_url`（`.../progress`，SSE）看进度。

报告默认挂到当前用户的「Integrations」会话；也可在请求里传 `session_id` 指定归属。
