"""Public archive routes shared by the registered-writer backfill."""
import gzip
import io
import re
from urllib.parse import parse_qs, unquote, urljoin, urlsplit
from xml.etree import ElementTree

from archive_backfill import NOTE_MAGAZINE, note_list, usable
from article_page import Page
from catalog import owned
from feed import canonical

MAP = re.compile(r'/(?:[^/]*sitemap[^/]*\.xml(?:\.gz)?|sitemaps?/[^/]+\.xml(?:\.gz)?)$', re.I)
NOTE_INDEX = 'https://note.com/sitemaps/production/note.com/sitemap.xml.gz'
NOTE_MAP = re.compile(r'https://note\.com/sitemaps/production/note\.com/notes\d*\.xml\.gz$')
LIST = re.compile(
    r'/(?:archive(?:/(?:category/[^/]+|\d{4}(?:/\d{1,2}){0,2}))?|archives/(?:\d{4}-\d{1,2}|cat_\d+)\.html'
    r'|category/[^/]+|author/[^/]+|page/\d+|articles|entrylist(?:-\d+)?\.html'
    r'|page-\d+\.html|blog-date-\d{4,8}(?:-\d+)?\.html|\d{4}/\d{1,2}/?(?:index\.html)?)/*$', re.I)
DYNAMIC = re.compile(r'/(?:archives/\d+\.html|\d{4}/\d{1,2}/[^/]+(?:/[^/]+)?|'
                     r'blog/[^/]+|posts/[^/]+|(?:articles|article)/(?:-/)?[^/]+'
                     r'|(?:column|journal|news|story|review)/[^/]+(?:/[^/]+)?)/*$', re.I)
HATENA = re.compile(r'hatena|hateblo', re.I)
MARKET = re.compile(r'商業|専門|研究|editorial', re.I)


def medium(source):
    host = urlsplit(source['url']).hostname or ''
    label = source['platform'].casefold() + ' ' + host
    for name, pattern in (
        ('note', r'\bnote\b'), ('hatena', HATENA.pattern), ('ameba', r'ameb[al]'),
        ('fc2', 'fc2'), ('livedoor', r'livedoor|\.blog\.jp'),
        ('blogger', r'blogger|blogspot'), ('wordpress', 'wordpress'),
        ('publisher', MARKET.pattern),
    ):
        if re.search(pattern, label):
            return name
    return 'website'


def publisher_source(source):
    return bool(source.get('publisher_hosts') or MARKET.search(source['platform']))


def source_label(value):
    return re.sub(r'\s+', '', unquote(value)).casefold()


def seeds(source):
    home = source['url'].rstrip('/')
    kind = medium(source)
    if source.get('archive_urls'):
        return list(source['archive_urls'])
    if kind == 'note':
        return [home + '/all']
    if kind == 'hatena':
        return [home + '/sitemap.xml', home + '/archive']
    if kind == 'ameba':
        return [home + '/entrylist.html', home]
    if publisher_source(source) and not urlsplit(home).path:
        return [home]
    paths = ['sitemap.xml', 'wp-sitemap.xml'] if kind == 'wordpress' else ['sitemap.xml']
    return [home, *(home + '/' + path for path in paths)]


def within_site(url, source):
    target, home = urlsplit(url), urlsplit(source['url'])
    return (target.scheme == 'https' and target.hostname == home.hostname
            and target.port in (None, 443))


def article_link(url, source):
    if not within_site(url, source):
        return False
    parts = urlsplit(url)
    if MAP.search(parts.path) or LIST.search(parts.path):
        return False
    if usable(url, source):
        return True
    if publisher_source(source):
        same_origin = {**source, 'url': 'https://' + parts.netloc}
        return owned(url, same_origin) and bool(DYNAMIC.search(parts.path) or
                                                re.search(r'/post-\d+\.html$', parts.path))
    # Independent sites can advertise CMS-specific URLs in their archive.
    if not owned(url, source):
        return False
    if DYNAMIC.search(parts.path) or parse_qs(parts.query).get('p', [''])[0].isdigit():
        return True
    kind = medium(source)
    if kind in {'wordpress', 'website'} and parts.path.rstrip('/') != urlsplit(source['url']).path.rstrip('/'):
        return bool(re.search(r'/[^/]+\.(?:html?|aspx)$', parts.path) or
                    (kind == 'wordpress' and re.fullmatch(r'/[^/.]+/?', parts.path)
                     and parts.path.strip('/') not in {'about', 'contact', 'privacy', 'terms', 'profile', 'search', 'feed'}))
    return False


class ListingPage(Page):
    def __init__(self, url, data):
        self.next_links = []
        self.link_titles = {}
        self.anchor = None
        super().__init__(url, data)

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        values = dict(attrs)
        if tag == 'a' and values.get('href'):
            self.anchor = (urljoin(self.url, values['href']), [])
        if tag in ('a', 'link') and values.get('href'):
            rel = (values.get('rel') or '').lower().split()
            marker = ' '.join((values.get('id') or '', values.get('class') or ''))
            if 'next' in rel or re.search(r'pager-next|blog-pager-older-link|next-page|pagination-next', marker):
                self.next_links.append(urljoin(self.url, values['href']))

    def handle_data(self, data):
        super().handle_data(data)
        if self.anchor:
            self.anchor[1].append(data)

    def handle_endtag(self, tag):
        if tag == 'a' and self.anchor:
            href, parts = self.anchor
            title = ' '.join(''.join(parts).split())[:300]
            if title and title not in {'過去記事','続きを読む','記事','こちら','詳細','Read more'} and len(title) > len(self.link_titles.get(href, '')):
                self.link_titles[href] = title
            self.anchor = None
        super().handle_endtag(tag)


def sitemap(data):
    if data.startswith(b'\x1f\x8b'):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            data = stream.read(16_000_001)
    if len(data) > 16_000_000 or re.search(rb'<!\s*(?:DOCTYPE|ENTITY)|\x00', data, re.I):
        raise ValueError('invalid or oversized sitemap')
    try:
        xml = ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise ValueError('unrecognized sitemap XML') from exc
    kind = xml.tag.rsplit('}', 1)[-1]
    if kind not in {'urlset', 'sitemapindex'}:
        raise ValueError('unrecognized sitemap type')
    rows = []
    for node in xml:
        children = {child.tag.rsplit('}', 1)[-1]: child.text for child in node}
        if not children.get('loc'):
            continue
        try:
            url = canonical(children['loc'])
        except ValueError:
            continue
        rows.append((url, children.get('lastmod')))
    return kind, rows


def listing(source, url, network):
    data, _ = network.get(url)
    if MAP.search(urlsplit(url).path):
        kind, rows = sitemap(data)
        if kind == 'sitemapindex':
            return [], [u for u, _ in rows if within_site(u, source) and MAP.search(urlsplit(u).path)], False
        return [{'url': u} for u, _ in rows if article_link(u, source)], [], False
    page = ListingPage(url, data)
    bulletin = publisher_source(source)
    links = {}
    for href, _ in page.links:
        try:
            target = canonical(href)
            if within_site(target, source):
                links[target] = page.link_titles.get(href) or links.get(target)
        except ValueError:
            continue
    next_links = []
    for href in page.next_links:
        try:
            target = canonical(href)
            if within_site(target, source) and (not bulletin or
                    urlsplit(target).path.rstrip('/') == urlsplit(url).path.rstrip('/') or
                    urlsplit(target).path.rstrip('/').startswith(urlsplit(url).path.rstrip('/') + '/')):
                next_links.append(target)
        except ValueError:
            continue
    kind = medium(source)
    if kind == 'note':
        columns = [u for u in links if urlsplit(u).path.startswith(urlsplit(source['url']).path.rstrip('/') + '/m/')
                   and NOTE_MAGAZINE.search(urlsplit(u).path) and '/archive' not in urlsplit(u).path]
        try:
            items, total, ended = note_list(data, source)
        except ValueError:
            if not columns:
                raise
            items, total, ended = [], None, False
        return items, list(dict.fromkeys([*next_links, *columns])), not ended
    items = [{'url': u, **({'title': links[u]} if links[u] else {})} for u in links if article_link(u, source)]
    dirs = []
    for target in links:
        parts = urlsplit(target)
        if target == url or target in next_links:
            continue
        if bulletin:
            # Stay on the registered list for magazines and author pages.
            root = urlsplit(source['url']).path.rstrip('/')
            if root and parts.path.rstrip('/') == root and parse_qs(parts.query).keys() & {'page', 'p', 'paged'}:
                dirs.append(target)
        elif (MAP.search(parts.path) or LIST.search(parts.path) or
              (parts.path == urlsplit(url).path and parse_qs(parts.query).keys() &
               {'page', 'paged', 'p', 'updated-max', 'max-results', 'start-index'})):
            dirs.append(target)
    if not (items or dirs or next_links):
        raise ValueError('public listing yielded no recognizable article or archive links')
    return items, list(dict.fromkeys([*next_links, *dirs])), False
