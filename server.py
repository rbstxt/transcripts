#!/usr/bin/env python3
"""Read-only search API + static UI for the transcripts SQLite index. Python stdlib only.

Local mode (default): no auth, generous limits, opens the browser.
Public mode (TV_PUBLIC=1): Turnstile-gated signed session cookie, per-session / per-IP
rate limits, query-cost caps, bounded concurrency, strict security headers.
Meant to sit behind nginx + Cloudflare Tunnel; see deploy/.
"""
import base64, hashlib, hmac, json, os, re, secrets, sqlite3, sys, threading, time, unicodedata, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, urlencode
from urllib.request import Request, urlopen

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from shortidx import query_token, RUN as NOSPACE_RUN, m_lang, m_country, m_role, m_warn

env = os.environ.get
PUBLIC = env("TV_PUBLIC") == "1"
DB = env("TV_DB", os.path.join(HERE, "data", "transcripts.db"))
HOST_BIND = env("TV_BIND", "127.0.0.1")
PORT = int(env("TV_PORT", "47321"))
STATIC = os.path.join(HERE, "static")
PAGE = 40

# ---- public-mode settings (all overridable by env) ----
SITEKEY = env("TURNSTILE_SITEKEY", "")
TS_SECRET = env("TURNSTILE_SECRET", "")
EXPECT_HOST = env("TV_HOSTNAME", "")            # hostname Turnstile must report
SESSION_KEY = (env("TV_SESSION_KEY") or secrets.token_hex(32)).encode()
SESSION_TTL = int(env("TV_SESSION_TTL", str(24 * 3600)))
QUERY_BUDGET = float(env("TV_QUERY_BUDGET", "3" if PUBLIC else "20"))   # seconds per SQL statement
DB_SLOTS = int(env("TV_DB_SLOTS", "4" if PUBLIC else "16"))            # concurrent searches / reads
HEAVY_SLOTS = int(env("TV_HEAVY_SLOTS", "2" if PUBLIC else "8"))       # concurrent counts / random (separate pool)
COUNT_BUDGET = float(env("TV_COUNT_BUDGET", "1.5" if PUBLIC else "20"))
MAX_HANDLERS = int(env("TV_MAX_HANDLERS", "64"))                       # concurrent connections
COUNT_CAP = int(env("TV_COUNT_CAP", "10000")) if PUBLIC else 0         # 0 = exact counts

_local = threading.local()
def conn():
    c = getattr(_local, "c", None)
    if c is None:
        c = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True, check_same_thread=False)
        c.execute("PRAGMA mmap_size=8000000000")
        c.execute("PRAGMA cache_size=-100000")
        _local.c = c
    return c

class Busy(Exception):
    pass

_db_slots = threading.BoundedSemaphore(DB_SLOTS)
_heavy_slots = threading.BoundedSemaphore(HEAVY_SLOTS)
def run(sql, args=(), heavy=False, budget=None):
    """Execute one read query with a time budget. Heavy queries (counts, random) use their own
    pool so that flooding them can never starve normal searching and reading."""
    pool = _heavy_slots if heavy else _db_slots
    if not pool.acquire(timeout=0.5 if heavy else 2.0):
        raise Busy()
    try:
        c = conn()
        deadline = time.monotonic() + (budget or QUERY_BUDGET)
        c.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
        try:
            return c.execute(sql, args).fetchall()
        finally:
            c.set_progress_handler(None, 0)
    finally:
        pool.release()

# ---------------- text helpers ----------------
def _fold1(c):
    if "가" <= c <= "힯":
        return c
    b = unicodedata.normalize("NFKD", c)[:1].lower()[:1]
    return b or c

def fold(s):
    """lowercase + strip diacritics, keeping one output char per input char"""
    return "".join(_fold1(c) for c in s)

def term_regex(t):
    """2-char words in spaced scripts match whole words (like the fts2 index)"""
    ft = re.escape(fold(t))
    if len(t) == 2 and not NOSPACE_RUN.search(t):
        return re.compile(r"(?<![^\W_])" + ft + r"(?![^\W_])")
    return re.compile(ft)

def parse_terms(q):
    """'foo "bar baz" 仕事' -> ['foo', 'bar baz', '仕事']"""
    terms = [a or b for a, b in re.findall(r'"([^"]+)"|(\S+)', q or "")]
    return [t.strip() for t in terms if t.strip()]

def snippet(text, terms, width=110):
    if not terms:
        return text[:width * 2]
    ft = fold(text)
    pos = -1
    for t in terms:
        m = term_regex(t).search(ft)
        if m and (pos < 0 or m.start() < pos):
            pos = m.start()
    if pos < 0 or len(text) <= width * 2:
        return text[:width * 2]
    start = max(0, pos - width // 2)
    end = min(len(text), start + width * 2)
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")

# ---------------- query building ----------------
class BadQuery(ValueError):
    pass

LIMITS = dict(q_chars=200, terms=8, country=40, language=40, warn=7, tag=8) if PUBLIC else \
         dict(q_chars=2000, terms=50, country=500, language=500, warn=50, tag=50)

def one(p, k, default=""):
    v = p.get(k)
    return v[0] if v else default

def multi(p, k):
    return [x for x in one(p, k).split(",") if x]

def validate(p):
    q = one(p, "q")
    if len(q) > LIMITS["q_chars"]:
        raise BadQuery(f"検索語が長すぎます（{LIMITS['q_chars']} 文字まで）")
    terms = parse_terms(q)
    if len(terms) > LIMITS["terms"]:
        raise BadQuery(f"語が多すぎます（{LIMITS['terms']} 語まで）")
    if PUBLIC and any(len(t) == 1 for t in terms):
        raise BadQuery("1 文字だけの語は全件走査になるため、公開版では使えません。2 文字以上にしてください")
    for k in ("country", "language", "warn"):
        if len(multi(p, k)) > LIMITS[k]:
            raise BadQuery("フィルタが多すぎます")
    if len(p.get("tag", [])) > LIMITS["tag"]:
        raise BadQuery(f"タグは {LIMITS['tag']} 個まで指定できます")
    a = one(p, "after", "0") or "0"
    if not a.isdigit() or len(a) > 12:
        raise BadQuery("bad cursor")
    if one(p, "role", "user") not in ("user", "assistant", "all"):
        raise BadQuery("bad role")
    return terms

def build_filters(p, conv_col):
    where, args = [], []
    if cs := multi(p, "country"):
        where.append(f"c.country IN ({','.join('?' * len(cs))})"); args += cs
    if ls := multi(p, "language"):
        where.append(f"c.language IN ({','.join('?' * len(ls))})"); args += ls
    for w in multi(p, "warn"):
        if w == "__none__":
            where.append("c.warnings = ''")
        else:
            where.append("(',' || c.warnings || ',') LIKE ?"); args.append(f"%,{w},%")
    for tag in p.get("tag", []):  # "q|path"
        qn, _, path = tag.partition("|")
        if qn.isdigit() and path and len(qn) < 4:
            mo = " AND g.main=1" if one(p, "main") == "1" else ""
            where.append(f"EXISTS(SELECT 1 FROM tags g WHERE g.q=? AND g.path=? AND g.conv={conv_col}{mo})")
            args += [int(qn), path]
    return where, args

def fq(s):
    """FTS5 string literal (user input can never become query syntax)"""
    return '"' + s.replace('"', '""') + '"'

def index_filters(p, bigram):
    """Filter clauses on the `meta` column of fts / fts2 (see build_index.py, shortidx.py)."""
    if not (HAS_META_BI if bigram else HAS_META):
        return []
    L = (lambda v: m_lang(v)) if bigram else (lambda v: f"‹l:{v}›")
    C = (lambda v: m_country(v)) if bigram else (lambda v: f"‹c:{v}›")
    R = (lambda v: m_role(v)) if bigram else (lambda v: f"‹r:{v}›")
    W = (lambda v: m_warn("" if v == "__none__" else v)) if bigram else \
        (lambda v: "‹w:none›" if v == "__none__" else f"‹w:{v}›")
    col = "" if bigram else "meta : "   # fts2 is detail=none (no column filters); its qqz* tokens never occur in text
    out = []
    if ls := multi(p, "language"):
        out.append(col + "(" + " OR ".join(fq(L(v)) for v in ls) + ")")
    if cs := multi(p, "country"):
        out.append(col + "(" + " OR ".join(fq(C(v)) for v in cs) + ")")
    role = one(p, "role", "user")
    if role in ("user", "assistant"):
        out.append(col + fq(R(1 if role == "user" else 0)))
    for w in multi(p, "warn"):
        if w != "__none__":           # matches most rows: the index can't narrow it, the SQL filter handles it
            out.append(col + fq(W(w)))
    return out

def search_sql(p, terms, count=False):
    """count=True returns a SELECT 1 ... query (caller wraps it in count(*), optionally capped)"""
    role = one(p, "role", "user")
    after = int(one(p, "after", "0") or 0)
    if not terms:  # browse conversations
        where, args = build_filters(p, "c.rowid")
        w = ("WHERE " + " AND ".join(where)) if where else ""
        if count:
            return f"SELECT 1 FROM convs c {w}", args
        shuffle = one(p, "sort") == "random"
        if not shuffle:
            where.append("c.rowid > ?"); args.append(after)
            w = "WHERE " + " AND ".join(where)
        return (f"SELECT c.rowid, c.id, c.country, c.language, c.n_turns, c.warnings, c.preview, NULL "
                f"FROM convs c {w} ORDER BY {'random()' if shuffle else 'c.rowid'} LIMIT {PAGE}"), args

    long_terms = [t for t in terms if len(t) >= 3]
    two_terms = [t for t in terms if len(t) == 2] if HAS_FTS2 else []
    short_terms = [t for t in terms if len(t) < 3 and t not in two_terms]
    where, args = build_filters(p, "t.conv")
    if role == "user":
        where.append("t.role = 1")
    elif role == "assistant":
        where.append("t.role = 0")
    tcol = "text : " if HAS_META else ""
    if long_terms:
        match = " AND ".join([tcol + "(" + " AND ".join(fq(t) for t in long_terms) + ")"] + index_filters(p, False))
        src = "fts JOIN turns t ON t.rowid = fts.rowid"
        where.insert(0, "fts MATCH ?"); args.insert(0, match)
        rid = "fts.rowid"
        if two_terms:
            where.append("t.rowid IN (SELECT rowid FROM fts2 WHERE fts2 MATCH ?)")
            args.append("(" + " AND ".join(map(query_token, two_terms)) + ")")
    elif two_terms:
        tc2 = ""
        match = " AND ".join([tc2 + "(" + " AND ".join(map(query_token, two_terms)) + ")"] + index_filters(p, True))
        src = "fts2 JOIN turns t ON t.rowid = fts2.rowid"
        where.insert(0, "fts2 MATCH ?"); args.insert(0, match)
        rid = "fts2.rowid"
    else:
        src, rid = "turns t", "t.rowid"
    for t in short_terms:
        where.append("t.text LIKE ?"); args.append(f"%{t}%")
    if count:
        return f"SELECT 1 FROM {src} JOIN convs c ON c.rowid = t.conv WHERE {' AND '.join(where)}", args
    where.append(f"{rid} > ?"); args.append(after)
    return (f"SELECT t.rowid, c.id, c.country, c.language, c.n_turns, c.warnings, t.text, t.idx, t.role "
            f"FROM {src} JOIN convs c ON c.rowid = t.conv WHERE {' AND '.join(where)} ORDER BY {rid} LIMIT {PAGE}"), args

META = None
_meta_lock = threading.Lock()
def meta():
    global META
    with _meta_lock:
        if META is None:
            m = {"convs": run("SELECT count(*) FROM convs")[0][0],
                 "turns": run("SELECT max(rowid) FROM turns")[0][0],
                 "countries": run("SELECT country, count(*) FROM convs GROUP BY 1 ORDER BY 2 DESC"),
                 "languages": run("SELECT language, count(*) FROM convs GROUP BY 1 ORDER BY 2 DESC"),
                 "questions": run("SELECT q, question, list FROM questions ORDER BY q"),
                 "tags": run("SELECT q, path, depth, n FROM tag_counts ORDER BY q, n DESC")}
            wc = {}
            for (w,) in run("SELECT warnings FROM convs WHERE warnings != ''"):
                for x in w.split(","):
                    wc[x] = wc.get(x, 0) + 1
            m["warnings"] = sorted(wc.items(), key=lambda kv: -kv[1])
            built = dict(run("SELECT k, v FROM meta"))
            m["built"] = {"built": built.get("built", "")}   # never expose local source paths
            m["public"] = PUBLIC
            m["countCap"] = COUNT_CAP
            META = json.dumps(m, ensure_ascii=False).encode()
    return META

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
def conversation(cid):
    if not ID_RE.match(cid):
        return None
    r = run("SELECT rowid, id, country, language, n_turns, user_chars, warnings FROM convs WHERE id=?", (cid,))
    if not r:
        return None
    rowid, cid, country, lang, nt, uc, warns = r[0]
    turns = run("SELECT idx, role, text FROM turns WHERE conv=? ORDER BY idx", (rowid,))
    tags = run("SELECT q.question, q.list, g.path, g.main FROM tags g JOIN questions q USING(q) "
               "WHERE g.conv=? ORDER BY g.q, g.depth, g.path", (rowid,))
    return {"id": cid, "country": country, "language": lang, "n_turns": nt, "user_chars": uc,
            "warnings": [w for w in warns.split(",") if w], "turns": turns,
            "tags": [{"question": a, "list": b, "path": c, "main": d} for a, b, c, d in tags]}

# ---------------- rate limiting ----------------
class Limiter:
    """Token buckets keyed by session / IP, plus a rolling 24h counter. In-memory, thread-safe."""
    def __init__(self, rate, burst, daily):
        self.rate, self.burst, self.daily = rate, burst, daily
        self.b = {}      # key -> [tokens, last, day_start, day_count]
        self.lock = threading.Lock()
        self.last_gc = time.monotonic()

    def take(self, key, cost=1.0):
        """-> (ok, retry_after_seconds)"""
        now = time.monotonic()
        with self.lock:
            if now - self.last_gc > 300:
                self.b = {k: v for k, v in self.b.items() if now - v[1] < 3600 or now - v[2] < 86400 and v[3]}
                self.last_gc = now
            s = self.b.get(key)
            if s is None:
                s = self.b[key] = [self.burst, now, now, 0]
            s[0] = min(self.burst, s[0] + (now - s[1]) * self.rate)
            s[1] = now
            if now - s[2] >= 86400:
                s[2], s[3] = now, 0
            if s[3] + cost > self.daily:
                return False, int(86400 - (now - s[2])) + 1
            if s[0] < cost:
                return False, max(1, int((cost - s[0]) / self.rate) + 1)
            s[0] -= cost
            s[3] += cost
            return True, 0

    def charge(self, key, cost):
        """take extra tokens after the fact (may go negative → caller is throttled for longer)"""
        with self.lock:
            s = self.b.get(key)
            if s is not None:
                s[0] = max(-self.burst, s[0] - cost)
                s[3] += cost

class InFlight:
    """max concurrent API requests per client IP"""
    def __init__(self, limit):
        self.limit, self.n, self.lock = limit, {}, threading.Lock()

    def enter(self, key):
        with self.lock:
            if self.n.get(key, 0) >= self.limit:
                return False
            self.n[key] = self.n.get(key, 0) + 1
            return True

    def leave(self, key):
        with self.lock:
            v = self.n.get(key, 1) - 1
            if v <= 0:
                self.n.pop(key, None)
            else:
                self.n[key] = v

# generous: a person clicking around never notices; a script hammering the API does.
SESSION_LIMIT = Limiter(rate=float(env("TV_SESSION_RPS", "5")), burst=float(env("TV_SESSION_BURST", "80")),
                        daily=float(env("TV_SESSION_DAILY", "30000")))
IP_LIMIT = Limiter(rate=float(env("TV_IP_RPS", "12")), burst=float(env("TV_IP_BURST", "200")),
                   daily=float(env("TV_IP_DAILY", "100000")))
AUTH_LIMIT = Limiter(rate=1 / 6, burst=10, daily=300)   # Turnstile verifications per IP
COST = {"search": 1, "count": 2, "random": 3, "conv": 1, "meta": 1}
SLOW_COST = 10.0                                         # extra tokens per second of query time
INFLIGHT = InFlight(int(env("TV_IP_INFLIGHT", "4" if PUBLIC else "32")))
COUNTING = InFlight(1 if PUBLIC else 8)                    # concurrent counts per session

_verify_slots = threading.BoundedSemaphore(8)

# ---------------- sessions ----------------
def b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

def unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

def make_session():
    sid = b64(secrets.token_bytes(12))
    exp = int(time.time()) + SESSION_TTL
    body = f"{sid}.{exp}"
    mac = b64(hmac.new(SESSION_KEY, body.encode(), hashlib.sha256).digest())
    return f"{body}.{mac}"

def check_session(tok):
    try:
        sid, exp, mac = tok.split(".")
        good = b64(hmac.new(SESSION_KEY, f"{sid}.{exp}".encode(), hashlib.sha256).digest())
        if hmac.compare_digest(mac, good) and int(exp) > time.time():
            return sid
    except (ValueError, AttributeError):
        pass
    return None

def turnstile_verify(token, ip):
    if not TS_SECRET or not token or len(token) > 2048:
        return False, "missing"
    if not _verify_slots.acquire(timeout=3):
        return False, "busy"
    try:
        data = urlencode({"secret": TS_SECRET, "response": token, "remoteip": ip,
                          "idempotency_key": secrets.token_hex(16)}).encode()
        req = Request("https://challenges.cloudflare.com/turnstile/v0/siteverify", data=data,
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urlopen(req, timeout=8) as r:
            j = json.loads(r.read(65536))
    except Exception as e:  # network error → fail closed
        return False, f"verify error {type(e).__name__}"
    finally:
        _verify_slots.release()
    if not j.get("success"):
        return False, ",".join(j.get("error-codes", [])) or "rejected"
    if env("TV_ALLOW_TEST_KEYS") == "1" and (j.get("metadata") or {}).get("result_with_testing_key"):
        return True, ""  # local testing with Cloudflare's dummy keys only
    if EXPECT_HOST and j.get("hostname") != EXPECT_HOST:
        return False, "hostname mismatch"
    if j.get("action") != "enter":
        return False, "action mismatch"
    return True, ""

# ---------------- HTTP ----------------
CSP = ("default-src 'none'; script-src 'self' https://challenges.cloudflare.com; "
       "frame-src https://challenges.cloudflare.com; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
SEC_HEADERS = [
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=(), interest-cohort=()"),
    ("X-Robots-Tag", "noindex, nofollow, noarchive, nosnippet, noimageindex"),
]
STATIC_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                ".svg": "image/svg+xml", ".png": "image/png", ".txt": "text/plain; charset=utf-8"}
ROBOTS = b"User-agent: *\nDisallow: /\n"
_static_cache = {}

def static_file(name):
    if name not in _static_cache or not PUBLIC:
        path = os.path.realpath(os.path.join(STATIC, name))
        if not path.startswith(os.path.realpath(STATIC) + os.sep) or not os.path.isfile(path):
            return None
        with open(path, "rb") as f:
            _static_cache[name] = f.read()
    return _static_cache[name]

def log(*a):
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), *a, file=sys.stderr, flush=True)

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "transcripts"
    sys_version = ""
    timeout = 20  # socket idle timeout per connection

    def log_message(self, fmt, *a):
        pass

    # --- plumbing ---
    def client_ip(self):
        if PUBLIC:  # nginx sets this from Cloudflare's CF-Connecting-IP; we only listen on localhost
            return (self.headers.get("X-Client-IP") or self.client_address[0])[:64]
        return self.client_address[0]

    def send(self, code, body, ctype="application/json; charset=utf-8", cache=None, extra=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache or "no-store")
        for k, v in SEC_HEADERS:
            self.send_header(k, v)
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", CSP)
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, obj, code=200, extra=()):
        self.send(code, json.dumps(obj, ensure_ascii=False).encode(), extra=extra)

    def session(self):
        if not PUBLIC:
            return "local"
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "tv_s":
                return check_session(v)
        return None

    def limited(self, sid, kind):
        cost = COST.get(kind, 1)
        ip = self.client_ip()
        ok, wait = IP_LIMIT.take("ip:" + ip, cost)
        if ok and PUBLIC:
            ok, wait = SESSION_LIMIT.take("s:" + sid, cost)
        if not ok:
            log("429", kind, ip)
            self.json({"error": "リクエストが多すぎます。少し待ってから再度お試しください", "retry": wait}, 429,
                      extra=[("Retry-After", str(wait))])
            return True
        return False

    # --- routes ---
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if len(self.path) > 4096:
            return self.send(414, b'{"error":"uri too long"}')
        u = urlparse(self.path)
        path = u.path
        try:
            if path == "/healthz":
                return self.send(200, b"ok", "text/plain")
            if path == "/robots.txt":
                return self.send(200, ROBOTS, "text/plain; charset=utf-8", cache="public, max-age=86400")
            if path.startswith("/static/"):
                name = path[len("/static/"):]
                body = static_file(name) if re.fullmatch(r"[a-z0-9_.-]{1,64}", name) else None
                if body is None:
                    return self.json({"error": "not found"}, 404)
                ext = os.path.splitext(name)[1]
                return self.send(200, body, STATIC_TYPES.get(ext, "application/octet-stream"),
                                 cache="public, max-age=300" if PUBLIC else "no-store")
            sid = self.session()
            if path in ("/", "/index.html"):
                if sid is None:
                    page = static_file("gate.html").replace(b"{{SITEKEY}}", SITEKEY.encode())
                    return self.send(200, page, "text/html; charset=utf-8")
                return self.send(200, static_file("index.html"), "text/html; charset=utf-8")
            if not path.startswith("/api/"):
                return self.json({"error": "not found"}, 404)
            if sid is None:
                return self.json({"error": "auth required"}, 401)
            ip = self.client_ip()
            if not INFLIGHT.enter(ip):
                log("429 inflight", ip)
                return self.json({"error": "同時リクエストが多すぎます"}, 429, extra=[("Retry-After", "2")])
            t_start = time.monotonic()
            try:
                return self.api(path, u.query, sid)
            finally:
                INFLIGHT.leave(ip)
                slow = time.monotonic() - t_start - 0.25   # expensive queries cost more of the budget
                if slow > 0:
                    IP_LIMIT.charge("ip:" + ip, slow * SLOW_COST)
                    if PUBLIC:
                        SESSION_LIMIT.charge("s:" + sid, slow * SLOW_COST)
        except BadQuery as e:
            self.json({"error": str(e)}, 400)
        except Busy:
            self.json({"error": "混雑しています。少し待ってから再度お試しください"}, 503, extra=[("Retry-After", "3")])
        except sqlite3.OperationalError as e:
            if "interrupt" in str(e):
                self.json({"error": "検索が時間内に終わりませんでした。語を長くするか、絞り込んでください"}, 400)
            else:
                log("sqlite error", repr(e))
                self.json({"error": "internal error"}, 500)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def api(self, path, query, sid):
        p = parse_qs(query, max_num_fields=64)
        if path == "/api/meta":
            if self.limited(sid, "meta"):
                return
            return self.send(200, meta(), cache="private, max-age=3600")
        if path == "/api/search":
            terms = validate(p)
            if self.limited(sid, "random" if one(p, "sort") == "random" and not terms else "search"):
                return
            t0 = time.monotonic()
            sql, args = search_sql(p, terms)
            rows = run(sql, args, heavy=(one(p, "sort") == "random" and not terms))
            items = [{"k": r[0], "id": r[1], "country": r[2], "language": r[3], "n_turns": r[4],
                      "warnings": [w for w in (r[5] or "").split(",") if w],
                      "text": snippet(r[6] or "", terms), "idx": r[7], "role": r[8] if len(r) > 8 else None}
                     for r in rows]
            return self.json({"items": items, "terms": terms, "more": len(rows) == PAGE,
                              "ms": round((time.monotonic() - t0) * 1000)})
        if path == "/api/count":
            terms = validate(p)
            if self.limited(sid, "count"):
                return
            sql, args = search_sql(p, terms, count=True)
            if not COUNTING.enter(sid):
                return self.json({"error": "件数の集計中です"}, 429, extra=[("Retry-After", "1")])
            try:
                if COUNT_CAP:
                    n = run(f"SELECT count(*) FROM ({sql} LIMIT {COUNT_CAP + 1})", args, heavy=True, budget=COUNT_BUDGET)[0][0]
                    return self.json({"n": min(n, COUNT_CAP), "capped": n > COUNT_CAP})
                return self.json({"n": run(f"SELECT count(*) FROM ({sql})", args, heavy=True, budget=COUNT_BUDGET)[0][0],
                                  "capped": False})
            except sqlite3.OperationalError as e:
                if "interrupt" not in str(e):
                    raise
                return self.json({"n": None, "capped": True})  # too many to count in budget: say "many"
            finally:
                COUNTING.leave(sid)
        if path.startswith("/api/conv/"):
            if self.limited(sid, "conv"):
                return
            c = conversation(path[len("/api/conv/"):])
            return self.json(c) if c else self.json({"error": "not found"}, 404)
        self.json({"error": "not found"}, 404)

    def do_POST(self):
        if urlparse(self.path).path != "/auth" or not PUBLIC:
            return self.json({"error": "not found"}, 404)
        ip = self.client_ip()
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 < n <= 4096:
            return self.json({"error": "bad request"}, 400)
        raw = self.rfile.read(n)
        # same-origin only (blocks cross-site form posts; Sec-Fetch-Site is set by all modern browsers)
        if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"):
            return self.json({"error": "forbidden"}, 403)
        ok, wait = AUTH_LIMIT.take("a:" + ip)
        if not ok:
            log("429 auth", ip)
            return self.json({"error": "認証の試行が多すぎます。少し待ってください", "retry": wait}, 429,
                             extra=[("Retry-After", str(wait))])
        try:
            token = json.loads(raw).get("token", "")
        except (ValueError, AttributeError):
            return self.json({"error": "bad request"}, 400)
        good, why = turnstile_verify(token, ip)
        if not good:
            log("auth fail", ip, why)
            return self.json({"error": "認証に失敗しました。ページを再読み込みしてください"}, 403)
        cookie = f"tv_s={make_session()}; Max-Age={SESSION_TTL}; Path=/; HttpOnly; Secure; SameSite=Lax"
        self.json({"ok": True}, extra=[("Set-Cookie", cookie)])

class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.slots = threading.BoundedSemaphore(MAX_HANDLERS)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):  # too many open connections: shed load immediately
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)

HAS_FTS2 = HAS_META = HAS_META_BI = False

def main():
    global HAS_FTS2, HAS_META, HAS_META_BI
    if not os.path.exists(DB):
        sys.exit(f"index not found: {DB}\nrun: python3 build_index.py /path/to/transcripts.jsonl")
    if PUBLIC and not (SITEKEY and TS_SECRET and env("TV_SESSION_KEY")):
        sys.exit("public mode needs TURNSTILE_SITEKEY, TURNSTILE_SECRET and TV_SESSION_KEY")
    ddl = dict(run("SELECT name, sql FROM sqlite_master WHERE name IN ('fts', 'fts2')"))
    HAS_FTS2 = "fts2" in ddl
    HAS_META = "meta" in (ddl.get("fts") or "")
    HAS_META_BI = "meta" in (ddl.get("fts2") or "")
    meta()  # warm up
    srv = Server((HOST_BIND, PORT), H)
    url = f"http://{HOST_BIND}:{PORT}/"
    log(f"transcripts {'PUBLIC' if PUBLIC else 'local'} mode on {url}")
    if not PUBLIC and "--no-open" not in sys.argv:
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
