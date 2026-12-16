"""Find and verify articles from rotating person queries and public writer archives."""
import collections
import concurrent.futures
import datetime as dt
import hashlib
import json
import re
import time
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit
from xml.etree import ElementTree

from article_page import Page
from autopublication import timestamp
from catalog import owned
from discover import (excluded_source, feed_for, get_candidate, primary_family,
                      profile_key, tag_candidates)
from feed import canonical, parse, read, write
from network import Deferred, PublicNetwork, RobotsDenied
from person_articles import RULE_VERSION, article_url, has_name, inspect_entry, terms
from person_roster import Roster, error_name, name_key
from people import load_people

QUERIES = ('', '考察', '感想', '批評', '魅力', '表現', '歌唱', 'ダンス', '演技',
           'ライブ', '卒業', 'キャリア', 'インタビュー', '違和感', '人物像', 'アイドル論')
CHANNELS = ('note-person', 'ameba-person', 'hatena-bookmark-person')
DAY = dt.timedelta(days=1)
STATE = 'state/person-discovery.json'
REPORT = 'state/person-discovery-report.json'
HATENA_GROUP = 'https://hatena.blog/g/11696248318754550833'
XML_LIMIT = 600
OPEN_LIMIT = 180
DAILY_INTAKE = 40
BOOTSTRAP_LIMIT = 550


def normalized(url):
    return canonical(re.sub(r'^http:', 'https:', url.strip(), flags=re.I))


def candidate_for(url, *, trusted_blog=False):
    candidate = get_candidate(url)
    if candidate is None and trusted_blog:
        parts = urlsplit(url)
        if (parts.scheme == 'https' and parts.hostname and '.' in parts.hostname and parts.port in (None, 443)
                and not (parts.username or parts.password) and parts.path.count('/') >= 1
                and not parts.hostname.endswith(('.gov', '.go.jp', '.ac.jp'))):
            home = 'https://' + parts.hostname
            candidate = {'id': 'auto-' + hashlib.sha256(profile_key(home).encode()).hexdigest()[:16],
                         'url': home, 'feed': None, 'platform': 'blog'}
    return candidate if candidate and article_url(url, candidate) else None


def link_results(url, data, channel):
    if channel == 'hatena-bookmark-person':
        return [(row['url'], row['title']) for row in parse(data) if row['url']]
    if channel == 'hatena-group':
        return [(target, '') for target, _ in Page(url, data).links
                if (profile := get_candidate(target)) and profile['platform'] == 'hatena'
                and profile.get('article')]
    return [(row['article'], row['title']) for row in tag_candidates(url, data, '', channel, '') if row.get('article')]


def search_kind(channel, name, modifier):
    if channel == 'hatena-bookmark-person':
        scope = 'text' if modifier else 'title'
        query = urlencode({'q': '"' + name + '"' + (' ' + modifier if modifier else ''), 'mode': 'rss', 'sort': 'recent'})
        return f'https://b.hatena.ne.jp/search/{scope}?' + query
    prefix, suffix = ('https://note.com/tag/', '?mode=new') if channel == 'note-person' else ('https://blogtag.ameba.jp/news/', '')
    return prefix + quote(name + ((' ' + modifier) if modifier else ''), safe='') + suffix


def search_query(person, attempt):
    # Alternate plain names with specific topics. Repeat the bare-name lane for each spelling.
    spellings = list(dict.fromkeys([person['name'], *person['aliases'], *person.get('nicknames', [])]))
    variants = [x for x in spellings if 2 <= len(x) <= 45]
    if not variants:
        variants = [person['name']]
    if attempt % 2 == 0:
        return variants[(attempt // 2) % len(variants)], ''
    pos = attempt // 2
    return variants[(pos // (len(QUERIES) - 1)) % len(variants)], QUERIES[1 + pos % (len(QUERIES) - 1)]


def source_index(sources):
    return {profile_key(s['url']): s for s in sources}


def merge_sources(sources, discovered):
    idx = source_index(sources)
    ids = {row['id'] for row in sources}
    feeds = {canonical(row['feed']).rstrip('/') for row in sources if row.get('feed')}
    for key, row in discovered.items():
        feed = canonical(row['feed']).rstrip('/') if row.get('feed') else ''
        if key in idx or row['id'] in ids or (feed and feed in feeds):
            continue
        sources.append(row)
        ids.add(row['id'])
        if feed:
            feeds.add(feed)
        idx[key] = row
    return idx


def already_handled(row):
    if row and row.get('decision', {}).get('method') in ('block', 'human'):
        return True
    if row and row.get('origin') == 'person':
        return row.get('page_evidence', {}).get('person_rule') == RULE_VERSION
    return bool(row and row.get('status') in ('published', 'archive', 'reference'))


def merge_articles(records, sources, state, fingerprint):
    idx = source_index(sources)
    count = 0
    for url, row in state.get('accepted', {}).items():
        source = idx.get(row['profile'])
        if not source or not owned(url, source):
            continue
        previous = records.get(url)
        if already_handled(previous) or (previous and previous.get('author_id') != source['id']):
            continue
        evidence = row['page_evidence']
        if evidence['taxonomy_hash'] != fingerprint or evidence.get('person_rule') != RULE_VERSION:
            continue
        carry = {k: previous[k] for k in ('site_added_at', 'archive_released_on') if previous and k in previous}
        records[url] = {**row, **carry, 'author_id': source['id']}
        count += 1
    return count


class Discovery:
    def __init__(self, root, records, sources, taxonomy, classifier, fingerprint, now, moderation, network):
        self.path = root / STATE
        self.state = read(self.path, {})
        self.config = read(root / 'config/person-discovery.json', {})
        self.records = records
        self.taxonomy = taxonomy
        self.classifier = classifier
        self.fingerprint = fingerprint
        self.now = now
        self.moderation = moderation
        self.sources = source_index(sources)
        self.network = network
        self.roster = Roster(self.state, taxonomy, now)
        self.queue = self.state.setdefault('articles', {})
        self.unchecked = sum(row['status'] == 'pending' and not row.get('attempts') for row in self.queue.values())
        self.intake_limit = 0
        self.open_limit = OPEN_LIMIT
        self.writers = self.state.setdefault('writers', {})
        self.archives = self.state.setdefault('archives', {})
        self.accepted = self.state.setdefault('accepted', {})
        self.body_index = {(row['title'], row['page_evidence']['body_hash']): url
                           for url, row in self.accepted.items()
                           if row['page_evidence'].get('person_rule') == RULE_VERSION}
        self.history = self.state.setdefault('searches', {})
        self.blocked = {normalized(url) for url in moderation.get('blocked_urls', [])}
        self.blocked.update(normalized(url) for url, row in moderation.get('articles', {}).items()
                            if row.get('status') in ('pending', 'excluded'))
        self.errors = collections.Counter()
        self.metrics = collections.Counter()
        self.person_counts = collections.Counter()
        for row in records.values():
            if row.get('status') == 'published':
                self.person_counts.update(row.get('person_ids', []))
        priority_categories = set(self.config.get('priority_categories', []))
        self.priority_groups = {
            group['id'] for group in taxonomy['groups']
            if group['category_id'] in priority_categories
            or priority_categories.intersection(group.get('collection_category_ids', []))
        }
        coverage = read(root / 'state/idol-coverage.json', {})
        underrepresented = {row['id'] for row in coverage.get('people', [])
                            if row['registered'] and row['essays'] == 0}
        self.priority_people = set(self.config.get('priority_people', [])) | underrepresented
        self.group_writers = collections.Counter(g for source in sources for g in source.get('groups', []))
        self.added = []
        self.reconfirmed = set()
        self.new_writers = set()
        self.group_found = collections.Counter()
        self.media_found = collections.Counter()
        self.route_metrics = {}

    def save(self):
        write(self.path, self.state)

    def author(self, candidate):
        key = profile_key(candidate['url'])
        return self.sources.get(key) or self.writers.get(key) or candidate

    def enqueue(self, url, title='', *, person='', channel='', candidate=None, published_at=None):
        try:
            url = normalized(url)
            if url in self.blocked or already_handled(self.records.get(url)) or url in self.accepted:
                return
            candidate = candidate or candidate_for(url, trusted_blog=channel in ('hatena-bookmark-person', 'article-link'))
            if (not candidate or excluded_source(self.author(candidate), self.moderation)
                    or not article_url(url, candidate)):
                return
        except (TypeError, ValueError):
            return
        row = self.queue.get(url)
        if not row:
            if self.unchecked >= self.open_limit or self.metrics['new_article_candidates'] >= self.intake_limit:
                return False
            self.unchecked += 1
            self.metrics['new_article_candidates'] += 1
            row = {'url': url, 'title': title[:300], 'people': [], 'channel': channel,
                   'candidate': {k: candidate[k] for k in ('id', 'url', 'platform', 'feed')},
                   'first_seen_at': self.now.isoformat(), 'status': 'pending'}
            self.queue[url] = row
        if person and person not in row['people'] and len(row['people']) < 8:
            row['people'].append(person)
        if published_at and not row.get('published_at'):
            row['published_at'] = published_at

    def selected_people(self, channel, limit):
        candidates = []
        for ident, person in self.search_people.items():
            row = self.history.get(ident, {}).get(channel, {})
            if (timestamp(row.get('next')) or self.now) > self.now or row.get('last_attempt', '')[:10] == self.now.date().isoformat():
                continue
            groups = person['memberships']
            previous = row.get('last_success', '')
            tries = row.get('round', 0)
            # At least half of each channel's budget follows the oldest-attempt order,
            # including people whose queries have found nothing.
            coverage = min((self.group_writers[g] for g in groups), default=0)
            canonical_id = person.get('id', ident)
            articles = self.person_counts[canonical_id]
            historical = any(v.get('status') in ('former', 'no_longer_listed') for v in groups.values())
            date = person.get('first_seen', '')
            score = (bool(previous), coverage // 3, articles, not historical, date)
            focus = bool(self.priority_groups.intersection(groups) or canonical_id in self.priority_people)
            candidates.append((ident, previous, row.get('last_attempt', ''), tries, score, focus))
        oldest = sorted(candidates, key=lambda item: (item[2], item[1], item[3], item[0]))[:(limit+1)//2]
        chosen = {item[0] for item in oldest}
        priority = sorted((item for item in candidates if item[0] not in chosen),
                          key=lambda item: (item[4], item[2], item[0]))
        if limit > 1 and not any(item[5] for item in oldest):
            focused = next((item for item in priority if item[5]), None)
            if focused:
                priority.remove(focused)
                priority.insert(0, focused)
        return [item[0] for item in [*oldest, *priority[:limit-len(oldest)]]]

    def searches(self, bootstrap, *, draining=False):
        total_limit = self.intake_limit
        for channel in CHANNELS:
            if not bootstrap:
                self.intake_limit = min(total_limit, self.metrics['new_article_candidates'] + (3 if draining else 7))
            self.set_budget(23)
            route = collections.Counter()
            if draining:
                limit = 1 if channel == 'hatena-bookmark-person' else 2
            elif bootstrap:
                limit = 16 if channel == 'note-person' else 12
            else:
                limit = 9 if channel == 'note-person' else 6
            shortlist = self.selected_people(channel, limit)
            if bootstrap:
                seeds = {name_key(row['name']): i for i, row in enumerate(
                    [*self.config.get('seeds', []), *self.taxonomy.get('members', [])])}
                first = sorted((ident for ident, person in self.search_people.items() if name_key(person['name']) in seeds
                                and not self.history.get(ident, {}).get(channel, {}).get('last_attempt')),
                               key=lambda ident: seeds[name_key(self.search_people[ident]['name'])])
                shortlist = list(dict.fromkeys([*first[:limit // 2], *shortlist]))[:limit]
            for ident in shortlist:
                person = self.search_people[ident]
                row = self.history.setdefault(ident, {}).setdefault(channel, {})
                attempt = row.get('round', 0)
                # Publisher tags are exact. Joined name/topic queries belong on
                # the bookmark search route, which supports multiple terms.
                name, modifier = search_query(person, attempt if channel == 'hatena-bookmark-person' else 2 * attempt)
                if channel == 'hatena-bookmark-person' and person['memberships'] and not any(
                        strong and key == name_key(name) for key, strong in terms(person)):
                    affiliation = next(iter(person['memberships']))
                    modifier = self.roster.groups[affiliation]['name'] + (' ' + modifier if modifier else '')
                url = search_kind(channel, name, modifier)
                try:
                    data, _ = self.network.get(url)
                    results = link_results(url, data, channel)
                except Deferred as exc:
                    self.errors[channel + ':' + error_name(exc)] += 1
                    break
                except (OSError, ValueError) as exc:
                    if getattr(exc, 'code', None) == 404 and channel in {'note-person', 'ameba-person'}:
                        # A valid tag lookup may return 404 when nobody has used that tag.
                        results = []
                    else:
                        row.update(last_attempt=self.now.isoformat(), next=(self.now + DAY).isoformat(),
                                   error=error_name(exc))
                        self.errors[channel + ':' + error_name(exc)] += 1
                        if isinstance(exc, RobotsDenied) or getattr(exc, 'code', None) in {403, 429, 503}:
                            break
                        continue
                route['requests'] += 1
                route['links'] += len(results)
                row.update(last_attempt=self.now.isoformat(), last_success=self.now.isoformat(),
                           round=row.get('round', 0)+1, next=(self.now + 3*DAY).isoformat(), terms=[name, modifier])
                row.pop('error', None)
                person_terms = terms(person)
                normalized_results = []
                for target, title in results:
                    try:
                        normalized_results.append((normalized(target), title))
                    except (TypeError, ValueError):
                        continue
                results = normalized_results
                results.sort(key=lambda pair: (
                    channel == 'hatena-bookmark-person' and urlsplit(pair[0]).hostname in ('www.note.com', 'note.com'),
                    not any(has_name(pair[1], term) for term in person_terms)))
                for target, title in results[:10 if bootstrap else 3]:
                    self.enqueue(target, title, person=ident, channel=channel)
                self.save()
            self.route_metrics[channel] = dict(route)
        self.intake_limit = total_limit

    def visit_hatena_group(self):
        key = 'hatena-group'
        row = self.state.setdefault('channel_history', {}).setdefault(key, {})
        if (timestamp(row.get('next')) or self.now) > self.now:
            return
        self.set_budget(13)
        try:
            data, _ = self.network.get(HATENA_GROUP)
            for url, title in link_results(HATENA_GROUP, data, key)[:12]:
                self.enqueue(url, title, channel=key)
            self.route_metrics[key] = {'requests': 1}
        except (OSError, ValueError) as exc:
            self.errors[key + ':' + error_name(exc)] += 1
        row['next'] = (self.now + DAY).isoformat()

    def archive_links(self, candidate, archive, source):
        home = source['url'].rstrip('/')
        current = archive.get('urls', [])
        scanned = set(archive.get('scanned', []))
        feed = archive.get('feed') or source.get('feed')
        if 'feed' not in scanned:
            # Discovery may supply a known platform's standard feed, but only a
            # parseable feed with owned entries is accepted for continued collection.
            try:
                feed = feed or feed_for(candidate, self.network)
                data, _ = self.network.get(feed)
                items = [item for item in parse(data) if item['url']]
                if any(owned(normalized(i['url']), source) for i in items):
                    archive['feed'] = feed
                    for item in items[:80]:
                        if self.enqueue(item['url'], item['title'], channel='writer-feed',
                                        candidate=candidate, published_at=item['published_at']) is False:
                            return
            except Deferred:
                raise
            except (OSError, ValueError) as exc:
                self.errors['writer-feed:' + error_name(exc)] += 1
            scanned.add('feed')

        if not current:
            current = [home]
            if source['platform'] not in ('note', 'ameba'):
                current += [home + '/archive', home + '/sitemap.xml']
            if source['platform'] == 'ameba':
                current += [home + '/entrylist.html']
        url = next((u for u in current if u not in scanned), '')
        if url:
            try:
                data, _ = self.network.get(url)
                if urlsplit(url).path.endswith('.xml'):
                    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
                        raise ValueError('DTD/entities not allowed')
                    tree = ElementTree.fromstring(data)
                    links = [elem.text for elem in tree.iter() if elem.tag.rsplit('}', 1)[-1] == 'loc' and elem.text]
                else:
                    page = Page(url, data)
                    links = list(dict.fromkeys(link for link, _ in page.links))
                for target in links[:XML_LIMIT]:
                    try:
                        target = normalized(target)
                        if not owned(target, source):
                            continue
                        path = urlsplit(target).path
                        listing = path.endswith('.xml') or bool(re.search(
                            r'/archive(?:/\d{4}(?:/\d{1,2})?)?/?$|/entrylist(?:-\d+)?\.html$|/page/\d+/?$', path))
                        if listing and (target not in current and len(current) < 500):
                            current.append(target)
                        elif not listing:
                            if self.enqueue(target, channel='writer-archive', candidate=candidate) is False:
                                archive.update(urls=current, scanned=sorted(scanned))
                                return
                    except (ValueError, TypeError):
                        continue
            except Deferred:
                raise
            except (OSError, ValueError, ElementTree.ParseError) as exc:
                self.errors['writer-archive:' + error_name(exc)] += 1
                if getattr(exc, 'code', 0) in (408, 429, 500, 502, 503, 504):
                    archive['next'] = (self.now + DAY).isoformat()
                    archive.update(urls=current, scanned=sorted(scanned))
                    return
            scanned.add(url)
        archive.update(urls=current, scanned=sorted(scanned))
        if all(u in scanned for u in current):
            archive['next'] = (self.now + (7 if not archive.get('feed') else 28) * DAY).isoformat()
            archive['scanned'] = []
            archive['rounds'] = archive.get('rounds', 0)+1
        else:
            archive['next'] = self.now.isoformat()

    def explore_archives(self, limit):
        due = sorted((a for a in self.archives.values() if (timestamp(a.get('next')) or self.now) <= self.now),
                     key=lambda a: a.get('last', ''))
        for archive in due[:limit]:
            if self.unchecked >= self.open_limit or self.metrics['new_article_candidates'] >= self.intake_limit:
                break
            candidate = archive['candidate']
            source = self.author(candidate)
            if excluded_source(source, self.moderation):
                continue
            key = profile_key(candidate['url'])
            writer = self.writers.get(key)
            if (writer and not writer.get('continuously_collected') and len(archive['qualified']) == 1
                    and archive.get('rounds', 0) >= 2):
                continue
            try:
                self.archive_links(candidate, archive, source)
            except Deferred as exc:
                self.errors['writer-archive:' + error_name(exc)] += 1
            archive['last'] = self.now.isoformat()
            self.save()

    def promote(self, key, archive):
        writer = self.writers.get(key)
        if not writer or len(archive['qualified']) < 2:
            return
        if not writer.get('continuously_collected'):
            writer['continuously_collected'] = True
            self.metrics['new_continuous_writers'] += 1
        if not writer.get('feed') and archive.get('feed'):
            active = {canonical(s['feed']).rstrip('/') for s in [*self.sources.values(), *self.writers.values()] if s.get('feed')}
            if canonical(archive['feed']).rstrip('/') not in active:
                writer.update(feed=archive['feed'], auto_class='B')

    def accept(self, task, candidate, value, page):
        record, author = value
        signature = (record['title'], record['page_evidence']['body_hash'])
        if self.body_index.get(signature, task['url']) != task['url']:
            return 'excluded', 'duplicate_article_text'
        source = self.author(candidate)
        key = profile_key(source['url'])
        if key not in self.sources and key not in self.writers:
            if not author or any(s['id'] == source['id'] for s in [*self.sources.values(), *self.writers.values()]):
                return 'pending', 'public_writer_not_identified'
            self.writers[key] = {**source, 'feed': None, 'name': author, 'enabled': True,
                                 'publication_mode': 'standard', 'registered_at': self.now.isoformat(),
                                 'discovered_via': task['channel'], 'representative_url': task['url'],
                                 'groups': record['group_ids'], 'primary_family': primary_family(record['group_ids'], self.classifier)}
            self.new_writers.add(key)
        self.body_index[signature] = task['url']
        self.accepted[task['url']] = {**record, 'profile': key, 'first_seen_at': task['first_seen_at'],
                                      'discovery_channel': task['channel'], 'discovery_people': task['people']}
        if record['page_evidence']['result']=='reference':
            self.metrics['references_added'] += 1
            return 'reference','verified_reference'
        if task.get('revalidate'):
            self.reconfirmed.add(task['url'])
        else:
            self.added.append(task['url'])
        self.media_found[source['platform']] += 1
        self.group_found.update(record['group_ids'])
        archive = self.archives.setdefault(key, {'candidate': candidate, 'qualified': []})
        if len(archive['qualified']) < 20:
            archive['qualified'].append(task['url'])
        archive['next'] = min(archive.get('next', self.now.isoformat()), self.now.isoformat())
        if archive.get('feed') is None and source.get('feed'):
            archive['feed'] = source['feed']
        self.promote(key, archive)
        for ident in task['people']:
            row = self.history.get(ident, {}).get(task['channel'])
            if row is not None:
                row['accepted'] = row.get('accepted', 0) + 1
        for target, in_body in dict.fromkeys(page.links):
            if in_body:
                self.enqueue(target, channel='article-link')
        return 'published', 'verified'

    def review(self, limit, revisit):
        buckets = collections.defaultdict(list)
        for row in self.queue.values():
            if (row['status'] not in ('pending','closed') or row['url'] in self.blocked or already_handled(self.records.get(row['url']))
                    or (timestamp(row.get('next')) or self.now) > self.now or (row.get('attempts') and not revisit)
                    or excluded_source(self.author(row['candidate']), self.moderation)):
                continue
            buckets[(row['candidate']['platform'], bool(row.get('attempts')))].append(row)
        for rows in buckets.values():
            rows.sort(key=lambda r: (not r.get('revalidate'), not r['people'], r.get('attempts', 0), r['first_seen_at']))
        choices = [rows[i] for i in range(max(map(len, buckets.values()), default=0))
                   for rows in buckets.values() if i < len(rows)][:limit]

        def check(task):
            try:
                return inspect_entry(task, self.author(task['candidate']), self.classifier,
                                     self.fingerprint, self.network)
            except (OSError, ValueError) as exc:
                return 'error', error_name(exc), exc, None

        # Resolve the batch before changing author dictionaries shared with these workers.
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(check, choices))
        for task, (status, reason, value, page) in zip(choices, results):
            if status == 'error':
                self.errors[task['channel'] + ':' + reason] += 1
                if isinstance(value, Deferred):
                    continue
                status = 'excluded' if isinstance(value, RobotsDenied) or getattr(value, 'code', None) in {404, 410} else 'pending'
            if status in ('published','reference'):
                status, reason = self.accept(task, task['candidate'], value, page)
            if not task.get('attempts'):
                self.unchecked -= 1
            task.update(status=status, reason=reason, attempts=task.get('attempts', 0)+1, last=self.now.isoformat())
            if status == 'pending':
                task['next'] = (self.now + 7*DAY).isoformat()
                if task['attempts'] >= 3:
                    task['status'] = 'closed'
                    task['next'] = (self.now + 30*DAY).isoformat()
            self.metrics['checked'] += 1
        if choices:
            self.save()

    def set_budget(self, seconds):
        if isinstance(self.network, PublicNetwork):
            self.network.end = time.monotonic() + seconds

    def revalidate_prior_discoveries(self):
        affected = {url: row for url, row in self.accepted.items()
                    if row['page_evidence'].get('person_rule') != RULE_VERSION}
        if not affected:
            return
        for url in affected:
            del self.accepted[url]
            task = self.queue[url]
            task.update(status='pending', revalidate=True, attempts=0)
            self.unchecked += 1
            task.pop('next', None)
        for key, archive in self.archives.items():
            archive['qualified'] = [u for u in archive['qualified'] if u not in affected]
            writer = self.writers.get(key)
            if writer and len(archive['qualified']) < 2:
                writer.update(feed=None, continuously_collected=False)
                writer.pop('auto_class', None)

    def run(self):
        upgrade = self.state.get('rule_version') != RULE_VERSION
        if self.state.get('day') == self.now.date().isoformat() and not upgrade:
            return self.state.get('report', {})
        bootstrap = not self.state.get('day')
        if upgrade:
            self.revalidate_prior_discoveries()
        self.intake_limit = BOOTSTRAP_LIMIT if bootstrap else DAILY_INTAKE
        self.open_limit = BOOTSTRAP_LIMIT if bootstrap else OPEN_LIMIT
        for task in self.queue.values():
            if task['status'] != 'pending':
                continue
            first = timestamp(task.get('first_seen_at')) or self.now
            if task['url'] in self.blocked or excluded_source(self.author(task['candidate']), self.moderation):
                task.update(status='excluded', reason='withdrawn')
            elif already_handled(self.records.get(task['url'])):
                task.update(status='duplicate', reason='catalog_entry')
            elif task.get('attempts') and self.now - first >= 28*DAY:
                task.update(status='closed', reason='retry_window_exhausted')
        self.unchecked = sum(row['status'] == 'pending' and not row.get('attempts') for row in self.queue.values())
        self.roster.seed(self.taxonomy, self.config)
        self.set_budget(67)
        self.roster.refresh(self.config, self.network, self.errors)
        self.classifier.people = load_people(self.path.parent.parent, self.taxonomy, self.state)
        # Keep existing query cursors for roster identities and add people
        # without a group, plus taxonomy entries that a roster has yet to see.
        self.search_people = {}
        present = set()
        for ident, row in self.roster.people.items():
            target = self.classifier.people.identities[ident]
            if target in present:
                continue
            present.add(target)
            self.search_people[ident] = {**row, **self.classifier.people.people[target]}
        self.search_people.update({ident: row for ident, row in self.classifier.people.people.items()
                                   if ident not in present})
        self.save()
        backlog = self.unchecked >= self.open_limit
        # A draining initial backlog can admit a small daily person-search batch.
        # During an outage the prior run's lack of progress stops additional intake.
        draining = backlog and not upgrade and self.state.get('report', {}).get('checked', 0) >= 20
        if draining:
            self.open_limit = self.unchecked + 8
        if not backlog or draining:
            self.intake_limit = BOOTSTRAP_LIMIT if bootstrap else 4 if draining else DAILY_INTAKE // 2
            self.searches(bootstrap, draining=draining)
            self.visit_hatena_group()
        self.intake_limit = BOOTSTRAP_LIMIT if bootstrap else 8 if draining else DAILY_INTAKE
        self.set_budget(25)
        self.explore_archives(8 if bootstrap else 5)
        last = timestamp(self.state.get('last_recheck'))
        revisit = last is None or self.now - last >= 7*DAY
        self.set_budget(52)
        self.review(72 if bootstrap or upgrade else 32, revisit)
        self.set_budget(23)
        self.explore_archives(8 if bootstrap else 5)
        self.set_budget(28)
        self.review(30 if bootstrap else 12, False)
        for key, archive in self.archives.items():
            self.promote(key, archive)
        # An invalidated profile becomes eligible for rediscovery after its predecessor
        # loses all qualifying articles, including any retained by the normal collector.
        accepted_keys = {article['profile'] for article in self.accepted.values()}
        for key in set(self.writers) - accepted_keys:
            if key not in self.archives or not self.archives[key]['qualified']:
                del self.writers[key]
        if revisit:
            self.state['last_recheck'] = self.now.isoformat()
        checked = sum(any(channel.get('last_success') for channel in self.history.get(ident, {}).values())
                      for ident in self.search_people)
        statuses = collections.Counter(a['status'] for a in self.queue.values())
        active_people = len(self.search_people)
        group_coverage = collections.Counter(g for person in self.search_people.values() for g in person['memberships'])
        report = {**self.metrics, 'last_run': self.now.isoformat(), 'people': active_people,
                  'searched_people': checked, 'unsearched_people': active_people-checked,
                  'groups_in_taxonomy': len(self.roster.groups), 'groups_with_people': len(group_coverage),
                  'roster_coverage': dict(group_coverage), 'statuses_cumulative': dict(statuses),
                  'archives_pending': sum(archive.get('next', '') <= self.now.isoformat() for archive in self.archives.values()),
                  'articles_reconfirmed': len(self.reconfirmed),
                  'verified_person_writers': [{'name': row['name'], 'url': row['url'],
                                               'continuous': bool(row.get('continuously_collected'))}
                                              for row in self.writers.values()],
                  'person_articles_added': sum(bool(self.accepted[url]['discovery_people']) for url in self.added),
                  'archive_articles_added': sum(self.accepted[url]['discovery_channel'] in ('writer-archive', 'writer-feed') for url in self.added),
                  'article_examples': [self.accepted[url] for url in self.added[:15]],
                  'new_writer_profiles': [{'name': self.writers[k]['name'], 'url': self.writers[k]['url']}
                                          for k in sorted(self.new_writers)],
                  'new_writers': len(self.new_writers), 'errors': dict(self.errors),
                  'error_count': sum(self.errors.values()), 'search_channels': self.route_metrics,
                  'groups_found': dict(self.group_found), 'media_found': dict(self.media_found)}
        if any(self.route_metrics.get(channel, {}).get('requests') for channel in CHANNELS):
            self.state['last_success'] = self.now.isoformat()
        report['last_success'] = self.state.get('last_success')
        self.state.update(day=self.now.date().isoformat(), report=report, rule_version=RULE_VERSION)
        self.save()
        write(self.path.with_name(Path(REPORT).name), report)
        print('Person discovery: ' + json.dumps({k: v for k, v in report.items() if k not in
              {'article_examples', 'new_writer_profiles', 'roster_coverage', 'verified_person_writers'}}, ensure_ascii=False), flush=True)
        return report


def main():
    import os
    from autopublication import Classifier
    from autonomous import sources_for
    from feed import ROOT
    from publication import taxonomy_hash

    state = read(ROOT / STATE, {})
    taxonomy = read(ROOT / 'config/taxonomy.json', {})
    records = {canonical(a['url']): a for a in read(ROOT / 'state/articles.json', [])}
    sources = sources_for(ROOT, state)
    now = dt.datetime.now(dt.timezone.utc)
    discovery = Discovery(ROOT, records, sources, taxonomy, Classifier(taxonomy), taxonomy_hash(taxonomy),
                          now, read(ROOT / 'config/moderation.json', {}), PublicNetwork(seconds=175))
    report = discovery.run()
    step = os.environ.get('GITHUB_STEP_SUMMARY')
    if step:
        with Path(step).open('a', encoding='utf-8') as out:
            out.write('### 人物名からの発掘\n\n')
            for key, value in report.items():
                if isinstance(value, (str, int)) or key in ('errors', 'search_channels', 'statuses_cumulative'):
                    out.write(f'- {key} — {value}\n')


if __name__ == '__main__':
    main()
