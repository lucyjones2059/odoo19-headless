# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class SimpleProject(models.Model):
    _name = "simple.project"
    _description = "Simple Project"
    _order = "name"

    name = fields.Char(required=True)
    color = fields.Integer(string="Color Index", default=0)
    user_id = fields.Many2one(
        "res.users", string="Responsible", default=lambda self: self.env.user)
    state = fields.Selection(
        [
            ("planning", "Planning"),
            ("ongoing", "Ongoing"),
            ("on_hold", "On Hold"),
            ("done", "Done"),
        ],
        required=True,
        default="planning",
    )
    date_start = fields.Date(string="Start Date")
    date_deadline = fields.Date(string="Deadline")
    task_ids = fields.One2many("simple.task", "project_id", string="Tasks")
    task_count = fields.Integer(
        string="Task Count", compute="_compute_task_count")
    active = fields.Boolean(default=True)

    @api.depends("task_ids")
    def _compute_task_count(self):
        for project in self:
            project.task_count = len(project.task_ids)
