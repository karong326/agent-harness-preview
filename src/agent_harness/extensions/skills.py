"""本地 Skill 包校验、导入与运行快照。

CLI 可导入包含 SKILL.md 的目录；创建 run 时 snapshot_skills 固定技能文件和哈希，
后续重启不受全局技能修改影响。只加载 name/description 供框架按需读取正文，
不把整个技能库拼入 Prompt；代码文件仅语法检查，不将静态检查宣称为安全沙箱。
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
import shutil
import io
import stat
import tempfile
import zipfile
from urllib.request import Request, urlopen
from pathlib import Path

import yaml


def inspect_skill(folder: Path) -> dict:
    if folder.is_symlink():raise ValueError('技能不允许包含符号链接')
    text = (folder / "SKILL.md").read_text(encoding="utf-8")
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.S)
    if not match:
        raise ValueError("SKILL.md必须包含YAML头部")
    meta = yaml.safe_load(match.group(1))
    if not isinstance(meta, dict) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", str(meta.get("name", ""))):
        raise ValueError("技能名称无效")
    if not isinstance(meta.get("description"), str) or not meta["description"].strip():
        raise ValueError("技能必须提供说明")
    files, total = {}, 0
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            raise ValueError("技能不允许包含符号链接")
        if not path.is_file():
            continue
        rel = path.relative_to(folder).as_posix()
        if any(p.startswith(".") or p == "__pycache__" for p in path.relative_to(folder).parts):
            continue
        data = path.read_bytes()
        total += len(data)
        if total > 8_000_000:
            raise ValueError("技能超过8 MB")
        if path.suffix == ".py":
            ast.parse(data.decode("utf-8"), filename=rel)
        files[rel] = hashlib.sha256(data).hexdigest()
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    return {"name": meta["name"], "description": meta["description"], "sha256": digest, "files": files}


def import_skill(source: Path, destination: Path) -> dict:
    info = inspect_skill(source)
    target = destination / info["name"]
    if target.exists():
        if inspect_skill(target)["sha256"] == info["sha256"]:
            return info
        raise ValueError("已存在同名但内容不同的技能；请显式审查或编辑已有技能")
    for rel in info["files"]:
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / rel, path)
    return info


def snapshot_skills(source: Path, destination: Path) -> list[dict]:
    result = []
    if source.is_dir():
        for skill in sorted(source.glob("*/SKILL.md")):
            result.append(import_skill(skill.parent, destination))
    destination.mkdir(parents=True, exist_ok=True)
    return result


def _fetch_skill_archive(url: str) -> bytes:
    with urlopen(Request(url,headers={'User-Agent':'Harness-Skill-Installer/1.0'}),timeout=30) as response:
        data=response.read(8_000_001)
    if len(data)>8_000_000:
        raise ValueError('下载内容超过8 MB')
    return data


def download_github_skill(repository: str, subdirectory: str, revision: str, destination: Path, *, fetch=None) -> dict:
    """由操作者控制的GitHub导入，固定到完整提交；不执行脚本，不安装依赖。"""
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}',repository):
        raise ValueError('仓库必须使用owner/repository格式')
    if not re.fullmatch(r'[0-9a-f]{40}',revision):
        raise ValueError('修订版本必须是完整的40位Git提交SHA')
    if not subdirectory or any(part in {'','.','..','.git'} for part in subdirectory.split('/')) or '\\' in subdirectory or ':' in subdirectory:
        raise ValueError('子目录必须是技能的相对目录')
    url=f'https://codeload.github.com/{repository}/zip/{revision}'
    data=(fetch or _fetch_skill_archive)(url)
    if len(data)>8_000_000:
        raise ValueError('下载内容超过8 MB')
    provenance={'repository':repository,'revision':revision,'subdirectory':subdirectory,
                'download_url':url,'archive_sha256':hashlib.sha256(data).hexdigest()}
    with tempfile.TemporaryDirectory(prefix='harness-skill-') as staging:
        root=Path(staging).resolve(); count=0; total=0
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for item in archive.infolist():
                parts=item.filename.split('/',1)
                if len(parts)!=2 or not parts[1].startswith(subdirectory+'/'):
                    continue
                relative=parts[1][len(subdirectory)+1:]
                if item.is_dir(): continue
                if not relative or '\\' in relative or ':' in relative or any(p in {'','.','..'} for p in relative.split('/')):
                    raise ValueError('归档路径不安全')
                if stat.S_ISLNK(item.external_attr>>16):
                    raise ValueError('技能不允许包含符号链接')
                count+=1; total+=item.file_size
                if total>8_000_000 or count>200:
                    raise ValueError('技能超过8 MB或200个文件')
                target=(root/relative).resolve()
                if not target.is_relative_to(root): raise ValueError('归档路径不安全')
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_bytes(archive.read(item))
        if not (root/'SKILL.md').is_file():
            raise ValueError('所选目录未包含SKILL.md')
        (root/'SOURCE.json').write_text(json.dumps(provenance,ensure_ascii=False,indent=2),encoding='utf-8')
        result=import_skill(root,destination)
    return result | {'source':provenance}
