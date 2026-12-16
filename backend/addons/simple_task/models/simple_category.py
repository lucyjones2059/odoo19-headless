# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class SimpleCategory(models.Model):
    _name = "simple.category"
    _description = "Simple Category"
    _order = "complete_name"
    _parent_store = True

    name = fields.Char(required=True)
    complete_name = fields.Char(
        string="Full Name", compute="_compute_complete_name", store=True)
    parent_id = fields.Many2one(
        "simple.category", string="Parent Category",
        ondelete="cascade", index=True)
    parent_path = fields.Char(index=True)
    child_ids = fields.One2many(
        "simple.category", "parent_id", string="Subcategories")

    @api.depends("name", "parent_id.complete_name")
    def _compute_complete_name(self):
        for category in self:
            if category.parent_id:
                category.complete_name = (
                    f"{category.parent_id.complete_name} / {category.name}")
            else:
                category.complete_name = category.name
