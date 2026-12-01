"""Authenticated, read-only dashboard on a per-launch loopback origin."""
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit

from .analytics import FILTERS, Query
from .contracts import Refusal, check_field, encode

WEB = Path(__file__).with_name("web")
SESSION_SECONDS = 15 * 60
ASSETS = {
    "style.css": ("style.css", "text/css; charset=utf-8"),
    "app.js": ("app.js", "text/javascript; charset=utf-8"),
}


class ObservatoryServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 24

    def __init__(self, archive, projects):
        self.archive = archive
        self.projects = tuple(sorted(set(projects)))
        if not self.projects or not set(self.projects) <= set(archive.projects()):
            raise Refusal("explicit_known_project_scope_required")
        for project in self.projects:
            check_field("uuid", project)
        self.secret = secrets.token_urlsafe(32)
        nonce = secrets.token_hex(16)
        self.base = f"/observatory/{nonce}/"
        self.cookie = "observatory_" + nonce
        self.sessions = {}
        self.session_lock = threading.Lock()
        self.clients = threading.BoundedSemaphore(12)
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"

    def process_request(self, request, address):
        if not self.clients.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.clients.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.clients.release()

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(3)
        return request, address

    def new_session(self):
        token = secrets.token_urlsafe(32)
        with self.session_lock:
            if len(self.sessions) >= 16:
                del self.sessions[next(iter(self.sessions))]
            self.sessions[token] = time.monotonic() + SESSION_SECONDS
        return token

    def authorized(self, token):
        with self.session_lock:
            until = self.sessions.get(token)
            if until is None:
                return False
            if time.monotonic() < until:
                return True
            del self.sessions[token]
            return False

    def handle_error(self, request, client_address):
        # Request, archive and exception contents stay off the terminal.
        pass


class Handler(BaseHTTPRequestHandler):
    server_version = "Observatory"
    sys_version = ""

    def log_message(self, *args):
        pass

    def reply(self, status, body=b"", content_type="text/plain; charset=utf-8", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src 'self'; base-uri 'none'; "
                         "form-action 'self'; frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        self.reply(code, b"Request refused.")

    def destination(self, *, post=False):
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        site = self.headers.get("Sec-Fetch-Site")
        valid = (hosts == [self.server.host] and site in (None, "same-origin", "none")
                 and (origins == [self.server.origin] or not origins and not post))
        if not valid:
            self.reply(403, b"Origin or host refused.")
            return None
        try:
            path = urlsplit(self.path)
        except ValueError:
            self.reply(400)
            return None
        if (len(self.path) > 2048 or path.netloc or path.scheme or path.fragment
                or not path.path.startswith(self.server.base)):
            self.reply(404)
            return None
        return path.path.removeprefix(self.server.base), path.query

    def authenticated(self):
        cookie = self.headers.get("Cookie", "")
        if len(cookie) > 4096:
            return False
        try:
            jar = SimpleCookie()
            jar.load(cookie)
            token = jar.get(self.server.cookie)
        except CookieError:
            return False
        return bool(token and self.server.authorized(token.value))

    def do_GET(self):
        destination = self.destination()
        if destination is None:
            return
        name, query = destination
        if name == "":
            page = "index.html" if self.authenticated() else "login.html"
            self.reply(200, (WEB / page).read_bytes(), "text/html; charset=utf-8")
        elif name in ASSETS:
            file, content_type = ASSETS[name]
            self.reply(200, (WEB / file).read_bytes(), content_type)
        elif name == "api":
            self.api(query)
        else:
            self.reply(404)

    def do_POST(self):
        destination = self.destination(post=True)
        if destination is None:
            return
        if destination != ("login", ""):
            self.reply(404)
            return
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or self.headers.get("Transfer-Encoding"):
                raise ValueError
            count = int(lengths[0])
            if not 0 < count <= 512 or self.headers.get_content_type() != "application/x-www-form-urlencoded":
                raise ValueError
            fields = parse_qs(self.rfile.read(count).decode("ascii"), strict_parsing=True, max_num_fields=1)
            provided = fields["secret"][0]
            if not provided.isascii():
                raise ValueError
        except (KeyError, ValueError, UnicodeError, TimeoutError):
            self.reply(400, b"Invalid sign-in request.")
            return
        if not secrets.compare_digest(provided, self.server.secret):
            self.reply(401, b"Invalid launch secret.")
            return
        token = self.server.new_session()
        self.reply(303, headers=(
            ("Location", self.server.base),
            ("Set-Cookie", f"{self.server.cookie}={token}; Path={self.server.base}; "
                           f"Max-Age={SESSION_SECONDS}; HttpOnly; SameSite=Strict"),
        ))

    def api(self, raw):
        if not self.authenticated():
            self.reply(401, encode({"error": "session_required"}), "application/json")
            return
        try:
            parsed = parse_qs(raw, strict_parsing=True, max_num_fields=16)
            if any(len(values) != 1 for values in parsed.values()):
                raise Refusal("ambiguous_filter")
            arguments = {key: values[0] for key, values in parsed.items()}
            if set(arguments) - {*FILTERS, "view", "search", "offset", "limit", "target"}:
                raise Refusal("unknown_parameter")
            filters = {key: value for key, value in arguments.items() if key in FILTERS}
            query = Query(self.server.archive, self.server.projects, filters)
            result = query.view(arguments.get("view", "overview"), search=arguments.get("search", ""),
                                offset=int(arguments.get("offset", "0")), limit=int(arguments.get("limit", "20")),
                                task=arguments.get("target"))
        except Refusal as exc:
            self.reply(400, encode({"error": str(exc)}), "application/json")
            return
        except ValueError:
            self.reply(400, encode({"error": "invalid_query"}), "application/json")
            return
        self.reply(200, encode(result), "application/json")


def serve(archive, projects):
    with ObservatoryServer(archive, projects) as server:
        print(f"Open {server.origin}{server.base}\nLaunch secret {server.secret}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
