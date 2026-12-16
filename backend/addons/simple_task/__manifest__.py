{
    "name": "Simple Task",
    "version": "19.0.3.0.0",
    "summary": "Demo CRUD models/views for MuK theme testing",
    "category": "Hidden/Tools",
    "depends": ["base", "web"],
    "data": [
        "security/ir.model.access.csv",
        "views/simple_task_views.xml",
        "report/simple_task_report.xml",
        "data/demo_data.xml",
    ],
    "installable": True,
    "auto_install": False,
    "application": True,
    "license": "LGPL-3",
}
