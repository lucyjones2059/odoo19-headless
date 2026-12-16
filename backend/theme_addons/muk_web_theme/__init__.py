from __future__ import annotations

import base64

from odoo.api import Environment
from odoo.tools import file_open, file_path

from . import models


def _setup_module(env: Environment) -> None:
    """Seed the main company favicon and apps-menu background image."""
    if env.ref('base.main_company', False):
        company = env.ref('base.main_company')
        # Customized: backend has no web/static in the split setup
        # (frontend serves favicon.ico); skip seeding when absent.
        try:
            favicon_path = file_path('web/static/img/favicon.ico')
        except FileNotFoundError:
            favicon_path = None
        if favicon_path:
            with file_open(favicon_path, 'rb') as file:
                company.write({'favicon': base64.b64encode(file.read())})
        try:
            background_path = file_path(
                'muk_web_theme/static/src/img/background.png'
            )
        except FileNotFoundError:
            background_path = None
        if background_path:
            with file_open(background_path, 'rb') as file:
                company.write(
                    {'background_image': base64.b64encode(file.read())}
                )


def _uninstall_cleanup(env: Environment) -> None:
    """Reset the theme color assets on module uninstall."""
    env['res.config.settings']._reset_theme_color_assets()
