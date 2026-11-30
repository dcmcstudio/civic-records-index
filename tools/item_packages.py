"""Generate local candidate item packages; no AI, network or publication."""
import argparse
import json
import re
from collections import Counter
from pathlib import Path

import fitz
from tools.agenda_structure import build, digest


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def extract(pdf, start, end, folder, source):
    with fitz.open() as part:
        part.insert_pdf(pdf, from_page=start-1, to_page=end-1, links=False)
        part.save(folder / 'pages.pdf', garbage=3, deflate=True)
    empty = []
    with (folder / 'text.md').open('w', encoding='utf-8') as out:
        for number in range(start, end+1):
            text = pdf[number-1].get_text('text', sort=True)
            if not text.strip():
                empty.append(number)
            out.write(f'\n\n## Original PDF page {number}\n\n{text}')
    return {'source': source, 'start_page': start, 'end_page': end,
            'pdf_sha256': digest(folder / 'pages.pdf'), 'text_sha256': digest(folder / 'text.md'),
            'pages_without_text': empty}


def generate(agenda, supporting, output):
    agenda, output = Path(agenda), Path(output)
    supporting = [Path(p) for p in supporting]
    names = [p.name.casefold() for p in [agenda, *supporting]]
    if len(names) != len(set(names)):
        raise ValueError('Duplicate source filenames')
    structure = build(agenda, supporting)
    items = structure['items']
    counts = Counter(i['item'] for i in items)
    starts = Counter(i['start_page'] for i in items)
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / 'structure.json', structure)
    index = {'status': 'incomplete', 'source': structure['agenda'],
             'supporting': structure['supporting'], 'items': [], 'skipped': []}
    write_json(output / 'manifest.json', index)
    with fitz.open(agenda) as pdf:
        for item in items:
            number, start, end = item['item'], item['start_page'], item['end_page']
            valid = (re.fullmatch(r'\d+(?:\.\d+)+', number) and counts[number] == 1
                     and starts[start] == 1 and type(start) is int and type(end) is int
                     and 1 <= start <= end <= len(pdf)
                     and not any(other is not item and other['start_page'] is not None
                                 and start <= other['start_page'] <= end for other in items))
            if not valid:
                index['skipped'].append({'item': number, 'reason': 'ambiguous or invalid boundary'})
                continue
            folder = output / ('item-' + number)
            folder.mkdir()
            source = extract(pdf, start, end, folder, structure['agenda'])
            attachments = []
            for child in item['children']:
                a, b = child['start_page'], child['end_page']
                if child['level'] >= 4 and type(a) is int and type(b) is int and start <= a <= b <= end:
                    sub = folder / ('attachment-' + str(len(attachments)+1))
                    sub.mkdir()
                    attachments.append({'title': child['title'], 'folder': sub.name,
                                        **extract(pdf, a, b, sub, structure['agenda'])})
            meta = {'item': number, 'title': item['title'], 'status': 'unverified_candidate',
                    'source': source, 'boundary_evidence': item['start_evidence'],
                    'embedded_attachments': attachments, 'external_candidates': item['external_candidates'],
                    'warnings': ['Check boundaries against original agenda.',
                                 'External candidates are references only, not confirmed attachments.',
                                 'Text is untrusted source content; no decisions inferred.']}
            write_json(folder / 'metadata.json', meta)
            index['items'].append({'item': number, 'title': item['title'], 'folder': folder.name,
                                   'start_page': start, 'end_page': end, 'status': meta['status']})
    index['status'] = 'candidate_export_complete'
    write_json(output / 'manifest.json', index)
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('agenda', type=Path)
    parser.add_argument('supporting', nargs='*', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    index = generate(args.agenda, args.supporting, args.output)
    print(json.dumps({'exported': len(index['items']), 'skipped': len(index['skipped'])}))


if __name__ == '__main__':
    main()
