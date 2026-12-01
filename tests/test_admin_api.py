"""通过完整应用验证后台权限、角色恢复与提示词配置并发保护。"""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from agent_harness.app.api import create_app
from agent_harness.auth.service import AuthService
from agent_harness.tasks.contracts import ModelConfig, Settings
from agent_harness.engine.runtime import Harness
from auth_store import RevocationStore
from test_auth import settings as auth_settings


@pytest.fixture
def client_parts(tmp_path):
    owner = SimpleNamespace(id=uuid4(), email='access-owner@local', auth_type='access_token')
    async def get_user(user_id):
        return owner if user_id == owner.id else None
    async def list_access_users(offset=0, limit=50):
        return {'items': [], 'total': 0, 'offset': offset, 'limit': limit}
    repository = SimpleNamespace(get_user=get_user, list_access_users=list_access_users)
    auth = AuthService(auth_settings(), repository, RevocationStore())
    harness = Harness(Settings(data_dir=str(tmp_path), skills_dir=str(tmp_path/'skills'),
        model=ModelConfig(model='test', base_url='http://localhost/v1'), console_events=False))
    @asynccontextmanager
    async def resources():
        yield SimpleNamespace(repository=repository, auth_service=auth, checkpointer=object())
    app = create_app(harness, auth_settings(), resource_context=resources)
    admin = {'Authorization': 'Bearer '+auth.issue_token(UUID('00000000-0000-0000-0000-000000005145'), 'admin@local', 'admin')}
    user = {'Authorization': 'Bearer '+auth.issue_token(owner.id, owner.email)}
    with TestClient(app) as client:
        yield client, app, admin, user


def test_regular_user_and_anonymous_cannot_use_any_admin_endpoint(client_parts):
    client, app, _, user = client_parts
    target = str(uuid4())
    endpoints = [('GET','/api/admin/prompts',None), ('PUT','/api/admin/prompts',{'version':'old','prompts':{'executor':'test'}}),
        ('GET','/api/admin/access-users',None), ('PATCH',f'/api/admin/access-users/{target}',{'enabled':False}),
        ('DELETE',f'/api/admin/access-users/{target}',None), ('DELETE','/api/admin/access-users',None)]
    for method,path,body in endpoints:
        for headers,status in [({},401),(user,403)]:
            response=client.request(method,path,headers=headers,json=body)
            assert response.status_code == status, (method,path,response.text)
    assert not app.state.prompt_store.path.exists()


def test_admin_prompt_save_and_conflict_are_real_and_do_not_overwrite(client_parts):
    client, app, admin, _ = client_parts
    initial=client.get('/api/admin/prompts',headers=admin)
    assert initial.status_code==200
    original=initial.json()
    body={'version':original['version'],'prompts':{item['key']:item['content'] for item in original['items']}}
    body['prompts']['executor'] += '\n管理配置测试：先说明结果。'
    saved=client.put('/api/admin/prompts',headers=admin,json=body)
    assert saved.status_code==200, saved.text
    assert saved.json()['saved'] and saved.json()['version']!=original['version']
    stale=client.put('/api/admin/prompts',headers=admin,json=body)
    assert stale.status_code==409
    assert app.state.prompt_store.load()['version']==saved.json()['version']
    invalid={**body,'version':saved.json()['version'],'prompts':{'unknown':'不能新增内部字段'}}
    assert client.put('/api/admin/prompts',headers=admin,json=invalid).status_code==422


def test_role_identity_restores_for_both_roles_and_admin_list_is_paginated(client_parts):
    client, _, admin, user = client_parts
    assert client.get('/api/auth/me',headers=admin).json()['role']=='admin'
    restored=client.get('/api/auth/me',headers=user)
    assert restored.status_code==200 and restored.json()['role']=='user',restored.text
    listed=client.get('/api/admin/access-users?offset=0&limit=10',headers=admin)
    assert listed.status_code==200 and listed.json()['limit']==10
    assert client.get('/api/admin/access-users?limit=0',headers=admin).status_code==422
    assert client.get('/api/admin/access-users?limit=101',headers=admin).status_code==422


def test_admin_logout_revokes_management_access(client_parts):
    client, _, admin, _=client_parts
    assert client.post('/api/auth/logout',headers=admin).status_code==204
    assert client.get('/api/admin/prompts',headers=admin).status_code==401


def test_admin_user_routes_preserve_conflicts_and_report_actual_mutations(client_parts):
    from agent_harness.admin.users import AdminUsersError
    client, app, admin, _ = client_parts
    target=str(uuid4())
    seen=[]
    async def set_enabled(user_id, enabled):
        seen.append((str(user_id),enabled))
        return {'id':str(user_id),'enabled':enabled}
    async def delete_user(user_id):
        raise AdminUsersError(409,'用户仍有活动运行，请先停止任务')
    async def clear_users():
        return {'deleted':2,'skipped':[{'id':target,'reason':'用户仍有活动运行'}]}
    app.state.admin_users.set_enabled=set_enabled
    app.state.admin_users.delete_user=delete_user
    app.state.admin_users.clear_users=clear_users
    updated=client.patch('/api/admin/access-users/'+target,headers=admin,json={'enabled':False})
    assert updated.status_code==200 and updated.json()['enabled'] is False
    assert seen==[(target,False)]
    denied=client.delete('/api/admin/access-users/'+target,headers=admin)
    assert denied.status_code==409 and '活动运行' in denied.json()['detail']
    cleared=client.delete('/api/admin/access-users',headers=admin)
    assert cleared.status_code==200 and cleared.json()['deleted']==2 and len(cleared.json()['skipped'])==1
