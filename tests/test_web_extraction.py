from agent_harness.research.extraction import extract_main_content


def test_public_article_extraction_retains_facts_without_navigation_noise():
    content='本周安排社区步行活动，上午九点集合，路线以公园步道为主。'*15
    html='<html><head><title>活动通知</title></head><body><nav>充值 登录 购物车</nav><article><h1>活动通知</h1><p>'+content+'</p></article></body></html>'
    record=extract_main_content(html,{'status':'ok','page_kind':'page','text':'old navigation','url':'https://example.com/news'})
    assert '上午九点' in record['text'] and '购物车' not in record['text']
    assert record['extraction']=='trafilatura'


def test_search_and_failed_sources_are_never_rewritten_into_article_evidence():
    source={'status':'blocked','text':'验证码','url':'https://example.com'}
    assert extract_main_content('<article>fake</article>',source)==source
    search={'status':'ok','page_kind':'search','text':'search result'}
    assert extract_main_content('<article>fake</article>',search)==search
