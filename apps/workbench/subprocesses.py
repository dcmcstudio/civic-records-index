"""Subprocess construction and execution for the processor and the PDF worker.

All PDF parsing happens in child processes started with an explicit argument list (never a
shell), a controlled environment, the repository root as working directory, no stdin and a
wall-clock timeout. One processing job and one worker call run at a time.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path

from apps.workbench.storage import WorkbenchError

WINDOWS_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
MAX_STDOUT_BYTES = 4 * 2 ** 20
_worker_slot = threading.BoundedSemaphore(1)
_ENV_DROP = ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'PYTHONINSPECT', 'PYTHONBREAKPOINT')


def child_env():
    env = {k: v for k, v in os.environ.items() if k not in _ENV_DROP}
    env.update(PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1', PYTHONUNBUFFERED='1')
    return env


def popen_kwargs(config):
    return dict(cwd=str(config.repo_root), env=child_env(), stdin=subprocess.DEVNULL, shell=False,
                creationflags=WINDOWS_NO_WINDOW)


def processor_command(config, agenda: Path, supporting: list[Path], output: Path, *, meeting_id: str,
                      source_url: str | None = None, supporting_urls: dict | None = None) -> list[str]:
    """Exact argv for one tools.item_packages run. Paths are passed as separate arguments (no
    quoting or shell interpretation); limits come from the workbench configuration."""
    command = [config.python, '-m', 'tools.item_packages', str(agenda), *map(str, supporting),
               '--output', str(output), '--meeting-id', meeting_id, '--progress',
               '--max-file-mb', str(config.max_file_mb), '--max-pages', str(config.max_pages_per_file),
               '--max-total-mb', str(config.max_total_mb), '--max-total-pages', str(config.max_total_pages)]
    if source_url:
        command += ['--source-url', source_url]
    for name, url in sorted((supporting_urls or {}).items()):
        if url:
            command += ['--supporting-url', f'{name}={url}']
    return command


def worker_command(config, command: str, source: Path, sha256: str | None, **options) -> list[str]:
    argv = [config.python, '-m', 'apps.workbench.pdf_worker', command, '--source', str(source),
            '--max-file-mb', str(config.max_file_mb), '--max-pages', str(config.max_pages_per_file)]
    if sha256:
        argv += ['--sha256', sha256]
    for key, value in options.items():
        if value is not None:
            argv += ['--' + key.replace('_', '-'), str(value)]
    return argv


def parse_json_stdout(data: bytes):
    """The tools print exactly one JSON object on stdout."""
    try:
        result = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return result if isinstance(result, dict) and isinstance(result.get('ok'), bool) else None


def run_worker(config, command: str, source: Path, sha256: str | None, timeout=None, **options):
    """Run one pdf_worker command; returns its JSON result or raises WorkbenchError."""
    argv = worker_command(config, command, source, sha256, **options)
    timeout = timeout or config.worker_timeout_seconds
    if not _worker_slot.acquire(timeout=timeout):
        raise WorkbenchError('worker_busy', 'The PDF worker is busy; try again shortly', 503)
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout, **popen_kwargs(config))
    except subprocess.TimeoutExpired:
        raise WorkbenchError('worker_timeout', f'PDF {command} timed out after {timeout} s', 504) from None
    finally:
        _worker_slot.release()
    result = parse_json_stdout(done.stdout[:MAX_STDOUT_BYTES])
    if result is None:
        raise WorkbenchError('worker_failed', f'PDF {command} failed (exit {done.returncode})', 500,
                             stderr=done.stderr.decode('utf-8', 'replace')[-1000:])
    if not result['ok']:
        error = result.get('error') or {}
        raise WorkbenchError(error.get('code', 'worker_failed'), error.get('message', 'PDF worker error'), 422,
                             details=error.get('details', {}))
    return result
