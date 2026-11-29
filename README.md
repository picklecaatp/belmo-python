# belmo-python · 信息发布板

一个跑在 [Belmo](https://belmo.io/) 免费 Starter 档上的极简信息发布 Web 服务。
纯 Python 标准库，零第三方依赖，数据存 SQLite。

## 功能

- 暗黑风格中文界面：浏览 / 搜索公开；发布 / 编辑 / 删除 / 置顶仅限管理员
- 管理员密钥放在环境变量 `ADMIN_KEY` 里（代码中不含任何密钥，公开仓库可安全公开）
- SQLite 持久化（`posts` 表：id、title、content、category、author、pinned、created_at、updated_at）
- 启动时自动建表，并初始化 1 条示例公告

## 权限

- **公开只读**：`GET /`、`GET /api/posts`、`GET /api/posts/{id}`、`GET /healthz`、`GET /api/config`
- **管理员专用**：`POST /api/posts`、`PATCH|PUT /api/posts/{id}`、`DELETE /api/posts/{id}`
  - 请求头 `Authorization: Bearer <ADMIN_KEY>` 或 `X-Admin-Key: <ADMIN_KEY>`，也接受登录后下发的 `belmo_admin` Cookie
  - 密钥不正确返回 `401`；服务端未配置 `ADMIN_KEY` 时写入一律返回 `503`
- 网页端：发布表单默认收起；普通访客看不到编辑 / 删除按钮，点「+ 发布信息」输入管理员密钥后才出现操作，可一键退出

## HTTP 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 信息发布页面 |
| GET | `/api/posts?q=&category=` | 信息列表（置顶优先，时间倒序） |
| GET | `/api/posts/{id}` | 单条信息 |
| GET | `/api/config` | 功能开关（是否已配置管理员密钥） |
| POST | `/api/admin/login` | 校验管理员密钥 `{"key":"…"}`，成功下发 Cookie |
| POST | `/api/admin/logout` | 清除管理员 Cookie |
| POST | `/api/posts` | 发布（需管理员）：JSON `{"title","content","category","author","pinned"}` 或表单 |
| PATCH / PUT | `/api/posts/{id}` | 修改任意子集字段（需管理员） |
| DELETE | `/api/posts/{id}` | 删除（需管理员） |
| GET | `/healthz`、`/health` | `{"status":"ok"}` |

```bash
curl -X POST https://<service>.belmo.io/api/posts \
  -H 'Content-Type: application/json' \
  -H 'X-Admin-Key: <ADMIN_KEY>' \
  -d '{"title":"服务器告警","content":"磁盘使用率 92%","category":"告警"}'

curl -X POST https://<service>.belmo.io/api/posts \
  -H 'Authorization: Bearer <ADMIN_KEY>' \
  -d 'title=表单推送&content=form urlencoded 也可以&category=记录'
```

## 运行

```bash
ADMIN_KEY=你的密钥 PORT=8080 python3 main.py
# 浏览器打开 http://localhost:8080
```

环境变量：

- `PORT` 监听端口，默认 `8080`
- `DB_PATH` SQLite 文件路径，默认 `./data.db`
- `ADMIN_KEY` 管理员密钥；未配置时所有写入操作返回 `503`

## 部署

仓库根目录包含 `Procfile`（`web: python main.py`）、`runtime.txt` 和空的 `requirements.txt`，
Belmo 选择 Starter 免费档、连接本仓库即可部署；在控制台 Environment Variables 里加 `ADMIN_KEY`。

> 注：免费档的容器文件系统是临时的，重新部署或重启后 `data.db` 可能重置为初始示例数据。
> 需要长期保存可以把 `DB_PATH` 指向持久化磁盘（如挂载卷），或定期导出 `/api/posts`。
