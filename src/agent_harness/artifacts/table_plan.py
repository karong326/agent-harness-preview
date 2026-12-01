"""编译有界表格核对规格。模型不提供 SQL 语法、路径或常量答案。"""
from typing import Literal
from pydantic import Field, model_validator
from agent_harness.tasks.contracts import Strict


class Projection(Strict):
    operation: Literal['value','product','billed_cost','sum','sum_product','count']='value'
    columns: list[str]=Field(default_factory=list,max_length=32,description='真实列名，保留括号和单位；不要加SQL引号或填写表达式。')

    @model_validator(mode='after')
    def arity(self):
        expected={'value':1,'product':2,'billed_cost':3,'sum':1,'sum_product':2,'count':0}[self.operation]
        if (not self.columns if self.operation=='value' else len(self.columns)!=expected) or any(not c or len(c)>128 for c in self.columns):
            raise ValueError('运算与真实列数量不匹配')
        return self


class Predicate(Strict):
    column:str=Field(min_length=1,max_length=128)
    operator:Literal['eq','ne','blank','nonblank']='eq'
    value:str=Field(default='',max_length=1000,description='精确筛选值，不是SQL；blank/nonblank时留空。')


class TablePlan(Strict):
    table:str=Field(min_length=1,max_length=64,description='来源使用table_sources别名；输出仅使用result。')
    fields:list[Projection]=Field(min_length=1,max_length=32,description='两侧按相同业务含义与顺序选择字段，程序自动统一列名。')
    filters:list[Predicate]=Field(default_factory=list,max_length=20,description='仅按任务依据筛选，默认检查全部记录；不可为了通过而排除不匹配行。')

    @model_validator(mode='after')
    def aggregate_shape(self):
        modes={f.operation in {'sum','sum_product','count'} for f in self.fields}
        if len(modes)>1:raise ValueError('不能将逐行投影与整表聚合混用')
        return self


class ProjectionPair(Strict):
    source: Projection
    artifact: Projection

    @model_validator(mode='after')
    def one_output_per_side(self):
        if any(p.operation=='value' and len(p.columns)!=1 for p in (self.source,self.artifact)):
            raise ValueError('每个配对字段每侧只输出一列；多列须逐项配对')
        return self


class PairedTablePlan(Strict):
    artifact_path: str
    table: str
    fields: list[ProjectionPair]=Field(min_length=1,max_length=32)
    source_filters: list[Predicate]=Field(default_factory=list,max_length=20)
    artifact_filters: list[Predicate]=Field(default_factory=list,max_length=20)
    purpose: str=Field(min_length=1,max_length=600)

    @model_validator(mode='before')
    @classmethod
    def legacy_pairs(cls,raw):
        if not isinstance(raw,dict) or 'source' not in raw or 'artifact' not in raw:return raw
        left=TablePlan.model_validate(raw['source']);right=TablePlan.model_validate(raw['artifact'])
        if right.table!='result':raise ValueError('成果表固定为result')
        def expand(fields):
            return [
                part for field in fields for part in ([Projection(columns=[column]) for column in field.columns] if field.operation=='value' else [field])]
        a,b=expand(left.fields),expand(right.fields)
        if len(a)!=len(b):raise ValueError('旧规格两侧字段数不同，须逐项配对，不能截断或省略')
        return {**{key:value for key,value in raw.items() if key not in {'source','artifact'}},
            'table':left.table,'fields':[{'source':x.model_dump(),'artifact':y.model_dump()} for x,y in zip(a,b)],
            'source_filters':[x.model_dump() for x in left.filters],
            'artifact_filters':[x.model_dump() for x in right.filters]}


def compile_pair(plan,source_columns,artifact_columns):
    left=TablePlan(table=plan.table,fields=[pair.source for pair in plan.fields],filters=plan.source_filters)
    right=TablePlan(table='result',fields=[pair.artifact for pair in plan.fields],filters=plan.artifact_filters)
    return compile_plan(left,source_columns,source_columns),compile_plan(right,{'result'},artifact_columns)


def compile_plan(plan:TablePlan,allowed_tables,columns=None):
    if plan.table not in allowed_tables:raise ValueError('核对表未绑定到本轮资料')
    if columns is not None:
        known=set(columns.get(plan.table,[]))
        requested={c for f in plan.fields for c in f.columns}|{f.column for f in plan.filters}
        if not requested.issubset(known):raise ValueError('核对列不存在：'+', '.join(sorted(requested-known)))
    quote=lambda value:'"'+value.replace('"','""')+'"'
    expanded=[]
    for field in plan.fields:
        expanded.extend([Projection(columns=[c]) for c in field.columns] if field.operation=='value' else [field])
    if len(expanded)>32:raise ValueError('核对字段超过32列')
    expressions=[]
    for i,field in enumerate(expanded):
        cols=[quote(c) for c in field.columns]
        op=field.operation
        expr=cols[0] if op=='value' else 'COUNT(*)' if op=='count' else (
            "CASE WHEN "+' OR '.join("TRIM("+c+") = ''" for c in cols)+" THEN '' ELSE decimal_mul("+','.join(cols)+') END' if op=='product' else
            'billed_cost('+','.join(cols)+')' if op=='billed_cost' else
            'decimal_sum(NULLIF('+cols[0]+",''))" if op=='sum' else
            'decimal_sum(decimal_mul('+','.join(cols)+'))')
        expressions.append(expr+' AS '+quote('c'+str(i)))
    clauses=[]
    for rule in plan.filters:
        col=quote(rule.column)
        if rule.operator in {'blank','nonblank'}:
            clauses.append('TRIM('+col+") "+('=' if rule.operator=='blank' else '<>')+" ''")
        else:
            literal="'"+rule.value.replace("'","''")+"'"
            clauses.append(col+(' = ' if rule.operator=='eq' else ' <> ')+literal)
    return 'SELECT '+', '.join(expressions)+' FROM '+quote(plan.table)+(' WHERE '+' AND '.join(clauses) if clauses else '')


def table_columns(value,path):
    import csv,io
    text=value.get('content','') if isinstance(value,dict) else value
    return next(csv.reader(io.StringIO(text.lstrip('\ufeff')),delimiter='\t' if path.lower().endswith('.tsv') else ','),[])
