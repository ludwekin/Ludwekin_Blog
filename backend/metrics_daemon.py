#!/usr/bin/env python3
"""SG-01 telemetry + GitHub cache API for the ludwekin control center.

Stdlib only. Listens on 127.0.0.1:8090 and is proxied by nginx at /api/.
"""

import datetime
import hashlib
import json
import mimetypes
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "127.0.0.1"
PORT = 8090

GITHUB_USER = "ludwekin"
GH_TTL = 600
GH_UA = "ludwekin-control-center/1.0 (+https://7771212.xyz)"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GH_CACHE_FILE = os.path.join(BASE_DIR, "github-cache.json")
SITE_STATE_FILE = os.path.join(BASE_DIR, "site-state.json")
BLOG_DIR = os.path.join(BASE_DIR, "blog-posts")
BLOG_TTL = 300

_started = time.time()
_cpu_prev = None
_net_prev = None

_gh_lock = threading.Lock()
_gh_state = {"data": None, "fetched_at": 0.0, "running": False}


# ---------------------------------------------------------------- system

def read_cpu_percent():
    global _cpu_prev
    try:
        with open("/proc/stat", "r") as f:
            parts = f.readline().split()
        values = [int(v) for v in parts[1:]]
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        total = sum(values)
        pct = 0.0
        if _cpu_prev is not None:
            dt = total - _cpu_prev[0]
            di = idle - _cpu_prev[1]
            if dt > 0:
                pct = max(0.0, min(100.0, (dt - di) * 100.0 / dt))
        _cpu_prev = (total, idle)
        return round(pct, 1)
    except Exception:
        return 0.0


def read_net():
    global _net_prev
    rx = tx = 0
    try:
        with open("/proc/net/dev", "r") as f:
            for line in f.readlines()[2:]:
                if ":" not in line:
                    continue
                iface, data = line.split(":", 1)
                if iface.strip() == "lo":
                    continue
                fields = data.split()
                rx += int(fields[0])
                tx += int(fields[8])
    except Exception:
        pass
    now = time.time()
    rx_rate = tx_rate = 0.0
    if _net_prev is not None:
        elapsed = now - _net_prev[2]
        if elapsed > 0.05:
            rx_rate = max(0.0, (rx - _net_prev[0]) / elapsed / 1024.0)
            tx_rate = max(0.0, (tx - _net_prev[1]) / elapsed / 1024.0)
    _net_prev = (rx, tx, now)
    return round(rx_rate, 1), round(tx_rate, 1), round(rx / 1048576.0, 1), round(tx / 1048576.0, 1)


def read_meminfo():
    info = {}
    try:
        with open("/proc/meminfo", "r") as f:
            for line in f:
                key, value = line.split(":", 1)
                info[key.strip()] = int(value.strip().split()[0])
    except Exception:
        return {}
    return info


def read_load():
    try:
        with open("/proc/loadavg", "r") as f:
            parts = f.read().split()
        load1, load5, load15 = float(parts[0]), float(parts[1]), float(parts[2])
        running, total = parts[3].split("/")
        return load1, load5, load15, int(running), int(total)
    except Exception:
        return 0.0, 0.0, 0.0, 0, 0


def read_uptime():
    try:
        with open("/proc/uptime", "r") as f:
            return int(float(f.read().split()[0]))
    except Exception:
        return 0


def read_disk():
    try:
        st = os.statvfs("/")
        total = st.f_blocks * st.f_frsize
        free = st.f_bfree * st.f_frsize
        avail = st.f_bavail * st.f_frsize
        used = total - free
        pct = used * 100.0 / (used + avail) if (used + avail) else 0.0
        return round(used / 1073741824.0, 1), round(total / 1073741824.0, 1), round(pct, 1)
    except Exception:
        return 0.0, 0.0, 0.0


def read_temp():
    candidates = [
        "/sys/class/thermal/thermal_zone0/temp",
        "/sys/class/hwmon/hwmon0/temp1_input",
    ]
    for path in candidates:
        try:
            with open(path, "r") as f:
                return round(int(f.read().strip()) / 1000.0, 1)
        except Exception:
            continue
    return None


def metrics_payload():
    cpu_pct = read_cpu_percent()
    rx_rate, tx_rate, rx_total, tx_total = read_net()
    mem = read_meminfo()
    mem_total = mem.get("MemTotal", 0)
    mem_avail = mem.get("MemAvailable", mem.get("MemFree", 0))
    mem_used = max(0, mem_total - mem_avail)
    swap_total = mem.get("SwapTotal", 0)
    swap_free = mem.get("SwapFree", 0)
    swap_used = max(0, swap_total - swap_free)
    load1, load5, load15, running, procs = read_load()
    disk_used, disk_total, disk_pct = read_disk()

    return {
        "ts": time.time(),
        "node": {"host": "SG-01", "ip": "43.163.117.238", "region": "Singapore / AS132203"},
        "cpu": {
            "pct": cpu_pct,
            "cores": os.cpu_count() or 1,
            "load1": load1,
            "load5": load5,
            "load15": load15,
            "running": running,
            "procs": procs,
        },
        "mem": {
            "pct": round(mem_used * 100.0 / mem_total, 1) if mem_total else 0.0,
            "used_kb": mem_used,
            "total_kb": mem_total,
            "swap_pct": round(swap_used * 100.0 / swap_total, 1) if swap_total else 0.0,
            "swap_used_kb": swap_used,
            "swap_total_kb": swap_total,
        },
        "disk": {"pct": disk_pct, "used_gb": disk_used, "total_gb": disk_total},
        "uptime_sec": read_uptime(),
        "net": {"rx_kbps": rx_rate, "tx_kbps": tx_rate, "rx_total_mb": rx_total, "tx_total_mb": tx_total},
        "temp_c": read_temp(),
    }


# ---------------------------------------------------------------- github

def _http_json(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": GH_UA,
        "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _slim_repo(r):
    return {
        "name": r.get("name"),
        "description": r.get("description"),
        "html_url": r.get("html_url"),
        "language": r.get("language"),
        "fork": r.get("fork", False),
        "archived": r.get("archived", False),
        "pushed_at": r.get("pushed_at"),
        "updated_at": r.get("updated_at"),
        "stargazers_count": r.get("stargazers_count", 0),
        "topics": r.get("topics", []),
        "size": r.get("size", 0),
    }


def _slim_event(e):
    repo = e.get("repo") or {}
    return {
        "type": e.get("type"),
        "created_at": e.get("created_at"),
        "repo": repo.get("name") if isinstance(repo, dict) else None,
    }


def fetch_github():
    user = _http_json("https://api.github.com/users/" + GITHUB_USER)
    repos = _http_json("https://api.github.com/users/%s/repos?per_page=100&sort=pushed" % GITHUB_USER)
    try:
        events = _http_json("https://api.github.com/users/%s/events/public?per_page=100" % GITHUB_USER)
    except Exception:
        events = []

    data = {
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "user": {
            "login": user.get("login"),
            "name": user.get("name"),
            "html_url": user.get("html_url"),
            "blog": user.get("blog"),
            "public_repos": user.get("public_repos", len(repos)),
            "followers": user.get("followers", 0),
        },
        "repos": [_slim_repo(r) for r in repos],
        "events": [_slim_event(e) for e in events],
    }
    return data


def _read_disk_cache():
    try:
        with open(GH_CACHE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write_disk_cache(data):
    try:
        tmp = GH_CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, GH_CACHE_FILE)
    except Exception:
        pass


def _refresh_worker():
    try:
        data = fetch_github()
        with _gh_lock:
            _gh_state["data"] = data
            _gh_state["fetched_at"] = time.time()
        _write_disk_cache(data)
    except Exception:
        pass
    finally:
        with _gh_lock:
            _gh_state["running"] = False


def _start_refresh():
    with _gh_lock:
        if _gh_state["running"]:
            return
        _gh_state["running"] = True
    threading.Thread(target=_refresh_worker, daemon=True).start()


def github_payload():
    now = time.time()
    with _gh_lock:
        data = _gh_state["data"]
        fetched = _gh_state["fetched_at"]

    if data is None:
        cached = _read_disk_cache()
        if cached:
            data = cached
            with _gh_lock:
                _gh_state["data"] = data
                _gh_state["fetched_at"] = now - GH_TTL + 60

    if data is None:
        try:
            data = fetch_github()
            with _gh_lock:
                _gh_state["data"] = data
                _gh_state["fetched_at"] = time.time()
            _write_disk_cache(data)
            return data
        except Exception as exc:
            return {"error": str(exc), "repos": [], "events": []}

    if now - fetched > GH_TTL:
        _start_refresh()

    return data


# ---------------------------------------------------------------- site state

_state_lock = threading.Lock()
_site_state = None
_tz_cst = datetime.timezone(datetime.timedelta(hours=8))
VID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")


def _default_site_state():
    return {
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "visitors": {},
        "days": {},
        "feedback": {},
        "views": {},
        "view_vids": {},
        "comments": {},
    }


def _load_site_state():
    global _site_state
    if _site_state is None:
        data = None
        try:
            with open(SITE_STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = None
        if not isinstance(data, dict):
            data = {}
        for key, value in _default_site_state().items():
            data.setdefault(key, value)
        _site_state = data
    return _site_state


def _save_site_state():
    state = _site_state
    if state is None:
        return
    try:
        tmp = SITE_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, SITE_STATE_FILE)
    except Exception:
        pass


def record_visit(vid):
    if not vid or not VID_RE.match(vid):
        return {"error": "invalid visitor id"}
    now = datetime.datetime.now(_tz_cst)
    today = now.strftime("%Y-%m-%d")
    cutoff = (now - datetime.timedelta(days=90)).strftime("%Y-%m-%d")
    with _state_lock:
        state = _load_site_state()
        visitors = state["visitors"]
        days = state["days"]
        is_new = vid not in visitors
        if is_new:
            visitors[vid] = len(visitors) + 1
        you = visitors[vid]
        day_list = days.get(today)
        if not isinstance(day_list, list):
            day_list = []
            days[today] = day_list
        if vid not in day_list:
            day_list.append(vid)
        state["days"] = {k: v for k, v in days.items() if k >= cutoff}
        _save_site_state()
        return {
            "you": you,
            "total": len(visitors),
            "today": len(day_list),
            "new": is_new,
            "date": today,
        }


def _feedback_summary(state, vid=None):
    votes = state.get("feedback", {})
    likes = sum(1 for v in votes.values() if v == "like")
    dislikes = sum(1 for v in votes.values() if v == "dislike")
    return {
        "like": likes,
        "dislike": dislikes,
        "total": likes + dislikes,
        "your": votes.get(vid) if vid else None,
    }


def feedback_payload(vid=None):
    with _state_lock:
        state = _load_site_state()
        return _feedback_summary(state, vid)


def update_feedback(vid, vote_type):
    if not vid or not VID_RE.match(vid):
        return {"error": "invalid visitor id"}
    if vote_type not in ("like", "dislike"):
        return {"error": "invalid vote type"}
    with _state_lock:
        state = _load_site_state()
        votes = state.setdefault("feedback", {})
        current = votes.get(vid)
        if current == vote_type:
            votes.pop(vid, None)
            action = "removed"
        else:
            votes[vid] = vote_type
            action = "changed" if current else "created"
        _save_site_state()
        out = _feedback_summary(state, vid)
        out["action"] = action
        return out


def record_view(path, vid):
    if not path or not path.startswith("/") or len(path) > 240:
        return {"error": "invalid path"}
    if vid and not VID_RE.match(vid):
        vid = ""
    with _state_lock:
        state = _load_site_state()
        views = state.setdefault("views", {})
        view_vids = state.setdefault("view_vids", {})
        views[path] = int(views.get(path, 0)) + 1
        vids = view_vids.get(path)
        if not isinstance(vids, list):
            vids = []
            view_vids[path] = vids
        if vid and vid not in vids:
            vids.append(vid)
        _save_site_state()
        return {"path": path, "views": views[path], "visitors": len(vids)}


def views_payload():
    with _state_lock:
        state = _load_site_state()
        views = state.get("views", {})
        view_vids = state.get("view_vids", {})
        return {
            "views": views,
            "visitors": {k: len(v) for k, v in view_vids.items() if isinstance(v, list)},
            "total": sum(int(v) for v in views.values()),
        }


_comment_last = {}


def _clean(text, limit):
    text = (text or "").strip()
    return text[:limit]


def get_comments(path):
    if not path or not path.startswith("/posts/") or len(path) > 240:
        return {"comments": [], "count": 0}
    with _state_lock:
        state = _load_site_state()
        items = state.get("comments", {}).get(path, [])
        if not isinstance(items, list):
            items = []
        return {"comments": list(reversed(items[-100:])), "count": len(items)}


def add_comment(path, name, content, client_ip):
    if not path or not path.startswith("/posts/") or len(path) > 240:
        return {"error": "invalid path"}
    name = _clean(name, 30)
    content = _clean(content, 2000)
    if not name:
        return {"error": "请输入昵称"}
    if not content:
        return {"error": "评论内容不能为空"}
    now = time.time()
    last = _comment_last.get(client_ip or "unknown", 0)
    if now - last < 15:
        return {"error": "发言太快了，请稍后再试"}
    _comment_last[client_ip or "unknown"] = now
    with _state_lock:
        state = _load_site_state()
        comments = state.setdefault("comments", {})
        items = comments.get(path)
        if not isinstance(items, list):
            items = []
            comments[path] = items
        items.append({"name": name, "content": content, "ts": int(now)})
        if len(items) > 300:
            del items[:-300]
        _save_site_state()
        return {"ok": True, "comments": list(reversed(items[-100:])), "count": len(items)}


# ---------------------------------------------------------------- blog

_posts_lock = threading.Lock()
_posts_cache = {"ts": 0.0, "posts": []}
SKIP_POSTS = {
    "test/index.md",
    "markdown.md",
    "markdown-extended.md",
    "expressive-code.md",
    "guide/index.md",
    "video.md",
    "draft.md",
}


def _parse_frontmatter(text):
    text = text.lstrip("\ufeff")
    fm = {}
    tags = []
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n?\n?", text, re.S)
    if not match:
        fm["tags"] = tags
        return fm, text
    body = text[match.end():]
    in_tags = False
    for line in match.group(1).splitlines():
        item = re.match(r"^\s*-\s+(.*)$", line)
        if item and in_tags:
            tags.append(item.group(1).strip().strip("'\""))
            continue
        kv = re.match(r"^([A-Za-z0-9_]+):\s*(.*)$", line)
        if kv:
            key, value = kv.group(1), kv.group(2).strip().strip("'\"")
            in_tags = key == "tags"
            if key == "tags":
                tags = []
                if value:
                    if value.startswith("[") and value.endswith("]"):
                        tags = [t.strip().strip("'\"") for t in value[1:-1].split(",") if t.strip()]
                    else:
                        tags = [t.strip() for t in value.split(",") if t.strip()]
            else:
                fm[key] = value
        else:
            in_tags = False
    fm["tags"] = tags
    return fm, body


def _excerpt_from(body, limit=170):
    text = re.sub(r"```.*?```", " ", body, flags=re.S)
    text = re.sub(r"`[^`]*`", " ", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"^:::.*$", " ", text, flags=re.M)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[#>*_~|]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _post_slug(relpath):
    return hashlib.md5(relpath.encode("utf-8")).hexdigest()[:10]


def _scan_posts():
    if not os.path.isdir(BLOG_DIR):
        return []
    posts = []
    for root, _dirs, files in os.walk(BLOG_DIR):
        for name in files:
            if not name.endswith((".md", ".mdx")):
                continue
            rel = os.path.relpath(os.path.join(root, name), BLOG_DIR).replace(os.sep, "/")
            if rel in SKIP_POSTS or rel.startswith("preview_photos/"):
                continue
            try:
                with open(os.path.join(root, name), "r", encoding="utf-8", errors="ignore") as f:
                    text = f.read()
            except Exception:
                continue
            fm, body = _parse_frontmatter(text)
            if str(fm.get("draft", "")).lower() == "true":
                continue
            title = fm.get("title") or ""
            if not title:
                heading = re.search(r"^#\s+(.+)$", body, re.M)
                title = heading.group(1).strip() if heading else (os.path.basename(os.path.dirname(rel)) or os.path.splitext(name)[0])
            published = fm.get("published") or fm.get("date") or ""
            category = fm.get("category") or (fm["tags"][0] if fm["tags"] else "笔记")
            tags = [t for t in fm.get("tags", []) if t][:4]
            excerpt = fm.get("description") or fm.get("summary") or _excerpt_from(body)
            if not str(excerpt).strip():
                excerpt = _excerpt_from(body)
            chars = len(re.sub(r"\s+", "", body))
            read_min = max(1, min(30, round(chars / 450)))
            slug = _post_slug(rel)
            posts.append({
                "slug": slug,
                "title": title.strip(),
                "published": published,
                "category": category.strip() if isinstance(category, str) else "笔记",
                "tags": tags,
                "excerpt": re.sub(r"\s+", " ", str(excerpt)).strip()[:180],
                "read_min": read_min,
                "path": rel,
                "source": "https://github.com/ludwekin/ludwekin.github.io/blob/main/src/content/posts/" + urllib.parse.quote(rel),
            })
    posts.sort(key=lambda p: str(p.get("published") or ""), reverse=True)
    return posts


def load_posts():
    now = time.time()
    with _posts_lock:
        if _posts_cache["posts"] and now - _posts_cache["ts"] < BLOG_TTL:
            return _posts_cache["posts"]
    posts = _scan_posts()
    with _posts_lock:
        _posts_cache["ts"] = now
        _posts_cache["posts"] = posts
    return posts


def _rewrite_image_paths(relpath, body):
    base_dir = os.path.dirname(os.path.join(BLOG_DIR, relpath))
    blog_root = os.path.realpath(BLOG_DIR)

    def resolve(raw):
        raw = (raw or "").strip().strip("<>")
        for candidate in (os.path.normpath(os.path.join(base_dir, raw)),
                          os.path.normpath(os.path.join(BLOG_DIR, raw))):
            real = os.path.realpath(candidate)
            if real.startswith(blog_root + os.sep) and os.path.isfile(real):
                rel = os.path.relpath(real, blog_root).replace(os.sep, "/")
                return "/api/article-image?p=" + urllib.parse.quote(rel)
        return None

    def md_img(match):
        alt = match.group(1)
        target = match.group(2) or match.group(3)
        return "![%s](%s)" % (alt, resolve(target) or target)

    body = re.sub(r"!\[([^\]]*)\]\((?:<([^>]+)>|([^)\s]+))\)", md_img, body)

    def html_img(match):
        url = resolve(match.group(1))
        return match.group(0) if not url else match.group(0).replace(match.group(1), url, 1)

    body = re.sub(r'<img[^>]+src=["\']([^"\']+)["\']', html_img, body, flags=re.I)
    return body


def post_payload(slug):
    target = None
    for post in load_posts():
        if post["slug"] == slug:
            target = post
            break
    if target is None:
        return None
    try:
        with open(os.path.join(BLOG_DIR, target["path"]), "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except Exception:
        return None
    _fm, body = _parse_frontmatter(text)
    out = dict(target)
    out["body"] = _rewrite_image_paths(target["path"], body)
    return out


def article_image(path_param):
    if not path_param:
        return None, None
    blog_root = os.path.realpath(BLOG_DIR)
    candidate = os.path.realpath(os.path.join(BLOG_DIR, path_param))
    if not candidate.startswith(blog_root + os.sep) or not os.path.isfile(candidate):
        return None, None
    ctype = mimetypes.guess_type(candidate)[0] or "application/octet-stream"
    try:
        with open(candidate, "rb") as f:
            return f.read(), ctype
    except Exception:
        return None, None


# ---------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    server_version = "ControlCenter/1.1"

    def do_GET(self):
        path, _, query = self.path.partition("?")
        params = urllib.parse.parse_qs(query)
        if path == "/api/metrics":
            self._json(metrics_payload())
        elif path == "/api/github":
            self._json(github_payload())
        elif path == "/api/posts":
            posts = load_posts()
            self._json({"posts": posts, "total": len(posts)})
        elif path == "/api/post":
            data = post_payload(params.get("slug", [""])[0])
            if data is None:
                self._json({"error": "post not found"}, status=404)
            else:
                self._json(data)
        elif path == "/api/article-image":
            content, ctype = article_image(params.get("p", [""])[0])
            if content is None:
                self._json({"error": "image not found"}, status=404)
            else:
                self._bytes(content, ctype)
        elif path == "/api/visit":
            self._json(record_visit(params.get("vid", [""])[0]))
        elif path == "/api/feedback":
            self._json(feedback_payload(params.get("vid", [""])[0]))
        elif path == "/api/pv":
            self._json(record_view(params.get("path", [""])[0], params.get("vid", [""])[0]))
        elif path == "/api/views":
            self._json(views_payload())
        elif path == "/api/comments":
            self._json(get_comments(params.get("path", [""])[0]))
        elif path == "/api/health":
            self._json({"ok": True, "uptime_sec": int(time.time() - _started)})
        else:
            self._json({"error": "not found"}, status=404)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 8192:
                raise ValueError("bad body size")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._json({"error": "bad request"}, status=400)
            return
        if path == "/api/feedback":
            self._json(update_feedback(str(payload.get("vid") or ""), str(payload.get("type") or "")))
        elif path == "/api/comments":
            ip = self.headers.get("X-Real-IP", "")
            self._json(add_comment(str(payload.get("path") or ""), str(payload.get("name") or ""), str(payload.get("content") or ""), ip))
        else:
            self._json({"error": "not found"}, status=404)

    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _bytes(self, body, ctype, cache="public, max-age=2592000"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


def main():
    cached = _read_disk_cache()
    if cached:
        with _gh_lock:
            _gh_state["data"] = cached
            _gh_state["fetched_at"] = time.time() - GH_TTL
    _start_refresh()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
