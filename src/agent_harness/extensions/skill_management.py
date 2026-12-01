"""按账号管理技能版本，不执行下载的代码。"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import uuid
from filelock import FileLock
from agent_harness.extensions.skills import inspect_skill,import_skill,download_github_skill


def personal_library(data_dir,user_id):
    return Path(data_dir)/'user-skills'/hashlib.sha256(str(user_id).encode()).hexdigest()


def _name(value):
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}',value):raise ValueError('技能名称无效')
    return value


def _version(value):
    if not re.fullmatch(r'[0-9a-f]{64}',value):raise ValueError('版本或候选编号无效')
    return value


def latest_skill_commit(repository,subdirectory,fetch=None):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}',repository):raise ValueError('仓库必须使用owner/repository格式')
    if not subdirectory or '\\' in subdirectory or ':' in subdirectory or any(part in {'','.','..','.git'} for part in subdirectory.split('/')):raise ValueError('技能子目录无效')
    from urllib.parse import urlencode
    from urllib.request import Request,urlopen
    url=f'https://api.github.com/repos/{repository}/commits?'+urlencode({'path':subdirectory,'per_page':1})
    if fetch is None:
        with urlopen(Request(url,headers={'User-Agent':'Harness-Skill-Manager','Accept':'application/vnd.github+json'}),timeout=15) as response:
            body=response.read(100001)
    else:body=fetch(url)
    if len(body)>100000:raise ValueError('GitHub响应超过更新预算')
    result=json.loads(body)
    revision=result[0].get('sha') if isinstance(result,list) and result else None
    if not isinstance(revision,str) or not re.fullmatch(r'[0-9a-f]{40}',revision):raise ValueError('未找到该技能路径的可核验提交')
    return {'repository':repository,'subdirectory':subdirectory,'revision':revision,'source_url':url}


class SkillManager:
    def __init__(self,library,candidates):
        self.library=Path(library).resolve();self.candidates=Path(candidates).resolve()
        self.library.mkdir(parents=True,exist_ok=True);self.candidates.mkdir(parents=True,exist_ok=True)
        self.lock=FileLock(str(self.library/'.library.lock'),timeout=15)

    def _remove(self,path):
        path=Path(path).resolve()
        if not path.is_relative_to(self.library) or path==self.library:raise ValueError('技能路径不安全')
        if path.exists():shutil.rmtree(path)

    def _recover(self):
        marker=self.library/'.transaction.json'
        if not marker.exists():return
        transaction=json.loads(marker.read_text(encoding='utf-8'))
        target=self.library/_name(transaction['name'])
        if not re.fullmatch(r'\.retired-[0-9a-f]{32}',transaction['retired']) or not re.fullmatch(r'\.next-[0-9a-f]{32}',transaction['staged']):raise ValueError('技能事务无效')
        retired=self.library/transaction['retired'];staged=self.library/transaction['staged']
        if not target.exists() and retired.exists():os.replace(retired,target)
        self._remove(retired);self._remove(staged);marker.unlink()

    def inventory(self):
        with self.lock:
            self._recover()
            return [inspect_skill(folder.parent) for folder in sorted(self.library.glob('*/SKILL.md')) if not folder.parent.name.startswith('.')]

    def stage(self,source):
        info=inspect_skill(Path(source));candidate=info['sha256']
        destination=self.candidates/candidate
        if not (destination/info['name']).exists():import_skill(Path(source),destination)
        return {**info,'candidate_id':candidate,'active':False}

    def activate(self,candidate_id):
        root=self.candidates/_version(candidate_id)
        packages=list(root.glob('*/SKILL.md'))
        if len(packages)!=1:raise ValueError('候选必须且只能包含一个技能')
        source=packages[0].parent;info=inspect_skill(source)
        if info['sha256']!=candidate_id:raise ValueError('候选在校验后发生变化')
        name=_name(info['name']);target=self.library/name
        with self.lock:
            self._recover()
            if not target.exists() and len(list(self.library.glob('*/SKILL.md')))>=50:raise ValueError('个人技能数量上限为50')
            if target.exists():
                current=inspect_skill(target)
                if current['sha256']==candidate_id:return {**info,'active':True,'unchanged':True}
                backup=self.library/'.history'/name/current['sha256']
                if backup.exists() and inspect_skill(backup)['sha256']!=current['sha256']:self._remove(backup)
                if not backup.exists():shutil.copytree(target,backup)
            identity=uuid.uuid4().hex;staged=self.library/f'.next-{identity}';retired=self.library/f'.retired-{identity}'
            shutil.copytree(source,staged)
            marker=self.library/'.transaction.json'
            marker.write_text(json.dumps({'name':name,'staged':staged.name,'retired':retired.name}),encoding='utf-8')
            try:
                if target.exists():os.replace(target,retired)
                os.replace(staged,target)
            except Exception:
                self._recover();raise
            self._remove(retired);marker.unlink()
            return {**info,'active':True,'effective':'仅对后续任务生效；已有快照保持不变'}

    def versions(self,name):
        name=_name(name)
        with self.lock:
            self._recover()
            return [inspect_skill(path.parent) for path in sorted((self.library/'.history'/name).glob('*/SKILL.md'))]

    def rollback(self,name,version):
        source=self.library/'.history'/_name(name)/_version(version)
        if inspect_skill(source)['sha256']!=version:raise ValueError('归档技能内容在版本登记后发生变化')
        return self.activate(self.stage(source)['candidate_id'])

    def deactivate(self,name):
        target=self.library/_name(name)
        with self.lock:
            self._recover();info=inspect_skill(target)
            backup=self.library/'.history'/name/info['sha256']
            if not backup.exists():shutil.copytree(target,backup)
            self._remove(target)
            return {'name':name,'active':False,'recoverable_version':info['sha256']}


def snapshot_personal_skills(source,destination):
    if not Path(source).is_dir():return []
    manager=SkillManager(source,Path(destination)/'.candidates')
    with manager.lock:
        manager._recover();result=[]
        for path in sorted(Path(source).glob('*/SKILL.md')):
            info=inspect_skill(path.parent);target=Path(destination)/info['name']
            if target.exists():
                if not target.resolve().is_relative_to(Path(destination).resolve()) or target.resolve()==Path(destination).resolve():raise ValueError('快照路径不安全')
                shutil.rmtree(target)
            result.append(import_skill(path.parent,Path(destination)))
        return result


def management_tools(settings,workspace,ledger,user_id,run_id):
    from langchain_core.tools import tool
    manager=SkillManager(personal_library(settings.data_dir,user_id),workspace.root/'.harness'/'skill-candidates')
    @tool
    def list_skills()->dict:
        """列出个人技能版本及当前任务冻结的技能；更新个人技能只影响本账号之后的新任务。"""
        frozen=[inspect_skill(path.parent) for path in Path(settings.skills_dir).glob('*/SKILL.md')]
        return {'personal':manager.inventory(),'current_run':frozen}
    @tool
    def prepare_skill(name:str,description:str,instructions:str)->dict:
        """为本账号暂存可复用的Markdown技能候选；只校验，不启用，不执行脚本；启用需要审批。"""
        name=_name(name)
        if not description.strip() or len(description)>2000 or not instructions.strip() or len(instructions)>40000:raise ValueError('技能说明或指令无效')
        import yaml
        source=workspace.path('.harness/skill-drafts/'+uuid.uuid4().hex+'/'+name);source.mkdir(parents=True)
        (source/'SKILL.md').write_text('---\n'+yaml.safe_dump({'name':name,'description':description},allow_unicode=True)+'---\n'+instructions,encoding='utf-8')
        return manager.stage(source)
    @tool
    def download_skill_candidate(repository:str,subdirectory:str,revision:str)->dict:
        """下载并校验一个固定到完整40位提交的GitHub技能；仅暂存，不运行脚本，不安装依赖；通过联网查询选择真实来源与修订版本。"""
        destination=workspace.path('.harness/skill-downloads/'+uuid.uuid4().hex)
        info=download_github_skill(repository,subdirectory,revision,destination)
        return manager.stage(destination/info['name'])|{'source':info['source']}
    @tool
    def discover_skill_revision(repository:str,subdirectory:str)->dict:
        """调用GitHub官方提交接口，取得指定技能路径的真实完整提交；不安装，不执行脚本。"""
        return latest_skill_commit(repository,subdirectory)
    @tool
    def check_skill_update(name:str)->dict:
        """对照个人GitHub技能记录的来源，检查该路径最新提交；只返回候选修订，不自动启用。"""
        source=manager.library/_name(name)/'SOURCE.json'
        if not source.is_file():return {'name':name,'remote_source':False,'detail':'本地编写技能没有远程更新来源；可准备新版候选后启用。'}
        saved=json.loads(source.read_text(encoding='utf-8'))
        latest=latest_skill_commit(saved['repository'],saved['subdirectory'])
        return {'name':name,**latest,'installed_revision':saved['revision'],'update_available':latest['revision']!=saved['revision']}
    @tool
    def activate_skill(candidate_id:str)->dict:
        """启用已校验技能，仅用于本账号之后的新任务；更新时归档旧版本，不改变已有任务的技能快照。"""
        result=manager.activate(candidate_id);ledger.emit(run_id,'skill_management',action='activate',name=result['name'],version=result['sha256']);return result
    @tool
    def skill_versions(name:str)->list[dict]:
        """列出指定个人技能的归档版本，供显式回滚。"""
        return manager.versions(name)
    @tool
    def rollback_skill(name:str,version:str)->dict:
        """恢复个人技能版本；需要审批，只对后续新任务生效。"""
        result=manager.rollback(name,version);ledger.emit(run_id,'skill_management',action='rollback',name=name,version=version);return result
    @tool
    def deactivate_skill(name:str)->dict:
        """在后续任务中停用个人技能，并保留归档版本以便恢复。"""
        result=manager.deactivate(name);ledger.emit(run_id,'skill_management',action='deactivate',name=name,version=result['recoverable_version']);return result
    for item in [activate_skill,rollback_skill,deactivate_skill,prepare_skill,download_skill_candidate]:item.metadata={'mutating':True}
    for item in [list_skills,skill_versions,discover_skill_revision,check_skill_update]:item.metadata={'readonly':True}
    return [list_skills,prepare_skill,discover_skill_revision,check_skill_update,download_skill_candidate,activate_skill,skill_versions,rollback_skill,deactivate_skill]
