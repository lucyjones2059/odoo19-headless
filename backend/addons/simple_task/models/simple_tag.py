# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class SimpleTag(models.Model):
    _name = "simple.tag"
    _description = "Simple Tag"
    _order = "name"

    name = fields.Char(required=True)
    color = fields.Integer(string="Color Index", default=0)
