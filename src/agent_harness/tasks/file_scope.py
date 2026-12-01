"""解析明确的文件指代；无法确定时不把词语相似当作授权结论。"""
import re
import unicodedata
from pathlib import PurePosixPath


def quote_file_targets(quote,paths):
    """返回明确指向的已有文件集合；None表示没有足够信息限定。"""
    paths=list(paths)
    text=unicodedata.normalize('NFKC',quote).casefold()
    if re.match(r'^(?:依据|参考|对照|根据|基于|使用)',text):
        edit=re.search(r'更新|修改|调整|补充|\bedit\b|\bupdate\b',text)
        if not edit:return None
        text=text[edit.end():]  # 依据文件是数据来源，不是待编辑对象。
    hits=[(m.start(),m.end(),p) for p in paths for alias in {p.casefold(),PurePosixPath(p).name.casefold()}
          for m in re.finditer(re.escape(alias),text)]
    named={p for start,end,p in hits if not any(a<=start and end<=b and b-a>end-start for a,b,_ in hits)}
    # “费用表里把…”，“在活动安排文档中修改…”有明确容器对象。
    match=re.match(r'^(?:(?:请|帮我|麻烦|先|再|仅|只|把|将|在|更新|修改|调整)\s*)*'
        r'([^。！？；，,\n]{2,40}?)(?:文件|文档|工作簿|表格|表)?(?:里|中|内)(?:面)?',text)
    if not match:return named or None
    noun=re.sub(r'(?:文件|文档|工作簿|表格|表)$','',match[1]).strip()
    if len(noun)<2:return named or None
    clean=lambda s:''.join(c for c in unicodedata.normalize('NFKC',s).casefold() if c.isalnum())
    wanted=clean(noun)
    matched={p for p in paths if wanted in clean(PurePosixPath(p).stem) or PurePosixPath(p).name.casefold()==noun}
    if matched and named and not matched.issubset(named):return None
    return matched or named or None
