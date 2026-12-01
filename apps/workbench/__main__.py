"""Start the workbench on http://127.0.0.1:<port>/ (loopback only, debug disabled).

    python -m apps.workbench [--data-root C:\\CivicRecords] [--port 8765] [--open-browser]
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import webbrowser

from werkzeug.serving import run_simple

from apps.workbench import create_app
from apps.workbench.config import HOST, load_config


def main(argv=None):
    parser = argparse.ArgumentParser(description='Civic Records Index local workbench (127.0.0.1 only)')
    parser.add_argument('--data-root', help='Data folder (default C:\\CivicRecords or %%CIVIC_RECORDS_DATA%%)')
    parser.add_argument('--port', type=int)
    parser.add_argument('--open-browser', action='store_true')
    args = parser.parse_args(argv)
    if os.environ.get('FLASK_DEBUG') not in (None, '', '0'):
        print('Refusing to start: FLASK_DEBUG is set. The workbench never runs in debug mode.', file=sys.stderr)
        return 2
    overrides = {'port': args.port} if args.port else {}
    try:
        config = load_config(args.data_root, **overrides)
    except ValueError as exc:
        print(f'Refusing to start: {exc}', file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    app = create_app(config)
    url = f'http://{HOST}:{config.port}/'
    print(f'Civic Records workbench: {url}  (data: {config.workbench_root})', flush=True)
    print('Local use only. Press Ctrl+C to stop.', flush=True)
    if args.open_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    run_simple(HOST, config.port, app, use_reloader=False, use_debugger=False, use_evalex=False,
               threaded=True, request_handler=None)
    return 0


if __name__ == '__main__':
    sys.exit(main())
