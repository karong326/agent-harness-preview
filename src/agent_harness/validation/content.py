'紧凑呈现原生表格证据，保留空白单元格和公式限制。'
import json
from openpyxl.utils.cell import coordinate_to_tuple


def review_document_text(loaded):
    if loaded.get('parser')!='xlsx':return loaded['text']
    data=json.loads(loaded['text']);parts=['表格中的 null 表示空白未填写，与数字0不同；不是缺列。']
    for sheet in data['sheets']:
        cells={coordinate_to_tuple(item['address']):item for item in sheet['cells']}
        rows=max((row for row,column in cells),default=0)
        columns=max((column for row,column in cells),default=0)
        if rows*columns>200000:raise ValueError('表格超过内容复核加载上限')
        parts.append('工作表：'+sheet['name'])
        for row in range(1,rows+1):
            values=[]
            for column in range(1,columns+1):
                item=cells.get((row,column),{})
                if 'formula' in item:
                    value={key:item[key] for key in ('formula','cached_value','number_format') if key in item}
                else:
                    value=item.get('value')
                    if item.get('number_format') not in {None,'General'}:
                        value={'value':value,'number_format':item['number_format']}
                values.append(value)
            parts.append(f'行{row}：'+json.dumps(values,ensure_ascii=False,separators=(',',':')))
    if data.get('warning'):parts.append(data['warning'])
    return '\n'.join(parts)
