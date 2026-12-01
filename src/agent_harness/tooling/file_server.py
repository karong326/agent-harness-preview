"""通过真实stdio MCP进程提供限定在当前任务范围内的文件工具。"""
import json
import shutil
import hashlib
import os
import uuid
from pathlib import Path
from mcp.server.fastmcp import FastMCP
from agent_harness.artifacts.workspace import Workspace

server=FastMCP('harness-task-files')

def workspace():
    root=os.environ.get('HARNESS_MCP_WORKSPACE')
    if not root: raise ValueError('必须提供任务工作区')
    return Workspace(root)

def user_file(name):
    area=workspace();path=area.path(name)
    if path==area.root or path.relative_to(area.root).parts[0].casefold()=='.harness':
        raise ValueError('内部文件不是用户交付文件')
    if not path.is_file() or path.is_symlink(): raise ValueError('文件不存在')
    return area,path

def archived_paths(area):
    trash=area.path('.harness/trash')
    paths=[]
    if trash.is_dir():
        for record in trash.glob('*.json'):
            if record.is_symlink():
                raise ValueError('归档记录无效')
            identifier=record.stem
            if len(identifier)==32 and all(c in '0123456789abcdef' for c in identifier) and area.path('.harness/trash/'+identifier).is_file():
                data=json.loads(record.read_text(encoding='utf-8'))
                path=data['path']
                area.path(path)
                paths.append(path)
    return paths


def matches_archived_content(area,path,content):
    """识别后续修订重新加载的旧版解析资料。"""
    trash=area.path('.harness/trash')
    if not trash.is_dir(): return False
    expected=hashlib.sha256(content.encode('utf-8')).digest()
    for record in trash.glob('*.json'):
        if record.is_symlink(): raise ValueError('归档记录无效')
        if json.loads(record.read_text(encoding='utf-8')).get('path')!=path: continue
        identifier=record.stem
        if len(identifier)!=32 or any(c not in '0123456789abcdef' for c in identifier): continue
        original=area.path('.harness/trash/'+identifier)
        if not original.is_file(): continue
        digest=hashlib.sha256()
        with original.open('rb') as reader:
            for block in iter(lambda:reader.read(65536),b''): digest.update(block)
        if digest.digest()==expected: return True
    return False


def carry_archive(source,destination):
    """启动修订任务前复制可信前序任务的恢复文件。"""
    trash=source.path('.harness/trash')
    if not trash.is_dir():
        return
    for item in trash.iterdir():
        identifier=item.stem if item.suffix=='.json' else item.name
        if len(identifier)!=32 or any(c not in '0123456789abcdef' for c in identifier):
            raise ValueError('归档编号无效')
        if item.is_symlink() or not item.is_file():
            raise ValueError('归档文件无效')
        original=source.path('.harness/trash/'+item.name)
        target=destination.path('.harness/trash/'+item.name)
        target.parent.mkdir(parents=True,exist_ok=True)
        with original.open('rb') as reader,target.open('xb') as writer:
            shutil.copyfileobj(reader,writer,65536)



def carry_revision_drafts(source,destination,source_run_id,paths):
    """把受信任前序运行的旧稿复制为普通可读文件，不改动原运行。"""
    if len(source_run_id)!=32 or any(c not in '0123456789abcdef' for c in source_run_id):
        raise ValueError('历史运行编号无效')
    candidates=[]
    history=source.path('prior-drafts')
    if history.is_dir():
        for file in sorted(history.rglob('*')):
            if not file.is_file():continue
            name=file.relative_to(source.root).as_posix()
            if name=='prior-drafts/版本索引.json':continue
            candidates.append((name,name))
    for path in dict.fromkeys(paths):
        if not path or path.replace('\\','/').startswith(('prior-drafts/','.harness/')):continue
        candidates.append((path,'prior-drafts/'+source_run_id+'/'+path.lstrip('/')))
    artifacts=[];omitted=[];total=0
    for original,name in candidates:
        raw=source.root/original
        file=source.path(original)
        if raw.is_symlink():raise ValueError('历史文件不能是符号链接')
        if not file.is_file():continue
        size=file.stat().st_size
        if size>8_000_000 or total+size>32_000_000 or len(artifacts)>=100:
            omitted.append(name);continue
        data=file.read_bytes();digest=hashlib.sha256(data).hexdigest()
        target=destination.path(name)
        if target.exists():
            if not target.is_file() or destination.describe(target)['sha256']!=digest:
                raise ValueError('历史副本路径已存在不同内容：'+name)
        else:destination.write_bytes(name,data)
        artifacts.append({'path':name,'sha256':digest,'bytes':len(data)});total+=len(data)
    result={'source_run_id':source_run_id,'artifacts':artifacts,'omitted':omitted}
    content=json.dumps(result,ensure_ascii=False,indent=2)
    index=destination.path('prior-drafts/版本索引.json')
    if index.exists() and index.read_text(encoding='utf-8')!=content:
        raise ValueError('历史副本索引已存在不同内容')
    if not index.exists():destination.write('prior-drafts/版本索引.json',content)
    return result


def move_exclusive(source,target):
    if os.name=='nt':
        source.rename(target)
    else:
        os.link(source,target)
        source.unlink()

@server.tool()
def file_details(path: str) -> dict:
    """检查任务文件的相对路径、字节大小与SHA256，不修改文件。"""
    area,target=user_file(path)
    digest=hashlib.sha256()
    with target.open('rb') as stream:
        for block in iter(lambda:stream.read(65536),b''):
            digest.update(block)
    return {'path':target.relative_to(area.root).as_posix(),'bytes':target.stat().st_size,
            'sha256':digest.hexdigest()}

@server.tool()
def find_in_files(query: str) -> dict:
    """在任务文本文件中查找原文；结果受数量限制并明确报告截断，不写入文件。"""
    if not query or len(query)>200: raise ValueError('查询文本必须为1至200个字符')
    area=workspace();matches=[];examined=0;truncated=False
    for visited,path in enumerate(area.root.rglob('*'),1):
        if visited>1000:
            truncated=True;break
        if path.is_symlink() or not path.is_file() or any(p.casefold()=='.harness' for p in path.relative_to(area.root).parts): continue
        if path.suffix.lower() not in {'.md','.txt','.json','.csv','.tsv','.html'}: continue
        examined+=1
        if examined>100:
            truncated=True;break
        if path.stat().st_size>2_000_000:
            truncated=True;continue
        target=area.path(path.relative_to(area.root).as_posix())
        for number,line in enumerate(target.read_text(encoding='utf-8',errors='replace').splitlines(),1):
            if query in line:
                if len(matches)>=50: truncated=True;break
                matches.append({'path':target.relative_to(area.root).as_posix(),'line':number,'text':line[:400]})
        if len(matches)>=50:
            truncated=True;break
    return {'matches':matches,'truncated':truncated}

@server.tool()
def move_file(source: str, destination: str) -> dict:
    """审批后重命名或移动任务文件，不覆盖已有文件。"""
    area,old=user_file(source);new=area.path(destination)
    area.assert_mutable(source);area.assert_mutable(destination)
    if new==area.root or new.relative_to(area.root).parts[0].casefold()=='.harness':
        raise ValueError('目标路径无效')
    if new.exists(): raise ValueError('目标文件已存在')
    new.parent.mkdir(parents=True,exist_ok=True);move_exclusive(old,new)
    return {'source':source,'destination':new.relative_to(area.root).as_posix()}

@server.tool()
def archive_file(path: str) -> dict:
    """审批后以可恢复方式移除任务文件，并返回恢复编号。"""
    area,old=user_file(path);identifier=uuid.uuid4().hex
    area.assert_mutable(path)
    target=area.path('.harness/trash/'+identifier)
    target.parent.mkdir(parents=True,exist_ok=True);move_exclusive(old,target)
    area.path('.harness/trash/'+identifier+'.json').write_text(json.dumps({'path':path},ensure_ascii=False),encoding='utf-8')
    return {'path':path,'recovery_id':identifier,'recoverable':True}


def archive_manifest(area, paths):
    """先校验整批精确目标，保留零字节文件，不扩展目录或通配符。"""
    if not isinstance(paths,list) or not 1 <= len(paths) <= 20:
        raise ValueError('每批必须明确列出1至20个文件')
    manifest=[];seen=set()
    for name in paths:
        if not isinstance(name,str) or not name.strip():
            raise ValueError('必须提供文件相对路径')
        path=area.path(name)
        relative=path.relative_to(area.root).as_posix()
        if path==area.root or relative.split('/')[0].casefold()=='.harness':
            raise ValueError('内部文件不是用户交付文件')
        if relative.casefold() in seen:
            raise ValueError('批量归档不能重复列出同一个文件')
        seen.add(relative.casefold())
        if not path.is_file() or (area.root/name.lstrip('/')).is_symlink():
            raise ValueError('文件不存在：'+name)
        area.assert_mutable(relative)
        manifest.append(area.describe(path))
    return manifest


@server.tool()
def archive_files(paths: list[str]) -> dict:
    """多份文件优先使用本工具：一次列明1至20个精确路径，一次审批后批量归档。
    不接受目录或通配符，不覆盖文件；每份返回独立恢复编号。执行中出错即停止，报告已归档和未处理的文件。
    """
    manifest=archive_manifest(workspace(),paths)
    archived=[]
    for index,item in enumerate(manifest):
        try:
            archived.append(archive_file(item['path']))
        except (OSError,ValueError) as error:
            raise ValueError('批量归档中断；请先核对已归档文件，不能整批盲目重试：'+json.dumps({
                'archived':archived,'remaining':[v['path'] for v in manifest[index:]],
                'error':type(error).__name__},ensure_ascii=False)) from error
    return {'archived':archived,'recoverable':True}

@server.tool()
def restore_file(recovery_id: str, destination: str) -> dict:
    """审批后恢复已归档的任务文件，不覆盖目标文件。"""
    if len(recovery_id)!=32 or any(c not in '0123456789abcdef' for c in recovery_id):
        raise ValueError('恢复编号无效')
    area=workspace();source=area.path('.harness/trash/'+recovery_id);target=area.path(destination)
    area.assert_mutable(destination)
    if target==area.root or target.relative_to(area.root).parts[0].casefold()=='.harness':
        raise ValueError('目标路径无效')
    if target.exists() or not source.is_file(): raise ValueError('恢复来源或目标不可用')
    target.parent.mkdir(parents=True,exist_ok=True);move_exclusive(source,target)
    return {'path':target.relative_to(area.root).as_posix(),'restored':True}

if __name__=='__main__': server.run(transport='stdio')
