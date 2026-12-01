'在只读、隔离的内存数据库中对完整 CSV 文件执行有界查询。'
import csv
import io
import json
import re
import sqlite3
import time
from decimal import Decimal, InvalidOperation, localcontext


class InvalidTableQuery(ValueError):
    'SQL 无法编译；区别于来源或交付物单元格值无效。'


def validate_table_text(content, *, delimiter=','):
    '替换已有交付物前检查生成表格的结构。'
    reader = csv.reader(io.StringIO(content.lstrip('\ufeff'), newline=''),
                        delimiter=delimiter, strict=True)
    try:
        header = next(reader, [])
        if (not header or len(header) > 128 or any(not column or len(column) > 128 for column in header)
                or len({column.casefold() for column in header}) != len(header)):
            raise ValueError('表格列无效或重复')
        for row in reader:
            if row and len(row) != len(header):
                raise ValueError(f'表格第 {reader.line_num} 行：应有 {len(header)} 列，实际为 {len(row)} 列；'
                                 '请修正对齐，并为包含分隔符或换行的单元格加引号')
    except csv.Error as error:
        raise ValueError(f'表格第 {reader.line_num} 行：CSV 引号格式无效：{error}') from error


def number(value):
    text=str(value).strip()
    if not re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)',text) or len(text)>100:
        raise ValueError('无效的十进制值；请显式过滤缺失值或无效值')
    result=Decimal(text)
    if not result.is_finite(): raise ValueError('无效的十进制值')
    return result


class DecimalSum:
    def __init__(self): self.value=Decimal(0)
    def step(self,value):
        if value is not None:
            with localcontext() as context:
                context.prec=256
                self.value+=number(value)
    def finalize(self): return str(self.value)


def query_tables(workspace,tables,sql,output_path=None,*,filename_aliases=False,table_aliases=None,output_workspace=None):
    if not tables or len(tables)>20 or len(sql)>20000: raise ValueError('查询超出允许范围')
    db=sqlite3.connect(':memory:')
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,2_000_000)
    db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH,20_000)
    sources={};total_bytes=0;total_rows=0
    try:
        for name,path in tables.items():
            if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}',name): raise ValueError('请使用简单的表别名')
            source=workspace.path(path)
            if source.suffix.lower() not in {'.csv','.tsv'}: raise ValueError('表格必须是 CSV 或 TSV')
            total_bytes+=source.stat().st_size
            if total_bytes>8_000_000: raise ValueError('输入表格超过 8 MB')
            with source.open(encoding='utf-8-sig',newline='') as stream:
                reader=csv.reader(stream,delimiter='\t' if source.suffix.lower()=='.tsv' else ',')
                header=next(reader,[])
                if not header or len(header)>128 or len(set(x.casefold() for x in header))!=len(header) or any(not x or len(x)>128 for x in header) or '_source_row' in header:
                    raise ValueError('表格列无效或重复')
                quote=lambda text:'"'+text.replace('"','""')+'"'
                db.execute(f'CREATE TABLE "{name}" (_source_row INTEGER, '+','.join(quote(h)+' TEXT' for h in header)+')')
                count=0
                while True:
                    line=reader.line_num+1
                    try: row=next(reader)
                    except StopIteration: break
                    if not row: continue
                    if len(row)!=len(header): raise ValueError('CSV 行的列数与表头不一致')
                    total_rows+=1;count+=1
                    if total_rows>200000: raise ValueError('输入表格超过 200000 条记录')
                    db.execute(f'INSERT INTO "{name}" VALUES ('+','.join('?' for _ in range(len(header)+1))+')',[line,*row])
                sources[name]={'path':path,'records':count,'columns':header}
                # 复核模型可以使用规范别名，也可以使用其所见的精确
                # 冻结文件名。绑定明确的 SQL 视图，
                # 绝不改写 SQL 文本或解析未声明的文件路径。
                if filename_aliases and sum(str(p).casefold()==str(path).casefold() for p in tables.values())==1:
                    db.execute('CREATE VIEW '+quote(str(path))+' AS SELECT * FROM '+quote(name))
        for alias,target in (table_aliases or {}).items():
            if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}',alias) or target not in tables:
                raise ValueError('表别名必须绑定到已声明的表')
            db.execute('CREATE VIEW '+quote(alias)+' AS SELECT * FROM '+quote(target))
        db.create_aggregate('decimal_sum',1,DecimalSum)
        def multiply(a,b):
            with localcontext() as context:
                context.prec=256
                return str(number(a)*number(b))
        db.create_function('decimal_mul',2,multiply)
        def billed_cost(quantity,minimum,price):
            with localcontext() as context:
                context.prec=256
                return str(max(number(quantity),number(minimum))*number(price))
        db.create_function('billed_cost',3,billed_cost)
        db.create_function('is_decimal',1,lambda v:bool(re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)',str(v).strip())) and len(str(v))<=100)
        allowed={sqlite3.SQLITE_SELECT,sqlite3.SQLITE_READ,sqlite3.SQLITE_FUNCTION,sqlite3.SQLITE_RECURSIVE}
        read_tables=set();read_columns=set();functions=set()
        def authorize(action,a,b,*rest):
            if action==sqlite3.SQLITE_READ and a in sources:
                read_tables.add(a)
                if b: read_columns.add((a,b))
            if action==sqlite3.SQLITE_FUNCTION:
                functions.add(b)
            return sqlite3.SQLITE_OK if action in allowed and not (action==sqlite3.SQLITE_FUNCTION and b=='load_extension') else sqlite3.SQLITE_DENY
        db.set_authorizer(authorize)
        deadline=time.monotonic()+5
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        try:
            db.execute("EXPLAIN " + sql).close()
        except sqlite3.Error as error:
            raise InvalidTableQuery('表格查询无效：' + str(error)) from error
        cursor=db.execute(sql)
        if cursor.description is None: raise ValueError('仅允许只读查询')
        columns=[col[0] for col in cursor.description]
        if len(set(columns))!=len(columns): raise ValueError('请为结果列使用不同的别名')
        rows=[];result_bytes=0
        for row in cursor:
            result_bytes+=len(json.dumps(row,ensure_ascii=False).encode('utf-8'))
            if len(rows)>=200000 or result_bytes>8_000_000:
                raise ValueError('查询结果超过记录数或字节数上限')
            rows.append(row)
        preview=[];preview_bytes=0
        for row in rows[:100]:
            entry=dict(zip(columns,row));size=len(json.dumps(entry,ensure_ascii=False))
            if preview_bytes+size>12000: break
            preview.append(entry);preview_bytes+=size
        result={'sources':sources,'row_count':len(rows),'columns':columns,'rows':preview,'preview_truncated':len(preview)<len(rows),'query':sql,'read_tables':sorted(read_tables),'read_columns':[list(pair) for pair in sorted(read_columns)],'functions':sorted(functions)}
        if output_path:
            target_area=output_workspace or workspace
            target=target_area.path(output_path)
            relative=lambda p:str(p).replace('\\','/').lstrip('/').casefold()
            if target.suffix.lower() not in {'.csv','.tsv'} or relative(output_path) in {relative(p) for p in tables.values()}:
                raise ValueError('导出必须使用新的 CSV/TSV 路径，不能替换来源文件')
            if functions & {'decimal_mul','decimal_sum','sum','billed_cost'}:
                from agent_harness.tasks.source_evidence import pricing_floors
                for alias,source in sources.items():
                    headers=source['columns']
                    groups=[set(headers)&group for group in [{'quantity','数量'},{'unit_price','单价'},{'minimum_quantity','最低购买量','最低采购量'}]]
                    if not all(len(group)==1 for group in groups):continue
                    quantity,price,minimum=[next(iter(group)) for group in groups]
                    if {(alias,quantity),(alias,price)}<=read_columns and (alias,minimum) not in read_columns:
                        floors=pricing_floors({source['path']:workspace.path(source['path']).read_text(encoding='utf-8-sig')})
                        if floors['rows']:raise ValueError('来源有明确最低购买量，计费计算不能遗漏该条件；使用billed_cost(数量,最低购买量,单价)，理论对照也须读取最低量以说明口径。')
            stream=io.StringIO(newline='');writer=csv.writer(stream,delimiter='\t' if target.suffix.lower()=='.tsv' else ',')
            writer.writerow(columns);writer.writerows(rows);content=stream.getvalue()
            if len(content.encode('utf-8'))>2_000_000: raise ValueError('导出超过 2 MB')
            result['artifact']=target_area.write(output_path,content)
        return result
    except (sqlite3.Error,csv.Error,InvalidOperation) as exc:
        raise ValueError('表格查询失败：'+str(exc)) from exc
    finally: db.close()


def create_tools(context):
    from langchain_core.tools import tool
    @tool
    def query_data(tables:dict[str,str],sql:str)->dict:
        '使用只读 SQLite SQL 查询工作区完整的 CSV/TSV 文件。将简单表别名映射到文件路径。所有单元格均为 TEXT；请显式去空格、转换类型和筛选。_source_row 保留原始 CSV 行号。精确金额计算使用 is_decimal(value)、decimal_mul(a,b)、decimal_sum(value)；必须过滤无效十进制数，绝不能暗中归零。支持连接、CTE、分组和窗口函数。返回完整来源记录数及最多 100 行预览。不写入文件。完整逐条记录输出请使用 export_query。禁止系统命令和外部数据库访问。'
        from agent_harness.artifacts.computed_tables import query_work_table
        return query_work_table(context,tables,sql)
    @tool
    def export_query(tables:dict[str,str],sql:str,output_path:str)->dict:
        '从完整来源直接计算并导出全部行，优先用于有来源数值的CSV/TSV成果，避免手抄查询预览。冻结生效来源由程序选择，验收时自动重算核对，不能手工改写计算列。使用query_data相同SQL及Decimal函数；最低计费量使用billed_cost(quantity,minimum_quantity,unit_price)，按max(实际数量,最低量)×单价精确计算。零保留为零，未知价格须明确保留或说明筛选口径。禁止覆盖来源。返回来源、全量产物回执和有界预览；公式和业务口径仍需复核。'
        from agent_harness.artifacts.computed_tables import query_work_table
        return query_work_table(context,tables,sql,output_path)
    query_data.metadata = {'readonly': True}
    export_query.metadata = {'mutating': True}
    return [query_data, export_query]
