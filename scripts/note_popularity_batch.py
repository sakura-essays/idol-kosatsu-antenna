"""One-off, resumable discovery from note's public popular tag pages."""
import argparse
import collections
import datetime as dt
import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote

from archive_catalog import record_body_key
from catalog import norm
from feed import ROOT, canonical, read
from network import Deferred, PublicNetwork

FLIGHT = re.compile(r'<script(?: [^>]*)?>self\.__next_f\.push\((.*?)\)</script>', re.S)
ARTICLE = re.compile(r'https://note\.com/[\w-]+/n/n[\da-f]{12}', re.ASCII)
MISSING_TITLES = {'ページが見つかりません', 'ページが見つかりませんでした'}
SCHEMA = """
CREATE TABLE IF NOT EXISTS tags (
    term TEXT PRIMARY KEY, groups TEXT NOT NULL, priority INTEGER NOT NULL, url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'todo', found INTEGER, unique_candidates INTEGER,
    total INTEGER, page INTEGER, is_last INTEGER, detail TEXT
);
CREATE TABLE IF NOT EXISTS candidates (
    url TEXT PRIMARY KEY, note_key TEXT NOT NULL UNIQUE, name TEXT, author TEXT, handle TEXT,
    published TEXT, likes INTEGER, term TEXT, text_note INTEGER, readable INTEGER,
    status TEXT NOT NULL DEFAULT 'todo', reason TEXT, result TEXT
);
CREATE TABLE IF NOT EXISTS seen (term TEXT, url TEXT, PRIMARY KEY(term,url));
"""

def listing_node(node):
    if isinstance(node, dict):
        data = node.get('initialData')
        if ('tagKey' in node and 'paginationMode' in node and isinstance(data, dict)
                and all(k in data for k in ('notes', 'totalNoteCount', 'page', 'isLast'))):
            return data
        children = node.values()
    elif isinstance(node, list):
        children = node
    else:
        return None
    for child in children:
        if match := listing_node(child):
            return match
    return None


def public_tag(raw):
    page = raw.decode('utf-8')
    # One React Flight record can be split between script tags, or nested
    # inside the layout when the tag has no related keywords.
    chunks = []
    for item in FLIGHT.finditer(page):
        arr = json.loads(item.group(1))
        if len(arr) > 1 and arr[0] == 1 and isinstance(arr[1], str):
            chunks.append(arr[1])
    for row in ''.join(chunks).split('\n'):
        if '"paginationMode"' not in row or '"totalNoteCount"' not in row:
            continue
        try:
            data = listing_node(json.loads(row.split(':', 1)[1]))
        except (IndexError, ValueError):
            continue
        if data is None:
            continue
        if any(n.get('recommendSource') and 'popular' not in n['recommendSource'] for n in data['notes']):
            raise ValueError('listing is not the popular tab')
        return data
    if ('件の記事がありません' in page or '記事がありません' in page or '記事はありません' in page
            or any('<title>'+title in page for title in MISSING_TITLES)):
        return dict(notes=[], page=1, isLast=True, totalNoteCount=0)
    raise ValueError('public popular listing could not be identified')


def existing_snapshot():
    keys, urls, fingerprints = set(), set(), set()
    counts = collections.Counter()
    authors = collections.defaultdict(set)
    oldest = collections.Counter()
    with (ROOT/'state/articles.json').open(encoding='utf8') as stream:
        for line in stream:
            if not line.startswith('{'):
                continue
            row = json.loads(line.rstrip().removesuffix(','))
            url = canonical(row['url'])
            urls.add(url)
            if match := ARTICLE.fullmatch(url):
                keys.add(match[0].rsplit('/', 1)[-1])
            if key := record_body_key(row):
                fingerprints.add(key)
            if row.get('status') == 'published':
                for g in row.get('group_ids', ()):
                    counts[g] += 1
                    authors[g].add(row['author_id'])
                    oldest[g] += (row.get('published_at') or '')[:4] < '2020'
    for name in ('manual_articles', 'moderation', 'editorial-review'):
        rows = read(ROOT/f'config/{name}.json', [])
        values = (rows if name == 'editorial-review' else
                  [*rows.get('articles', {}), *rows.get('blocked_urls', [])] if name == 'moderation' else
                  [r['url'] for r in rows])
        for u in values:
            u = canonical(u)
            urls.add(u)
            if ARTICLE.fullmatch(u):
                keys.add(u.rsplit('/', 1)[-1])
    return urls, keys, fingerprints, counts, authors, oldest

def initialize(db, counts, authors, oldest):
    tax = read(ROOT/'config/taxonomy.json', {})
    groups = tax['groups']
    known = {g['id'] for g in groups}
    names = {norm(g['name']) for g in groups}
    inventory = read(ROOT/'config/coverage/inventory.json', {})['groups']
    inventory_by_id = {r['id']: r for r in inventory}
    groups = [*groups, *(g for g in inventory if g['id'] not in known and norm(g['name']) not in names)]
    def order(g):
        count = counts[g['id']]
        scale = len(inventory_by_id.get(g['id'], {}).get('sources', []))
        return (0 if count == 0 else 1 if count <= 10 else 2,
                -(scale + 1) / (count + 1), len(authors[g['id']]), oldest[g['id']], count, g['id'])
    # Interleave major cultural areas inside each coverage tier.
    by_tier = collections.defaultdict(lambda: collections.defaultdict(collections.deque))
    for g in sorted(groups, key=order):
        by_tier[order(g)[0]][g.get('category_id', g.get('culture'))].append(g)
    ordered = []
    for _, families in sorted(by_tier.items()):
        while any(families.values()):
            for family in sorted(families.values(), key=lambda q: order(q[0]) if q else (99,)):
                if family:
                    ordered.append(family.popleft())
    terms = collections.defaultdict(list)
    seed = []
    alias_seed = []
    canonical_terms = {norm(g['name']) for g in ordered}
    for g in ordered:
        term = g['name']
        if g.get('category_id') == 'culture':
            continue
        terms[term].append(g['id'])
        if term not in seed:
            seed.append(term)
        for alias in g.get('aliases', []):
            if len(norm(alias)) >= 3 and norm(alias) not in canonical_terms:
                terms[alias].append(g['id'])
                if alias not in alias_seed:
                    alias_seed.append(alias)
    with db:
        db.executemany('INSERT OR IGNORE INTO tags(term,groups,priority,url) VALUES(?,?,?,?)',
                       ((t,json.dumps(terms[t]),i,'https://note.com/tag/'+quote(t,safe=''))
                        for i,t in enumerate(dict.fromkeys(seed + alias_seed))))

def fetch_tag(network, task):
    term, url = task
    try:
        return term, 'done', public_tag(network.get(url)[0]), None
    except Deferred as exc:
        return term, 'paused', None, str(exc)
    except (ValueError, OSError, HTTPError) as exc:
        status = 'empty' if isinstance(exc, HTTPError) and exc.code in (404,410) else 'error'
        return term, status, None, str(exc)[:200]

def store_page(db, term, data, known):
    hits, added = 0, 0
    for entry in data['notes']:
        user = entry.get('user') or {}
        handle, key = user.get('urlname'), entry.get('key')
        if not handle or not key:
            continue
        url = f'https://note.com/{handle}/n/{key}'
        if not ARTICLE.fullmatch(url):
            continue
        hits += 1
        db.execute('INSERT OR IGNORE INTO seen VALUES(?,?)', (term,url))
        result = db.execute("""INSERT OR IGNORE INTO candidates
                (url,note_key,name,author,handle,published,likes,term,text_note,readable,status)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (url,key,entry['name'],user.get('nickname'),handle,entry.get('publishAt'),
                 entry.get('likeCount'),term,entry.get('type')=='TextNote',
                 bool(entry.get('canRead') and not entry.get('price') and not (entry.get('readPermissions') or {}).get('membership')),
                 'duplicate' if key in known else 'todo'))
        added += result.rowcount if key not in known else 0
    db.execute("UPDATE tags SET status='done',found=?,unique_candidates=?,total=?,page=?,is_last=?,detail=NULL WHERE term=?",
               (hits,added,data['totalNoteCount'],data['page'],data['isLast'],term))
    return hits, added


def followups(db):
    taxonomy = read(ROOT/'config/taxonomy.json', {})
    groups = {g['id']:g for g in taxonomy['groups']}
    yield_by_group = collections.Counter()
    for group_ids, count in db.execute("SELECT groups,unique_candidates FROM tags WHERE status='done'"):
        for ident in json.loads(group_ids):
            yield_by_group[ident] += count
    aliases = {g['id']: list(g.get('aliases', [])) for g in groups.values()}
    people = collections.defaultdict(list)
    for member in read(ROOT/'config/people.json', []):
        for group in member.get('group_ids', ()):
            people[group].append(member['name'])
    tasks = []
    covered = {norm(term) for term, in db.execute("SELECT term FROM tags WHERE status IN ('done','empty')")}
    for ident, value in yield_by_group.most_common():
        if value < 12 or ident not in groups or groups[ident].get('kind') == 'solo':
            continue
        variants = [*aliases[ident], *people[ident][:2]]
        term = next((variant for variant in variants if len(norm(variant)) >= 3 and norm(variant) not in covered),None)
        if not term:
            continue
        covered.add(norm(term))
        url = 'https://note.com/tag/'+quote(term,safe='')
        with db:
            db.execute('INSERT OR IGNORE INTO tags(term,groups,priority,url) VALUES(?,?,?,?)',
                       (term,json.dumps([ident]),20000+len(tasks),url))
        current = db.execute('SELECT status FROM tags WHERE term=?',(term,)).fetchone()
        if current[0] == 'todo':
            tasks.append((term,url))
    return tasks


def capture(db, network, limit, *, expand=False):
    _, known, _, counts, authors, oldest = existing_snapshot()
    initialize(db, counts, authors, oldest)
    if expand:
        tasks = followups(db)[:limit]
    else:
        tasks = db.execute("SELECT term,url FROM tags WHERE status='todo' ORDER BY priority LIMIT ?", (limit,)).fetchall()
    with ThreadPoolExecutor(max_workers=3) as pool:
        for term, status, data, detail in pool.map(lambda task: fetch_tag(network, task), tasks):
            with db:
                if data is None:
                    db.execute('UPDATE tags SET status=?,detail=? WHERE term=?',
                               ('todo' if status == 'paused' else status, detail, term))
                    continue
                hits, added = store_page(db,term,data,known)
            print(f'{term} {status} {hits} {added}', flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('db',type=Path)
    p.add_argument('--pages',type=int,default=0)
    p.add_argument('--seconds',type=int,default=700)
    p.add_argument('--retry-layouts',action='store_true')
    p.add_argument('--followups',action='store_true')
    p.add_argument('--interval',type=float,default=1.2)
    args = p.parse_args()
    with sqlite3.connect(args.db) as db:
        db.executescript(SCHEMA)
        if args.retry_layouts:
            with db:
                db.execute("UPDATE tags SET status='todo' WHERE status='error' AND detail='public popular listing could not be identified'")
        capture(db,PublicNetwork(seconds=args.seconds,interval=max(1.2,args.interval)),args.pages,expand=args.followups)
        print(db.execute('SELECT status,count(*) FROM tags GROUP BY status').fetchall())
        print(db.execute('SELECT status,count(*) FROM candidates GROUP BY status').fetchall())

if __name__ == '__main__':
    main()
