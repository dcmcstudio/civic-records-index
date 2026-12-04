"""Processing jobs: one tools.item_packages subprocess at a time, with timeout and progress.

Job states: queued -> running -> completed | partial | failed | timed_out (| interrupted when the
workbench stopped while a job was running). Outputs of earlier runs are never touched: each job
writes to a new run folder that the processor itself refuses to overwrite.
"""
from __future__ import annotations

import atexit
import json
import logging
import subprocess
import threading
import time

from apps.workbench import storage
from apps.workbench.storage import WorkbenchError, new_id, read_json, resolve_within, timestamp, write_json_atomic
from apps.workbench.subprocesses import MAX_STDOUT_BYTES, parse_json_stdout, popen_kwargs, processor_command

TERMINAL = ('completed', 'partial', 'failed', 'timed_out', 'interrupted')
MAX_STDERR_LINES = 200
MAX_LINE = 500
KILL_GRACE_SECONDS = 10
log = logging.getLogger('workbench.jobs')


def classify(returncode, result, timed_out):
    """Map a finished processor process to (status, error)."""
    if timed_out:
        return 'timed_out', {'code': 'processing_timeout', 'message': 'Processing exceeded the time limit and was stopped'}
    if result is None:
        return 'failed', {'code': 'processor_crashed' if returncode not in (0, 2, 3) else 'invalid_processor_output',
                          'message': f'Processor ended without a valid result (exit code {returncode})'}
    if returncode == 2 or (not result.get('ok') and 'error' in result):
        error = result.get('error') or {}
        return 'failed', {'code': error.get('code', 'processing_failed'),
                          'message': error.get('message', 'Processing failed'), 'details': error.get('details', {})}
    if returncode == 3:
        return 'partial', {'code': 'items_failed', 'message': f'{result.get("failed", "Some")} item(s) failed extraction'}
    if returncode == 0:
        if result.get('skipped'):
            return 'partial', {'code': 'items_skipped',
                               'message': f'{result["skipped"]} item(s) skipped for ambiguous boundaries (need review)'}
        return 'completed', None
    return 'failed', {'code': 'processor_crashed', 'message': f'Unexpected processor exit code {returncode}'}


class JobManager:
    def __init__(self, config, timeout=None, command_override=None):
        self.config = config
        self.timeout = timeout or config.processing_timeout_seconds
        self.command_override = command_override  # tests only: replaces the processor argv
        self._lock = threading.Lock()
        self._active = None
        self._proc = None
        self._stopping = False
        self._threads = []
        atexit.register(self.shutdown)

    # ------------------------------------------------------------ state
    def _job_path(self, meeting_id, job_id):
        if not storage.JOB_ID.fullmatch(job_id or ''):
            raise WorkbenchError('invalid_job_id', 'Invalid job identifier', 400)
        return resolve_within(storage.meeting_dir(self.config, meeting_id), 'jobs', job_id + '.json')

    def _save(self, job):
        write_json_atomic(self._job_path(job['meeting_id'], job['job_id']), job)

    def get(self, meeting_id, job_id):
        active = self._active
        if active and active['job_id'] == job_id and active['meeting_id'] == meeting_id:
            return dict(active)
        path = self._job_path(meeting_id, job_id)
        if not path.is_file():
            raise WorkbenchError('job_not_found', 'Job not found', 404)
        return read_json(path)

    def active(self):
        return dict(self._active) if self._active else None

    def list(self, meeting_id):
        folder = storage.meeting_dir(self.config, meeting_id) / 'jobs'
        jobs = []
        for path in folder.glob('job-*.json'):
            try:
                jobs.append(read_json(path))
            except (OSError, ValueError, WorkbenchError):
                continue
        active = self._active
        jobs = [active if active and j['job_id'] == active['job_id'] else j for j in jobs]
        return sorted(jobs, key=lambda j: j['job_id'], reverse=True)

    def recover(self):
        """Clean up after a previous workbench process that stopped unexpectedly.

        Jobs left 'running' are marked interrupted and the processor's private staging folder of
        that run is removed. A run folder that the processor finalized before it was stopped is kept
        (and reported as available) because finalized runs are immutable evidence. Upload, export
        and preview temporaries are removed from every meeting workspace. Returns the number of
        interrupted jobs."""
        root = self.config.meetings_root
        if not root.is_dir():
            return 0
        count = 0
        for folder in root.iterdir():
            if (not storage.MEETING_ID.fullmatch(folder.name) or storage._is_link(folder)
                    or not (folder / 'meeting.json').is_file()):
                continue
            removed = storage.cleanup_interrupted(self.config, folder)
            if removed:
                log.info('Removed %d interrupted temporary path(s) in %s', len(removed), folder.name)
            for path in folder.glob('jobs/job-*.json'):
                try:
                    job = read_json(path)
                except (OSError, ValueError, WorkbenchError):
                    continue
                if job.get('status') in TERMINAL:
                    continue
                self._cleanup_staging(folder, job.get('run_id'))
                run_id = job.get('run_id')
                available = bool(run_id and storage.RUN_ID.fullmatch(run_id)
                                 and (folder / 'runs' / run_id / 'manifest.json').is_file())
                job.update(status='interrupted', finished_at=timestamp(), run_available=available,
                           progress=dict(job.get('progress') or {}, stage='interrupted'),
                           error={'code': 'workbench_stopped',
                                  'message': 'The workbench stopped while this job was running'
                                             + ('; the processor had already finalized its run' if available
                                                else '; partial output was removed')})
                write_json_atomic(path, job)
                count += 1
        return count

    def shutdown(self):
        """Stop the active processor child (called when the workbench exits) so no orphan process
        keeps writing to a meeting workspace. The job is recorded as interrupted."""
        proc, job = self._proc, self._active
        if proc is None or proc.poll() is not None:
            return False
        self._stopping = True
        proc.terminate()
        try:
            proc.wait(timeout=KILL_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        for thread in list(self._threads):
            thread.join(timeout=KILL_GRACE_SECONDS)
        return job is not None

    @staticmethod
    def _cleanup_staging(folder, run_id):
        if not run_id or not storage.RUN_ID.fullmatch(run_id):
            return
        for staging in (folder / 'runs').glob(f'.{run_id}.staging-*'):
            if staging.is_dir() and not storage._is_link(staging):
                storage.rmtree(staging)

    # ------------------------------------------------------------ start
    def start(self, meeting_id, agenda=None):
        """Process the primary agenda (default) or, when `agenda` names it, the consolidated agenda
        as another agenda version of the same meeting. Supporting documents are always included."""
        folder = storage.meeting_dir(self.config, meeting_id)
        documents = storage.load_sources(self.config, meeting_id)
        if agenda is None:
            agendas = [d for d in documents if d['role'] == 'primary_agenda']
            if len(agendas) != 1:
                raise WorkbenchError('primary_agenda_required', 'Add exactly one primary agenda before processing', 400)
        else:
            storage.validate_source_filename(agenda)
            agendas = [d for d in documents if d['filename'] == agenda]
            if not agendas:
                raise WorkbenchError('document_not_found', 'Document not found in this meeting', 404)
            if agendas[0]['role'] not in ('primary_agenda', 'consolidated_agenda'):
                raise WorkbenchError('invalid_document_role', 'Only an agenda document can be processed for items', 400)
        supporting = [d for d in documents if d['role'] == 'supporting']
        for doc in agendas + supporting:  # files must still be the bytes that were registered
            path = storage.source_path(self.config, meeting_id, doc['filename'])
            if path.stat().st_size != doc['bytes']:
                raise WorkbenchError('source_changed', f'{doc["filename"]} changed on disk since it was added', 409)
        with self._lock:
            if self._active is not None:
                raise WorkbenchError('job_running', 'Another processing job is running; wait for it to finish', 409,
                                     job_id=self._active['job_id'], meeting_id=self._active['meeting_id'])
            run_id = new_id('run')
            output = resolve_within(folder, 'runs', run_id)
            if output.exists():
                raise WorkbenchError('output_exists', 'Run folder already exists', 409)
            agenda_path = storage.source_path(self.config, meeting_id, agendas[0]['filename'])
            support_paths = [storage.source_path(self.config, meeting_id, d['filename']) for d in supporting]
            argv = processor_command(self.config, agenda_path, support_paths, output, meeting_id=meeting_id,
                                     source_url=agendas[0].get('source_url'),
                                     supporting_urls={d['filename']: d.get('source_url') for d in supporting})
            if self.command_override is not None:
                argv = list(self.command_override)
            job = {'schema': 'civic-records-index/workbench-job', 'schema_version': '1.0',
                   'job_id': new_id('job'), 'meeting_id': meeting_id, 'run_id': run_id, 'status': 'running',
                   'created_at': timestamp(), 'started_at': timestamp(), 'finished_at': None,
                   'timeout_seconds': self.timeout,
                   'inputs': [{'filename': d['filename'], 'role': d['role'], 'sha256': d['sha256']}
                              for d in agendas + supporting],
                   'agenda_document': {'filename': agendas[0]['filename'], 'role': agendas[0]['role'],
                                       'sha256': agendas[0]['sha256']},
                   'excluded_documents': [{'filename': d['filename'], 'role': d['role'],
                                           'reason': 'other agenda version; not processed in this run'}
                                          for d in documents if d['role'] in ('primary_agenda', 'consolidated_agenda')
                                          and d['filename'] != agendas[0]['filename']],
                   'argv': argv, 'progress': {'stage': 'starting'}, 'events': 0, 'stderr_tail': [],
                   'result': None, 'stats': None, 'error': None, 'returncode': None}
            self._save(job)
            self._active = job
        thread = threading.Thread(target=self._run, args=(job, folder), name=f'job-{job["job_id"]}', daemon=True)
        self._threads.append(thread)
        thread.start()
        return dict(job)

    # ------------------------------------------------------------ run
    def _run(self, job, folder):
        started = time.monotonic()
        stdout_chunks, timed_out = [], False
        try:
            proc = subprocess.Popen(job['argv'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, **popen_kwargs(self.config))
            self._proc = proc
        except OSError as exc:
            self._finish(job, folder, None, None, False, started,
                         error={'code': 'processor_start_failed', 'message': str(exc)[:300]})
            return

        def read_stderr():
            for raw in proc.stderr:
                line = raw.decode('utf-8', 'replace').rstrip('\r\n')
                event = None
                if line.startswith('{'):
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        event = None
                if isinstance(event, dict) and 'stage' in event:
                    job['progress'] = {k: event[k] for k in ('stage', 'current', 'total', 'item', 'filename',
                                                             'exported', 'skipped', 'failed') if k in event}
                    job['events'] += 1
                elif line.strip():
                    job['stderr_tail'] = (job['stderr_tail'] + [line[:MAX_LINE]])[-MAX_STDERR_LINES:]

        def read_stdout():
            size = 0
            while chunk := proc.stdout.read(65536):
                if size < MAX_STDOUT_BYTES:
                    stdout_chunks.append(chunk)
                size += len(chunk)

        readers = [threading.Thread(target=read_stderr, daemon=True), threading.Thread(target=read_stdout, daemon=True)]
        for reader in readers:
            reader.start()
        try:
            proc.wait(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.terminate()
            try:
                proc.wait(timeout=KILL_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        for reader in readers:
            reader.join(timeout=10)
        for stream in (proc.stdout, proc.stderr):
            stream.close()
        result = parse_json_stdout(b''.join(stdout_chunks)[:MAX_STDOUT_BYTES])
        if self._stopping and not timed_out:
            self._finish(job, folder, proc.returncode, result, False, started,
                         error={'code': 'workbench_stopped', 'message': 'The workbench stopped while this job was running'},
                         status='interrupted')
            return
        self._finish(job, folder, proc.returncode, result, timed_out, started)

    def _finish(self, job, folder, returncode, result, timed_out, started, error=None, status=None):
        status, classified = (status or 'failed', error) if error else classify(returncode, result, timed_out)
        run = folder / 'runs' / job['run_id']
        manifest = run / 'manifest.json'
        if status in ('completed', 'partial') and not manifest.is_file():
            status, classified = 'failed', {'code': 'missing_output', 'message': 'Processor reported success but no manifest exists'}
        if status not in ('completed', 'partial'):
            self._cleanup_staging(folder, job['run_id'])
        stats = None
        if manifest.is_file():
            try:
                data = read_json(manifest)
                stats = dict(data.get('counts', {}), elapsed_seconds=data.get('processing', {}).get('elapsed_seconds'),
                             manifest_status=data.get('status'))
            except (OSError, ValueError, WorkbenchError):
                stats = None
        job.update(status=status, error=classified, returncode=returncode, result=result, stats=stats,
                   finished_at=timestamp(), wall_seconds=round(time.monotonic() - started, 3),
                   run_available=manifest.is_file())
        try:
            self._save(job)
        finally:
            with self._lock:
                self._active = None
                self._proc = None

    def wait_idle(self, timeout=30):
        """Tests and shutdown: wait for the active job thread to finish."""
        deadline = time.monotonic() + timeout
        for thread in list(self._threads):
            thread.join(max(0, deadline - time.monotonic()))
        return self._active is None
