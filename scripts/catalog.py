"""Independent catalog, identifiers and conservative title suggestions."""
import re, unicodedata, datetime as dt, hashlib
from functools import lru_cache
from urllib.parse import urlsplit
from feed import ROOT,read,canonical,date

def norm(s): return re.sub(r'\s+',' ',unicodedata.normalize('NFKC',s).casefold()).strip()
@lru_cache(maxsize=4096)
def alias_search(alias):
    alias = norm(alias)
    if alias.isascii():
        return re.compile(r'(?<![a-z0-9])' + re.escape(alias) + r'(?![a-z0-9])').search
    return lambda text: alias in text


def match(alias, text):
    return bool(alias_search(alias)(norm(text)))

def automatic_group_aliases(group):
    if group.get('search_only'):
        return ()
    search_only = set(group.get('search_only_aliases', ()))
    return tuple(alias for alias in (group['name'], *group.get('aliases', []))
                 if alias not in search_only)

def suggest(title, tax):
    text = norm(title)
    matched = [group for group in tax['groups']
               if any(alias_search(alias)(text) for alias in automatic_group_aliases(group))]
    groups = {group['id'] for group in matched}
    # Preserve legacy group-context member IDs for existing manual decisions.
    members = [person['id'] for person in tax.get('members', [])
               if groups.intersection(person['group_ids'])
               and any(alias_search(alias)(text) for alias in [person['name'], *person.get('aliases', [])])]
    songs = [song['id'] for song in tax.get('songs', [])
             if song['group_id'] in groups
             and any(alias_search(alias)(text) for alias in [song['name'], *song.get('aliases', [])])]
    return dict(group_ids=[group['id'] for group in matched], member_ids=members, song_ids=songs,
                category_ids=sorted({group['category_id'] for group in matched}))

def owned(url,source,*,reviewed=False):
    p,h=urlsplit(url),urlsplit(source['url'])
    if reviewed and p.scheme == 'https' and p.hostname in source.get('publisher_hosts', ()):
        return True
    if p.hostname!=h.hostname:
        return False
    if h.hostname=='note.com':
        return p.path.startswith(h.path.rstrip('/')+'/n/')
    prefix=h.path.rstrip('/')
    return not prefix or p.path.startswith(prefix+'/') or (p.path==prefix and bool(p.query))


def valid_date(value):
    try:
        d=dt.datetime.fromisoformat(value) if 'T' in value else dt.datetime.combine(dt.date.fromisoformat(value),dt.time(),tzinfo=dt.timezone.utc)
        return bool(d.tzinfo) and d<=dt.datetime.now(dt.timezone.utc)+dt.timedelta(minutes=10)
    except (TypeError,ValueError): return False

def apply(records,sources,manual,moderation,tax,*,settings=None,now=None,people=None):
    src={s['id']:s for s in sources}; blocked={canonical(u) for u in moderation.get('blocked_urls',[])}
    blocked_authors=set(moderation.get('blocked_authors',[]))
    from discover import excluded_source
    stopped={s['id'] for s in sources if not s.get('enabled') or excluded_source(s,moderation)}
    for item in manual:
        u=canonical(item['url'])
        if item['author_id'] not in src or not owned(u,src[item['author_id']],reviewed=True):raise ValueError('Manual author mismatch')
        if not item.get('verified_at') or not item.get('verification'):raise ValueError('Manual verification missing')
        # Manual verification never automatically approves changed RSS metadata.
        if u not in records:records[u]={**item,'url':u,'origin':'manual','status':'pending'}
    decisions={canonical(k):v for k,v in moderation.get('articles',{}).items()}
    ids={k:{v['id'] for v in tax[k]} for k in ('groups','members','songs','categories','topics')}
    collections_by_group = {group['id']: group['collection_category_ids']
                            for group in tax['groups'] if group.get('collection_category_ids')}
    if any(not set(categories) <= ids['categories'] for categories in collections_by_group.values()):
        raise ValueError('Unknown collection category')
    fields={'group_ids':'groups','member_ids':'members','song_ids':'songs','category_ids':'categories','topic_ids':'topics'}
    from publication import automatic,VERSION,EVIDENCE_VERSION,digest,taxonomy_hash
    migration=read(ROOT/'config/publication.json',{}) if settings is None else settings
    autonomous=migration.get('autonomous',False)
    fingerprint=taxonomy_hash(tax)
    now=now or dt.datetime.now(dt.timezone.utc)
    today=now.isoformat()
    from autopublication import auto_decision,timestamp,VERSION as AUTO_VERSION
    from person_articles import RULE_VERSION as PERSON_RULE
    from people import PersonIndex, person_key
    from person_pages import NON_EDITORIAL
    people = people if people is not None else PersonIndex(tax)
    rule_version=AUTO_VERSION if autonomous else VERSION
    from editorial import RULE_VERSION as EDITORIAL_VERSION
    # Reviewed metadata only (no body). Matching title/hash prevents stale decisions.
    editorial_reviews = read(ROOT/'config/editorial-review.json', {}) if autonomous else {}


    backlog=set(migration.get('backlog_urls',[])); released=set(migration.get('released_urls',[]))
    for u,a in records.items():
        before=(a.get('status'),a.get('reason'),a.get('decision',{}).get('method'))
        previous_metadata={f:a[f] for f in fields if f in a}
        review=editorial_reviews.get(u,{})
        if review.get('title') == a['title'] and review.get('page_evidence',{}).get('version') == AUTO_VERSION:
            prior_page=a.get('page_evidence',{})
            new_page=review['page_evidence']
            # Never overwrite a more recent body fetch.
            if (prior_page.get('body_hash') == new_page.get('body_hash') or
                    max(prior_page.get('editorial',{}).get('judged_at',''),a.get('editorial_review_invalidated_at',''))
                    <= new_page.get('editorial',{}).get('judged_at','')):
                a['page_evidence']={**new_page, **({'person_rule':prior_page['person_rule']} if prior_page.get('person_rule') else {})}
            if review.get('review_label') in ('A','B') and review.get('body_verified') and before[0]!='published':
                a['archive_released_on']=a.get('archive_released_on') or now.date().isoformat()


        a['id']=hashlib.sha256(u.encode()).hexdigest()[:20]
        a['status']='pending';a['reason']='記事単位の確認待ち'
        a.update(suggest(a['title'],tax));a['topic_ids']=[]
        a.pop('person_ids', None)
        o=decisions.get(u,{})
        method='automatic'
        source=src.get(a['author_id'],{})
        archive = a.get('origin') == 'author-archive'
        if autonomous and source and owned(u, source, reviewed=archive) and (
                archive or a.get('origin') == 'person' or (a.get('origin') == 'rss' and source.get('feed'))):
            status,reason,ev=auto_decision(a,source,fingerprint,now)
            a['auto_candidate']=status
            if not o and ev and (ev['result']=='published' or archive and ev['result']=='reference'):
                a.update(ev['classification'])
                if archive and not a.get('topic_ids'):
                    from archive_backfill import themes
                    a['topic_ids'] = [topic for topic in themes(a['title']) if topic in ids['topics']]
            a['status'],a['reason']=status,reason
            if archive and status != 'pending':
                a.pop('archive_review_required', None)
            if status=='published':
                if not valid_date(a.get('published_at')):
                    a['status'],a['reason']='pending','publication_date_unverified'
                    if a.get('retry',{}).get('closed'):
                        a['status'],a['reason']='excluded',a['retry']['closed']
                elif not migration.get('enabled',False):
                    a['status'],a['reason']='disabled','automatic_publication_paused'
                elif (before[0]!='published' and not a.get('archive_released_on')
                      and timestamp(a['published_at']) < now-dt.timedelta(days=3)):
                    a['status'],a['reason']='archive','historical_release_budget'
            title_confirmed = not a.get('title_changed') or any(
                prior.get('version') == AUTO_VERSION
                and prior.get('title_hash') == digest(a['title'])
                and prior.get('result') == 'published'
                for prior in (a.get('page_evidence', {}), a.get('auto_evidence', {}))
            )
            if (before[0]=='published' and before[2]=='automatic' and not o and migration.get('enabled',False)
                and valid_date(a.get('published_at')) and title_confirmed
                and reason not in {'explicit_privacy_or_reprint','fiction','legacy_explicit_exclusion'}
                and not (status in ('excluded','reference') and ev and ev.get('editorial',{}).get('class') in ('C','D'))
                and (a.get('origin') != 'person' or a.get('page_evidence', {}).get('person_rule') == PERSON_RULE)
                and source.get('publication_mode')!='manual'):
                a['status']='published'
                if status!='published':
                    a['reason']=before[1]
                    a.update(previous_metadata)
        elif a.get('origin')=='rss' and source.get('feed') and owned(u,source) and valid_date(a.get('published_at')):
            a['status'],a['reason']=automatic(a,source,tax)
            if not o and a.get('rss_evidence',{}).get('version')==EVIDENCE_VERSION and a.get('rss_evidence',{}).get('title_hash')==digest(a['title']) and a['rss_evidence'].get('taxonomy_hash')==fingerprint:
                a.update(a['rss_evidence']['classification'])
            a['auto_candidate']=a['status']
            if a['status']=='published' and (not migration.get('enabled',False) or (u in backlog and u not in released)):
                a['status']='pending';a['reason']='過去記事の段階移行待ち' if u in backlog else '自動公開を停止中'
        else:
            a['auto_candidate']='pending'
        if o:
            method='human'
            a['status']='pending';a['reason']='人間の判断情報・タイトル・日付を再確認待ち'
        if o.get('reviewed_title') and o['reviewed_title']!=a['title']:
            a['status']='pending';a['reason']='確認後のタイトル変更・再確認待ち'

        if o.get('reviewed_title')==a['title']:
            for f,k in fields.items():
                if f in o:
                    if not isinstance(o[f],list) or not set(o[f])<=ids[k]:raise ValueError('Unknown '+f)
                    a[f]=o[f]
            # Group categories are always included; culture-only essays need no group.
            a['category_ids']=sorted(set(a['category_ids'])|{g['category_id'] for g in tax['groups'] if g['id'] in a['group_ids']})
            if o.get('status')=='published' and o.get('verified_nonfiction') and o.get('reviewed_at') and valid_date(a.get('published_at')) and a['category_ids']:
                a['status']='published';a['reason']='元記事を確認・掲載承認済み'
        if o.get('status') in ('pending','excluded'):a['status']=o['status'];a['reason']='管理者による保留・除外'
        if autonomous:
            # A, B are equally eligible. C is separate; D is retained internally.
            # Legacy/uncertain published material remains visible until a conclusive
            # review; a failed fetch by itself is not a negative finding.
            from autopublication import current as current_evidence
            ev=current_evidence(a,'page_evidence',fingerprint) or current_evidence(a,'auto_evidence',fingerprint)
            ed=(ev or {}).get('editorial',{})
            if ed.get('version') == EDITORIAL_VERSION:
                a['editorial']={k:ed[k] for k in ('version','class','rule','body_status','needs_recheck') if k in ed}
                cls=ed['class']
                if o.get('status') not in ('pending','excluded'):
                    if cls in ('C','D'):
                        a['status']='reference' if cls=='C' else 'excluded'
                        a['reason']=ed['rule']
                    elif (cls in ('A','B') and o.get('status')=='published'
                          and o.get('reviewed_title')!=a['title'] and ed['body_status']=='public_body'
                          and valid_date(a.get('published_at'))):
                        a['status']='published';a['reason']='title_change_body_reverified'
                        a.update(ev['classification'])
            else:
                a['editorial']={'version':EDITORIAL_VERSION,'class':'E','relevance':'uncertain',
                                'eligibility':'uncertain','rule':'legacy_evidence_needs_recheck',
                                'body_status':'not_retrieved','needs_recheck':True}
                # Curated publisher records explicitly identified as primary material.
                if a.get('editorial_kind') in ('対談','インタビュー','座談会','一問一答') and a['status']=='published':
                    a['editorial']={**a['editorial'],'class':'C','relevance':'related','eligibility':'reference',
                                    'rule':'verified_archive_editorial_kind','body_status':'legacy_review','needs_recheck':True}
                    a['status']='reference';a['reason']='verified_archive_editorial_kind'
            a['editorial']['legacy_visible']=a['status']=='published' and a['editorial']['class']=='E'

        if collections_by_group:
            a['category_ids'] = sorted(set(a['category_ids']) |
                                       {category for group in a['group_ids']
                                        for category in collections_by_group.get(group, ())})
        if u in blocked or a['author_id'] in blocked_authors or not source or a['author_id'] in stopped:
            a['status']='excluded';a['reason']='掲載停止（再取得防止）';method='block'
        if a['status'] in ('published', 'archive', 'reference'):
            explicit = o.get('person_ids') if o.get('reviewed_title') == a['title'] else None
            verified_subject = explicit is not None or 'person_ids' in a
            if explicit is not None:
                if not isinstance(explicit, list) or not set(explicit) <= people.people.keys():
                    raise ValueError('Unknown person_ids')
                matched = set(explicit)
            elif 'person_ids' in a:
                matched = {people.identities.get(ident, ident) for ident in a['person_ids']} & people.people.keys()
                if NON_EDITORIAL.search(person_key(a['title'])):
                    matched.clear()
            else:
                matched = people.from_title(a['title'], a['group_ids'])
            if matched:
                a['person_ids'] = sorted(matched)
                if verified_subject and any(topic['id'] == 'member' for topic in tax['topics']):
                    a['topic_ids'] = sorted(set(a['topic_ids']) | {'member'})
            else:
                a.pop('person_ids', None)
        else:
            a.pop('person_ids', None)
        if autonomous and a['status']=='published':
            a.pop('title_changed', None)
            a['site_added_at']=a.get('site_added_at') or (a.get('decision',{}).get('decided_at') if before[0]=='published' else today) or today
        if autonomous and before[0] and before[0]!=a['status'] and not a.get('pre_editorial_status'):
            a['pre_editorial_status']={'status':before[0],'reason':before[1],'method':before[2]}
        current=(a['status'],a['reason'],method)
        if before!=current or a.get('decision',{}).get('rule_version')!=rule_version:
            a['decision']={'result':a['status'],'method':method,'reason':a['reason'],'decided_at':dt.datetime.now(dt.timezone.utc).isoformat(),'rule_version':rule_version}
        a['migration_cohort']='backlog' if u in backlog else 'new'
    return records

def load_catalog(*, include_people=False, include_archive=False):
    from archive_catalog import import_outcomes
    from archive_records import apply_person_reviews, archive_batches
    from autonomous import sources_for
    from person_discovery import STATE, merge_articles
    from publication import taxonomy_hash
    from retry import archive_daily_budget, release_archives
    from people import load_people

    person_state = read(ROOT/STATE, {})
    sources = sources_for(ROOT, person_state)
    tax = read(ROOT/'config/taxonomy.json', {})
    people = load_people(ROOT, tax, person_state)
    records = {canonical(a['url']): a for a in read(ROOT/'state/articles.json', [])}
    added = merge_articles(records, sources, person_state, taxonomy_hash(tax))
    manual = read(ROOT/'config/manual_articles.json', [])
    moderation = read(ROOT/'config/moderation.json', {})
    settings = read(ROOT/'config/publication.json', {})
    manual, moderation = archive_batches(ROOT, records, sources, manual, moderation)
    from note_popular_import import import_popular
    popular = import_popular(ROOT, records, sources, moderation, tax, settings, dt.datetime.now(dt.timezone.utc))
    if popular:
        print("Note popular-tag import:", popular, flush=True)
    archive_import = import_outcomes(ROOT, records, sources, moderation) if include_archive else None
    from person_sweep import apply_sweep, repair_sweep
    sweep = apply_sweep(ROOT, records, sources, moderation, tax, people, settings)
    if sweep:
        print("Person coverage sweep:", sweep, flush=True)
    apply(records, sources, manual, moderation, tax, settings=settings, people=people)
    archive_settings = read(ROOT/'config/author-archive.json', {}) if include_archive else {}
    if (added or archive_import or archive_settings.get('enabled')) and settings.get('enabled') and settings.get('autonomous'):
        now = dt.datetime.now(dt.timezone.utc)
        released = release_archives(records, now, archive_daily_budget(settings, now),
                                    settings.get('archive_author_daily_limit', 5),
                                    archive_limit=archive_settings.get('daily_release_limit'))
        if released:
            apply(records, sources, manual, moderation, tax, settings=settings, now=now, people=people)
    repaired = repair_sweep(ROOT, records, people, moderation, tax)
    if repaired:
        print("Person coverage tag repairs:", repaired, flush=True)
    apply_person_reviews(ROOT, records, people, tax)
    result = (list(records.values()), sources, tax)
    if include_people:
        result = (*result, people)
    return (*result, archive_import) if include_archive else result
