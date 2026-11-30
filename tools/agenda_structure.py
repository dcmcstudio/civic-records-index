"""Derive reviewable agenda ranges from PDF outlines; never infer adopted decisions."""
import argparse
import hashlib
import json
import re
from pathlib import Path

import fitz

ITEM = re.compile(r'^Item\s+(\d+(?:\.\d+)+)\s+(.+)$', re.I)


def outline_items(toc, page_count):
    """Windsor outline convention: level 2 items, level 3 reports, level 4 attachments."""
    items = []
    current = None
    for level, title, page in toc:
        if level <= 2:
            current = None
        match = ITEM.match(title) if level == 2 else None
        if match:
            current = {'item': match[1], 'title': match[2], 'start_page': page if 1 <= page <= page_count else None,
                       'start_evidence': 'item_bookmark' if 1 <= page <= page_count else None, 'children': []}
            items.append(current)
        elif current is not None and level > 2 and 1 <= page <= page_count:
            current['children'].append({'level': level, 'title': title, 'start_page': page})
            if current['start_page'] is None and level == 3:
                current['start_page'] = page
                current['start_evidence'] = 'child_report_bookmark'
    for i, item in enumerate(items):
        start = item['start_page']
        next_start = items[i + 1]['start_page'] if i + 1 < len(items) else page_count + 1
        item['end_page'] = next_start - 1 if start is not None and next_start is not None and start < next_start else None
        item['status'] = 'outline_candidate' if item['end_page'] is not None else 'needs_review'
        for j, child in enumerate(item['children']):
            following = item['children'][j + 1]['start_page'] if j + 1 < len(item['children']) else (item['end_page'] + 1 if item['end_page'] is not None else None)
            child['end_page'] = following - 1 if following is not None and following > child['start_page'] and item['end_page'] is not None and following - 1 <= item['end_page'] else None
    return items


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def build(agenda, supporting):
    with fitz.open(agenda) as pdf:
        items = outline_items(pdf.get_toc(), len(pdf))
        docs = []
        for path in supporting:
            with fitz.open(path) as support:
                docs.append({'filename': path.name, 'sha256': digest(path), 'pages': len(support), 'outline': support.get_toc(), 'association_status': 'needs_review'})
        for item in items:
            start, end = item['start_page'], item['end_page']
            item['external_candidates'] = []
            if start is None or end is None:
                continue
            attachment_pages = [c['start_page'] for c in item['children'] if c['level'] >= 4]
            report_end = min(attachment_pages) - 1 if attachment_pages else end
            for p in range(start, report_end + 1):
                for line in pdf[p-1].get_text().splitlines():
                    match = re.match(r'^\s*Appendix\s+([A-Z])\s*[-–:]\s*(.{3,})$', line, re.I)
                    if not match:
                        continue
                    letter = match[1].upper()
                    if any(re.match(r'^Appendix\s+' + letter + r'\b', c['title'], re.I) for c in item['children'] if c['level'] >= 4):
                        continue
                    for doc in docs:
                        if re.fullmatch(r'appendix[ _-]*'+letter, Path(doc['filename']).stem, re.I):
                            item['external_candidates'].append({'filename': doc['filename'], 'sha256': doc['sha256'], 'declaration': line.strip(), 'source_page': p, 'status': 'needs_review'})
        return {'schema_version': 1, 'agenda': {'filename': agenda.name, 'sha256': digest(agenda), 'pages': len(pdf)}, 'items': items, 'supporting': docs, 'status': 'unverified_outline_index'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('agenda', type=Path)
    parser.add_argument('supporting', nargs='*', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = build(args.agenda, args.supporting)
    with args.output.open('x', encoding='utf-8') as f:
        json.dump(result, f, indent=2, ensure_ascii=False)


if __name__ == '__main__':
    main()
