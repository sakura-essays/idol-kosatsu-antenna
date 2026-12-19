"""Discover and review publicly accessible historical article metadata in resumable batches."""
import argparse
import collections
import concurrent.futures
import datetime as dt
import gzip
import json
import re
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from xml.etree import ElementTree

from archive_records import batch_paths, batch_rows
from article_page import Page
from autonomous import sources_for
from autopublication import Classifier, current, timestamp
from catalog import norm, owned, valid_date
from discover import excluded_source, profile_key
from feed import ROOT, canonical, date, read, write
from network import Deferred, PublicNetwork, RobotsDenied
from publication import taxonomy_hash
from people import load_people

NAMED = ('lively_fennel526', 'siragen', 'sonkami', 'malymo_rinne', 'sakura_hinata46')
STATUS = {'published', 'excluded', 'hold', 'unavailable'}
STRONG = re.compile(r'考察|批評|分析|検証|比較|解釈|再評価|定点観測|売上推移|数字で|データから|チャート|論$|の構造|の変遷|の歴史|を読む|を解く|を読み解|を考える|を考えた|論じ|なぜ|どう変わ|という問い|という矛盾|どんな人[？?]?[―ー─]|その原点|が示唆|フォーメーション評|の市場的|の実態|世界観の共有|を振り返|を聴き比べ|選抜予想|セットリスト考察|セトリ考察')
ARGUMENT = re.compile(r'理由|背景|一方|一方で|他方|そのため|という点|に対して|の違い|という意味|ということは|変化|効果|なぜ|根拠|例えば|たとえば|だからこそ|のではないか|と考えられ|役割|特徴|比べ|対照|象徴|演出|カメラ|振り付け|歌い方|構成|表現')
UNRELATED = re.compile(r'【(?:映画|アニメ|小説)[^】]{0,55}(?:考察|感想|レビュー)】|^(?:今日の食事|家計簿|競馬予想|株式投資|アニメレビュー)')
LOW = re.compile(r'チケット譲|譲渡先|トレード希望|配信のお知らせ|出演のお知らせ|予約受付|^速報[！!：:]|^購入品紹介|^当落結果|^生写真開封|^セトリ$')
SUBJECT = re.compile(r'アイドル|ハロプロ|ジャニーズ|坂道|K[- ]?POP|メンバー|推しメン|センター|卒業公演|選抜', re.I)
TOPICS = {
    'member': r'メンバー|センター|人物|選抜|推しメン',
    'music': r'楽曲|歌詞|MV|ミュージックビデオ|シングル|アルバム|新曲',
    'live': r'ライブ|コンサート|公演|セトリ|セットリスト|ツアー',
    'history': r'卒業|歴史|変遷|改名|結成|解散',
    'performance': r'パフォーマンス|歌唱|ダンス|口パク|生歌|歌声|振り付け|振付',
    'media': r'番組|テレビ|ラジオ|雑誌|演技|ドラマ|映画',
    'fandom': r'ファン|ヲタク|オタク|推し活|チェキ|ミーグリ',
    'industry': r'運営|事務所|選抜|売上|売り上げ|オーディション|チャート|業界',
    'creators': r'プロデューサー|秋元康|つんく|振付師|作曲',
}
NOTE_MAGAZINE = re.compile(r'/m/m[a-zA-Z0-9]+(?:/archive(?:/\d{4}-\d{2})?|/hashtag/[^/]+)?/?$')
ARCHIVE_PATH = re.compile(r'/archive(?:/\d{4}(?:/\d{1,2})?|/category/[^/]+)?/?$|/entrylist(?:-\d+)?\.html$|/page-\d+\.html$')
FC2_LIST = re.compile(r'/blog-date-\d{6,8}(?:-\d+)?\.html$')
COCOLOG_LIST = re.compile(r'/(?:\d{4}/\d{2}|cat\d+|akb48)/index\.html$')
COCOLOG_ARTICLE = re.compile(r'/\d{4}/\d{2}/(?!index\.html$)[^/]+\.html$')
ARTICLE_PATH = re.compile(r'/entry/|/entry-\d+\.html$|/blog-entry-\d+\.html$|/n/n[a-zA-Z0-9]+$')


def usable(url, source):
    path = urlsplit(url).path
    return owned(url, source) and bool(
        ARTICLE_PATH.search(path) or (source['platform'] == 'ココログ' and COCOLOG_ARTICLE.search(path))
    )


def next_fragments(data):
    decoder = json.JSONDecoder()
    page = data.decode('utf-8', errors='replace')
    for mark in re.finditer(r'self\.__next_f\.push\(', page):
        try:
            fields, _ = decoder.raw_decode(page, mark.end())
        except ValueError:
            continue
        if isinstance(fields, list) and len(fields) == 2 and isinstance(fields[1], str):
            yield fields[1]


def note_list(data, source):
    decoder = json.JSONDecoder()
    found = {}
    sizes = []
    more = []
    for fragment in next_fragments(data):
        for mark in re.finditer(r'"(?:urlname|urlName)":"([^"]+)"[^{}]{0,450}"noteCount":(\d+)', fragment):
            if mark[1].casefold() == urlsplit(source['url']).path.strip('/').casefold():
                sizes.append(int(mark[2]))
        more.extend(m[1] for m in re.finditer(r'"pageInfo":\{"__typename":"PageInfo","hasNextPage":(true|false)', fragment))
        for mark in re.finditer(r'\{"__typename":"NoteListItem"', fragment):
            try:
                card, _ = decoder.raw_decode(fragment, mark.start())
                info = card.get('common') or {}
                url = canonical((info.get('link') or {})['absoluteUrl'])
                fields = card.get('openContents') or {}
                title = fields['title']
                if not usable(url, source) or not title or title.startswith('$'):
                    continue
            except (AttributeError, KeyError, ValueError, TypeError):
                continue
            found[url] = {
                'url': url, 'title': title, 'published_at': date(info.get('publishedAt')),
                'description': next((fields[k][:1000] for k in ('description','excerpt','lead')
                                     if isinstance(fields.get(k), str)), ''),
            }
    if not sizes and not found:
        raise ValueError('public note listing unavailable')
    return list(found.values()), max(sizes, default=None), bool(more and 'true' not in more and found)


def listing(source, url, network):
    data, _ = network.get(url)
    if source['platform'] == 'note':
        home = re.escape(source['url'].rstrip('/'))
        html = data.decode('utf-8', errors='replace')
        candidates = dict.fromkeys(re.findall(r'href="(' + home + r'/m/[^"?#]+)"', html))
        links = [target for target in candidates if target != url and NOTE_MAGAZINE.search(urlsplit(target).path)]
        try:
            items, total, ended = note_list(data, source)
        except ValueError:
            if not links:
                raise
            items, total, ended = [], None, False
        return items, links if not ended or '/m/' in urlsplit(url).path else [], total, ended
    if urlsplit(url).path.endswith('.xml'):
        if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
            raise ValueError('DTD/entities not allowed')
        try:
            xml = ElementTree.fromstring(data)
        except ElementTree.ParseError as exc:
            raise ValueError('public sitemap unavailable') from exc
        items, links = [], []
        for elem in xml.iter():
            if elem.tag.rsplit('}', 1)[-1] != 'loc' or not elem.text:
                continue
            target = canonical(elem.text)
            if usable(target, source):
                items.append({'url': target})
            elif owned(target, source) and urlsplit(target).path.endswith('.xml'):
                links.append(target)
        if not items and not links:
            raise ValueError('public sitemap yielded no owned links')
        return items, links, None, not links
    page = Page(url, data)
    items, links = {}, []
    for href, _ in page.links:
        try:
            target = canonical(href)
        except ValueError:
            continue
        if usable(target, source):
            items[target] = {'url': target}
        elif owned(target, source) and target != url:
            path = urlsplit(target).path
            if (ARCHIVE_PATH.search(path) or
                    (source['platform'] == 'FC2ブログ' and FC2_LIST.search(path)) or
                    (source['platform'] == 'ココログ' and COCOLOG_LIST.search(path))):
                links.append(target)
    if not items:
        raise ValueError('public blog listing yielded no article links')
    if url == initial_listing(source) and not links:
        links.append(source['url'].rstrip('/') + '/sitemap.xml')
    return list(items.values()), list(dict.fromkeys(links)), None, not links


def initial_listing(source):
    home = source['url'].rstrip('/')
    if source['platform'] == 'note':
        return home
    if source['platform'] == 'ameba':
        return home + '/entrylist.html'
    if 'hatena' in source['platform'] or source['platform'] == 'はてなブログ':
        return home + '/archive'
    return home


def themes(title):
    return [key for key, pattern in TOPICS.items() if re.search(pattern, title, re.I)]


def verify_page(row, source, classifier, network):
    raw, _ = network.get(row['url'])
    page = Page(row['url'], raw, exclude_quotations=True)
    body, published, tags = page.article()
    url = page.metadata.get('canonical') or page.metadata.get('og:url')
    if not url or canonical(url) != row['url'] or not body or not valid_date(published):
        return 'unavailable', '記事の公開URL・元の公開日・公開本文を確認できない', {}
    metadata = [x for record in page.structured if isinstance(record, dict)
                for x in (record, *record.get('@graph', [])) if isinstance(x, dict)]
    title = next((x['headline'] for x in metadata if isinstance(x.get('headline'), str)), None)
    title = title or page.metadata.get('og:title') or row.get('title')
    if title and source.get('blog_name'):
        for separator in (' - ', ': '):
            suffix = separator + source['blog_name']
            if title.endswith(suffix):
                title = title.removesuffix(suffix)
                break
    if not title or not isinstance(title, str):
        return 'unavailable', '元記事の見出しを確認できない', {}
    # Hatena appends the blog title to og:title when JSON-LD has no headline.
    if source['platform'] != 'note' and row.get('title') and title.startswith(row['title'] + ' - '):
        title = row['title']
    evidence = classifier.assess(title, body, tags, (), origin='page', truncated=not page.available)
    if (UNRELATED.search(title) and not evidence['classification']['person_ids']
            and not classifier.subjects(title) and not SUBJECT.search(title)):
        return 'excluded', '見出しで主題を別の作品・分野と明示', {}
    if evidence['result'] == 'excluded' or LOW.search(title):
        return 'excluded', evidence['reason'] if evidence['result'] == 'excluded' else '告知・譲渡等', {}
    arguments = set(ARGUMENT.findall(body[:45000]))
    scope = bool(evidence['classification']['group_ids'] or SUBJECT.search(title) or row.get('sister_groups'))
    if evidence['result'] == 'published' and (
            evidence['reason'] == 'original_person_commentary'
            or (STRONG.search(title) and (scope or len(arguments) >= 2))
            or (len(body) >= 280 and len(arguments) >= 3)
            or (len(body) >= 140 and len(arguments) >= 2 and scope)):
        return 'published', '原文の公開本文と元の公開日で批評・分析の文脈を確認', {
            'title': title, 'published_at': published, 'classification': evidence['classification'],
            'body_hash': evidence['body_hash'],
        }
    return 'hold', '利用できる公開本文から独自の考察を確定できない', {}


def family(source, classifier):
    groups = source.get('groups') or []
    counts = collections.Counter(classifier.groups.get(g, '') for g in groups)
    return (counts.most_common(1)[0][0] if counts else '') or source.get('discovery_family') or 'unassigned'


def load_inputs(root, sister):
    sources = sources_for(root)
    records = {canonical(row['url']): row for row in read(root / 'state/articles.json', [])}
    tax = read(root / 'config/taxonomy.json', {})
    moderation = read(root / 'config/moderation.json', {})
    stopped = {s['id'] for s in sources if not s.get('enabled') or excluded_source(s, moderation)}
    sources = {s['id']: s for s in sources if s['id'] not in stopped}
    protected = {canonical(url) for url in moderation.get('blocked_urls', [])}
    protected.update(canonical(url) for url in moderation.get('articles', {}))
    sibling = {}
    if sister:
        refs = read(sister / 'state/articles.json', [])
        sibling_blocks = read(sister / 'config/overrides.json', {})
        bad = {canonical(u) for key in ('blocked_urls', 'excluded_urls') for u in sibling_blocks.get(key, [])}
        bad.update(canonical(u) for u, decision in sibling_blocks.get('articles', {}).items()
                   if decision.get('status') in ('excluded', 'hold', 'pending'))
        mapped = {profile_key(s['url']): s for s in sources.values()}
        author_map = {s['id']: mapped.get(profile_key(s['url'])) for s in read(sister / 'config/sources.json', [])
                      if s.get('enabled') and s['id'] not in sibling_blocks.get('blocked_authors', [])}
        for row in refs:
            destination = author_map.get(row['author_id'])
            url = canonical(row['url'])
            if destination and url not in bad and owned(url, destination):
                sibling[url] = {**row, 'author_id': destination['id']}
    return sources, records, tax, protected, sibling


def report_orders(sources, records, sibling, scans, classifier):
    target = collections.Counter(a['author_id'] for a in records.values() if a['status'] == 'published')
    internal = collections.Counter(a['author_id'] for a in records.values() if a['status'] in ('archive', 'published'))
    reference = collections.Counter(a['author_id'] for a in sibling.values() if a['status'] == 'published')
    totals = collections.Counter(a['author_id'] for a in records.values())
    families = collections.defaultdict(list)
    for source in sources.values():
        ident = source['id']
        provisional = max(internal[ident], reference[ident])
        n = scans.get(ident, {}).get('public_count') or 0
        score = (
            NAMED.index(ident) if ident in NAMED else len(NAMED),
            not (provisional >= 100 or n >= 100),
            not (provisional >= 50 or n >= 50),
            -(max(provisional, n // 3) - target[ident]),
            -totals[ident],
            ident,
        )
        families[family(source, classifier)].append((score, ident))
    ordered = {}
    for key, rows in families.items():
        ordered[key] = [ident for _, ident in sorted(rows)]
    return list(dict.fromkeys([
        *(i for i in NAMED if i in sources),
        *(rows[index] for index in range(max(map(len, ordered.values()), default=0))
          for _, rows in sorted(ordered.items()) if index < len(rows)),
    ]))


def candidate_rows(sources, records, sibling, scans, checked, protected, classifier, now):
    found = {}
    by_author = collections.defaultdict(list)
    cutoff = now - dt.timedelta(days=3)
    for url, row in sibling.items():
        status = row['status']
        if status in {'published', 'unresolved'}:
            found[url] = {**row, 'sister_status': status, 'sister_groups': row.get('groups', []), 'channel': 'sister'}
    for url, row in records.items():
        if row['status'] in ('archive', 'pending'):
            found[url] = {**found.get(url, {}), **row, 'channel': found.get(url, {}).get('channel', 'catalog')}
    for id, scan in scans.items():
        for row in scan.get('articles', {}).values():
            url = row['url']
            found[url] = {'channel': 'listing', **row, 'author_id': id, **found.get(url, {})}
    for url, row in found.items():
        ident = row['author_id']
        stage = checked.get(url, {}).get('result')
        boundary = timestamp(row.get('published_at'))
        if (ident not in sources or url in protected or stage in STATUS
                or records.get(url, {}).get('status') in ('published', 'excluded')
                or boundary and boundary >= cutoff):
            continue
        title = row.get('title', '')
        if row.get('status') == 'pending' and row['channel'] == 'catalog' and not STRONG.search(title):
            continue
        if row['channel'] == 'sister' and row.get('sister_status') == 'unresolved' and not STRONG.search(title):
            continue
        source = sources[ident]
        group = family(source, classifier)
        by_author[(group, ident)].append((not bool(STRONG.search(title)), not bool(row.get('sister_groups')),
                                         not bool(title), url, row))
    ordered = []
    for key, rows in by_author.items():
        rows.sort(key=lambda row: row[:4])
        ordered.append((key, rows))
    return ordered


def classification_from_reference(row, classifier):
    titles = ' '.join([row['title'], *row.get('sister_groups', [])])
    groups = classifier.subjects(titles)
    # Explicit names from the sister index also cover short group names.
    groups.update(group for label in row.get('sister_groups', []) for group in classifier.subjects(label + ' メンバー'))
    result = classifier.assess(row['title'], '', (), (), origin='page', person_groups=groups)['classification']
    result['member_ids'] = list(dict.fromkeys([
        *result['member_ids'], *(m['id'] for m in classifier.members
                                 if m['name'] in row.get('members', []) and groups.intersection(m['group_ids']))
    ]))
    result['song_ids'] = list(dict.fromkeys([
        *result['song_ids'], *(s['id'] for s in classifier.songs
                               if s['name'] in row.get('songs', []) and s['group_id'] in groups)
    ]))
    return result


def reuse_evidence(row, classifier, fingerprint):
    title = row.get('title', '')
    if (not STRONG.search(title) or LOW.search(title) or not valid_date(row.get('published_at'))
            or (UNRELATED.search(title) and not classifier.subjects(title) and not SUBJECT.search(title))):
        return None
    page = current(row, 'page_evidence', fingerprint)
    rss = current(row, 'auto_evidence', fingerprint)
    evidence = page or rss
    if evidence and evidence['result'] == 'published' and evidence['reason'] == 'original_idol_commentary' and (
            page or (rss['body_length'] >= 350 and not rss['truncated'])):
        return '既存カタログの本文判定と分析・批評を示す見出しを照合', evidence['classification']
    reference = row.get('sister_status') == 'published' and row.get('sister_groups')
    if reference and row.get('decision_code') not in ('author_context', 'creator') and not (
            evidence and evidence['result'] == 'excluded'):
        classification = classification_from_reference(row, classifier)
        if classification['group_ids']:
            return '姉妹サイトの公開記事記録と分析・批評を示す見出しを照合', classification
    return None


def review(row, source, classifier, network, fingerprint, now):
    stored = reuse_evidence(row, classifier, fingerprint)
    info = {}
    if stored:
        reason, classification = stored
        result = 'published'
        info = {'title': row['title'], 'published_at': row['published_at'], 'classification': classification}
    else:
        try:
            result, reason, info = verify_page(row, source, classifier, network)
        except Deferred:
            return None
        except RobotsDenied:
            result, reason = 'unavailable', 'robots.txtによる取得対象外'
        except HTTPError as error:
            result, reason = ('excluded', '公開終了 HTTP ' + str(error.code)) if error.code in (404, 410) else (
                'unavailable', 'HTTP ' + str(error.code))
        except (OSError, ValueError) as error:
            result, reason = 'unavailable', str(error)[:120]
    if result == 'published' and timestamp(info['published_at']) >= now - dt.timedelta(days=3):
        return None
    if result == 'published':
        info['classification'] = {**info['classification'], 'topic_ids': themes(info['title'])}
    return {'result': result, 'reason': reason, 'author_id': source['id'],
            'url': row['url'], 'channel': row['channel'], 'checked_at': now.isoformat(), **info}


def scan_listing(source, previous, network, levels, now):
    queue = list(previous.get('next', [initial_listing(source)]))
    visited = set(previous.get('visited', []))
    articles = dict(previous.get('articles', {}))
    public_count = previous.get('public_count')
    ended = previous.get('ended', False)
    errors = dict(previous.get('errors', {}))
    failed = []
    error = None
    for _ in range(levels):
        if not queue:
            break
        url = queue[0]
        try:
            rows, more, count, ended = listing(source, url, network)
        except Deferred:
            break
        except (ValueError, OSError) as exc:
            error = f'HTTP {exc.code}' if isinstance(exc, HTTPError) else str(exc)[:140]
            errors[url] = error
            if isinstance(exc, HTTPError) and exc.code in (429, 503):
                break
            if isinstance(exc, RobotsDenied) or (isinstance(exc, HTTPError) and exc.code in (404, 410)):
                visited.add(queue.pop(0))
            else:
                failed.append(queue.pop(0))
            continue
        errors.pop(url, None)
        queue.pop(0)
        visited.add(url)
        queue.extend(u for u in more if u not in visited and u not in queue)
        public_count = count if count is not None else public_count
        for row in rows:
            articles[row['url']] = row
    if not visited and not error:
        return None
    queue.extend(url for url in failed if url not in queue)
    return {'checked_at': now.isoformat(), 'public_count': public_count, 'visited': sorted(visited),
            'articles': articles, 'next': queue, 'ended': ended and not queue and not errors,
            'error': error, 'errors': errors}


def read_progress(path):
    if path.suffix == '.gz' and path.exists():
        with gzip.open(path, 'rt', encoding='utf-8') as stream:
            return json.load(stream)
    return read(path, {})


def write_progress(path, survey):
    if path.suffix != '.gz':
        write(path, survey)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    payload = json.dumps(survey, ensure_ascii=False, separators=(',', ':')).encode()
    temporary.write_bytes(gzip.compress(payload, mtime=0))
    temporary.replace(path)


def export_batch(path, checked, records, protected):
    # Published URLs and all previously exported decisions remain untouched.
    if path.exists():
        raise FileExistsError(f'Archive batch already exists: {path}')
    archived = {canonical(row['url']) for batch in batch_paths(path.parent) for row in batch_rows(batch)}
    titles = {(row['author_id'], norm(row['title'])) for row in records.values() if row['status'] == 'published'}
    body_hashes = {(row['author_id'], ev['body_hash']) for row in records.values() if row['status'] == 'published'
                   for ev in (row.get('page_evidence', {}),) if ev.get('body_hash') and not ev.get('truncated')}
    articles = []
    for url, row in sorted(checked.items()):
        old = records.get(url, {})
        if (row['result'] != 'published' or url in archived or url in protected
                or old.get('status') in ('published', 'excluded')):
            continue
        if old.get('title') is not None and old['title'] != row['title']:
            continue
        title_key = row['author_id'], norm(row['title'])
        body_key = row['author_id'], row.get('body_hash')
        if title_key in titles or body_key in body_hashes:
            continue
        titles.add(title_key)
        if body_key[1]:
            body_hashes.add(body_key)
        articles.append({
            'url': url, 'title': row['title'], 'author_id': row['author_id'],
            'published_at': row['published_at'],
            'verified_at': dt.datetime.fromisoformat(row['checked_at']).astimezone(
                dt.timezone(dt.timedelta(hours=9))).date().isoformat(),
            'verification': row['reason'], 'verification_url': url, 'classification': row['classification'],
        })
    write_progress(path, articles)
    print(f'Wrote {len(articles)} articles to {path}', flush=True)


def run(args):
    now = dt.datetime.now(dt.timezone.utc)
    sources, records, taxonomy, protected, sibling = load_inputs(ROOT, args.sister)
    classifier = Classifier(taxonomy, load_people(ROOT, taxonomy))
    fingerprint = taxonomy_hash(taxonomy)
    survey = read_progress(args.progress)
    scans = survey.setdefault('listings', {})
    checked = survey.setdefault('articles', {})
    if args.seeds:
        by_profile = {profile_key(s['url']): s for s in sources.values()}
        for url in read(args.seeds, []):
            url = canonical(url)
            parts = urlsplit(url)
            if parts.hostname == 'note.com':
                home = parts._replace(path='/' + parts.path.split('/')[1], query='', fragment='').geturl()
                candidate = by_profile.get(profile_key(home))
            else:
                candidate = next((s for s in sources.values() if usable(url, s)), None)
            if candidate and usable(url, candidate):
                survey.setdefault('seeds', {}).setdefault(candidate['id'], {})[url] = {'url': url, 'channel': 'search'}
    network = PublicNetwork(seconds=args.seconds, interval=0.9)
    order = report_orders(sources, records, sibling, scans, classifier)
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        order = [s for s in order if not args.author or s in args.author]
        if args.scan:
            jobs = [s for s in order if not scans.get(s, {}).get('ended') and (
                not scans.get(s) or scans[s].get('next') or args.rescan)]
            jobs = jobs[:args.scan]
            futures = {pool.submit(scan_listing, sources[s], scans.get(s, {}) if not args.rescan else {
                **scans.get(s, {}), 'next': list(dict.fromkeys([initial_listing(sources[s]), *scans.get(s, {}).get('next', [])]))
            }, network, args.pages, now): s for s in jobs}
            for i, future in enumerate(concurrent.futures.as_completed(futures), 1):
                source = futures[future]
                if result := future.result():
                    scans[source] = result
                if i % 10 == 0:
                    write_progress(args.progress, survey)
        write_progress(args.progress, survey)
        if args.review:
            network.end = time.monotonic() + args.seconds
            candidate_scans = {**scans}
            for ident, rows in survey.get('seeds', {}).items():
                listing = scans.get(ident, {})
                candidate_scans[ident] = {**listing, 'articles': {**rows, **listing.get('articles', {})}}
            buckets = candidate_rows(sources, records, sibling, candidate_scans, checked, protected, classifier, now)
            ranks = {ident: idx for idx, ident in enumerate(order)}
            buckets = [entry for entry in buckets if entry[0][1] in ranks]
            buckets.sort(key=lambda x: ranks[x[0][1]])
            reuse, online = [], []
            for index in range(max((len(v) for _, v in buckets), default=0)):
                for _, rows in buckets:
                    if index < len(rows):
                        row = rows[index][-1]
                        destination = reuse if reuse_evidence(row, classifier, fingerprint) else online
                        destination.append(row)
            jobs = reuse + online[:args.review]
            print(f'{len(reuse)} reused decisions and {min(len(online), args.review)} page candidates; {len(online)} pages in queue', flush=True)
            for i, result in enumerate(pool.map(
                    lambda row: review(row, sources[row['author_id']], classifier, network, fingerprint, now),
                    jobs), 1):
                if result:
                    checked[result['url']] = result
                if i % 50 == 0:
                    write_progress(args.progress, survey)
    write_progress(args.progress, survey)
    if args.export:
        export_batch(args.export, checked, records, protected)
    print(len(scans), 'listings;', collections.Counter(r['result'] for r in checked.values()), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sister', type=Path, help='read-only checkout of the Sakamichi archive')
    parser.add_argument('--progress', type=Path, required=True)
    parser.add_argument('--export', type=Path, help='write reviewed decisions as a new config/archive batch')
    parser.add_argument('--seeds', type=Path, help='JSON array of public article URLs obtained from search or links')
    parser.add_argument('--author', action='append', help='limit this batch to a registered author ID, repeatable')
    parser.add_argument('--rescan', action='store_true', help='refresh the public listing start URL and follow newly exposed links')
    parser.add_argument('--scan', type=int, default=0, help='number of authors to investigate in this execution')
    parser.add_argument('--pages', type=int, default=2, help='listing pages per author in this execution')
    parser.add_argument('--review', type=int, default=0, help='number of original pages to review in this execution')
    parser.add_argument('--seconds', type=int, default=180, help='time budget per stage')
    run(parser.parse_args())
