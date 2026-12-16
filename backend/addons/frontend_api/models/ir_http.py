# Part of Odoo. See LICENSE file for full copyright and licensing details.
"""Frontend-only enforcement for backend data routes (todo #3).

The 9090 proxy is the only intended caller of the backend data API.
Requests to data-route prefixes (mirroring the proxy allow-list in
``frontend/frontend_proxy.py``) must carry the ``X-Frontend-Secret``
header matching the ``FRONTEND_API_SECRET`` env var — fail-closed when
unset. The session cookie still proves *which user*; this header proves
*via the frontend*. Direct stock-RPC clients to 8069 are intentionally
rejected; use 9090 or in-process ``odoo-bin shell`` instead.
"""

import hmac
import logging
import os
import posixpath

from werkzeug.exceptions import Unauthorized

from odoo import models
from odoo.http import request

_logger = logging.getLogger(__name__)

_DATA_PREFIXES = (
    "/jsonrpc/", "/web/dataset/", "/web/action/", "/web/rpc",
    "/web/binary/", "/web/image/", "/web/export/", "/web/content/",
    "/web/webclient/", "/web/pivot/", "/report/", "/base_setup/",
)
_DATA_EXACT = {
    "/jsonrpc",
    "/web/content",
    "/web/image",
    "/web/manifest.webmanifest",
    "/web/domain/validate",
    "/web/session/get_session_info",
    "/web/session/check",
    "/web/session/modules",
}


def _frontend_secret_ok():
    given = request.httprequest.headers.get("X-Frontend-Secret", "")
    expected = os.environ.get("FRONTEND_API_SECRET") or ""
    return bool(given) and hmac.compare_digest(given, expected)


class IrHttp(models.AbstractModel):
    _inherit = "ir.http"

    @classmethod
    def _authenticate_explicit(cls, auth):
        raw = request.httprequest.path or "/"
        # normpath preserves a leading "//" (POSIX special case) — collapse it.
        path = "/" + posixpath.normpath(raw).lstrip("/")
        if request.httprequest.method != "OPTIONS" and (
                path in _DATA_EXACT or path.startswith(_DATA_PREFIXES)):
            if not _frontend_secret_ok():
                _logger.warning("Frontend gate denied path=%r auth=%r", path, auth)
                raise Unauthorized("frontend secret required")
        return super()._authenticate_explicit(auth)
