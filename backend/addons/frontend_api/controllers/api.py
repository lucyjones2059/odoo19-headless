# Part of Odoo. See LICENSE file for full copyright and licensing details.
"""Internal APIs for the 9090 frontend.

All endpoints require header ``X-Frontend-Secret`` matching env var
``FRONTEND_API_SECRET``. Fail-closed (todo #1): there is no default
secret and no ``ir.config_parameter`` fallback — when the env var is
unset, every endpoint returns 403. LAN/trusted-network use only.
"""

import hashlib
import hmac
import json
import logging
import os
import time

from contextlib import ExitStack

import odoo
import odoo.modules.registry
import odoo.service.common
from odoo import http
from odoo.exceptions import AccessDenied
from odoo.http import request

_logger = logging.getLogger(__name__)

def _expected_secret():
    return os.environ.get("FRONTEND_API_SECRET") or ""


def _check_secret():
    given = request.httprequest.headers.get("X-Frontend-Secret", "")
    return bool(given) and hmac.compare_digest(given, _expected_secret())


def _json_response(payload, status=200):
    body = json.dumps(payload).encode()
    return request.make_response(
        body, headers=[("Content-Type", "application/json")], status=status)


def _forbidden():
    return _json_response({"error": "invalid frontend secret"}, status=403)


def _mint_csrf_token(env, sid):
    """Mint a CSRF token for session ``sid`` (mirrors ``odoo.http``).

    The secret stays on the backend (todo #2): the frontend stores and
    presents this token instead of forging one from ``database.secret``.
    """
    if not sid:
        return None
    secret = env["ir.config_parameter"].sudo().get_param("database.secret")
    if not secret:
        return None
    max_ts = int(time.time()) + http.CSRF_TOKEN_SALT
    msg = f"{sid[:http.STORED_SESSION_BYTES]}{max_ts}".encode()
    digest = hmac.new(secret.encode("ascii"), msg, hashlib.sha1).hexdigest()
    return f"{digest}o{max_ts}"


# Bump on any breaking boot-data/auth shape or semantics change
# (field removal/rename, endpoint contract changes); additive fields
# do not require a bump. Frontend refuses mismatched protocols (#11).
PROTOCOL_VERSION = 1


def _registry_hash(modules, config):
    canon = json.dumps(
        {"modules": sorted(modules), "config_keys": sorted(config)},
        sort_keys=True).encode()
    return hashlib.sha256(canon).hexdigest()


class FrontendAPI(http.Controller):

    @http.route("/api/authenticate", type="http", auth="none",
                methods=["POST"], csrf=False, readonly=False)
    def api_authenticate(self, **kw):
        if not _check_secret():
            return _forbidden()
        try:
            data = json.loads(request.httprequest.data or b"{}")
        except Exception:
            return _json_response({"error": "invalid json"}, status=400)
        db = data.get("db") or request.db or "odoo19_backend"
        login = data.get("login") or ""
        password = data.get("password") or ""
        if not http.db_filter([db]):
            return _json_response({"error": "database not found"}, status=404)

        with ExitStack() as stack:
            if not request.db or request.db != db:
                cr = stack.enter_context(
                    odoo.modules.registry.Registry(db).cursor())
                env = odoo.api.Environment(cr, None, {})
            else:
                env = request.env
            credential = {"login": login, "password": password,
                          "type": "password"}
            try:
                auth_info = request.session.authenticate(env, credential)
            except AccessDenied:
                return _json_response({"error": "access denied"}, status=401)
            request.session.db = db
            request._save_session(env)
            user = env["res.users"].browse(request.session.uid)
            return _json_response({
                "uid": request.session.uid,
                "session_id": request.session.sid,
                "db": db,
                "name": user.name,
                "login": user.login,
                "csrf_token": _mint_csrf_token(env, request.session.sid),
                "auth_info": {k: auth_info.get(k) for k in ("uid", "auth_method")},
            })

    @http.route("/api/session/validate", type="http", auth="none",
                methods=["GET", "POST"], csrf=False, readonly=True)
    def api_session_validate(self, **kw):
        if not _check_secret():
            return _forbidden()
        sid = (request.httprequest.headers.get("X-Session-Id")
               or request.params.get("session_id")
               or request.httprequest.cookies.get("session_id"))
        if not sid:
            return _json_response({"valid": False}, status=401)
        # Session validity is owned by this backend DB: look the sid up in
        # our own filesystem session store and report uid/db if present.
        store = http.root.session_store
        if not store.is_valid_key(sid):
            return _json_response({"valid": False}, status=401)
        session = store.get(sid)
        uid = session.get("uid") if hasattr(session, "get") else getattr(session, "uid", None)
        if not uid:
            return _json_response({"valid": False}, status=401)
        db_name = (session.get("db") if hasattr(session, "get") else None) \
            or request.db or "odoo19_backend"
        token = None
        try:
            with odoo.modules.registry.Registry(db_name).cursor() as cr:
                env = odoo.api.Environment(cr, odoo.SUPERUSER_ID, {})
                token = _mint_csrf_token(env, sid)
        except Exception:
            _logger.warning("Failed to mint CSRF token for session validation",
                            exc_info=True)
        return _json_response({
            "valid": True, "uid": uid, "db": db_name,
            "csrf_token": token,
        })

    def _boot_data(self, db):
        with odoo.modules.registry.Registry(db).cursor() as cr:
            env = odoo.api.Environment(cr, odoo.SUPERUSER_ID, {})
            modules = env["ir.module.module"].sudo().search_read(
                [["state", "=", "installed"]], fields=["name", "state"])
            # NOTE (todo #2): no "config" dump here — ir.config_parameter
            # values (incl. database.secret) must never leave the backend.
            companies = env["res.company"].sudo().search_read(
                [], fields=["name", "currency_id"])
            assets_count = env["ir.asset"].sudo().search_count([])
            return {
                "protocol_version": PROTOCOL_VERSION,
                "odoo_version": odoo.service.common.exp_version().get("server_version"),
                "db": db,
                "modules": modules,
                "module_names": sorted(m["name"] for m in modules),
                "companies": companies,
                "assets_count": assets_count,
                "registry_hash": _registry_hash(
                    [m["name"] for m in modules], {}),
            }

    @http.route("/api/boot-data", type="http", auth="none",
                methods=["GET"], csrf=False, readonly=True)
    def api_boot_data(self, db="odoo19_backend", **kw):
        if not _check_secret():
            return _forbidden()
        if not http.db_filter([db]):
            return _json_response({"error": "database not found"}, status=404)
        return _json_response(self._boot_data(db))

    @http.route("/api/assets", type="http", auth="none",
                methods=["GET"], csrf=False, readonly=True)
    def api_assets(self, db="odoo19_backend", **kw):
        if not _check_secret():
            return _forbidden()
        if not http.db_filter([db]):
            return _json_response({"error": "database not found"}, status=404)
        with odoo.modules.registry.Registry(db).cursor() as cr:
            env = odoo.api.Environment(cr, odoo.SUPERUSER_ID, {})
            rows = env["ir.asset"].sudo().search_read(
                [], fields=["name", "path", "bundle"])
            return _json_response({"db": db, "assets": rows, "count": len(rows)})

    # --- Static sync (frontend downloads missing module statics) -----------

    def _installed_module_names(self, db):
        with odoo.modules.registry.Registry(db).cursor() as cr:
            env = odoo.api.Environment(cr, odoo.SUPERUSER_ID, {})
            return set(env["ir.module.module"].sudo().search(
                [("state", "=", "installed")]).mapped("name"))

    def _module_dir(self, module):
        import importlib
        try:
            pkg = importlib.import_module(f"odoo.addons.{module}")
        except Exception:
            return None
        paths = getattr(pkg, "__path__", None)
        return paths[0] if paths else None

    @http.route("/api/static-manifest", type="http", auth="none",
                methods=["GET"], csrf=False, readonly=True)
    def api_static_manifest(self, db="odoo19_backend", **kw):
        if not _check_secret():
            return _forbidden()
        if not http.db_filter([db]):
            return _json_response({"error": "database not found"}, status=404)
        modules = {}
        for name in sorted(self._installed_module_names(db)):
            mod_dir = self._module_dir(name)
            if not mod_dir:
                continue
            entries = []
            candidates = []
            manifest = os.path.join(mod_dir, "__manifest__.py")
            if os.path.isfile(manifest):
                candidates.append(("__manifest__.py", manifest))
            static_dir = os.path.join(mod_dir, "static")
            if os.path.isdir(static_dir):
                for root, _dirs, files in os.walk(static_dir):
                    for fn in sorted(files):
                        full = os.path.join(root, fn)
                        rel = os.path.relpath(full, mod_dir).replace(os.sep, "/")
                        candidates.append((rel, full))
            for rel, full in candidates:
                try:
                    data = open(full, "rb").read()
                except OSError:
                    continue
                entries.append({
                    "path": rel,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "size": len(data),
                })
            modules[name] = {"files": entries}
        return _json_response({"db": db, "modules": modules})

    @http.route("/api/static-file", type="http", auth="none",
                methods=["GET"], csrf=False, readonly=True)
    def api_static_file(self, module=None, path=None, db="odoo19_backend", **kw):
        if not _check_secret():
            return _forbidden()
        if not module or not path or "/" in module or "\\" in module:
            return _json_response({"error": "module/path required"}, status=400)
        if module not in self._installed_module_names(db):
            return _json_response({"error": "module not installed"}, status=404)
        mod_dir = self._module_dir(module)
        if not mod_dir:
            return _json_response({"error": "module not found"}, status=404)
        if path != "__manifest__.py" and not path.startswith("static/"):
            return _json_response({"error": "only static/ files are served"},
                                  status=403)
        full = os.path.normpath(os.path.join(mod_dir, path))
        if path == "__manifest__.py":
            if full != os.path.join(os.path.normpath(mod_dir), "__manifest__.py"):
                return _json_response({"error": "path traversal"}, status=403)
        else:
            static_root = os.path.normpath(os.path.join(mod_dir, "static"))
            if full != static_root and not full.startswith(static_root + os.sep):
                return _json_response({"error": "path traversal"}, status=403)
        if not os.path.isfile(full):
            return _json_response({"error": "file not found"}, status=404)
        data = open(full, "rb").read()
        import mimetypes as _mt
        ctype = _mt.guess_type(full)[0] or "application/octet-stream"
        return request.make_response(data, headers=[
            ("Content-Type", ctype),
            ("Content-Length", str(len(data))),
            ("X-Sha256", hashlib.sha256(data).hexdigest()),
        ])
