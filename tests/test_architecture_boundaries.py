"""Keep shared configuration below HTTP and orchestration responsibilities focused."""
import ast,importlib,pickle
from pathlib import Path
import agent_harness

ROOT=Path(agent_harness.__file__).parent

def test_auth_has_no_dependency_on_http_application_package():
    for path in (ROOT/'auth').glob('*.py'):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node,ast.ImportFrom):
                assert not (node.module or '').startswith('agent_harness.app'),str(path)

def test_shared_service_config_preserves_both_historical_imports():
    canonical=importlib.import_module('agent_harness.infrastructure.config')
    assert importlib.import_module('agent_harness.app.config') is canonical
    assert importlib.import_module('agent_harness.service_config') is canonical
    assert pickle.loads(b'cagent_harness.app.config\nServiceSettings\n.') is canonical.ServiceSettings

def test_service_delegates_separate_conversation_responsibilities():
    service=importlib.import_module('agent_harness.conversations.service')
    targets={'model_providers':['build_model_route_provider','build_model_requirements_provider','build_model_responder'],
             'revisions':['retry_without_changes','revision_outputs'],
             'delivery':['delivered_artifacts','run_delivery'],'jobs':['ApplicationJobs']}
    for module,names in targets.items():
        target=importlib.import_module('agent_harness.conversations.'+module)
        for name in names:assert getattr(service,name) is getattr(target,name)
    definitions={n.name for n in ast.parse((ROOT/'conversations/service.py').read_text(encoding='utf-8')).body if isinstance(n,(ast.FunctionDef,ast.ClassDef))}
    assert not definitions.intersection({name for names in targets.values() for name in names})
