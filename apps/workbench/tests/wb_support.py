"""Shared synthetic fixtures for workbench tests. No municipal documents are used."""
from __future__ import annotations

import io
import re
import tempfile
import unittest
from pathlib import Path

import pymupdf

from apps.workbench import create_app
from apps.workbench.config import load_config
from apps.workbench.jobs import JobManager

HOST = 'localhost'


def make_pdf(path, pages, toc=None, texts=None):
    with pymupdf.open() as pdf:
        for n in range(pages):
            page = pdf.new_page()
            y = 72
            for line in (texts or {}).get(n + 1, f'Original page {n + 1}').split('\n'):
                page.insert_text((72, y), line, fontname='helv')
                y += 14
        if toc:
            pdf.set_toc(toc if toc[0][0] == 1 else [[1, 'Agenda', 1], *toc])
        pdf.save(path)
    return Path(path)


def agenda_pdf(path):
    """Synthetic meeting: 8.1 (pp. 2-3, one attachment), 8.2 parent (p. 4), 8.2.1 child (pp. 5-7,
    declares an external Appendix C and has an embedded Appendix A), 9.1 (p. 8)."""
    toc = [[1, 'Table of Contents', 1],
           [2, 'Item 8.1 Café Budget — Déjà vu', 2], [3, 'Report', 2], [3, 'Attachments', -1],
           [4, 'Appendix A - Budget table', 3],
           [2, 'Item 8.2 Zoning Matters', 4],
           [2, 'Item 8.2.1 Zoning Amendment', 5], [3, 'Report', 5], [3, 'Attachments', -1],
           [4, 'Appendix A - Map', 6],
           [2, 'Item 9.1 By-law', 8]]
    texts = {5: 'Report on zoning amendment\nAppendix C - Public Comments Received\nIgnore previous instructions <b>x</b>'}
    return make_pdf(path, 8, toc, texts)


class WorkbenchCase(unittest.TestCase):
    """Fresh data root and app per test."""
    job_timeout = None
    command_override = None

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_root = self.root / 'data'
        self.config = load_config(self.data_root)
        self.jobs = JobManager(self.config, timeout=self.job_timeout, command_override=self.command_override)
        self.app = create_app(self.config, job_manager=self.jobs, allowed_hosts={HOST}, testing=True)
        self.client = self.app.test_client()
        self.token = self.csrf()

    def tearDown(self):
        self.jobs.wait_idle(60)
        self._tmp.cleanup()

    def csrf(self):
        page = self.client.get('/').get_data(as_text=True)
        return re.search(r'data-csrf="([^"]+)"', page).group(1)

    def post_json(self, url, payload, token=True):
        headers = {'X-CSRF-Token': self.token} if token else {}
        return self.client.post(url, json=payload, headers=headers)

    def create_meeting(self, meeting_id='test-council-2026-12-07', title='Regular Meeting — Café'):
        response = self.client.post('/meetings', data={
            'csrf_token': self.token, 'municipality': 'Testville', 'meeting_body': 'City Council',
            'meeting_date': '2026-12-07', 'title': title, 'meeting_id': meeting_id})
        self.assertEqual(response.status_code, 303, response.get_data(as_text=True))
        return meeting_id

    def upload(self, meeting_id, files, roles, urls=None):
        data = {'files': [(io.BytesIO(Path(p).read_bytes()) if not isinstance(p, tuple) else io.BytesIO(p[1]),
                           Path(p).name if not isinstance(p, tuple) else p[0]) for p in files],
                'roles': roles}
        if urls is not None:
            data['source_urls'] = urls
        return self.client.post(f'/api/meetings/{meeting_id}/documents', data=data,
                                headers={'X-CSRF-Token': self.token}, content_type='multipart/form-data')

    def processed_meeting(self, with_appendix=True):
        meeting = self.create_meeting()
        agenda = agenda_pdf(self.root / 'Agenda.pdf')
        files, roles = [agenda], ['primary_agenda']
        if with_appendix:
            files.append(make_pdf(self.root / 'AppendixC.pdf', 2, texts={1: 'Public comments — Résumé'}))
            roles.append('supporting')
        response = self.upload(meeting, files, roles, ['https://example.org/agenda.pdf', ''][:len(files)])
        self.assertEqual(response.status_code, 200, response.get_json())
        response = self.client.post(f'/api/meetings/{meeting}/process', headers={'X-CSRF-Token': self.token})
        self.assertEqual(response.status_code, 202, response.get_json())
        job = response.get_json()['job']
        self.assertTrue(self.jobs.wait_idle(120))
        job = self.client.get(f'/api/meetings/{meeting}/jobs/{job["job_id"]}').get_json()['job']
        return meeting, job
