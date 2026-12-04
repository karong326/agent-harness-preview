'在安排任何交付物修复之前，校验复核观察结果。'
from typing import Literal
import json
import re
from pydantic import Field,model_validator,field_validator,create_model,TypeAdapter
from pydantic.json_schema import SkipJsonSchema
from agent_harness.tasks.contracts import Strict,Review,Finding,TableReconciliation
from agent_harness.validation.facts import requirement_sources,requirement_version,resolve_requirements,compare_facts


class RequirementObservation(Strict):
    topic:str=Field(min_length=1,description='同一要求的新旧指令共用的稳定主题。')
    source_ref:str=Field(description='requirement_sources 中的 R 编号。仅限真实用户指令，绝不能是模型建议。')
    quote:str=Field(min_length=1,description='来源中的精确短摘录。主题发生变更时同时包含原值和修订值；由服务端选择最新要求。')


class ArtifactFact(Strict):
    entity:str=Field(min_length=1,description='同一具体事项在各章节中使用同一名称。不同对象必须使用不同名称。')
    attribute:str=Field(min_length=1,description='所陈述的具体属性，例如准备状态，而非宽泛主题。')
    scope:str=Field(description='适用的活动、情景或时段；区分不同备选方案。')
    version:str=Field(description='当前版本或明确命名的历史版本。')
    assertion:Literal['current','proposal','conditional','historical']
    kind:Literal['state','number','other']
    value:str=Field(description='state：pending/completed/unknown。number：精确十进制数，单位单独填写。other：明确值。不得推断未陈述的事实。')
    unit:str=Field(description='明确且可比较的单位；非数值事实填空。绝不暗中换算单位。')
    evidence_refs:list[str]=Field(min_length=1,max_length=1,description='每项事实对应当前交付物中的一行真实内容。不得合并不同行的陈述。')

    @model_validator(mode='after')
    def validate_value(self):
        if self.kind=='state' and self.value not in {'pending','completed','unknown'}:
            raise ValueError('状态事实必须使用 pending、completed 或 unknown')
        if self.kind=='number':
            from decimal import Decimal,InvalidOperation
            try:
                if not Decimal(self.value).is_finite():raise ValueError('数值事实必须是有限值')
            except InvalidOperation as error:
                raise ValueError('数值事实需要明确的十进制值') from error
        return self


class ContentObservation(Strict):
    requirement_ids:list[str]=Field(default_factory=list,max_length=100,description='本观察评估的 work_contract.active 或 invariants 中的 ID。每个 ID 都需要实质性的 satisfied/defect 证据；只有逐项评估相关要求时，才可共用一项观察。仅有建议不能算作覆盖要求。不变量的来源使用 correctness。')
    check:str=Field(min_length=1)
    requirement_source:Literal['user','source','correctness']
    requirement:str=Field(description='对于 user/source：精确短引当前适用要求或权威来源。对于 correctness：指出违反的具体事实或算术规则。可选改进应归为 advisory，绝不能归为 defect。')
    evidence_refs:list[str]=Field(description='选择当前交付物行 ID（如 A1L2）或服务端操作回执 ID（如 O1）。矛盾应选择各条相冲突的行。真实路径和原文由服务端提供，不要复制或编造。仅不适用的后端通用检查可为空。')
    feedback:str=Field(description='简洁的公开观察结论及必要修正，不含私有推理。')
    defect_type:Literal['requirement','conflict','arithmetic','missing_evidence','unusable','advisory','correctness']='requirement'
    status:Literal['satisfied','defect','advisory','not_applicable']=Field(description='比较引用证据后再选择。not_applicable仅供后端通用检查；用户要求不能省略。')

    @model_validator(mode='after')
    def evidence_required_when_applicable(self):
        if self.status!='not_applicable' and not self.evidence_refs:raise ValueError('适用的观察必须有真实证据')
        if self.status=='not_applicable' and (self.requirement_source!='correctness' or not self.requirement_ids):
            raise ValueError('不适用只能对应后端登记的通用检查')
        return self


class ContentReview(Strict):
    requirements:list[RequirementObservation]=Field(default_factory=list)
    # 事实提取仍属实验功能。在真实提供方的控制验证其可靠性之前，
    # 不要向主复核模型暴露这一可选协议。
    facts:SkipJsonSchema[list[ArtifactFact]]=Field(default_factory=list)
    observations:list[ContentObservation]=Field(min_length=1)
    table_checks:list[TableReconciliation]=Field(default_factory=list,max_length=20)

    @field_validator('requirements','facts','observations','table_checks',mode='before')
    @classmethod
    def decode_json_array(cls,value):
        return json.loads(value) if isinstance(value,str) else value


class RequirementAssessment(Strict):
    evidence_refs:list[str]=Field(min_length=1,description='真实的 A 编号交付物行或 O 编号服务端操作回执引用，绝不能是文件名。')
    feedback:str=Field(min_length=1,max_length=400,description='简洁的最终公开评估，不含推敲过程。')
    status:Literal['satisfied','defect']
    correction:str=Field(description='未通过时填写具体必要修正；通过时填写空字符串。')

    @model_validator(mode='before')
    @classmethod
    def read_legacy_defect(cls,value):
        # 仅在读取边界兼容旧结果；序列化和模型模式只提供平铺的新字段。
        if not isinstance(value,dict):return value
        value=dict(value)
        for key in list(value):
            # 只消除与规范引用完全重复的多余引用字段；不猜别名、不丢弃新信息。
            if (key not in cls.model_fields and key.endswith('_refs') and value.get('evidence_refs')
                    and value[key]==value['evidence_refs']):value.pop(key)
        if 'defect' not in value:return value
        old=value.pop('defect')
        if old is None:correction=''
        elif isinstance(old,dict) and set(old)=={'correction'}:correction=old['correction']
        else:raise ValueError('旧缺陷结果必须只包含 correction')
        if 'correction' in value and value['correction']!=correction:
            raise ValueError('新旧修正字段不一致')
        return {**value,'correction':correction}

    @model_validator(mode='after')
    def consistent_defect(self):
        if (self.status=='defect')!=bool(self.correction.strip()):
            raise ValueError('未通过的评估必须填写具体修正；通过的评估必须使用 correction=""')
        if self.status=='satisfied' and self.correction:
            raise ValueError('通过的评估必须使用空字符串修正')
        return self


class RequirementVerdict(RequirementAssessment):
    requirement_id:str
    # 兼容早期列表协议中未填写缺陷字段的通过记录。
    correction:str=''


class InvariantAssessment(RequirementAssessment):
    status:Literal['satisfied','defect','not_applicable']
    evidence_refs:list[str]=Field(default_factory=list,description='适用时必须有实际引用；not_applicable可为空并解释原因，不得编造引用。')

    @model_validator(mode='after')
    def applicability_boundary(self):
        if self.status!='not_applicable' and not self.evidence_refs:raise ValueError('适用的通用检查仍需要实际引用')
        if self.status=='not_applicable' and self.correction:raise ValueError('不适用不能同时要求修改')
        return self


class InvariantVerdict(InvariantAssessment):
    requirement_id:str


class InapplicableAssessment(Strict):
    status:Literal['not_applicable']
    evidence_refs:list[str]=Field(max_length=0,description='仅确实不涉及该通用检查时为空；有相关内容须选择适用分支并引用实际成果。')
    feedback:str=Field(min_length=1,max_length=400)
    correction:Literal['']


class BoundTableQuery(Strict):
    artifact_path:str
    source_sql:str=Field(min_length=1,max_length=20000,description='只读来源查询；仅使用服务端声明的 table_sources 别名，不能读取输出表。')
    artifact_sql:str=Field(min_length=1,max_length=20000,description='只读输出查询；使用 result 表（兼容别名 artifact），绑定 artifact_path 的真实内容。禁止读取来源表。')
    purpose:str=Field(min_length=1,max_length=600)


from agent_harness.artifacts.table_plan import TablePlan,Projection,Predicate,compile_plan,table_columns,PairedTablePlan,ProjectionPair,compile_pair


class BoundTablePlan(Strict):
    artifact_path:str
    source:TablePlan
    artifact:TablePlan
    purpose:str=Field(min_length=1,max_length=600)


class ContentIssue(Strict):
    check:str=Field(min_length=1,max_length=200)
    evidence_refs:list[str]=Field(min_length=1,max_length=20)
    feedback:str=Field(min_length=1,description='在真实文件中观察到的具体正确性缺陷，不是可选改进。')


class ContractContentReview(Strict):
    '紧凑的传输契约：source/quote/type 由 Harness 管理。'
    results:list[RequirementVerdict]=Field(min_length=1)
    issues:list[ContentIssue]=Field(default_factory=list,max_length=30,
        description='即使所有已列明的用户要求都已满足，也应填写额外观察到的正确性缺陷；没有则为空列表。')

    @field_validator('results','issues',mode='before')
    @classmethod
    def decode_array(cls,value):
        return json.loads(value) if isinstance(value,str) else value


class ContractReview(ContractContentReview):
    table_checks:list[TableReconciliation]=Field(default_factory=list,max_length=20)

    @field_validator('table_checks',mode='before')
    @classmethod
    def decode_checks(cls,value):
        return json.loads(value) if isinstance(value,str) else value


def _header_bound_plan(name,columns):
    """真实表头编入工具参数，行标签只能作为筛选值，不能成为虚构列。"""
    names=tuple(dict.fromkeys(c for values in columns.values() for c in values))
    aliases=tuple(columns)
    if not names or not aliases:raise ValueError('复核表格需要实际表头')
    projection=create_model(name+'Field',__base__=Projection,
        columns=(list[Literal[names]],Field(default_factory=list,max_length=32)))
    predicate=create_model(name+'Filter',__base__=Predicate,column=(Literal[names],...))
    return create_model(name,__base__=TablePlan,table=(Literal[aliases],...),
        fields=(list[projection],Field(min_length=1,max_length=32)),
        filters=(list[predicate],Field(default_factory=list,max_length=20)))


def bound_contract_review(contract,has_tables=False,*,table_sources=None,artifact_paths=(),structured_tables=False,
                          source_columns=None,artifact_columns=None,paired_tables=False):
    '将必填结果槽位和服务端管理的 SQL 范围编入传输模式。'
    ids=tuple(entry['id'] for entry in [*contract.get('active',[]),*contract.get('invariants',[])])
    if not ids or len(set(ids))!=len(ids):raise ValueError('合同复核需要唯一且非空的要求 ID')
    invariants={item['id'] for item in contract.get('invariants',[]) if item.get('kind')=='correctness'}
    slots=create_model('RequiredAssessments',__base__=Strict,
        **{key:(RequirementAssessment | InapplicableAssessment if key in invariants else RequirementAssessment,
                Field(description='仅评估以下要求：'+key+('；确实不涉及时可标not_applicable并解释原因' if key in invariants else '；用户要求不得标不适用'))) for key in ids})
    base=ContractReview if has_tables else ContractContentReview
    fields={'results':(slots,Field(description='必填的具名评估槽位，包含每个不变量。不得使用列表或 requirement_id 字段。'))}
    if has_tables:
        paths=tuple(dict.fromkeys(artifact_paths))
        if not table_sources or not paths:raise ValueError('SQL 复核需要服务端绑定的来源和输出路径')
        query=create_model('BoundTableQuery',__base__=BoundTableQuery,
            artifact_path=(Literal[paths],Field(description='一个已声明的 CSV/TSV 输出，绝不能是文档路径。')),
            source_sql=(str,Field(min_length=1,max_length=20000,description='只读查询；可用来源表：'+json.dumps(table_sources,ensure_ascii=False)+'。不能引用 result 或 artifact 输出表。')))
        if structured_tables:
            query=create_model('BoundTablePlan',__base__=BoundTablePlan,
                artifact_path=(Literal[paths],Field(description='已声明的输出文件。')))
            if source_columns is not None and artifact_columns is not None:
                source=_header_bound_plan('ReviewSourceTable',source_columns)
                variants=[create_model('BoundTablePlan'+str(index),__base__=BoundTablePlan,
                    artifact_path=(Literal[path],...),source=(source,...),
                    artifact=(_header_bound_plan('ReviewOutputTable'+str(index),{'result':artifact_columns[path]}),...))
                    for index,path in enumerate(paths)]
                from typing import Union
                query=variants[0] if len(variants)==1 else Union[tuple(variants)]
        if paired_tables:
            source_names=tuple(dict.fromkeys(c for values in (source_columns or {}).values() for c in values))
            if not source_names:raise ValueError('配对核对需要真实来源列')
            source_projection=create_model('PairedSourceField',__base__=Projection,
                columns=(list[Literal[source_names]],Field(default_factory=list,max_length=3)))
            source_filter=create_model('PairedSourceFilter',__base__=Predicate,column=(Literal[source_names],...))
            variants=[]
            for index,path in enumerate(paths):
                names=tuple(artifact_columns[path])
                artifact_projection=create_model('PairedOutputField'+str(index),__base__=Projection,
                    columns=(list[Literal[names]],Field(default_factory=list,max_length=3)))
                pair=create_model('PairedField'+str(index),__base__=ProjectionPair,
                    source=(source_projection,...),artifact=(artifact_projection,...))
                artifact_filter=create_model('PairedOutputFilter'+str(index),__base__=Predicate,column=(Literal[names],...))
                variants.append(create_model('PairedTableCheck'+str(index),__base__=PairedTablePlan,
                    artifact_path=(Literal[path],...),table=(Literal[tuple(table_sources)],...),
                    fields=(list[pair],Field(min_length=1,max_length=32)),
                    source_filters=(list[source_filter],Field(default_factory=list,max_length=20)),
                    artifact_filters=(list[artifact_filter],Field(default_factory=list,max_length=20))))
            from typing import Union
            query=variants[0] if len(variants)==1 else Union[tuple(variants)]
        fields['table_checks']=(list[query],Field(default_factory=list,max_length=20,description='数值对账：比较业务主键、真实数值及必要的口径字段。不要将可合理改写的说明或备注逐字对账。展示单位不同但语义等价时，需依据原始资料在查询中显式统一口径；不能忽略币种或数量单位差异，不能暗中换算。文本语义另由 results 评估。'))
    return create_model(base.__name__,__base__=base,**fields)


def validate_contract_slot(key,value,payload,id_map=None):
    """检查点只保留已通过格式、引用和适用性校验的单项；不代替业务判断。"""
    actual=(id_map or {}).get(key,key)
    contract=payload.get('work_contract',{})
    scoped={**contract,**{group:[entry for entry in contract.get(group,[]) if entry['id']==actual]
                         for group in ('active','invariants')}}
    if not scoped.get('active') and not scoped.get('invariants'):raise ValueError('未知的复核槽位')
    narrowed={**payload,'work_contract':scoped}
    single=bound_contract_review(scoped).model_validate({'results':{actual:value}})
    return observed_review(contract_observations(single,narrowed),narrowed)


def prepare_review_repair(schema,raw,*,validate_slot=None,errors=None):
    '保留符合模式的部分评估；绝不代填缺失结论。'
    if not isinstance(raw,dict) or not isinstance(raw.get('results'),dict):return None
    field=schema.model_fields.get('results')
    slots=getattr(field.annotation if field else None,'model_fields',None)
    if not slots or not raw['results'] or set(raw)-set(schema.model_fields):return None
    if set(raw['results'])-set(slots):return None
    valid={};missing=[]
    for key,info in slots.items():
        try:
            value=TypeAdapter(info.annotation).validate_python(raw['results'][key]).model_dump(mode='json')
            if validate_slot is not None:validate_slot(key,value)
            valid[key]=value
        except (KeyError,ValueError,TypeError) as error:
            missing.append(key)
            if errors is not None:
                if isinstance(error, KeyError):
                    reason = '未返回该判断项'
                else:
                    reason = error.errors(include_input=False)[0]['msg'] if hasattr(error,'errors') else str(error)
                errors[key] = reason[:360]
    if not missing:return None
    try:
        partial={'results':valid}
        for key,info in schema.model_fields.items():
            if key=='results':continue
            value=raw[key] if key in raw else info.get_default(call_default_factory=True)
            adapter=TypeAdapter(info.annotation)
            partial[key]=adapter.dump_python(adapter.validate_python(value),mode='json')
    except (ValueError,TypeError):return None
    pending=create_model('MissingAssessments',__base__=Strict,
        **{key:(slots[key].annotation,Field(description='此前缺失或无效的必填评估：'+key)) for key in missing})
    repair=create_model(schema.__name__,__base__=schema,results=(pending,Field(description='仅填写待修复评估；已通过校验的结果由服务端保留。')))
    return repair,partial,missing


def merge_review_repair(schema,partial,response):
    patch=response.model_dump(mode='json')
    if set(partial['results']) & set(patch['results']):raise ValueError('补全不能替换已完成的复核评估')
    combined={**partial,'results':{**partial['results'],**patch['results']}}
    for key in ('issues','table_checks'):
        if key in schema.model_fields:
            values=[*partial.get(key,[]),*patch.get(key,[])]
            combined[key]=list({json.dumps(value,sort_keys=True,ensure_ascii=False):value for value in values}.values())
    return schema.model_validate(combined)


def review_wire_contract(contract):
    '使用请求内的简短标识；持久 ID 仍由台账管理。'
    aliases={};wire={**contract}
    for group in ('active','invariants'):
        entries=[]
        for entry in contract.get(group,[]):
            key=f'C{len(aliases)+1}'
            aliases[key]=entry['id'];entries.append({**entry,'id':key})
        wire[group]=entries
    if len(set(aliases.values()))!=len(aliases):raise ValueError('台账中的要求 ID 重复')
    return wire,aliases


def contract_observations(result,payload,id_map=None,table_sources=None):
    contract=payload.get('work_contract',{})
    obligations={x['id']:x for x in [*contract.get('active',[]),*contract.get('invariants',[])]}
    observations=[];seen=set()
    evidence=review_evidence(payload)
    items=result.results
    if isinstance(items,Strict):
        items=[(InvariantVerdict if value['status']=='not_applicable' else RequirementVerdict)(requirement_id=key,**value)
               for key,value in items.model_dump().items()]
    for item in items:
        if id_map is not None:
            if item.requirement_id not in id_map:raise ValueError('未知的本次复核 ID：'+item.requirement_id)
            item=item.model_copy(update={'requirement_id':id_map[item.requirement_id]})
        if item.requirement_id not in obligations or item.requirement_id in seen:
            raise ValueError('要求结论的 ID 未知或重复：'+item.requirement_id)
        seen.add(item.requirement_id);requirement=obligations[item.requirement_id]
        if requirement.get('artifact_path') and item.status=='satisfied':
            item=item.model_copy(update={'evidence_refs':normalize_evidence_refs(item.evidence_refs,evidence)})
            if not any(evidence.get(ref,{}).get('path')==requirement['artifact_path'] for ref in item.evidence_refs):
                valid=[ref for ref,v in evidence.items() if v['path']==requirement['artifact_path']]
                raise ValueError('独立交付结论必须引用该独立文件的实际内容：'+requirement['artifact_path']+'；此文件编号示例：'+','.join(valid[:6]))
        invariant=requirement.get('kind')=='correctness'
        if item.status=='not_applicable' and not invariant:raise ValueError('用户要求不能标为不适用')
        if item.status=='not_applicable' and item.requirement_id=='invariant-date-provenance':
            for document in payload.get('artifact_content',{}).values():
                content=document.get('content','') if isinstance(document,dict) else str(document)
                if isinstance(document,dict) and document.get('truncated'):
                    raise ValueError('日期检查不能在成果证据截断时声明不适用')
                match=re.search(r'\d{4}\s*(?:年|[-/.])\s*\d{1,2}|\d{1,2}\s*月\s*\d{1,2}|(?:星期|周)[一二三四五六日天]|\d{1,2}[:：]\d{2}|\d{1,2}\s*点(?:钟|半)?',content)
                if match:raise ValueError('实际成果含日期或时刻，不能标不适用；请核对其对象与依据：'+match[0])
        feedback=item.feedback
        if item.correction:
            # observed_review 根据这些引用解析精确证据。
            # 不要要求模型再次复制该文本：缺失项发现
            # 无法引用不存在的文本，改写也不构成新证据。
            feedback='需要修正：'+item.correction
        observations.append(ContentObservation(check=requirement.get('topic',requirement['quote']),
            requirement_ids=[item.requirement_id],status=item.status,
            requirement_source='correctness' if invariant else 'user',
            requirement=requirement['quote'],evidence_refs=item.evidence_refs,feedback=feedback,
            defect_type='correctness' if invariant else 'requirement'))
    # 紧凑的 ID 绑定结论无法表达所有内容本身的缺陷。
    # 额外缺陷使用相同的、经服务端校验的交付物引用，
    # 并始终阻止交付；不得悄然丢弃或降为建议。
    for issue in result.issues:
        observations.append(ContentObservation(check=issue.check,status='defect',
            requirement_source='correctness',requirement=issue.feedback,
            evidence_refs=issue.evidence_refs,feedback=issue.feedback,defect_type='correctness'))
    checks=getattr(result,'table_checks',[])
    if table_sources is not None:
        compiled=[]
        for check in checks:
            if isinstance(check,PairedTablePlan):
                source_columns={alias:table_columns(payload['input_content'][path],path) for alias,path in table_sources.items()}
                output_columns={'result':table_columns(payload['artifact_content'][check.artifact_path],check.artifact_path)}
                source_sql,artifact_sql=compile_pair(check,source_columns,output_columns)
                compiled.append(TableReconciliation(sources=table_sources,artifact_path=check.artifact_path,
                    purpose=check.purpose,source_sql=source_sql,artifact_sql=artifact_sql))
            elif isinstance(check,BoundTablePlan):
                source_columns={alias:table_columns(payload['input_content'][path],path) for alias,path in table_sources.items()}
                output_columns={'result':table_columns(payload['artifact_content'][check.artifact_path],check.artifact_path)}
                compiled.append(TableReconciliation(sources=table_sources,artifact_path=check.artifact_path,purpose=check.purpose,
                    source_sql=compile_plan(check.source,table_sources,source_columns),
                    artifact_sql=compile_plan(check.artifact,{'result'},output_columns)))
            else:compiled.append(TableReconciliation(sources=table_sources,**check.model_dump()))
        checks=compiled
    return ContentReview(observations=observations,table_checks=checks)


def review_evidence(payload):
    """文件行与服务端操作回执共用可校验引用，绝不接受模型自报回执。"""
    refs=artifact_evidence(payload.get('artifact_content',{}))
    for index,receipt in enumerate(payload.get('operation_evidence',[]),1):
        refs[f'O{index}']={'path':'服务端操作回执',
                          'text':json.dumps(receipt,ensure_ascii=False,sort_keys=True)}
    return refs



def content_defect_without_invalid_tables(schema,raw,payload,id_map,table_sources):
    """保留已校验且有真实证据的内容缺陷；无效数值规格不能挡住必要修正。"""
    if not isinstance(raw,dict) or not raw.get('table_checks'):return None
    try:
        candidate=schema.model_validate({**raw,'table_checks':[]})
        review=observed_review(contract_observations(candidate,payload,id_map,table_sources),payload)
    except (ValueError,TypeError):return None
    # 从不补造缺失槽位、证据或通过结论。内容通过时仍走原数值核对与重试。
    return candidate if not review.passed else None


def artifact_evidence(artifacts):
    refs={}
    for document,(path,value) in enumerate(artifacts.items(),1):
        content=value.get('content','') if isinstance(value,dict) else str(value)
        number=0
        for line in content.splitlines():
            if not line.strip():continue
            for offset in range(0,len(line),800):
                number+=1
                refs[f'A{document}L{number}']={'path':path,'text':line[offset:offset+800]}
    return refs


def normalize_evidence_refs(references,refs):
    """独立文件绑定与内容审阅使用同一严格的行范围展开规则。"""
    normalized=[];selected=[]
    for ref in references:
        parts=[part.strip() for part in re.split(r'[,，、;；]',ref)]
        normalized.extend(parts if 1<len(parts)<=20 and all(p in refs for p in parts) else [ref])
    for ref in normalized:
        match=re.fullmatch(r'A(\d+)L(\d+)\s*[-–—]\s*(?:A(\d+))?L?(\d+)',ref)
        if not match:selected.append(ref);continue
        document,start,other,end=match.groups();start=int(start);end=int(end)
        if (other is not None and other!=document) or end<start or end-start>500:
            raise ValueError('无效的证据范围：'+ref)
        expanded=[f'A{document}L{line}' for line in range(start,end+1)]
        if any(key not in refs for key in expanded):raise ValueError('证据范围包含不存在的行：'+ref)
        selected.extend(expanded)
    return list(dict.fromkeys(selected))


def observed_review(result,payload,emit=None):
    '根据状态推导结论；拒绝缺乏依据的缺陷，绝不自动判其通过。'
    def text(value):
        return value.get('content','') if isinstance(value,dict) else str(value)
    def contains(quote,values):
        normalized=''.join(quote.split())
        return bool(normalized) and any(normalized in ''.join(str(value).split()) for value in values)
    refs=review_evidence(payload)
    # 常规同文档范围只是现有精确引用的另一种写法。
    # 展开时必须无损；绝不截断或编造行。
    observations=[]
    for item in result.observations:
        observations.append(item.model_copy(update={'evidence_refs':normalize_evidence_refs(item.evidence_refs,refs)}))
    result=result.model_copy(update={'observations':observations})
    resolved=resolve_requirements(result.requirements,requirement_sources(payload))
    conflicts=compare_facts(result.facts,refs)
    user=[payload.get('objective',''),payload.get('current_request',''),payload.get('rubric','')]
    user.extend(x.get('answer','') for x in payload.get('human_inputs',[]))
    user.extend(x.get('text','') for x in payload.get('work_contract',{}).get('request_history',[]))
    sources=[text(x) for x in payload.get('input_content',{}).values()]
    # 检索到的中间原文和首尾摘要属于同一冻结来源，必须与其哈希一致。
    # 否则新增取证路径反而会在引用校验处被误判为模型编造。
    for passage in payload.get('source_passages',[]):
        origin=payload.get('input_content',{}).get(passage.get('path'))
        if (isinstance(origin,dict) and origin.get('sha256')
                and passage.get('sha256')==origin['sha256'] and isinstance(passage.get('text'),str)):
            sources.append(passage['text'])
    findings=[]
    contract=payload.get('work_contract',{})
    if contract:
        # 紧凑复核模型评估冻结的 ID，而非新提取的列表。
        resolved={'active':contract.get('active',[]),'superseded':contract.get('superseded',[]),
                  'coverage':'frozen_work_contract; 用户答复和原始用户指令仍是权威依据'}
    obligations={x['id']:x for x in [*contract.get('active',[]),*contract.get('invariants',[])]}
    required=set(obligations)
    mentioned={key for x in result.observations for key in x.requirement_ids}
    covered={key for x in result.observations if x.status!='advisory' for key in x.requirement_ids}
    if mentioned-required:raise ValueError('复核引用了未知的要求 ID')
    if required-covered:raise ValueError('要求覆盖不完整：'+', '.join(sorted(required-covered)))
    for item in result.observations:
        for key in item.requirement_ids:
            obligation=obligations[key]
            if obligation.get('kind')=='correctness':
                if item.requirement_source!='correctness':raise ValueError('不变量需要 correctness 观察')
            elif item.status=='not_applicable':raise ValueError('用户要求不能标为不适用')
            elif not contains(item.requirement,[obligation['quote']]) and not contains(obligation['quote'],[item.requirement]):
                raise ValueError('观察没有评估其声称覆盖的要求：'+key)
    substantive_requirements={''.join(item.requirement.split()) for item in result.observations
        if item.status!='advisory' and item.requirement_source in {'user','source'} and item.requirement.strip()}
    if not any(x.status!='advisory' for x in result.observations):
        raise ValueError('仅有可选建议不能证明内容通过验收。请评估当前的实质性要求。')
    for item in result.observations:
        if any(ref not in refs for ref in item.evidence_refs):
            raise ValueError('复核观察必须引用当前交付物的真实行 ID：'+item.check
                +'；无效项='+repr([ref for ref in item.evidence_refs if ref not in refs])
                +'；请选择精确 ID，例如'+', '.join(list(refs)[:8])+'；不得将范围或文件名用作 ID')
        if (item.status=='advisory' and item.requirement_source in {'user','source'}
                and contains(item.requirement,user if item.requirement_source=='user' else sources)
                and ''.join(item.requirement.split()) not in substantive_requirements):
            raise ValueError('引用的明确要求不能仅作为可选建议评估。先依据真实交付物证据将当前要求评为 satisfied 或 defect，再将额外改进保留为 advisory。仅修复复核结果，不修改交付物：'+item.check)
        if item.status!='advisory':
            if item.status=='defect':
                if item.defect_type=='conflict' and ((not result.facts and len(set(item.evidence_refs))<2) or (result.facts and not any(
                        all(refs[ref]['text'] in conflict.evidence for ref in item.evidence_refs)
                        for conflict in conflicts))):
                    raise ValueError('冲突需要可比较且相互矛盾的事实；无关事实或未陈述的假设不构成矛盾')
                basis=user if item.requirement_source=='user' else sources
                if item.requirement_source!='correctness' and not contains(item.requirement,basis):
                    raise ValueError('被判未通过的要求缺乏适用用户要求或权威来源的依据：'+item.check)
                if not item.requirement.strip():raise ValueError('缺陷必须对应具体要求或事实规则。')
                if item.requirement_source=='user' and any(item.requirement in entry['quote']
                        for entry in resolved['superseded']) and not any(item.requirement in entry['quote']
                        for entry in resolved['active']):
                    raise ValueError('被判未通过的要求已被后续用户指令取代')
        advisory=item.status=='advisory'
        findings.append(Finding(check=('建议：' if advisory else '')+item.check,
            passed=item.status!='defect',evidence='；'.join(refs[ref]['path']+'：'+refs[ref]['text'] for ref in item.evidence_refs),
            feedback=('可选建议（不影响验收）：' if advisory else '不适用：' if item.status=='not_applicable' else '')+item.feedback))
    findings.extend(conflicts)
    if emit:
        emit('requirements_resolved',version=requirement_version(payload),**resolved)
        emit('review_facts',facts=[x.model_dump() for x in result.facts],conflicts=len(conflicts),
             coverage='仅为提取出的事实；不能证明完整的语义覆盖')
    return Review(passed=all(f.passed for f in findings),findings=findings,table_checks=result.table_checks)
