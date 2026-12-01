"""Audit versioned/visible release files; output locations, never secret values."""
from pathlib import Path
import json
import re
import subprocess
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]


def main():
    result = subprocess.run(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
                            cwd=ROOT, check=True, stdout=subprocess.PIPE)
    names = sorted(set(name for name in result.stdout.decode('utf-8').split('\0') if name))
    patterns = {
        'private_key': re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'),
        'api_key': re.compile(r'\bsk-[A-Za-z0-9_-]{24,}\b'),
        'github_token': re.compile(r'\bgh[pousr]_[A-Za-z0-9]{30,}\b'),
    }
    issues = []
    allowed = {'.dockerignore','.github','.gitattributes','.gitignore','.env.example','README.md',
               'UPLOAD-CONTENTS.json','pyproject.toml','requirements.lock.txt','harness.yaml',
               'src','frontend','tests','skills','examples','evals','scripts','docs'}
    for name in names:
        parts = Path(name).parts
        if parts[0] not in allowed:
            issues.append({'path': name, 'rule': 'outside_company_review_scope'})
        if name.startswith('docs/superpowers/') or 'MEDEVIDENCE' in name or Path(name).name == 'reference-inventory.json':
            issues.append({'path': name, 'rule': 'development_archive_not_for_upload'})
        if (name == '.env' or (Path(name).name.startswith('.env.') and name != '.env.example')
                or parts[0] in {'runtime', 'output', 'tmp', '.venv', 'reference_material'}
                or 'node_modules' in parts or '__pycache__' in parts):
            issues.append({'path': name, 'rule': 'local_or_generated_file'})
            continue
        path = ROOT / name
        if not path.is_file():
            continue
        if path.stat().st_size > 10_000_000:
            issues.append({'path': name, 'rule': 'large_file_review_required'})
        try:
            text = path.read_text(encoding='utf-8')
        except (UnicodeError, OSError):
            continue
        if path.suffix == '.md' and 'evals/examples/' not in name:
            for link in re.findall(r'\]\(([^)]+)\)', text):
                link=link.split('#',1)[0].strip().strip('<>')
                if not link or re.match(r'[a-zA-Z][a-zA-Z0-9+.-]*:',link):continue
                if not (path.parent / unquote(link)).exists():
                    issues.append({'path':name,'rule':'missing_local_link','target':link})
        for number, line in enumerate(text.splitlines(), 1):
            for rule, pattern in patterns.items():
                if pattern.search(line):
                    issues.append({'path': name, 'line': number, 'rule': rule})
    print(json.dumps({'files': len(names), 'issues': issues,
                      'scope': 'Common key formats and local-data paths; not an exhaustive secret scanner'}, indent=2))
    return 1 if issues else 0


if __name__ == '__main__':
    raise SystemExit(main())
