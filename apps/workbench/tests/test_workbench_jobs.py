"""Processing subprocess construction, job states, timeout/error handling and overwrite prevention."""
import json
import os
import sys
import time
import unittest
from pathlib import Path

from apps.workbench import storage
from apps.workbench.jobs import JobManager, classify
from apps.workbench.storage import WorkbenchError
from apps.workbench.subprocesses import child_env, popen_kwargs, processor_command, worker_command
from wb_support import WorkbenchCase, agenda_pdf, make_pdf


class CommandConstructionTests(WorkbenchCase):
    def test_processor_argv_is_explicit_list(self):
        agenda = Path('C:/Data/My Meeting/Agenda & Notes.pdf')
        support = [Path('C:/Data/My Meeting/Appendix C.pdf')]
        argv = processor_command(self.config, agenda, support, Path('C:/out/run-1'), meeting_id='m-1',
                                 source_url='https://example.org/a.pdf?x=1&y=2',
                                 supporting_urls={'Appendix C.pdf': 'https://example.org/c.pdf', 'Other.pdf': None})
        self.assertIsInstance(argv, list)
        self.assertTrue(all(isinstance(a, str) for a in argv))
        self.assertEqual(argv[:4], [sys.executable, '-m', 'tools.item_packages', str(agenda)])
        self.assertEqual(argv[4], str(support[0]))  # spaces/ampersands stay inside one argument
        for flag, value in (('--output', str(Path('C:/out/run-1'))), ('--meeting-id', 'm-1'),
                            ('--max-file-mb', str(self.config.max_file_mb)),
                            ('--max-total-mb', str(self.config.max_total_mb)),
                            ('--max-pages', str(self.config.max_pages_per_file)),
                            ('--max-total-pages', str(self.config.max_total_pages)),
                            ('--source-url', 'https://example.org/a.pdf?x=1&y=2')):
            self.assertEqual(argv[argv.index(flag) + 1], value)
        self.assertIn('--progress', argv)
        self.assertEqual(argv.count('--supporting-url'), 1)
        self.assertEqual(argv[argv.index('--supporting-url') + 1], 'Appendix C.pdf=https://example.org/c.pdf')

    def test_popen_settings_never_use_shell(self):
        kwargs = popen_kwargs(self.config)
        self.assertIs(kwargs['shell'], False)
        self.assertEqual(kwargs['cwd'], str(self.config.repo_root))
        env = child_env()
        self.assertEqual(env['PYTHONUTF8'], '1')
        self.assertNotIn('PYTHONPATH', env)
        argv = worker_command(self.config, 'render', Path('x y.pdf'), 'ab', page=3, width=800, output=Path('o.png'))
        self.assertEqual(argv[2:4], ['apps.workbench.pdf_worker', 'render'])
        self.assertEqual(argv[argv.index('--page') + 1], '3')

    def test_classify(self):
        self.assertEqual(classify(0, {'ok': True, 'skipped': 0}, False)[0], 'completed')
        self.assertEqual(classify(0, {'ok': True, 'skipped': 2}, False)[0], 'partial')
        self.assertEqual(classify(3, {'ok': False, 'failed': 1}, False)[0], 'partial')
        status, error = classify(2, {'ok': False, 'error': {'code': 'encrypted_pdf', 'message': 'm'}}, False)
        self.assertEqual((status, error['code']), ('failed', 'encrypted_pdf'))
        self.assertEqual(classify(None, None, True)[0], 'timed_out')
        self.assertEqual(classify(1, None, False)[1]['code'], 'processor_crashed')
        self.assertEqual(classify(0, None, False)[1]['code'], 'invalid_processor_output')


class RealProcessingTests(WorkbenchCase):
    def test_end_to_end_job_and_reopen_without_reprocessing(self):
        meeting, job = self.processed_meeting()
        self.assertEqual(job['status'], 'completed', job)
        self.assertEqual(job['stats']['items_exported'], 4)
        self.assertEqual(job['stats']['embedded_attachments'], 2)
        self.assertEqual(job['stats']['external_candidates'], 1)
        self.assertGreater(job['events'], 3)
        self.assertNotIn('shell', json.dumps(job['argv']))
        runs = storage.list_runs(self.config, meeting)
        self.assertEqual(len(runs), 1)
        run_dir = self.config.meetings_root / meeting / 'runs' / runs[0]['run_id']
        mtimes = {p: p.stat().st_mtime_ns for p in run_dir.rglob('*')}
        from apps.workbench import create_app
        client = create_app(self.config, allowed_hosts={'localhost'}, testing=True).test_client()
        data = client.get(f'/api/meetings/{meeting}').get_json()
        self.assertEqual(data['run_id'], runs[0]['run_id'])
        self.assertEqual({p: p.stat().st_mtime_ns for p in run_dir.rglob('*')}, mtimes)
        self.assertEqual(len(storage.list_runs(self.config, meeting)), 1)

    def test_second_run_preserves_first(self):
        meeting, first = self.processed_meeting(with_appendix=False)
        first_dir = self.config.meetings_root / meeting / 'runs' / first['run_id']
        before = {p.relative_to(first_dir): p.read_bytes() for p in first_dir.rglob('*') if p.is_file()}
        self.jobs.start(meeting)
        self.jobs.wait_idle(120)
        runs = storage.list_runs(self.config, meeting)
        self.assertEqual(len(runs), 2)
        after = {p.relative_to(first_dir): p.read_bytes() for p in first_dir.rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_processing_requires_primary_agenda(self):
        meeting = self.create_meeting()
        self.upload(meeting, [make_pdf(self.root / 'AppendixC.pdf', 1)], ['supporting'])
        response = self.client.post(f'/api/meetings/{meeting}/process', headers={'X-CSRF-Token': self.token})
        self.assertEqual(response.get_json()['error']['code'], 'primary_agenda_required')

    def test_processor_error_is_reported(self):
        meeting = self.create_meeting()
        self.upload(meeting, [make_pdf(self.root / 'Agenda.pdf', 2)], ['primary_agenda'])
        # A valid PDF with no item bookmarks still processes; force a fatal processor error instead
        # by tightening the page limit the workbench passes to the processor.
        from dataclasses import replace
        self.jobs.config = replace(self.config, max_pages_per_file=1)
        job = self.jobs.start(meeting)
        self.jobs.wait_idle(120)
        job = self.jobs.get(meeting, job['job_id'])
        self.assertEqual(job['status'], 'failed')
        self.assertEqual(job['error']['code'], 'too_many_pages')
        self.assertFalse(job['run_available'])
        self.assertEqual(list((self.config.meetings_root / meeting / 'runs').iterdir()), [])


class FakeProcessCase(WorkbenchCase):
    def prepare(self):
        meeting = self.create_meeting()
        self.upload(meeting, [make_pdf(self.root / 'Agenda.pdf', 2)], ['primary_agenda'])
        return meeting


class TimeoutTests(FakeProcessCase):
    job_timeout = 2
    command_override = [sys.executable, '-c',
                        'import sys, time; print(\'{"stage": "item", "current": 1, "total": 9}\', file=sys.stderr, flush=True); time.sleep(60)']

    def test_timeout_terminates_job(self):
        meeting = self.prepare()
        started = time.monotonic()
        job = self.jobs.start(meeting)
        with self.assertRaises(WorkbenchError) as ctx:  # one active job at a time
            self.jobs.start(meeting)
        self.assertEqual(ctx.exception.code, 'job_running')
        self.assertTrue(self.jobs.wait_idle(60))
        job = self.jobs.get(meeting, job['job_id'])
        self.assertEqual(job['status'], 'timed_out')
        self.assertEqual(job['error']['code'], 'processing_timeout')
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(job['progress']['stage'], 'item')
        self.assertIsNone(self.jobs.active())


class InvalidOutputTests(FakeProcessCase):
    command_override = [sys.executable, '-c', 'import sys; print("not json"); print("Traceback: boom", file=sys.stderr); sys.exit(1)']

    def test_crash_and_invalid_stdout(self):
        meeting = self.prepare()
        job = self.jobs.start(meeting)
        self.jobs.wait_idle(60)
        job = self.jobs.get(meeting, job['job_id'])
        self.assertEqual((job['status'], job['error']['code']), ('failed', 'processor_crashed'))
        self.assertIn('Traceback: boom', job['stderr_tail'])


class ClaimedSuccessWithoutOutputTests(FakeProcessCase):
    command_override = [sys.executable, '-c', 'print(\'{"ok": true, "skipped": 0}\')']

    def test_missing_manifest_is_failure(self):
        meeting = self.prepare()
        job = self.jobs.start(meeting)
        self.jobs.wait_idle(60)
        self.assertEqual(self.jobs.get(meeting, job['job_id'])['error']['code'], 'missing_output')


class RecoveryTests(WorkbenchCase):
    def test_interrupted_job_marked_and_staging_removed(self):
        meeting = self.create_meeting()
        folder = self.config.meetings_root / meeting
        job_id, run_id = 'job-20260101T000000Z-abcdef', 'run-20260101T000000Z-abcdef'
        staging = folder / 'runs' / f'.{run_id}.staging-xyz'
        staging.mkdir()
        (staging / 'partial.json').write_text('{}', encoding='utf-8')
        (folder / 'jobs' / f'{job_id}.json').write_text(json.dumps({'job_id': job_id, 'meeting_id': meeting,
                                                                    'run_id': run_id, 'status': 'running'}),
                                                        encoding='utf-8')
        self.assertEqual(JobManager(self.config).recover(), 1)
        job = json.loads((folder / 'jobs' / f'{job_id}.json').read_text(encoding='utf-8'))
        self.assertEqual(job['status'], 'interrupted')
        self.assertFalse(staging.exists())


if __name__ == '__main__':
    unittest.main()
