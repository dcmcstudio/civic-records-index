"""Civic Records Index — local research workbench (Flask, loopback only).

Create the app with create_app(config); run it with `python -m apps.workbench` (see
docs/WORKBENCH_OPERATOR_GUIDE.md). PDF parsing never happens in the Flask process: processing runs
tools.item_packages and previews run apps.workbench.pdf_worker as separate subprocesses.
"""
from __future__ import annotations

import secrets

from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException

from apps.workbench.config import WorkbenchConfig, check_data_root, load_config
from apps.workbench.jobs import JobManager
from apps.workbench.storage import WorkbenchError

UPLOAD_OVERHEAD = 4 * 2 ** 20


def create_app(config: WorkbenchConfig | None = None, *, job_manager: JobManager | None = None,
               allowed_hosts=None, testing=False):
    from apps.workbench import security, views

    config = config or load_config()
    check_data_root(config.data_root, config.repo_root)  # also for configs built without load_config
    app = Flask(__name__, static_folder='static', template_folder='templates')
    app.config.update(
        SECRET_KEY=secrets.token_bytes(32),  # per process: sessions/CSRF tokens end when the workbench stops
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Strict',
        SESSION_COOKIE_NAME='crw_session',
        MAX_CONTENT_LENGTH=config.max_total_bytes + UPLOAD_OVERHEAD,
        MAX_FORM_MEMORY_SIZE=2 * 2 ** 20,
        MAX_FORM_PARTS=200,
        TEMPLATES_AUTO_RELOAD=False,
        TESTING=testing,
        ALLOWED_HOSTS=set(allowed_hosts or security.allowed_hosts(config.port)),
        WORKBENCH=config,
    )
    app.debug = False
    app.json.ensure_ascii = False
    config.meetings_root.mkdir(parents=True, exist_ok=True)
    jobs = job_manager or JobManager(config)
    jobs.recover()
    app.extensions['workbench_jobs'] = jobs
    security.install(app)
    app.register_blueprint(views.bp)

    @app.errorhandler(WorkbenchError)
    def workbench_error(exc):
        return jsonify(ok=False, error=exc.to_dict()), exc.status

    @app.errorhandler(HTTPException)
    def http_error(exc):
        if request.path.startswith('/api/') or request.method != 'GET':
            return jsonify(ok=False, error={'code': exc.name.lower().replace(' ', '_'),
                                            'message': exc.description or exc.name}), exc.code
        return exc

    return app
