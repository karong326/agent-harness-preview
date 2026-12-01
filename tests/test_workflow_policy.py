from agent_harness.tasks.workflow_policy import stagnant_requests, request_fingerprint, valid_plan


def history(arguments, results):
    rows=[]
    for index,(args,result) in enumerate(zip(arguments,results)):
        rows += [{'type':'tool_start','data':{'agent':'coordinator','tool':'read_text','call_id':str(index),'args':args}},
                 {'type':'tool_end','data':{'agent':'coordinator','tool':'read_text','call_id':str(index),'result':{'content':result}}}]
    return rows


def test_distinct_reads_and_changed_evidence_do_not_trigger_stagnation():
    assert not stagnant_requests(history([{'path':str(i)} for i in range(10)],['same']*10))
    assert not stagnant_requests(history([{'path':'a'}]*10,[str(i) for i in range(10)]))


def test_same_request_and_result_is_bounded_using_persisted_events():
    rows=history([{'path':'a'}]*8,['same']*8)
    blocked=stagnant_requests(rows)
    assert request_fingerprint('read_text',{'path':'a'}) in blocked
    assert request_fingerprint('read_text',{'path':'b'}) not in blocked

def test_reporting_and_replanning_do_not_reset_unchanged_evidence_limit():
    rows=[]
    for index in range(8):
        rows+=history([{'path':'a'}],['same'])
        rows.append({'type':'tool_end','data':{'agent':'coordinator','tool':'write_todos','mutating':True}})
        rows.append({'type':'tool_end','data':{'agent':'coordinator','tool':'publish_work','mutating':True}})
    assert request_fingerprint('read_text',{'path':'a'}) in stagnant_requests(rows)

def test_real_workspace_change_still_allows_a_fresh_read():
    rows=history([{'path':'a'}]*8,['same']*8)
    rows.append({'type':'tool_end','data':{'agent':'coordinator','tool':'write_document','mutating':True,'failed':False}})
    assert not stagnant_requests(rows)


def mutation(path,agent='coordinator',tool='write_document'):
    return [{'type':'tool_start','data':{'agent':agent,'tool':tool,'call_id':'write','args':{'path':path}}},
            {'type':'tool_end','data':{'agent':agent,'tool':tool,'call_id':'write','mutating':True,'failed':False}}]


def test_output_write_does_not_reset_unchanged_source_read_limit():
    rows=history([{'path':'source.txt'}]*2,['unchanged']*2)+mutation('output.docx')
    assert request_fingerprint('read_text',{'path':'source.txt'}) in stagnant_requests(rows,file_threshold=2)


def test_local_edit_invalidates_only_the_edited_file_reads():
    rows=history([{'path':'a.md'}]*2,['same']*2)+history([{'path':'b.md'}]*2,['same']*2)
    blocked=stagnant_requests(rows+mutation('a.md',tool='replace_text'),file_threshold=2)
    assert request_fingerprint('read_text',{'path':'a.md'}) not in blocked
    assert request_fingerprint('read_text',{'path':'b.md'}) in blocked


def test_modified_target_and_unknown_side_effects_allow_fresh_evidence():
    rows=history([{'path':'source.txt'}]*2,['unchanged']*2)
    assert not stagnant_requests(rows+mutation('source.txt'),file_threshold=2)
    assert not stagnant_requests(rows+mutation('source.txt',agent='helper'),file_threshold=2)
    assert not stagnant_requests(rows+mutation('ignored',tool='run_command'),file_threshold=2)
    assert request_fingerprint('read_text',{'path':'source.txt'}) in stagnant_requests(rows+mutation('output.docx',agent='helper'),file_threshold=2)


def test_workspace_root_alias_is_invalidated_after_same_file_write():
    rows=history([{'file_path':'/source.txt'}]*2,['same']*2)
    for item in rows:item['data']['tool']='read_file'
    assert not stagnant_requests(rows+mutation('source.txt',agent='helper',tool='write_text'),file_threshold=2)


def test_only_current_nonempty_plan_is_valid_and_final_inspection_remains_possible():
    assert not valid_plan({'data':{'todos':[]}})
    assert not valid_plan({'data':{'todos':[{'content':'','status':'in_progress'}]}})
    finished={'id':2,'data':{'todos':[{'content':'Inspect files','status':'completed'}]}}
    assert valid_plan(finished)
    assert not valid_plan(finished,execution_id=3)
    assert valid_plan({'data':{'todos':[{'content':'Inspect actual files','status':'in_progress'}]}})



def test_transport_call_ids_do_not_make_identical_read_evidence_look_changed():
    rows=history([{'file_path':'quote.txt'}]*3,['same']*3)
    for index,event in enumerate(rows):
        event['data']['tool']='read_file'
        if event['type']=='tool_end':
            event['data']['result']={'type':'tool','name':'read_file','tool_call_id':'random-'+str(index),
                'id':'message-'+str(index),'content':[{'type':'text','id':'block-'+str(index),'text':'same quote'}],
                'status':'success','artifact':None}
    assert request_fingerprint('read_file',{'file_path':'quote.txt'}) in stagnant_requests(rows,threshold=3)


def test_file_read_limit_does_not_apply_to_distinct_ranges_or_changed_business_ids():
    rows=history([{'file_path':'quote.txt'}]*2,['same']*2)
    for event in rows:event['data']['tool']='read_file'
    assert stagnant_requests(rows,file_threshold=2)
    distinct=history([{'file_path':'quote.txt','offset':i} for i in range(3)],['same']*3)
    for event in distinct:event['data']['tool']='read_file'
    assert not stagnant_requests(distinct,file_threshold=2)
    changed=history([{'path':'a'}]*3,[{'id':i,'amount':10} for i in range(3)])
    assert not stagnant_requests(changed,threshold=2)
