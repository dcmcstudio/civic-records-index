"""Workbench configuration: data location, resource limits and timeouts.

The listening address is deliberately not configurable: the workbench binds only to 127.0.0.1.
An optional JSON file at <data_root>/Workbench/config.json may override the numeric limits below
(unknown keys and out-of-range values are rejected). Nothing here is stored in Git.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HOST = '127.0.0.1'
DATA_ENV = 'CIVIC_RECORDS_DATA'

# Conservative defaults for a Windows PC with 16 GB RAM. The processor reads every source fully into
# memory and holds parsed documents open, so the aggregate byte limit bounds peak memory.
_BOUNDS = {
    'port': (1024, 65535),
    'processing_timeout_seconds': (30, 4 * 3600),
    'worker_timeout_seconds': (5, 600),
    'max_file_mb': (1, 512),
    'max_total_mb': (1, 1024),
    'max_files': (1, 50),
    'max_pages_per_file': (1, 5000),
    'max_total_pages': (1, 20000),
    'preview_max_width': (400, 2400),
    'preview_max_pixels': (1_000_000, 12_000_000),
    'preview_cache_max_files': (100, 100_000),
    'text_preview_max_pages': (1, 2000),
    'export_max_items': (1, 1000),
}


@dataclass(frozen=True)
class WorkbenchConfig:
    data_root: Path
    port: int = 8765
    processing_timeout_seconds: int = 900
    worker_timeout_seconds: int = 60
    max_file_mb: int = 200
    max_total_mb: int = 600
    max_files: int = 20
    max_pages_per_file: int = 3000
    max_total_pages: int = 8000
    preview_max_width: int = 1600
    preview_max_pixels: int = 6_000_000
    preview_cache_max_files: int = 5000
    text_preview_max_pages: int = 600
    export_max_items: int = 200
    python: str = sys.executable
    repo_root: Path = REPO_ROOT

    @property
    def workbench_root(self) -> Path:
        return self.data_root / 'Workbench'

    @property
    def meetings_root(self) -> Path:
        return self.workbench_root / 'Meetings'

    @property
    def max_file_bytes(self) -> int:
        return self.max_file_mb * 2 ** 20

    @property
    def max_total_bytes(self) -> int:
        return self.max_total_mb * 2 ** 20

    def public_dict(self):
        data = asdict(self)
        data['data_root'] = str(self.data_root)
        data['repo_root'] = str(self.repo_root)
        data['host'] = HOST
        return data


def default_data_root() -> Path:
    if os.environ.get(DATA_ENV):
        return Path(os.environ[DATA_ENV])
    return Path('C:/CivicRecords') if os.name == 'nt' else Path.home() / 'CivicRecords'


def load_config(data_root=None, **overrides) -> WorkbenchConfig:
    root = Path(data_root) if data_root else default_data_root()
    config = WorkbenchConfig(data_root=root)
    path = config.workbench_root / 'config.json'
    values = {}
    if path.is_file():
        try:
            values = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f'Invalid workbench config {path}: {exc}') from None
        if not isinstance(values, dict):
            raise ValueError(f'Invalid workbench config {path}: expected an object')
    values.update(overrides)
    known = {f.name for f in fields(WorkbenchConfig)}
    for key, value in values.items():
        if key not in _BOUNDS and key not in known - {'data_root', 'python', 'repo_root'}:
            raise ValueError(f'Unknown or non-configurable workbench setting: {key!r}')
        low, high = _BOUNDS[key]
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f'Workbench setting {key!r} must be an integer in [{low}, {high}]')
    config = replace(config, **values)
    if config.max_file_mb > config.max_total_mb:
        raise ValueError('max_file_mb may not exceed max_total_mb')
    return config
