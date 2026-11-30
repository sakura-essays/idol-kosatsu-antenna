"""Body-based verification for records obtained through a person search."""
import functools
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

from article_page import Page
from autopublication import CONTEXT, VOICE
from catalog import owned, valid_date
from discover import NOTE, shared_group_blog
from feed import canonical, plain
from person_roster import name_key

STRONG_CONTEXT = re.compile(CONTEXT + r'|表情|視線|目線|まなざし|仕草|発声|声の|声が|台詞|セリフ|沈黙|振る舞い|ステージ|客席', re.I)
OTHER_CONTEXT = re.compile(r'選手|研究者|教授|市長|議員|弁護士|医師|コーチ|競馬|占い', re.I)
SPECIFIC = re.compile(r'観[たて]|見[たて]|聴[いた]|聞[いた]|から[はも]|の(?:とき|時)|'
                      r'表情|視線|発声|目線|声[をのが]|台詞|沈黙|歌い|踊り|言(?:い|った)|'
                      r'映(?:っ|る)|場面|姿|発言|番組|映像|舞台|緊張|話し方|写真|振り|'
                      r'この曲|あの曲|譜面|イントロ|演出|比較|なぜ|という問い|問いかけ')
UNSUITABLE = re.compile(r'掲示板まとめ|2chまとめ|5chまとめ|まとめ速報|非公式まとめ|まとめブログ|まとめサイト|'
                        r'プレスリリース配信|PR TIMES|サイト運営事務局|公式スタッフブログ|グループ情報ブログ|'
                        r'オフィシャルブログ|【妄想】|【創作】|シリーズ小説')
RUMOUR = re.compile(r'(?:熱愛|不倫|いじめ|暴露|告発|やらかし|整形).{0,15}(?:疑惑|説|リーク|真相|噂)|'
                    r'(?:リーク|噂によると|関係者によると).{0,22}(?:交際|炎上|脱退|確定)')
RULE_VERSION = 3
NEWS_PUBLISHERS = frozenset({'realsound.jp', 'mezamashi.media', 'oricon.co.jp', 'natalie.mu',
                             'mdpr.jp', 'news.yahoo.co.jp', 'thetv.jp', 'mantan-web.jp',
                             'crank-in.net', 'entamenext.com', 'encount.press', 'prtimes.jp'})
MERCHANDISE = re.compile(r'アフィリエイト|\bDVD\s*BOX\b|購入はこちら|販売ページ|限定特典|商品紹介|\bAmazonアソシエイト', re.I)
PERSONAL_SUBJECT = re.compile(r'実家|自宅|自宅住所|親族の|父親|母親|兄弟の|家族構成')
ANNOUNCEMENT = re.compile(r'発表され[たる]|発売決定|出演決定|発売情報|発売日|放送日程|情報解禁|速報|転載|お知らせ')
AUTHOR_VOICE = re.compile(r'私(?:は|が|には|にとって|の印象)|僕(?:は|が|には|にとって)|筆者(?:は|が)|個人的|'
                          r'(?:と|ように)(?:思[うっえ]|感じ[るた]|見え[たる]|聴こえた|聞こえた)|'
                          r'(?:を|に|が)(?:見入っ|惹かれ|鳥肌|引っかかっ)|違和感|'
                          r'好き(?:だ|です|で|すぎ)|苦手(?:だ|です)|[惜悔]しい|なるほど|'
                          r'生で(?:観|見|聴)|観てきた|見てきた|行ってきた|刺さ[るっ]|唸[っる]|'
                          r'に気づ|に驚い|に納得|を思い出|だったのだろ|じゃない[かかと]|[いな]のでは|'
                          r'よかった|良かった|面白かっ|楽しかっ|残ってい|気にな[るっ]|気が[しす]|'
                          r'だと考え|おもった|最高(?:だ|で|やった)|と思いました')
AGGREGATION = re.compile(r'ニュース(?:を|の|記事)|[※（(]転載|【出典】|報道記事|(?:以上|以下)[は、 ]{0,3}.{0,25}(?:ニュース|引用)|'
                         r'文[・＝=][^。\n]{1,30}(?:編集部|記者)|出典[:：].{0,40}(?:モデルプレス|ORICON|リアルサウンド)')
END_OF_LIST = re.compile(r'/(?:tag|category|search|about|page|profile|archive|rss|feed|author)(?:/|$)', re.I)


def terms(person):
    safe = []
    for name in [person['name'], *person['aliases']]:
        key = name_key(name)
        # A distinctive kanji full name or a multi-token romanized name can act as a primary match.
        if len(key) >= 4 and re.search(r'[一-龯々𠀀-𪛖]', key) and not re.fullmatch(r'[ぁ-ゖァ-ヺー]+', key):
            safe.append((key, True))
        elif re.fullmatch(r'[\w’-]+(?:\s+[\w’-]+)+', name) and name.isascii():
            safe.append((key, True))
        else:
            safe.append((key, False))
    return list(dict.fromkeys([*safe, *((name_key(n), False) for n in person.get('nicknames', []))]))


@functools.lru_cache(maxsize=4096)
def ascii_name_pattern(name):
    letters = r'[\s._-]*'.join(map(re.escape, name))
    return re.compile(r'(?<![a-z0-9])' + letters + r'(?![a-z0-9])', re.I)


def has_name(value, term):
    key, _ = term
    if key.isascii():
        return bool(ascii_name_pattern(key).search(value))
    return key in name_key(value)


def person_groups(person, body, title, tags, classifier, ambiguity):
    all_groups = set(person['memberships'])
    explicit = classifier.subjects('\n'.join((title, body, *tags)))
    matching = [term for term in terms(person) if has_name(body, term) or (
        has_name(title, term) and any(has_name(tag, term) for tag in tags))]
    if not matching:
        return ()
    confirmed = explicit & all_groups
    if confirmed:
        return sorted(confirmed)
    # Related search pages are only a lead. Ambiguous aliases and homonyms require explicit affiliation.
    strong = any(qualified and ambiguity.get(key, 1) == 1 for key, qualified in matching)
    if not strong or explicit or len(all_groups) != 1 or OTHER_CONTEXT.search(title + '\n' + body[:800]):
        return ()
    if not any(has_name(title, term) for term in matching) and not any(
            has_name(tag, term) for term in matching for tag in tags):
        return ()
    return sorted(all_groups) if STRONG_CONTEXT.search(body) else ()


def first_string(row, *keys):
    return next((row[key].strip() for key in keys if isinstance(row.get(key), str) and row[key].strip()), '')


def json_objects(value):
    if isinstance(value, dict):
        yield value
        yield from json_objects(value.get('@graph'))
    elif isinstance(value, list):
        for item in value:
            yield from json_objects(item)


class Heading(HTMLParser):
    def __init__(self, data):
        super().__init__()
        self.title = []
        self.active = False
        self.feed(data.decode('utf-8', errors='replace'))

    def handle_starttag(self, tag, attrs):
        if tag == 'title':
            self.active = True

    def handle_endtag(self, tag):
        if tag == 'title':
            self.active = False

    def handle_data(self, data):
        if self.active:
            self.title.append(data)


def entry_metadata(page, data, fallback=''):
    body, published, tags = page.article()
    schema = next((row for group in page.structured for row in json_objects(group)
                   if any(kind in str(row.get('@type', '')) for kind in ('Article', 'BlogPosting'))), {})
    author = schema.get('author') or {}
    if isinstance(author, list) and len(author) != 1:
        raise ValueError('multiple article authors')
    if isinstance(author, list):
        author = author[0]
    author = first_string(author, 'name') if isinstance(author, dict) else author if isinstance(author, str) else ''
    title = first_string(schema, 'headline', 'name') or first_string(page.metadata, 'og:title', 'twitter:title')
    title = title or ''.join(Heading(data).title).strip() or fallback
    if page.url.startswith('https://note.com/') and not author and '｜' in title:
        title, author = title.rsplit('｜', 1)
    site = first_string(page.metadata, 'og:site_name')
    author = author or first_string(page.metadata, 'author', 'article:author')
    if page.url.startswith('https://ameblo.jp/') and ' | ' in title:
        title, blog_name = title.rsplit(' | ', 1)
        if not author or author.startswith('https://'):
            author = blog_name.removesuffix(' Powered by Ameba')
    if not author or author.startswith(('https://', 'http://')):
        author = site if site not in {'note', 'note（ノート）', 'Ameba', 'Hatena Blog', 'WordPress', 'Blogger'} else ''
    return plain(title)[:300], plain(author)[:180], body, published, tags, site


def inspect_entry(task, source, people, classifier, fingerprint, network, ambiguity):
    url = task['url']
    data, _ = network.get(url)
    page = Page(url, data, exclude_quotations=True)
    actual = page.metadata.get('canonical') or page.metadata.get('og:url')
    if not actual or canonical(actual) != url or not owned(url, source):
        raise ValueError('public article identity not verified')
    title, author, body, published, tags, site = entry_metadata(page, data, task.get('title', ''))
    published = published or task.get('published_at')
    if not body or not title or not valid_date(published) or not page.available:
        raise ValueError('public body, title or date unavailable')
    host = urlsplit(url).hostname.removeprefix('www.')
    if (host in NEWS_PUBLISHERS or UNSUITABLE.search(' '.join((title, author, site)))
            or shared_group_blog(author, classifier) or RUMOUR.search(title + '\n' + body[:900])
            or (task.get('people') and PERSONAL_SUBJECT.search(title) and re.search(r'店|場所|住所|職業|経営|住ん|兄弟|家族構成|出身', title))):
        return 'excluded', 'non_editorial_or_rumour', None, page
    voice_body = re.sub(r'「[^」]*」|『[^』]*』', ' ', body)
    firsthand = bool(AUTHOR_VOICE.search(voice_body))
    if MERCHANDISE.search(title) or (MERCHANDISE.search(body) and not firsthand):
        return 'excluded', 'promotion_without_observation', None, page
    external_news = any(in_body and (urlsplit(link).hostname or '').removeprefix('www.') in NEWS_PUBLISHERS
                        for link, in_body in page.links)
    if (ANNOUNCEMENT.search(title) or AGGREGATION.search(body) or external_news) and not firsthand:
        return 'excluded', 'announcement_or_reprint_without_observation', None, page
    groups = set()
    for ident in task.get('people', []):
        if ident in people:
            groups.update(person_groups(people[ident], body, title, tags, classifier, ambiguity))
    # Newspaper listings and quoted copy do not satisfy article-specific observation.
    direct = bool(firsthand and re.search(VOICE, voice_body, re.I) and SPECIFIC.search(voice_body))
    evidence = classifier.assess(title, body, tags, origin='page', person_groups=groups if direct else ())
    if evidence['result'] == 'published' and (not direct or (task.get('people') and not groups)):
        return 'pending', 'unverified_subject_or_observation', None, page
    result = evidence['result']
    if result != 'published':
        return result, evidence['reason'], None, page
    evidence['taxonomy_hash'] = fingerprint
    evidence['person_rule'] = RULE_VERSION
    record = {'url': url, 'title': title, 'published_at': published, 'origin': 'person',
              'page_evidence': evidence, 'group_ids': evidence['classification']['group_ids']}
    return 'published', evidence['reason'], (record, author), page


def article_url(url, source):
    parts = urlsplit(url)
    if not owned(url, source) or parts.scheme != 'https' or END_OF_LIST.search(parts.path):
        return False
    if source['platform'] == 'note':
        return bool(NOTE.fullmatch(parts.path))
    if source['platform'] == 'ameba':
        return bool(re.search(r'/entry-\d+\.html$', parts.path))
    if any(parts.path.lower().endswith(ext) for ext in ('.xml', '.json', '.jpg', '.png', '.pdf', '.zip')):
        return False
    return bool(parts.path.rstrip('/') != urlsplit(source['url']).path.rstrip('/') or parts.query)
