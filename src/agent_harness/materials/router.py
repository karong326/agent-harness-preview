'经认证的来源上传、解析状态查询、重试以及原文件和结果下载。'
import hashlib
from pathlib import Path
from uuid import UUID
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from agent_harness.auth.router import require_user
from agent_harness.conversations.task_requirements import artifact_path
from agent_harness.materials.loader import SUPPORTED_SUFFIXES

MAX_UPLOAD_BYTES = 50_000_000


def create_material_router():
    router = APIRouter(prefix='/api/materials',tags=['输入资料'])
    def service(request: Request): return request.app.state.material_service
    def owned(parser,user,material_id):
        row = parser.store.get(str(user.id),str(material_id))
        if row is None: raise HTTPException(404,'资料不存在')
        return row

    @router.post('',status_code=202)
    async def upload(request: Request, file: UploadFile = File(...), user=Depends(require_user)):
        parser = service(request)
        try:
            name = artifact_path(file.filename or '')
            if '/' in name or Path(name).suffix.lower() not in SUPPORTED_SUFFIXES:
                raise ValueError('文件名或格式不受支持')
            row = parser.store.create(str(user.id),name)
        except ValueError as exc: raise HTTPException(400,str(exc)) from None
        source = parser.store.source(row)
        size = 0; digest = hashlib.sha256()
        try:
            with source.open('xb') as target:
                while chunk := await file.read(1024*1024):
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES: raise HTTPException(413,'单份原文件不能超过 50 MB')
                    digest.update(chunk); target.write(chunk)
            if not size: raise HTTPException(400,'文件为空')
            row = parser.store.update(row['id'],source_ready=True,bytes=size,sha256=digest.hexdigest())
            parser.start(row)
            return parser.public(row)
        except BaseException:
            source.unlink(missing_ok=True)
            parser.store.update(row['id'],status='failed',bytes=0,error='上传未完成，请重新添加文件')
            raise
        finally:
            await file.close()

    @router.get('/{material_id}')
    async def status(material_id: UUID, request: Request, user=Depends(require_user)):
        parser = service(request); return parser.public(owned(parser,user,material_id))

    @router.post('/{material_id}/retry',status_code=202)
    async def retry(material_id: UUID, request: Request, user=Depends(require_user)):
        parser = service(request); owned(parser,user,material_id)
        row = parser.store.claim_retry(str(user.id),str(material_id))
        if row is None: raise HTTPException(409,'此资料正在处理或不具备重试条件')
        parser.start(row); return parser.public(row)

    @router.get('/{material_id}/source')
    async def source(material_id: UUID, request: Request, user=Depends(require_user)):
        parser = service(request); row = owned(parser,user,material_id)
        if not row.get('source_ready'): raise HTTPException(409,'原文件尚未上传完成')
        return FileResponse(parser.store.source(row),filename=row['filename'])

    @router.get('/{material_id}/parsed')
    async def parsed(material_id: UUID, request: Request, user=Depends(require_user)):
        parser = service(request); row = owned(parser,user,material_id)
        if parser.public(row)['status'] != 'ready': raise HTTPException(409,'资料尚未解析完成或需要重新解析')
        return FileResponse(parser.store.directory(row)/'parsed.txt',filename=row['input_path'])
    return router
