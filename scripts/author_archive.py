"""Incrementally discover and verify historical articles for registered sources."""
import argparse
import collections
import datetime as dt
import json
import os
import re
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit

from archive_backfill import themes
from archive_catalog import CatalogIndex
from archive_person_focus import VERSION as FOCUS_VERSION, assess as person_assess, hint as person_hint
from archive_routes import NOTE_INDEX, NOTE_MAP, article_link, listing, medium, publisher_source, seeds, sitemap, source_label
from article_page import Page
from autonomous import sources_for
from autopublication import Classifier, timestamp
from catalog import owned, valid_date
from discover import excluded_source
from editorial import INFO, UTILITY_TITLE
from feed import ROOT, canonical, read, write
from network import Deferred, PublicNetwork, RobotsDenied, publisher
from people import load_people
from person_articles import entry_metadata, json_objects
from publication import taxonomy_hash
from work_catalog import WorkCatalog

GUIDE = re.compile(r'アクセス|会場への行き方|購入方法|予約方法|チケットの狙い方|当日の流れ')
DIARY = re.compile(r'^(?:\d{1,2}月\d{1,2}日[・：:、]|【日常】)')
PRESS_CREDIT = re.compile(
    r'(?m)^[（(]\s*(?:20\d{2}[/年])?\d{1,2}[/月]\d{1,2}日?[- 　]+\d{1,2}:\d{2}\s+'
    r'(?:スポーツ報知|日刊スポーツ|サンケイスポーツ|スポニチ(?:アネックス)?|デイリースポーツ|共同通信|時事通信)[）)]\s*$'
)


def news_reprint(body):
    credit = PRESS_CREDIT.search(body)
    if not credit:
        return False
    before = body[:credit.start()]
    intro, marker, story = before.partition('《')
    after = re.sub(r'(?m)^.*(?:Simplog|ブログ)を見る\s*$', '', body[credit.end():]).strip()
    return bool(marker and len(intro.strip()) < 110 and len(story.strip()) > 120 and not after)


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sources (
  id TEXT PRIMARY KEY, medium TEXT, started TEXT, last TEXT, last_success TEXT,
  next TEXT NOT NULL, status TEXT NOT NULL, failures INTEGER DEFAULT 0, error TEXT,
  oldest_date TEXT, oldest_url TEXT, successes INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0,
  cycle_ok INTEGER DEFAULT 0, cycle_errors INTEGER DEFAULT 0, limited INTEGER DEFAULT 0,
  duplicates INTEGER DEFAULT 0, catalog_published INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS pages (
  author TEXT, url TEXT, position INTEGER NOT NULL, visited INTEGER NOT NULL DEFAULT 0,
  retry_at TEXT NOT NULL DEFAULT '', failures INTEGER DEFAULT 0,
  PRIMARY KEY (author, url)
);
CREATE TABLE IF NOT EXISTS articles (
  id INTEGER PRIMARY KEY, url TEXT NOT NULL UNIQUE, author TEXT NOT NULL, title TEXT,
  published TEXT, found TEXT NOT NULL, admitted TEXT, checked TEXT,
  stage TEXT NOT NULL DEFAULT 'staged', attempts INTEGER NOT NULL DEFAULT 0,
  next TEXT NOT NULL DEFAULT '', reason TEXT, payload TEXT
);
CREATE INDEX IF NOT EXISTS sources_due ON sources(next, id);
CREATE INDEX IF NOT EXISTS pages_todo ON pages(author, visited, position);
CREATE INDEX IF NOT EXISTS articles_stage ON articles(stage, next, author, id);
CREATE INDEX IF NOT EXISTS articles_author ON articles(author, stage);
CREATE INDEX IF NOT EXISTS articles_admitted ON articles(admitted);
CREATE INDEX IF NOT EXISTS articles_checked ON articles(checked);
CREATE TABLE IF NOT EXISTS outcomes (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, stage TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE VIEW IF NOT EXISTS author_archive_progress AS
SELECT s.*, (SELECT url FROM pages p WHERE p.author=s.id AND p.visited=0 ORDER BY p.position LIMIT 1) AS cursor_url,
       coalesce(a.discovered,0) AS discovered, coalesce(a.reviewed,0) AS reviewed,
       coalesce(a.approved,0) AS approved, coalesce(a.pending,0) AS pending,
       coalesce(a.failed,0) AS article_failures
FROM sources s LEFT JOIN (
  SELECT author, count(admitted) AS discovered, count(checked) AS reviewed,
         sum(stage='published') AS approved, sum(stage='pending') AS pending, sum(stage='retry') AS failed
  FROM articles GROUP BY author
) a ON a.author=s.id;
"""


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def offset(now, *, days=0, hours=0):
    return (now + dt.timedelta(days=days, hours=hours)).isoformat()


def retry_after(error, now, attempts):
    fallback = now + dt.timedelta(hours=min(24 * 14, 6 * 2 ** min(attempts - 1, 6)))
    if isinstance(error, HTTPError):
        from email.utils import parsedate_to_datetime
        value = (error.headers or {}).get('Retry-After')
        if value:
            try:
                return max(fallback, now + dt.timedelta(seconds=max(0, int(value)))).isoformat()
            except (ValueError, OverflowError):
                try:
                    return max(fallback, parsedate_to_datetime(value)).isoformat()
                except (TypeError, ValueError, OverflowError):
                    pass
    return fallback.isoformat()


def failure_text(exc):
    if isinstance(exc, HTTPError):
        return f'HTTP {exc.code}'
    return str(exc).replace('\n', ' ')[:140]


def priority(source, progress, stats, group_counts, now):
    registered = timestamp(source.get('registered_at') or source.get('verified_at'))
    new = bool(registered and (now - registered).days < 14)
    counts = stats.get(source['id'], {})
    published = counts.get('published', 0)
    total = sum(v for k, v in counts.items() if not k.startswith(('group:', 'archive_', 'person:', 'person_')))
    groups = source.get('groups') or [k[6:] for k in counts if k.startswith('group:')]
    rarity = min((group_counts[g] for g in groups), default=100)
    person_count = counts.get('person_published', 0)
    candidates = counts.get('person_candidates', 0)
    person_rarity = min((group_counts.get(key, 0) for key in counts if key.startswith('person:')), default=100)
    # After due waiting turns, resume an older writer before a newer batch can
    # monopolize slots. The launch group still starts with untouched sources.
    overdue = (now - (timestamp(progress['next']) or now)).days
    return (overdue < 14, -overdue if overdue >= 14 else 0,
            bool(progress['started']), rarity >= 40, published > 3,
            not bool(person_count), -min(person_count, 10), -min(candidates, 15), person_rarity,
            not new, min(published, 25), -(published + 1) / (total + 4), rarity,
            progress['last'] or '', source['id'])


def publication_conflict(title, evidence):
    """The A/B result needs corroboration when the page looks like mixed content."""
    ed = evidence['editorial']
    groups = evidence['classification'].get('group_ids', [])
    people = evidence['classification'].get('person_ids', [])
    first_person = ed.get('own_analysis_count', 0)
    if not groups and not people and evidence.get('legacy_reason') == 'insufficient_context':
        return 'archive_subject_needs_confirmation'
    if DIARY.search(title):
        return 'archive_mixed_diary_needs_confirmation'
    if (UTILITY_TITLE.search(title) or len(GUIDE.findall(title)) >= 2) and ed.get('utility_count', 0) >= 2:
        return 'archive_guide_needs_confirmation'
    if (INFO.search(title) or re.search(r'発表|公開|開始|始動|出演[！？!]?', title)) and (
            ed.get('information_count', 0) >= 2 and not first_person
            and ed.get('observation_count', 0) < 2):
        return 'archive_information_mix_needs_confirmation'
    return None


def verify(task, source, network, classifier, fingerprint, now, *, works=None):
    raw, _ = network.get(task['url'])
    page = Page(task['url'], raw, exclude_quotations=True)
    title, author, body, published, tags, _ = entry_metadata(page, raw, task['title'] or '')
    canonical_url = page.metadata.get('canonical') or page.metadata.get('og:url')
    # A canonical mismatch is recorded as a redirect, not passed along as
    # evidence for a different URL. The owned canonical URL can be queued.
    if canonical_url and canonical(canonical_url) != task['url']:
        target = canonical(canonical_url)
        if article_link(target, source):
            return 'redirect', 'canonical_alias', None, target
        raise ValueError('canonical article mismatch outside source')
    if not canonical_url and not owned(task['url'], source):
        raise ValueError('original article URL unverified')
    if publisher_source(source):
        expected = {source_label(source['name']), *(source_label(a) for a in source.get('archive_bylines', []))}
        attributed = any(row.get('author') for schema in page.structured for row in json_objects(schema)
                         if 'Article' in str(row.get('@type')) or 'BlogPosting' in str(row.get('@type')))
        if not author or not (attributed or page.metadata.get('author') or page.metadata.get('article:author')):
            raise ValueError('publisher byline unavailable')
        if source_label(author) not in expected:
            return 'excluded', 'publisher_byline_mismatch', None, None
    if source.get('blog_name') and title.endswith(' - ' + source['blog_name']):
        title = title.removesuffix(' - ' + source['blog_name'])
    if not title or not body or not valid_date(published):
        raise ValueError('original title, publication date or public body unavailable')
    if timestamp(published) >= now - dt.timedelta(days=3):
        return 'recent', 'outside_archive_window', None, None
    if news_reprint(body):
        return 'excluded', 'dated_news_reprint_without_independent_text', None, None
    scope = works.archive_subjects(title, body, classifier.subjects(title)) if works else set()
    evidence = classifier.assess(title, body, tags, source.get('groups', ()),
                                 origin='page', truncated=not page.available, archive_subjects=scope)
    evidence['taxonomy_hash'] = fingerprint
    evidence['classification']['topic_ids'] = themes(title)
    focus = person_assess(classifier, title, body, tags, evidence)
    evidence['person_focus'] = focus
    evidence['classification']['person_ids'] = focus['person_ids']
    evidence['classification']['topic_ids'] = sorted(set(evidence['classification']['topic_ids']) | set(focus['topic_ids']))
    if focus['label'] == 'A' and not evidence['classification']['group_ids']:
        memberships = [set(classifier.people.people[i]['memberships']) & classifier.groups.keys()
                       for i in focus['person_ids']]
        if memberships and all(len(g) == 1 for g in memberships):
            groups = sorted(set().union(*memberships))
            evidence['classification']['group_ids'] = groups
            evidence['classification']['category_ids'] = sorted({classifier.groups[g] for g in groups})
    result, reason = evidence['result'], evidence['reason']
    record = {'url': task['url'], 'author_id': source['id'], 'title': title, 'origin': 'author-archive',
              'published_at': published, 'first_seen_at': task['found'], 'page_evidence': evidence}
    if publisher_source(source):
        record.update(byline=author, publisher=source.get('publisher') or urlsplit(task['url']).hostname)
    if not page.available:
        raise ValueError('full public body unavailable')
    if result == 'published':
        conflict = publication_conflict(title, evidence)
        if not conflict and focus['label'] == 'B':
            conflict = 'archive_person_focus_needs_confirmation'
        if source.get('publication_mode') == 'manual' and not source.get('auto_class'):
            conflict = 'explicit_manual_source'
        if conflict:
            result, reason = 'pending', conflict
            record['archive_review_reason'] = conflict
    if result == 'pending':
        # Keep uncertain relevant articles for an editor. An unconfirmed subject
        # remains recoverable, without automatically consuming a review slot.
        classification = evidence['classification']
        if (evidence['editorial']['relevance'] != 'related' and
                not any(classification.get(k) for k in ('group_ids', 'person_ids'))):
            return 'uncertain', reason, None, None
        record['archive_review_required'] = True
    return result, reason, record, None


class Archive:
    def __init__(self, root, path, cfg, *, now=None, network=None, source_ids=()):
        self.root = root
        self.now = now or dt.datetime.now(dt.timezone.utc)
        self.stamp = self.now.isoformat()
        self.cfg = cfg
        self.network = network or PublicNetwork(seconds=cfg['seconds_per_phase'], interval=cfg['request_interval'])
        self.index = CatalogIndex(root)
        moderation = read(root / 'config/moderation.json', {})
        self.sources = {s['id']: s for s in sources_for(root) if s.get('enabled')
                        and s.get('archive_enabled', True) and not excluded_source(s, moderation)
                        and urlsplit(s['url']).scheme == 'https'}
        self.selected = set(source_ids)
        self.protected = {canonical(u) for key in ('blocked_urls', 'articles') for u in moderation.get(key, [])}
        self.protected.update(canonical(r['url']) for r in read(root / 'config/manual_articles.json', []))
        self.protected.update(canonical(u) for u in read(root / 'config/editorial-review.json', {}))
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        columns = {row['name'] for row in self.db.execute('PRAGMA table_info(pages)')}
        if 'retry_at' not in columns:
            # Older experimental checkpoints contain the same frontier.
            self.db.execute("ALTER TABLE pages ADD COLUMN retry_at TEXT NOT NULL DEFAULT ''")
            self.db.execute("ALTER TABLE pages ADD COLUMN failures INTEGER DEFAULT 0")
        columns = {row['name'] for row in self.db.execute('PRAGMA table_info(sources)')}
        if 'catalog_published' not in columns:
            self.db.execute("ALTER TABLE sources ADD COLUMN catalog_published INTEGER DEFAULT 0")
        with self.db:
            if self.get('generation') is None:
                self.set('generation', str(uuid.uuid4()))
            self.db.execute('CREATE TEMP TABLE IF NOT EXISTS active (id TEXT PRIMARY KEY)')
            self.db.executemany('INSERT INTO active VALUES (?)', ((s,) for s in self.sources))
            self.db.execute('CREATE TEMP TABLE IF NOT EXISTS selected (id TEXT PRIMARY KEY)')
            self.db.executemany('INSERT INTO selected VALUES (?)',
                                ((s,) for s in (self.selected or self.sources) if s in self.sources))
            self.db.executemany(
                "INSERT OR IGNORE INTO sources (id,medium,next,status) VALUES (?,?,?,'unstarted')",
                ((s, medium(source), self.stamp) for s, source in self.sources.items())
            )
            imported = read(root / 'state/archive-import.json', {})
            ack = imported.get('cursor', 0) if imported.get('generation') == self.get('generation') else 0
            self.db.execute('DELETE FROM outcomes WHERE seq <= ?', (ack,))
            self.db.executemany(
                'UPDATE sources SET catalog_published=? WHERE id=? AND catalog_published<>?',
                ((count, ident, count) for ident in self.sources
                 for count in (self.index.stats.get(ident, {}).get('archive_published', 0),)))
        self.counters = collections.Counter()
        self.touched = set()
        self.groups = collections.Counter()
        for counts in self.index.stats.values():
            for key, value in counts.items():
                if key.startswith('group:'):
                    self.groups[key[6:]] += value
        self.person_counts = collections.Counter()
        for counts in self.index.stats.values():
            for key, value in counts.items():
                if key.startswith('person:'):
                    self.person_counts[key[7:]] += value
                    self.groups[key] += value
        tax = read(self.root / 'config/taxonomy.json', {})
        self.classifier = Classifier(tax, load_people(self.root, tax))
        self.works = WorkCatalog(read(self.root / 'config/works.json', []), tax)
        self.work_fingerprint = taxonomy_hash({'songs': self.works.rows})
        self.fingerprint = taxonomy_hash(tax)
        cols = {r['name'] for r in self.db.execute('PRAGMA table_info(articles)')}
        with self.db:
            for name, typ in [('person_hint', 'INTEGER'), ('person_focus', 'TEXT'),
                              ('central_checked', 'TEXT'), ('central_next', 'TEXT'), ('work_hint', 'INTEGER')]:
                if name not in cols:
                    self.db.execute(f'ALTER TABLE articles ADD COLUMN {name} {typ}')
            self.db.execute('CREATE INDEX IF NOT EXISTS archive_person_hint ON articles(stage, person_hint, id)')
        # Compact AI spot-review history is bound to the machine body hash;
        # it never changes the general editorial result or administrator hold.
        with self.db:
            for url, audit in cfg.get('person_focus_audits', {}).items():
                row = self.db.execute('SELECT person_focus FROM articles WHERE url=?',(url,)).fetchone()
                if row and row['person_focus']:
                    focus = json.loads(row['person_focus'])
                    if focus.get('full_public_body_hash') == audit.get('machine_body_hash') and not focus.get('ai_audit'):
                        focus['ai_audit'] = {k:audit[k] for k in ('label','reason','checked_at','scope')}
                        self.db.execute('UPDATE articles SET person_focus=? WHERE url=?',(encoded(focus),url))
        self.pending = len(read(root / 'state/review.json', [])) + self.scalar(
            "SELECT count(*) FROM outcomes WHERE stage='pending'")
        self.pending_budget = self.pressure()
        self.initial_pending = self.pending

    def scalar(self, query, values=()):
        return self.db.execute(query, values).fetchone()[0]

    def get(self, key, default=None):
        row = self.db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        return row[0] if row else default

    def set(self, key, value):
        self.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (key, str(value)))

    def pressure(self):
        soft, hard = self.cfg['pending_soft_limit'], self.cfg['pending_hard_limit']
        previous = int(self.get('last_pending', self.pending))
        passed = int(self.get('last_auto', 0))
        total = int(self.get('last_reviewed', 0))
        if self.pending >= hard:
            return 0
        limit = self.cfg['pending_per_run']
        if self.pending >= soft or (self.pending > previous + limit and passed * 3 < total):
            limit = min(limit, 2)
        return min(limit, hard - self.pending)

    def enqueue(self, ident, rows):
        duplicates = 0
        for row in rows:
            url = row['url']
            if url in self.index or url in self.protected:
                duplicates += 1
                continue
            dated = row.get('published_at')
            score, _ = person_hint(self.classifier, row.get('title'), row.get('description'),
                                   row.get('tags', ()), self.person_counts)
            work = self.work_hint(ident, row.get('title'))
            seen = self.db.execute(
                'INSERT OR IGNORE INTO articles (url,author,title,published,found,person_hint,work_hint) VALUES (?,?,?,?,?,?,?)',
                (url, ident, row.get('title'), dated, self.stamp, score, work)).rowcount
            if seen:
                self.counters['new_urls_staged'] += 1
            else:
                duplicates += 1
                if row.get('title'):
                    self.db.execute("UPDATE articles SET title=coalesce(title,?),person_hint=max(coalesce(person_hint,0),?),work_hint=max(coalesce(work_hint,0),?) WHERE url=? AND stage IN ('staged','queued','retry')",
                                    (row['title'], score, work, url))
            if dated:
                self.oldest(ident, dated, url)
        if duplicates:
            self.db.execute('UPDATE sources SET duplicates=duplicates+? WHERE id=?', (duplicates, ident))
            self.counters['duplicates'] += duplicates

    def oldest(self, ident, date, url):
        self.db.execute('UPDATE sources SET oldest_date=?,oldest_url=? WHERE id=? '
                        'AND (oldest_date IS NULL OR oldest_date>?)', (date, url, ident, date))

    def append_pages(self, ident, urls):
        position = self.scalar('SELECT coalesce(max(position),0) FROM pages WHERE author=?', (ident,))
        self.db.executemany('INSERT OR IGNORE INTO pages (author,url,position) VALUES (?,?,?)',
                            ((ident, url, position + i) for i, url in enumerate(urls, 1)))

    def start_source(self, row):
        ident = row['id']
        with self.db:
            if row['status'] in ('unstarted', 'complete', 'limited') or not self.scalar(
                    'SELECT count(*) FROM pages WHERE author=?', (ident,)):
                self.db.execute('DELETE FROM pages WHERE author=?', (ident,))
                self.append_pages(ident, seeds(self.sources[ident]))
                self.db.execute('UPDATE sources SET cycle_ok=0,cycle_errors=0,limited=0 WHERE id=?', (ident,))
            self.db.execute("UPDATE sources SET started=coalesce(started,?),status='active' WHERE id=?",
                            (self.stamp, ident))

    def save_page(self, ident, page_url, result, error):
        with self.db:
            if isinstance(error, Deferred):
                self.counters['listing_deferred'] += 1
                return
            self.counters['listing_attempts'] += 1
            if error:
                tries = self.scalar('SELECT failures FROM sources WHERE id=?', (ident,)) + 1
                route_tries = 1 + self.scalar('SELECT failures FROM pages WHERE author=? AND url=?',
                                              (ident, page_url))
                terminal_route = isinstance(error, RobotsDenied) or (
                    isinstance(error, HTTPError) and error.code in {401, 403, 404, 410}) or (
                    isinstance(error, ValueError) and route_tries >= 3)
                host_cooldown = isinstance(error, HTTPError) and error.code in {429, 503}
                again = retry_after(error, self.now, route_tries)
                self.db.execute(
                    "UPDATE sources SET attempts=attempts+1,failures=?,error=?,last=?,next=?,status=? WHERE id=?",
                    (tries, failure_text(error), self.stamp,
                     again if host_cooldown else self.stamp, 'unavailable' if host_cooldown else 'active', ident))
                self.db.execute('UPDATE pages SET visited=?,retry_at=?,failures=? WHERE author=? AND url=?',
                                (terminal_route, again, route_tries, ident, page_url))
                if terminal_route:
                    self.db.execute('UPDATE sources SET cycle_errors=cycle_errors+1 WHERE id=?', (ident,))
            else:
                items, more, limited = result
                self.enqueue(ident, items)
                self.append_pages(ident, more)
                self.db.execute('UPDATE pages SET visited=1 WHERE author=? AND url=?', (ident, page_url))
                self.db.execute("UPDATE sources SET last=?,last_success=?,next=?,successes=successes+1,attempts=attempts+1,"
                                "cycle_ok=cycle_ok+1,limited=max(limited,?),failures=0,error=NULL WHERE id=?",
                                (self.stamp, self.stamp, self.stamp, limited, ident))
                self.counters['listing_successes'] += 1
            earliest = self.scalar('SELECT min(retry_at) FROM pages WHERE author=? AND visited=0', (ident,))
            if earliest is not None and earliest > self.stamp and not (
                    isinstance(error, HTTPError) and error.code in {429, 503}):
                self.db.execute('UPDATE sources SET next=? WHERE id=?', (earliest, ident))
            if earliest is None:
                row = self.db.execute('SELECT * FROM sources WHERE id=?', (ident,)).fetchone()
                status = ('unavailable' if not row['cycle_ok'] else
                          'limited' if row['limited'] or (row['cycle_errors'] and not self.scalar(
                              'SELECT count(*) FROM articles WHERE author=?', (ident,))) else 'complete')
                self.db.execute('UPDATE sources SET status=?,next=? WHERE id=?',
                                (status, offset(self.now, days=self.cfg['refresh_days'] if status != 'unavailable' else 14), ident))

    def scan(self, pool, limit):
        due = list(self.db.execute('SELECT s.* FROM sources s JOIN selected a USING(id) WHERE s.next<=?',
                                   (self.stamp,)))
        for ident, n in self.db.execute("SELECT author,count(*) FROM articles WHERE person_hint>0 AND stage IN ('staged','queued','retry') GROUP BY author"):
            self.index.stats.setdefault(ident,{})['person_candidates'] = n
        due.sort(key=lambda p: priority(self.sources[p['id']], p, self.index.stats, self.groups, self.now))
        # Reserve some slots for continuing cursors and some for new writers.
        ongoing = [p for p in due if p['status'] == 'active']
        others = [p for p in due if p['status'] != 'active']
        chosen = []
        hosts = collections.Counter()

        def select(rows, ceiling, force=False):
            for row in rows:
                if len(chosen) >= ceiling:
                    break
                host = publisher(urlsplit(self.sources[row['id']]['url']).hostname)
                if row not in chosen and (force or hosts[host] < max(1, limit // 4)):
                    chosen.append(row)
                    hosts[host] += 1

        select(ongoing, limit // 3)
        select(others, limit)
        select(due, limit)
        select(due, limit, force=True)
        for row in chosen:
            self.start_source(row)
        self.counters['sources_selected'] = len(chosen)
        touched = set()
        for _ in range(self.cfg['pages_per_source']):
            tasks = []
            for row in chosen:
                ident = row['id']
                page = self.db.execute(
                    'SELECT p.url FROM pages p JOIN sources s ON s.id=p.author '
                    "WHERE s.id=? AND s.status='active' AND s.next<=? AND p.visited=0 AND p.retry_at<=? "
                    "ORDER BY p.position LIMIT 1", (ident, self.stamp, self.stamp)).fetchone()
                if page:
                    tasks.append((ident, page['url']))

            def download(task):
                ident, url = task
                try:
                    return listing(self.sources[ident], url, self.network), None
                except (OSError, ValueError) as exc:
                    return None, exc

            for (ident, url), (result, error) in zip(tasks, pool.map(download, tasks)):
                self.save_page(ident, url, result, error)
                if not isinstance(error, Deferred):
                    touched.add(ident)
        self.counters['sources_attempted'] = len(touched)
        self.touched.update(touched)

    def scan_note_sitemap(self):
        if self.selected or self.get('note_due', '') > self.stamp:
            return
        authors = {urlsplit(s['url']).path.strip('/').casefold(): ident for ident, s in self.sources.items()
                   if medium(s) == 'note' and urlsplit(s['url']).hostname == 'note.com'}
        if not authors:
            return
        remaining = json.loads(self.get('note_maps', '[]'))
        try:
            if not remaining:
                raw, _ = self.network.get(NOTE_INDEX)
                kind, rows = sitemap(raw)
                remaining = [u for u, _ in rows if NOTE_MAP.fullmatch(u)]
                if kind != 'sitemapindex' or not remaining:
                    raise ValueError('note sitemap index has no article maps')
                with self.db:
                    self.set('note_maps', encoded(remaining))
            raw, _ = self.network.get(remaining[0])
            kind, rows = sitemap(raw)
            if kind != 'urlset':
                raise ValueError('note article sitemap is not a URL list')
        except Deferred:
            return
        except (OSError, ValueError) as exc:
            with self.db:
                failures = int(self.get('note_failures', 0)) + 1
                self.set('note_failures', failures)
                self.set('note_error', failure_text(exc))
                self.set('note_due', retry_after(exc, self.now, failures))
            return
        grouped = collections.defaultdict(list)
        for url, _ in rows:
            parts = urlsplit(url)
            ident = authors.get(parts.path.split('/')[1].casefold()) if parts.hostname == 'note.com' else None
            if ident and article_link(url, self.sources[ident]):
                # Sitemap lastmod is not the original publication date.
                grouped[ident].append({'url': url})
        with self.db:
            for ident, matched in grouped.items():
                self.enqueue(ident, matched)
            self.set('note_maps', encoded(remaining[1:]))
            self.set('note_failures', 0)
            self.set('note_error', '')
            self.set('note_last_success', self.stamp)
            if len(remaining) == 1:
                self.set('note_due', offset(self.now, days=self.cfg['note_sitemap_refresh_days']))
        self.touched.update(grouped)
        self.counters['note_sitemap_sources'] = len(grouped)
        self.counters['note_sitemap_owned_urls'] = sum(map(len, grouped.values()))

    def work_hint(self, ident, title):
        source_groups = self.sources.get(ident, {}).get('groups', ())
        return int(bool(title and self.works.title_candidates(title, source_groups)))

    def refresh_hints(self):
        # One-time migration of the existing frontier, never reads article bodies.
        rows = self.db.execute("SELECT id,title FROM articles WHERE person_hint IS NULL AND stage IN ('staged','queued','retry')").fetchall()
        with self.db:
            self.db.executemany('UPDATE articles SET person_hint=? WHERE id=?',
                ((person_hint(self.classifier, r['title'], rarity=self.person_counts)[0], r['id']) for r in rows))
            work_rows = self.db.execute("""
                SELECT id,author,title FROM articles
                WHERE stage IN ('staged','queued','retry') AND (work_hint IS NULL OR ?)
                """, (self.get('work_fingerprint') != self.work_fingerprint,)).fetchall()
            self.db.executemany('UPDATE articles SET work_hint=? WHERE id=?',
                ((self.work_hint(row['author'], row['title']), row['id']) for row in work_rows))
            self.set('work_fingerprint', self.work_fingerprint)

    def staged_selection(self, room):
        choices = []
        chosen = set()
        for field in ('work_hint', 'person_hint', None):
            slots = room
            if field == 'work_hint':
                slots = room//4
            elif field == 'person_hint':
                slots = room - room//4 - len(choices)
            sql = """
                SELECT id FROM (
                  SELECT a.id, a.person_hint, row_number() OVER
                    (PARTITION BY a.author ORDER BY a.person_hint DESC,a.id) AS rank
                  FROM articles a JOIN selected s ON s.id=a.author
                  WHERE a.stage='staged' AND (?=0 OR a.person_hint>0)
                ) ORDER BY rank, person_hint DESC,id LIMIT ?
            """
            if field is None:
                sql = sql.replace('a.person_hint DESC,a.id', 'a.id').replace('rank, person_hint DESC,id','rank,id')
            else:
                sql = sql.replace('person_hint', field)
            for row in self.db.execute(sql, (int(field is not None), slots)):
                if row['id'] not in chosen and len(choices) < room:
                    choices.append(row['id'])
                    chosen.add(row['id'])
        return choices

    def admit(self):
        count = self.scalar('SELECT count(*) FROM articles WHERE admitted>=?', (self.stamp[:10],))
        waiting = self.scalar("SELECT count(*) FROM articles WHERE stage='queued'")
        room = max(0, min(self.cfg['daily_candidates'] // 4, self.cfg['daily_candidates'] - count,
                          self.cfg['review_queue_limit'] - waiting))
        if self.initial_pending >= self.cfg['pending_soft_limit']:
            room = min(room, self.cfg['reviews_per_run'] // (4 if self.pending_budget == 0 else 2))
        with self.db:
            ids = self.staged_selection(room)
            self.db.executemany("UPDATE articles SET stage='queued',admitted=? WHERE id=?",
                                ((self.stamp, ident) for ident in ids))
            self.counters['discovered'] = len(ids)
            self.counters['metadata_person_candidates'] = sum(
                self.scalar('SELECT person_hint FROM articles WHERE id=?',(i,)) > 0 for i in ids)
            self.counters['metadata_work_candidates'] = sum(
                self.scalar('SELECT work_hint FROM articles WHERE id=?', (i,)) == 1 for i in ids)


    def finish_review(self, task, answer, error):
        with self.db:
            if isinstance(error, Deferred):
                return
            ident, url = task['author'], task['url']
            if error:
                self.db.execute("UPDATE articles SET stage='retry', attempts=attempts+1,next=?,reason=? WHERE id=?",
                                (retry_after(error, self.now, task['attempts'] + 1), failure_text(error), task['id']))
                self.counters['unavailable'] += 1
                return
            stage, reason, record, redirect = answer
            if redirect:
                self.enqueue(ident, [{'url': redirect}])
            if record:
                self.oldest(ident, record['published_at'], url)
                self.db.execute('UPDATE articles SET title=?,published=? WHERE id=?',
                                (record['title'], record['published_at'], task['id']))
            ev = (record or {}).get('page_evidence', {})
            digest = ev.get('body_hash')
            if stage == 'published' and digest and ev.get('body_length', 0) >= 120:
                same = self.scalar("SELECT count(*) FROM articles WHERE author=? AND id<>? AND stage='published' AND json_extract(person_focus,'$.body_hash')=?",
                                   (ident, task['id'], digest))
                if same or self.index.has_body(ident, digest):
                    stage, reason = 'duplicate', 'same_author_identical_public_body'
                    self.counters['body_duplicates'] += 1
            self.counters['reviewed'] += stage not in {'duplicate', 'redirect'}
            self.counters[stage] += 1
            if stage == 'pending' and self.pending_budget <= 0:
                stage = 'deferred_pending'
                self.counters['pending'] -= 1
                self.counters['deferred_pending'] += 1
            focus = (record or {}).get('page_evidence', {}).get('person_focus')
            if focus:
                self.counters['person_' + focus['label']] += 1
                self.db.execute('UPDATE articles SET person_focus=? WHERE id=?', (encoded(focus), task['id']))
                if stage == 'published' and focus['label'] == 'A':
                    self.counters['person_auto_approved'] += 1
            payload = encoded(record) if record else None
            self.db.execute('UPDATE articles SET stage=?,checked=?,attempts=attempts+1,reason=?,payload=? WHERE id=?',
                            (stage, self.stamp, reason, payload if stage == 'deferred_pending' else None, task['id']))
            if stage in {'published', 'reference', 'pending'}:
                self.db.execute('INSERT INTO outcomes (stage,payload) VALUES (?,?)', (stage, payload))
                if stage == 'pending':
                    self.pending_budget -= 1
                    self.pending += 1

    def review_central(self, pool, limit):
        """Recheck a small, unmoderated slice of the existing manual queue once
        under the new focus rule. Never override human/manual-source holds."""
        candidates = []
        for a in read(self.root/'state/review.json', []):
            if (a.get('origin') != 'author-archive' or a.get('status') != 'pending'
                    or a.get('decision', {}).get('method') != 'automatic'
                    or a['url'] in self.protected or a['author_id'] not in self.sources
                    or (self.selected and a['author_id'] not in self.selected)):
                continue
            source = self.sources[a['author_id']]
            if source.get('publication_mode') == 'manual' and not source.get('auto_class'):
                continue
            ev = a.get('page_evidence', {})
            if ev.get('person_focus', {}).get('version') == FOCUS_VERSION:
                continue
            score, ids = person_hint(self.classifier, a.get('title'), rarity=self.person_counts)
            ids = set(ids) | set(ev.get('classification', {}).get('person_ids', ()))
            if not ids:
                continue
            key = encoded([FOCUS_VERSION, a['title'], ev.get('body_hash'), a.get('reason')])
            old = self.db.execute('SELECT central_checked,central_next FROM articles WHERE url=?',
                                  (a['url'],)).fetchone()
            if old and (old['central_checked'] == key or (old['central_next'] or '') > self.stamp):
                continue
            candidates.append((min(self.person_counts[i] for i in ids), -score, a['url'], a, key))
        candidates.sort(key=lambda row: row[:3])
        self.counters['central_person_candidates'] = len(candidates)

        def check(item):
            _, _, url, a, key = item
            task = {'url': url, 'title': a['title'], 'found': a.get('first_seen_at', self.stamp)}
            try:
                return verify(task, self.sources[a['author_id']], self.network, self.classifier,
                              self.fingerprint, self.now, works=self.works), None
            except (OSError, ValueError) as exc:
                return None, exc

        taken = 0
        batch = candidates[:limit]
        for (_, _, url, a, key), (answer, error) in zip(batch, pool.map(check, batch)):
            if isinstance(error, Deferred):
                continue
            taken += 1
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO articles(url,author,title,published,found,stage) VALUES (?,?,?,?,?,'pending')",
                                (url,a['author_id'],a['title'],a.get('published_at'),self.stamp))
                if error:
                    self.db.execute('UPDATE articles SET central_next=? WHERE url=?',
                                    (retry_after(error,self.now,3),url))
                    self.counters['central_unavailable'] += 1
                    continue
                stage, reason, record, _ = answer
                focus = (record or {}).get('page_evidence', {}).get('person_focus', {})
                self.db.execute('UPDATE articles SET central_checked=?,central_next=NULL,person_focus=coalesce(?,person_focus) WHERE url=?',
                                (key,encoded(focus) if focus else None,url))
                self.counters['central_reviewed'] += 1
                if focus:
                    self.counters['central_person_' + focus['label']] += 1
                if stage == 'published' and focus.get('label') == 'A' and record['title'] == a['title']:
                    record['pending_upgrade'] = {'body_hash': a.get('page_evidence', {}).get('body_hash'),
                                                 'reason': a.get('reason')}
                    self.db.execute('INSERT INTO outcomes(stage,payload) VALUES (?,?)',
                                    ('pending_upgrade',encoded(record)))
                    self.db.execute("UPDATE articles SET stage='published',reason=?,checked=? WHERE url=?",
                                    (reason,self.stamp,url))
                    self.counters['central_person_auto_approved'] += 1
        return taken

    def review(self, pool):
        # Retry debt gets a reserved share. New URLs still receive review even
        # when a publisher's formerly available pages fail for weeks.
        limit = self.cfg['reviews_per_run']
        if not limit:
            return
        if self.pending_budget == 0:
            limit = max(1, limit // 2)
        limit -= self.review_central(pool, min(8, limit//5))
        if limit <= 0:
            return
        with self.db:
            if self.pending_budget:
                deferred = list(self.db.execute(
                    "SELECT a.id,a.payload FROM articles a JOIN selected s ON s.id=a.author "
                    "WHERE stage='deferred_pending' ORDER BY a.id LIMIT ?", (self.pending_budget,)))
                for item in deferred:
                    self.db.execute('INSERT INTO outcomes (stage,payload) VALUES (?,?)', ('pending', item['payload']))
                    self.db.execute("UPDATE articles SET stage='pending',payload=NULL WHERE id=?", (item['id'],))
                    self.pending += 1
                    self.pending_budget -= 1
                    self.counters['pending'] += 1
        def due(stage, slots):
            # Keep a general share even when person and work queues are both full.
            rows = list(self.db.execute("""
                SELECT * FROM (
                    SELECT a.*, row_number() OVER (PARTITION BY a.author ORDER BY a.next,a.id) AS rank
                    FROM articles a JOIN selected s ON s.id=a.author WHERE stage=? AND next<=?
                ) ORDER BY rank,next,id LIMIT ?
                """, (stage, self.stamp, slots)))
            focused_sql = """
                SELECT * FROM (
                    SELECT a.*, row_number() OVER (PARTITION BY a.author ORDER BY a.person_hint DESC,a.next,a.id) AS rank
                    FROM articles a JOIN selected s ON s.id=a.author WHERE stage=? AND next<=? AND person_hint>0
                ) ORDER BY rank, person_hint DESC,next,id LIMIT ?
                """
            works = self.db.execute(focused_sql.replace('person_hint', 'work_hint'),
                                    (stage, self.stamp, slots//4)).fetchall()
            people = self.db.execute(focused_sql, (stage, self.stamp, slots - slots//4 - len(works)))
            selected = list({row['id']: row for row in (*works, *people, *rows)}.values())
            return selected[:slots]
        retries = due('retry', max(1, limit // 4))
        queue = due('queued', limit - len(retries))
        if len(retries) + len(queue) < limit:
            retries = due('retry', limit - len(queue))
        tasks = retries + queue
        if not tasks:
            return
        fingerprint = self.fingerprint
        classifier = self.classifier

        def assess(task):
            if task['url'] in self.index or task['url'] in self.protected:
                return ('duplicate', 'already_in_catalog_or_moderated', None, None), None
            try:
                return verify(task, self.sources[task['author']], self.network, classifier,
                              fingerprint, self.now, works=self.works), None
            except (ValueError, OSError) as exc:
                return None, exc

        for task, (answer, error) in zip(tasks, pool.map(assess, tasks)):
            self.finish_review(task, answer, error)

    def report(self):
        source_counts = dict(self.db.execute('SELECT status,count(*) FROM sources JOIN active USING(id) GROUP BY status'))
        stages = dict(self.db.execute('SELECT stage,count(*) FROM articles JOIN active ON active.id=articles.author GROUP BY stage'))
        rates = [dict(row) for row in self.db.execute(
            'SELECT medium,sum(successes) AS successes,sum(attempts) AS attempts '
            'FROM sources JOIN active USING(id) GROUP BY medium')]
        errors = [dict(row) for row in self.db.execute(
            'SELECT id,medium,error,last,next FROM sources JOIN active USING(id) '
            'WHERE error IS NOT NULL ORDER BY last DESC LIMIT 15')]
        recent_article_errors = [dict(row) for row in self.db.execute(
            "SELECT author,url,reason,next FROM articles WHERE stage='retry' ORDER BY id DESC LIMIT 10")]
        self.counters['sources_with_listing_or_sitemap'] = len(self.touched)
        focus_counts = dict(self.db.execute("SELECT json_extract(person_focus,'$.label'),count(*) FROM articles WHERE person_focus IS NOT NULL GROUP BY 1"))
        focus_people = collections.Counter()
        for (payload,) in self.db.execute("SELECT person_focus FROM articles WHERE json_extract(person_focus,'$.label')='A' AND stage='published'"):
            focus_people.update(json.loads(payload).get('person_ids', ()))
        audit = {}
        for label in ('A','B','C'):
            audit[label] = [{'id': r['id'], 'title': r['title'], 'classification': json.loads(r['person_focus'])['reason']}
                            for r in self.db.execute("SELECT id,title,person_focus FROM articles WHERE json_extract(person_focus,'$.label')=? AND json_extract(person_focus,'$.ai_audit') IS NULL ORDER BY id DESC LIMIT 3",(label,))]
        return {'person_focus': {'cumulative': focus_counts, 'approved_people': dict(focus_people.most_common(20)),
                                 'audit_sample': audit, 'ai_reviews': 0},
                'run_at': self.stamp, 'last_success': self.get('last_success'),
                'registered_sources': len(self.sources), 'sources': source_counts, 'articles': stages,
                'cumulative_discovered': self.scalar('SELECT count(*) FROM articles WHERE admitted IS NOT NULL'),
                'cumulative_unique_urls_detected': self.scalar('SELECT count(*) FROM articles'),
                'cumulative_reviewed': sum(stages.get(s, 0) for s in
                                           ('published', 'reference', 'excluded', 'pending', 'deferred_pending', 'recent', 'uncertain')),
                'cumulative_duplicates': self.scalar('SELECT coalesce(sum(duplicates),0) FROM sources') + stages.get('duplicate', 0),
                'approved_for_automatic_publication': stages.get('published', 0),
                'published_in_catalog': sum(v.get('archive_published', 0) for v in self.index.stats.values()),
                'pending_in_central_queue': self.pending, 'new_pending_budget_remaining': self.pending_budget,
                'catalog_import_cursor': read(self.root / 'state/archive-import.json', {}).get('cursor', 0),
                'listing_by_medium': rates, 'recent_listing_errors': errors, 'recent_article_errors': recent_article_errors,
                'note_sitemap': {'last_success': self.get('note_last_success'), 'next': self.get('note_due'),
                                 'remaining': json.loads(self.get('note_maps', '[]')), 'error': self.get('note_error')},
                'this_run': dict(self.counters)}

    def run(self, phase, source_limit):
        self.refresh_hints()
        with ThreadPoolExecutor(max_workers=self.cfg['workers']) as pool:
            if phase in {'all', 'discover'}:
                waiting = self.scalar("SELECT count(*) FROM articles WHERE stage='queued'")
                if waiting < self.cfg['review_queue_limit']:
                    if self.initial_pending >= self.cfg['pending_soft_limit']:
                        source_limit = max(1, source_limit // (4 if self.pending_budget == 0 else 2))
                    self.scan(pool, source_limit)
                    staged = self.scalar("SELECT count(*) FROM articles WHERE stage='staged'")
                    if staged < self.cfg['daily_candidates'] * 2:
                        self.scan_note_sitemap()
                self.admit()
            if phase in {'all', 'review'}:
                if phase == 'all':
                    self.network.end = time.monotonic() + self.cfg['seconds_per_phase']
                self.review(pool)
        with self.db:
            if phase in {'all', 'review'}:
                self.set('last_pending', self.pending)
                self.set('last_auto', self.counters['published'])
                self.set('last_reviewed', self.counters['reviewed'])
            if self.counters['listing_successes'] or self.counters['reviewed'] or self.counters['note_sitemap_sources']:
                self.set('last_success', self.stamp)
        return self.report()

    def close(self):
        self.index.close()
        self.db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--phase', choices=('all', 'discover', 'review'), default='all')
    parser.add_argument('--sources', type=int, help='optional source limit for a controlled rollout')
    parser.add_argument('--source', action='append', default=[], help='optional registered source ID, repeatable')
    args = parser.parse_args()
    cfg = read(ROOT / 'config/author-archive.json', {})
    if not cfg.get('enabled'):
        print('Author archive disabled')
        return
    args.database.parent.mkdir(parents=True, exist_ok=True)
    archive = Archive(ROOT, args.database, cfg, source_ids=args.source)
    try:
        count = cfg['sources_per_run'] if args.sources is None else max(0, min(cfg['sources_per_run'], args.sources))
        result = archive.run(args.phase, count)
        write(args.report, result)
        print(encoded(result), flush=True)
        summary = os.environ.get('GITHUB_STEP_SUMMARY')
        if summary:
            with Path(summary).open('a', encoding='utf-8') as stream:
                stream.write(f"### 過去記事・{args.phase}\n\n")
                stream.write('\n'.join(f'- {key}：{value}' for key, value in result['this_run'].items()) + '\n')
    finally:
        archive.close()


if __name__ == '__main__':
    main()
