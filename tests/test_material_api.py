import hashlib
import time
from test_conversation_api import app_parts, app_client, identities
from agent_harness.conversations.task_requirements import TaskRequirements

def settled(client, headers, material_id):
    deadline=time.monotonic()+5
    while time.monotonic()<deadline:
        row=client.get('/api/materials/'+material_id,headers=headers).json()
        if row['status'] in {'ready','failed'}: return row
        time.sleep(.01)
    raise AssertionError('parse did not settle')

def test_upload_original_parsed_content_and_owner_isolation(app_client, identities):
    raw=b'id,amount\r\n001,12.50\r\n'
    response=app_client.post('/api/materials',headers=identities.alice_headers,files={'file':('orders.csv',raw,'text/csv')})
    assert response.status_code==202
    row=settled(app_client,identities.alice_headers,response.json()['id'])
    assert row['status']=='ready'
    assert row['content']==raw.decode()
    assert row['sha256']==hashlib.sha256(raw).hexdigest()
    for suffix in ['', '/source','/parsed']:
        assert app_client.get('/api/materials/'+row['id']+suffix,headers=identities.bob_headers).status_code==404
    assert app_client.get('/api/materials/'+row['id']+'/source',headers=identities.alice_headers).content==raw
    assert app_client.get('/api/materials/'+row['id']+'/parsed',headers=identities.alice_headers).content==raw
    assert app_client.post('/api/materials/'+row['id']+'/retry',headers=identities.alice_headers).status_code==409
    service=app_client.app.state.material_service
    requirements=TaskRequirements(objective='Verify',material_ids=[row['id']],inputs={'orders.csv':'forged'})
    assert service.resolve(identities.alice,requirements).inputs['orders.csv']==raw.decode()
    import pytest
    with pytest.raises(ValueError):service.resolve(identities.bob,requirements)

def test_upload_limits_empty_and_path_rejection(app_client,identities,monkeypatch):
    for name,raw in [('../escape.txt',b'x'),('tool.exe',b'x'),('empty.txt',b'')]:
        assert app_client.post('/api/materials',headers=identities.alice_headers,files={'file':(name,raw)}).status_code==400
    monkeypatch.setattr('agent_harness.materials.router.MAX_UPLOAD_BYTES',2)
    assert app_client.post('/api/materials',headers=identities.alice_headers,files={'file':('large.txt',b'123')}).status_code==413

def test_failed_parse_retries_retained_source(app_client,identities):
    service=app_client.app.state.material_service; calls=[]
    def loader(source, token):
        calls.append(source.read_bytes())
        if len(calls)==1: raise RuntimeError('secret remote connection error')
        return {'text':'parsed','parser':'mock','input_path':'retry.txt'}
    service.loader=loader
    first=app_client.post('/api/materials',headers=identities.alice_headers,files={'file':('retry.txt',b'original')}).json()
    row=settled(app_client,identities.alice_headers,first['id'])
    assert row['status']=='failed' and row['retryable']
    assert 'secret' not in str(row)
    assert app_client.post('/api/materials/'+row['id']+'/retry',headers=identities.alice_headers).status_code==202
    row=settled(app_client,identities.alice_headers,row['id'])
    assert row['status']=='ready' and row['content']=='parsed'
    assert calls==[b'original',b'original']

def test_changed_parse_cache_cannot_be_submitted_as_original_material(app_client,identities):
    response=app_client.post('/api/materials',headers=identities.alice_headers,files={'file':('source.txt',b'original')})
    ready=settled(app_client,identities.alice_headers,response.json()['id'])
    service=app_client.app.state.material_service
    row=service.store.get(str(identities.alice),ready['id'])
    (service.store.directory(row)/'parsed.txt').write_text('tampered',encoding='utf-8')
    import pytest
    with pytest.raises(ValueError):service.resolve(identities.alice,TaskRequirements(objective='Verify',material_ids=[ready['id']]))
    assert app_client.get('/api/materials/'+ready['id']+'/parsed',headers=identities.alice_headers).status_code==409


def test_two_materials_with_same_parsed_path_never_silently_overwrite(app_client,identities):
    service = app_client.app.state.material_service
    service.loader = lambda source, token: {'text':source.read_text(), 'parser':'mock','input_path':'report.docx.md'}
    rows = []
    for name, content in [('report.docx',b'DOCX CONTENT'),('report.docx.md',b'TEXT CONTENT')]:
        response=app_client.post('/api/materials',headers=identities.alice_headers,files={'file':(name,content)})
        rows.append(settled(app_client,identities.alice_headers,response.json()['id']))
    import pytest
    with pytest.raises(ValueError,match='重复'):
        service.resolve(identities.alice,TaskRequirements(objective='Compare',material_ids=[row['id'] for row in rows]))
