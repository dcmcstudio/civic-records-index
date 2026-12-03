"""Meeting creation/reopening, document ingestion validation, filesystem safety and UTF-8 display."""
import hashlib
import json
import os
import stat
import unittest
from pathlib import Path

from apps.workbench import storage
from apps.workbench.storage import WorkbenchError, resolve_within
from wb_support import WorkbenchCase, agenda_pdf, make_pdf


class MeetingTests(WorkbenchCase):
    def test_create_list_and_reopen(self):
        meeting = self.create_meeting()
        folder = self.config.meetings_root / meeting
        self.assertTrue((folder / 'meeting.json').is_file())
        for sub in ('sources', 'runs', 'jobs', 'exports', 'cache'):
            self.assertTrue((folder / sub).is_dir())
        listed = self.client.get('/api/meetings').get_json()['meetings']
        self.assertEqual([m['meeting_id'] for m in listed], [meeting])
        # Reopen with a brand-new app instance (simulates restarting the workbench).
        from apps.workbench import create_app
        client = create_app(self.config, allowed_hosts={'localhost'}, testing=True).test_client()
        data = client.get(f'/api/meetings/{meeting}').get_json()
        self.assertEqual(data['meeting']['municipality'], 'Testville')
        self.assertEqual(data['runs'], [])
        self.assertEqual(client.get(f'/meetings/{meeting}').status_code, 200)

    def test_generated_identifier_and_duplicates(self):
        response = self.client.post('/meetings', data={'csrf_token': self.token, 'municipality': 'City of Windsor',
                                                       'meeting_body': 'City Council', 'meeting_date': '2026-12-07',
                                                       'title': 'Regular'})
        self.assertEqual(response.headers['Location'], '/meetings/city-of-windsor-city-council-2026-12-07')
        again = self.client.post('/meetings', data={'csrf_token': self.token, 'municipality': 'City of Windsor',
                                                    'meeting_body': 'City Council', 'meeting_date': '2026-12-07',
                                                    'title': 'Other'})
        self.assertEqual(again.status_code, 409)
        meeting = json.loads((self.config.meetings_root / 'city-of-windsor-city-council-2026-12-07' / 'meeting.json')
                             .read_text(encoding='utf-8'))
        self.assertEqual(meeting['title'], 'Regular')  # never rewritten

    def test_invalid_meeting_fields(self):
        cases = [{'meeting_date': '2026-13-40'}, {'meeting_id': '../evil'}, {'meeting_id': 'CON'},
                 {'meeting_id': 'Upper'}, {'title': ''}, {'title': 'x' * 301}, {'municipality': 'bad\x07'}]
        for change in cases:
            form = {'csrf_token': self.token, 'municipality': 'T', 'meeting_body': 'B', 'meeting_date': '2026-01-02',
                    'title': 'T', **change}
            with self.subTest(change=change):
                self.assertEqual(self.client.post('/meetings', data=form).status_code, 400)
        self.assertEqual(list(self.config.meetings_root.iterdir()), [])

    def test_unknown_meeting_and_traversal_routes(self):
        for path in ('/api/meetings/nope', '/api/meetings/..%2F..%2Fwindows', '/meetings/..',
                     '/api/meetings/a%5C..%5Cb'):
            with self.subTest(path=path):
                self.assertIn(self.client.get(path).status_code, (400, 404))


class IngestionTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.meeting = self.create_meeting()
        self.agenda = agenda_pdf(self.root / 'Agenda.pdf')
        self.appendix = make_pdf(self.root / 'AppendixC.pdf', 2)

    def docs(self):
        return storage.load_sources(self.config, self.meeting)

    def test_multi_file_upload_preserves_bytes_and_metadata(self):
        response = self.upload(self.meeting, [self.agenda, self.appendix], ['primary_agenda', 'supporting'],
                               ['https://example.org/a.pdf', ''])
        self.assertEqual(response.status_code, 200, response.get_json())
        docs = {d['filename']: d for d in self.docs()}
        self.assertEqual(docs['Agenda.pdf']['role'], 'primary_agenda')
        self.assertEqual(docs['Agenda.pdf']['source_url'], 'https://example.org/a.pdf')
        self.assertIsNone(docs['AppendixC.pdf']['source_url'])
        self.assertEqual(docs['Agenda.pdf']['pages'], 8)  # validated in a worker subprocess
        for name, original in (('Agenda.pdf', self.agenda), ('AppendixC.pdf', self.appendix)):
            stored = self.config.meetings_root / self.meeting / 'sources' / name
            self.assertEqual(stored.read_bytes(), original.read_bytes())
            self.assertEqual(docs[name]['sha256'], hashlib.sha256(original.read_bytes()).hexdigest())
            self.assertFalse(os.stat(stored).st_mode & stat.S_IWUSR)
        self.assertEqual([p.name for p in (self.config.meetings_root / self.meeting / 'sources').iterdir()
                          if p.name.startswith('.')], [])

    def assertRejected(self, response, code, status=None):
        body = response.get_json()
        self.assertFalse(body['ok'], body)
        self.assertEqual(body['error']['code'], code, body)
        if status:
            self.assertEqual(response.status_code, status)
        self.assertEqual(self.docs(), [])
        self.assertEqual(list((self.config.meetings_root / self.meeting / 'sources').iterdir()), [])

    def test_rejects_non_pdf_content_and_extension(self):
        self.assertRejected(self.upload(self.meeting, [('Agenda.pdf', b'<html>no</html>')], ['primary_agenda']),
                            'not_a_pdf')
        self.assertRejected(self.upload(self.meeting, [('Agenda.txt', self.agenda.read_bytes())], ['primary_agenda']),
                            'invalid_filename')
        self.assertRejected(self.upload(self.meeting, [('Empty.pdf', b'')], ['supporting']), 'empty_file')

    def test_rejects_malformed_and_encrypted_pdf_via_worker(self):
        self.assertRejected(self.upload(self.meeting, [('Bad.pdf', b'%PDF-1.7\ngarbage\n%%EOF')], ['supporting']),
                            'malformed_pdf')
        import pymupdf
        enc = self.root / 'Locked.pdf'
        with pymupdf.open() as pdf:
            pdf.new_page()
            pdf.save(enc, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw='owner', user_pw='')
        self.assertRejected(self.upload(self.meeting, [enc], ['supporting']), 'encrypted_pdf')

    def test_rejects_unsafe_filenames(self):
        bad = ('../Agenda.pdf', 'CON.pdf', 'a\\b.pdf', 'a/b.pdf', 'x:y.pdf', '.hidden.pdf', 'a..pdf', 'name.pdf.exe',
               'C:\\Windows\\x.pdf', 'nul.pdf', 'tab\there.pdf', 'x' * 130 + '.pdf')
        for name in bad:
            with self.subTest(name=name), self.assertRaises(WorkbenchError):
                storage.validate_source_filename(name)
        # Over HTTP (Werkzeug's multipart parser already drops backslashes from quoted filenames).
        for name in ('../Agenda.pdf', 'CON.pdf', 'x:y.pdf', '.hidden.pdf', 'name.pdf.exe'):
            with self.subTest(upload=name):
                response = self.upload(self.meeting, [(name, self.agenda.read_bytes())], ['supporting'])
                self.assertEqual(response.get_json()['ok'], False)
        self.assertEqual(self.docs(), [])
        for name in ('Agenda.pdf', 'Appendix C - Map (Rev 2).PDF', "Council's Report & Notes.pdf"):
            self.assertEqual(storage.validate_source_filename(name), name)

    def test_size_count_and_aggregate_limits(self):
        from dataclasses import replace
        small = replace(self.config, max_file_mb=1, max_total_mb=1, max_files=2)
        big = b'%PDF-1.7\n' + b'0' * (2 ** 20)
        with self.assertRaises(WorkbenchError) as ctx:
            storage.ingest_documents(small, self.meeting, [{'filename': 'Big.pdf', 'stream': __import__('io').BytesIO(big),
                                                            'role': 'supporting'}])
        self.assertEqual(ctx.exception.code, 'file_too_large')
        half = b'%PDF-1.7\n' + b'0' * (600 * 1024)
        uploads = [{'filename': f'P{n}.pdf', 'stream': __import__('io').BytesIO(half), 'role': 'supporting'}
                   for n in range(2)]
        with self.assertRaises(WorkbenchError) as ctx:
            storage.ingest_documents(small, self.meeting, uploads)
        self.assertEqual(ctx.exception.code, 'total_size_exceeded')
        uploads = [{'filename': f'P{n}.pdf', 'stream': __import__('io').BytesIO(b'%PDF-1.7'), 'role': 'supporting'}
                   for n in range(3)]
        with self.assertRaises(WorkbenchError) as ctx:
            storage.ingest_documents(small, self.meeting, uploads)
        self.assertEqual(ctx.exception.code, 'too_many_files')
        self.assertEqual(self.docs(), [])

    def test_roles_duplicates_and_urls(self):
        self.assertRejected(self.upload(self.meeting, [self.agenda, ('Agenda2.pdf', self.appendix.read_bytes())],
                                        ['primary_agenda', 'primary_agenda']), 'duplicate_role')
        self.assertRejected(self.upload(self.meeting, [self.agenda], ['bogus']), 'invalid_role')
        self.assertRejected(self.upload(self.meeting, [self.agenda], ['primary_agenda'], ['javascript:alert(1)']),
                            'invalid_source_url')
        self.assertRejected(self.upload(self.meeting, [self.agenda, ('agenda.PDF', self.appendix.read_bytes())],
                                        ['primary_agenda', 'supporting']), 'duplicate_filename')
        self.assertRejected(self.upload(self.meeting, [self.agenda, ('Copy.pdf', self.agenda.read_bytes())],
                                        ['primary_agenda', 'supporting']), 'duplicate_content')
        ok = self.upload(self.meeting, [self.agenda], ['primary_agenda'])
        self.assertTrue(ok.get_json()['ok'])
        again = self.upload(self.meeting, [('AGENDA.pdf', self.appendix.read_bytes())], ['supporting'])
        self.assertEqual(again.get_json()['error']['code'], 'duplicate_filename')

    def test_consolidated_agenda_retained_but_not_processed(self):
        consolidated = make_pdf(self.root / 'Consolidated Agenda.pdf', 3)
        self.upload(self.meeting, [self.agenda, consolidated], ['primary_agenda', 'consolidated_agenda'])
        job = self.jobs.start(self.meeting)
        self.assertNotIn(str(consolidated.name), ' '.join(job['argv']))
        self.assertEqual(job['excluded_documents'][0]['role'], 'consolidated_agenda')
        self.jobs.wait_idle(120)

    def test_update_document_metadata_only(self):
        self.upload(self.meeting, [self.agenda, self.appendix], ['primary_agenda', 'supporting'])
        before = (self.config.meetings_root / self.meeting / 'sources' / 'AppendixC.pdf').read_bytes()
        response = self.post_json(f'/api/meetings/{self.meeting}/documents/AppendixC.pdf',
                                  {'source_url': 'https://example.org/c.pdf'})
        self.assertEqual(response.get_json()['document']['source_url'], 'https://example.org/c.pdf')
        response = self.post_json(f'/api/meetings/{self.meeting}/documents/AppendixC.pdf', {'role': 'primary_agenda'})
        self.assertEqual(response.get_json()['error']['code'], 'duplicate_role')
        self.assertEqual((self.config.meetings_root / self.meeting / 'sources' / 'AppendixC.pdf').read_bytes(), before)


class FilesystemSafetyTests(WorkbenchCase):
    def test_resolve_within_rejects_traversal_and_links(self):
        base = self.root / 'base'
        (base / 'inside').mkdir(parents=True)
        self.assertEqual(resolve_within(base, 'inside'), (base / 'inside').resolve())
        for bad in ('..', '../x', 'a/b', 'a\\b', 'C:', 'C:\\x', '', 'NUL', 'x\x00y'):
            with self.subTest(bad=bad), self.assertRaises(WorkbenchError):
                resolve_within(base, bad)
        outside = self.root / 'outside'
        outside.mkdir()
        try:
            os.symlink(outside, base / 'link', target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks not permitted for this account')
        with self.assertRaises(WorkbenchError):
            resolve_within(base, 'link', 'file.txt')

    def test_preview_and_text_routes_confined_to_meeting(self):
        meeting = self.create_meeting()
        secret = self.config.workbench_root / 'secret.pdf'
        make_pdf(secret, 1)
        for path in (f'/preview/{meeting}/..%2Fsecret.pdf/1.png', f'/preview/{meeting}/secret.pdf/1.png',
                     f'/api/meetings/{meeting}/documents/..%5C..%5Csecret.pdf/text',
                     f'/api/meetings/{meeting}/runs/..%2F..%2Fx/items/8.1',
                     f'/api/meetings/{meeting}/runs/run-20260101T000000Z-abcdef/items/..%2F..'):
            with self.subTest(path=path):
                self.assertIn(self.client.get(path).status_code, (400, 404))

    def test_utf8_display_in_html_and_json(self):
        meeting = self.create_meeting(title='Séance du conseil — Café “Déjà” 日本')
        html = self.client.get(f'/meetings/{meeting}').get_data(as_text=True)
        self.assertIn('Séance du conseil — Café “Déjà” 日本', html)
        self.assertIn('charset="utf-8"', html)
        api = self.client.get(f'/api/meetings/{meeting}')
        self.assertIn('application/json', api.headers['Content-Type'])
        self.assertEqual(api.get_json()['meeting']['title'], 'Séance du conseil — Café “Déjà” 日本')
        self.assertIn('Café'.encode('utf-8'), api.data)

    def test_html_escapes_untrusted_meeting_fields(self):
        meeting = self.create_meeting(title='<script>alert(1)</script> & "quotes"')
        html = self.client.get(f'/meetings/{meeting}').get_data(as_text=True)
        self.assertNotIn('<script>alert(1)</script>', html)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html)


if __name__ == '__main__':
    unittest.main()
