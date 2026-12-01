"""Offline runtime snapshots and hash-verified restore to a NEW directory.

Stop the service first. Raw backups can contain credentials in frozen config
and user files. Keep them confidential and outside source control. External
project .env and transient Redis auth keys are not collected by this tool.
PostgreSQL must be dumped/restored separately as documented in OPERATIONS.md.
"""
from pathlib import Path,PurePosixPath
import argparse
import hashlib
import json
import shutil
import os
import stat

def _digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def _assert_plain_tree(root: Path) -> None:
    def is_link(path):
        try:
            attrs=getattr(path.lstat(),'st_file_attributes',0)
            return path.is_symlink() or bool(attrs & getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',1024))
        except FileNotFoundError:
            return False
    if is_link(root):raise ValueError('Linked or reparse-point roots require separate review')
    for current,dirs,files in os.walk(root,followlinks=False):
        if any(is_link(Path(current)/name) for name in dirs+files):
            raise ValueError('Linked or reparse-point entries require separate review')


def snapshot_runtime(source: Path,output: Path) -> dict:
    source=Path(source).absolute();_assert_plain_tree(source)
    source=source.resolve();output=Path(output).resolve()
    if not source.is_dir() or output.exists() or output.is_relative_to(source) or source.is_relative_to(output):
        raise ValueError('Backup must be a new directory outside the runtime root')
    if any(p.is_symlink() for p in source.rglob('*')):
        raise ValueError('Symlinked runtime entries require separate review')
    output.mkdir(parents=True)
    shutil.copytree(source,output/'runtime')
    files=[{'path':p.relative_to(output/'runtime').as_posix(),'bytes':p.stat().st_size,'sha256':_digest(p)}
           for p in sorted((output/'runtime').rglob('*')) if p.is_file()]
    manifest={'format':1,'consistency':'service-stopped offline snapshot','files':files}
    (output/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    return manifest

def restore_runtime(backup: Path,target: Path) -> dict:
    backup=Path(backup).absolute();_assert_plain_tree(backup)
    backup=backup.resolve();target=Path(target).resolve();root=backup/'runtime'
    if not root.is_dir():raise ValueError('Backup runtime directory is missing')
    if target.exists() or target.is_relative_to(backup) or backup.is_relative_to(target):
        raise ValueError('Restore target must be a new directory outside the backup')
    manifest=json.loads((backup/'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('format')!=1 or not isinstance(manifest.get('files'),list):
        raise ValueError('Unsupported backup format')
    expected=set()
    for row in manifest['files']:
        name=row['path'];parts=PurePosixPath(name).parts
        if not parts or name.startswith('/') or ':' in name or '\\' in name or any(x in {'.','..'} for x in parts) or name in expected:
            raise ValueError('Unsafe or duplicate manifest path')
        p=(root/name).resolve()
        if not p.is_relative_to(root.resolve()) or not p.is_file() or p.stat().st_size!=row['bytes'] or _digest(p)!=row['sha256']:
            raise ValueError('Backup content or digest mismatch')
        expected.add(name)
    actual={p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()}
    if actual!=expected or any(p.is_symlink() for p in root.rglob('*')):
        raise ValueError('Unexpected backup entries')
    shutil.copytree(root,target)
    return {'restored_files':len(expected),'verified':True}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['backup','restore'])
    parser.add_argument('source',type=Path);parser.add_argument('target',type=Path)
    parser.add_argument('--service-stopped',action='store_true',help='Confirm service and workers are stopped for an offline-consistent snapshot')
    args=parser.parse_args()
    if not args.service_stopped:parser.error('Stop service/workers and pass --service-stopped; live consistency is not claimed')
    result=snapshot_runtime(args.source,args.target) if args.action=='backup' else restore_runtime(args.source,args.target)
    print(json.dumps({'files':len(result['files'])} if 'files' in result else result))

if __name__=='__main__':main()
