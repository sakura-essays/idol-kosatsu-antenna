"""Static person indexes from published article metadata. Shared by both antennas."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from html import escape as esc
import json
import re
from urllib.parse import quote, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

JST = timezone(timedelta(hours=9))
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*\Z')
AUXILIARY = {'assets', 'groups'}
SITEMAP_NS = 'http://www.sitemaps.org/schemas/sitemap/0.9'
SAKAMICHI = 'https://sakura-essays.github.io/sakurazaka-kosatsu-antenna'
# Detect a named subject or comparison in legacy titles with no usable body evidence.
SUBJECT = re.compile(r'考察|批評|分析|比較|について|なぜ|とは|どんな人|インタビュー|[人物演技表現歌唱ダンス]論|感想|振り返')
IMMEDIATE = re.compile(
    r'(?:さん|氏|ちゃん|くん)?(?:という|について|とは|である|から見る|'
    r'[のはがをにへも]|\b(?:essay|profile)\b|論|インタビュー|評|[『「]|$)')
INCIDENTAL_NAME = re.compile(
    r'(?:さん|氏|ちゃん|くん)?(?:担|推し(?:の|による|が選)|ファン(?:が|の)|風(?:に|の)|'
    r'以外|を除|抜き|不在|ら(?:豪華|が出演|も出演)|(?:も)?出演(?:決定|者一覧))')
NON_EDITORIAL = re.compile(
    r'出演者一覧|キャスト一覧|出演決定|販売開始|放送日程|プロフィールまとめ|同姓同名|別人です|'
    r'ネタバレ[ /／・]*(?:評価|あらすじ)|(?:いじめ|熱愛|不倫|リーク|暴露).{0,18}(?:疑惑|噂|真相|消えない)|'
    r'自己紹介|チケット(?:譲|求|販売)|お知らせ|選手(?:権|の試合)|(?:医師|教授|市長|議員)[・：:]')
FOCUS = {
    '歌唱論': r'歌唱|歌声|生歌|口パク|ボーカル|歌い方',
    'ダンス論': r'ダンス|振付|振り付け|踊り',
    '演技論': r'演技|芝居|俳優[・･•：:]|俳優論|台詞|セリフ|役者',
    'キャリア論': r'キャリア|卒業後|脱退後|退所後|独立後|転身|活動の軌跡',
    'インタビュー・発言考察': r'インタビュー|発言|の言葉',
    '楽曲・MV考察': r'(?<![a-z])mv(?![a-z])|楽曲考察|歌詞考察|ミュージックビデオ',
    '表現論': r'表現|表情|パフォーマンス|まなざし|眼差し|身体表現',
    'グループ活動に関する考察': r'フォーメーション|選抜|センター|グループ活動',
    '人物論': r'人物論|どんな人|という(?:人|ひと)|は何者',
}


def title_subjects(title, terms, normalize):
    """Name proximity, editorial wording and title shape, with list/mention guards."""
    text = normalize(title)
    if NON_EDITORIAL.search(text):
        return set()
    found = set()
    title_is_editorial = bool(SUBJECT.search(text))
    for ident, names in terms.items():
        for name in names:
            key = normalize(name)
            if not key:
                continue
            pattern = re.escape(key)
            if key.isascii():
                pattern = r'(?<![a-z0-9])' + pattern + r'(?![a-z0-9])'
            for occurrence in re.finditer(pattern, text):
                left, right = text[:occurrence.start()], text[occurrence.end():]
                if INCIDENTAL_NAME.match(right):
                    continue
                # A comparison with proper names on either side counts for both people.
                comparison = re.match(r'(?:さん|氏)?(?:と|×|vs[.．]?)', right) or (
                    re.search(r'(?:と|×|vs[.．]?)$', left) and
                    (title_is_editorial or occurrence.end() == len(text)))
                short_heading = not left.strip('【「『[（(:：・#0123456789') and (
                    not right.strip('】」』]）)・。!?！？') or right.startswith(('さん', '氏')))
                anchored = occurrence.start() <= 8 or (left and left[-1] in '】『「・―—：:/／')
                if short_heading or comparison or (
                    IMMEDIATE.match(right) and (anchored or title_is_editorial) and len(text) < 145
                ) or (title_is_editorial and anchored and not re.match(r'[、,]|ら', right)):
                    found.add(ident)
                    break
            if ident in found:
                break
    return found


def topics(title, existing):
    text = title.casefold()
    matches = [label for label, pattern in FOCUS.items() if re.search(pattern, text)]
    # Broad taxonomy is usable as a filter. An exact label requires actual title evidence.
    return list(dict.fromkeys([*matches, *existing]))


def publication_key(url):
    parsed = urlsplit(url)
    if parsed.hostname in {'note.com', 'www.note.com'} and re.fullmatch(
        r'/[A-Za-z0-9_-]+/n/[A-Za-z0-9]+/?', parsed.path
    ):
        return 'https://note.com' + parsed.path.rstrip('/')
    # Use the caller's existing canonical URL for other publishers.
    return urlunsplit((parsed.scheme, parsed.netloc.lower(), parsed.path, parsed.query, ''))


def digest(text):
    return sha256(text.encode('utf-8')).hexdigest()


def date_label(value):
    if not value:
        return ''
    try:
        if 'T' not in value:
            return date.fromisoformat(value).isoformat()
        time = datetime.fromisoformat(value)
        return time.astimezone(JST).date().isoformat() if time.tzinfo else ''
    except ValueError:
        return ''


def link(href, label, **attrs):
    attributes = ''.join(f' {key.rstrip("_").replace("_", "-")}="{esc(str(value))}"' for key, value in attrs.items())
    return f'<a href="{esc(href)}"{attributes}>{esc(label)}</a>'


def people_path(ident):
    return 'people/' + ident + '/'


def group_anchor(ident):
    return 'g-' + digest(ident)[:16]


def group_path(ident):
    return 'people/groups/#' + group_anchor(ident)


def group_search(ident):
    return '?group=' + quote(ident, safe='')


def chips(items):
    return '<ul class="person-chips">' + ''.join(f'<li>{item}</li>' for item in items) + '</ul>' if items else ''


def structured_breadcrumb(items):
    data = {'@context': 'https://schema.org', '@type': 'BreadcrumbList', 'itemListElement': [
        {'@type': 'ListItem', 'position': index, 'name': name, 'item': url}
        for index, (name, url) in enumerate(items, 1)
    ]}
    return ('<script type="application/ld+json">' +
            json.dumps(data, ensure_ascii=False).replace('<', '\\u003c') + '</script>')


def layout(root, base, site, title, description, canonical, crumbs, content, assets,
           *, robots='', identity=None):
    sidebar = [('トップ', root, 'home'), ('人物一覧', root + 'people/', 'directory'),
               ('グループ一覧', root + 'people/groups/', 'groups')]
    nav = ''.join(link(url, name, data_person_nav=destination) for name, url, destination in sidebar)
    trail = ''.join(f'<li>{link(url, name, data_person_nav="directory" if i else "home")}</li>'
                    for i, (name, url) in enumerate(crumbs[:-1]))
    trail += f'<li aria-current="page">{esc(crumbs[-1][0])}</li>'
    data = (f' data-person-id="{esc(identity["id"])}" data-person-name="{esc(identity["name"])}"'
            if identity else '')
    view = 'person_page' if identity else 'person_directory'
    index = f'<meta name="robots" content="{esc(robots)}">' if robots else ''
    return f'''<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}｜{esc(site)}</title>
<meta name="description" content="{esc(description)}">
<link rel="canonical" href="{esc(canonical)}">
{index}
<meta property="og:type" content="website">
<meta property="og:locale" content="ja_JP">
<meta property="og:site_name" content="{esc(site)}">
<meta property="og:title" content="{esc(title)}｜{esc(site)}">
<meta property="og:description" content="{esc(description)}">
<meta property="og:url" content="{esc(canonical)}">
<link rel="stylesheet" href="{root}{assets['style.css']}">
<link rel="stylesheet" href="{root}{assets['people.css']}">
<script defer src="{root}{assets['analytics.js']}"></script>
<script defer src="{root}{assets['people.js']}"></script>
{structured_breadcrumb([(name, base + url.removeprefix(root)) for name, url in crumbs])}
</head>
<body class="person-layout" data-person-view="{view}"{data}>
<a class="skip person-skip" href="#person-main">本文へ進む</a>
<header class="person-header"><a class="person-brand" href="{root}" data-person-nav="home">{esc(site)}</a>
<nav aria-label="メイン">{nav}</nav></header>
<main id="person-main" class="person-main">
<nav class="person-breadcrumb" aria-label="パンくず"><ol>{trail}</ol></nav>
{content}
</main>
</body>
</html>
'''


def options(values):
    return ''.join(f'<option value="{esc(key)}">{esc(label)}</option>' for key, label in values)


def filters(writers, labels):
    return f'''<div class="person-filters" hidden>
<label>ページ内検索<input id="person-search" type="search" maxlength="100" placeholder="記事タイトル、書き手、分類"></label>
<label>並び順<select id="person-sort">{options([('new', '新着順'), ('old', '公開日の古い順')])}</select></label>
<label>分類<select id="person-topic">{options([('', 'すべての分類'), *((label, label) for label in labels)])}</select></label>
<label>書き手<select id="person-writer">{options([('', 'すべての書き手'), *writers])}</select></label>
</div>'''


def date_tag(value):
    return f'<time datetime="{value}">{value.replace("-", ".")}</time>' if value else '公開日未確認'


def article_row(root, article, groups, labels):
    byline = esc(article['writer'])
    publication = ''.join(f' <span>{esc(article[key])}</span>'
                          for key in ('publisher', 'editorial_kind', 'access') if article.get(key))
    date_value = date_label(article['published_at'])
    group_names = [groups[group] for group in article['groups'] if group in groups]
    group_links = [link(root + group_search(group), groups[group], data_person_nav='group_search', data_group_id=group)
                   for group in article['groups'] if group in groups]
    has_tags = labels or group_links
    source = link(article['url'], article['title'], rel='external', class_='tracked-article',
                  data_placement='person_page', data_article_id=article['id'], data_author_id=article['author_id'],
                  data_author_name=article['writer'], data_article_group=' / '.join(group_names))
    date_sort = article['published_at'] or ''
    return (f'<article class="article person-entry" data-writer="{esc(article["author_id"])}"'
            f' data-topics="{esc(json.dumps(labels, ensure_ascii=False))}" data-date="{esc(date_sort)}">'
            f'<h3>{source}</h3><p class="person-byline">{date_tag(date_value)} <span>{byline}</span>{publication}</p>'
            + (chips([*group_links, *(esc(label) for label in labels)]) if has_tags else '') + '</article>')


def person_content(root, row, articles, groups, related, lastmod, home_link, duplicate):
    name = row['name']
    membership = []
    for group, relation in row['groups'].items():
        status = {'former': '旧所属', 'no_longer_listed': '過去の名簿掲載'}.get(relation.get('status'))
        label = relation.get('display_name', groups[group]) + (f'（{status}）' if status else '')
        membership.append(link(root + group_path(group), label, data_person_nav='groups', data_group_id=group))
    dates = sorted(value for article in articles if (value := date_label(article['published_at'])))
    duration = (' 〜 '.join(date_tag(value) for value in dict.fromkeys((dates[0], dates[-1])))
                if dates else '公開日未確認')
    writers = sorted({(article['author_id'], article['writer']) for article in articles},
                     key=lambda item: (item[1], item[0]))
    labels = sorted({label for article in articles for label in article['topics']})
    links = chips([link(root + people_path(item['id']), item['name'], data_person_nav='related_person',
                        data_target_person_id=item['id']) for item in related])
    related_content = f'<section><h2>一緒に語られる人物</h2>{links}</section>' if links else ''
    aliases = row.get('aliases', [])
    alias_text = f'<p class="person-reading">別表記・活動名 {esc("、".join(aliases))}</p>' if aliases else ''
    reading = f'<p class="person-reading">{esc(row["reading"])}</p>' if row.get('reading') else ''
    roles = f'<p>{esc("・".join(row["roles"]))}</p>' if row.get('roles') else ''
    duplicate_link = f'<p>{link(duplicate, "坂道考察アンテナの同人物ページ", data_person_nav="sister")}</p>' if duplicate else ''
    list_items = ''.join(article_row(root, article, groups, article['topics']) for article in articles)
    return (f'<section class="person-intro">{reading}<h1>{esc(name)}の考察記事</h1>{alias_text}'
            f'{chips(membership)}{roles}<dl class="person-stats">'
            f'<div><dt>収録記事</dt><dd>{len(articles)}本</dd></div>'
            f'<div><dt>書き手</dt><dd>{len(writers)}人</dd></div>'
            f'<div><dt>公開時期</dt><dd>{duration}</dd></div>'
            f'<div><dt>最終更新</dt><dd>{date_tag(lastmod)}</dd></div></dl>{duplicate_link}</section>'
            f'<section aria-labelledby="person-articles-heading"><div class="person-section-head">'
            f'<h2 id="person-articles-heading">記事一覧</h2>{home_link}</div>'
            f'{filters(writers, labels) if articles else ""}'
            '<p id="person-result-count" class="person-reading" role="status" hidden></p>'
            f'<div id="person-articles">{list_items or "<p>現在公開できる関連記事はありません。</p>"}</div>'
            f'</section>{related_content}')


def person_item(root, row, count, groups):
    search = ' '.join([row['name'], row.get('reading', ''), *row.get('aliases', []),
                       *(groups[group] for group in row['groups'])])
    memberships = '・'.join(groups[group] for group in row['groups'])
    return (f'<li data-person-search="{esc(search)}">{link(root + people_path(row["id"]), row["name"])}'
            f'<span>{esc(memberships)}{" · " if memberships else ""}{count}本</span></li>')


def directories(out, base, root, site, rows, groups, assets):
    page = root + 'people/'
    group_page = root + 'people/groups/'
    intro = ('<h1>人物一覧</h1><p>考察記事を収録している人物を探せます。</p>'
             '<label class="person-directory-search" hidden>人物を検索'
             '<input id="person-directory-search" type="search" placeholder="名前、別表記、グループ"></label>'
             '<p id="person-directory-count" class="person-reading" role="status" hidden></p>')
    member_rows = ''.join(person_item(root, row, count, groups) for row, count in rows)
    content = intro + f'<ul class="person-directory">{member_rows}</ul>'
    crumbs = [(site, root), ('人物一覧', page)]
    (out / 'people/index.html').write_text(layout(
        root, base, site, '人物一覧', '考察記事を収録している人物を、名前や所属グループから探せます。',
        base + 'people/', crumbs, content, assets), encoding='utf-8')
    per_group = defaultdict(list)
    for row, count in rows:
        for ident in row['groups']:
            per_group[ident].append(person_item(root, row, count, groups))
    order = sorted(per_group, key=lambda ident: groups[ident])
    index = chips([link('#' + group_anchor(ident), groups[ident]) for ident in order])
    sections = ''.join(f'<section id="{group_anchor(ident)}"><h2>{esc(groups[ident])}</h2>'
                       f'<p>{link(root + group_search(ident), groups[ident] + "の記事を横断検索", data_person_nav="group_search", data_group_id=ident)}</p>'
                       f'<ul class="person-directory">{"".join(per_group[ident])}</ul></section>' for ident in order)
    content = '<h1>グループから人物を探す</h1>' + index + sections
    (out / 'people/groups').mkdir(exist_ok=True)
    (out / 'people/groups/index.html').write_text(layout(
        root, base, site, 'グループ別人物一覧', 'グループや活動歴から人物別の考察記事を探せます。',
        base + 'people/groups/', [*crumbs, ('グループ一覧', group_page)], content, assets), encoding='utf-8')
    return set(order)


def sister_canonical(row, articles, coverage):
    """Choose the specialist only for very similar eligible lists and matching identity."""
    sister = coverage.get(row['id'], {})
    if not sister.get('eligible') or sister.get('identity') not in {row['name'], *row.get('aliases', [])}:
        return ''
    other = set(sister['articles'])
    own = {digest(publication_key(article['url']))[:24] for article in articles}
    intersection = own & other
    # A broader selection with multiple independent additions keeps its own canonical.
    if len(own - other) <= 1 and len(intersection) >= 5 and len(intersection) / len(own | other) >= 0.90:
        return SAKAMICHI + '/' + people_path(row['id'])
    return ''


def generate(out, base, site, people, articles, groups, previous, *, sister=None,
             now=None, search_key=lambda row: '', ordering=None):
    today = (now or datetime.now(JST)).date().isoformat()
    base = base.rstrip('/') + '/'
    root = urlsplit(base).path
    files = ('style.css', 'analytics.js', 'people.css', 'people.js')
    assets = {name: name + '?v=' + sha256((out / name).read_bytes()).hexdigest()[:12] for name in files}
    (out / 'people').mkdir(exist_ok=True)

    directory = {row['id']: row for row in people}
    if len(directory) != len(people) or any(not ID.fullmatch(ident) or ident in AUXILIARY for ident in directory):
        raise ValueError('Invalid or duplicate person ID')
    by_person = defaultdict(dict)
    def newest(row):
        value = row['published_at']
        try:
            moment = datetime.fromisoformat(value)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=JST)
            return moment.timestamp(), row['url']
        except (TypeError, ValueError):
            return float('-inf'), row['url']

    for article in sorted(articles, key=newest, reverse=True):
        if urlsplit(article['url']).scheme not in ('https', 'http'):
            raise ValueError('Invalid published article URL')
        for ident in article['people']:
            if ident not in directory:
                raise ValueError('Unknown person ID: ' + ident)
            by_person[ident].setdefault(publication_key(article['url']), article)
    # Retain previously generated destinations for known people if all articles are removed.
    active = set(by_person) | (directory.keys() & previous.keys())
    output = {}
    coverage = {}
    public = []
    stats = Counter(pages=len(active), indexable=0, noindex=0, duplicate=0, associations=0)
    urls = set()
    for ident in sorted(active):
        row = directory[ident]
        content = list(by_person[ident].values())
        authors = {article['author_id'] for article in content}
        eligible = len(content) >= 5 and len(authors) >= 2
        duplicate = sister_canonical(row, content, sister) if sister and eligible else ''
        section = root + people_path(ident)
        canonical = duplicate or base + people_path(ident)
        related_ids = Counter(other for article in content for other in article['people']
                              if other != ident and other in by_person)
        related = [directory[other] for other, _ in sorted(related_ids.items(),
                   key=lambda item: (-item[1], item[0]))[:8]]
        search = search_key(row)
        home_link = (link(root + search, '横断検索で開く', data_person_nav='article_search') if search else '')
        inner = person_content(root, row, content, groups, related, '%%LASTMOD%%', home_link, duplicate)
        stamp = digest(inner)
        prior = previous.get(ident, {})
        lastmod = prior['lastmod'] if prior.get('fingerprint') == stamp else today
        output[ident] = {'lastmod': lastmod, 'fingerprint': stamp}
        # A same-author archive can be browsed without being submitted in the sitemap.
        status = 'duplicate' if duplicate else 'indexable' if eligible else 'noindex'
        stats[status] += 1
        if status == 'indexable':
            public.append((canonical, lastmod))
        counts = Counter(label for article in content for label in article['topics'] if label in FOCUS)
        short_labels = {'グループ活動に関する考察': 'グループ活動', 'インタビュー・発言考察': '発言',
                        '楽曲・MV考察': '楽曲・MV'}
        headings = [short_labels.get(label, label) for label, _ in counts.most_common(2)]
        title = row['name'] + 'の考察記事' + ('（' + '・'.join(headings) + '）' if headings else '')
        scope = '・'.join(groups[g] for g in row['groups'])
        description = (f'{row["name"]}の考察記事{len(content)}本を{len(authors)}人の書き手から収録。'
                       + (f'{scope}の活動に関連する考察を探せます。' if scope else '元の掲載先で記事を読めます。'))
        html = layout(root, base, site, title, description, canonical,
                      [(site, root), ('人物一覧', root + 'people/'), (row['name'], section)],
                      inner.replace('%%LASTMOD%%', lastmod), assets,
                      robots='noindex,follow' if status == 'noindex' else '', identity=row)
        path = out / people_path(ident) / 'index.html'
        path.parent.mkdir(exist_ok=True)
        path.write_text(html, encoding='utf-8')
        stats['associations'] += len(content)
        urls.update(publication_key(article['url']) for article in content)
        coverage[ident] = {'identity': row['name'], 'eligible': status == 'indexable',
                           'count': len(content),
                           'articles': [digest(publication_key(article['url']))[:24] for article in content]}
    for path in (out / 'people').iterdir():
        if path.is_dir() and path.name not in active | {'groups'}:
            # Only remove generated directory pages, never arbitrary site assets.
            file = path / 'index.html'
            if file.is_file():
                file.unlink()
                path.rmdir()
    rows = [(row, len(by_person[row['id']])) for row in people if row['id'] in by_person]
    rows.sort(key=ordering or (lambda item: (item[0].get('reading') or item[0]['name'], item[0]['id'])))
    group_ids = directories(out, base, root, site, rows, groups, assets)
    stats['articles'] = len(urls)
    (out / 'people/coverage.json').write_text(json.dumps(coverage, ensure_ascii=False, separators=(',', ':')) + '\n',
                                             encoding='utf-8')
    print('Person pages:', json.dumps(stats, ensure_ascii=False, sort_keys=True))
    return public, output, active, group_ids


def sitemap(out, base, pages, *, max_urls=45_000):
    urls = [url for url, _ in pages]
    if len(set(urls)) != len(urls):
        raise ValueError('Duplicate URL in sitemap')
    base = base.rstrip('/') + '/'
    for url in urls:
        if not url.startswith(base) or '?' in url or '#' in url:
            raise ValueError('Non-canonical sitemap URL: ' + url)
        path = out / url.removeprefix(base)
        if not (path / 'index.html' if url.endswith('/') else path).is_file():
            raise ValueError('Missing sitemap destination: ' + url)
    for file in out.glob('sitemap-part-*.xml'):
        file.unlink()

    def xml(path, root_element, item, entries):
        root = ET.Element(root_element, {'xmlns': SITEMAP_NS})
        for url, lastmod in entries:
            element = ET.SubElement(root, item)
            ET.SubElement(element, 'loc').text = url
            if lastmod:
                ET.SubElement(element, 'lastmod').text = lastmod
        ET.ElementTree(root).write(path, encoding='utf-8', xml_declaration=True)

    if len(pages) <= max_urls:
        xml(out / 'sitemap.xml', 'urlset', 'url', pages)
        return
    parts = []
    for start in range(0, len(pages), max_urls):
        name = f'sitemap-part-{start // max_urls + 1}.xml'
        xml(out / name, 'urlset', 'url', pages[start:start + max_urls])
        parts.append((base + name, ''))
    xml(out / 'sitemap.xml', 'sitemapindex', 'sitemap', parts)
