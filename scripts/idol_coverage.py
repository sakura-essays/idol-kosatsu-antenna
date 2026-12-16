"""Compare the external idol inventory with the current public essay catalog."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from html.parser import HTMLParser
from urllib.error import HTTPError

from catalog import norm
from feed import ROOT, canonical, read, write
from network import PublicNetwork
from people import load_people

CONFIG = 'config/coverage'
STATE = 'state/idol-coverage.json'
LINEUPS = 'state/idol-lineup-discovery.json'
TIF_URL = 'https://official.idolfes.com/s/tif{year}/page/lineup'
RESEARCH_STATES = {'unsearched', 'partial', 'no_eligible_found', 'reviewed'}


class TifLineup(HTMLParser):
    def __init__(self, data):
        super().__init__()
        self.names = set()
        self.feed(data.decode('utf-8-sig'))

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        name = attributes.get('data-artist-name', '').strip()
        if tag == 'li' and name:
            self.names.add(' '.join(name.split()))


def refresh_tif(root, today, network):
    """Refresh at most one official roster weekly. Preserve the last readable lineup."""
    path = root / LINEUPS
    state = read(path, {})
    year = today.year if today.month >= 4 else today.year - 1
    if state.get('year') == year and state.get('attempted_on', '') > (
            today - timedelta(days=7)).isoformat():
        return state
    url = TIF_URL.format(year=year)
    state.update(year=year, attempted_on=today.isoformat())
    try:
        raw, _ = network.get(url)
        names = sorted(TifLineup(raw).names, key=norm)
        if len(names) < 15:
            raise ValueError('出演者一覧を確認できませんでした')
        state.update(snapshot={'year': year, 'url': url, 'retrieved_on': today.isoformat(),
                               'names': names}, error=None)
    except (OSError, ValueError, HTTPError) as exc:
        state['error'] = str(exc)[:200]
    write(path, state)
    return state


def add_lineup_candidates(root, known_names, lineups):
    snapshots = read(root / CONFIG / 'lineups.json', [])
    current = lineups.get('snapshot')
    if current:
        snapshots = [row for row in snapshots if row['url'] != current['url']] + [current]
    candidates = {}
    for lineup in snapshots:
        for name in lineup['names']:
            key = norm(name)
            if key in known_names:
                continue
            entry = candidates.setdefault(key, {'name': name, 'appearances': []})
            entry['appearances'].append({'year': lineup['year'], 'url': lineup['url']})
    return sorted(candidates.values(), key=lambda row: (
        -max(show['year'] for show in row['appearances']), norm(row['name'])))


def coverage(taxonomy, people, records, groups, subjects, research):
    indexed = {group['id']: group for group in taxonomy['groups']}
    by_group = defaultdict(list)
    by_person = defaultdict(list)
    indexed_statuses = defaultdict(Counter)
    published = set()
    seen = set()
    for article in records:
        url = canonical(article['url'])
        if url in seen:
            raise ValueError(f'Duplicate article URL: {url}')
        seen.add(url)
        for ident in set(article.get('group_ids', [])):
            indexed_statuses[ident][article['status']] += 1
        if article['status'] != 'published':
            continue
        published.add(url)
        for ident in set(article.get('group_ids', [])):
            by_group[ident].append(article)
        for ident in set(article.get('person_ids', [])):
            by_person[ident].append(article)

    def entities(rows, directory, articles):
        entries = {}
        for row in rows:
            ident = row['id']
            if ident in entries:
                raise ValueError(f'Duplicate coverage ID: {ident}')
            if not row.get('sources'):
                raise ValueError(f'Missing external source: {ident}')
            entries[ident] = dict(row)
        result = []
        for ident, row in entries.items():
            findings = research.get(ident, {})
            status = findings.get('status', 'unsearched')
            if status not in RESEARCH_STATES or (status != 'unsearched' and not findings.get('checked_on')):
                raise ValueError(f'Invalid research state: {ident}')
            accepted = findings.get('accepted_urls', [])
            present = {canonical(item['url']) for item in articles[ident]}
            writers = Counter(item['author_id'] for item in articles[ident])
            result.append({
                **row, 'registered': ident in directory, 'essays': len(present),
                'writers': len(writers), 'largest_writer_count': max(writers.values(), default=0),
                'research': findings | {'status': status},
                'accepted_urls_missing': [url for url in accepted if canonical(url) not in present],
            })
        return result

    group_rows = entities(groups, indexed, by_group)
    person_rows = entities(subjects, people, by_person)
    if set(research) - {r['id'] for r in group_rows + person_rows}:
        raise ValueError('Research contains an unknown subject ID')

    def summarize(rows, key=None):
        buckets = defaultdict(list)
        for row in rows:
            buckets[row.get(key, 'unknown') if key else 'all'].append(row)
        return {
            bucket: {'population': len(items), 'registered': sum(row['registered'] for row in items),
                     'represented': sum(row['essays'] > 0 for row in items),
                     'research': dict(sorted(Counter(row['research']['status'] for row in items).items()))}
            for bucket, items in sorted(buckets.items())
        }

    def queue(rows):
        return sorted((row['id'] for row in rows if row['essays'] <= 1 or row['accepted_urls_missing']),
                      key=lambda ident: (
                          by_id[ident]['essays'] > 0,
                          by_id[ident].get('band', '9999'),
                          by_id[ident]['research']['status'] == 'no_eligible_found',
                          by_id[ident]['research'].get('checked_on', ''),
                          by_id[ident]['essays'], ident))

    by_id = {row['id']: row for row in group_rows + person_rows}
    group_people = defaultdict(list)
    for person in person_rows:
        for group_id in person.get('groups', []):
            group_people[group_id].append(person)
    for group in group_rows:
        group['catalog_by_status'] = dict(sorted(indexed_statuses[group['id']].items()))
        roster = group_people[group['id']]
        group['sample_people'] = len(roster)
        group['people_with_essays'] = sum(person['essays'] > 0 for person in roster)
        if group['essays'] and roster:
            group['person_coverage_gap'] = group['people_with_essays'] == 0
    return {
        'published_catalog_size': len(published), 'groups': group_rows, 'people': person_rows,
        'group_queue': queue(group_rows), 'person_queue': queue(person_rows),
        'summary': {
            kind: {'total': summarize(rows)['all'],
                   **{key: summarize(rows, key) for key in ('band', 'culture', 'scope', 'activity')}}
            for kind, rows in (('groups', group_rows), ('people', person_rows))
        },
    }


def main(root, refresh=False, records=None):
    if refresh:
        today = datetime.now(ZoneInfo('Asia/Tokyo')).date()
        lineups = refresh_tif(root, today, PublicNetwork(seconds=35, interval=1))
    else:
        lineups = read(root / LINEUPS, {})
    inventory = read(root / CONFIG / 'inventory.json', {})
    research = read(root / CONFIG / 'research.json', {})
    taxonomy = read(root / 'config/taxonomy.json', {})
    people = load_people(root, taxonomy).people
    records = read(root / 'state/articles.json', []) if records is None else records
    result = coverage(taxonomy, people, records,
                      inventory['groups'], inventory['people'], research)
    names = {norm(name) for row in [*taxonomy['groups'], *inventory['groups']]
             for name in [row['name'], *row.get('aliases', [])]}
    result['lineup_candidates'] = add_lineup_candidates(root, names, lineups)
    write(root / STATE, result)
    for kind, totals in result['summary'].items():
        print(kind, totals['total'])
    print('Lineup candidates requiring identity review:', len(result['lineup_candidates']))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', default=ROOT, type=type(ROOT))
    parser.add_argument('--refresh', action='store_true')
    args = parser.parse_args()
    main(args.root, args.refresh)
