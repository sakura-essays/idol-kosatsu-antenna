"""Build public metadata and static, directly addressable author pages."""
import collections,datetime as dt,html,json,shutil,re,hashlib,os
from feed import ROOT,UA,read,safe_url,write
from catalog import load_catalog, match
from person_pages import digest, generate, group_anchor, publication_key, sitemap, topics
from person_link_check import verify_links
from sister_people import published_coverage
FIELDS=('id','url','title','author_id','published_at','group_ids','member_ids','song_ids','category_ids','topic_ids')
OPTIONAL_FIELDS=('byline','edition','keywords','person_ids','publisher','source_kind','access','editorial_kind','editorial_class')

def visual_settings(taxonomy):
    design = read(ROOT/'config/group-colors.json', {})
    tones = design['tones']
    if any(not re.fullmatch(r'#[0-9a-fA-F]{6}', value) for value in tones.values()):
        raise ValueError('Group colours must be six-digit hex values')
    groups = {group['id']: group for group in taxonomy['groups']}
    categories = {category['id'] for category in taxonomy['categories']}
    for key, valid in [('groups', groups), ('historical', groups), ('group_scopes', groups),
                       ('categories', categories), ('category_scopes', categories)]:
        unknown = design[key].keys() - valid
        if unknown:
            raise ValueError(f'{key}: unknown catalogue IDs {sorted(unknown)}')
    for group_id, label in design['historical'].items():
        if label['name'] not in groups[group_id]['aliases']:
            raise ValueError(f'{group_id}: historical name must be a catalogue alias')
    references = [design['default'], *design['groups'].values(), *design['categories'].values(),
                  *(label['tone'] for label in design['historical'].values())]
    if any(tone not in tones for tone in references):
        raise ValueError('Unknown group colour tone')
    if not set([*design['group_scopes'].values(), *design['category_scopes'].values()]) <= {'women', 'men', 'mixed'}:
        raise ValueError('Unknown group scope')
    return design

def script_json(value):
    return (json.dumps(value, ensure_ascii=False, separators=(',', ':'))
            .replace('<', '\\u003c').replace(chr(0x2028), '\\u2028').replace(chr(0x2029), '\\u2029'))


def compact_articles(articles):
    rows = []
    for article in articles:
        fields = [article[field] for field in FIELDS]
        optional = [article.get(key) for key in OPTIONAL_FIELDS]
        while optional and not optional[-1]:
            optional.pop()
        rows.append(fields + optional)
    return rows


def write_article_data(out, articles, by_author):
    archive = out / 'archive-data'
    shutil.rmtree(archive, ignore_errors=True)
    archive.mkdir()
    parts = []
    for start in range(300, len(articles), 2000):
        content = 'window.ANTENNA.partsData[' + str(len(parts)) + ']=' + script_json(
            compact_articles(articles[start:start + 2000])) + ';\n'
        digest = hashlib.sha256(content.encode()).hexdigest()[:16]
        path = 'archive-data/articles-' + digest + '.js'
        (out / path).write_text(content, encoding='utf-8')
        parts.append(path)
    for author_id, entries in by_author.items():
        if not entries:
            continue
        content = 'window.ANTENNA.authorArticles=' + script_json(compact_articles(entries)) + ';\n'
        (out / 'authors' / (author_id + '.js')).write_text(content, encoding='utf-8')
    return parts


def person_data(people, articles):
    counts = collections.Counter(ident for article in articles for ident in article.get('person_ids', []))
    return [
        {'id': person['id'], 'name': person['name'], 'count': counts[person['id']]}
        | {key: person[key] for key in ('aliases', 'nicknames', 'group_nicknames', 'subject_search_only', 'reading', 'roles')
           if person.get(key)}
        | {'groups': {group: {key: relation[key] for key in ('status', 'start', 'end') if key in relation}
                      for group, relation in person['memberships'].items()}}
        for person in people.values()
    ]


def person_coverage(directory, articles, tax, design):
    people = {row['id']: row for row in directory}
    group_categories = {row['id']: row['category_id'] for row in tax['groups']}
    dates = collections.defaultdict(set)
    decades = collections.Counter()
    cultures = collections.Counter()
    scopes = collections.Counter()
    no_group_in_title = 0
    post_career = 0
    for article in articles:
        ids = article.get('person_ids', [])
        if not ids:
            continue
        year = int(article['published_at'][:4])
        decade = year // 10 * 10
        decades[decade] += 1
        groups = {group for ident in ids for group in people[ident]['groups']}
        for ident in ids:
            dates[ident].add(decade)
        cultures.update({group_categories.get(group, 'culture') for group in groups} or {'culture'})
        scopes.update({scope for group in groups
                       if (scope := design['group_scopes'].get(group) or
                           design['category_scopes'].get(group_categories.get(group)))}
                      or {'unknown'})
        title = article['title']
        no_group_in_title += not any(match(alias, title) for row in tax['groups']
                                     if not row.get('search_only') and row['id'] in article['group_ids']
                                     for alias in (row['name'], *row.get('aliases', []))
                                     if alias not in row.get('search_only_aliases', []))
        post_career += bool(re.search(r'(?:卒業|脱退|解散|退所|転身|独立)後|転身して', title))
    return {
        'people': len(people), 'represented': len(dates), 'tagged_articles': sum(decades.values()),
        'without_group_term_in_title': no_group_in_title, 'explicit_post_career_title': post_career,
        'spanning_decades': sum(len(values) > 1 for values in dates.values()),
        'by_decade': dict(sorted(decades.items())), 'by_person_culture': dict(cultures),
        'by_person_group_scope': dict(scopes),
        'article_count_distribution': dict(sorted(collections.Counter(row['count'] for row in directory).items())),
    }


def build():
    from archive_catalog import write_index
    from work_catalog import WorkCatalog
    records,sources,tax,people,archive_import=load_catalog(include_people=True, include_archive=True)
    settings=read(ROOT/'config/settings.json',{})
    if len({s['id'] for s in sources})!=len(sources):raise ValueError('Duplicate author ID')
    for s in sources:
        if not re.fullmatch('[a-zA-Z0-9_-]+',s['id']):raise ValueError('Unsafe author ID')
    articles = [
        {key: record.get(key, []) for key in FIELDS}
        | {key: record[key] for key in OPTIONAL_FIELDS if record.get(key)}
        | ({'editorial_class':record['editorial']['class']} if record.get('editorial',{}).get('class') in ('A','B') else {})
        for record in records if record['status'] == 'published'
    ]
    works = WorkCatalog(read(ROOT/'config/works.json', []), tax)
    for article in articles:
        matches = works.for_article(article)
        if matches:
            article['song_ids'] = sorted(set(article['song_ids']) | set(matches))
    public_taxonomy = {**tax, 'songs': [*tax['songs'], *works.rows]}
    articles.sort(key=lambda article: article['published_at'], reverse=True)
    groups={g['id']:g['name'] for g in tax['groups']}
    by_author=collections.defaultdict(list)
    for a in articles:by_author[a['author_id']].append(a)
    authors = [
        {k: s[k] for k in ('id', 'name', 'url', 'platform', 'blog_name') if k in s}
        | {'count': len(by_author[s['id']]),
           'groups': sorted({groups[g] for a in by_author[s['id']] for g in a['group_ids']})}
        for s in sources if by_author[s['id']]
    ]
    available={a['url'] for a in articles};picks=[]
    for p in read(ROOT/'config/pickups.json',[]):
        if p['url'] in available and p.get('reviewed_at') and p.get('criteria') and 1<=len(p.get('note',''))<=160 and p['url'] not in {x['url'] for x in picks}:picks.append({'url':p['url'],'note':p['note']})
    out=ROOT/'dist';out.mkdir(exist_ok=True)
    # Separate reference index; never inject reference rows into essay search,
    # author counts or person page counts.
    references=sorted((r for r in records if r['status']=='reference'),
                      key=lambda r:r.get('published_at') or '', reverse=True)
    links=''.join('<li><a href="'+html.escape(r['url'],quote=True)+'" rel="noopener noreferrer">'+html.escape(r['title'])+'</a> — '+html.escape((r.get('published_at') or '')[:10])+'</li>' for r in references)
    (out/'references.html').write_text('<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>一次資料・参考資料｜アイドル考察アンテナ</title><link rel="stylesheet" href="style.css"><main style="max-width:60rem;margin:auto;padding:1.25rem"><p><a href="index.html">記事を探す</a> / <a href="people/">人物一覧</a></p><h1>一次資料・参考資料</h1><p>独立した考察記事とは区別したインタビュー・対談・記録です。本文は転載していません。</p><p>'+str(len(references))+'件</p><ol>'+links+'</ol></main></html>',encoding='utf-8')

    for p in (ROOT/'web').iterdir():shutil.copy2(p,out/p.name)
    ad=out/'authors'
    # Preserve deployed landing URLs even when every article moves to C/D/E.
    # Retired pages display no removed article or personal metadata.
    previous_author_ids={p.stem for p in ad.glob('*.html')} | set(read(ROOT/'config/preserved-author-pages.json',[]))
    shutil.rmtree(ad,ignore_errors=True);ad.mkdir()
    parts = write_article_data(out, articles, by_author)
    topic_counts = collections.Counter(topic for article in articles for topic in article['topic_ids'])
    attached = collections.defaultdict(set)
    for article in articles:
        for category in article['category_ids']:
            attached[category].update(article['group_ids'])
    japan = dt.timezone(dt.timedelta(hours=9))
    def decade(value):
        year = int(value[:4]) if len(value) == 10 else dt.datetime.fromisoformat(value).astimezone(japan).year
        return year // 10 * 10
    eras = sorted({decade(a['published_at']) for a in articles}, reverse=True)
    directory = person_data(people.people, articles)
    design = visual_settings(tax)
    person_state = ROOT / 'state/person-pages.json'
    author_names = {a['id']: a['name'] for a in authors}
    topic_names = {topic['id']: topic['name'] for topic in tax['topics']}
    selected = [dict(article, people=article['person_ids'], groups=article['group_ids'],
                     writer=article.get('byline') or author_names[article['author_id']],
                     topics=topics(article['title'], [topic_names[label] for label in article['topic_ids']]))
                for article in articles if article.get('person_ids')]
    missing = verify_links(ROOT, selected, read, write, safe_url, UA)
    selected = [a for a in selected if digest(publication_key(a['url'])) not in missing]
    for person in directory:
        for group, relation in person['groups'].items():
            historical = design['historical'].get(group, {})
            if relation.get('end') and historical.get('until') and relation['end'] <= historical['until']:
                relation['display_name'] = historical['name']
    profile_groups = {key: name + '・' + design['historical'][key]['name'] if key in design['historical']
                      else name for key, name in groups.items()}
    person_urls, page_state, active, in_groups = generate(
        out, settings['base_url'], settings['title'], directory, selected, profile_groups, read(person_state, {}),
        sister=published_coverage(ROOT, read, write), search_key=lambda row: '?person=' + row['id'])
    write(person_state, page_state)
    for person in directory:
        if person['id'] in active:
            person['page'] = True
    data=dict(articles=compact_articles(articles[:300]),authors=authors,taxonomy=public_taxonomy,settings=settings,
              people=directory,personGroups={group:group_anchor(group) for group in in_groups},
              pickups=picks[:6],visual=design,articleCount=len(articles),
              parts=parts,eras=eras,topicCounts=topic_counts,
              attachedGroups={key: sorted(value) for key, value in attached.items()})
    fields=script_json(FIELDS + OPTIONAL_FIELDS)
    unpack="const d=window.ANTENNA;d.partsData=[];d.unpack=rows=>rows.map(row=>{const article={};fields.forEach((field,i)=>article[field]=row[i]);return article;});d.articles=d.unpack(d.articles);"
    (out/'data.js').write_text('window.ANTENNA='+script_json(data)+';\n{const fields='+fields+';'+unpack+'}\n',encoding='utf-8')
    template=(ROOT/'web/index.html').read_text()
    for asset in ('data.js','core.js','app.js','analytics.js','style.css'):
        version=hashlib.sha256((out/asset).read_bytes()).hexdigest()[:12];template=template.replace('"'+asset+'"','"'+asset+'?v='+version+'"')
    about=(out/'about.html').read_text()
    for asset in ('analytics.js','style.css','about.js'):
        version=hashlib.sha256((out/asset).read_bytes()).hexdigest()[:12];about=about.replace('"'+asset+'"','"'+asset+'?v='+version+'"')
    (out/'about.html').write_text(about)
    esc=html.escape;base=settings['base_url']
    def page(path,heading,rows,preset=''):
        body=template.replace('{{CANONICAL}}',esc(base+'/'+('' if path=='index.html' else path),quote=True)).replace('{{HEADING}}',esc(heading))
        if path=='index.html':body=body.replace('<h1 id="page-heading">'+esc(heading)+'</h1>','<h1 id="page-heading"><span>'+esc(heading).replace('、','、</span><span>',1)+'</span></h1>')
        body=body.replace('{{FALLBACK}}','<ul>'+''.join('<li><a href="'+esc(a['url'],quote=True)+'">'+esc(a['title'])+'</a></li>' for a in rows[:40])+'</ul>')
        if path.startswith('authors/'):body=body.replace('<head>','<head><base href="../">')
        if preset:body=body.replace('</head>',preset+'</head>')
        if path.startswith('authors/'):
            asset=path.removesuffix('.html')+'.js'
            version=hashlib.sha256((out/asset).read_bytes()).hexdigest()[:12]
            body=body.replace('<script src="core.js', '<script src="'+asset+'?v='+version+'"></script><script src="core.js')
        body=body.replace('<title>アイドル考察アンテナ</title>','<title>'+esc(heading)+'｜アイドル考察アンテナ</title>')
        (out/path).write_text(body)
    page('index.html','人気の大小を離れて、アイドルを読む。',articles)
    page('writers.html','書き手から、違う景色へ。',articles,'<script>window.VIEW="writers";</script>')
    for a in authors:page('authors/'+a['id']+'.html',a['name']+' の記事',by_author[a['id']],'<script>window.PRESET_AUTHOR='+json.dumps(a['id'])+';</script>')
    active_ids={a['id'] for a in authors}
    for ident in previous_author_ids-active_ids:
        if not re.fullmatch('[a-zA-Z0-9_-]+',ident):
            continue
        (ad/(ident+'.html')).write_text('<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>掲載記事の再確認中｜アイドル考察アンテナ</title><link rel="stylesheet" href="../style.css"><main style="max-width:52rem;margin:auto;padding:1.25rem"><h1>現在、この書き手の通常掲載記事はありません。</h1><p>掲載区分の再確認、公開終了、取り下げ等により、現在の考察一覧には表示していません。</p><p><a href="../index.html">記事を探す</a> ／ <a href="../references.html">一次資料・参考資料</a></p></main></html>',encoding='utf-8')
        (ad/(ident+'.js')).write_text('window.ANTENNA.authorArticles=[];\n',encoding='utf-8')
    (out/'.nojekyll').touch()
    paths=['','writers.html','about.html','references.html','people/','people/groups/']+['authors/'+a['id']+'.html' for a in authors]
    sitemap(out,base,[(base+'/'+path,'') for path in paths]+person_urls)
    (out/'robots.txt').write_text('User-agent: *\nAllow: /\nSitemap: '+base+'/sitemap.xml\n')
    write(ROOT/'state/articles.json',records)
    write_index(ROOT, records)
    if archive_import:
        urls = set(archive_import.pop('urls'))
        summary = dict(collections.Counter(r['status'] for r in records if r['url'] in urls))
        write(ROOT/'state/archive-import.json', {**archive_import, 'latest_import': summary})
        print('Author archive import:', summary, flush=True)
    settings=read(ROOT/'config/publication.json',{})
    review=[a for a in records if a['status']=='pending' and
            (not settings.get('autonomous') or a['decision']['method']=='human' or a.get('reason')=='explicit_manual_source'
             or a.get('archive_review_required'))]
    write(ROOT/'state/review.json',review)
    if settings.get('autonomous'):
        status_path=ROOT/'state/status.json'
        status=read(status_path,{})
        status['public_snapshot']={'published':len(articles),'writers_with_published_articles':len(authors),
                                   'registered':len(sources),'manual_review':len(review),
                                   'statuses':dict(collections.Counter(a['status'] for a in records))}
        status['person_coverage'] = person_coverage(directory, articles, tax, design)
        write(status_path,status)
    if not settings.get('autonomous'):
        from rejudge import report
        write(ROOT/'state/publication-dry-run.json',report())

    from idol_coverage import main as audit_coverage
    audit_coverage(ROOT, refresh=os.environ.get('GITHUB_EVENT_NAME') == 'schedule', records=records)
    print('Built',len(articles),'articles /',len(authors),'authors')
if __name__=='__main__':build()
