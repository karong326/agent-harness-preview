from pathlib import Path
import shutil
import pytest
from openpyxl import Workbook, load_workbook
from docx import Document
from evals.check_expense_delivery import assess, compute, money

@pytest.fixture
def inputs(tmp_path):
    import hashlib
    import json
    root = tmp_path / 'inputs'
    root.mkdir()
    baseline = b'Synthetic retained starting note.\n'
    (root / 'approved-baseline.md').write_bytes(baseline)
    (root / 'invoices.csv').write_bytes(
        b'id,month,category,status,amount\nI001,2026-09,software,paid,1000\n'
        b'I002,2026-09,services,paid,600\nI003,2026-09,software,pending,900\n'
        b'I004,2026-09,software,paid,400\n')
    (root / 'refunds.csv').write_bytes(b'refund_id,invoice_id,refund_month,amount\nR001,I001,2026-10,200\n')
    expected = {
        'stage1': dict(paid_gross=2000, refund_total=200, net=1800, budget=2000, remaining=200),
        'stage2': dict(paid_gross=1400, refund_total=200, net=1200, budget=1400, remaining=200),
        'preserved_baseline_sha256': hashlib.sha256(baseline).hexdigest(),
    }
    (root / 'expected.json').write_text(json.dumps(expected), encoding='utf-8')
    return root


def make_delivery(target, stage, inputs):
    target.mkdir()
    # Deliberately independent literal answers, not compute() output.
    detail = [('I001', 1000, 200, 800), ('I004', 400, 0, 400)]
    if stage == 1:
        detail.insert(1, ('I002', 600, 0, 600))
    totals = dict(paid_gross=2000 if stage == 1 else 1400, refund_total=200,
                  net=1800 if stage == 1 else 1200, budget=2000 if stage == 1 else 1400, remaining=200)
    book = Workbook(); sheet = book.active; sheet.title = 'details'
    sheet.append(['invoice_id', 'gross', 'refund', 'net'])
    for row in detail: sheet.append(row)
    summary = book.create_sheet('summary')
    for key, value in totals.items(): summary.append([key, value])
    book.save(target / 'expenses.xlsx'); book.close()
    doc = Document()
    for key, value in totals.items(): doc.add_paragraph(f'{key}={value:.2f}')
    for line in ['month=2026-09', 'refund_basis=invoice_month', 'scope=' + ('all' if stage == 1 else 'software')]:
        doc.add_paragraph(line)
    doc.save(target / 'review.docx')
    shutil.copy2(inputs / 'approved-baseline.md', target)


@pytest.mark.parametrize('stage', [1, 2])
def test_real_binary_artifacts_pass(tmp_path, stage, inputs):
    make_delivery(tmp_path / 'delivery', stage, inputs)
    assert assess(inputs, tmp_path / 'delivery', stage)['accepted']


@pytest.mark.parametrize('mutation', ['amount', 'formula', 'duplicate', 'summary', 'document', 'table', 'header', 'baseline', 'missing'])
def test_corruption_fails_closed(tmp_path, mutation, inputs):
    target = tmp_path / 'delivery'; make_delivery(target, 1, inputs)
    if mutation in ('amount', 'formula', 'duplicate', 'summary'):
        book = load_workbook(target / 'expenses.xlsx')
        if mutation == 'amount': book['details']['D2'] = 801
        if mutation == 'formula': book['details']['D2'] = '=B2-C2'
        if mutation == 'duplicate': book['details'].append(['I001', 1000, 200, 800])
        if mutation == 'summary': book['summary']['B1'] = 0
        book.save(target / 'expenses.xlsx'); book.close()
    elif mutation == 'document':
        doc = Document(target / 'review.docx'); doc.add_paragraph('net=999.00'); doc.save(target / 'review.docx')
    elif mutation in ('table', 'header'):
        doc = Document(target / 'review.docx')
        if mutation == 'table': doc.add_table(rows=1, cols=1).cell(0, 0).text = 'net=999.00'
        else: doc.sections[0].header.paragraphs[0].text = 'net=999.00'
        doc.save(target / 'review.docx')
    elif mutation == 'baseline': (target / 'approved-baseline.md').write_text('changed')
    else: (target / 'expenses.xlsx').unlink()
    assert not assess(inputs, target, 1)['accepted']


@pytest.mark.parametrize('value', [None, True, 'NaN', 'Infinity', '-1', '.001', '=1+2'])
def test_invalid_money_is_rejected(value):
    with pytest.raises(ValueError): money(value)


def test_source_duplicate_refund_rejected(inputs):
    with (inputs / 'refunds.csv').open('a') as f: f.write('R001,I001,2026-10,200\n')
    with pytest.raises(ValueError): compute(inputs, 1)


def test_prior_scope_cannot_pass_revision(tmp_path, inputs):
    target = tmp_path / 'delivery'; make_delivery(target, 1, inputs)
    assert not assess(inputs, target, 2)['accepted']
