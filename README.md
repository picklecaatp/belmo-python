# belmo-python · 信息发布板

一个跑在 [Belmo](https://belmo.io/) 免费 Starter 档上的极简信息发布 Web 服务。
纯 Python 标准库，零第三方依赖，数据存 SQLite。

## 功能

- 暗黑风格中文界面：发布 / 编辑 / 删除 / 置顶 / 搜索，卡片式列表，置顶优先、时间倒序
- 开放 HTTP 接口（无鉴权）：JSON 或表单推送，方便 curl、脚本、Webhook 直接写入
- SQLite 持久化（`posts` 表：id、title、content、category、author、pinned、created_at、updated_at）
- 启动时自动建表，并初始化 1 条示例公告

## HTTP 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 信息发布页面 |
| GET | `/api/posts?q=&category=` | 信息列表（置顶优先，时间倒序） |
| GET | `/api/posts/{id}` | 单条信息 |
| POST | `/api/posts` | 发布：JSON `{"title","content","category","author","pinned"}` 或表单 |
| PATCH / PUT | `/api/posts/{id}` | 修改任意子集字段 |
| DELETE | `/api/posts/{id}` | 删除 |
| GET | `/healthz`、`/health` | `{"status":"ok"}` |

```bash
curl -X POST https://<service>.belmo.io/api/posts \
  -H 'Content-Type: application/json' \
  -d '{"title":"服务器告警","content":"磁盘使用率 92%","category":"告警"}'

curl -X POST https://<service>.belmo.io/api/posts \
  -d 'title=表单推送&content=form urlencoded 也可以&category=记录'
```

## 运行

```bash
PORT=8080 python3 main.py
# 浏览器打开 http://localhost:8080
```

环境变量：

- `PORT` 监听端口，默认 `8080`
- `DB_PATH` SQLite 文件路径，默认 `./data.db`

## 部署

仓库根目录包含 `Procfile`（`web: python main.py`）、`runtime.txt` 和空的 `requirements.txt`，
Belmo 选择 Starter 免费档、连接本仓库即可部署。

> 注：免费档的容器文件系统是临时的，重新部署或重启后 `data.db` 可能重置为初始示例数据。
> 需要长期保存可以把 `DB_PATH` 指向持久化磁盘（如挂载卷），或定期导出 `/api/posts`。
