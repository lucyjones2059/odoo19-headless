#!/usr/bin/env python3
"""
Odoo 19 Frontend Proxy - No Database Dependency.

Port 9090 serves:
  - Static assets (/web/static/*) locally from its own web/static/
  - Allow-listed data/API routes proxied to backend Odoo on port 8069
    (PROXY_ALLOW_PREFIXES/EXACT below; everything else denied 404)

No database required on 9090. All business logic, sessions, and data
live on 8069.

Usage:
    python3 frontend_proxy.py -c console.conf
    (no -d / --database required)
"""

import argparse
import configparser
import os
import sys
import http.client
import urllib.parse
import logging
import mimetypes
import json
import hmac
import hashlib
import secrets
import time
import ast
import glob as _glob
import posixpath
import fnmatch
import io as _io

# ---------------------------------------------------------------------------
# Vendored JS transpiler (todo #14: no Odoo framework in the frontend)
# ---------------------------------------------------------------------------
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "_vendor"))

_logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
# Default backend; overridden in main() from `backend_url` config
# (precedence: env ODOO_BACKEND_URL > config file > this default).
BACKEND_URL = os.environ.get("ODOO_BACKEND_URL", "http://127.0.0.1:8069")
# Fail-closed (todo #1): no hardcoded default. main() refuses to start
# when this is unset — source the workspace .env into the launching shell.
FRONTEND_API_SECRET = os.environ.get("FRONTEND_API_SECRET", "")
# Boot-data protocol expected from backend /api/boot-data (todo #11).
# Bump together with backend PROTOCOL_VERSION on breaking shape changes.
EXPECTED_PROTOCOL_VERSION = 1
STATIC_DIR = os.path.join(_HERE, "odoo", "addons", "web", "static")
SESSION_DIR = os.path.join(_HERE, "sessions")
BOOT_CACHE_FILE = os.path.join(_HERE, ".cache", "boot-data.json")
_BOOT_DATA = None

# Paths served locally as static files
LOCAL_STATIC_PREFIX = "/web/static"

# Paths proxied to backend 8069 (todo #4). Everything not handled locally
# and not listed here is denied (404) instead of falling through to the
# backend. Keep in sync with backend enforcement (#3).
PROXY_ALLOW_PREFIXES = (
    "/jsonrpc/", "/web/dataset/", "/web/action/", "/web/rpc",
    "/web/binary/", "/web/image/", "/web/export/", "/web/content/",
    "/web/webclient/",          # load_menus, translations, version_info
    "/web/pivot/",              # pivot export_xlsx
    "/report/",                 # report download/print flow
    "/base_setup/",             # settings demo_active/data services
)
PROXY_ALLOW_EXACT = {
    "/jsonrpc",
    "/web/content",
    "/web/image",
    "/web/manifest.webmanifest",
    "/web/domain/validate",
    "/web/session/get_session_info",
    "/web/session/check",
    "/web/session/modules",
}


FONT_MIME = {
    ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf",
    ".eot": "application/vnd.ms-fontobject", ".otf": "font/otf",
    ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".gif": "image/gif", ".ico": "image/x-icon",
}


def _serve_file(full_path, start_response):
    mime_type = FONT_MIME.get(os.path.splitext(full_path)[1].lower()) \
        or mimetypes.guess_type(full_path)[0] \
        or "application/octet-stream"
    try:
        with open(full_path, "rb") as f:
            content = f.read()
    except Exception:
        start_response("404 Not Found", [("Content-Type", "text/plain")])
        return [b"Not Found"]
    start_response("200 OK", [
        ("Content-Type", mime_type),
        ("Content-Length", str(len(content))),
        ("Cache-Control", "max-age=31536000, immutable"),
    ])
    return [content]


def _find_font(basename):
    # Known locations first (fontawesome / odoo_ui_icons in web addon)
    candidates = [
        os.path.join(FRONTEND_ADDONS_DIR, "web", "static", "src", "libs",
                     "fontawesome", "fonts", basename),
        os.path.join(FRONTEND_ADDONS_DIR, "web", "static", "lib",
                     "odoo_ui_icons", "fonts", basename),
        os.path.join(STATIC_DIR, "src", "libs", "fontawesome", "fonts",
                     basename),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    for base in (SYNC_DIR, FRONTEND_ADDONS_DIR):
        hits = _glob.glob(os.path.join(base, "*", "static", "**", "fonts",
                                       basename), recursive=True)
        if hits:
            return hits[0]
    return None


def _serve_font(environ, start_response):
    basename = environ.get("PATH_INFO", "").rsplit("/", 1)[-1]
    full = _find_font(basename) if basename else None
    if not full:
        start_response("404 Not Found", [("Content-Type", "text/plain")])
        return [b"Font not found"]
    return _serve_file(full, start_response)


def _serve_module_static(environ, start_response):
    """Serve /<module>/static/<path> locally if the file exists here."""
    path = environ.get("PATH_INFO", "")
    parts = path.strip("/").split("/", 1)
    if len(parts) != 2 or parts[1] == "static" or not parts[1].startswith("static/"):
        return None
    module, rel = parts[0], parts[1][len("static/"):]
    addon_dir = _addon_dir(module)
    full = None
    if addon_dir:
        cand = os.path.normpath(os.path.join(addon_dir, "static", rel))
        root = os.path.normpath(os.path.join(addon_dir, "static"))
        if cand.startswith(root + os.sep) and os.path.isfile(cand):
            full = cand
    if full is None and rel.startswith("description/icon."):
        # Module icon missing locally (pruned/uninstalled module, e.g.
        # mail): serve the generic placeholder instead of a broken 404.
        for placeholder in ("default_icon_app.png", "odoo-icon-192x192.png"):
            cand = os.path.join(STATIC_DIR, "img", placeholder)
            if os.path.isfile(cand):
                return _serve_file(cand, start_response)
        return None
    if full is None:
        return None
    return _serve_file(full, start_response)


def _serve_static(environ, start_response):
    """Serve static file from local STATIC_DIR."""
    path = environ.get("PATH_INFO", "")
    relative = path[len(LOCAL_STATIC_PREFIX):]
    if relative.startswith("/"):
        relative = relative[1:]
    file_path = os.path.join(STATIC_DIR, relative)

    # Security: prevent path traversal
    file_path = os.path.normpath(file_path)
    static_norm = os.path.normpath(STATIC_DIR)
    if not file_path.startswith(static_norm):
        status = "403 Forbidden"
        start_response(status, [("Content-Type", "text/plain")])
        return [b"Forbidden"]

    if not os.path.isfile(file_path):
        status = "404 Not Found"
        start_response(status, [("Content-Type", "text/plain")])
        return [b"Not Found"]

    mime_type, _ = mimetypes.guess_type(file_path)
    if mime_type is None:
        mime_type = "application/octet-stream"

    try:
        with open(file_path, "rb") as f:
            content = f.read()
    except Exception:
        status = "500 Internal Server Error"
        start_response(status, [("Content-Type", "text/plain")])
        return [b"Internal Server Error"]

    status = "200 OK"
    # Service worker script must never be immutable-cached: the browser
    # must revalidate it (stale SW serving cached HTML with a null
    # session_info breaks the webclient mount).
    cache_control = ("no-cache" if file_path.endswith("service_worker.js")
                     else "max-age=31536000, immutable")
    headers = [
        ("Content-Type", mime_type),
        ("Content-Length", str(len(content))),
        ("Cache-Control", cache_control),
    ]
    if file_path.endswith("service_worker.js"):
        # Stock Odoo sends this so a script under /web/ may control /odoo
        headers.append(("Service-Worker-Allowed", "/odoo"))
    start_response(status, headers)
    return [content]


def _parse_cookies(header):
    out = {}
    for part in (header or "").split(";"):
        part = part.strip()
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _csrf_secret():
    # Only for the frontend's own login form. Backend CSRF tokens are
    # minted by the backend and stored per-session (todo #2) — the
    # frontend no longer needs (or receives) database.secret.
    return FRONTEND_API_SECRET


def _csrf_token_expired(token):
    if not token:
        return True
    try:
        return int(token.rpartition("o")[2]) < time.time()
    except Exception:
        return True


def _csrf_token(browser_sid):
    return hmac.new(_csrf_secret().encode(), browser_sid.encode(),
                    hashlib.sha256).hexdigest()


def _load_session(browser_sid):
    if not browser_sid:
        return None
    path = os.path.join(SESSION_DIR, browser_sid)
    # prevent traversal via crafted cookie values
    if os.path.normpath(path) != path or "/" in browser_sid or "\\" in browser_sid:
        return None
    if not os.path.exists(path):
        return None
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _save_session(browser_sid, data):
    os.makedirs(SESSION_DIR, exist_ok=True)
    path = os.path.join(SESSION_DIR, browser_sid)
    with open(path, "w") as f:
        json.dump(data, f)


def _delete_session(browser_sid):
    if not browser_sid or "/" in browser_sid or "\\" in browser_sid:
        return
    try:
        os.unlink(os.path.join(SESSION_DIR, browser_sid))
    except FileNotFoundError:
        pass


def _validate_backend_session(backend_sid):
    parts = urllib.parse.urlparse(BACKEND_URL)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
    conn.request("GET", "/api/session/validate", headers={
        "X-Frontend-Secret": FRONTEND_API_SECRET,
        "X-Session-Id": backend_sid})
    resp = conn.getresponse()
    body = resp.read()
    conn.close()
    if resp.status != 200:
        return {}
    try:
        data = json.loads(body)
    except Exception:
        return {}
    return data if isinstance(data, dict) and data.get("valid") else {}


def _backend_sid(browser_sid):
    """Return valid backend session_id for a browser sid, or None."""
    sess = _load_session(browser_sid)
    if not sess or not sess.get("backend_sid"):
        return None
    now = time.time()
    if now - sess.get("validated_at", 0) >= 60 \
            or _csrf_token_expired(sess.get("csrf_token")):
        try:
            validated = _validate_backend_session(sess["backend_sid"])
            if not validated:
                _delete_session(browser_sid)
                return None
            if validated.get("csrf_token"):
                sess["csrf_token"] = validated["csrf_token"]
        except Exception:
            _logger.warning("Session validation call failed", exc_info=True)
            return None
        sess["validated_at"] = now
        try:
            _save_session(browser_sid, sess)
        except Exception:
            pass
    return sess["backend_sid"]


def _api_call(method, path, payload=None, extra_headers=None):
    parts = urllib.parse.urlparse(BACKEND_URL)
    headers = {"X-Frontend-Secret": FRONTEND_API_SECRET}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(body))
    if extra_headers:
        headers.update(extra_headers)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()
    data = resp.read()
    status = resp.status
    conn.close()
    return status, data


LOGIN_PAGE = """<!DOCTYPE html>
<html style="height:100%"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Odoo</title>
<link rel="icon" href="/web/static/img/favicon.ico"/>
<style>
body{height:100%;display:flex;align-items:center;justify-content:center;background:#f8f9fa;font-family:sans-serif;margin:0}
.card{background:#fff;padding:40px;border-radius:8px;box-shadow:0 4px 12px rgba(0,0,0,.1);width:380px}
.card h2{margin-top:0;color:#333}.g{margin-bottom:20px}.g label{display:block;margin-bottom:6px;color:#555;font-size:14px}
.g input{width:100%;padding:10px;border:1px solid #ddd;border-radius:4px;font-size:14px;box-sizing:border-box}
.btn{width:100%;padding:12px;background:#875A7B;color:#fff;border:none;border-radius:4px;font-size:16px;cursor:pointer}
.err{color:#dc3545;font-size:13px;margin-top:10px}__ERR_DISPLAY__
</style></head><body><div class="card"><h2>Odoo</h2>
<form method="post" action="/web/login">
<div class="g"><label>Database</label><input name="db" value="odoo19_backend" readonly style="background:#f0f0f0"/></div>
<div class="g"><label>Username</label><input name="login" required autofocus/></div>
<div class="g"><label>Password</label><input type="password" name="password" required/></div>
<input type="hidden" name="csrf_token" value="__CSRF__"/>
<button class="btn" type="submit">Log in</button>
<div class="err">__ERR_TEXT__</div></form>
<div style="margin-top:20px;text-align:center;font-size:12px"><a href="/web/logout" style="color:#875A7B">Logout</a></div>
</div></body></html>"""


def _login_html(csrf, error=False):
    html = LOGIN_PAGE.replace("__CSRF__", csrf)
    html = html.replace("__ERR_DISPLAY__", "display:block" if error else "display:none")
    html = html.replace("__ERR_TEXT__",
                        "Invalid username or password" if error else "")
    return html.encode()


def _serve_login(environ, start_response, error=False):
    cookies = _parse_cookies(environ.get("HTTP_COOKIE", ""))
    sid = cookies.get("session_id")
    headers = [("Content-Type", "text/html; charset=utf-8"),
               ("Cache-Control", "no-cache")]
    if not sid:
        sid = secrets.token_urlsafe(32)
        headers.append(("Set-Cookie",
                        f"session_id={sid}; Path=/; HttpOnly; Max-Age=604800"))
    body = _login_html(_csrf_token(sid), error=error)
    headers.append(("Content-Length", str(len(body))))
    start_response("200 OK", headers)
    return [body]


def _handle_login_post(environ, start_response):
    try:
        size = int(environ.get("CONTENT_LENGTH", 0) or 0)
    except ValueError:
        size = 0
    raw = environ["wsgi.input"].read(size) if size else b""
    form = {}
    for part in raw.decode("utf-8", "replace").split("&"):
        if "=" in part:
            k, v = part.split("=", 1)
            form[urllib.parse.unquote(k)] = urllib.parse.unquote(v)

    cookies = _parse_cookies(environ.get("HTTP_COOKIE", ""))
    sid = cookies.get("session_id")
    if not sid or not hmac.compare_digest(
            form.get("csrf_token", ""), _csrf_token(sid)):
        start_response("400 Bad Request", [("Content-Type", "text/plain")])
        return [b"Session expired (invalid CSRF token)"]

    try:
        status, body = _api_call("POST", "/api/authenticate", {
            "db": form.get("db", "odoo19_backend"),
            "login": form.get("login", ""),
            "password": form.get("password", ""),
        })
        data = json.loads(body) if body else {}
    except Exception as exc:
        _logger.exception("Login API call failed")
        start_response("502 Bad Gateway", [("Content-Type", "text/plain")])
        return [f"Login error: {exc}".encode()]

    if status != 200 or not data.get("session_id"):
        return _serve_login(environ, start_response, error=True)

    _save_session(sid, {
        "backend_sid": data["session_id"],
        "uid": data.get("uid"),
        "db": data.get("db"),
        "csrf_token": data.get("csrf_token"),
        "validated_at": time.time(),
    })
    start_response("303 See Other", [
        ("Location", "/odoo"),
        ("Set-Cookie", f"session_id={sid}; Path=/; HttpOnly; Max-Age=604800"),
        ("Content-Length", "0"),
    ])
    return [b""]


def _handle_logout(environ, start_response):
    cookies = _parse_cookies(environ.get("HTTP_COOKIE", ""))
    sid = cookies.get("session_id")
    backend_sid = _backend_sid(sid) if sid else None
    if backend_sid:
        try:
            parts = urllib.parse.urlparse(BACKEND_URL)
            conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
            conn.request("GET", "/web/session/logout",
                         headers={"Cookie": f"session_id={backend_sid}"})
            resp = conn.getresponse()
            resp.read()
            conn.close()
        except Exception:
            _logger.warning("Backend logout call failed", exc_info=True)
    if sid:
        _delete_session(sid)
    start_response("303 See Other", [
        ("Location", "/web/login"),
        ("Set-Cookie", "session_id=; Path=/; Expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly"),
        ("Content-Length", "0"),
    ])
    return [b""]


# ---------------------------------------------------------------------------
# Local asset bundler (Phase 6): generate /web/assets/* on 9090 from the
# frontend addons' manifests + static sources. Reuses Odoo's own JS
# transpiler and libsass compilation approach.
# ---------------------------------------------------------------------------
FRONTEND_ADDONS_DIR = os.path.join(_HERE, "odoo", "addons")
SYNC_DIR = os.path.join(_HERE, "static_sync")
# Modules that must never be synced to the frontend (realtime removed)
DENY_SYNC_MODULES = {"bus"}
ASSET_CACHE_DIR = os.path.join(_HERE, ".cache", "assets")
_MANIFESTS = None
_BUNDLE_CACHE = {}


def _local_addon_dir(module):
    d = os.path.join(FRONTEND_ADDONS_DIR, module)
    return d if os.path.isdir(d) else None


def _addon_dir(module):
    synced = os.path.join(SYNC_DIR, module)
    if os.path.isfile(os.path.join(synced, "__manifest__.py")):
        return synced
    return _local_addon_dir(module)


def _load_manifests():
    global _MANIFESTS
    if _MANIFESTS is not None:
        return _MANIFESTS
    _MANIFESTS = {}
    names = []
    for n in ((_BOOT_DATA or {}).get("module_names") or []):
        if n not in names:
            names.append(n)
    for n in ("web", "base"):
        if n not in names:
            names.append(n)
    loaded = {}
    for name in names:
        d = _addon_dir(name)
        if not d:
            continue
        mp = os.path.join(d, "__manifest__.py")
        if not os.path.exists(mp):
            continue
        try:
            with open(mp) as f:
                man = ast.literal_eval(f.read())
            loaded[name] = man
        except Exception:
            _logger.warning("Could not parse manifest for %s", name, exc_info=True)
    # Order manifests by dependency (deps first) so bundle asset order
    # matches Odoo's module-graph order (e.g. web variables before
    # dependent modules' SCSS that uses them).
    ordered = {}
    visiting = set()

    def visit(mod):
        if mod in ordered or mod in visiting or mod not in loaded:
            return
        visiting.add(mod)
        for dep in loaded[mod].get("depends") or []:
            visit(dep)
        visiting.discard(mod)
        ordered[mod] = loaded[mod]

    for mod in list(loaded):
        visit(mod)
    _MANIFESTS = ordered
    return _MANIFESTS


_GLOB_CACHE = {}


def _path_glob_match(url, pattern):
    """Path-aware glob match: **/ = zero or more dirs, * = within segment."""
    import re as _re
    regex = _GLOB_CACHE.get(pattern)
    if regex is None:
        parts, i = [], 0
        while i < len(pattern):
            if pattern.startswith("**/", i):
                parts.append("(?:.*/)?")
                i += 3
            elif pattern.startswith("**", i):
                parts.append(".*")
                i += 2
            elif pattern[i] == "*":
                parts.append("[^/]*")
                i += 1
            elif pattern[i] == "?":
                parts.append("[^/]")
                i += 1
            else:
                parts.append(_re.escape(pattern[i]))
                i += 1
        regex = _re.compile("^" + "".join(parts) + "$")
        _GLOB_CACHE[pattern] = regex
    return bool(regex.match(url))


def _expand_entry(entry, out, stack):
    if isinstance(entry, str):
        module = entry.split("/", 1)[0]
        addon_dir = _addon_dir(module)
        if not addon_dir:
            return
        pattern = os.path.join(addon_dir, *entry.split("/")[1:])
        for path in sorted(_glob.glob(pattern, recursive=True)):
            if os.path.isfile(path):
                out.append((entry if path == pattern else
                            f"{module}/{os.path.relpath(path, addon_dir).replace(os.sep, '/')}",
                            path))
        return
    if isinstance(entry, (list, tuple)) and entry:
        kind = entry[0]
        if kind == "include" and len(entry) > 1:
            bundle = entry[1]
            if bundle in stack:
                _logger.warning("Asset include cycle: %s", bundle)
                return
            _expand_bundle(bundle, out, stack | {bundle})
        elif kind == "remove" and len(entry) > 1:
            pat = entry[1]
            out[:] = [(u, p) for (u, p) in out if not _path_glob_match(u, pat)]
        elif kind == "after" and len(entry) > 2:
            target, files = entry[1], entry[2]
            if isinstance(files, str):
                files = [files]
            pos = next((i for i, (u, _) in enumerate(out) if u == target),
                       len(out) - 1)
            tmp = []
            for f in files:
                _expand_entry(f, tmp, stack)
            out[pos + 1:pos + 1] = tmp
        elif kind == "prepend" and len(entry) > 1:
            files = entry[1]
            if isinstance(files, str):
                files = [files]
            tmp = []
            for f in files:
                _expand_entry(f, tmp, stack)
            out[0:0] = tmp
        elif kind == "before" and len(entry) > 2:
            target, files = entry[1], entry[2]
            if isinstance(files, str):
                files = [files]
            pos = next((i for i, (u, _) in enumerate(out) if u == target), 0)
            tmp = []
            for f in files:
                _expand_entry(f, tmp, stack)
            out[pos:pos] = tmp


def _expand_bundle(bundle_name, out, stack):
    # Odoo bundles are cumulative: every module may add entries to a
    # named bundle, so expand entries from ALL manifests (not just first).
    manifests = _load_manifests()
    found = False
    for man in manifests.values():
        entries = (man.get("assets") or {}).get(bundle_name)
        if entries is not None:
            found = True
            for entry in entries:
                _expand_entry(entry, out, stack)
    if not found:
        _logger.warning("Asset bundle not found: %s", bundle_name)


def _bundle_files(bundle_name):
    if bundle_name in _BUNDLE_CACHE.get("_files", {}):
        return _BUNDLE_CACHE["_files"][bundle_name]
    out = []
    _expand_bundle(bundle_name, out, {bundle_name})
    # de-duplicate preserving order
    seen, uniq = set(), []
    for url, path in out:
        if url not in seen:
            seen.add(url)
            uniq.append((url, path))
    _BUNDLE_CACHE.setdefault("_files", {})[bundle_name] = uniq
    return uniq


def _read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def _xml_bundle_content(xml_files):
    """Replicate assetsbundle.generate_xml_bundle() for (url, path) files."""
    from lxml import etree
    parser = etree.XMLParser(ns_clean=True, recover=True, remove_comments=True)
    content = []
    names, primary_parents = [], set()

    def esc(el):
        el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        s = etree.tostring(el, encoding="unicode")
        return s.replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${")

    for url, path in xml_files:
        raw = _read(path).strip()
        try:
            root = etree.parse(_io.BytesIO(raw.encode()), parser=parser).getroot()
        except Exception:
            _logger.warning("XML parse failed: %s", url, exc_info=True)
            continue
        # root may be <templates>, <odoo>, a single <template>, or one
        # <t t-name=...> element; iterate element children only.
        elements = [el for el in list(root) if isinstance(el.tag, str)]
        if root.tag not in ("templates", "odoo", "template") and isinstance(root.tag, str):
            elements = [root]
        elif root.tag == "template" and root.get("t-name"):
            elements = [root]
        for el in elements:
            inherit = el.get("t-inherit")
            mode = el.get("t-inherit-mode", "primary") if inherit else None
            if mode == "extension":
                content.append(
                    f'registerTemplateExtension("{inherit}", `{url}`, `{esc(el)}`);')
            elif el.get("t-name"):
                if inherit:
                    primary_parents.add(inherit)
                names.append(el.get("t-name"))
                content.append(
                    f'registerTemplate("{el.get("t-name")}", `{url}`, `{esc(el)}`);')
    missing = primary_parents - set(names)
    if missing:
        content.append(f'checkPrimaryTemplateParents({json.dumps(list(missing))});')
    return "\n".join(content)


def _generate_js(bundle_name):
    files = _bundle_files(bundle_name)
    js_files = [(u, p) for u, p in files if u.endswith(".js")]
    xml_files = [(u, p) for u, p in files if u.endswith(".xml")]
    try:
        from js_transpiler import is_odoo_module, transpile_javascript
    except Exception:
        is_odoo_module = transpile_javascript = None
    parts = []
    for url, path in js_files:
        text = _read(path)
        # Odoo's transpiler expects urls like /web/static/src/...
        asset_url = "/" + url
        if transpile_javascript is not None and is_odoo_module(asset_url, text):
            try:
                text = transpile_javascript(asset_url, text)
            except Exception:
                _logger.warning("JS transpile failed: %s", url, exc_info=True)
        parts.append(f"/* {url} */\n{text}")
    content = ";\n".join(parts)
    if xml_files:
        templates = _xml_bundle_content(xml_files)
        content += (
            f'\nodoo.define("{bundle_name}.bundle.xml", ["@web/core/templates"], '
            f'function(require) {{ "use strict"; '
            f'const {{ checkPrimaryTemplateParents, registerTemplate, '
            f'registerTemplateExtension }} = require("@web/core/templates"); '
            f'{templates} }});'
        )
    try:
        import rjsmin
        return rjsmin.jsmin(content)
    except Exception:
        return content


def _scss_importer(path, *args):
    bootstrap_path = os.path.join(
        FRONTEND_ADDONS_DIR, "web", "static", "lib", "bootstrap", "scss")
    candidates = [
        os.path.join(FRONTEND_ADDONS_DIR, path),
        os.path.join(bootstrap_path, path),
        os.path.join(STATIC_DIR, path),
        os.path.join(os.path.dirname(STATIC_DIR), path),
    ]
    for cand in candidates:
        cand = os.path.normpath(cand)
        if os.path.exists(cand) and os.path.isfile(cand):
            return [(cand,)]
    _logger.warning("SCSS import not resolved: %s", path)
    return [(os.path.join(bootstrap_path, path),)]


def _generate_css(bundle_name):
    import re as _re
    files = [(u, p) for u, p in _bundle_files(bundle_name)
             if u.endswith((".css", ".scss", ".sass", ".less"))]
    scss_chunks, css_chunks = [], []
    for url, path in files:
        text = _read(path)
        if url.endswith((".scss", ".sass")):
            scss_chunks.append(text)
        else:
            css_chunks.append(text)
    if not scss_chunks:
        return "\n".join(css_chunks)
    source = "\n".join(scss_chunks)
    # Mirror Odoo's compile_css sanitize: drop local @imports (files are
    # already in the bundle), keep bare imports (e.g. bootstrap) deduped.
    def sanitize(m):
        ref = m.group(1)
        if "." not in ref and not ref.startswith((".", "/", "~")):
            return f'@import "{ref}";'
        return ""

    source = _re.sub(r"@import\s?['\"]([^'\"]+)['\"](;?)", sanitize, source)
    import sass as libsass
    bootstrap_path = os.path.join(
        FRONTEND_ADDONS_DIR, "web", "static", "lib", "bootstrap", "scss")
    compiled = libsass.compile(
        string=source,
        include_paths=[bootstrap_path],
        importers=[(0, _scss_importer)],
        output_style="expanded",
        precision=8,
    )
    return compiled + "\n".join(css_chunks)


def _bundle_hash(bundle_name, kind):
    h = hashlib.sha256()
    for url, path in _bundle_files(bundle_name):
        h.update(url.encode())
        try:
            with open(path, "rb") as f:
                h.update(f.read())
        except Exception:
            pass
    return h.hexdigest()[:7]


def _bundle_url(bundle_name, kind):
    ext = "min.css" if kind == "css" else "min.js"
    return f"/web/assets/{_bundle_hash(bundle_name, kind)}/{bundle_name}.{ext}"


def _generated_bundle(bundle_name, kind):
    key = (bundle_name, kind)
    if key not in _BUNDLE_CACHE:
        _BUNDLE_CACHE[key] = (_generate_css(bundle_name)
                              if kind == "css" else _generate_js(bundle_name))
    return _BUNDLE_CACHE[key]


def _serve_asset(environ, start_response):
    path = environ.get("PATH_INFO", "")
    filename = path.rsplit("/", 1)[-1]
    url_hash = path.split("/")[3] if len(path.split("/")) > 3 else ""
    if filename.endswith(".min.css") or filename.endswith(".css"):
        kind = "css"
        bundle = filename[:-8] if filename.endswith(".min.css") else filename[:-4]
    elif filename.endswith(".min.js") or filename.endswith(".js"):
        kind = "js"
        bundle = filename[:-7] if filename.endswith(".min.js") else filename[:-3]
    else:
        start_response("404 Not Found", [("Content-Type", "text/plain")])
        return [b"Not Found"]
    if not _bundle_files(bundle):
        start_response("404 Not Found", [("Content-Type", "text/plain")])
        return [b"Bundle not found"]
    correct = _bundle_hash(bundle, kind)
    if url_hash != correct:
        start_response("303 See Other", [
            ("Location", _bundle_url(bundle, kind)),
            ("Content-Length", "0")])
        return [b""]
    try:
        body = _generated_bundle(bundle, kind).encode()
    except Exception as exc:
        _logger.exception("Asset generation failed: %s", bundle)
        start_response("500 Internal Server Error",
                       [("Content-Type", "text/plain")])
        return [f"Asset generation error: {exc}".encode()]
    mime = "text/css" if kind == "css" else "application/javascript"
    start_response("200 OK", [
        ("Content-Type", mime),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "max-age=31536000, immutable"),
    ])
    return [body]


def _serve_bundle_json(environ, start_response):
    name = environ.get("PATH_INFO", "")[len("/web/bundle/"):]
    result = []
    if _bundle_files(name):
        if any(u.endswith((".css", ".scss")) for u, _ in _bundle_files(name)):
            result.append({"type": "link", "src": _bundle_url(name, "css")})
        if any(u.endswith((".js", ".xml")) for u, _ in _bundle_files(name)):
            result.append({"type": "script", "src": _bundle_url(name, "js")})
    body = json.dumps(result).encode()
    start_response("200 OK", [("Content-Type", "application/json"),
                              ("Content-Length", str(len(body)))])
    return [body]


def _fetch_session_info(backend_sid):
    parts = urllib.parse.urlparse(BACKEND_URL)
    payload = json.dumps({"jsonrpc": "2.0", "method": "call",
                          "params": {}, "id": 1}).encode()
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
    conn.request("POST", "/web/session/get_session_info", body=payload, headers={
        "Content-Type": "application/json",
        "Content-Length": str(len(payload)),
        "Cookie": f"session_id={backend_sid}",
        "X-Frontend-Secret": FRONTEND_API_SECRET,
    })
    resp = conn.getresponse()
    body = resp.read()
    conn.close()
    if resp.status != 200:
        return None
    return json.loads(body).get("result")


WEBCLIENT_HTML = """<!DOCTYPE html>
<html lang="__LANG__">
<head>
<meta charset="utf-8"/>
<meta http-equiv="X-UA-Compatible" content="IE=edge"/>
<title>Odoo</title>
<link type="image/x-icon" rel="shortcut icon" href="/web/static/img/favicon.ico"/>
<script id="web.layout.odooscript" type="text/javascript">
var odoo = { csrf_token: "__CSRF__", debug: "", };
</script>
<meta name="viewport" content="width=device-width, initial-scale=1, user-scalable=no"/>
<meta name="theme-color" content="#71639e"/>
<link rel="manifest" href="/web/manifest.webmanifest" crossorigin="use-credentials"/>
<link rel="apple-touch-icon" href="/web/static/img/odoo-icon-ios.png"/>
<script type="text/javascript">
{
    odoo.__session_info__ = __SESSION_INFO__;
    const { user_context } = odoo.__session_info__;
    const lang = new URLSearchParams(document.location.search).get("lang");
    let menuURL = "/web/webclient/load_menus";
    if (lang) { user_context.lang = lang; menuURL += `&lang=${lang}`; }
    odoo.reloadMenus = () => fetch(menuURL, { cache: "no-store" }).then(res => res.json());
    odoo.loadMenusPromise = odoo.reloadMenus();
}
</script>
<link type="text/css" rel="stylesheet" href="__PRINT_CSS__" media="print"/>
<script type="text/javascript" src="__WEB_JS__" onerror="__odooAssetError=1"></script>
<link type="text/css" rel="stylesheet" href="__WEB_CSS__" media="screen"/>
</head>
<body class="o_web_client">
</body>
</html>"""


def _serve_webclient(environ, start_response):
    cookies = _parse_cookies(environ.get("HTTP_COOKIE", ""))
    browser_sid = cookies.get("session_id")
    backend_sid = _backend_sid(browser_sid) if browser_sid else None
    full_path = environ.get("PATH_INFO", "/odoo")
    if environ.get("QUERY_STRING"):
        full_path += "?" + environ["QUERY_STRING"]
    if not backend_sid:
        from urllib.parse import quote as _q
        start_response("303 See Other", [
            ("Location", f"/web/login?redirect={_q(full_path)}"),
            ("Content-Length", "0")])
        return [b""]
    try:
        info = _fetch_session_info(backend_sid)
    except Exception:
        _logger.exception("get_session_info failed")
        info = None
    if not info:
        # Backend session is dead/expired (e.g. logged out via
        # /web/session/logout which bypassed local logout handling).
        # Drop the local session and send the user to login instead of
        # showing a raw 502.
        _logger.warning("session_info unavailable for sid %s; forcing re-login",
                        (browser_sid or "")[:8])
        _delete_session(browser_sid)
        from urllib.parse import quote as _q
        start_response("303 See Other", [
            ("Location", f"/web/login?redirect={_q(full_path)}"),
            ("Set-Cookie", "session_id=; Path=/; Expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly"),
            ("Content-Length", "0")])
        return [b""]
    # Backend-minted CSRF token, stored in the session file at login and
    # refreshed by _backend_sid via /api/session/validate (todo #2).
    _sess = _load_session(browser_sid) or {}
    csrf_token = _sess.get("csrf_token")
    if not csrf_token:
        _logger.warning("no backend CSRF token for sid %s; forcing re-login",
                        (browser_sid or "")[:8])
        _delete_session(browser_sid)
        from urllib.parse import quote as _q
        start_response("303 See Other", [
            ("Location", f"/web/login?redirect={_q(full_path)}"),
            ("Set-Cookie", "session_id=; Path=/; Expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly"),
            ("Content-Length", "0")])
        return [b""]
    host = environ.get("HTTP_HOST", "localhost:9090")
    info["web.base.url"] = f"http://{host}"
    lang = ((info.get("user_context") or {}).get("lang") or "en_US").replace("_", "-")
    # MuK appsbar sets sidebar width from a body class that stock Odoo adds
    # via a QWeb template (muk_web_appsbar.webclient_bootstrap) this shell
    # never renders; inject it from session_info instead
    # (backend ir_http.session_info exposes sidebar_type).
    sidebar_type = info.get("sidebar_type") or "large"
    if sidebar_type not in ("large", "small", "invisible"):
        sidebar_type = "large"
    html = (WEBCLIENT_HTML
            .replace('<body class="o_web_client">',
                     f'<body class="o_web_client mk_sidebar_type_{sidebar_type}">')
            .replace("__LANG__", lang)
            .replace("__CSRF__", csrf_token)
            .replace("__SESSION_INFO__",
                     json.dumps(info).replace("</", "<\\/"))
            .replace("__PRINT_CSS__", _bundle_url("web.assets_web_print", "css"))
            .replace("__WEB_JS__", _bundle_url("web.assets_web", "js"))
            .replace("__WEB_CSS__", _bundle_url("web.assets_web", "css")))
    body = html.encode()
    start_response("200 OK", [
        ("Content-Type", "text/html; charset=utf-8"),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
        ("X-Frame-Options", "DENY"),
    ])
    return [body]


def _proxy_to_backend(environ, start_response):
    """Forward a WSGI request to the backend Odoo on port 8069."""
    path = environ.get("PATH_INFO", "")
    method = environ.get("REQUEST_METHOD", "GET")
    query_string = environ.get("QUERY_STRING", "")

    # Backend on 8069 uses /jsonrpc/ not /jsonrpc/2.0 -- normalize the path
    backend_path = path
    if backend_path == "/jsonrpc/2.0" or backend_path.startswith("/jsonrpc/2.0/"):
        backend_path = backend_path.replace("/jsonrpc/2.0", "/jsonrpc", 1)

    url_parts = urllib.parse.urlparse(f"{BACKEND_URL}{backend_path}")
    if query_string:
        url = f"{url_parts.path}?{query_string}"
    else:
        url = url_parts.path

    # Read request body
    try:
        body_size = int(environ.get("CONTENT_LENGTH", 0))
    except (ValueError, TypeError):
        body_size = 0
    body = environ["wsgi.input"].read(body_size) if body_size > 0 else b""

    # Build headers to forward
    headers = {}
    for key, value in environ.items():
        if key.startswith("HTTP_"):
            header_name = key[5:].replace("_", "-").title()
            if header_name in ("Host", "Content-Length"):
                continue
            headers[header_name] = value

    # Replace browser session_id with stored backend session_id
    cookies = _parse_cookies(environ.get("HTTP_COOKIE", ""))
    browser_sid = cookies.get("session_id")
    if browser_sid:
        backend_sid = _backend_sid(browser_sid)
        if backend_sid:
            cookies["session_id"] = backend_sid
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        else:
            cookies.pop("session_id", None)
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())

    if body:
        headers["Content-Length"] = str(len(body))
    if environ.get("CONTENT_TYPE"):
        headers["Content-Type"] = environ["CONTENT_TYPE"]
    # Backend data routes require the frontend secret (todo #3); always
    # overwrite any browser-supplied value.
    headers["X-Frontend-Secret"] = FRONTEND_API_SECRET

    # Forward to backend using http.client (no automatic redirect following)
    # Reports can take well over 30s to generate (wkhtmltopdf) — allow more.
    _timeout = 180 if backend_path.startswith("/report/") else 30
    try:
        conn = http.client.HTTPConnection(url_parts.hostname, url_parts.port, timeout=_timeout)
        conn.request(method, url, body=body, headers=headers)
        resp = conn.getresponse()
        status = f"{resp.status} {resp.reason}"
        resp_headers = []
        for key, value in resp.getheaders():
            # 9090 owns the browser cookie; never let 8069 overwrite it
            # with its own session_id (breaks the local session-file mapping).
            if key.lower() == "set-cookie":
                continue
            resp_headers.append((key, value))
        response_body = resp.read()
        conn.close()
        start_response(status, resp_headers)
        return [response_body]
    except Exception as exc:
        _logger.exception("Frontend proxy error: cannot reach backend %s", BACKEND_URL)
        status = "502 Bad Gateway"
        start_response(status, [("Content-Type", "text/plain")])
        return [f"Frontend proxy error: cannot reach backend {BACKEND_URL}: {exc}".encode()]


def _sync_static():
    """Sync missing installed modules' static files from backend.

    Runs at frontend startup only: if a module is installed on the
    backend while 9090 is running, restart 9090 to sync it.
    RPC/data paths are untouched.
    """
    import shutil
    parts = urllib.parse.urlparse(BACKEND_URL)
    try:
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=15)
        conn.request("GET", "/api/static-manifest?db=odoo19_backend",
                     headers={"X-Frontend-Secret": FRONTEND_API_SECRET})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        if resp.status != 200:
            _logger.warning("Static manifest fetch HTTP %s; skipping sync",
                            resp.status)
            return
        manifest = json.loads(body).get("modules") or {}
    except Exception as exc:
        _logger.warning("Static sync skipped (manifest fetch failed): %s", exc)
        return

    downloaded = skipped = pruned = 0
    os.makedirs(SYNC_DIR, exist_ok=True)
    # Prune synced modules that are no longer installed (or denylisted)
    for entry in sorted(os.listdir(SYNC_DIR)):
        full = os.path.join(SYNC_DIR, entry)
        if os.path.isdir(full) and (entry not in manifest
                                     or entry in DENY_SYNC_MODULES):
            shutil.rmtree(full, ignore_errors=True)
            pruned += 1
            _logger.info("Static sync pruned module %s", entry)

    for module, info in sorted(manifest.items()):
        if module in DENY_SYNC_MODULES:
            continue
        if _local_addon_dir(module) is not None:
            continue  # present locally, nothing to sync
        expected = {f["path"]: f["sha256"] for f in info.get("files", [])}
        mod_dir = os.path.join(SYNC_DIR, module)
        # Prune files no longer present on the backend
        if os.path.isdir(mod_dir):
            for root, _dirs, files in os.walk(mod_dir):
                for fn in files:
                    full = os.path.join(root, fn)
                    rel = os.path.relpath(full, mod_dir).replace(os.sep, "/")
                    if rel not in expected:
                        os.unlink(full)
                        pruned += 1
        for rel, sha in sorted(expected.items()):
            dest = os.path.normpath(os.path.join(mod_dir, rel))
            if not dest.startswith(os.path.normpath(mod_dir)):
                continue
            if os.path.isfile(dest):
                existing = hashlib.sha256(open(dest, "rb").read()).hexdigest()
                if existing == sha:
                    skipped += 1
                    continue
            qs = urllib.parse.urlencode({"module": module, "path": rel})
            try:
                c = http.client.HTTPConnection(parts.hostname, parts.port,
                                               timeout=30)
                c.request("GET", f"/api/static-file?{qs}",
                          headers={"X-Frontend-Secret": FRONTEND_API_SECRET})
                r = c.getresponse()
                data = r.read()
                got = r.getheader("X-Sha256")
                c.close()
            except Exception as exc:
                _logger.warning("Static sync download failed %s/%s: %s",
                                module, rel, exc)
                continue
            if r.status != 200 or hashlib.sha256(data).hexdigest() != sha \
                    or (got and got != sha):
                _logger.warning("Static sync rejected %s/%s (status %s)",
                                module, rel, r.status)
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(data)
            downloaded += 1
    _logger.info("Static sync done: downloaded=%d skipped=%d pruned=%d",
                 downloaded, skipped, pruned)


def _fetch_boot_data():
    """Fetch boot data from backend /api/boot-data; fall back to cache file."""
    global _BOOT_DATA
    parts = urllib.parse.urlparse(BACKEND_URL)
    try:
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
        conn.request("GET", "/api/boot-data?db=odoo19_backend",
                     headers={"X-Frontend-Secret": FRONTEND_API_SECRET})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        if resp.status == 200:
            data = json.loads(body)
            if data.get("protocol_version") != EXPECTED_PROTOCOL_VERSION:
                _logger.error(
                    "Boot-data protocol mismatch: backend=%r frontend expects %r "
                    "— refusing to start (deploy matching tiers)",
                    data.get("protocol_version"), EXPECTED_PROTOCOL_VERSION)
                return None
            _BOOT_DATA = data
            try:
                os.makedirs(os.path.dirname(BOOT_CACHE_FILE), exist_ok=True)
                with open(BOOT_CACHE_FILE, "w") as f:
                    json.dump(data, f)
            except Exception:
                _logger.warning("Could not write boot-data cache", exc_info=True)
            _logger.info("Boot data fetched from backend: %d modules, hash=%s",
                         len(data.get("module_names", [])),
                         (data.get("registry_hash") or "")[:12])
            return data
        _logger.warning("Boot data fetch returned HTTP %s", resp.status)
    except Exception as exc:
        _logger.warning("Boot data fetch failed: %s", exc)
    # Fall back to cache
    if os.path.exists(BOOT_CACHE_FILE):
        try:
            with open(BOOT_CACHE_FILE) as f:
                cached = json.load(f)
            if cached.get("protocol_version") != EXPECTED_PROTOCOL_VERSION:
                _logger.error(
                    "Cached boot-data protocol %r != expected %r — refusing to start",
                    cached.get("protocol_version"), EXPECTED_PROTOCOL_VERSION)
                return None
            _BOOT_DATA = cached
            _logger.warning("Using cached boot data (backend unreachable)")
            return _BOOT_DATA
        except Exception:
            pass
    return None


def _serve_health(environ, start_response):
    data = {
        "status": "ok",
        "backend_url": BACKEND_URL,
        "boot_data_hash": (_BOOT_DATA or {}).get("registry_hash"),
        "protocol_version": (_BOOT_DATA or {}).get("protocol_version"),
        "modules": len((_BOOT_DATA or {}).get("module_names", [])),
    }
    body = json.dumps(data).encode()
    start_response("200 OK", [("Content-Type", "application/json"),
                              ("Content-Length", str(len(body)))])
    return [body]


def frontend_proxy_app(environ, start_response):
    """
    WSGI middleware:
    - Serve static assets locally (/web/static/*)
    - Serve /health locally
    - Proxy allow-listed data routes to backend 8069; deny the rest
    """
    path = environ.get("PATH_INFO", "")
    # Normalized copy for security checks (todo #4): collapses
    # "//web//database", "/web/./database", %-encoded tricks, etc.
    norm = posixpath.normpath(urllib.parse.unquote(path))
    if not norm.startswith("/"):
        norm = "/" + norm

    if path == "/health":
        return _serve_health(environ, start_response)

    # Serve static assets locally
    if path == LOCAL_STATIC_PREFIX or path.startswith(LOCAL_STATIC_PREFIX + "/"):
        return _serve_static(environ, start_response)

    # Database manager is disabled on the frontend
    if norm == "/web/database" or norm.startswith("/web/database/"):
        start_response("403 Forbidden", [("Content-Type", "text/plain")])
        return [b"Database manager disabled on frontend"]

    # Local login page / handlers (auth is done against 8069 API in background)
    method = environ.get("REQUEST_METHOD", "GET")
    if path == "/web/login" and method == "GET":
        return _serve_login(environ, start_response)
    if path == "/web/login" and method == "POST":
        return _handle_login_post(environ, start_response)
    if path == "/web/logout" or path == "/web/session/logout":
        return _handle_logout(environ, start_response)

    # Service worker + favicon: serve from local static tree (backend
    # no longer has web/static/, so its controller would 500/404).
    if path == "/web/service-worker.js":
        environ = dict(environ, PATH_INFO="/web/static/src/service_worker.js")
        return _serve_static(environ, start_response)
    if path == "/favicon.ico":
        environ = dict(environ, PATH_INFO="/web/static/img/favicon.ico")
        return _serve_static(environ, start_response)

    # Fonts referenced from bundles (/web/assets/[<hash>/]fonts/<file>)
    if path.startswith("/web/assets/") and "/fonts/" in path:
        return _serve_font(environ, start_response)

    # Per-module statics (icons etc.): serve locally when present here
    _mod_static = _serve_module_static(environ, start_response)
    if _mod_static is not None:
        return _mod_static

    # Locally generated asset bundles and bundle metadata (Phase 6)
    if path.startswith("/web/assets/"):
        return _serve_asset(environ, start_response)
    if path.startswith("/web/bundle/"):
        return _serve_bundle_json(environ, start_response)

    # Locally assembled web client (Phase 5): HTML shell here, data from 8069
    if path in ("/odoo", "/web", "/web/") or path.startswith("/odoo/"):
        return _serve_webclient(environ, start_response)

    # Proxy only explicitly allowed API/data routes to backend 8069
    # (todo #4); deny everything else by default.
    if norm in PROXY_ALLOW_EXACT or norm.startswith(PROXY_ALLOW_PREFIXES):
        return _proxy_to_backend(environ, start_response)
    _logger.warning("Proxy denied (not allow-listed): %s %s",
                    environ.get("REQUEST_METHOD", ""), norm)
    start_response("404 Not Found", [("Content-Type", "text/plain")])
    return [b"Not Found"]


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------

def main():
    global BACKEND_URL
    if not FRONTEND_API_SECRET:
        _logger.error(
            "FRONTEND_API_SECRET is not set — refusing to start. "
            "Source the workspace .env first: set -a; source .env; set +a")
        sys.exit(2)
    parser = argparse.ArgumentParser(
        description="Odoo 19 frontend proxy (9090, no database, no Odoo framework)")
    parser.add_argument("-c", "--config", dest="config", default="console.conf",
                        help="config file (default: console.conf)")
    parser.add_argument("--http-port", dest="http_port", type=int, default=None,
                        help="override http_port from config/env")
    parser.add_argument("--backend-url", dest="backend_url", default=None,
                        help="override backend_url from config/env")
    args = parser.parse_args()

    conf = configparser.ConfigParser()
    if os.path.exists(args.config):
        conf.read(args.config)
    opts = conf["options"] if conf.has_section("options") else {}
    # Precedence (unchanged): CLI flag > env > console.conf > default.
    BACKEND_URL = (args.backend_url or os.environ.get("ODOO_BACKEND_URL")
                   or opts.get("backend_url") or "http://127.0.0.1:8069")
    try:
        http_port = args.http_port or int(
            os.environ.get("ODOO_HTTP_PORT") or opts.get("http_port", "9090"))
    except ValueError:
        _logger.error("invalid http_port value")
        sys.exit(2)
    level_name = (os.environ.get("ODOO_LOG_LEVEL")
                  or opts.get("log_level", "info")).strip().upper()
    logging.basicConfig(
        level=getattr(logging, level_name, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    boot = _fetch_boot_data()
    if boot is None:
        _logger.error("No boot data from backend and no cache — refusing to start")
        sys.exit(1)
    try:
        _sync_static()
    except Exception:
        _logger.warning("Static sync failed; continuing with local addons",
                        exc_info=True)
    _logger.info("Frontend proxy enabled: static local | health local | everything else -> %s",
                 BACKEND_URL)

    from werkzeug.serving import make_server
    server = make_server("0.0.0.0", http_port, frontend_proxy_app, threaded=True)
    _logger.info("HTTP service (werkzeug) running on 0.0.0.0:%s", http_port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
