"""Import the verified result of a note popular-tag run into the catalog."""
import collections
import datetime as dt
import re

from archive_catalog import body_key, record_body_key
from archive_records import batch_paths, batch_rows
from autopublication import auto_decision, current
from catalog import owned, valid_date
from discover import excluded_source, profile_key
from feed import canonical, read
from person_sweep import qualified
from publication import taxonomy_hash

NOTE = re.compile(r'https://note\.com/[\w-]+/n/(n[\da-f]{12})', re.ASCII)


def popular_sources(root):
    for path in batch_paths(root/'config/note-popular'):
        yield from batch_rows(path).get('sources', ())


def import_popular(root, records, sources, moderation, taxonomy, settings, now):
    paths = batch_paths(root/'config/note-popular')
    if not paths or not settings.get('enabled') or not settings.get('autonomous'):
        return {}
    by_profile = {profile_key(s['url']): s for s in sources if s.get('enabled') and not excluded_source(s,moderation)}
    protected = {canonical(u) for key in ('blocked_urls','articles') for u in moderation.get(key,())}
    protected.update(canonical(u) for u in read(root/'config/editorial-review.json',{}))
    protected.update(canonical(r['url']) for r in read(root/'config/manual_articles.json',[]))
    note_keys = {m[1] for u in records.keys() | protected if (m := NOTE.fullmatch(u))}
    seen_bodies = {key for row in records.values() if (key := record_body_key(row))}
    fingerprint = taxonomy_hash(taxonomy)
    counts = collections.Counter()

    for path in paths:
        batch = batch_rows(path)
        approved_date = dt.date.fromisoformat(batch['date'])
        if approved_date > now.astimezone(dt.timezone(dt.timedelta(hours=9))).date():
            raise ValueError(f'Invalid release date in {path}')
        for status in ('approved','pending'):
            for row in batch.get(status,[]):
                url = canonical(row['url'])
                match = NOTE.fullmatch(url)
                source = by_profile.get(profile_key(url.rsplit('/n/',1)[0]))
                if (not match or match[1] in note_keys or url in protected or not source
                        or not owned(url,source) or not valid_date(row.get('published_at'))):
                    continue
                candidate = {**row, 'url':url, 'author_id':source['id'], 'origin':'author-archive',
                             'discovery_channel':'note-popular-tag'}
                ev = current(candidate,'page_evidence',fingerprint)
                if not ev or ev.get('editorial',{}).get('body_status') != 'public_body':
                    continue
                key = body_key(source['id'],ev['body_hash'])
                if key in seen_bodies:
                    continue
                decision, _, _ = auto_decision(candidate,source,fingerprint,now)
                if status == 'approved' and decision == 'published' and qualified(ev,full=True):
                    candidate['archive_released_on'] = min(approved_date,now.date()).isoformat()
                    seen_bodies.add(key)
                    counts['approved'] += 1
                elif decision == 'pending' and candidate.get('archive_review_required'):
                    counts['pending'] += 1
                else:
                    continue
                records[url] = candidate
                note_keys.add(match[1])
    return dict(counts)
