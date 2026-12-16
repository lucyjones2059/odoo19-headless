# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class SimpleTask(models.Model):
    _name = "simple.task"
    _description = "Simple Task"
    _order = "id desc"

    name = fields.Char(required=True)
    description = fields.Text()
    priority = fields.Selection(
        [("low", "Low"), ("normal", "Normal"), ("high", "High")],
        required=True,
        default="normal",
    )
    done = fields.Boolean(default=False)
    deadline = fields.Date()
    user_id = fields.Many2one(
        "res.users", string="Assignee", default=lambda self: self.env.user)
    active = fields.Boolean(default=True)
    # Added for theme testing: relations, kanban/calendar, measures.
    project_id = fields.Many2one(
        "simple.project", string="Project", ondelete="set null", index=True)
    tag_ids = fields.Many2many("simple.tag", string="Tags")
    line_ids = fields.One2many("simple.task.line", "task_id", string="Lines")
    kanban_state = fields.Selection(
        [("normal", "Normal"), ("blocked", "Blocked"), ("done", "Done")],
        string="Kanban State",
        required=True,
        default="normal",
    )
    planned_start = fields.Datetime(string="Planned Start")
    planned_end = fields.Datetime(string="Planned End")
    estimate = fields.Float(string="Estimate (hours)")
    color = fields.Integer(string="Color Index", default=0)
    # Binary examples for browser checklist (#10): image widget + attachment download.
    photo = fields.Binary(string="Photo", attachment=True)
    document = fields.Binary(string="Document", attachment=True)
    document_filename = fields.Char(string="Document Filename")
