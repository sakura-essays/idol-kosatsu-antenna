"""Refresh a cumulative public roster without conflating absence and departure."""
import collections
import datetime as dt
import hashlib
import json
import re
from html.parser import HTMLParser
from urllib.parse import quote, urlencode, urljoin, urlsplit

from network import Deferred
from catalog import norm
from autopublication import timestamp

WIKIDATA = 'https://query.wikidata.org/sparql'
WIKIS = {'ja': 'https://ja.wikipedia.org/wiki/', 'en': 'https://en.wikipedia.org/wiki/',
         'ko': 'https://ko.wikipedia.org/wiki/'}
JAPANESE = r'一-龯々〆㐀-䶿𠀀-𪛖ぁ-ゖァ-ヺー'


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
                    self.rows[self.href] = (name, [spelling], reading[1] if reading else '')
            self.href = None

    def handle_data(self, data):
        if self.href and data.strip():
            self.text.append(data.strip())


def wikidata_roster(groups, config, network):
    values = []
    for group in groups:
        titles = config.get('wiki_titles', {}).get(group['id'], {})
        if not titles:
            name = group['name']
            titles = {'ja': [name], 'en': [name]} if name.isascii() else {'ja': [name]}
        for lang, names in titles.items():
            for name in names:
                article = WIKIS[lang] + quote(name.replace(' ', '_'), safe='')
                values.append(f'("{group["id"]}" <{article}>)')
    query = '''SELECT DISTINCT ?key ?person ?nameJa ?nameKo ?nameEn ?altJa ?altEn ?start ?end WHERE {
  VALUES (?key ?article) { ''' + ' '.join(values) + ''' }
  ?article schema:about ?group .
  { ?person p:P463 ?membership . ?membership ps:P463 ?group ;
      wikibase:rank ?rank . FILTER(?rank != wikibase:DeprecatedRank)
    OPTIONAL { ?membership pq:P580 ?start } OPTIONAL { ?membership pq:P582 ?end }
  } UNION { ?group wdt:P527 ?person }
  ?person wdt:P31 wd:Q5 .
  OPTIONAL { ?person rdfs:label ?nameJa . FILTER(LANG(?nameJa)="ja") }
  OPTIONAL { ?person rdfs:label ?nameKo . FILTER(LANG(?nameKo)="ko") }
  OPTIONAL { ?person rdfs:label ?nameEn . FILTER(LANG(?nameEn)="en") }
  OPTIONAL { ?person skos:altLabel ?altJa . FILTER(LANG(?altJa)="ja") }
  OPTIONAL { ?person skos:altLabel ?altEn . FILTER(LANG(?altEn)="en") }
} LIMIT 4000'''
    data, _ = network.get(WIKIDATA + '?' + urlencode({'query': query, 'format': 'json'}),
                          {'Accept': 'application/sparql-results+json'})
    rows = []
    for result in json.loads(data)['results']['bindings']:
        value = {key: row['value'] for key, row in result.items()}
        name = value.get('nameJa') or value.get('nameKo') or value.get('nameEn')
        if not name:
            continue
        qid = value['person'].rsplit('/', 1)[-1]
        aliases = [value.get(k) for k in ('nameKo', 'nameEn', 'altJa', 'altEn') if value.get(k)]
        relation = {k: value[k][:10] for k in ('start', 'end') if value.get(k)}
        relation['status'] = 'former' if relation.get('end') else 'unknown'
        rows.append((value['key'], name, qid, aliases, relation))
    return rows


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
            self.by_name[group, name_key(person['name'])].add(ident)
        if person.get('wikidata'):
            self.by_wikidata[person['wikidata']] = ident

    def update(self, group, name, source, *, aliases=(), reading='', qid='', relation=None):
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
        if relation and relation.get('status') == 'current':
            aliases = [*aliases, person['name']]
            person['name'] = name
        original = set(person['aliases'])
        person['aliases'] = sorted((original | {a.strip() for a in aliases if a and 2 <= len(a.strip()) <= 50}
                                    | ({name} if name != person['name'] else set())) - {person['name']})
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
            elif status == 'former' and record.get('status') != 'current':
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

        groups = [g for g in self.groups.values() if due('wiki:' + g['id'], 7)]
        # With bounded batches, refresh new and oldest groups first.
        groups.sort(key=lambda g: checked.get('wiki:' + g['id'], {}).get('attempted', ''))
        for offset in range(0, min(len(groups), 84), 6):
            batch = groups[offset:offset + 6]
            try:
                rows = wikidata_roster(batch, config, network)
            except (OSError, ValueError, KeyError) as exc:
                for group in batch:
                    complete('wiki:' + group['id'], 0, error_name(exc))
                if isinstance(exc, Deferred):
                    break
                continue
            matched = collections.defaultdict(set)
            for group, name, qid, aliases, relation in rows:
                ident = self.update(group, name, 'https://www.wikidata.org/wiki/' + qid,
                                    aliases=aliases, qid=qid, relation=relation)
                if ident:
                    matched[group].add(ident)
            for group in batch:
                complete('wiki:' + group['id'], len(matched[group['id']]))


def error_name(exc):
    return 'HTTP ' + str(exc.code) if hasattr(exc, 'code') else type(exc).__name__
