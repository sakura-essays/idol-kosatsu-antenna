"""Pass archive decisions to the normal catalog without sharing writable state."""
import collections
import hashlib
import json
import mmap
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from catalog import owned
from feed import canonical, read, write


def url_digest(url):
    return hashlib.sha256(url.encode('utf-8')).digest()


def body_key(author, body_hash):
    return 'body:v1:' + author + ':' + body_hash


def record_body_key(row):
    ev = row.get('page_evidence', {})
    if row.get('status') == 'published' and ev.get('body_hash') and ev.get('body_length', 0) >= 120:
        return body_key(row['author_id'], ev['body_hash'])
    return None


def write_index(root, records):
    """The regular build already has the catalog in memory."""
    path = root / 'state/archive-index.bin'
    path.parent.mkdir(parents=True, exist_ok=True)
    stats = collections.defaultdict(collections.Counter)
    keys = []
    for row in records:
        keys.append(url_digest(row['url']))
        if key := record_body_key(row):
            keys.append(url_digest(key))
        stats[row['author_id']][row['status']] += 1
        if row['status'] == 'published':
            stats[row['author_id']].update('group:' + group for group in row['group_ids'])
            stats[row['author_id']].update('person:' + ident for ident in row.get('person_ids', ()))
            if row.get('person_ids'):
                stats[row['author_id']]['person_published'] += 1
            if row.get('origin') == 'author-archive':
                stats[row['author_id']]['archive_published'] += 1
    data = b''.join(sorted(set(keys)))
    if not path.exists() or path.read_bytes() != data:
        temporary = path.with_suffix('.tmp')
        temporary.write_bytes(data)
        temporary.replace(path)
    index = dict(stats)
    stamp = root / 'state/archive-index.json'
    if read(stamp, {}) != index:
        write(stamp, index)


class CatalogIndex:
    def __init__(self, root):
        self.file = self.mapping = None
        self.fallback = set()
        self.stats = read(root / 'state/archive-index.json', {})
        path = root / 'state/archive-index.bin'
        if path.is_file() and path.stat().st_size:
            self.file = path.open('rb')
            self.mapping = mmap.mmap(self.file.fileno(), 0, access=mmap.ACCESS_READ)
        elif (root / 'state/articles.json').exists():
            # Bootstrap older checkouts. The persisted format is one object per line.
            with (root / 'state/articles.json').open(encoding='utf-8') as stream:
                first = stream.readline()
                second = stream.readline()
                if first.strip() == '[' and second.lstrip().startswith('{') and len(second) > 2:
                    from itertools import chain
                    rows = (json.loads(line.rstrip().removesuffix(',')) for line in chain([second], stream)
                            if line.lstrip().startswith('{'))
                    self._bootstrap(rows)
                else:
                    self._bootstrap(json.loads(first + second + stream.read()))

    def _bootstrap(self, rows):
        stats = collections.defaultdict(collections.Counter)
        for row in rows:
            self.fallback.add(url_digest(canonical(row['url'])))
            if key := record_body_key(row):
                self.fallback.add(url_digest(key))
            stats[row['author_id']][row['status']] += 1
            if row['status'] == 'published':
                stats[row['author_id']].update('group:' + group for group in row['group_ids'])
                stats[row['author_id']].update('person:' + ident for ident in row.get('person_ids', ()))
                if row.get('person_ids'):
                    stats[row['author_id']]['person_published'] += 1
                if row.get('origin') == 'author-archive':
                    stats[row['author_id']]['archive_published'] += 1
        self.stats = dict(stats)

    def __contains__(self, url):
        key = url_digest(url)
        if self.mapping is None:
            return key in self.fallback
        lo, hi = 0, len(self.mapping) // len(key)
        while lo < hi:
            mid = (lo + hi) // 2
            pos = mid * len(key)
            value = self.mapping[pos:pos + len(key)]
            if value == key:
                return True
            if value < key:
                lo = mid + 1
            else:
                hi = mid
        return False

    def has_body(self, author, body_hash):
        return bool(body_hash and body_key(author, body_hash) in self)

    def close(self):
        if self.mapping is not None:
            self.mapping.close()
            self.file.close()


def import_outcomes(root, records, sources, moderation):
    from discover import excluded_source

    state = os.environ.get('AUTHOR_ARCHIVE_DATABASE')
    if not state:
        return None
    protected = {canonical(u) for key in ('blocked_urls', 'articles') for u in moderation.get(key, [])}
    protected.update(canonical(r['url']) for r in read(root / 'config/manual_articles.json', []))
    protected.update(canonical(u) for u in read(root / 'config/editorial-review.json', {}))
    allowed = {s['id']: s for s in sources if s.get('enabled') and not excluded_source(s, moderation)}
    stamp = read(root / 'state/archive-import.json', {})
    cursor = stamp.get('cursor', 0)
    generation = stamp.get('generation')
    imported = []
    with closing(sqlite3.connect(Path(state).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        identity = db.execute("SELECT value FROM meta WHERE key='generation'").fetchone()[0]
        if generation is not None and generation != identity:
            raise ValueError('archive database generation changed')
        for seq, payload in db.execute('SELECT seq, payload FROM outcomes WHERE seq > ? ORDER BY seq', (cursor,)):
            cursor = seq
            row = json.loads(payload)
            url, ident = row['url'], row['author_id']
            source = allowed.get(ident)
            # RSS and editor records may have been created while the archive ran.
            if url in protected or not source or not owned(url, source, reviewed=True):
                continue
            upgrade = row.pop('pending_upgrade', None)
            if upgrade is not None:
                old = records.get(url, {})
                if (old.get('status') != 'pending' or old.get('author_id') != ident
                        or old.get('origin') != 'author-archive'
                        or old.get('decision', {}).get('method') != 'automatic'
                        or old.get('title') != row.get('title')
                        or old.get('reason') != upgrade.get('reason')
                        or old.get('page_evidence', {}).get('body_hash') != upgrade.get('body_hash')
                        or row.get('page_evidence', {}).get('person_focus', {}).get('label') != 'A'
                        or row.get('page_evidence', {}).get('result') != 'published'
                        or (source.get('publication_mode') == 'manual' and not source.get('auto_class'))):
                    continue
                old['page_evidence'] = row['page_evidence']
                old['published_at'] = row['published_at']
                old.pop('archive_review_reason', None)
                old.pop('archive_review_required', None)
                old.pop('retry', None)
            elif url in records:
                continue
            else:
                records[url] = row
            imported.append(url)
    if not imported and cursor == stamp.get('cursor', 0):
        return None
    return {'generation': identity, 'cursor': cursor, 'urls': imported}
