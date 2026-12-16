# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class SimpleTaskLine(models.Model):
    _name = "simple.task.line"
    _description = "Simple Task Line"
    _order = "id"

    task_id = fields.Many2one(
        "simple.task", string="Task", ondelete="cascade",
        required=True, index=True)
    name = fields.Char(required=True)
    qty = fields.Float(string="Quantity", default=1.0)
    price_unit = fields.Float(string="Unit Price", default=0.0)
    currency_id = fields.Many2one(
        "res.currency", string="Currency",
        default=lambda self: self.env.company.currency_id.id)
    subtotal = fields.Monetary(
        string="Subtotal", compute="_compute_subtotal", store=True,
        currency_field="currency_id")

    @api.depends("qty", "price_unit")
    def _compute_subtotal(self):
        for line in self:
            line.subtotal = line.qty * line.price_unit
