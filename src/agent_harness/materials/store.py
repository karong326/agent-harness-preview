'按所属用户持久保存来源记录；解析与重试使用明确状态。'
import json
import sqlite3
from pathlib import Path
from uuid import uuid4


class MaterialStore:
    def __init__(self, root):
        self.root = Path(root).resolve(); self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / 'materials.sqlite3'
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS materials (id TEXT PRIMARY KEY, owner TEXT NOT NULL, data TEXT NOT NULL)')

    def connect(self):
        return sqlite3.connect(self.db, timeout=10)

    def list_owned(self, owner):
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute('SELECT data FROM materials WHERE owner=?', (owner,))]

    def delete_owned(self, owner):
        with self.connect() as db:
            db.execute('DELETE FROM materials WHERE owner=?', (owner,))

    def create(self, owner, filename):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = [json.loads(row[0]) for row in db.execute('SELECT data FROM materials WHERE owner=?',(owner,))]
            if len(rows) >= 200 or sum(row.get('bytes',0) for row in rows) + 50_000_000 > 500_000_000:
                raise ValueError('账号资料容量已达上限')
            row = dict(id=str(uuid4()),owner=owner,filename=filename,status='queued',source_ready=False,error=None,bytes=50_000_000)
            db.execute('INSERT INTO materials VALUES (?,?,?)',(row['id'],owner,json.dumps(row)))
        return row

    def get(self, owner, material_id):
        with self.connect() as db:
            row = db.execute('SELECT data FROM materials WHERE id=? AND owner=?',(material_id,owner)).fetchone()
            return json.loads(row[0]) if row else None

    def update(self, material_id, **changes):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT data FROM materials WHERE id=?',(material_id,)).fetchone()
            if old is None: return None
            row = {**json.loads(old[0]), **changes}
            db.execute('UPDATE materials SET data=? WHERE id=?',(json.dumps(row),material_id))
        return row

    def claim_retry(self, owner, material_id):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT data FROM materials WHERE id=? AND owner=?',(material_id,owner)).fetchone()
            if old is None: return None
            row = json.loads(old[0])
            if row['status'] != 'failed' or not row.get('source_ready'): return None
            row.update(status='queued', error=None)
            db.execute('UPDATE materials SET data=? WHERE id=?',(json.dumps(row),material_id))
        return row

    def directory(self, row):
        # ID 与所属用户来自经 UUID 认证的服务记录，不能来自请求路径。
        target = self.root / row['owner'] / row['id']
        target.mkdir(parents=True,exist_ok=True)
        return target

    def recover(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for material_id, payload in db.execute('SELECT id,data FROM materials').fetchall():
                row = json.loads(payload)
                if row['status'] in {'queued','parsing'}:
                    row.update(status='failed',error='服务重启中断了解析；原文件已保留，可重试' if row.get('source_ready') else '上传未完成，请重新添加文件')
                    db.execute('UPDATE materials SET data=? WHERE id=?',(json.dumps(row),material_id))

    def source(self, row):
        original = self.directory(row) / 'original'
        original.mkdir(exist_ok=True)
        return original / row['filename']
