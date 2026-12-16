"""Load reviewed backfill batches into the ordinary catalog and moderation path."""
import gzip
import json

from catalog import owned, valid_date
from feed import canonical, read


def batch_paths(directory):
    return sorted([*directory.glob('*.json'), *directory.glob('*.json.gz')])


def batch_rows(path):
    if path.suffix == '.gz':
        with gzip.open(path, 'rt', encoding='utf-8') as stream:
            return json.load(stream)
    return read(path, [])


def archive_batches(root, records, sources, manual, moderation):
    additions = {}
    overrides = {}
    by_id = {s['id']: s for s in sources}
    reserved = {canonical(url) for url in moderation.get('articles', {})}
    reserved.update(canonical(url) for url in moderation.get('blocked_urls', []))
    reserved.update(canonical(row['url']) for row in manual)
    for path in batch_paths(root / 'config/archive'):
        for row in batch_rows(path):
            url = canonical(row['url'])
            previous = records.get(url, {})
            previous_status = previous.get('status')
            previous_method = previous.get('decision', {}).get('method')
            if (url in reserved or previous_status == 'excluded'
                    or (previous_status == 'published' and previous_method != 'human')):
                continue
            author = by_id.get(row['author_id'])
            if (not author or not owned(url, author, reviewed=True) or not valid_date(row['published_at'])
                    or not row.get('verified_at') or not row.get('verification')):
                raise ValueError(f'Invalid archive article in {path}: {url}')
            if previous and previous['author_id'] != author['id']:
                # A signed correction can reassign a reviewed static article without changing its URL.
                if (previous['author_id'] != row.get('corrects_author_id')
                        or previous.get('origin') != 'manual' or previous_method != 'human'
                        or previous.get('title') != row['title']
                        or previous.get('published_at') != row['published_at']
                        or not row.get('byline')):
                    continue
                previous.update(author_id=author['id'], byline=row['byline'],
                                verified_at=row['verified_at'], verification=row['verification'])
            if url in additions and additions[url] != row:
                raise ValueError(f'Conflicting archive decisions for {url}')
            additions[url] = row
            if previous and not valid_date(previous.get('published_at')):
                previous['published_at'] = row['published_at']
            overrides[url] = {
                'status': 'published',
                'verified_nonfiction': True,
                'reviewed_title': row['title'],
                'reviewed_at': row['verified_at'],
                **row['classification'],
            }
    metadata = [{k: v for k, v in row.items() if k not in {'classification', 'corrects_author_id'}}
                for row in additions.values()]
    return manual + metadata, {
        **moderation, 'articles': {**moderation.get('articles', {}), **overrides}
    }


def apply_person_reviews(root, records, people, taxonomy):
    """Apply reviewed subject tags to already-published records."""
    seen = set()
    topic_ids = {topic['id'] for topic in taxonomy['topics']}
    group_categories = {row['id']: [row['category_id'], *row.get('collection_category_ids', [])]
                        for row in taxonomy.get('groups', [])}
    for path in batch_paths(root / 'config/person-subjects'):
        for row in batch_rows(path):
            url = canonical(row['url'])
            article = records.get(url)
            if (url in seen or not row.get('verified_at') or not row.get('verification')
                    or not set(row.get('person_ids', [])) <= people.people.keys()
                    or not set(row.get('add_group_ids', [])) <= group_categories.keys()
                    or not set(row.get('topic_ids', [])) <= topic_ids):
                raise ValueError(f'Invalid person review in {path}: {url}')
            seen.add(url)
            if (not article or article['status'] != 'published' or row['title'] != article['title']
                    or row['author_id'] != article['author_id']):
                continue
            if row.get('add_group_ids'):
                additions = row['add_group_ids']
                categories = {category for ident in additions for category in group_categories[ident]}
                article['group_ids'] = sorted(set(article.get('group_ids', [])) | set(additions))
                article['category_ids'] = sorted(set(article.get('category_ids', [])) | categories)
            if 'person_ids' not in row:
                continue
            if row['person_ids']:
                article['person_ids'] = sorted(set(row['person_ids']))
                article['topic_ids'] = sorted(set(article['topic_ids']) | set(row.get('topic_ids', [])) | {'member'})
            else:
                article.pop('person_ids', None)
