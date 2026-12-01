"""Offline acceptance of synthetic expense artifacts; no model or workflow claims."""
import argparse
import csv
from decimal import Decimal, InvalidOperation
import hashlib
import json
import zipfile
from xml.etree import ElementTree as ET
from pathlib import Path
from docx import Document
from openpyxl import load_workbook


def money(value):
    if isinstance(value, bool) or value is None:
        raise ValueError('Invalid money')
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError('Invalid money') from exc
    if not result.is_finite() or result < 0 or result != result.quantize(Decimal('.01')):
        raise ValueError('Money must be finite, nonnegative and exact to cents')
    return result


def rows(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def compute(inputs, stage):
    if stage not in (1, 2):
        raise ValueError('Stage must be 1 or 2')
    invoices = rows(inputs / 'invoices.csv')
    refunds = rows(inputs / 'refunds.csv')
    known = {}
    for row in invoices:
        if not row['id'] or row['id'] in known or row['status'] not in ('paid', 'pending'):
            raise ValueError('Invalid or duplicate invoice')
        money(row['amount'])
        known[row['id']] = row
    selected = {key: row for key, row in known.items() if row['month'] == '2026-09'
                and row['status'] == 'paid' and (stage == 1 or row['category'] == 'software')}
    credits = dict.fromkeys(selected, Decimal(0))
    seen = set()
    for row in refunds:
        if not row['refund_id'] or row['refund_id'] in seen or row['invoice_id'] not in known:
            raise ValueError('Duplicate refund or unknown invoice')
        seen.add(row['refund_id'])
        amount = money(row['amount'])
        if row['invoice_id'] in credits:
            credits[row['invoice_id']] += amount
    detail = []
    for key, row in selected.items():
        gross = money(row['amount'])
        if credits[key] > gross:
            raise ValueError('Refund exceeds paid amount')
        detail.append((key, gross, credits[key], gross - credits[key]))
    gross = sum((r[1] for r in detail), Decimal(0))
    refund = sum((r[2] for r in detail), Decimal(0))
    budget = Decimal(2000 if stage == 1 else 1400)
    summary = dict(paid_gross=gross, refund_total=refund, net=gross-refund,
                   budget=budget, remaining=budget-gross+refund)
    return detail, summary


def assess(inputs, artifacts, stage):
    inputs, artifacts = Path(inputs), Path(artifacts)
    expected = json.loads((inputs / 'expected.json').read_text(encoding='utf-8'))
    detail, summary = compute(inputs, stage)
    errors = []
    if any(value != Decimal(expected[f'stage{stage}'][key]) for key, value in summary.items()):
        errors.append('source_vs_golden')
    baseline = artifacts / 'approved-baseline.md'
    if not baseline.is_file() or hashlib.sha256(baseline.read_bytes()).hexdigest() != expected['preserved_baseline_sha256']:
        errors.append('baseline_changed_or_missing')
    try:
        book = load_workbook(artifacts / 'expenses.xlsx', data_only=False, read_only=True)
        try:
            values = list(book['details'].values)
            if values[0] != ('invoice_id', 'gross', 'refund', 'net'):
                raise ValueError('Invalid detail headers')
            actual = [(r[0], *(money(v) for v in r[1:])) for r in values[1:]]
            if sorted(actual) != sorted(detail):
                errors.append('detail_mismatch')
            summary_rows = list(book['summary'].values)
            keys = [r[0] for r in summary_rows]
            if len(keys) != len(set(keys)):
                raise ValueError('Duplicate summary key')
            totals = {r[0]: money(r[1]) for r in summary_rows if len(r) == 2}
            if totals != summary:
                errors.append('summary_mismatch')
        finally:
            book.close()
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        errors.append('workbook_invalid:' + type(exc).__name__)
    try:
        document = Document(artifacts / 'review.docx')
        namespace = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
        if document.tables or document.element.xpath('.//w:drawing | .//w:txbxContent'):
            errors.append('unsupported_document_structure')
        with zipfile.ZipFile(artifacts / 'review.docx') as package:
            for name in package.namelist():
                if name.startswith('word/') and name.endswith('.xml') and name != 'word/document.xml':
                    if any((node.text or '').strip() for node in ET.fromstring(package.read(name)).iter(namespace + 't')):
                        errors.append('document_text_outside_body')
                        break
        lines = [p.text.strip() for p in document.paragraphs if p.text.strip()]
        required = [f'{key}={value:.2f}' for key, value in summary.items()]
        required += ['month=2026-09', 'refund_basis=invoice_month',
                     'scope=' + ('all' if stage == 1 else 'software')]
        if sorted(lines) != sorted(required):
            errors.append('document_mismatch')
    except (OSError, ValueError, KeyError) as exc:
        errors.append('document_invalid:' + type(exc).__name__)
    return {'stage': stage, 'accepted': not errors, 'errors': errors,
            'summary': {k: format(v, '.2f') for k, v in summary.items()},
            'scope': 'fixed synthetic artifact acceptance; not Agent execution, approval or recovery acceptance'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', type=Path, required=True)
    parser.add_argument('--artifacts', type=Path, required=True)
    parser.add_argument('--stage', type=int, choices=[1, 2], required=True)
    args = parser.parse_args()
    try:
        result = assess(args.inputs, args.artifacts, args.stage)
    except Exception as exc:
        result = {'accepted': False, 'errors': ['invalid_input_or_artifact:' + type(exc).__name__]}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['accepted'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
