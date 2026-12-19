"""Apply catalog eligibility to public articles discovered by the popular-tag batch."""
import argparse
import collections
import datetime as dt
import gzip
import json
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError

from archive_backfill import themes
from archive_catalog import body_key
from archive_person_focus import assess as person_assess
from article_page import Page
from author_archive import news_reprint, publication_conflict
from autonomous import sources_for
from autopublication import Classifier
from catalog import match, norm, owned, valid_date
from discover import excluded_source, get_candidate, primary_family, profile_key
from editorial import DOMAIN, UTILITY_TITLE
from feed import ROOT, canonical, date, read
from network import Deferred, PublicNetwork
from note_popularity_batch import existing_snapshot
from people import load_people
from person_articles import RUMOUR, UNSUITABLE, entry_metadata
from publication import taxonomy_hash
from work_catalog import WorkCatalog

DATE = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date().isoformat()
DISCOVERY = 'note-popular-tag'
NO_ARTICLE = re.compile(r'^(?:チケット(?:譲ります|求めています)|(?:出演・?配信|イベント開催)のお知らせ|販売開始のお知らせ|(?:グッズ|写真集)購入報告)$')
UTILITY_OR_ALLEGATION = re.compile(
    r'どれを選ぶ|どこで買[うえ]|(?:通常盤|初回盤|特典).{0,8}(?:比較|違い|選び方)|'
    r'購入ガイド|セトリ一覧|全公演セトリ|告発|加害|暴露|名誉毀損|真相|いじめ|熱愛|不倫|'
    r'ファン絶賛[「『]|DVD.{0,25}Blu-ray.{0,45}紹介')
OFF_SCOPE_TITLE = re.compile(r'エール占い|^【中学英語で楽しむ洋楽】|(?:リーヴァイ[・･ ]スタッブス|Levi Stubbs).{0,15}Four Tops',re.I)
MOTOWN_FOUR_TOPS = re.compile(r'モータウン|Motown|Holland.Do[zj]ier.Holland|リーヴァイ|Levi Stubbs',re.I)
DOMESTIC_FOUR_TOPS = re.compile(r'山下智久|生田斗真|風間俊介|長谷川純|ジャニーズ|STARTO',re.I)
CUES = re.compile(r'考察|批評|分析|比較|なぜ|理由|歴史|選抜|変化|歌唱|歌声|歌詞|ダンス|振付|演技|楽曲|演出|再生数|売上|キャリア|構造|表現|ライブ|公演')


def explicit_archive_groups(title, body, tags, scope):
    if not DOMAIN.search(title + body[:650]):
        return set()
    tag_names = {norm(tag) for tag in tags}
    return {g['id'] for g in scope
            if any(len(norm(name)) >= 4 and match(name,title)
                   and (norm(name) in tag_names or match(name,body[:650]))
                   for name in [g['name'], *g.get('aliases', [])])}


def examine(task, source, classifier, fingerprint, works, archive_groups, network, stamp):
    url = task['url']
    try:
        raw, _ = network.get(url)
    except Deferred as exc:
        return 'todo', str(exc), None
    except (ValueError, OSError) as exc:
        if isinstance(exc, HTTPError) and exc.code in (404, 410):
            return 'unavailable', f'HTTP {exc.code}', None
        return 'error', str(exc)[:200], None
    page = Page(url, raw, exclude_quotations=True)
    actual = page.metadata.get('canonical') or page.metadata.get('og:url')
    if not actual or canonical(actual) != url or not owned(url, source):
        return 'hold', 'original URL not independently confirmed', None
    title, author, body, published, tags, site = entry_metadata(page, raw)
    if not title or not author or norm(author) != norm(task['author']) or not valid_date(published):
        return 'hold', 'title, author, or independently verified date missing', None
    if date(published) != date(task['published']):
        return 'hold', 'publication date differs between public article and listing', None
    if not body or not page.available:
        return 'hold', 'full public body unavailable', None
    if (OFF_SCOPE_TITLE.search(title) or UNSUITABLE.search(' '.join((title, author, site or '')))
            or RUMOUR.search(title + '\n' + body[:900]) or news_reprint(body)):
        return 'excluded', 'non_editorial_or_rumour', None

    title_groups = classifier.subjects(title)
    scope = works.archive_subjects(title, body, title_groups)
    scope |= explicit_archive_groups(title, body, tags, archive_groups)
    ev = classifier.assess(title, body, tags, origin='page', archive_subjects=scope)
    ev['taxonomy_hash'] = fingerprint
    ev['classification']['topic_ids'] = themes(title)
    focus = person_assess(classifier, title, body, tags, ev)
    ev['person_focus'] = focus
    ids = ev['classification']
    ids['person_ids'] = focus['person_ids']
    ids['topic_ids'] = sorted(set(ids['topic_ids']) | set(focus['topic_ids']))
    if ('four-tops' in ids['group_ids'] and MOTOWN_FOUR_TOPS.search(title + body)
            and not DOMESTIC_FOUR_TOPS.search(title + body)):
        ids['group_ids'].remove('four-tops')
        if not ids['group_ids'] and not ids['person_ids']:
            return 'excluded', 'motown_group_same_name', None
        ids['category_ids'] = sorted({classifier.groups[g] for g in ids['group_ids']})
    intro_groups = classifier.subjects(body[:650])
    named = title_groups | intro_groups | scope
    if named and set(ids['group_ids']).intersection(named):
        ids['group_ids'] = sorted(set(ids['group_ids']).intersection(named))
        ids['category_ids'] = sorted({classifier.groups[g] for g in ids['group_ids']})
        member_groups = {m['id']:m['group_ids'] for m in classifier.members}
        song_groups = {song['id']:song['group_id'] for song in classifier.songs}
        ids['member_ids'] = [i for i in ids['member_ids'] if set(member_groups[i]).intersection(ids['group_ids'])]
        ids['song_ids'] = [i for i in ids['song_ids'] if song_groups[i] in ids['group_ids']]
    if not ids['group_ids'] and focus['label'] == 'A':
        memberships = [set(classifier.people.people[ident]['memberships']) & classifier.groups.keys()
                       for ident in focus['person_ids']]
        if memberships and all(len(groups) == 1 for groups in memberships):
            ids['group_ids'] = sorted(set().union(*memberships))
            ids['category_ids'] = sorted({classifier.groups[g] for g in ids['group_ids']})
    if ev['result'] in ('excluded','reference'):
        return 'excluded', ev['reason'], None
    ed = ev['editorial']
    if not ids['group_ids'] and not ids['person_ids']:
        return 'hold' if ed['relevance'] == 'related' else 'excluded', 'group or person not established', None
    row = dict(url=url, author_id=source['id'], title=title, published_at=published,
               first_seen_at=stamp, origin='author-archive', discovery_channel=DISCOVERY,
               page_evidence=ev)
    conflict = publication_conflict(title, ev)
    relevant_opening = named.intersection(ids['group_ids'])
    strong = ((ed['observation_count'] >= 2 and ed['interpretation_count'] >= 2)
              or (ed['own_analysis_count'] >= 2 and ed['interpretation_count'] >= 3)
              or (focus['label'] == 'A' and ed['observation_count'] >= 1 and ed['interpretation_count'] >= 2))
    clearly_relevant = relevant_opening or focus['label'] == 'A'
    if source.get('publication_mode') == 'manual' and not source.get('auto_class'):
        conflict = 'explicit_manual_source'
    if UTILITY_TITLE.search(title) or UTILITY_OR_ALLEGATION.search(title):
        conflict = conflict or 'note_popular_utility_or_allegation_needs_confirmation'
    if (ev['result'] == 'published' and not conflict and clearly_relevant and strong
            and ed['information_count'] <= ed['interpretation_count'] * 2
            and ed['generic_reaction_count'] <= ed['interpretation_count'] * 2):
        return 'approved', ev['reason'], dict(record=row, author=author)
    if ed['relevance'] == 'related' or ids['person_ids'] or title_groups:
        reason = conflict or (ev['reason'] if ev['result'] == 'pending' else 'note_popular_editorial_confirmation')
        row.update(archive_review_required=True, archive_review_reason=reason)
        return 'pending', reason, dict(record=row, author=author)
    return 'hold', 'relationship to named subject requires verification', None


def review(db, network, limit):
    db.row_factory = sqlite3.Row
    taxonomy = read(ROOT/'config/taxonomy.json', {})
    classifier = Classifier(taxonomy, people=load_people(ROOT, taxonomy))
    fingerprint = taxonomy_hash(taxonomy)
    works = WorkCatalog(read(ROOT/'config/works.json', []),taxonomy)
    archive_groups = [g for g in taxonomy['groups'] if g.get('search_only')]
    moderation = read(ROOT/'config/moderation.json', {})
    sources = sources_for(ROOT)
    by_profile = {profile_key(s['url']): s for s in sources}
    used_ids = {s['id'] for s in sources}
    known_urls, known_notes, hashes, _, _, _ = existing_snapshot()
    already = db.execute("SELECT result FROM candidates WHERE status='approved'").fetchall()
    for (result,) in already:
        row = json.loads(result)['record']
        hashes.add(body_key(row['author_id'], row['page_evidence']['body_hash']))
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()

    tasks = []
    # Related subjects in titles help order the body fetches. A match is optional.
    per_tag = collections.defaultdict(list)
    for row in db.execute("SELECT c.*,t.groups,t.priority FROM candidates c JOIN tags t USING(term) WHERE c.status='todo'"):
        url = row['url']
        candidate = get_candidate(url,channel=DISCOVERY)
        source = by_profile.get(profile_key(candidate['url'])) if candidate else None
        if candidate and not source:
            slug = candidate['id']
            if slug in used_ids:
                slug = 'note-popular-' + slug
            source = dict(id=slug,url=candidate['url'],platform='note',enabled=True,publication_mode='standard',feed=None)
        status, reason = None, None
        if url in known_urls or row['note_key'] in known_notes:
            status, reason = 'duplicate', 'catalog URL or note key'
        elif not source or excluded_source(source,moderation) or not source.get('enabled'):
            status, reason = 'excluded', 'unavailable or blocked writer'
        elif not row['text_note'] or not row['readable']:
            status, reason = 'hold', 'text article or full public access unavailable'
        elif NO_ARTICLE.fullmatch(row['name'] or ''):
            status, reason = 'excluded', 'announcement or transaction'
        if status:
            db.execute('UPDATE candidates SET status=?,reason=? WHERE url=?',(status,reason,url))
            continue
        title = row['name'] or ''
        groups = set(json.loads(row['groups']))
        match = classifier.subjects(title) & groups
        priority = (not bool(match), not bool(CUES.search(title)), not bool(classifier.people.title_hints(title)),
                    row['priority'], row['url'])
        per_tag[row['term']].append((priority,dict(row),source))
    db.commit()
    for queue in per_tag.values():
        queue.sort(key=lambda t:t[0], reverse=True)
    while per_tag and len(tasks)<limit:
        for term in sorted(per_tag,key=lambda t:per_tag[t][-1][0]):
            _, task, source = per_tag[term].pop()
            if not per_tag[term]:
                del per_tag[term]
            tasks.append((task,source))
            if len(tasks)>=limit:
                break
    def run(pair):
        task, source = pair
        try:
            outcome = examine(task,source,classifier,fingerprint,works,archive_groups,network,stamp)
        except (KeyError,TypeError,ValueError,OSError) as exc:
            outcome = 'error', str(exc)[:200], None
        return task['url'], outcome
    for block in range(0,len(tasks),20):
        with ThreadPoolExecutor(max_workers=3) as pool:
            for url,(status,reason,result) in pool.map(run,tasks[block:block+20]):
                if status == 'approved':
                    row = result['record']
                    signature = body_key(row['author_id'],row['page_evidence']['body_hash'])
                    if signature in hashes:
                        status,reason,result = 'duplicate','same author and article body',None
                    else:
                        hashes.add(signature)
                if result is not None:
                    row = result['record']
                    src = by_profile.get(profile_key(url.rsplit('/n/',1)[0]))
                    if src is None:
                        result['source'] = dict(
                            id=row['author_id'], url=url.rsplit('/n/',1)[0], platform='note',
                            enabled=True, publication_mode='standard', feed=None, name=result['author'],
                            registered_at=DATE, discovered_via=DISCOVERY, representative_url=url,
                            groups=row['page_evidence']['classification']['group_ids'],
                            primary_family=primary_family(row['page_evidence']['classification']['group_ids'],classifier))
                with db:
                    db.execute('UPDATE candidates SET status=?,reason=?,result=? WHERE url=?',
                               (status,reason,json.dumps(result,ensure_ascii=False,separators=(',',':')) if result else None,url))
        print('review progress',block+min(20,len(tasks)-block),dict(db.execute('SELECT status,count(*) FROM candidates GROUP BY status')),flush=True)
        if network.cooldown.get('note.com',0)>time.monotonic():
            break


def export(db):
    _, known_notes, _, _, _, _ = existing_snapshot()
    existing = sources_for(ROOT)
    by_profile = {profile_key(s['url']): s for s in existing if s.get('discovered_via') != DISCOVERY}
    staged = {profile_key(s['url']): s for s in existing if s.get('discovered_via') == DISCOVERY}
    new = {}
    batches = {'approved': [], 'pending': []}
    for status in batches:
        query = 'SELECT note_key,result FROM candidates WHERE status=? ORDER BY url'
        for key,result in db.execute(query,(status,)):
            if key in known_notes:
                continue
            data = json.loads(result)
            row = data['record']
            profile = profile_key(row['url'].rsplit('/n/',1)[0])
            source = by_profile.get(profile) or new.get(profile)
            if not source and status == 'approved':
                source = data.get('source') or staged.get(profile)
                if not source:
                    continue
                new[profile] = source
            if not source:
                continue
            row['author_id'] = source['id']
            batches[status].append(row)
    output = ROOT/'config/note-popular'/f'{DATE}.json.gz'
    output.parent.mkdir(parents=True,exist_ok=True)
    temporary = output.with_suffix('.tmp')
    body = json.dumps({'date':DATE, 'sources':list(new.values()), **batches},
                      ensure_ascii=False,separators=(',',':')).encode()
    temporary.write_bytes(gzip.compress(body,mtime=0))
    temporary.replace(output)
    print('Prepared',len(batches['approved']),len(batches['pending']),'new writers',len(new))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('db', type=Path)
    parser.add_argument('--reviews', type=int, default=0)
    parser.add_argument('--seconds', type=int, default=700)
    parser.add_argument('--interval', type=float, default=1.2)
    parser.add_argument('--export', action='store_true')
    args = parser.parse_args()
    with sqlite3.connect(args.db,timeout=20) as db:
        if args.reviews:
            review(db,PublicNetwork(seconds=args.seconds,interval=max(1.2,args.interval)),args.reviews)
        if args.export:
            export(db)

if __name__ == '__main__':
    main()
