from __future__ import annotations

from odoo import models


class IrHttp(models.AbstractModel):
    """Expose appbar image availability per company in the session info."""

    _inherit = 'ir.http'

    # ----------------------------------------------------------
    # Functions
    # ----------------------------------------------------------

    def session_info(self) -> dict:
        """Flag companies that carry an appbar footer image."""
        result = super().session_info()
        # Customized for split frontend: proxy HTML shell cannot render the
        # QWeb body-class template, so expose the preference as data instead.
        result['sidebar_type'] = self.env.user.sidebar_type or 'large'
        if self.env.user._is_internal():
            for company in self.env.user.company_ids.with_context(bin_size=True):
                result['user_companies']['allowed_companies'][company.id].update(
                    {
                        'has_appsbar_image': bool(company.appbar_image),
                    }
                )
        return result
