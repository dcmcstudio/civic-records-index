"""Derive reviewable agenda ranges from PDF outlines; never infer adopted decisions.

Windsor outline convention: level-2 "Item N.N ..." bookmarks are agenda items, level 3 holds the
report and an "Attachments" container, level 4 holds attachments, deeper levels are nested
inside their attachment. Other level-1/2 bookmarks are structural sections that end the
preceding item. All results are unverified candidates.
"""
import argparse
import json
import re
import sys
from pathlib import Path

from tools.pdf_common import (SCHEMA_VERSION, Limits, ResourceLimitError, compress_pages, error_payload, load_all,
                              range_issues, sha256_file, stdout_to_stderr)

ITEM = re.compile(r'^Item\s+(\d+(?:\.\d+)+)\s+(.+)$', re.I)
ITEM_NUMBER = re.compile(r'\d+(?:\.\d+)+')
ITEM_LEVEL = 2
REPORT_LEVEL = 3
ATTACHMENT_LEVEL = 4
DECLARATION = re.compile(r'^\s*Appendix\s+([A-Z])\s*[-–—:]\s*(.{3,})$', re.I)


def digest(path):
    """Backward-compatible alias."""
    return sha256_file(Path(path))


def number_key(number):
    return tuple(int(part) for part in number.split('.'))


# ---------------------------------------------------------------- outline tree
def parse_outline(toc, page_count):
    """Normalize a PyMuPDF simple TOC into nodes with parents, own and derived start pages."""
    nodes, stack = [], []
    for index, entry in enumerate(toc):
        level, title, page = entry[0], str(entry[1]), entry[2]
        while stack and nodes[stack[-1]]['level'] >= level:
            stack.pop()
        valid = type(page) is int and 1 <= page <= page_count
        issue = None
        if not valid:
            issue = 'missing_destination' if type(page) is int and page <= 0 else 'invalid_destination'
        node = {'index': index, 'level': level, 'title': title, 'raw_page': page,
                'own_start': page if valid else None, 'destination_issue': issue,
                'parent': stack[-1] if stack else None, 'children': []}
        if stack:
            nodes[stack[-1]]['children'].append(index)
        nodes.append(node)
        stack.append(index)
        match = ITEM.match(title) if level == ITEM_LEVEL else None
        node['item'] = match[1] if match else None
        node['item_title'] = match[2] if match else None
    for node in reversed(nodes):  # children before parents
        _derive_start(node, nodes)
    return nodes


def _descendants(node, nodes):
    for child in node['children']:
        yield nodes[child]
        yield from _descendants(nodes[child], nodes)


def _derive_start(node, nodes):
    if node['own_start'] is not None:
        node['start'], node['start_evidence'] = node['own_start'], 'item_bookmark' if node['item'] else 'bookmark'
        return
    node['start'], node['start_evidence'] = None, None
    if node['item']:
        for child in node['children']:
            if nodes[child]['level'] == REPORT_LEVEL and nodes[child]['own_start'] is not None:
                node['start'], node['start_evidence'] = nodes[child]['own_start'], 'child_report_bookmark'
                return
    starts = [d['own_start'] for d in _descendants(node, nodes) if d['own_start'] is not None]
    if starts:
        node['start'], node['start_evidence'] = min(starts), 'descendant_bookmark'


def _next_boundary(nodes, index, level, stop=None):
    """First later node at the same or shallower level, skipping empty destination-less containers
    below item level (they occupy no pages). Returns None at document/subtree end."""
    for node in nodes[index + 1:stop]:
        if node['level'] <= level:
            if node['start'] is None and not node['children'] and node['level'] > ITEM_LEVEL:
                continue
            return node
    return None


def _subtree_end(nodes, index):
    level = nodes[index]['level']
    for node in nodes[index + 1:]:
        if node['level'] <= level:
            return node['index']
    return len(nodes)


# ---------------------------------------------------------------- items
def outline_items(toc, page_count):
    nodes = parse_outline(toc, page_count)
    items = []
    for node in nodes:
        if not node['item']:
            continue
        start = node['start']
        boundary = _next_boundary(nodes, node['index'], ITEM_LEVEL)
        end, end_evidence, issues = None, None, []
        if start is None:
            issues.append('unresolved_start')
        elif boundary is None:
            end, end_evidence = page_count, 'end_of_document'
        elif boundary['start'] is None:
            issues.append('unresolved_next_item' if boundary['item'] else 'unresolved_structural_boundary')
        elif boundary['start'] > start:
            end = boundary['start'] - 1
            end_evidence = ('next_item_bookmark' if boundary['item']
                            else 'structural_section:' + boundary['title'][:120])
        elif boundary['start'] == start:
            if boundary['item'] and _is_descendant_number(boundary['item'], node['item']):
                issues.append('shares_start_page_with_child_item')
            elif boundary['item']:
                issues.append('next_item_same_start_page')
            else:
                issues.append('structural_boundary_same_page')
        else:
            issues.append('next_boundary_precedes_start')
        item = {'item': node['item'], 'title': node['item_title'], 'start_page': start, 'end_page': end,
                'start_evidence': node['start_evidence'], 'end_evidence': end_evidence,
                'item_bookmark_destination': node['raw_page'] if node['own_start'] is not None else None,
                'item_bookmark_issue': node['destination_issue'],
                'outline_index': node['index'], 'boundary_issues': issues}
        item['children'], item['unresolved_children'], item['attachment_issues'] = _children(nodes, node, item, page_count)
        items.append(item)
    _link_hierarchy(items)
    validate_items(items, page_count)
    return items


def _is_descendant_number(child, parent):
    return child.startswith(parent + '.')


def _kind(node, nodes, item_node):
    if node['level'] == REPORT_LEVEL:
        return 'attachment_container' if node['title'].strip().casefold() == 'attachments' else 'report'
    if node['level'] == ATTACHMENT_LEVEL:
        return 'attachment'
    return 'nested' if node['level'] > ATTACHMENT_LEVEL else 'other'


def _children(nodes, item_node, item, page_count):
    stop = _subtree_end(nodes, item_node['index'])
    resolved, unresolved, attachment_issues = [], [], []
    item_start, item_end = item['start_page'], item['end_page']
    for node in nodes[item_node['index'] + 1:stop]:
        kind = _kind(node, nodes, item_node)
        parent = nodes[node['parent']] if node['parent'] is not None else None
        record = {'level': node['level'], 'title': node['title'], 'kind': kind, 'outline_index': node['index'],
                  'parent_title': parent['title'] if parent and parent is not item_node else None,
                  'parent_outline_index': node['parent']}
        if node['own_start'] is None:
            record.update(raw_page=node['raw_page'], derived_start_page=node['start'], issue=node['destination_issue'])
            unresolved.append(record)
            if kind == 'attachment':
                attachment_issues.append({'title': node['title'], 'level': node['level'],
                                          'start_page': None, 'issue': 'unresolved_destination'})
            continue
        start = node['own_start']
        following = _next_boundary(nodes, node['index'], node['level'], stop)
        end, issues = None, []
        if item_end is None:
            issues.append('item_end_unresolved')
        elif not item_start <= start <= item_end:
            issues.append('outside_item_range')
        elif following is None:
            end = item_end
        elif following['start'] is None:
            issues.append('unresolved_following_bookmark')
        elif following['start'] > start:
            end = min(following['start'] - 1, item_end)
        elif following['start'] == start:
            issues.append('duplicate_start_page')
        else:
            issues.append('following_bookmark_precedes_start')
        record.update(start_page=start, end_page=end, issues=issues)
        resolved.append(record)
    # Siblings sharing a start page are each ambiguous, not only the earlier one.
    latest_sibling_start = {}
    for record in resolved:
        twins = [r for r in resolved if r is not record and r['level'] == record['level']
                 and r['start_page'] == record['start_page']
                 and r['parent_outline_index'] == record['parent_outline_index']]
        if twins and 'duplicate_start_page' not in record['issues']:
            record['issues'].append('duplicate_start_page')
            record['end_page'] = None
        # A sibling that starts before an earlier sibling (outline order) is ambiguous as well; the
        # earlier one already carries following_bookmark_precedes_start.
        key = (record['parent_outline_index'], record['level'])
        previous = latest_sibling_start.get(key)
        if previous is not None and record['start_page'] < previous:
            record['issues'].append('nonmonotonic_sibling_start')
        latest_sibling_start[key] = max(previous or 0, record['start_page'])
        if record['issues']:
            record['end_page'] = None
            if record['kind'] == 'attachment':
                attachment_issues.append({'title': record['title'], 'level': record['level'],
                                          'start_page': record['start_page'], 'issue': ','.join(record['issues'])})
    return resolved, unresolved, attachment_issues


def _link_hierarchy(items):
    numbers = {}
    for item in items:
        numbers.setdefault(item['item'], item)
    previous = None
    for item in items:
        parts = item['item'].split('.')
        parent = None
        for cut in range(len(parts) - 1, 1, -1):
            candidate = '.'.join(parts[:cut])
            if candidate in numbers and numbers[candidate] is not item:
                parent = candidate
                break
        item['parent_item'] = parent
        item['section'] = parts[0]
        item['depth'] = len(parts) - 1
        item['child_items'] = []
        if previous is not None and number_key(item['item']) < number_key(previous['item']):
            item['boundary_issues'].append('nonmonotonic_item_number')
        if (previous is not None and item['start_page'] is not None and previous['start_page'] is not None
                and item['start_page'] < previous['start_page']):
            item['boundary_issues'].append('nonmonotonic_start_page')
        previous = item
    for item in items:
        if item['parent_item']:
            numbers[item['parent_item']]['child_items'].append(item['item'])


def validate_items(items, page_count):
    """Central item validation used by every export: sets export_issues, exportable and status."""
    counts, starts = {}, {}
    for item in items:
        counts[item['item']] = counts.get(item['item'], 0) + 1
        if item['start_page'] is not None:
            starts.setdefault(item['start_page'], []).append(item)
    for item in items:
        issues = list(item['boundary_issues'])
        if not ITEM_NUMBER.fullmatch(item['item']):
            issues.append('invalid_item_number')
        if counts[item['item']] > 1:
            issues.append('duplicate_item_number')
        start, end = item['start_page'], item['end_page']
        sharing = [o for o in starts.get(start, []) if o is not item] if start is not None else []
        if sharing:
            if any(_is_descendant_number(o['item'], item['item']) for o in sharing):
                issues.append('shares_start_page_with_child_item')
            if any(_is_descendant_number(item['item'], o['item']) for o in sharing):
                issues.append('shares_start_page_with_parent_item')
            issues.append('duplicate_start_page')
        issues.extend(i for i in range_issues(start, end, page_count) if not (i == 'missing_end' and issues))
        if start is not None and end is not None and not range_issues(start, end, page_count):
            for other in items:
                if other is item or other['start_page'] is None:
                    continue
                other_end = other['end_page'] if other['end_page'] is not None else other['start_page']
                if start <= other['start_page'] <= end or other['start_page'] <= start <= other_end:
                    issues.append('overlaps_item:' + other['item'])
        item['export_issues'] = list(dict.fromkeys(issues))
        item['exportable'] = not item['export_issues']
        item['status'] = 'outline_candidate' if item['exportable'] else 'needs_review'
    return items


def coverage(items, page_count, nodes=None, exportable_only=True):
    covered = set()
    for item in items:
        if (item['exportable'] or not exportable_only) and item['end_page'] is not None and item['start_page'] is not None:
            covered.update(range(item['start_page'], item['end_page'] + 1))
    uncovered = compress_pages(set(range(1, page_count + 1)) - covered)
    for gap in uncovered:
        gap['structural_bookmarks'] = [n['title'] for n in (nodes or []) if not n['item'] and n['level'] <= ITEM_LEVEL
                                       and n['start'] is not None and gap['start_page'] <= n['start'] <= gap['end_page']]
    return {'covered_pages': len(covered), 'uncovered_pages': page_count - len(covered), 'uncovered_ranges': uncovered}


# ---------------------------------------------------------------- supporting documents
def outline_report(toc, page_count):
    nodes = parse_outline(toc, page_count)
    issues, seen, previous = [], {}, None
    for node in nodes:
        if node['destination_issue']:
            issues.append({'outline_index': node['index'], 'title': node['title'], 'issue': node['destination_issue']})
            continue
        if node['own_start'] in seen and nodes[seen[node['own_start']]]['level'] == node['level']:
            issues.append({'outline_index': node['index'], 'title': node['title'], 'issue': 'duplicate_start_page',
                           'page': node['own_start'], 'same_as': nodes[seen[node['own_start']]]['title']})
        seen.setdefault(node['own_start'], node['index'])
        if previous is not None and node['level'] == previous['level'] and node['own_start'] < previous['own_start']:
            issues.append({'outline_index': node['index'], 'title': node['title'], 'issue': 'nonmonotonic_start_page',
                           'page': node['own_start'], 'previous_page': previous['own_start']})
        previous = node
    return issues


def _appendix_matches(letter, filename):
    stem = Path(filename).stem
    if re.fullmatch(r'appendix[ _-]*' + letter, stem, re.I):
        return 'filename_appendix_exact'
    if re.search(r'(?<![A-Za-z])appendix[ _-]*' + letter + r'(?![A-Za-z0-9])', stem, re.I):
        return 'filename_contains_appendix'
    return None


def _report_end(item):
    """Last page of the item's report text, i.e. before its first attachment. Only attachment starts
    inside the item's own range count: an invalid or out-of-range attachment bookmark must not
    shrink (or empty) the scanned report, and the scan always includes the item's start page."""
    start, end = item['start_page'], item['end_page']

    def inside(page):
        return page is not None and start <= page <= end

    attachment_starts = [c['start_page'] for c in item['children'] if c['level'] >= ATTACHMENT_LEVEL
                         and 'outside_item_range' not in c['issues'] and inside(c['start_page'])]
    attachment_starts += [c['derived_start_page'] for c in item['unresolved_children']
                          if c['kind'] == 'attachment_container' and inside(c['derived_start_page'])]
    return max(start, min(attachment_starts) - 1) if attachment_starts else end


def match_external(items, doc, supporting):
    """Record appendix declarations from report pages; candidate external files are never confirmed."""
    for item in items:
        item['external_candidates'], item['unresolved_appendix_declarations'] = [], []
        if item['start_page'] is None or item['end_page'] is None:
            continue
        declared = {}
        for page in range(item['start_page'], _report_end(item) + 1):
            for line in doc[page - 1].get_text().splitlines():
                match = DECLARATION.match(line)
                if match:
                    entry = declared.setdefault(match[1].upper(), {'declaration': line.strip()[:300], 'source_pages': []})
                    if page not in entry['source_pages']:
                        entry['source_pages'].append(page)
        embedded = {m[1].upper() for c in item['children'] if c['level'] >= ATTACHMENT_LEVEL
                    for m in [re.match(r'^\s*Appendix\s*([A-Z])\b', c['title'], re.I)] if m}
        for letter, entry in sorted(declared.items()):
            if letter in embedded:
                continue
            found = False
            for source in supporting:
                basis = _appendix_matches(letter, source['filename'])
                if basis:
                    found = True
                    item['external_candidates'].append({
                        'appendix': letter, 'filename': source['filename'], 'sha256': source['sha256'],
                        'declaration': entry['declaration'], 'source_page': entry['source_pages'][0],
                        'source_pages': entry['source_pages'], 'match_basis': basis, 'status': 'needs_review'})
            if not found:
                item['unresolved_appendix_declarations'].append({
                    'appendix': letter, 'declaration': entry['declaration'], 'source_pages': entry['source_pages'],
                    'status': 'unresolved_not_embedded_or_supplied'})
    for source in supporting:
        claimants = [i['item'] for i in items for c in i['external_candidates'] if c['filename'] == source['filename']]
        source['candidate_items'] = claimants
        source['association_status'] = ('unmatched' if not claimants else
                                         'needs_review_multiple_candidate_items' if len(set(claimants)) > 1 else 'needs_review')


# ---------------------------------------------------------------- build
def analyze(agenda, supporting):
    """agenda/supporting are validated SourcePdf objects (see tools.pdf_common.load_pdf)."""
    toc = agenda.doc.get_toc(simple=True)
    nodes = parse_outline(toc, agenda.pages)
    items = outline_items(toc, agenda.pages)
    docs = []
    for source in supporting:
        outline = source.doc.get_toc(simple=True)
        docs.append({**source.describe(), 'outline': outline,
                     'outline_issues': outline_report(outline, source.pages), 'association_status': 'needs_review'})
    match_external(items, agenda.doc, docs)
    return {'schema': 'civic-records-index/agenda-structure', 'schema_version': SCHEMA_VERSION,
            'agenda': agenda.describe(), 'items': items, 'supporting': docs,
            'structural_sections': [{'title': n['title'], 'level': n['level'], 'start_page': n['start'],
                                     'start_evidence': n['start_evidence']}
                                    for n in nodes if not n['item'] and n['level'] <= ITEM_LEVEL],
            'candidate_coverage': coverage(items, agenda.pages, nodes, exportable_only=False),
            'status': 'unverified_outline_index'}


def build(agenda, supporting, limits=None):
    limits = limits or Limits()
    if len(supporting) > limits.max_supporting_files:
        raise ResourceLimitError('too_many_supporting_files', 'Too many supporting files',
                                 count=len(supporting), limit=limits.max_supporting_files)
    sources = load_all([(agenda, 'agenda', None), *((p, 'supporting', None) for p in supporting)], limits)
    try:
        return analyze(sources[0], sources[1:])
    finally:
        for source in sources:
            source.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('agenda', type=Path)
    parser.add_argument('supporting', nargs='*', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        with stdout_to_stderr():
            if args.output.exists() or args.output.is_symlink():
                raise FileExistsError(f'Output path already exists: {args.output}')
            result = build(args.agenda, args.supporting)
            with args.output.open('x', encoding='utf-8') as f:
                json.dump(result, f, indent=2, ensure_ascii=False)
    except FileExistsError as exc:
        print(json.dumps({'ok': False, 'error': {'code': 'output_exists', 'message': str(exc), 'details': {}}}))
        return 2
    except Exception as exc:  # every failure, expected or not, yields one JSON document on stdout
        print(json.dumps({'ok': False, 'error': error_payload(exc)}))
        return 2
    print(json.dumps({'ok': True, 'items': len(result['items']),
                      'exportable': sum(i['exportable'] for i in result['items']), 'output': str(args.output)}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
