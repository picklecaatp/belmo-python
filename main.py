#!/usr/bin/env python3
"""信息发布 Web 服务 — 纯 Python 标准库，零第三方依赖，SQLite 持久化。

路由
  公开（无需鉴权）
    GET  /                       暗黑风格信息发布页面（支持搜索）
    GET  /api/posts?q=&category= 信息列表（置顶优先，时间倒序）
    GET  /api/posts/{id}         单条信息
    GET  /healthz, /health       {"status": "ok"}
    GET  /api/config             功能开关（是否已配置管理员密钥）
    POST /api/admin/login        校验管理员密钥（成功返回 200，并下发 HttpOnly Cookie）
    POST /api/admin/logout       清除管理员 Cookie
  仅管理员（需 ADMIN_KEY，支持 Authorization: Bearer、X-Admin-Key 或 Cookie）
    POST /api/posts              发布：JSON 或表单（title, content, category, author, pinned）
    PATCH|PUT /api/posts/{id}    修改（同上字段，任意子集）
    DELETE /api/posts/{id}       删除

环境变量
  PORT         监听端口（默认 8080）
  DB_PATH      SQLite 文件路径（默认 ./data.db，目录不存在会自动创建）
  ADMIN_KEY    管理员密钥；未配置时所有写入操作返回 503（代码里不存任何密钥）
"""

import hmac
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, unquote_plus

PORT = int(os.environ.get("PORT", "8080"))
HOST = os.environ.get("HOST", "0.0.0.0")
DB_PATH = os.environ.get("DB_PATH") or os.path.join(os.getcwd(), "data.db")

MAX_TITLE = 120
MAX_CONTENT = 8000
MAX_CATEGORY = 40
MAX_AUTHOR = 40

ADMIN_KEY = os.environ.get("ADMIN_KEY", "").strip()
ADMIN_COOKIE = "belmo_admin"

SEED = {
    "title": "欢迎来到信息发布板",
    "content": (
        "这是运行在 Belmo 免费档上的一条示例信息，数据存放在 SQLite 数据库里。\n\n"
        "- 浏览、搜索、接口读取对所有人开放，无需登录\n"
        "- 发布、编辑、删除、置顶仅限管理员：点开上方「发布信息」并输入管理员密钥后才会出现这些操作\n"
        "- 可以给信息选分类、署名，也可以置顶重要的公告\n"
        "- 正文支持换行和简单 Markdown：**加粗**、*斜体*、`代码`、[链接](https://belmo.io)\n\n"
        "服务只用 Python 标准库，零第三方依赖；`GET /api/posts` 提供公开的 JSON 接口。"
    ),
    "category": "公告",
    "author": "系统",
    "pinned": 1,
}


# ---------------------------------------------------------------- storage ---

def connect():
    parent = os.path.dirname(os.path.abspath(DB_PATH))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def init_db():
    with connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS posts (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                title      TEXT    NOT NULL,
                content    TEXT    NOT NULL,
                category   TEXT    NOT NULL DEFAULT '公告',
                author     TEXT    NOT NULL DEFAULT '匿名',
                pinned     INTEGER NOT NULL DEFAULT 0,
                created_at TEXT    NOT NULL,
                updated_at TEXT    NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_posts_created ON posts (created_at DESC)")
        if conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0:
            ts = now_iso()
            conn.execute(
                "INSERT INTO posts (title, content, category, author, pinned, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (SEED["title"], SEED["content"], SEED["category"], SEED["author"], SEED["pinned"], ts, ts),
            )


def row_to_dict(row):
    return {
        "id": row["id"],
        "title": row["title"],
        "content": row["content"],
        "category": row["category"],
        "author": row["author"],
        "pinned": bool(row["pinned"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_posts(q="", category=""):
    sql = "SELECT * FROM posts"
    where, args = [], []
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(title LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\' OR category LIKE ? ESCAPE '\\')")
        args += [like, like, like]
    if category:
        where.append("category = ?")
        args.append(category)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY pinned DESC, datetime(created_at) DESC, id DESC"
    with connect() as conn:
        rows = conn.execute(sql, args).fetchall()
    return [row_to_dict(r) for r in rows]


def get_post(post_id):
    with connect() as conn:
        row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    return row_to_dict(row) if row else None


def create_post(title, content, category, author, pinned):
    ts = now_iso()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO posts (title, content, category, author, pinned, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (title, content, category, author, 1 if pinned else 0, ts, ts),
        )
        row = conn.execute("SELECT * FROM posts WHERE id = ?", (cur.lastrowid,)).fetchone()
    return row_to_dict(row)


def update_post(post_id, fields):
    current = get_post(post_id)
    if not current:
        return None
    allowed = ("title", "content", "category", "author", "pinned")
    sets, args = [], []
    for key in allowed:
        if key in fields:
            sets.append(key + " = ?")
            args.append(int(fields[key]) if key == "pinned" else fields[key])
    if not sets:
        return current
    sets.append("updated_at = ?")
    args.append(now_iso())
    args.append(post_id)
    with connect() as conn:
        conn.execute("UPDATE posts SET " + ", ".join(sets) + " WHERE id = ?", args)
        row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    return row_to_dict(row)


def delete_post(post_id):
    with connect() as conn:
        cur = conn.execute("DELETE FROM posts WHERE id = ?", (post_id,))
        return cur.rowcount > 0


# ------------------------------------------------------------------- page ---

PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>信息发布板 · Belmo</title>
<style>
  :root{
    --bg:#0a0d12; --panel:#111721; --panel-2:#151d28; --line:#232f3f;
    --text:#e8eef6; --muted:#8a99ab; --accent:#4da3ff; --accent-2:#8b5cf6;
    --ok:#3fb950; --danger:#f85149; --warn:#e3b341;
  }
  *{box-sizing:border-box}
  [hidden]{display:none !important}
  body{
    margin:0; min-height:100vh; color:var(--text);
    background:
      radial-gradient(900px 520px at 8% -12%, rgba(77,163,255,.15), transparent 62%),
      radial-gradient(760px 460px at 102% -4%, rgba(139,92,246,.15), transparent 58%),
      var(--bg);
    font:16px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
    -webkit-font-smoothing:antialiased;
  }
  ::selection{background:rgba(77,163,255,.35)}
  .wrap{max-width:900px;margin:0 auto;padding:44px 20px 76px}
  header.top{display:flex;align-items:baseline;justify-content:space-between;gap:16px;flex-wrap:wrap}
  h1{font-size:27px;margin:0;letter-spacing:.3px;font-weight:700}
  h1 span{background:linear-gradient(92deg,var(--accent),var(--accent-2));-webkit-background-clip:text;background-clip:text;color:transparent}
  .status{font-size:12px;color:var(--muted);display:flex;align-items:center;gap:7px}
  .dot{width:8px;height:8px;border-radius:50%;background:var(--ok);box-shadow:0 0 10px var(--ok);animation:pulse 2.4s ease-in-out infinite}
  @keyframes pulse{0%,100%{opacity:1}50%{opacity:.45}}
  .sub{color:var(--muted);font-size:13px;margin:8px 0 26px}
  .panel{background:linear-gradient(180deg,var(--panel),var(--panel-2));border:1px solid var(--line);border-radius:16px;
    padding:20px;box-shadow:0 16px 40px rgba(0,0,0,.45)}
  .panel h2{font-size:13px;margin:0 0 16px;color:var(--muted);font-weight:600;letter-spacing:1.5px;text-transform:uppercase}
  .compose-toggle{display:flex;align-items:center;gap:11px;width:100%;margin:0;padding:14px 20px;cursor:pointer;
    background:linear-gradient(180deg,var(--panel),var(--panel-2));border:1px solid var(--line);border-radius:14px;
    color:var(--text);font:inherit;font-size:15px;font-weight:600;text-align:left;box-shadow:0 12px 30px rgba(0,0,0,.32);
    transition:border-color .15s,box-shadow .15s}
  .compose-toggle:hover{border-color:#33465e}
  .compose-toggle .plus{flex:0 0 auto;display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;
    border-radius:50%;background:rgba(77,163,255,.16);color:var(--accent);font-size:17px;font-weight:500;line-height:1;
    transition:transform .3s ease,background .2s}
  .compose-toggle[aria-expanded="true"] .plus{transform:rotate(45deg);background:rgba(77,163,255,.26)}
  .compose-toggle .cta{margin-left:auto;font-size:12px;color:var(--muted);font-weight:500;white-space:nowrap}
  #composer{max-height:0;opacity:0;overflow:hidden;padding-top:0;padding-bottom:0;border-color:transparent;
    transition:max-height .38s cubic-bezier(.4,0,.2,1),opacity .26s ease,padding .38s ease,border-color .3s ease}
  #composer.open{opacity:1;padding-top:20px;padding-bottom:20px;border-color:var(--line)}
  .compose .msg{margin:8px 2px 0;min-height:0}
  .compose .msg:empty{display:none}
  .adminbar{display:flex;align-items:center;gap:10px;margin:0 0 14px}
  .adminbadge{font-size:12px;color:var(--ok);background:rgba(63,185,80,.12);border:1px solid rgba(63,185,80,.35);
    border-radius:999px;padding:2px 10px;font-weight:600}
  .authbox{margin-top:10px;padding:14px 16px;border:1px solid var(--line);border-radius:14px;
    background:linear-gradient(180deg,var(--panel),var(--panel-2));box-shadow:0 12px 30px rgba(0,0,0,.32)}
  .authrow{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
  .authrow input{flex:1;min-width:180px}
  .authbox .msg{margin:8px 0 0}
  label{display:block;font-size:12.5px;color:var(--muted);margin:0 0 6px}
  input,textarea,select{width:100%;background:#0b1119;border:1px solid var(--line);color:var(--text);border-radius:10px;
    padding:10px 12px;font:inherit;outline:none;transition:border-color .15s,box-shadow .15s,background .15s}
  input::placeholder,textarea::placeholder{color:#55657a}
  input:focus,textarea:focus,select:focus{border-color:var(--accent);box-shadow:0 0 0 3px rgba(77,163,255,.16);background:#0c131d}
  textarea{min-height:104px;resize:vertical;line-height:1.6}
  .row{display:flex;gap:12px}
  .row > div{flex:1;min-width:0}
  .mt{margin-bottom:12px}
  .btn{appearance:none;border:0;cursor:pointer;border-radius:10px;padding:10px 20px;font:inherit;font-weight:600;
    background:linear-gradient(92deg,var(--accent),var(--accent-2));color:#fff;transition:filter .15s,transform .1s}
  .btn:hover{filter:brightness(1.1)}
  .btn:active{transform:translateY(1px)}
  .btn[disabled]{opacity:.55;cursor:default;filter:none}
  .btn.ghost{background:transparent;border:1px solid var(--line);color:var(--muted);font-weight:500}
  .btn.ghost:hover{color:var(--text);border-color:#33465e}
  .formfoot{display:flex;align-items:center;gap:12px;margin-top:14px;flex-wrap:wrap}
  .hint{font-size:12px;color:var(--muted)}
  .check{display:flex;align-items:center;gap:7px;font-size:13px;color:var(--muted);cursor:pointer;user-select:none;padding-bottom:9px}
  .check input{width:auto;margin:0;accent-color:var(--accent)}
  .msg{font-size:13px;margin-left:auto;min-height:20px}
  .msg.err{color:var(--danger)} .msg.ok{color:var(--ok)}
  .listhead{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:34px 4px 14px;flex-wrap:wrap}
  .listhead h2{font-size:16px;margin:0}
  .tools{display:flex;align-items:center;gap:10px}
  .search{position:relative}
  .search input{padding-left:32px;width:210px;border-radius:999px;font-size:14px}
  .search::before{content:"⌕";position:absolute;left:11px;top:50%;transform:translateY(-50%);color:var(--muted);font-size:16px}
  .count{font-size:12px;color:var(--muted);white-space:nowrap}
  article.post{background:linear-gradient(180deg,var(--panel),var(--panel-2));border:1px solid var(--line);border-radius:16px;
    padding:18px 20px;margin-bottom:14px;box-shadow:0 12px 30px rgba(0,0,0,.38);transition:border-color .15s,transform .15s}
  article.post:hover{border-color:#2c3d52}
  article.post.pinned{border-color:rgba(227,179,65,.38);box-shadow:0 12px 30px rgba(0,0,0,.38),0 0 0 1px rgba(227,179,65,.08) inset}
  article.post header{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}
  .ptitle{margin:0 0 6px;font-size:18px;line-height:1.45;font-weight:650;word-break:break-word}
  .pin{font-size:11px;color:var(--warn);border:1px solid rgba(227,179,65,.45);background:rgba(227,179,65,.1);
    border-radius:999px;padding:1px 8px;margin-right:7px;vertical-align:2px;font-weight:600}
  .meta{font-size:12px;color:var(--muted);display:flex;gap:8px;flex-wrap:wrap;align-items:center}
  .cat{font-size:12px;color:#bcd4f5;background:rgba(77,163,255,.12);border:1px solid rgba(77,163,255,.28);
    border-radius:999px;padding:2px 10px;margin-right:2px}
  .content{margin:13px 0 0;color:#ccd7e4;font-size:15px;word-break:break-word}
  .content code{background:#0b1119;border:1px solid var(--line);border-radius:6px;padding:1px 6px;font-size:13px}
  .content a{color:var(--accent);text-decoration:none}
  .content a:hover{text-decoration:underline}
  .acts{display:flex;gap:6px;flex-shrink:0}
  .icon{background:transparent;border:1px solid var(--line);color:var(--muted);border-radius:8px;padding:4px 10px;
    font-size:12px;cursor:pointer;transition:.15s}
  .icon:hover{color:var(--text);border-color:#33465e}
  .icon.del:hover{border-color:rgba(248,81,73,.55);color:var(--danger)}
  .empty{color:var(--muted);text-align:center;padding:36px 0;border:1px dashed var(--line);border-radius:16px}
  footer.foot{margin-top:38px;text-align:center;color:#4f5c6e;font-size:12px;line-height:2}
  footer.foot code{color:#6f8098;background:#0d131b;border:1px solid var(--line);border-radius:6px;padding:1px 6px}
  details.apidoc{margin-top:34px;border:1px solid var(--line);border-radius:14px;background:linear-gradient(180deg,var(--panel),var(--panel-2));padding:14px 18px}
  details.apidoc summary{cursor:pointer;font-size:13.5px;color:var(--muted);list-style:none;display:flex;align-items:center;gap:8px}
  details.apidoc summary::-webkit-details-marker{display:none}
  details.apidoc summary::before{content:"▸";color:var(--accent);transition:transform .15s;display:inline-block}
  details.apidoc[open] summary::before{transform:rotate(90deg)}
  details.apidoc pre{margin:12px 0 10px;background:#0b1119;border:1px solid var(--line);border-radius:10px;padding:14px;overflow-x:auto;font-size:13px;line-height:1.7}
  details.apidoc pre code{color:#c8d6e6;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
  details.apidoc pre .base{color:var(--accent)}
  details.apidoc p.hint{margin:6px 0}
  details.apidoc code{color:#9fb4cc;background:#0d131b;border:1px solid var(--line);border-radius:5px;padding:0 5px;font-size:12px}
  @media (max-width:600px){
    .row{flex-direction:column;gap:12px}
    .wrap{padding:26px 14px 60px}
    .search input{width:100%}
    .tools{width:100%}
    .compose-toggle .cta{display:none}
    h1{font-size:23px}
  }
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <h1><span>信息发布板</span></h1>
    <div class="status"><span class="dot"></span>服务运行中 · Belmo</div>
  </header>
  <p class="sub">纯 Python 标准库 · SQLite 持久化 · 零第三方依赖</p>

  <div class="adminbar" id="adminbar" hidden>
    <span class="adminbadge">管理员模式</span>
    <button class="icon" id="logout" type="button">退出管理员</button>
  </div>

  <div class="compose">
    <button type="button" class="compose-toggle" id="composeToggle" aria-expanded="false" aria-controls="composer">
      <span class="plus" aria-hidden="true">+</span>
      <span id="formtitle">发布信息</span>
      <span class="cta" id="composeHint">点击输入管理员密钥</span>
    </button>
    <div class="authbox" id="authbox" hidden>
      <p class="hint" style="margin:0 0 10px">发布、编辑、删除、置顶仅限管理员。输入管理员密钥后进入管理模式。</p>
      <div class="authrow">
        <input type="password" id="adminkey" placeholder="管理员密钥" autocomplete="current-password">
        <button class="btn" id="authbtn" type="button">进入</button>
        <button class="btn ghost" id="authcancel" type="button">取消</button>
      </div>
      <div class="msg" id="authmsg"></div>
    </div>
    <div class="msg" id="msg" role="status" aria-live="polite"></div>
    <section class="panel" id="composer">
    <form id="form">
      <div class="mt">
        <label for="title">标题</label>
        <input id="title" maxlength="120" placeholder="一句话说明这条信息" required>
      </div>
      <div class="mt">
        <label for="content">正文</label>
        <textarea id="content" maxlength="8000" placeholder="支持换行，以及 **加粗**、*斜体*、`代码`、[链接](https://…)" required></textarea>
      </div>
      <div class="row mt">
        <div>
          <label for="category">分类</label>
          <input id="category" maxlength="40" placeholder="公告 / 更新 / 随手记" list="cats" value="公告">
          <datalist id="cats"><option value="公告"><option value="更新"><option value="记录"><option value="随手记"></datalist>
        </div>
        <div>
          <label for="author">署名</label>
          <input id="author" maxlength="40" placeholder="匿名">
        </div>
        <div style="flex:0 0 auto;display:flex;align-items:flex-end">
          <label class="check"><input type="checkbox" id="pinned"> 置顶</label>
        </div>
      </div>
      <div class="formfoot">
        <button class="btn" id="submit" type="submit">发布</button>
        <button class="btn ghost" id="cancel" type="button" style="display:none">取消编辑</button>
        <span class="hint" style="margin-left:auto">Ctrl / ⌘ + Enter 快速发布</span>
      </div>
    </form>
    </section>
  </div>

  <div class="listhead">
    <h2>全部信息 <span class="count" id="count"></span></h2>
    <div class="tools">
      <div class="search"><input id="q" placeholder="搜索标题、正文、分类" autocomplete="off"></div>
    </div>
  </div>
  <div id="posts"><div class="empty">加载中…</div></div>

  <details class="apidoc">
    <summary>HTTP 接口（curl 示例 · 写入需管理员密钥）</summary>
    <p class="hint">读取公开；发布、修改、删除需在请求头带上管理员密钥（<code>X-Admin-Key</code> 或 <code>Authorization: Bearer</code>）：</p>
    <pre><code>curl -X POST <span class="base">/api/posts</span> \
  -H 'Content-Type: application/json' \
  -H 'X-Admin-Key: 你的管理员密钥' \
  -d '{"title":"服务器告警","content":"磁盘使用率 92%","category":"告警"}'</code></pre>
    <p class="hint">表单格式相同：<code>curl -X POST …/api/posts -H 'X-Admin-Key: …' -d 'title=标题&amp;content=正文&amp;category=公告'</code></p>
    <p class="hint">读取：<code>GET /api/posts?q=关键字</code> · 修改：<code>PATCH /api/posts/{id}</code> · 删除：<code>DELETE /api/posts/{id}</code> · 健康检查：<code>GET /healthz</code></p>
  </details>
</div>

<script>
const $ = (id) => document.getElementById(id);
let editingId = null;
let postsCache = [];
const ADMIN_STORE = 'belmoAdminKey';
let adminKey = '';
try { adminKey = localStorage.getItem(ADMIN_STORE) || ''; } catch (e) { adminKey = ''; }
let isAdmin = false;
let bootingAdmin = false;

const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g,
  c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function renderContent(text){
  let h = esc(text);
  h = h.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  h = h.replace(/`([^`\n]+)`/g, '<code>$1</code>');
  h = h.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  h = h.replace(/(^|[\s(])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  return h.replace(/\n/g, '<br>');
}
function fmtTime(iso){
  const d = new Date(iso);
  if (isNaN(d)) return iso || '';
  const p = n => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}
function setMsg(text, kind){
  const el = $('msg');
  el.textContent = text || '';
  el.className = 'msg' + (kind ? ' ' + kind : '');
}
function jsonHeaders(){
  const h = {'Content-Type': 'application/json'};
  if (adminKey) h['X-Admin-Key'] = adminKey;
  return h;
}

function dropAdminState(){
  isAdmin = false;
  adminKey = '';
  try { localStorage.removeItem(ADMIN_STORE); } catch (e) {}
  $('adminbar').hidden = true;
  $('authbox').hidden = true;
  renderPosts();
}

function renderPosts(){
  const box = $('posts');
  const posts = postsCache;
  $('count').textContent = '· ' + posts.length + ' 条';
  if (!posts.length){
    box.innerHTML = '<div class="empty">没有匹配的信息</div>';
    return;
  }
  box.innerHTML = posts.map(p => {
    const pin = p.pinned ? '<span class="pin">置顶</span>' : '';
    return '<article class="post' + (p.pinned ? ' pinned' : '') + '" data-id="' + p.id + '">' +
      '<header><div>' +
        '<h3 class="ptitle">' + pin + esc(p.title) + '</h3>' +
        '<div class="meta">' +
          '<span class="cat">' + esc(p.category || '未分类') + '</span>' +
          '<span>' + esc(fmtTime(p.created_at)) + '</span>' +
          '<span>· ' + esc(p.author || '匿名') + '</span>' +
          '<span>· #' + p.id + '</span>' +
          (p.updated_at && p.updated_at !== p.created_at ? '<span>· 已修改</span>' : '') +
        '</div>' +
      '</div>' + (isAdmin ? '<div class="acts">' +
        '<button class="icon" data-edit="' + p.id + '">编辑</button>' +
        '<button class="icon del" data-del="' + p.id + '">删除</button>' +
      '</div>' : '') + '</header>' +
      '<div class="content">' + renderContent(p.content) + '</div>' +
    '</article>';
  }).join('');
}

async function loadPosts(){
  const q = $('q').value.trim();
  try{
    const r = await fetch('/api/posts' + (q ? '?q=' + encodeURIComponent(q) : ''), {cache: 'no-store'});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const data = await r.json();
    postsCache = data.posts || [];
    renderPosts();
  }catch(e){
    $('posts').innerHTML = '<div class="empty">读取失败：' + esc(e.message) + '</div>';
  }
}

const composer = $('composer');
const composeToggle = $('composeToggle');

function composerHint(){
  return isAdmin ? '点开填写标题与正文' : '点击输入管理员密钥';
}

function openComposer(){
  composeToggle.setAttribute('aria-expanded', 'true');
  $('composeHint').textContent = isAdmin ? '点击收起' : '';
  if (composer.classList.contains('open') && composer.style.maxHeight === 'none') return;
  composer.classList.add('open');
  composer.style.maxHeight = composer.scrollHeight + 'px';
  composer.addEventListener('transitionend', function onEnd(e){
    if (e.propertyName !== 'max-height') return;
    if (!composer.classList.contains('open')) { composer.removeEventListener('transitionend', onEnd); return; }
    composer.style.maxHeight = 'none';
    composer.removeEventListener('transitionend', onEnd);
  });
}

function closeComposer(){
  composeToggle.setAttribute('aria-expanded', 'false');
  $('composeHint').textContent = composerHint();
  if (!composer.classList.contains('open')) return;
  composer.style.maxHeight = composer.scrollHeight + 'px';
  void composer.offsetHeight;
  composer.classList.remove('open');
  composer.style.maxHeight = '0px';
}

async function verifyAdmin(key){
  const r = await fetch('/api/admin/login', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({key: key})
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || ('HTTP ' + r.status));
  return true;
}

async function enterAdmin(){
  const key = $('adminkey').value.trim();
  if (!key){
    $('authmsg').textContent = '请输入管理员密钥';
    $('authmsg').className = 'msg err';
    return;
  }
  $('authbtn').disabled = true;
  $('authmsg').textContent = '验证中…';
  $('authmsg').className = 'msg';
  try{
    await verifyAdmin(key);
    adminKey = key;
    isAdmin = true;
    try { localStorage.setItem(ADMIN_STORE, key); } catch (e) {}
    $('adminkey').value = '';
    $('authmsg').textContent = '';
    $('authmsg').className = 'msg';
    $('authbox').hidden = true;
    $('adminbar').hidden = false;
    renderPosts();
    openComposer();
    setMsg('已进入管理员模式', 'ok');
  }catch(err){
    $('authmsg').textContent = '验证失败：' + (err.message === 'HTTP 503' ? '服务端未配置 ADMIN_KEY' : err.message);
    $('authmsg').className = 'msg err';
  }finally{
    $('authbtn').disabled = false;
  }
}

async function logoutAdmin(){
  try { await fetch('/api/admin/logout', {method: 'POST'}); } catch (e) {}
  dropAdminState();
  resetForm();
  setMsg('已退出管理员模式', '');
}

composeToggle.addEventListener('click', () => {
  if (!isAdmin){
    $('authbox').hidden = false;
    $('adminkey').focus();
    return;
  }
  if (composer.classList.contains('open')) closeComposer(); else openComposer();
});

$('authbtn').addEventListener('click', enterAdmin);
$('authcancel').addEventListener('click', () => {
  $('authbox').hidden = true;
  $('adminkey').value = '';
  $('authmsg').textContent = '';
});
$('adminkey').addEventListener('keydown', (e) => {
  if (e.key === 'Enter'){ e.preventDefault(); enterAdmin(); }
});
$('logout').addEventListener('click', logoutAdmin);

function resetForm(collapse = true){
  editingId = null;
  $('form').reset();
  $('category').value = '公告';
  $('formtitle').textContent = '发布信息';
  $('submit').textContent = '发布';
  $('cancel').style.display = 'none';
  if (collapse) closeComposer();
}

async function submitForm(e){
  if (e) e.preventDefault();
  const title = $('title').value.trim();
  const content = $('content').value.trim();
  if (!title || !content){ setMsg('标题和正文都不能为空', 'err'); return; }
  const payload = {
    title: title,
    content: content,
    category: $('category').value.trim() || '公告',
    author: $('author').value.trim(),
    pinned: $('pinned').checked
  };
  $('submit').disabled = true;
  setMsg(editingId ? '保存中…' : '发布中…');
  try{
    const url = editingId ? '/api/posts/' + editingId : '/api/posts';
    const r = await fetch(url, {
      method: editingId ? 'PATCH' : 'POST',
      headers: jsonHeaders(),
      body: JSON.stringify(payload)
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok){
      if (r.status === 401 || r.status === 503) dropAdminState();
      throw new Error(data.error || ('HTTP ' + r.status));
    }
    setMsg(editingId ? '已保存 ✓' : '已发布 ✓', 'ok');
    resetForm();
    await loadPosts();
  }catch(err){
    setMsg('失败：' + err.message, 'err');
  }finally{
    $('submit').disabled = false;
  }
}

function startEdit(id){
  const p = postsCache.find(x => String(x.id) === String(id));
  if (!p) return;
  editingId = p.id;
  $('title').value = p.title;
  $('content').value = p.content;
  $('category').value = p.category || '';
  $('author').value = p.author === '匿名' ? '' : (p.author || '');
  $('pinned').checked = !!p.pinned;
  $('formtitle').textContent = '编辑信息 #' + p.id;
  $('submit').textContent = '保存修改';
  $('cancel').style.display = 'inline-block';
  setMsg('');
  openComposer();
  window.scrollTo({top: 0, behavior: 'smooth'});
}

async function removePost(id){
  if (!confirm('确定删除这条信息？')) return;
  try{
    const r = await fetch('/api/posts/' + id, {method: 'DELETE', headers: adminKey ? {'X-Admin-Key': adminKey} : {}});
    if (!r.ok && r.status !== 204){
      const d = await r.json().catch(() => ({}));
      if (r.status === 401 || r.status === 503) dropAdminState();
      throw new Error(d.error || ('HTTP ' + r.status));
    }
    if (String(editingId) === String(id)) resetForm();
    setMsg('已删除', 'ok');
    await loadPosts();
  }catch(err){
    setMsg('删除失败：' + err.message, 'err');
  }
}

$('form').addEventListener('submit', submitForm);
$('cancel').addEventListener('click', () => { resetForm(); setMsg(''); });
$('content').addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) submitForm(e);
});
let searchTimer = null;
$('q').addEventListener('input', () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(loadPosts, 220);
});
$('posts').addEventListener('click', (e) => {
  const edit = e.target.closest('[data-edit]');
  const del = e.target.closest('[data-del]');
  if (edit) startEdit(edit.getAttribute('data-edit'));
  if (del) removePost(del.getAttribute('data-del'));
});
const baseEl = document.querySelector('details.apidoc .base');
if (baseEl) baseEl.textContent = location.origin + '/api/posts';

async function bootAdmin(){
  if (!adminKey) return;
  bootingAdmin = true;
  try{
    await verifyAdmin(adminKey);
    isAdmin = true;
    $('adminbar').hidden = false;
    $('composeHint').textContent = composerHint();
  }catch(e){
    adminKey = '';
    try { localStorage.removeItem(ADMIN_STORE); } catch (err) {}
  }finally{
    bootingAdmin = false;
  }
}

bootAdmin().finally(loadPosts);
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- handler ---

class Handler(BaseHTTPRequestHandler):
    server_version = "belmo-info-board/1.2"
    protocol_version = "HTTP/1.1"

    def _send(self, status, body: bytes, content_type="text/plain; charset=utf-8", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        if getattr(self, "_head", False) or self.command == "HEAD":
            return
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status, obj, extra=None):
        headers = {"Cache-Control": "no-store", "Access-Control-Allow-Origin": "*"}
        if extra:
            headers.update(extra)
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", headers)

    # -- admin auth -------------------------------------------------------
    def _request_admin_key(self):
        """从 Authorization: Bearer、X-Admin-Key 或 Cookie 中取管理员密钥。"""
        auth = self.headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
            if token:
                return token
        header_key = (self.headers.get("X-Admin-Key") or "").strip()
        if header_key:
            return header_key
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == ADMIN_COOKIE:
                return unquote(value).strip()
        return ""

    def _drain_body(self):
        """错误响应前把请求体读完，避免 HTTP/1.1 keep-alive 连接错位。"""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if 0 < length <= 2_000_000:
            try:
                self.rfile.read(length)
            except Exception:
                pass

    def _require_admin(self):
        """未配置密钥或密钥不符时直接回错误并返回 False。"""
        if not ADMIN_KEY:
            self._drain_body()
            self._json(503, {"error": "服务端未配置 ADMIN_KEY，写入功能已关闭"})
            return False
        key = self._request_admin_key()
        if not key or not hmac.compare_digest(key, ADMIN_KEY):
            self._drain_body()
            self._json(401, {"error": "需要管理员密钥：Authorization: Bearer <key> 或 X-Admin-Key: <key>"},
                       {"WWW-Authenticate": 'Bearer realm="admin"'})
            return False
        return True

    def _login(self):
        if not ADMIN_KEY:
            self._json(503, {"ok": False, "error": "服务端未配置 ADMIN_KEY，写入功能已关闭"})
            return
        data = self._read_payload() or {}
        key = str(data.get("key", "")).strip()
        if key and hmac.compare_digest(key, ADMIN_KEY):
            cookie = "%s=%s; Path=/; Max-Age=604800; HttpOnly; SameSite=Strict" % (ADMIN_COOKIE, quote(key, safe=""))
            self._json(200, {"ok": True, "admin": True}, {"Set-Cookie": cookie})
        else:
            self._json(401, {"ok": False, "error": "管理员密钥不正确"})

    def _read_payload(self):
        """读取请求体：JSON 或 application/x-www-form-urlencoded。返回 dict 或 None。"""
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 200_000:
            return {}
        raw = self.rfile.read(length)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "application/x-www-form-urlencoded" in ctype:
            return {k: v[0] for k, v in parse_qs(text, keep_blank_values=True).items()}
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # 未声明类型的表单体、或 JSON 之外的各种小错误，回退为表单解析
            if "=" in text:
                return {k: v[0] for k, v in parse_qs(text, keep_blank_values=True).items()}
            return None
        return data if isinstance(data, dict) else None

    def _clean(self, data, partial=False):
        """校验并截断字段；返回 (fields, error)。"""
        out = {}
        if not partial or "title" in data:
            out["title"] = str(data.get("title", "")).strip()
            if not out["title"]:
                return None, "title 不能为空"
            out["title"] = out["title"][:MAX_TITLE]
        if not partial or "content" in data:
            out["content"] = str(data.get("content", "")).strip()
            if not out["content"]:
                return None, "content 不能为空"
            out["content"] = out["content"][:MAX_CONTENT]
        if not partial or "category" in data:
            out["category"] = (str(data.get("category", "")).strip() or "公告")[:MAX_CATEGORY]
        if not partial or "author" in data:
            out["author"] = (str(data.get("author", "")).strip() or "匿名")[:MAX_AUTHOR]
        if not partial or "pinned" in data:
            val = data.get("pinned", False)
            out["pinned"] = bool(val) and str(val).lower() not in ("0", "false", "none", "")
        return out, None

    def log_message(self, fmt, *args):
        sys.stdout.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))
        sys.stdout.flush()

    def _post_id(self, prefix="/api/posts/"):
        path = self.path.split("?", 1)[0].rstrip("/")
        if not path.startswith(prefix):
            return None
        tail = path[len(prefix):]
        return int(tail) if tail.isdigit() else None

    # -- routes -----------------------------------------------------------
    def do_GET(self):
        path, _, query = self.path.partition("?")
        path = path.rstrip("/") or "/"
        if path == "/":
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8",
                       {"Cache-Control": "no-store"})
        elif path in ("/healthz", "/health"):
            self._json(200, {"status": "ok"})
        elif path == "/api/config":
            self._json(200, {"posting_requires_token": True, "admin_configured": bool(ADMIN_KEY)})
        elif path == "/api/posts":
            params = {}
            for part in query.split("&"):
                if "=" in part:
                    k, v = part.split("=", 1)
                    params[k] = v
            q = unquote_plus(params.get("q", "")).strip()
            category = unquote_plus(params.get("category", "")).strip()
            posts = list_posts(q, category)
            self._json(200, {"posts": posts, "count": len(posts)})
        elif path.startswith("/api/posts/"):
            post_id = self._post_id()
            if post_id is None:
                self._json(400, {"error": "无效的 id"})
                return
            post = get_post(post_id)
            if post:
                self._json(200, {"post": post})
            else:
                self._json(404, {"error": "没有这条信息"})
        else:
            self._json(404, {"error": "not found"})

    def do_HEAD(self):
        self._head = True
        self.do_GET()

    def do_POST(self):
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/api/admin/login":
            self._login()
            return
        if path == "/api/admin/logout":
            self._json(200, {"ok": True},
                       {"Set-Cookie": ADMIN_COOKIE + "=; Path=/; Max-Age=0; SameSite=Strict"})
            return
        if path != "/api/posts":
            self._drain_body()
            self._json(404, {"error": "not found"})
            return
        if not self._require_admin():
            return
        data = self._read_payload()
        if data is None:
            self._json(400, {"error": "请求体必须是 JSON 对象或表单"})
            return
        fields, error = self._clean(data, partial=False)
        if error:
            self._json(400, {"error": error})
            return
        post = create_post(fields["title"], fields["content"], fields["category"],
                           fields["author"], fields["pinned"])
        self._json(201, {"post": post})

    def _update(self):
        if not self._require_admin():
            return
        post_id = self._post_id()
        if post_id is None:
            self._json(400, {"error": "无效的 id"})
            return
        data = self._read_payload()
        if data is None:
            self._json(400, {"error": "请求体必须是 JSON 对象或表单"})
            return
        fields, error = self._clean(data, partial=True)
        if error:
            self._json(400, {"error": error})
            return
        post = update_post(post_id, fields)
        if post:
            self._json(200, {"post": post})
        else:
            self._json(404, {"error": "没有这条信息"})

    do_PATCH = _update
    do_PUT = _update

    def do_DELETE(self):
        if not self._require_admin():
            return
        post_id = self._post_id()
        if post_id is None:
            self._json(400, {"error": "无效的 id"})
            return
        if not delete_post(post_id):
            self._json(404, {"error": "没有这条信息"})
            return
        self._send(204, b"")

    def do_OPTIONS(self):
        self._send(204, b"", extra={
            "Allow": "GET, HEAD, POST, PATCH, PUT, DELETE, OPTIONS",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "Content-Type, Authorization, X-Admin-Key",
            "Access-Control-Allow-Methods": "GET, HEAD, POST, PATCH, PUT, DELETE, OPTIONS",
        })


def main():
    init_db()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print("belmo info board listening on %s:%d (db: %s)"
          % (HOST, PORT, os.path.abspath(DB_PATH)), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
