from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
import gzip
from html.parser import HTMLParser
from io import BytesIO
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from urllib.request import HTTPRedirectHandler, Request, build_opener
import xml.etree.ElementTree as ET

from .core import WorkflowError, digest, save_json
from .sources import DeepSeek


class Article(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = []
        self.text = []
        self.date = None
        self.modified_date = None
        self.blocked = 0
        self.in_title = False
        self.jsonld = False
        self.schema = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('script', 'style', 'nav', 'header', 'footer', 'noscript'):
            self.blocked += 1
        if tag == 'script' and attrs.get('type') == 'application/ld+json':
            self.jsonld = True
        if tag == 'title':
            self.in_title = True
        if tag == 'meta':
            name = (attrs.get('property') or attrs.get('name') or '').lower()
            if name in ('article:published_time', 'datepublished', 'publishdate', 'pubdate', 'dc.date.issued'):
                self.date = attrs.get('content') or self.date
            if name in ('article:modified_time', 'datemodified', 'last-modified'):
                self.modified_date = attrs.get('content') or self.modified_date
        if tag in ('p', 'li', 'h1', 'h2', 'h3', 'br') and not self.blocked:
            self.text.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'nav', 'header', 'footer', 'noscript'):
            self.blocked = max(0, self.blocked - 1)
        if tag == 'script':
            self.jsonld = False
        if tag == 'title':
            self.in_title = False

    def handle_data(self, data):
        if self.jsonld:
            self.schema.append(data)
        elif not self.blocked:
            if self.in_title:
                self.title.append(data)
            else:
                self.text.append(data)

    def published(self):
        return self.date or self.schema_date('datePublished')

    def modified(self):
        return self.modified_date or self.schema_date('dateModified')

    def schema_date(self, field):
        for raw in self.schema:
            try:
                value = json.loads(raw)
            except json.JSONDecodeError:
                continue
            pending = [value]
            while pending:
                node = pending.pop()
                if isinstance(node, list):
                    pending.extend(node)
                elif isinstance(node, dict):
                    if node.get(field):
                        return node[field]
                    pending.extend(v for v in node.values() if isinstance(v, (dict, list)))
        return None


def source_url(value, domains):
    try:
        p = urlparse(value)
        port = p.port
    except ValueError:
        return None
    if p.scheme != 'https' or p.username or p.password or port not in (None, 443):
        return None
    host = (p.hostname or '').lower()
    if not any(host == d or host == 'www.' + d for d in domains):
        return None
    query = [(k, v) for k, v in parse_qsl(p.query) if not k.startswith('utm_') and k not in ('ref', 'source')]
    return urlunparse(('https', p.netloc.lower(), p.path or '/', '', urlencode(query), ''))


class SourceRedirect(HTTPRedirectHandler):
    def __init__(self, domains):
        self.domains = domains

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not source_url(newurl, self.domains):
            raise WorkflowError('信源跳转到未配置的站点，已跳过')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, domains):
    url = source_url(url, domains)
    if not url:
        raise WorkflowError('不是已配置的 HTTPS 新闻信源')
    opener = build_opener(SourceRedirect(domains))
    with opener.open(Request(url, headers={'User-Agent': 'ai-daily-video/0.1', 'Accept': 'text/html,application/rss+xml,application/atom+xml,application/xml'}), timeout=25) as response:
        content = response.read(2_000_001)
        if response.headers.get('Content-Encoding', '').lower() == 'gzip':
            with gzip.GzipFile(fileobj=BytesIO(content)) as compressed:
                content = compressed.read(2_000_001)
        if len(content) > 2_000_000:
            raise WorkflowError('信源正文超过2MB，已跳过')
        return content.decode('utf-8', errors='replace')


def publication_time(value, tz):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
        except (ValueError, TypeError):
            return None
    # Date-only announcements have day precision, recorded as such in candidates.
    return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)


def feed_items(text, domains):
    root = ET.fromstring(text)
    items = []
    for item in root.iter():
        if item.tag.rsplit('}', 1)[-1] not in ('item', 'entry'):
            continue
        values = {}
        for child in item:
            key = child.tag.rsplit('}', 1)[-1]
            if key == 'link':
                if child.attrib.get('rel', 'alternate') == 'alternate':
                    values['url'] = child.attrib.get('href') or child.text or ''
            elif key in ('pubDate', 'published'):
                values['published'] = child.text
            elif key in ('title', 'description', 'summary', 'content', 'encoded'):
                values[key] = ''.join(child.itertext())
        url = source_url(values.get('url', ''), domains)
        if url and values.get('published'):
            items.append({'url': url, 'title': values.get('title', ''), 'published': values['published'], 'feed_text': values.get('encoded') or values.get('content') or values.get('description') or values.get('summary') or ''})
    return items


def collect(config, store, run, directory):
    cutoff = datetime.fromisoformat(run['cutoff'])
    earliest = cutoff - timedelta(hours=config['news_fallback_hours'])
    domains = config['source_domains']
    discovered = {}
    diagnostics = []

    def read_feed(url):
        try:
            return feed_items(fetch(url, domains), domains), None
        except (HTTPError, URLError, TimeoutError, WorkflowError, ET.ParseError) as exc:
            return [], {'url': url, 'error': type(exc).__name__}

    with ThreadPoolExecutor(max_workers=6) as pool:
        for items, error in pool.map(read_feed, config['feeds']):
            if error:
                diagnostics.append(error)
            for item in items:
                published = publication_time(item['published'], cutoff.tzinfo)
                if published and earliest <= published <= cutoff:
                    discovered[item['url']] = item
    ds = DeepSeek(config, directory)
    groups = [
        'site:openai.com OR site:anthropic.com OR site:claude.com AI model product announcement',
        'site:blog.google OR site:deepmind.google OR site:research.google AI Gemini update',
        'site:qwen.ai OR site:deepseek.com OR site:minimax.io OR site:minimaxi.com 人工智能 模型 发布',
        'site:microsoft.com OR site:microsoft.ai OR site:blogs.nvidia.com AI research release',
        'site:mistral.ai OR site:ai.meta.com OR site:huggingface.co/blog AI model release',
        'site:z.ai OR site:stepfun.com OR site:bfl.ai OR site:cognition.ai AI 产品 发布 更新',
    ]
    for i, group in enumerate(groups):
        results = ds.search(f'{group} after:{earliest.date()} before:{(cutoff + timedelta(days=1)).date()}', f'search-news-{i}.json')
        for item in results:
            url = source_url(item.get('url', ''), domains)
            if url:
                discovered.setdefault(url, {'url': url, 'title': item.get('title', '')})
    recent = store.recent(cutoff, config['exclude_days'])
    save_json(directory / 'recent-events.json', store.recent_events(cutoff, config['exclude_days']))

    def read_article(item):
        try:
            parser = Article()
            parser.feed(fetch(item['url'], domains))
            date_value = parser.published() or item.get('published')
            published = publication_time(date_value, cutoff.tzinfo)
            if not published or not earliest <= published <= cutoff:
                return None, {'url': item['url'], 'error': 'missing_or_outside_publication_window'}
            modified = publication_time(parser.modified(), cutoff.tzinfo)
            observed = datetime.now(cutoff.tzinfo)
            if cutoff.date() < observed.date() and modified and modified > cutoff:
                return None, {'url': item['url'], 'error': 'article_modified_after_historical_cutoff'}
            text = re.sub(r'[ \t]+', ' ', ''.join(parser.text)).strip()
            if len(text) < 160 and item.get('feed_text'):
                fallback = Article()
                fallback.feed(item['feed_text'])
                text = ''.join(fallback.text).strip()
            if len(text) < 160:
                return None, {'url': item['url'], 'error': 'insufficient_source_text'}
            url = item['url']
            return {'id': digest(url)[:16], 'title': ''.join(parser.title).strip() or item['title'], 'url': url, 'source': urlparse(url).hostname.removeprefix('www.'), 'published_at': published.isoformat(), 'date_precision': 'day' if re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(date_value)) else 'time', 'observed_at': observed.isoformat(), 'within_24h': published >= cutoff - timedelta(hours=config['news_window_hours']), 'text': text[:18000]}, None
        except (HTTPError, URLError, TimeoutError, WorkflowError) as exc:
            return None, {'url': item['url'], 'error': type(exc).__name__}

    candidates = []
    items = [item for url, item in discovered.items() if url.lower() not in recent][:45]
    with ThreadPoolExecutor(max_workers=6) as pool:
        for value, error in pool.map(read_article, items):
            if value:
                candidates.append(value)
            elif error:
                diagnostics.append(error)
    save_json(directory / 'source-diagnostics.json', diagnostics)
    save_json(directory / 'candidates-partial.json', candidates)
    if len(candidates) < 3:
        raise WorkflowError('近72小时可核实且未介绍的AI新闻不足3条，停止制作；请检查source-diagnostics.json', 'no_candidates')
    return sorted(candidates, key=lambda x: (x['within_24h'], x['published_at']), reverse=True)[:25]
