"""Offline, no-AI meeting PDF processor. Requires PyMuPDF (pip install pymupdf)."""
import argparse
import hashlib
import json
import re
from pathlib import Path

import fitz

ITEM = re.compile(r"^\s*(?:Item\s*#?\s*)?(\d{1,2}(?:\.\d{1,3}){1,2})\.?\s*(?:[-–:]\s*|\s+)(\S.{2,})$", re.I)
LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")


def checksum(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def candidates(text):
    result = []
    for line in text.splitlines():
        match = ITEM.match(line)
        if match:
            result.append({"item_number": match.group(1), "line": line.strip()[:300]})
        if len(result) == 30:
            break
    return result


def process(inputs, output, ranges_path=None):
    inputs = [Path(p) for p in inputs]
    output = Path(output)
    if not inputs or any(not p.is_file() or p.suffix.lower() != ".pdf" for p in inputs):
        raise ValueError("Inputs must be existing PDFs")
    names = [p.name for p in inputs]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate PDF basenames")
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 1,
        "status": "UNVERIFIED_LOCAL_EXTRACTION",
        "documents": [],
        "reviewed_splits": [],
        "warnings": ["Candidate item matches do not establish reliable item boundaries.",
                     "Image-only pages require separate OCR; no OCR is performed."]
    }
    counts = {}
    for path in inputs:
        with fitz.open(path) as pdf:
            if pdf.needs_pass:
                raise ValueError("Password-protected PDF: " + path.name)
            digest = checksum(path)
            folder = output / "text" / (path.stem + "-" + digest[:8])
            folder.mkdir(parents=True, exist_ok=True)
            counts[path.name] = len(pdf)
            record = {"filename": path.name, "sha256": digest, "pages": len(pdf),
                      "bytes": path.stat().st_size,
                      "page_text_directory": str(folder.relative_to(output)),
                      "pages_without_text": [], "item_candidates": []}
            for n, page in enumerate(pdf, 1):
                content = page.get_text("text", sort=True)
                (folder / f"page-{n:04}.txt").write_text(content, encoding="utf-8")
                if not content.strip():
                    record["pages_without_text"].append(n)
                for hit in candidates(content):
                    record["item_candidates"].append({"page": n, **hit})
            manifest["documents"].append(record)
    if ranges_path is not None:
        specs = json.loads(Path(ranges_path).read_text(encoding="utf-8"))
        if not isinstance(specs, list):
            raise ValueError("Ranges must be an array")
        split_dir = output / "reviewed-splits"
        split_dir.mkdir(exist_ok=True)
        seen = set()
        for spec in specs:
            source, label = spec.get("source"), spec.get("label")
            start, end = spec.get("start_page"), spec.get("end_page")
            if source not in counts or not isinstance(label, str) or not LABEL.fullmatch(label) or label in seen:
                raise ValueError("Invalid or duplicate range source/label")
            if type(start) is not int or type(end) is not int or not 1 <= start <= end <= counts[source]:
                raise ValueError("Invalid page range")
            seen.add(label)
            with fitz.open(next(p for p in inputs if p.name == source)) as pdf:
                with fitz.open() as part:
                    part.insert_pdf(pdf, from_page=start - 1, to_page=end - 1)
                    target = split_dir / (label + ".pdf")
                    part.save(target)
            manifest["reviewed_splits"].append({
                "source": source, "label": label, "start_page": start,
                "end_page": end, "output": str(target.relative_to(output)),
                "output_sha256": checksum(target)})
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description="Offline meeting PDF processor (no AI/network)")
    parser.add_argument("pdfs", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ranges", type=Path, default=None)
    args = parser.parse_args()
    result = process(args.pdfs, args.output, args.ranges)
    print(json.dumps({"documents": len(result["documents"]),
                      "pages": sum(doc["pages"] for doc in result["documents"]),
                      "splits": len(result["reviewed_splits"]),
                      "manifest": str(args.output / "manifest.json")}, indent=2))


if __name__ == "__main__":
    main()
