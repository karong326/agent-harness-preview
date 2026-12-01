"""Read-only local preflight. Never prints credentials or makes model calls."""
import argparse
import importlib.util
import json
from pathlib import Path
import socket
import sys
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=ROOT / 'harness.yaml')
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--url', help='Optional running service base URL to check')
    args = parser.parse_args()
    checks = {'python_3_12_or_newer': sys.version_info >= (3, 12),
              'package_importable': importlib.util.find_spec('agent_harness') is not None,
              'config_file': args.config.is_file(),
              'local_env_file': args.config.with_name('.env').is_file()}
    spec = importlib.util.find_spec('agent_harness')
    checks['source_matches_project'] = bool(spec and spec.origin and
        Path(spec.origin).resolve() == ROOT / 'src' / 'agent_harness' / '__init__.py')
    # .env is optional when the service manager supplies the environment.
    required = ['python_3_12_or_newer', 'package_importable', 'source_matches_project', 'config_file']
    try:
        from agent_harness.tasks.contracts import load_settings
        from agent_harness.infrastructure.config import ServiceSettings
        from agent_harness.app.assets import web_build_ready
        load_settings(args.config)
        ServiceSettings.from_env(args.config.with_name('.env'))
        checks['configuration_valid'] = True
        checks['frontend_build'] = web_build_ready()
    except Exception as error:
        checks['configuration_valid'] = False
        checks['error_type'] = type(error).__name__
        checks['help'] = 'See README.md; no credential values are included in this report.'
    required += ['configuration_valid', 'frontend_build']
    if args.url:
        try:
            with urlopen(args.url.rstrip('/') + '/health/ready', timeout=5) as response:
                health = json.load(response)
            checks['service_ready'] = (health.get('status') == 'ready' and
                                       all(health.get('components', {}).values()))
        except Exception:
            checks['service_ready'] = False
        required.append('service_ready')
    else:
        with socket.socket() as probe:
            checks['port_available'] = probe.connect_ex(('127.0.0.1', args.port)) != 0
        required.append('port_available')
    checks['ok'] = all(checks.get(key) is True for key in required)
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    return 0 if checks['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
