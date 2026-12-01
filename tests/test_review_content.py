import json
from agent_harness.validation.content import review_document_text


def test_native_cells_are_rectangular_and_preserve_blank_zero_and_formula():
    loaded={'parser':'xlsx','text':json.dumps({'sheets':[{'name':'预算','cells':[
        {'address':'A1','value':'打印'},{'address':'C1','value':0},
        {'address':'A2','formula':'=C1','cached_value':None,'number_format':'0.00'}]}],
        'warning':'公式未重新计算'})}
    result=review_document_text(loaded)
    assert '行1：["打印",null,0]' in result
    assert '"cached_value":null' in result and '"formula":"=C1"' in result
    assert '公式未重新计算' in result and 'address' not in result
