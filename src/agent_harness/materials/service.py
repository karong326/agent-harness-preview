'应用持有的解析任务保留原文件和明确的重试状态。'
import asyncio
import hashlib
import logging
import os
from agent_harness.materials.loader import load_material
from agent_harness.materials.store import MaterialStore
from agent_harness.conversations.service import ApplicationJobs
from agent_harness.artifacts.workspace import Workspace

logger = logging.getLogger(__name__)


class MaterialService:
    def __init__(self, root, *, loader=load_material):
        self.store = MaterialStore(root); self.loader = loader
        self.jobs = ApplicationJobs(); self.slots = asyncio.Semaphore(2)

    def start(self, row):
        self.jobs.start_once(row['id'],lambda: self.parse(row))

    async def parse(self, row):
        async with self.slots:
            self.store.update(row['id'],status='parsing',error=None)
            try:
                directory = self.store.directory(row)
                source = self.store.source(row)
                if hashlib.sha256(source.read_bytes()).hexdigest() != row['sha256']:
                    raise ValueError('原文件内容发生变化，请重新添加')
                result = await asyncio.to_thread(self.loader,source,os.getenv('HARNESS_MINERU_TOKEN',''))
                Workspace(directory).write('parsed.txt',result['text'])
                self.store.update(row['id'],status='ready',parser=result['parser'],
                    input_path=result['input_path'],parsed_bytes=len(result['text'].encode('utf-8')),
                    parsed_sha256=hashlib.sha256(result['text'].encode('utf-8')).hexdigest())
            except Exception as exc:
                # 绝不向浏览器返回远程错误、URL 或凭证。
                safe = str(exc) if isinstance(exc,ValueError) and not row['filename'].lower().endswith(('.pdf','.doc','.docx','.ppt','.pptx','.xls','.html','.htm')) else '文档解析未完成，请检查文件、解析服务配置或额度，然后重试'
                self.store.update(row['id'],status='failed',error=safe)
                logger.warning('资料解析失败：id=%s error_type=%s',row['id'],type(exc).__name__)

    def public(self, row):
        fields = ('id','filename','status','error','parser','input_path','bytes','sha256','parsed_bytes','parsed_sha256')
        result = {key:row[key] for key in fields if key in row}
        if row['status'] == 'ready':
            parsed = (self.store.directory(row) / 'parsed.txt')
            data = parsed.read_bytes() if parsed.is_file() else b''
            if hashlib.sha256(data).hexdigest() != row['parsed_sha256']:
                failed = self.store.update(row['id'],status='failed',error='解析结果已变化或丢失，请重新解析原文件')
                return self.public(failed)
            result['content'] = data.decode('utf-8')
            result['provenance'] = {'source_id':row['id'],'filename':row['filename'],
                'source_sha256':row['sha256'],'parser':row['parser'],'parsed_sha256':row['parsed_sha256']}
        result['retryable'] = row['status']=='failed' and row.get('source_ready',False)
        return result

    def resolve(self, owner, requirements):
        inputs = dict(requirements.inputs)
        paths = set()
        for material_id in requirements.material_ids:
            row = self.store.get(str(owner),str(material_id))
            if row is None or row['status'] != 'ready':
                raise ValueError('资料不存在、无权访问或尚未解析完成')
            parsed = self.public(row)
            if parsed['status'] != 'ready': raise ValueError('解析结果已变化，请重新解析')
            key = parsed['input_path']
            if key.casefold() in paths:
                raise ValueError('资料解析后的文件名重复，请重命名其中一份原文件再添加')
            paths.add(key.casefold())
            inputs[key] = parsed['content']
        return type(requirements).model_validate({**requirements.model_dump(), 'inputs':inputs})
