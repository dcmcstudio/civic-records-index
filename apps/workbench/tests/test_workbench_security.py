"""Local-request protections, CSRF, headers and launch configuration."""
import inspect
import unittest
from pathlib import Path

from apps.workbench import __main__ as launcher
from apps.workbench import config as config_module
from apps.workbench.config import HOST, load_config
from wb_support import WorkbenchCase

REPO = Path(__file__).resolve().parents[3]


class LocalRequestTests(WorkbenchCase):
    def test_non_loopback_client_refused(self):
        response = self.client.get('/', environ_base={'REMOTE_ADDR': '192.168.1.20'})
        self.assertEqual(response.status_code, 403)
        response = self.client.get('/api/meetings', environ_base={'REMOTE_ADDR': '10.0.0.5'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get('/', environ_base={'REMOTE_ADDR': '::1'}).status_code, 200)

    def test_unexpected_host_header_refused(self):
        for host in ('evil.example', 'localhost.evil.example', '127.0.0.1.nip.io', '0.0.0.0'):
            with self.subTest(host=host):
                self.assertEqual(self.client.get('/', headers={'Host': host}).status_code, 403)

    def test_default_allowed_hosts_are_loopback_with_port(self):
        from apps.workbench.security import allowed_hosts
        self.assertEqual(allowed_hosts(8765), {'127.0.0.1:8765', 'localhost:8765'})

    def test_csrf_required_for_state_changes(self):
        form = {'municipality': 'T', 'meeting_body': 'B', 'meeting_date': '2026-01-02', 'title': 'T'}
        self.assertEqual(self.client.post('/meetings', data=form).status_code, 403)
        self.assertEqual(self.client.post('/meetings', data={**form, 'csrf_token': 'forged'}).status_code, 403)
        response = self.client.post('/api/meetings/x/process', headers={'X-CSRF-Token': 'wrong'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.get_json()['ok'], False)
        self.assertEqual(self.client.post('/meetings', data={**form, 'csrf_token': self.token}).status_code, 303)

    def test_cross_origin_refused_even_with_token(self):
        form = {'municipality': 'T', 'meeting_body': 'B', 'meeting_date': '2026-01-02', 'title': 'T',
                'csrf_token': self.token}
        for headers in ({'Origin': 'http://evil.example'}, {'Origin': 'null'},
                        {'Referer': 'http://evil.example/page'}, {'Sec-Fetch-Site': 'cross-site'}):
            with self.subTest(headers=headers):
                self.assertEqual(self.client.post('/meetings', data=form, headers=headers).status_code, 403)
        self.assertEqual(list(self.config.meetings_root.iterdir()), [])
        ok = self.client.post('/meetings', data=form, headers={'Origin': 'http://localhost'})
        self.assertEqual(ok.status_code, 303)

    def test_token_bound_to_session(self):
        other = self.app.test_client()
        other.get('/')
        form = {'municipality': 'T', 'meeting_body': 'B', 'meeting_date': '2026-01-02', 'title': 'T',
                'csrf_token': self.token}
        self.assertEqual(other.post('/meetings', data=form).status_code, 403)

    def test_security_headers(self):
        response = self.app.test_client().get('/')  # fresh client: the session cookie is issued now
        csp = response.headers['Content-Security-Policy']
        for directive in ("default-src 'none'", "script-src 'self'", "frame-ancestors 'none'", "object-src 'none'"):
            self.assertIn(directive, csp)
        self.assertNotIn('unsafe-inline', csp)
        self.assertEqual(response.headers['X-Frame-Options'], 'DENY')
        # Regression (found in the live smoke test): with 'no-referrer' browsers send `Origin: null`
        # on same-origin form posts, which the origin check rejects.
        self.assertEqual(response.headers['Referrer-Policy'], 'same-origin')
        self.assertIn('content="same-origin"', response.get_data(as_text=True))
        self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
        cookie = response.headers.get('Set-Cookie', '')
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Strict', cookie)
        self.assertEqual(self.client.get('/api/meetings').headers['Cache-Control'], 'no-store')

    def test_no_external_assets_or_inline_scripts(self):
        html = self.client.get('/').get_data(as_text=True)
        self.assertNotIn('http://', html.replace('http://localhost', ''))
        self.assertNotIn('https://', html)
        templates = (REPO / 'apps' / 'workbench' / 'templates').glob('*.html')
        for template in templates:
            text = template.read_text(encoding='utf-8')
            self.assertNotRegex(text, r'<script(?![^>]*\bsrc=)', template.name)
            self.assertNotIn(' on' + 'click=', text)
        js = (REPO / 'apps' / 'workbench' / 'static' / 'meeting.js').read_text(encoding='utf-8')
        self.assertNotIn('innerHTML', js)
        self.assertNotIn('insertAdjacentHTML', js)
        self.assertNotIn('eval(', js)


class LaunchConfigurationTests(unittest.TestCase):
    def test_binds_loopback_only_without_debug(self):
        self.assertEqual(HOST, '127.0.0.1')
        source = inspect.getsource(launcher.main)
        self.assertIn('run_simple(HOST', source)
        self.assertIn('use_debugger=False', source)
        self.assertIn('use_reloader=False', source)
        self.assertNotIn('0.0.0.0', source)

    def test_host_not_configurable_and_bounds_enforced(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                load_config(tmp, host='0.0.0.0')
            with self.assertRaises(ValueError):
                load_config(tmp, max_file_mb=100000)
            with self.assertRaises(ValueError):
                load_config(tmp, debug=True)
            cfg = load_config(tmp, port=9000)
            self.assertEqual(cfg.port, 9000)
            (Path(tmp) / 'Workbench').mkdir()
            (Path(tmp) / 'Workbench' / 'config.json').write_text('{"processing_timeout_seconds": 1200}', encoding='utf-8')
            self.assertEqual(load_config(tmp).processing_timeout_seconds, 1200)

    def test_flask_debug_refused(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {'FLASK_DEBUG': '1'}):
            self.assertEqual(launcher.main(['--data-root', 'unused']), 2)

    def test_app_debug_disabled(self):
        import tempfile
        from apps.workbench import create_app
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(load_config(tmp))
            self.assertFalse(app.debug)
            self.assertEqual(app.config['ALLOWED_HOSTS'], {'127.0.0.1:8765', 'localhost:8765'})

    def test_default_data_root(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(config_module.DATA_ENV, None)
            if os.name == 'nt':
                self.assertEqual(config_module.default_data_root(), Path('C:/CivicRecords'))


if __name__ == '__main__':
    unittest.main()
