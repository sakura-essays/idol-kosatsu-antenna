"""Refresh a cumulative public roster without conflating absence and departure."""
import collections
import datetime as dt
import hashlib
import re
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

from network import Deferred
from catalog import norm
from autopublication import timestamp
from people import split_name

WIKIS = {'ja': 'https://ja.wikipedia.org/wiki/', 'en': 'https://en.wikipedia.org/wiki/',
         'ko': 'https://ko.wikipedia.org/wiki/'}
JAPANESE = r'一-龯々〆㐀-䶿豈-﫿𠀀-𪛖ぁ-ゖァ-ヺー'


def name_key(value):
    return re.sub(r'[\s\u200b]+', '', norm(value))


class RosterLinks(HTMLParser):
    def __init__(self, url, data, pattern):
        super().__init__()
        self.url = url
        self.pattern = re.compile(pattern)
        self.rows = {}
        self.href = None
        self.text = []
        self.feed(data.decode('utf-8', errors='replace'))

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            href = urljoin(self.url, dict(attrs).get('href') or '')
            parts = urlsplit(href)
            if parts.hostname == urlsplit(self.url).hostname and self.pattern.fullmatch(
                    parts.path + ('?' + parts.query if parts.query else '')):
                self.href = href
                self.text = []

    def handle_endtag(self, tag):
        if tag == 'a' and self.href:
            words = ' '.join(' '.join(self.text).split())
            match = re.search(rf'([{JAPANESE}]{{1,9}}(?:\s+[{JAPANESE}]{{1,9}})?)', words)
            if match:
                spelling = match[0]
                reading = re.match(r'\s+([ぁ-ゖー]+(?:\s+[ぁ-ゖー]+)?)', words[match.end():])
                name = re.sub(r'\s+', '', spelling)
                if 2 <= len(name) <= 14:
                    latin = re.match(r'\s+([A-Za-z]+(?:[ -][A-Za-z]+){1,2})', words[match.end():])
                    aliases = [spelling, *([latin[1]] if latin else [])]
                    self.rows[self.href] = (name, aliases, reading[1] if reading else '')
            self.href = None

    def handle_data(self, data):
        if self.href and data.strip():
            self.text.append(data.strip())


class RosterTable(HTMLParser):
    """Read only name and affiliation cells from public member tables."""
    def __init__(self, data, status):
        super().__init__()
        self.depth = 0
        self.headers = []
        self.row = None
        self.cell = None
        self.heading = False
        self.default_status = status
        self.status = status
        self.section = []
        self.rows = []
        self.links = []
        self.member_level = 0
        self.link_parts = None
        self.list_depth = 0
        self.skip_sup = False
        self.feed(data.decode('utf-8', errors='replace'))

    def handle_starttag(self, tag, attrs):
        if tag == 'table':
            self.depth += 1
            if self.depth == 1:
                self.headers = []
        if self.depth == 1:
            if tag == 'tr':
                self.row = []
            elif tag in ('td', 'th') and self.row is not None:
                self.cell = []
            elif tag == 'br' and self.cell is not None:
                self.cell.append('\n')
        if tag == 'sup':
            self.skip_sup = True
        if not self.depth and tag in ('h2', 'h3', 'h4'):
            self.heading = int(tag[1])
            self.section = []
        if not self.depth and tag == 'li':
            self.list_depth += 1
        if not self.depth and self.member_level and self.list_depth and tag == 'a':
            attr = dict(attrs)
            href = attr.get('href', '')
            if href.startswith(('/wiki/', './')) and ':' not in href:
                self.link_parts = []

    def handle_data(self, data):
        if self.skip_sup:
            return
        if self.depth == 1 and self.cell is not None:
            self.cell.append(data)
        elif self.heading:
            self.section.append(data)
        elif self.link_parts is not None:
            self.link_parts.append(data)

    def handle_endtag(self, tag):
        if self.depth == 1:
            if tag in ('td', 'th') and self.cell is not None:
                self.row.append(''.join(self.cell).strip())
                self.cell = None
            elif tag == 'tr' and self.row is not None:
                self.record(self.row)
                self.row = None
        if self.depth and tag == 'table':
            self.depth -= 1
        if tag == 'sup':
            self.skip_sup = False
        if self.heading and tag in ('h2', 'h3', 'h4'):
            section = ''.join(self.section).strip()
            if self.member_level and self.heading <= self.member_level:
                self.member_level = 0
                self.status = self.default_status
            if re.fullmatch(r'(?:元|卒業した|旧|過去の|元の?\s*)?メンバー(?:一覧)?|'
                            r'現役メンバー|正規メンバー|現メンバー|現在のメンバー|'
                            r'(?:(?:Current|Former|Past) )?Members(?:hip)?|Lineup', section, re.I):
                self.member_level = self.heading
                lower = section.lower()
                if re.search(r'元|卒業|過去|旧|former|past', lower):
                    self.status = 'former'
                elif re.search(r'現|current', lower):
                    self.status = 'listed_current'
            self.heading = False
        if tag == 'li':
            self.list_depth = max(0, self.list_depth - 1)
        if tag == 'a' and self.link_parts is not None:
            name = ' '.join(''.join(self.link_parts).split())
            if (re.fullmatch(rf'[{JAPANESE}가-힣A-Za-z][{JAPANESE}가-힣A-Za-z・. \-]{{1,28}}', name)
                    and not re.search(r'所属|メンバー|公式|事務所|レコード|株式会社|センター', name)
                    and (self.status != 'unknown' or self.member_level)):
                self.links.append((name, '', [], [], {'status': self.status}))
            self.link_parts = None

    def record(self, cells):
        labels = [norm(cell) for cell in cells]
        name_labels = ('名前', '氏名', 'メンバー名', '芸名', 'stage name', 'name', 'member')
        if set(name_labels) & set(labels):
            self.headers = labels
            return
        if not self.headers or len(cells) != len(self.headers):
            return
        fields = dict(zip(self.headers, cells))
        if not self.member_level and self.default_status == 'unknown' and not (
                {'生年月日', '加入期', '最終在籍日', '昇格日', 'date of birth', 'position', 'years active'} & set(fields)):
            return
        raw = next((fields[key] for key in name_labels if fields.get(key)), '')
        matched = re.fullmatch(rf'\s*([{JAPANESE}・가-힣A-Za-z \-]{{2,42}}?)\s*(?:[（(]([ぁ-ゖァ-ヺー・ ]{{2,42}})[）)])?\s*', raw)
        if not matched or len(name_key(matched[1])) < 2:
            return
        name, ruby = split_name(' '.join(matched[1].split()))
        reading = matched[2] or ruby
        nicknames = [v.strip() for v in re.split(r'[、,\n／]', fields.get('ニックネーム', '')) if 2 <= len(v.strip()) <= 25]
        relations = {'status': self.status or self.default_status}
        end = fields.get('最終在籍日', fields.get('活動終了日', fields.get('卒業日', '')))
        start = fields.get('加入日', '')
        for key, raw_date in (('start',start), ('end',end)):
            matched_date = re.search(r'(\d{4})年(\d{1,2})月(\d{1,2})日', raw_date)
            if matched_date:
                try:
                    relations[key] = dt.date(*map(int, matched_date.groups())).isoformat()
                except ValueError:
                    pass
        if relations.get('end'):
            relations['status'] = 'former'
        aliases = re.findall(r'(?:現芸名|旧芸名|旧表記)[:：]\s*([^\s、／。]{2,25})', fields.get('備考', ''))
        self.rows.append((name, reading, nicknames, aliases, relations))




class Roster:
    def __init__(self, state, taxonomy, now):
        self.people = state.setdefault('people', {})
        self.checked = state.setdefault('rosters', {})
        self.groups = {g['id']: g for g in taxonomy['groups']}
        self.now = now
        self.by_name = collections.defaultdict(set)
        self.by_wikidata = {}
        for ident, person in self.people.items():
            self.index(ident, person)

    def index(self, ident, person):
        for group in person['memberships']:
            name, _ = split_name(person['name'])
            self.by_name[group, name_key(name)].add(ident)
        if person.get('wikidata'):
            self.by_wikidata[person['wikidata']] = ident

    def update(self, group, name, source, *, aliases=(), reading='', qid='', relation=None, nicknames=()):
        if group not in self.groups or not name_key(name):
            return
        matches = self.by_name[group, name_key(name)]
        ident = self.by_wikidata.get(qid)
        if not ident and len(matches) == 1:
            candidate = next(iter(matches))
            if not qid or self.people[candidate].get('wikidata') in (None, qid):
                ident = candidate
        if not ident:
            ident = qid or 'p-' + hashlib.sha256((group + ':' + name_key(name)).encode()).hexdigest()[:18]
        person = self.people.setdefault(ident, {'name': name, 'aliases': [], 'memberships': {},
                                               'sources': [], 'first_seen': self.now.isoformat()})
        if qid:
            person['wikidata'] = qid
        if (relation and relation.get('status') == 'current') or split_name(person['name'])[0] == name:
            aliases = [*aliases, person['name']]
            person['name'] = name
        original = set(person['aliases'])
        person['aliases'] = sorted((original | {a.strip() for a in aliases if a and 2 <= len(a.strip()) <= 50}
                                    | ({name} if name != person['name'] else set())) - {person['name']})
        if nicknames:
            person['nicknames'] = sorted(set(person.get('nicknames', [])) | set(nicknames))
        if reading:
            person['reading'] = reading
        person['sources'] = sorted(set(person['sources']) | {source})
        person['last_checked'] = self.now.isoformat()
        record = person['memberships'].setdefault(group, {'status': 'unknown'})
        if relation:
            for key in ('start', 'end'):
                if relation.get(key):
                    record[key] = relation[key]
            status = relation.get('status', 'unknown')
            if status == 'current':
                record.update(status=status, official_last_seen=self.now.isoformat(), misses=0)
            elif status in ('former', 'listed_current') and record.get('status') != 'current':
                record['status'] = status
        self.index(ident, person)
        return ident

    def seed(self, taxonomy, config):
        for row in [*taxonomy.get('members', []), *config.get('seeds', [])]:
            for group in row['group_ids']:
                history = next((v for v in row.get('affiliations', []) if v['group_id'] == group), {})
                source = row.get('source', 'https://github.com/sakura-essays/idol-kosatsu-antenna/blob/main/config/taxonomy.json')
                # A seed is historical evidence. Re-reading configuration does not re-confirm it.
                if not self.by_name[group, name_key(row['name'])]:
                    relation = {'status': 'former', 'end': history['ended']} if history.get('ended') else None
                    self.update(group, row['name'], source, aliases=row.get('aliases', []),
                                reading=row.get('reading', ''), relation=relation)

    def refresh(self, config, network, errors):
        checked = self.checked
        def due(key, days):
            row = checked.get(key, {})
            return (timestamp(row.get('next')) or self.now) <= self.now and (
                self.now - (timestamp(row.get('success')) or self.now - dt.timedelta(days=days))
                >= dt.timedelta(days=days))

        def complete(key, count, error=''):
            row = checked.setdefault(key, {})
            row.update(attempted=self.now.isoformat(), count=count, error=error)
            if error:
                row['next'] = (self.now + dt.timedelta(days=1)).isoformat()
                errors['roster:' + error] += 1
            else:
                row['success'] = self.now.isoformat()
                row.pop('next', None)

        for group, settings in config.get('official', {}).items():
            key = 'official:' + group
            if group not in self.groups or not due(key, 7):
                continue
            try:
                url, pattern = settings
                data, _ = network.get(url)
                rows = RosterLinks(url, data, pattern).rows
                if not rows:
                    raise ValueError('no roster links')
            except (Deferred, OSError, ValueError) as exc:
                complete(key, 0, error_name(exc))
                continue
            seen = {self.update(group, name, link, reading=reading, aliases=aliases,
                                relation={'status': 'current'}) for link, (name, aliases, reading) in rows.items()}
            for ident, person in self.people.items():
                relation = person['memberships'].get(group, {})
                if ident not in seen and relation.get('status') == 'current':
                    relation['misses'] = relation.get('misses', 0) + 1
                    if relation['misses'] >= 2:
                        relation['status'] = 'former' if relation.get('end') else 'no_longer_listed'
            complete(key, len(seen))

        alternatives = config.get('public_rosters', {})
        pending = [(group, url, status) for group, pages in alternatives.items() if group in self.groups
                   for url, status in pages if due('roster:' + url, 7)]
        pending.sort(key=lambda row: checked.get('roster:' + row[1], {}).get('attempted', ''))
        # Keep a dedicated gap-filling budget while prioritizing official sources.
        for group, url, status in pending[:12]:
            key = 'roster:' + url
            try:
                data, _ = network.get(url)
                rows = RosterTable(data, status).rows
                if not rows:
                    raise ValueError('no member table')
            except (OSError, ValueError) as exc:
                complete(key, 0, error_name(exc))
                if isinstance(exc, Deferred):
                    break
                continue
            members = {self.update(group, name, url, aliases=aliases, reading=reading,
                                   nicknames=nicknames, relation=relation)
                       for name, reading, nicknames, aliases, relation in rows}
            complete(key, len(members))

        groups = [g for g in self.groups.values() if due('encyclopedia:' + g['id'], 7)]
        groups.sort(key=lambda g: checked.get('encyclopedia:' + g['id'], {}).get('attempted', ''))
        for group in groups[:29]:
            gid = group['id']
            key = 'encyclopedia:' + gid
            titles = config.get('wiki_titles', {}).get(gid, {'ja': [group['name']]})
            urls = [WIKIS[language] + quote(title.replace(' ', '_'), safe='')
                    for language, names in titles.items() for title in names]
            # If the first available article has no structured members, use a
            # different language or a historical title in the next weekly round.
            attempt = checked.get(key, {}).get('attempts', 0)
            url = urls[attempt % len(urls)]
            checked.setdefault(key, {})['attempts'] = attempt + 1
            try:
                data, _ = network.get(url)
                parser = RosterTable(data, 'unknown')
                rows = parser.rows or parser.links
                members = {self.update(gid, name, url, aliases=aliases, reading=reading,
                                       nicknames=nicknames, relation=relation)
                           for name, reading, nicknames, aliases, relation in rows}
                complete(key, len(members))
            except (OSError, ValueError) as exc:
                complete(key, 0, error_name(exc))
                if isinstance(exc, Deferred):
                    break


def error_name(exc):
    return 'HTTP ' + str(exc.code) if hasattr(exc, 'code') else type(exc).__name__
