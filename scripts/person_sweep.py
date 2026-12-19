"""Import a bounded, dated person-coverage sweep using existing eligibility evidence.

The batch contains metadata and evidence only, no article body. It does not
change the ongoing archive release budget or turn pending items into approvals.
"""
from datetime import datetime, timezone
from collections import Counter
from catalog import owned, valid_date
from feed import canonical, read
from autopublication import current, auto_decision
from editorial import RULE_VERSION
from publication import taxonomy_hash
from discover import excluded_source
from person_pages import NON_EDITORIAL
from people import person_key

BATCH = 'config/person-sweep-20261219.json'


def eligible_source(source, url, moderation):
    return bool(source and source.get('enabled') and source.get('id') not in moderation.get('blocked_authors', [])
                and url not in moderation.get('blocked_urls', [])
                and moderation.get('articles', {}).get(url, {}).get('status') not in ('pending','excluded')
                and not excluded_source(source, moderation)
                and owned(url, source, reviewed=True))


def evidence_ids(ev, people):
    return {people.identities.get(i, i) for i in ev.get('classification', {}).get('person_ids', [])} & people.people.keys()


def qualified(ev, *, full=False):
    ed = ev.get('editorial', {})
    return (ev.get('result') == 'published' and ed.get('version') == RULE_VERSION
            and ed.get('class') in ('A', 'B') and not ev.get('truncated')
            and (not full or ed.get('body_status') == 'public_body'))


def apply_sweep(root, records, sources, moderation, tax, people, settings):
    batch = read(root / BATCH, {})
    if not batch or not settings.get('enabled') or not settings.get('autonomous'):
        return {}
    src = {s['id']: s for s in sources}
    fingerprint = taxonomy_hash(tax)
    now = datetime.now(timezone.utc)
    result = Counter()
    # Targeted sample audit: hold only the exact titles reviewed. Existing
    # moderator decisions always take precedence; no global thresholds change.
    decisions = moderation.setdefault('articles', {})
    for row in batch.get('hold', []):
        url = canonical(row['url'])
        article = records.get(url)
        if article and article['title'] == row['title'] and url not in decisions:
            decisions[url] = {'status': 'pending', 'reviewed_title': article['title'],
                              'reviewed_at': row['verified_at']}
            result['sample_holds'] += 1
    known = {}
    for u, a in records.items():
        if a.get('status') == 'published':
            e = current(a, 'page_evidence', fingerprint)
            if e and e.get('body_hash') and e.get('body_length', 0) >= 120:
                known.setdefault(e['body_hash'], u)
    for row in batch.get('verified', []):
        url = canonical(row['url'])
        old = records.get(url)
        source = src.get(row['author_id'])
        ev = current(row, 'page_evidence', fingerprint) or {}
        if (not eligible_source(source, url, moderation) or not qualified(ev, full=True)
                or ev.get('person_focus', {}).get('label') != 'A' or not evidence_ids(ev, people)
                or not valid_date(row.get('published_at')) or NON_EDITORIAL.search(person_key(row['title']))
                or (ev.get('body_hash') in known and known[ev['body_hash']] != url)):
            result['verified_skipped'] += 1
            continue
        if old:
            if old.get('title') != row['title'] or old.get('author_id') != row['author_id'] or old.get('status') == 'excluded':
                result['verified_skipped'] += 1; continue
            prior = current(old, 'page_evidence', fingerprint) or {}
            if (prior.get('editorial', {}).get('judged_at','') > ev.get('editorial', {}).get('judged_at','')
                    or old.get('editorial_review_invalidated_at','') > ev.get('editorial', {}).get('judged_at','')):
                result['verified_skipped'] += 1; continue
            # Keep existing provenance and manual decisions; update only verified evidence.
            old['page_evidence'] = ev
            if not valid_date(old.get('published_at')):
                old['published_at'] = row['published_at']
        else:
            # Archive verification has already checked ownership, canonical URL,
            # dates, public body, editorial eligibility and person attribution.
            old = records[url] = dict(row, url=url, status='pending')
            result['new_candidates'] += 1
        st, _, active = auto_decision(old, source, fingerprint, now)
        if st == 'published' and active == ev and old.get('status') != 'published' and not moderation.get('articles', {}).get(url):
            old.setdefault('archive_released_on', batch['date'])
        known[ev['body_hash']] = url
        result['verified_imported'] += 1
    for row in batch.get('release', []):
        url = canonical(row['url'])
        article = records.get(url)
        if (not article or article.get('status') != 'archive' or article.get('archive_released_on')
                or article['title'] != row['title'] or moderation.get('articles', {}).get(url)
                or not eligible_source(src.get(article['author_id']), url, moderation)
                or not valid_date(article.get('published_at'))):
            continue
        st, _, ev = auto_decision(article, src[article['author_id']], fingerprint, now)
        if (st != 'published' or not ev or not qualified(ev) or ev.get('body_hash') != row['body_hash']
                or not evidence_ids(ev, people).intersection(row['person_ids'])):
            result['release_skipped'] += 1; continue
        article['archive_released_on'] = batch['date']
        result['released'] += 1
    return dict(result)


def repair_sweep(root, records, people, moderation, tax):
    batch = read(root / BATCH, {})
    fingerprint = taxonomy_hash(tax)
    changed = 0
    # A cached or newly reviewed body may recover a missing subject on a
    # published record. Do not overwrite explicit moderator person decisions.
    repairs = list(batch.get('repair', []))
    for row in batch.get('verified', []):
        ev = row.get('page_evidence', {})
        repairs.append(dict(url=row['url'],title=row['title'],body_hash=ev.get('body_hash'),
                            person_ids=ev.get('classification',{}).get('person_ids',[])))
    for row in repairs:
        url = canonical(row['url']); a = records.get(url, {})
        if a.get('status') != 'published' or a.get('title') != row['title'] or 'person_ids' in moderation.get('articles',{}).get(url,{}):
            continue
        e = current(a, 'page_evidence', fingerprint) or {}
        if not qualified(e, full=True) or e.get('body_hash') != row['body_hash']:
            continue
        ids = evidence_ids(e, people) & {people.identities.get(i,i) for i in row['person_ids']}
        previous = set(a.get('person_ids',[]))
        if ids - previous:
            a['person_ids'] = sorted(previous | ids)
            a['topic_ids'] = sorted(set(a.get('topic_ids', [])) | {'member'})
            changed += 1
    return changed
