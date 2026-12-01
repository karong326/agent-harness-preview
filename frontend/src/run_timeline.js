import {publicTurnError} from './user_facing.js';
const phases = {planning:'制定工作计划',executing:'开始执行',reviewing:'开始验收',
  revising:'根据复核结果调整',waiting:'等待人工处理',succeeded:'任务完成',failed:'任务未完成',failed_acceptance:'复核未通过'};
const statuses = {pending:'待处理',in_progress:'进行中',completed:'已完成'};
const choices = {approve:'批准执行',reject:'拒绝执行',retry:'确认并重试',skip:'跳过此步骤'};
export const publicWorkText = value => typeof value === 'string' ? value.slice(0,600)
  .replace(/(?:通过|用)\s+ask_user\s+询问/g,'询问')
  .replace(/\bask_user\b/g,'人工询问').replace(/\bwrite_todos\b/g,'工作计划')
  .replace(/\bread_text\b|\bread_file\b/g,'读取文件').replace(/\breplace_text\b/g,'局部修改文件').replace(/\bwrite_text\b|\bwrite_file\b/g,'生成文件') : '';
const text = publicWorkText;
const methods={query_data:'读取完整表格，按明确口径核算并保留来源行号',export_query:'核算完整表格并导出全部结果与来源行号',read_text:'读取工作区文件中的文本',read_file:'读取工作区文件中的文本',
  replace_text:'精确修改唯一文本片段，保留其余内容',write_text:'将内容写入工作区文件',write_file:'将内容写入工作区文件',
  ask_user:'暂停执行，等待你的答复后继续',list_files:'列出当前工作区的资料',calendar_date:'按公历日期计算星期，不依赖模型记忆',
  web_search:'根据检索条件读取搜索页面，结果仅作为线索',search_products:'按检索条件从已配置来源发现候选线索',
  web_open:'读取公开网页并保留来源依据',web_follow:'沿已观察到的网页链接继续读取',web_evidence:'读取之前保存的来源片段',
  file_details:'核对当前任务文件的大小与内容指纹，不修改文件',find_in_files:'在当前任务的文本资料中查找指定内容，结果受检索预算限制',
  move_file:'按批准的目标路径移动文件，不覆盖已有文件',archive_file:'将文件移入可恢复归档，保留恢复编号',archive_files:'按一次批准的文件清单批量归档，每份保留独立恢复编号',restore_file:'根据恢复编号还原文件，不覆盖已有文件',
  read_document:'加载实际文件内容并核对解析方式与内容指纹',write_document:'生成真实文档文件，之后读回复核内容',write_spreadsheet:'生成真实工作簿，之后核对单元格内容',
  list_skills:'查看本账号技能版本与当前任务快照',prepare_skill:'校验并保存候选技能，尚未启用',download_skill_candidate:'下载固定提交的候选技能，校验后保留来源；不执行脚本',
  activate_skill:'批准后启用本账号未来任务使用的技能，保留旧版本',rollback_skill:'恢复已归档的技能版本，当前任务快照保持不变',deactivate_skill:'停用未来任务的个人技能，保留可恢复版本',
  mcp_status:'查看已配置工具的权限和当前账号启用范围',refresh_mcp:'重新检查已配置的服务连接及工具结构，不增加权限',set_mcp_tools:'批准后更新本账号未来任务的工具选择',rollback_mcp_config:'恢复本账号以前的工具选择',
  task:'围绕当前工作计划开展专项处理，汇总实际发现、依据与未解决事项',
  execute_command:'运行已配置并获授权的检查'};
function publicSource(url){try{const parsed=new URL(url);return ['https:','http:'].includes(parsed.protocol)?text(parsed.hostname+parsed.pathname):'';}catch{return '';}}
function outcome(data) {
  if(data.failed) {
    const content=data.result?.content;
    const error=typeof content==='string'?content:Array.isArray(content)?content.filter(item=>item.type==='text').map(item=>item.text||'').join('\n'):'';
    if(/文件不存在|FileNotFoundError/.test(error)) return '未找到可处理的文件；请核对路径及文件类型，本次操作未完成。';
    if(/批量归档中断/.test(error)) return '批量归档中途停止，可能已有部分文件归档；请先核对归档回执与恢复编号，仅处理尚未归档的文件。';
    if(/\bpath:\s*Field required/i.test(error)) return '缺少目标文件名，工具在写入前已拒绝本次操作；需要补齐文件目标后再执行。';
    if(/Field required/i.test(error)) return '工具调用缺少必要参数，本次操作未执行；需要补齐参数后再执行。';
    const columns=error.match(/rows第(\d+)行有(\d+)列，headers要求(\d+)列/);
    if(columns)return `表格第${columns[1]}行有${columns[2]}列，表头要求${columns[3]}列；已拒绝写入，现有文件未修改。需按列名对齐后重试。`;
    if(/原文未找到或不唯一/.test(error))return '局部修改的原文未找到或不唯一，文件未修改；需要重新读取并定位唯一片段。';
    return '本次操作未完成，不能记为完成。';
  }
  const content=data.result?.content;
  if(['list_skills','prepare_skill','download_skill_candidate','activate_skill','rollback_skill','deactivate_skill','mcp_status','refresh_mcp'].includes(data.tool)) {
    try {const result=typeof content==='string'?JSON.parse(content):content;
      if(data.tool==='list_skills' && Array.isArray(result.personal) && Array.isArray(result.current_run))return `已读取 ${result.personal.length} 项个人技能和 ${result.current_run.length} 项当前任务的冻结技能。`;
      if(['prepare_skill','download_skill_candidate'].includes(data.tool) && result.candidate_id)return `候选技能 ${text(result.name)} 已保存并校验，尚未启用；未执行下载脚本。`;
      if(['activate_skill','rollback_skill'].includes(data.tool) && result.active)return `个人技能 ${text(result.name)} 已启用，仅影响本账号后续任务。`;
      if(data.tool==='deactivate_skill' && result.active===false)return `个人技能 ${text(result.name)} 已停用，版本保留，可恢复；当前任务快照保持不变。`;
      if(data.tool==='mcp_status' && result.current_run){const services=Object.values(result.current_run);return `已读取 ${services.length} 项服务、${services.reduce((count,server)=>count+(server.tools||[]).length,0)} 个工具的配置；连接结果以实际操作回执为准。`;}
      if(data.tool==='refresh_mcp' && Array.isArray(result.tools))return `已重新检查 ${result.tools.length} 个已授权工具；未增加权限或安装服务程序。`;
    } catch {}
  }
  if(data.tool==='read_document') {
    try {const result=typeof content==='string'?JSON.parse(content):content;
      if(result?.parser && typeof result.text==='string')return `已加载 ${text(result.path)}，获得 ${Array.from(result.text).length} 个字符${result.truncated?'（部分内容，未展示全文）':''}，并记录文件内容指纹；内容正确性仍需复核。`;
    } catch {}
    return '文档加载操作已返回，具体内容以随后复核为准。';
  }
  if(data.tool==='calendar_date') {
    try {const result=typeof content==='string'?JSON.parse(content):content;
      if(result?.date && result?.weekday)return `已核对 ${text(result.date)}：${text(result.weekday)}。`;
    } catch {}
    return '日历查询已返回，具体日期需核对。';
  }
  if(['file_details','find_in_files','move_file','archive_file','archive_files','restore_file'].includes(data.tool)) {
    let result;
    try {
      const raw=typeof content==='string'?JSON.parse(content):content;
      result=Array.isArray(raw)?JSON.parse(raw.find(block=>block.type==='text')?.text||'{}'):raw;
    } catch {}
    if(result && typeof result==='object') {
      if(data.tool==='file_details' && Number.isSafeInteger(result.bytes))return `已核对 ${text(result.path)}，共 ${result.bytes} 字节，并取得内容指纹；内容正确性仍需复核。`;
      if(data.tool==='find_in_files' && Array.isArray(result.matches))return `找到 ${result.matches.length} 处匹配，保留文件名、行号与片段${result.truncated?'；已达到预算或存在跳过的大文件，结果不完整':''}。`;
      if(data.tool==='move_file' && result.destination)return `已将 ${text(result.source)} 移动到 ${text(result.destination)}。`;
      if(data.tool==='archive_file' && result.recovery_id)return `已归档 ${text(result.path)}，可恢复；恢复编号：${text(result.recovery_id)}。`;
        if(data.tool==='archive_files' && Array.isArray(result.archived))return `已归档 ${result.archived.length} 份文件，均可恢复：`+result.archived.map(item=>`${text(item.path)}（恢复编号：${text(item.recovery_id)}）`).join('；')+'。';
      if(data.tool==='restore_file' && result.restored)return `已恢复到 ${text(result.path)}。`;
    }
    return '文件操作已返回，具体结果需结合操作记录核对。';
  }
  if(data.tool==='replace_text') {
    try {const receipt=JSON.parse(content);if(receipt.replacements===1 && receipt.sha256) return `已局部修改1处，文件共 ${receipt.bytes} 字节；内容复核单独记录。`;} catch {}
    return '局部修改操作已返回，具体结果需结合操作回执核对。';
  }
  if(['write_text','write_file','write_document','write_spreadsheet'].includes(data.tool)) {
    try {const receipt=JSON.parse(content);if(Number.isSafeInteger(receipt.bytes)&&receipt.bytes>=0) return `文件已写入，共 ${receipt.bytes} 字节；内容复核单独记录。`;} catch {}
    return '文件写入操作已完成；内容复核单独记录。';
  }
  if(['read_text','read_file'].includes(data.tool) && typeof content==='string') return `已取得返回文本片段，共 ${Array.from(content).length} 个字符（可能包含行号或截取标记）；源文件大小另行核对。`;
  if(['query_data','export_query'].includes(data.tool)){try{const result=JSON.parse(content);const records=Object.values(result.sources||{}).reduce((sum,source)=>sum+(source.records||0),0);return `已处理 ${records} 条来源记录，得到 ${result.row_count} 条结果${result.preview_truncated?'；页面仅展示结果预览':''}${result.artifact?'；完整明细已保存为 '+text(result.artifact.path):''}。计算口径与业务结论仍需复核。`;}catch{return '全量表格核算已返回，请结合保存的明细复核。';}}
  if(data.tool==='ask_user') return '你的答复已接收，任务继续处理。';
  if(['web_search','web_open','web_follow','web_evidence','search_products'].includes(data.tool)) {
    let result;try{result=typeof content==='string'?JSON.parse(content):content;}catch{}
    if(result && typeof result==='object') {
      if(Array.isArray(result.leads))return `发现 ${result.leads.length} 条候选线索；尚未核验详情、规格或价格。`;
      const source=publicSource(result.url),title=text(result.title);
      if(result.status && result.status!=='ok')return `来源${source?' '+source:''}：${({blocked:'访问受限',empty:'没有取得可用内容',failed:'读取失败',partial:'仅获得部分内容'})[result.status] || '结果未确认'}，不能作为完整有效依据。`;
      if(result.status==='ok')return `已读取${title?'“'+title+'”':''}${source?'（'+source+'）':''}，获得 ${typeof result.text==='string'?result.text.length:0} 个字符${Array.isArray(result.links)?'、'+result.links.length+' 条链接':''}；网页信息仍需按任务要求核验。`;
    }
    return '查询操作已返回；尚无可展示的有效来源结果，不能据此确认信息。';
  }
  return '操作执行完成；工作结果以随后记录和复核为准。';
}

function action(name, args = {}, plan = []) {
  if (!name) return null;
  const path=text(args.path || args.file_path);
  if(name==='read_file' && path.replace(/^\//,'').startsWith('skills/'))return '查阅技能说明：'+text(path.replace(/^\//,'').split('/')[1]||'工作指南');
  if(name==='calendar_date')return `核对日期 ${text(args.iso_date)}`;
  if (path.startsWith('.harness/')) return null;
  if (['read_text','read_file','read_document'].includes(name)) return path ? `读取 ${path}` : '读取资料';
  if (['write_text','write_file','write_document','write_spreadsheet'].includes(name)) return path ? `生成 ${path}` : '生成文件';
  const extensions={list_skills:'查看技能清单',prepare_skill:'准备候选技能',download_skill_candidate:'下载候选技能',activate_skill:'启用个人技能',rollback_skill:'回滚个人技能',deactivate_skill:'停用个人技能',skill_versions:'查看技能历史版本',mcp_status:'查看工具服务状态',refresh_mcp:'检查并重新连接工具服务',set_mcp_tools:'调整个人工具选择',rollback_mcp_config:'回滚个人工具选择'};
  if(extensions[name])return extensions[name]+(args.name?`：${text(args.name)}`:'');
  if (['replace_text','edit_file','apply_patch'].includes(name)) return path ? `修改 ${path}` : '修改文件';
  if(name==='file_details')return path?`核对文件 ${path}`:'核对文件';
  if(name==='find_in_files')return '查找文件内容：'+text(args.query);
  if(name==='move_file')return `移动文件 ${text(args.source)} → ${text(args.destination)}`;
  if(name==='archive_file')return path?`归档文件 ${path}`:'归档文件';
  if(name==='archive_files')return `批量归档文件（${Array.isArray(args.paths)?args.paths.length:0}份）`;
  if(name==='restore_file')return '恢复文件：'+text(args.destination);
  if(['query_data','export_query'].includes(name))return '核算完整表格：'+text(Object.values(args.tables||{}).join('、'));
  if (name === 'write_todos') return null;
  if (name === 'ask_user') return '获取你的补充信息';
  if (['publish_work','publish_result'].includes(name)) return null;
  if (['ls','list_files','list_workspace','glob'].includes(name)) return '查看资料目录';
  if (name === 'grep') return '查找资料中的相关内容';
  if (name === 'compact_conversation') return '整理已有工作信息';
  if (name === 'task') {
    const current=plan.filter(step=>step.status==='in_progress').map(step=>text(step.content)).filter(Boolean);
    return '专项处理' + (current.length ? `：${current.slice(0,2).join('、')}` : '');
  }
  if (['web_search','search_web','search_products'].includes(name)) return '检索资料' + (args.query ? `：${text(args.query)}` : '') + (args.source?`（${text(args.source)}）`:'');
  if(name==='web_follow')return '沿已记录的网页链接继续查询';
  if(name==='web_evidence')return '复查已保存的网页依据';
  if (['web_open','open_web','browse_web','fetch_web','read_web'].includes(name)) {
    let location=''; try {const url=new URL(args.url); location=url.hostname+url.pathname;} catch {}
    return '阅读网页' + (location ? `：${text(location)}` : '');
  }
  if (name === 'execute_command') return '执行已配置检查' + (args.profile ? `：${text(args.profile)}` : '');
  return path ? `处理 ${path}` : '扩展操作';
}

export function projectRunTimeline(events = [], contract = null) {
  const entries=[], calls=new Map(), requests=new Map();
  let previousPlan=null;
  const append=(event,title,details=[])=>{
    const entry={id:event.id,title,time:event.time||'',details}; entries.push(entry); return entry;
  };
  for (const event of events) {
    const data=event?.data||{};
    const key=`${data.agent || ''}:${data.call_id || ''}`;
    if(event.type==='model_start' && data.stage==='summarization') {
      append(event,'整理已有工作信息',['整理较长的交流与执行记录，保留任务要求和已有结果。']);
    } else if(event.type==='model_call_failed' || event.type==='error') {
      const message=data.category ? publicTurnError(data) : publicTurnError(data.message);
      const details=[message];
      if(data.stage==='summarization')details.unshift('失败环节：整理已有工作信息。');
      append(event,event.type==='error'?'任务未完成':'模型请求未完成',details);
    } else if (event.type==='tool_start') {
      const title=action(data.tool,data.args && typeof data.args==='object' ? data.args : {},previousPlan||[]);
      if(title && !calls.has(key)) {
        const entry=append(event,`${title} · 进行中`);
        Object.assign(entry,{operation:title,method:methods[data.tool]||'执行本轮获授权的操作',outcome_status:'running'});
        calls.set(key,entry);
        if(Array.isArray(data.steps))entry.details=data.steps.map(step=>`对应工作步骤：${text(step.title)}`).filter(item=>!item.endsWith('：'));
      }
    } else if(event.type==='tool_end') {
      let entry=calls.get(key);
      const title=entry?.title.replace(/ · 进行中$/,'') || action(data.tool);
      if(!title) continue;
      if(!entry) entry=append(event,title);
      entry.title=`${title} · ${data.failed ? '未完成' : '已完成'}`;
      entry.finished_at=event.time||'';
      entry.outcome_status=data.failed?'failed':'completed';
      entry.outcome=outcome(data);
    } else if(event.type==='plan_update') {
      if (!Array.isArray(data.todos)) continue;
      const occurrences=new Map();
      const plan=data.todos.map(todo=>{
        const content=String(todo?.content || '');
        const occurrence=occurrences.get(content)||0;
        occurrences.set(content,occurrence+1);
        return {key:JSON.stringify([content,occurrence]),content,status:todo?.status||'pending'};
      });
      const first=previousPlan===null;
      const before=new Map((previousPlan||[]).map(todo=>[todo.key,todo]));
      const after=new Map(plan.map(todo=>[todo.key,todo]));
      const details=[];
      for(const todo of plan) {
        const old=before.get(todo.key), label=statuses[todo.status]||'待处理';
        if(first) details.push(`${label}：${text(todo.content)}`);
        else if(!old) details.push(`新增步骤：${text(todo.content)}（${label}）`);
        else if(old.status!==todo.status) details.push(`${label}：${text(todo.content)}`);
      }
      for(const todo of previousPlan||[]) if(!after.has(todo.key)) details.push(`移除步骤：${text(todo.content)}`);
      if(!first && !details.length && JSON.stringify(plan.map(todo=>todo.key))!==JSON.stringify(previousPlan.map(todo=>todo.key))) {
        details.push('调整步骤顺序：'+plan.map(todo=>text(todo.content)).join(' → '));
      }
      if(!first && details.length) append(event,'工作计划已更新',details);
      previousPlan=plan;
    } else if(event.type==='interrupt') {
      for(const request of data.requests || []) {
        requests.set(request.id,request.value||{});
        const value=request.value||{};
        const title=value.type==='question' ? '等待你的答复' : value.type==='uncertain_execution' ? '等待确认上次操作结果' : '等待你的批准';
        const details=[text(value.question),action(value.tool,value.args||{}),
          ...(value.steps||[]).map(step=>`当时进行中的步骤：${text(step.title)}`)].filter(Boolean);
        append({...event,id:`${event.id}:${request.id}`},title,details);
      }
    } else if(event.type==='human_response') {
      const request=requests.get(data.request_id)||{};
      const question=data.request_type==='question';
      if(data.request_type==='uncertain_execution' && data.decision==='skip' && request.call_id) {
        const matching=[...calls.entries()].filter(([identity])=>identity.endsWith(`:${request.call_id}`));
        if(matching.length===1) {
          const entry=matching[0][1];
          entry.title=entry.title.replace(/ · 进行中$/,'') + ' · 结果未确认，已跳过';
          entry.finished_at=event.time||'';
          entry.outcome_status='uncertain';
          entry.outcome='上次操作结果未确认，你选择跳过；不记为完成。';
        }
      }
      append(event,question ? '你补充了信息' : `你的选择：${choices[data.decision] || '已提交'}`,
        [text(request.question),question ? text(data.decision) : action(request.tool,request.args||{}),
          ...(data.steps||[]).map(step=>`当时进行中的步骤：${text(step.title)}`)].filter(Boolean));
    } else if(event.type==='work_update') {
      append(event,text(data.step?.title)||'工作发现',[text(data.summary),
        ...(data.artifacts||[]).map(path=>`相关文件：${text(path)}`)].filter(Boolean));
    } else if(event.type==='review_retry') {
      append(event,'正在自动重试内容复核',['保留已生成的文件，仅重试复核，不重新执行业务操作。']);
    } else if(event.type==='review_resume') {
      append(event,'已收到答复，继续复核',['重新检查现有文件；不重新执行业务操作。']);
    } else if(event.type==='review_retry_exhausted') {
      append(event,'暂停反复复核',['复核服务持续未返回有效结果。已有文件和任务保留，稍后可仅重试内容复核，无需调整业务要求。']);
    } else if(event.type==='review_unavailable') {
      append(event,'内容复核暂未完成',['自动重试后仍未取得有效结果。已有文件和任务保留，稍后可仅重试复核，无需补充业务信息。']);
    } else if(event.type==='review_call_finished') {
      append(event,data.outcome==='valid'?'本次内容检查已返回':'本次内容检查未取得有效结果',
        [`耗时 ${Math.round(Number(data.elapsed_ms||0)/1000)} 秒`]);
    } else if(event.type==='work_state_sync') {
      append(event,'正在整合你的答复',[text(data.detail)]);
    } else if(event.type==='work_contract_updated') {
      append(event,'当前任务依据已更新',['后续执行、复核和状态答复使用更新后的要求；沿用原任务和文件权限。']);
    } else if(event.type==='source_values_updated') {
      append(event,'本轮生效数值已更新',[
        ...(data.updates||[]).map(item=>`${text(item.table)} · ${text(item.column)}（${Object.entries(item.where||{}).map(([k,v])=>`${text(k)}=${text(v)}`).join('，')}）：${text(item.base_value)} → ${text(item.value)}；依据：${text(item.quote)}`),
        '原始资料保留；执行与对账使用本轮生效视图，未变更字段仍核对原来源。']);
    } else if(event.type==='work_contract_frozen') {
      if(data.deferred_checks?.length)append({...event,id:`${event.id}:coverage`},'自动检查覆盖说明',[
        ...data.deferred_checks.map(text),'这些建议未作为硬性条件；原始业务要求保留，仍进行内容复核。']);
      const labels={preserve:'保持不变',modify:'允许修改',create:'允许新增'};
      // 历史事件仅保存原话，可从同一冻结版本补回主题；不能借用别轮要求改写历史。
      const details=data.requirement_details || (contract?.revision===data.revision ? contract.active : null);
      const groups=new Map();
      for(const item of details||[]) {
        const quote=typeof item.quote==='string'?item.quote.trim():'';
        const topic=text(item.topic || quote).trim();
        if(!topic)continue;
        const topics=groups.get(quote)||new Set();topics.add(topic);groups.set(quote,topics);
      }
      const requirements=details ? [...groups].map(([quote,topics])=>
        [...topics].join('；')+(quote && !topics.has(text(quote)) ? `（原话：${text(quote)}）` : '')) : (data.requirements||[]);
      append(event,'本轮工作要求与文件范围',[
        ...new Set(requirements.map(text).map(value=>value.trim()).filter(Boolean)),
        ...Object.entries(data.files||{}).map(([path,rule])=>`${labels[rule.mode]||'文件'}：${text(path)}`)
      ]);
    } else if(event.type==='requirements_resolved') {
      append(event,'已整理本次复核涉及的要求',[[...new Set((data.active||[]).map(item=>text(item.quote).trim()).filter(Boolean))].join('；'),
        data.superseded?.length?'已区分被后续要求替代的旧要求；未变更的要求继续保留。':'按当前要求继续核对。'].filter(Boolean));
    } else if(event.type==='skill_management') {
      append(event,({activate:'个人技能已启用',rollback:'个人技能已回滚',deactivate:'个人技能已停用'})[data.action]||'个人技能配置已更新',[text(data.name),'仅影响本账号的后续任务；已运行任务的技能快照保持不变。'].filter(Boolean));
    } else if(event.type==='mcp_management') {
      append(event,'个人工具选择已更新',['仅影响本账号后续任务，不改变服务连接、审批权限或当前任务配置。']);
    } else if(event.type==='mcp_schema_drift') {
      append(event,'工具服务结构发生变化',['当前任务未自动采用变化后的工具结构；需要核对服务版本后继续。']);
    } else if(event.type==='execution_incomplete') {
      append(event,'继续完成尚未生成的交付文件',[(data.missing||[]).map(text).join('、'),
        '沿用已有资料和工作结果继续执行，暂不进行内容复核。']);
    } else if(event.type==='delegate_summary_required') {
      append(event,'汇总专项查询结果',['本次专项查询达到调用边界，汇总已取得的证据和未解决事项后继续后续工作。']);
    } else if(event.type==='plan_required') {
      append(event,'先完善工作计划',['本次操作尚未执行；先记录工作步骤，再继续处理当前任务。']);
    } else if(event.type==='repeated_read_limit') {
      append(event,'收束重复查询',['相同查询已多次返回；汇总已取得的证据，继续后续工作，并明确尚未解决的问题。']);
    } else if(event.type==='review_deferred') {
      if(data.reason==='content_defects_found') {
        append(event,'先修正已发现的内容问题',['已保留内容复核发现；先修正具体缺陷，修改后再进行数值核对，当前尚不能交付。']);
      } else {
        append(event,'内容复核暂缓',['交付文件或基本检查尚未通过，先修正这些问题，避免重复调用内容复核。']);
      }
    } else if(event.type==='review_result') {
      const review=(data.findings||[]).find(item=>item.check==='rubric');
      const details=[];
      if(review) {
        if(String(review.feedback||'').startsWith('reviewer error:')) {
          let diagnosis;
          try { diagnosis=JSON.parse(review.evidence||'{}'); } catch {}
          details.push(diagnosis?.category && diagnosis?.message && diagnosis?.action
            ? `${text(diagnosis.message)} ${text(diagnosis.action)}`
            : '内容复核未返回有效结果，当前无法确认交付完成；现有文件和任务状态已保留。');
        } else {
          try {
            const result=JSON.parse(review.evidence||review.feedback||'{}');
            const findings=Array.isArray(result.findings)?result.findings:[];
            const prioritized=[...findings.filter(item=>!item.passed),...findings.filter(item=>item.passed)];
            for(const item of prioritized.slice(0,12)) {
              const raw=text(item.check), file=raw.match(/[^:\s]+\.(?:md|txt|json|csv|tsv|html|pdf|docx|xlsx)\b/i);
              const label=file ? `文件核对：${file[0]}` : /[\u4e00-\u9fff]/.test(raw) ? raw.replace(/^\d+:/,'') : `核对项 ${details.length+1}`;
              const evidence=text(item.feedback||item.evidence).replace(/artifact_content\.?/g,'交付文件内容').replace(/input_content\.?/g,'来源资料内容');
              details.push(`${label}：${item.passed?'通过':'未通过'}${evidence?'；'+evidence:''}`);
            }
          } catch { details.push('复核反馈暂时无法展示；当前不能据此确认内容通过。'); }
        }
      }
      const unavailable=String(review?.feedback||'').startsWith('reviewer error:');
      append(event,`${review?'内容复核':'交付复核'}：${unavailable?'未完成':data.passed?'通过':'未通过'}`,details);
    } else if(event.type==='consistency_review_start') {
      append(event,'核对内容一致性',[text(data.detail)]);
    } else if(event.type==='check_result') {
      if(String(data.check||'').startsWith('constraint:')) {
        const details=[];
        try {
          const evidence=JSON.parse(data.evidence||'{}');
          if(evidence.target!==undefined) details.push(`实际值：${text(evidence.target)}${text(evidence.unit||'')}`);
          if(evidence.references?.length) details.push(`比较依据：${evidence.references.map(v=>text(v)).join('，')}${text(evidence.unit||'')}`);
        } catch { /* Only present structured check details. */ }
        if(!data.passed && data.feedback)details.push(text(data.feedback));
        append(event,`${text(String(data.check).slice('constraint:'.length))}：${data.passed?'通过':'未通过'}`,details);
        continue;
      }
      const preserved=/^保持文件不变：(.+)$/.exec(data.check||'');
      if(preserved) {
        append(event,`${text(preserved[1])} · 保持不变：${data.passed?'通过':'未通过'}`,
          [data.passed?'旧文件与保留时的内容一致。':'旧文件与保留时的内容不同，需要确认修改。']);
        continue;
      }
      const parts=String(data.check || data.name || '').split(':');
      const path=parts.slice(2).join(':');
      const details=[];
      if(parts[0]==='table' && parts[1]==='structure' && !data.passed) details.push('交付表格的列数、列名或数据格式不一致，需要修正后重新核对。');
      if(parts[0]==='table' && parts[1]==='arithmetic') {
        try {
          const evidence=JSON.parse(data.evidence||'{}');
          const groups=Array.isArray(evidence.sheets)?evidence.sheets:[evidence];
          details.push(`已核算 ${groups.reduce((sum,group)=>sum+(Number(group.checked_rows)||0),0)} 行明细。`);
          const errors=groups.flatMap(group=>(group.errors||[]).map(row=>({...row,sheet:group.sheet})));
          for(const row of errors.slice(0,8)) {
            if(row.sheet) details.push(`工作表：${text(row.sheet)}`);
            if(['category_subtotal','grand_total'].includes(row.kind)) {
              const label=text(row.label)||(row.kind==='grand_total'?'合计':'类别小计');
              details.push(row.expected ? `第 ${row.row} 行：${label}应为 ${text(row.expected)}，表中为 ${text(row.actual)}。` : `第 ${row.row} 行：${label}金额不明确，需要填写可计算的数字。`);
            } else details.push(row.expected ? `第 ${row.row} 行：数量 ${row.quantity} × 单价 ${row.unit_price} 应为 ${row.expected}，表中小计为 ${row.subtotal}。` : `第 ${row.row} 行：数量或计价单位尚不明确。`);
          }
        } catch { details.push('金额计算结果暂时无法展示。'); }
      }
      if(parts[0]==='table' && parts[1]==='source_units') {
        try {
          for(const gap of JSON.parse(data.evidence||'[]').slice(0,20)) details.push(`第 ${Number(gap.artifact_line)} 行：${text(gap.item)}缺少单位，来源资料为“${text(gap.expected_unit)}”。`);
        } catch { details.push('来源中已知的计量单位在交付明细中缺失。'); }
      }
      if(parts[0]==='numeric') {
        try {
          const evidence=JSON.parse(data.evidence||'{}');
          if(evidence.purpose) details.push(text(evidence.purpose));
          const values=result=>(result?.rows||[]).slice(0,8).map(row=>Object.values(row).map(value=>text(String(value))).join(' / ')).join('；');
          if(evidence.source) details.push('原始资料核算结果：'+values(evidence.source));
          if(evidence.artifact) details.push('交付表格对应结果：'+values(evidence.artifact));
        } catch { /* Never expose raw SQL or model fields in the user interface. */ }
        if(!data.passed) details.push(parts[1]==='coverage' ? '尚未取得有效的原始资料与交付表格数值对账证据，不能确认正确。' : '数值核算或对账未通过，请根据原始资料复查计算口径和交付内容。');
      }
      append(event,`${parts[0]==='document'?'文档内容加载':parts[0]==='table'?(parts[1]==='arithmetic'?'数量与金额核对':parts[1]==='source_units'?'来源单位核对':'表格结构核对'):parts[0]==='numeric'?'数值核对':parts[1]==='exists'?'文件存在检查':'复核'}${path ? ` ${text(path)}` : '交付结果'}：${data.passed ? '通过' : '未通过'}`,details);
    } else if(event.type==='phase' && phases[data.phase]) {
      if(['succeeded','failed','failed_acceptance'].includes(data.phase)) {
        for(const entry of calls.values()) if(entry.outcome_status==='running') {
          entry.title=entry.title.replace(/ · 进行中$/,' · 结果未确认');
          entry.outcome_status='uncertain';entry.outcome='没有收到执行结果，不能确认完成。';
        }
      }
      append(event,phases[data.phase]);
    } else if(event.type==='tool_denied') {
      append(event,'操作未获授权',[action(data.tool)||'请求的操作','该操作不在本轮允许范围，未执行。']);
    } else if(event.type==='tool_circuit_open') {
      append(event,'暂停重复尝试',[action(data.tool)||'请求的操作','相同操作已连续失败，停止重复调用，需要调整方法。']);
    } else if(event.type==='tool_replayed') {
      append(event,'沿用已确认的操作结果',[action(data.tool)||'请求的操作','已存在完成记录，本次恢复没有重复执行该操作。']);
    } else if(['done','answer_completed'].includes(event.type) && data.reason==='approval_rejected') {
      append(event,'已拒绝，本轮不再执行');
    } else if(event.type==='cancel_requested') {
      append(event,'用户要求停止后续工作',['等待已开始的操作结束并保留实际记录。']);
    } else if(['done','answer_completed'].includes(event.type) && data.status==='cancelled') {
      for(const entry of calls.values()) if(entry.outcome_status==='running') {
        entry.title=entry.operation+' · 已停止';
        entry.finished_at=event.time||'';
        entry.outcome_status='cancelled';
        entry.outcome='已停止，未继续此步骤。';
      }
      append(event,'已停止任务',['不再执行后续步骤；已经发生的操作未自动撤销，本轮未作为验收交付。']);
    }
  }
  return entries;
}
