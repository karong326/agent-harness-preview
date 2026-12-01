from pathlib import Path
from uuid import uuid4
import json
import pytest

from agent_harness.materials.loader import load_material
from agent_harness.materials.store import MaterialStore


def test_text_and_table_loading_preserves_values(tmp_path):
    source = tmp_path / 'orders.csv'
    source.write_bytes(b'id,amount\n001,12.50\n')
    parsed = load_material(source, '')
    assert parsed['text'] == 'id,amount\n001,12.50\n'
    assert parsed['parser'] == 'text'


def test_xlsx_preserves_sheets_coordinates_formula_and_missing_cache(tmp_path):
    from openpyxl import Workbook
    book = Workbook(); sheet = book.active; sheet.title = 'Stock'
    sheet.append(['Code', 'Qty', 'Calculated']); sheet.append(['001', 12.5, '=B2*2'])
    book.create_sheet('Reserved').append(['Qty', 3])
    path = tmp_path / 'stock.xlsx'; book.save(path)
    parsed = load_material(path, '')
    result = json.loads(parsed['text'])
    assert [item['name'] for item in result['sheets']] == ['Stock', 'Reserved']
    cells = result['sheets'][0]['cells']
    assert next(c for c in cells if c['address'] == 'A2')['value'] == '001'
    formula = next(c for c in cells if c['address'] == 'C2')
    assert formula['formula'] == '=B2*2'
    assert formula['cached_value'] is None
    assert 'warning' in result


def test_complex_documents_require_token_and_use_parser(tmp_path):
    path = tmp_path / 'report.docx'; path.write_bytes(b'office-test')
    with pytest.raises(ValueError, match='MinerU'):
        load_material(path, '')
    called = []
    parsed = load_material(path, 'configured', remote=lambda p,t: called.append((p,t)) or '# report')
    assert parsed['text'] == '# report'
    assert called == [(path, 'configured')]


def test_material_owner_retry_and_restart_state(tmp_path):
    store = MaterialStore(tmp_path); owner, other = str(uuid4()), str(uuid4())
    row = store.create(owner, 'report.pdf')
    assert store.get(other, row['id']) is None
    assert store.claim_retry(owner, row['id']) is None
    store.update(row['id'], status='failed', error='Temporary failure', source_ready=True)
    assert store.claim_retry(other, row['id']) is None
    assert store.claim_retry(owner, row['id'])['status'] == 'queued'
    assert store.claim_retry(owner, row['id']) is None
    store.recover()
    assert store.get(owner, row['id'])['status'] == 'failed'
    assert '重启' in store.get(owner, row['id'])['error']


def test_binary_and_unknown_files_are_not_decoded_as_text(tmp_path):
    path = tmp_path / 'binary.txt'; path.write_bytes(b'\xff\x00')
    with pytest.raises(ValueError): load_material(path, '')
    unknown = tmp_path / 'file.exe'; unknown.write_bytes(b'anything')
    with pytest.raises(ValueError): load_material(unknown, '')
