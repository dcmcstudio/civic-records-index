"""Local-only request protections for the workbench.

- Only loopback clients are served (127.0.0.1 / ::1).
- The Host header must name the loopback address and the configured port (DNS-rebinding defence).
- State-changing requests need a per-session CSRF token (header X-CSRF-Token or form field
  csrf_token), and are refused when Origin/Referer name another origin or Sec-Fetch-Site says
  cross-site.
- Responses carry a strict Content-Security-Policy (no inline or external scripts, no frames,
  no external connections) and no-store caching for API responses.
"""
from __future__ import annotations

import hmac
import secrets
from urllib.parse import urlsplit

from flask import abort, request, session

LOOPBACK = {'127.0.0.1', '::1', '::ffff:127.0.0.1'}
UNSAFE_METHODS = {'POST', 'PUT', 'PATCH', 'DELETE'}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
       "font-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'")


def allowed_hosts(port):
    return {f'127.0.0.1:{port}', f'localhost:{port}'}


def csrf_token():
    token = session.get('csrf_token')
    if not token:
        token = session['csrf_token'] = secrets.token_urlsafe(32)
    return token


def _origin_allowed(value, hosts):
    parts = urlsplit(value)
    return parts.scheme == 'http' and parts.netloc in hosts


def install(app):
    hosts = app.config['ALLOWED_HOSTS']

    @app.before_request
    def local_only():
        if request.remote_addr not in LOOPBACK:
            abort(403, description='The workbench only serves this computer.')
        if request.host not in hosts:
            abort(403, description='Unexpected Host header.')
        if request.headers.get('Sec-Fetch-Site') == 'cross-site':
            abort(403, description='Cross-site requests are refused.')
        if request.method in UNSAFE_METHODS:
            origin = request.headers.get('Origin')
            referer = request.headers.get('Referer')
            if origin is not None and not _origin_allowed(origin, hosts):
                abort(403, description='Cross-origin request refused.')
            if origin is None and referer is not None and not _origin_allowed(referer, hosts):
                abort(403, description='Cross-origin request refused.')
            expected = session.get('csrf_token')
            supplied = request.headers.get('X-CSRF-Token') or request.form.get('csrf_token')
            if not expected or not supplied or not hmac.compare_digest(expected, supplied):
                abort(403, description='Missing or invalid CSRF token. Reload the page and try again.')

    @app.after_request
    def headers(response):
        response.headers['Content-Security-Policy'] = CSP
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'same-origin'  # no-referrer makes browsers send Origin: null on form posts
        response.headers['Cross-Origin-Opener-Policy'] = 'same-origin'
        response.headers['Cross-Origin-Resource-Policy'] = 'same-origin'
        response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=(), payment=()'
        if request.path.startswith('/api/') or request.path.startswith('/preview/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    app.jinja_env.globals['csrf_token'] = csrf_token
