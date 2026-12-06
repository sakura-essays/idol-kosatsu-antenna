"""Discover eligible-looking, signed publisher links for editorial review."""
import datetime as dt
import html
import re
import unicodedata
import urllib.error
import urllib.robotparser
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

from feed import UA, canonical, date, fetch, read, write


def key(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', value).casefold())


NEWS = re.compile(r'リリース決定|発売決定|出演決定|公開決定|配信決定|開催決定|チケット|プレスリリース|ランキング')


def candidates(xml, source, terms, *, checked_at):
    """Only allow configured bylines, editorial paths/genres and catalogue terms."""
    feed_host = urlsplit(source['feed']).hostname
    authors = {key(value): value for value in source['authors']}
    for item in ET.fromstring(xml).iter():
        if item.tag.rsplit('}', 1)[-1] != 'item':
            continue
        fields = {}
        for element in item:
            fields.setdefault(element.tag.rsplit('}', 1)[-1], []).append((element.text or '').strip())
        def value(*names):
            return next((fields[name][0] for name in names if fields.get(name)), '')
        byline = authors.get(key(value('creator', 'author')))
        if not byline:
            continue
        link = value('link')
        target = urlsplit(link)
        if (target.scheme != 'https' or target.hostname != feed_host
                or not target.path.startswith(tuple(source['paths']))):
            continue
        tags = fields.get('category', []) + fields.get('subject', [])
        if not set(tags).intersection(source['genres']):
            continue
        title = html.unescape(value('title'))
        for genre in source['genres']:
            title = title.removesuffix(' - ' + genre).strip()
        if not title or NEWS.search(title) or not any(term in key(' '.join([title, *tags])) for term in terms):
            continue
        published_at = date(value('pubDate', 'published', 'date'))
        if published_at:
            yield {
                'url': canonical(link), 'title': title, 'byline': byline, 'published_at': published_at,
                'publisher': source['publisher'], 'discovered_at': checked_at,
            }


def collect_publisher_candidates(root, approved=()):
    config = read(root / 'config/publisher_feeds.json', {})
    if not config.get('feeds'):
        return
    state_file = root / 'state/publisher-candidates.json'
    state = read(state_file, {})
    now = dt.datetime.now(dt.timezone.utc)
    if state.get('checked_at', '') > (now - dt.timedelta(hours=7)).isoformat():
        return
    approved = set(approved)
    cutoff = (now - dt.timedelta(days=45)).isoformat()
    queue = {row['url']: row for row in state.get('candidates', [])
             if row['url'] not in approved and row['discovered_at'] >= cutoff}
    terms = set(map(key, config['terms'])) - {''}
    stamp = now.isoformat()
    feeds = []
    for source in config['feeds']:
        url = source['feed']
        endpoint = urlsplit(url)
        try:
            robots = urllib.robotparser.RobotFileParser()
            try:
                data, _ = fetch(endpoint.scheme + '://' + endpoint.netloc + '/robots.txt')
                robots.parse(data.decode('utf-8', 'replace').splitlines())
            except urllib.error.HTTPError as error:
                if error.code != 404:
                    raise
                robots.parse([])
            if not robots.can_fetch(UA, url):
                raise ValueError('robots.txt disallows feed')
            data, _ = fetch(url)
            for row in candidates(data, source, terms, checked_at=stamp):
                if row['url'] not in approved:
                    queue[row['url']] = row
            feeds.append({'publisher': source['publisher'], 'status': 'ok'})
        except (OSError, ValueError, ET.ParseError) as error:
            feeds.append({'publisher': source['publisher'], 'status': 'error', 'error': str(error)[:180]})
    ordered = sorted(queue.values(), key=lambda row: (row['published_at'], row['url']), reverse=True)
    write(state_file, {'checked_at': stamp, 'feeds': feeds, 'candidates': ordered[:250]})
