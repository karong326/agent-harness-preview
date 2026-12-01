"""从已经获取的HTML提取公开文章正文，不发起额外网络请求。"""
def extract_main_content(html,record):
    if record.get('status')!='ok' or record.get('page_kind')=='search' or len(html)>3_000_000:
        return record
    from trafilatura import extract
    content=extract(html,include_tables=True,include_links=True,include_comments=False)
    if not content or len(content.strip())<100:return record
    return {**record,'text':content[:40000],'extraction':'trafilatura','text_truncated':len(content)>40000,
            'reading_limits':record.get('reading_limits','')+' 正文经过抽取；未读到的图片、附件及动态内容不能视作已核实。'}
