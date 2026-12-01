"""对来源和实际成果的明确位置执行有界检查，不以模型结论代替计算。"""
import ast
import csv
import io
import json
import re
from decimal import Decimal,InvalidOperation
from typing import Literal
from pydantic import Field,model_validator
from agent_harness.tasks.contracts import Strict,Finding

_NUMBER=r'(?<![A-Za-z0-9_.])-?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][+-]?\d+)?(?![A-Za-z0-9_.])'
_TIME=r'(?<!\d)(\d{1,2})(?::([0-5]\d)|[点时](?:([0-5]?\d)分?|(半))?)(?!\d)'
_AMOUNT=re.compile(r'(?<![A-Za-z0-9_.])(?P<prefix>人民币|RMB|CNY|美元|USD|￥|¥|\$)?\s*'
    r'(?P<value>-?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][+-]?\d+)?[千万亿]?(?![A-Za-z0-9_.])|[零〇一二两三四五六七八九十百千万亿]+)'
    r'\s*(?P<suffix>美元|美金|USD|人民币|CNY|RMB|元)?',re.I)


def scaled_number(text):
    """只转换数值及数量级，不做币种汇率换算。"""
    text=text.replace(',','')
    if re.fullmatch(r'-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?[千万亿]?',text):
        scale={'千':1000,'万':10000,'亿':100000000}.get(text[-1],1)
        return Decimal(text[:-1] if scale!=1 else text)*scale
    digits={c:i for i,c in enumerate('零一二三四五六七八九')};digits.update({'〇':0,'两':2})
    total=section=number=0
    for char in text:
        if char in digits:number=digits[char]
        elif char in '十百千':
            section+=(number or 1)*{'十':10,'百':100,'千':1000}[char];number=0
        elif char in '万亿':
            section+=number;number=0
            if char=='万':section*=10000
            else:total=(total+section)*100000000;section=0
        else:raise ValueError('不支持的数值格式')
    return Decimal(total+section+number)


def money_tokens(text,unit=''):
    values=[];currencies=set()
    for match in _AMOUNT.finditer(text):
        prefix=match['prefix'] or '';suffix=match['suffix'] or '';raw=match['value']
        tail=text[match.end():]
        marked=bool(prefix or suffix)
        context=bool(re.search('预算|金额|费用|钱',text))
        if not marked and not (raw[-1] in '千万亿' and context and not re.match(r'\s*[人件个年天月家项]',tail)):
            continue
        currency='USD' if re.search(r'美元|美金|USD|\$',prefix+suffix,re.I) else 'CNY'
        currencies.add(currency);values.append((match.start(),match.end(),scaled_number(raw)))
    expected={'元':'CNY','人民币':'CNY','CNY':'CNY','RMB':'CNY','美元':'USD','USD':'USD'}.get(unit)
    if len(currencies)>1 or (expected and currencies and currencies!={expected}):
        raise ValueError('金额币种不一致，不能隐式换算')
    return values


def number_tokens(text,unit=''):
    tokens=money_tokens(text,unit)
    for match in re.finditer(_NUMBER,text):
        if any(start<=match.start()<end for start,end,_ in tokens):continue
        suffix=text[match.end():match.end()+1]
        scale={'千':1000,'万':10000,'亿':100000000}.get(suffix,1)
        tokens.append((match.start(),match.end()+(scale!=1),Decimal(match[0].replace(',',''))*scale))
    return sorted(tokens)


def budget_period(text):
    """只识别与预算/钱同句的明确周期，不把项目年份当预算期间。"""
    periods=set()
    for clause in re.split(r'[。！？；，,\n]',text):
        if not re.search('预算|钱|总额',clause):continue
        if re.search('首年|第一年|年度',clause):periods.add(12)
        for amount,unit in re.findall(r'([一二两三四五六七八九十\d]+)\s*(年|个月|月)',clause):
            value=int(scaled_number(amount))*(12 if unit=='年' else 1)
            if 0<value<=1200:periods.add(value)
    return next(iter(periods)) if len(periods)==1 else None


def global_budget_quote(text):
    """区分总体预算与餐饮/交通等分项，不靠展示主题合并不同业务对象。"""
    prefix=r'(?:(?:首年|第一年|年度|今年|[一二两三四五六七八九十\d]+年)(?:的|总)?)?'
    return bool(re.match(prefix+r'预算(?:先|按|为|是|上限|总额|大概|约|不超过|控制在|调整到|改为|收紧到|\s)*[零〇一二两三四五六七八九十\d￥¥]',text)
        or re.match(r'[零〇一二两三四五六七八九十\d].{0,20}是.{0,12}(?:年|月).{0,6}(?:钱|总额|预算)',text))


def is_budget_cap(rule):
    return (rule.get('operation')=='lte' and rule.get('target',{}).get('kind')=='number'
        and len(rule.get('references',[]))==1 and rule['references'][0].get('scope')=='user'
        and global_budget_quote(rule.get('quote','')))


def budget_change(request):
    candidates=[]
    for clause in re.split(r'[。！？；，,\n]',request):
        clause=clause.strip()
        if not global_budget_quote(clause):continue
        values=money_tokens(clause)
        if not values:
            values=[token for token in number_tokens(clause) if not re.match(r'\s*(?:年|个月|月)',clause[token[1]:])]
        if len(values)!=1:return None
        candidates.append((clause,values[0][2],budget_period(clause)))
    return candidates[0] if len(candidates)==1 else None


def compact_constraint_schema():
    """模型只选文件及标签，不重复选择程序可判定的来源角色和定位字段。"""
    return {'type':'object','additionalProperties':False,'properties':{
        'topic':{'type':'string','description':'沿用既有主题；新的要求使用简短中文主题'},
        'operation':{'type':'string','enum':['present','eq','gte','lte','sum','subtract']},
        'kind':{'type':'string','enum':['number','time','text']},
        'target':{'type':'string','description':'成果路径::唯一标签；Excel也可用路径::B2。时间标题可在同一行时段之后。'},
        'references':{'type':'array','maxItems':20,'items':{'type':'string'},
            'description':'@user表示本条source_id中的单个数值/时刻；其余用实际文件路径::唯一标签，Excel可用B2:B5范围。'},
        'source_id':{'type':'string'}},
        'required':['topic','operation','kind','target','references','source_id']}


def expand_compact_constraints(proposal,source_inputs):
    from copy import deepcopy
    result=deepcopy(proposal)
    def location(raw,kind,*,target=False):
        if raw=='@user':
            if target:raise ValueError('用户原话不是成果目标')
            return {'scope':'user','kind':kind}
        if '::' not in raw:raise ValueError('检查位置须为文件路径::唯一标签')
        path,label=raw.split('::',1)
        scope='artifact' if target or path not in (source_inputs or {}) else 'source'
        value={'scope':scope,'path':path,'kind':kind}
        if path.lower().endswith('.xlsx') and re.fullmatch(r'\$?[A-Z]{1,3}\$?[1-9]\d*(?::\$?[A-Z]{1,3}\$?[1-9]\d*)?',label):value['cell']=label
        else:
            value['anchor']=label
            value['after_anchor']=not (target and kind=='time')
        return value
    for item in result.get('constraints',[]):
        if not isinstance(item.get('target'),str):continue  # 既有内部结构和测试注入仍严格校验。
        kind=item.pop('kind')
        item['target']=location(item['target'],kind,target=True)
        item['references']=[location(raw,kind) for raw in item.get('references',[])]
    return result


class ValueLocation(Strict):
    scope: Literal['artifact','source','user']
    path: str = Field(default='',max_length=240)
    anchor: str = Field(default='',max_length=160,description='唯一文本行或Excel标签；不能使用正则表达式')
    kind: Literal['number','time','text'] = Field(default='text',description='number是数值；time是同日时刻；text是原文。关系两端类型必须一致。')
    token_index: int = Field(default=0,ge=0,le=30)
    after_anchor: bool = Field(default=True,description='文本数值是否取锚点之后；时间在标题前时使用false')
    sheet: str = Field(default='',max_length=100)
    cell: str = Field(default='',max_length=40,description='Excel单元格或有限矩形范围；与anchor二选一')
    row_offset: int = Field(default=0,ge=-20,le=20)
    column_offset: int = Field(default=1,ge=-20,le=20)
    column: str = Field(default='',max_length=120)
    where: dict[str,str] = Field(default_factory=dict,max_length=5)
    unit: str = Field(default='',max_length=30,description='比较与加减求和必须同单位，不能混币种')

    @model_validator(mode='after')
    def position(self):
        if self.scope=='user':
            if self.path or self.cell or self.sheet or self.column or self.where:raise ValueError('user引用本次绑定原话，不填写文件或表格位置')
            return self
        from agent_harness.conversations.task_requirements import artifact_path
        self.path=artifact_path(self.path)
        if self.path.lower().endswith('.xlsx'):
            if self.column or self.where or bool(self.cell)==bool(self.anchor):raise ValueError('Excel位置须为唯一标签anchor或单元格cell，不能填写CSV列名')
            if self.cell and not re.fullmatch(r'\$?[A-Z]{1,3}\$?[1-9]\d*(?::\$?[A-Z]{1,3}\$?[1-9]\d*)?',self.cell):
                raise ValueError('cell须为B2或B2:B5这样的真实地址，不是变量名')
        elif self.column:
            if not self.path.lower().endswith(('.csv','.tsv')) or not self.where:raise ValueError('column和where只用于精确定位CSV/TSV来源行')
        elif not self.anchor:raise ValueError('文本位置需要唯一anchor')
        return self


class BoundConstraint(Strict):
    topic: str = Field(min_length=1,max_length=160)
    operation: Literal['present','eq','gte','lte','sum','subtract']
    target: ValueLocation
    references: list[ValueLocation] = Field(default_factory=list,max_length=20)
    quote: str = Field(default='',max_length=1500)
    source_id: str | None = None
    period_months: int | None = Field(default=None,ge=1,le=1200,description='后端从明确用户预算周期绑定，不由模型猜测')

    @model_validator(mode='after')
    def bounded(self):
        if self.target.scope!='artifact':raise ValueError('检查目标必须是实际成果')
        if self.operation!='present' and not self.references:raise ValueError('数值/时间检查需要真实比较依据')
        if self.operation in {'sum','subtract'} and self.target.kind!='number':raise ValueError('汇总必须是数值')
        if self.operation in {'gte','lte'} and self.target.kind=='text':raise ValueError('大小关系只能比较数值或同日时刻')
        if any(v.kind!=self.target.kind for v in self.references):raise ValueError('关系两端值类型必须一致')
        if self.target.kind=='time' and any(v.scope=='artifact' for v in self.references):
            raise ValueError('时间边界必须有用户或原始来源中的具体时刻依据，不能引用成果自身编造业务边界')
        units={v.unit for v in [self.target,*self.references] if v.unit}
        if len(units)>1:raise ValueError('检查单位不一致，不能隐式转换')
        return self


def scalar(raw,location):
    if location.kind=='number' and type(raw) in {int,float,Decimal}:
        value=Decimal(str(raw))
        if not value.is_finite():raise ValueError('数值必须有限')
        return value
    text=str(raw).strip() if raw is not None else ''
    if not text:raise ValueError('值为空，不能把未知或遗漏当成零')
    if location.kind=='text':return text
    if location.kind=='time':
        matches=list(re.finditer(_TIME,text))
        if len(matches)<=location.token_index:raise ValueError('没有可定位的时刻')
        match=matches[location.token_index];hour=int(match[1]);minute=int(match[2] or match[3] or (30 if match[4] else 0))
        if hour>23 or minute>59:raise ValueError('时刻无效')
        prefix=text[max(0,match.start()-5):match.start()]
        if re.search('下午|晚上',prefix) and hour<12:hour+=12
        if '凌晨' in prefix and hour==12:hour=0
        return Decimal(hour*60+minute)
    # 中文单位属于\w，边界仅禁止ASCII数字和标识符。
    matches=number_tokens(text,location.unit)
    if len(matches)<=location.token_index:raise ValueError('没有可定位的数值')
    value=matches[location.token_index][2]
    if not value.is_finite():raise ValueError('数值必须有限')
    return value


def workbook_values(path,location):
    from openpyxl import load_workbook
    from openpyxl.utils.cell import range_boundaries,get_column_letter
    book=load_workbook(path,read_only=True,data_only=False);cache={};visiting=set();budget=[1000]
    def rectangle(sheet,address):
        bounds=range_boundaries(address)
        if any(v is None for v in bounds):raise ValueError('单元格范围无效')
        left,top,right,bottom=bounds
        if top<1 or left<1 or bottom>10000 or right>256 or (right-left+1)*(bottom-top+1)>1000:raise ValueError('单元格范围超过检查预算')
        return [cell(sheet,get_column_letter(c)+str(r)) for r in range(top,bottom+1) for c in range(left,right+1)]
    def cell(sheet,address):
        key=(sheet.title,address)
        if key in cache:return cache[key]
        if key in visiting or len(visiting)>=40 or budget[0]<=0:raise ValueError('公式循环或超过计算预算')
        budget[0]-=1;visiting.add(key)
        try:
            value=sheet[address].value
            if isinstance(value,str) and value.startswith('='):
                expression=value[1:];variables={}
                def bind(value):
                    name='v'+str(len(variables));variables[name]=value;return name
                expression=re.sub(r'\bSUM\(\s*(\$?[A-Z]{1,3}\$?\d+:\$?[A-Z]{1,3}\$?\d+)\s*\)',
                    lambda m:bind(sum(Decimal(str(v)) for v in rectangle(sheet,m[1].replace('$','')))),expression,flags=re.I)
                expression=re.sub(r'(?<![A-Za-z0-9_])\$?[A-Z]{1,3}\$?[1-9]\d*(?![A-Za-z0-9_])',
                    lambda m:bind(Decimal(str(cell(sheet,m[0].replace('$',''))))),expression)
                def evaluate(node):
                    if isinstance(node,ast.Name) and node.id in variables:return variables[node.id]
                    if isinstance(node,ast.Constant) and type(node.value) in {int,float}:return Decimal(str(node.value))
                    if isinstance(node,ast.UnaryOp) and isinstance(node.op,(ast.UAdd,ast.USub)):
                        return evaluate(node.operand)*(-1 if isinstance(node.op,ast.USub) else 1)
                    if isinstance(node,ast.BinOp):
                        a=evaluate(node.left);b=evaluate(node.right)
                        if isinstance(node.op,ast.Add):return a+b
                        if isinstance(node.op,ast.Sub):return a-b
                        if isinstance(node.op,ast.Mult):return a*b
                        if isinstance(node.op,ast.Div):return a/b
                    raise ValueError('检查器仅计算同工作表纯算术及SUM范围公式，不执行代码或外部引用')
                value=evaluate(ast.parse(expression,mode='eval').body)
            cache[key]=value;return value
        finally:visiting.remove(key)
    try:
        sheet=book[location.sheet] if location.sheet else book.worksheets[0]
        if location.cell:return rectangle(sheet,location.cell.replace('$',''))
        matches=[];examined=0
        for row in sheet:
            for candidate in row:
                examined+=1
                if examined>10000:raise ValueError('标签检索超过检查预算')
                if str(candidate.value).strip()==location.anchor:matches.append(candidate)
        if len(matches)!=1:raise ValueError('Excel标签缺失或不唯一')
        c=matches[0];r=c.row+location.row_offset;col=c.column+location.column_offset
        if r<1 or col<1:raise ValueError('标签位置偏移无效')
        return [cell(sheet,get_column_letter(col)+str(r))]
    finally:book.close()


def located_values(location,task,workspace,quote,inputs):
    if location.scope=='user':
        content=quote
        if location.kind in {'number','time'}:
            if location.kind=='number' and not location.anchor and location.token_index==0:
                amounts=money_tokens(content,location.unit)
                others=[t for t in number_tokens(content,location.unit) if t not in amounts]
                periods_only=all(re.match(r'\s*[年月]',content[end:]) for _,end,_ in others)
                if len(amounts)==1 and (periods_only or location.unit in {'元','人民币','CNY','RMB','美元','USD'}):
                    return [amounts[0][2]]
                if len(amounts)>1:raise ValueError('用户引文中有多个金额，需要明确定位')
            pattern=_NUMBER if location.kind=='number' else _TIME
            if len(list(re.finditer(pattern,content)))==1 and location.token_index==0:
                return [scalar(content,location)]
            if not location.anchor:raise ValueError('用户引文中的值不唯一，需要明确定位')
    elif location.scope=='source':
        if location.path not in inputs:raise ValueError('检查引用未知冻结来源')
        content=inputs[location.path]
    else:
        path=workspace.path(location.path)
        if not path.is_file():raise ValueError('检查目标文件缺失')
        if path.stat().st_size>50_000_000:raise ValueError('检查文件超过50 MB')
        if path.suffix.lower()=='.xlsx':return [scalar(v,location) for v in workbook_values(path,location)]
        from agent_harness.artifacts.document_tools import read_document
        content=read_document(workspace,location.path)['text']
    if location.column:
        delimiter='\t' if location.path.lower().endswith('.tsv') else ','
        rows=csv.DictReader(io.StringIO(content),delimiter=delimiter)
        found=[]
        if not location.where:raise ValueError('表格检查必须精确定位一行')
        for index,row in enumerate(rows):
            if index>=10000:raise ValueError('表格检查超过行数预算')
            if all(row.get(k)==v for k,v in location.where.items()):found.append(row.get(location.column))
        if len(found)!=1:raise ValueError('表格行缺失或不唯一')
        return [scalar(found[0],location)]
    if not location.anchor:raise ValueError('文本检查需要明确锚点')
    lines=[line for line in content.splitlines() if location.anchor in line]
    if len(lines)!=1:raise ValueError('文本锚点缺失或不唯一')
    value=lines[0].split(location.anchor,1)[1] if location.after_anchor else lines[0]
    return [scalar(value,location)]


def evaluate_constraints(task,workspace):
    from agent_harness.tasks.effective_sources import effective_inputs
    inputs=effective_inputs(task.inputs,task.work_contract);findings=[]
    for raw in task.work_contract.get('constraints',[]):
        topic=str(raw.get('topic','约束'));evidence={}
        try:
            rule=BoundConstraint.model_validate({k:v for k,v in raw.items() if k!='revision'})
            if task.work_contract.get('files',{}).get(rule.target.path,{}).get('mode')=='preserve':
                continue  # 旧版只检查保留指纹，不拿本轮更新的数据改写旧版。
            target=located_values(rule.target,task,workspace,rule.quote,inputs)
            if len(target)!=1:raise ValueError('检查目标必须是单一值')
            values=[v for location in rule.references for v in located_values(location,task,workspace,rule.quote,inputs)]
            evidence={'target':str(target[0]),'references':[str(v) for v in values],'operation':rule.operation,'unit':rule.target.unit}
            if rule.operation=='present':passed=True
            elif rule.operation=='sum':passed=target[0]==sum(values,Decimal(0))
            elif rule.operation=='subtract':
                if len(values)!=2:raise ValueError('余额检查需要两个明确值')
                passed=target[0]==values[0]-values[1]
            else:
                if len(values)!=1:raise ValueError('关系检查需要单一比较依据')
                passed={'eq':lambda:target[0]==values[0],'gte':lambda:target[0]>=values[0],'lte':lambda:target[0]<=values[0]}[rule.operation]()
            feedback='' if passed else '实际成果不满足已冻结的关系或汇总要求，请修正对应内容。'
        except (ValueError,KeyError,TypeError,OSError,InvalidOperation,ArithmeticError,SyntaxError) as error:
            passed=False;feedback='无法证明本项要求：'+str(error)
        findings.append(Finding(check='constraint:'+topic,passed=passed,evidence=json.dumps(evidence,ensure_ascii=False),feedback=feedback))
    return findings
