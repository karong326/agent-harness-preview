"""Scoring version and location-independent evidence fingerprints."""
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import sys

SCORER_VERSION = "deterministic-v2"


def source_fingerprint():
    root=Path(__file__).resolve().parents[1]
    content=[(p.relative_to(root).as_posix(),hashlib.sha256(p.read_text(encoding="utf-8").encode()).hexdigest())
             for p in sorted(root.rglob("*.py"))]
    return hashlib.sha256(json.dumps(content,ensure_ascii=False).encode()).hexdigest()


def runtime_fingerprint():
    versions=sorted((d.metadata.get("Name", "").lower(),d.version) for d in importlib.metadata.distributions())
    value={"python":list(sys.version_info[:3]),"platform":platform.system(),"packages":versions}
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
