from datetime import datetime,timedelta
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from ai_daily.core import Store,WorkflowError,save_json
from ai_daily.editorial import add_opening,post_metadata,validate_selection,validate_script,verify,select
from ai_daily.news import Article,collect,feed_items,fetch,publication_time,source_url,SourceRedirect
from ai_daily.publish import publish
from ai_daily.sources import DeepSeek


class NewsTests(unittest.TestCase):
    def test_compressed_official_feed_is_decoded_before_xml_parsing(self):
        xml='<rss><channel><item><title>AI update</title><link>https://deepmind.google/blog/update</link><pubDate>Thu, 03 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>'
        response=MagicMock()
        response.__enter__.return_value=response
        response.headers={'Content-Encoding':'gzip'}
        response.read.return_value=gzip.compress(xml.encode())
        with patch('ai_daily.news.build_opener') as opener:
            opener.return_value.open.return_value=response
            text=fetch('https://deepmind.google/blog/rss.xml',['deepmind.google'])
        self.assertEqual(text,xml)
        self.assertEqual(len(feed_items(text,['deepmind.google'])),1)

    def test_compressed_article_cannot_exceed_the_decompressed_size_limit(self):
        response=MagicMock()
        response.__enter__.return_value=response
        response.headers={'Content-Encoding':'gzip'}
        response.read.return_value=gzip.compress(b'x'*2_000_001)
        with patch('ai_daily.news.build_opener') as opener:
            opener.return_value.open.return_value=response
            with self.assertRaisesRegex(WorkflowError,'2MB'):
                fetch('https://deepmind.google/blog/rss.xml',['deepmind.google'])

    def test_source_urls_block_lookalikes_credentials_and_private_redirects(self):
        domains=['openai.com']
        self.assertEqual(source_url('https://openai.com/news/item?utm_source=x#top',domains),'https://openai.com/news/item')
        for url in ('https://openai.com.evil.test/news','http://openai.com/news','https://openai.com@evil.test/x','https://127.0.0.1/x','https://openai.com:invalid/x'):
            self.assertIsNone(source_url(url,domains))
        with self.assertRaises(WorkflowError):
            SourceRedirect(domains).redirect_request(None,None,302,'',{},'http://127.0.0.1/secret')

    def test_article_uses_publication_date_instead_of_modified_date(self):
        parser=Article()
        parser.feed('<title>Model announcement</title><script type="application/ld+json">{"@graph":[{"datePublished":"2026-12-03T10:00:00Z","dateModified":"2026-12-04T10:00:00Z"}]}</script><nav>menu</nav><p>New model announced.</p>')
        self.assertEqual(parser.published(),'2026-12-03T10:00:00Z')
        self.assertEqual(parser.modified(),'2026-12-04T10:00:00Z')
        self.assertIn('New model announced.',''.join(parser.text))
        self.assertNotIn('menu',''.join(parser.text))
        self.assertNotIn('dateModified',''.join(parser.text))

    def test_rss_and_atom_require_original_published_date(self):
        rss='<rss><channel><item><title>AI</title><link>https://openai.com/news/a</link><pubDate>Thu, 03 Dec 2026 10:00:00 GMT</pubDate><description>Original text</description></item></channel></rss>'
        atom='<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>AI</title><link href="https://openai.com/news/b"/><published>2026-12-03T10:00:00Z</published><updated>2026-12-04T10:00:00Z</updated></entry><entry><link href="https://openai.com/news/old"/><updated>2026-12-04T10:00:00Z</updated></entry></feed>'
        self.assertEqual(len(feed_items(rss,['openai.com'])),1)
        items=feed_items(atom,['openai.com'])
        self.assertEqual(len(items),1)
        self.assertEqual(items[0]['published'],'2026-12-03T10:00:00Z')
        self.assertEqual(publication_time(items[0]['published'],ZoneInfo('Asia/Shanghai')).hour,18)

    def test_backfill_excludes_later_publications_and_later_article_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);(root/'data').mkdir();(root/'runs').mkdir();store=Store(root)
            cutoff=datetime(2026,12,3,23,59,59,tzinfo=ZoneInfo('Asia/Shanghai'))
            run=store.create('2026-12-03',cutoff)
            config={'source_domains':['openai.com'],'feeds':[],'news_fallback_hours':72,'news_window_hours':24,'exclude_days':7}
            urls=[f'https://openai.com/news/{i}' for i in range(5)]
            def article(url, domains):
                index=urls.index(url)
                published='2026-12-04T00:01:00+08:00' if index==3 else '2026-12-03T14:00:00+08:00'
                modified='2026-12-04T01:00:00+08:00' if index==4 else published
                return f'<title>AI announcement</title><script type="application/ld+json">{{"datePublished":"{published}","dateModified":"{modified}"}}</script><p>{"Source evidence. "*25}</p>'
            with patch('ai_daily.news.DeepSeek') as model, patch('ai_daily.news.fetch',side_effect=article):
                model.return_value.search.return_value=[{'url':url,'title':'AI news'} for url in urls]
                result=collect(config,store,run,store.directory(run['id']))
            self.assertEqual({s['url'] for s in result},set(urls[:3]))
            self.assertTrue(all(datetime.fromisoformat(s['observed_at'])>cutoff for s in result))

    def test_selection_rejects_duplicate_events_and_invented_sources(self):
        stories=[{'id':str(i),'headline':'发布消息','event_key':f'event-{i}','category':'模型发布','status':'公开预览','summary':'具体变化','facts':['事实一','事实二','事实三'],'why_it_matters':'实际影响'} for i in range(3)]
        candidates={str(i):{} for i in range(3)}
        validate_selection({'stories':stories},candidates,5)
        with self.assertRaises(ValueError):validate_selection({'stories':[{**stories[0],'id':'invented'},*stories[1:]]},candidates,5)
        with self.assertRaises(ValueError):validate_selection({'stories':[stories[0],{**stories[1],'event_key':'event-0'},stories[2]]},candidates,5)

    def test_metadata_preserves_sources_and_greeting_without_duplication(self):
        config={'channel':'AI 日报','opening_line':'大家好，我是陪你一起看ai世界的绊象。'}
        story={'headline':'官方模型更新','source':'openai.com','published_at':'2026-12-03T10:00:00+08:00','url':'https://openai.com/news/a'}
        value={'title':'AI 日报：模型更新','description':'本期新闻。','sections':[{'story':None,'sentences':['先看重点。']}]}
        result=post_metadata(config,add_opening(config,value),[story],'2026-12-04')
        self.assertEqual(result['title'],'模型更新【AI 日报 2026-12-04】')
        self.assertIn('https://openai.com/news/a',result['description'])
        self.assertIn('发布 2026-12-03',result['description'])
        self.assertEqual(result,post_metadata(config,add_opening(config,result),[story],'2026-12-04'))

    def test_content_first_title_normalizes_old_titles_and_preserves_the_date_suffix(self):
        config={'channel':'AI 日报'}
        old={'title':'2026-12-03｜AI 日报：实时翻译大提速！','description':'内容'}
        result=post_metadata(config,old,[],'2026-12-07')
        self.assertEqual(result['title'],'实时翻译大提速！【AI 日报 2026-12-07】')
        self.assertEqual(result,post_metadata(config,result,[],'2026-12-07'))
        long=post_metadata(config,{'title':'标题'*80,'description':'内容'},[],'2026-12-07')
        self.assertEqual(len(long['title']),80)
        self.assertTrue(long['title'].endswith('【AI 日报 2026-12-07】'))

    def test_featured_ledger_tracks_urls_and_event_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'data').mkdir();store=Store(root)
            cutoff=datetime(2026,12,4,20,tzinfo=ZoneInfo('Asia/Shanghai'))
            run=store.create('2026-12-04',cutoff)
            store.mark_featured(run['id'],[{'url':'https://openai.com/news/a','event_key':'openai-product-change'}])
            self.assertIn('https://openai.com/news/a',store.recent(cutoff,7))
            self.assertIn('openai-product-change',store.recent_events(cutoff,7))

    def test_fact_repair_preserves_sources_and_requires_a_second_check(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            stories=[{'id':str(i),'event_key':f'event-{i}','headline':'官方消息','category':'模型发布','status':'已发布','summary':'事实','facts':['一','二','三'],'why_it_matters':'影响','url':f'https://openai.com/news/{i}','source':'openai.com','published_at':'2026-12-04T10:00:00+08:00','within_24h':True,'text':'原文中的真实证据'} for i in range(3)]
            section={'story':None,'heading':'标题','points':[],'sentences':['一条事实。']}
            value={'title':'标题【AI 日报 2026-12-04】','description':'新闻','sections':[section,*[{**section,'story':str(i)} for i in range(3)],section]}
            correction={'stories':[{**s,'url':'https://attacker.test/fake'} for s in stories],'script':value}
            with patch('ai_daily.editorial.DeepSeek') as model:
                model.return_value.generate.side_effect=[{'ok':False,'issues':['范围错误']},correction,{'ok':True,'issues':[]}]
                result=verify({'tags':[],'channel':'AI 日报','opening_line':'大家好。'},root,stories,value,'2026-12-04')
            self.assertTrue(result['corrected'])
            self.assertEqual(result['script']['title'],'标题【AI 日报 2026-12-04】')
            self.assertEqual(result['stories'][0]['url'],'https://openai.com/news/0')
            self.assertEqual(model.return_value.generate.call_count,3)
            with patch('ai_daily.editorial.DeepSeek') as model:
                model.return_value.generate.side_effect=[{'ok':False,'issues':['范围错误']},correction,{'ok':False,'issues':['仍然错误']},correction,{'ok':False,'issues':['再次修正仍错误']}]
                with self.assertRaises(WorkflowError) as caught:verify({'tags':[],'channel':'AI 日报','opening_line':'大家好。'},root,stories,value,'2026-12-04')
                self.assertEqual(caught.exception.state,'needs_editorial_review')

    def test_fact_checks_enable_reasoning_without_changing_default_generation(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict('os.environ', {'DEEPSEEK_API_KEY':'fixture-key'}):
            client = DeepSeek({'deepseek_url':'https://api.deepseek.com','deepseek_model':'deepseek-flash'},Path(temp))
            response = {'choices':[{'message':{'content':'{"ok":true,"issues":[]}'}}]}
            with patch('ai_daily.sources.request_json',return_value=response) as request:
                client.generate('audit','核对事实',lambda v:None,thinking=True)
                self.assertEqual(request.call_args.args[1]['thinking']['type'],'enabled')
                client.generate('draft','写稿',lambda v:None)
                self.assertEqual(request.call_args.args[1]['thinking']['type'],'disabled')

    def test_fictional_sample_can_never_be_uploaded(self):
        with patch('ai_daily.publish.sync_playwright') as browser:
            with self.assertRaisesRegex(WorkflowError,'虚构新闻'):publish({},None,'sample-2026-12-04-v1',Path('/tmp'))
            browser.assert_not_called()
