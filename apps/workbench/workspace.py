"""Read-only views over processor runs: manifest loading, agenda tree, item detail and text.

Processor output is never modified here. All content read from runs (titles, text) is untrusted
data and is returned as JSON for the browser to insert as text, never as HTML.
"""
from __future__ import annotations

import re

from apps.workbench import storage
from apps.workbench.storage import ATTACHMENT_FOLDER, ITEM_NUMBER, WorkbenchError, number_key, read_json, resolve_within

MANIFEST_SCHEMA = 'civic-records-index/meeting-package-manifest'
PAGE_HEADER = re.compile(r'^## Original PDF page (\d+)$')
FENCE_OPEN = re.compile(r'^(`{3,})text$')
MAX_TEXT_BYTES = 32 * 2 ** 20


def load_manifest(config, meeting_id, run_id):
    folder = storage.run_dir(config, meeting_id, run_id)
    manifest = read_json(folder / 'manifest.json')
    if manifest.get('schema') != MANIFEST_SCHEMA:
        raise WorkbenchError('unsupported_manifest', 'Run manifest has an unexpected schema', 422,
                             schema=str(manifest.get('schema'))[:80])
    if str(manifest.get('schema_version', '')).split('.')[0] != '2':
        raise WorkbenchError('unsupported_manifest', 'Run manifest schema version is not supported', 422,
                             schema_version=str(manifest.get('schema_version'))[:20])
    return manifest


def _node(number, title, status, **extra):
    return {'item': number, 'title': title, 'status': status, 'children': [], **extra}


def structure_titles(config, meeting_id, run_id):
    """Item titles and parents from the run's structure.json, used for skipped/failed items in
    manifests written before the processor recorded their titles. Read-only; never required."""
    try:
        path = storage.run_dir(config, meeting_id, run_id) / 'structure.json'
        if not path.is_file():
            return {}
        items = read_json(path, max_bytes=32 * 2 ** 20).get('items', [])
    except (OSError, ValueError, WorkbenchError):
        return {}
    return {i['item']: {'title': i.get('title'), 'parent_item': i.get('parent_item')}
            for i in items if isinstance(i, dict) and isinstance(i.get('item'), str)}


def with_titles(entries, titles):
    """Skipped/failed entries with their outline title and parent (from the manifest when present,
    else from structure.json)."""
    out = []
    for entry in entries:
        known = titles.get(entry.get('item'), {})
        out.append({**entry, 'title': entry.get('title') or known.get('title'),
                    'parent_item': entry.get('parent_item') or known.get('parent_item')})
    return out


def agenda_tree(manifest, titles=None):
    """Numeric hierarchy: section -> item -> sub-item. Exported, skipped and failed items all appear
    (with their status and outline title) so nothing detected is hidden from the operator."""
    titles = titles or {}
    nodes = {}
    for item in manifest.get('items', []):
        nodes[item['item']] = _node(item['item'], item.get('title'), 'exported',
                                    start_page=item.get('start_page'), end_page=item.get('end_page'),
                                    parent_item=item.get('parent_item'),
                                    embedded_attachments=item.get('embedded_attachments', 0),
                                    external_candidates=item.get('external_candidates', 0),
                                    unresolved_appendix_declarations=item.get('unresolved_appendix_declarations', 0),
                                    attachment_issues=item.get('attachment_issues', 0))
    for item in with_titles(manifest.get('skipped', []), titles):
        nodes.setdefault(item['item'], _node(item['item'], item['title'], 'skipped', start_page=item.get('start_page'),
                                             end_page=item.get('end_page'), parent_item=item['parent_item'],
                                             issues=item.get('issues', [])))
    for item in with_titles(manifest.get('failed', []), titles):
        nodes.setdefault(item['item'], _node(item['item'], item['title'], 'failed', start_page=item.get('start_page'),
                                             end_page=item.get('end_page'), parent_item=item['parent_item'],
                                             error=item.get('error')))
    for number, node in nodes.items():  # parent by numbering when the processor did not record one
        if node.get('parent_item') is None:
            parts = number.split('.')
            for cut in range(len(parts) - 1, 1, -1):
                candidate = '.'.join(parts[:cut])
                if candidate in nodes:
                    node['parent_item'] = candidate
                    break
    sections, roots = {}, []
    for number in sorted(nodes, key=number_key):
        node = nodes[number]
        parent = node.get('parent_item')
        if parent and parent in nodes:
            nodes[parent]['children'].append(node)
            continue
        section = number.split('.')[0]
        if section not in sections:
            sections[section] = {'section': section, 'title': f'Section {section}', 'children': []}
            roots.append(sections[section])
        sections[section]['children'].append(node)
    return roots


def descendants(manifest, number):
    """All item numbers below `number` in the numeric hierarchy (exported items only)."""
    exported = [i['item'] for i in manifest.get('items', [])]
    return sorted((n for n in exported if n.startswith(number + '.')), key=number_key)


def run_summary(manifest, titles=None):
    titles = titles or {}
    return {'status': manifest.get('status'), 'review_status': manifest.get('review_status'),
            'meeting_id': manifest.get('meeting_id'), 'counts': manifest.get('counts', {}),
            'source': manifest.get('source'),
            'supporting': [{k: s.get(k) for k in ('filename', 'sha256', 'pages', 'bytes', 'source_url',
                                                  'association_status', 'candidate_items', 'outline_issues')}
                           for s in manifest.get('supporting', [])],
            'skipped': with_titles(manifest.get('skipped', []), titles),
            'failed': with_titles(manifest.get('failed', []), titles),
            'uncovered_page_ranges': manifest.get('uncovered_page_ranges', []),
            'structural_sections': manifest.get('structural_sections', []),
            'unresolved_appendix_declarations': manifest.get('unresolved_appendix_declarations', []),
            'unmatched_supporting_documents': manifest.get('unmatched_supporting_documents', []),
            'warnings': manifest.get('warnings', []),
            'processing': manifest.get('processing', {})}


def _manifest_item(manifest, number):
    if not isinstance(number, str) or not ITEM_NUMBER.fullmatch(number):
        raise WorkbenchError('invalid_item', 'Invalid item number', 400)
    for item in manifest.get('items', []):
        if item['item'] == number:
            return item
    raise WorkbenchError('item_not_found', 'Item has no exported package in this run', 404)


def item_folder(config, meeting_id, run_id, number):
    manifest = load_manifest(config, meeting_id, run_id)
    item = _manifest_item(manifest, number)
    folder_name = 'item-' + number
    if item.get('folder') != folder_name:
        raise WorkbenchError('unexpected_manifest_path', 'Manifest folder does not match the item number', 422)
    return manifest, item, resolve_within(storage.run_dir(config, meeting_id, run_id), folder_name)


def item_detail(config, meeting_id, run_id, number):
    manifest, item, folder = item_folder(config, meeting_id, run_id, number)
    meta = read_json(folder / 'metadata.json')
    if meta.get('item') != number:
        raise WorkbenchError('unexpected_metadata', 'Item metadata does not match the item number', 422)
    return {'summary': item, 'metadata': meta,
            'descendants': descendants(manifest, number),
            'agenda': {k: manifest['source'].get(k) for k in ('filename', 'sha256', 'pages', 'source_url')}}


def parse_text_md(text):
    """Split a processor text.md into [{'page': n, 'text': ...}] using its own fence rule."""
    pages, lines, i = [], text.split('\n'), 0
    while i < len(lines):
        header = PAGE_HEADER.match(lines[i])
        if header:
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            fence = FENCE_OPEN.match(lines[j]) if j < len(lines) else None
            if fence:
                body, k = [], j + 1
                while k < len(lines) and lines[k] != fence[1]:
                    body.append(lines[k])
                    k += 1
                pages.append({'page': int(header[1]), 'text': '\n'.join(body)})
                i = k + 1
                continue
        i += 1
    return pages


def item_text(config, meeting_id, run_id, number, attachment=None):
    _, _, folder = item_folder(config, meeting_id, run_id, number)
    if attachment:
        if not ATTACHMENT_FOLDER.fullmatch(attachment):
            raise WorkbenchError('invalid_attachment', 'Invalid attachment identifier', 400)
        folder = resolve_within(folder, attachment)
    path = folder / 'text.md'
    if not path.is_file():
        raise WorkbenchError('text_not_found', 'No extracted text for this selection', 404)
    if path.stat().st_size > MAX_TEXT_BYTES:
        raise WorkbenchError('text_too_large', 'Extracted text is too large to preview', 413)
    return {'text_trust': 'untrusted_source_text', 'pages': parse_text_md(path.read_text(encoding='utf-8'))}
