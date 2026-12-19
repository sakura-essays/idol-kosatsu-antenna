import datetime as dt
import gzip
import json
import pathlib
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))

from archive_catalog import CatalogIndex, import_outcomes, write_index
from archive_routes import NOTE_INDEX, listing, sitemap
from author_archive import Archive, news_reprint, verify
from catalog import apply
from collect import ingest
from feed import ROOT, read, write
from network import PublicNetwork, RobotsDenied
from retry import release_archives
from test_person_discovery import FixtureNetwork

NOW = dt.datetime(2026, 12, 15, tzinfo=dt.timezone.utc)
DATE = '2015-01-02T12:00:00+00:00'
HATENA = 'https://inactive.hatenablog.com'
NOTE = 'https://note.com/writer'
NOTE_MAP = 'https://note.com/sitemaps/production/note.com/notes2.xml.gz'
POSITIVE = 'AKB48の出演で前田敦子の視線が一拍遅れる。だから歌唱の余韻を感じた。'


def source(ident, url, platform, **metadata):
    return {'id': ident, 'name': ident, 'enabled': True, 'url': url,
            'platform': platform, 'publication_mode': 'standard', **metadata}


def document(url, title, body, year=DATE, byline='writer'):
    data = {'@type': 'BlogPosting', 'headline': title, 'datePublished': year, 'author': {'name': byline}}
    return (f'<link rel="canonical" href="{url}"><script type="application/ld+json">'
            f'{json.dumps(data)}</script><article class="entry-content"><p>{body}</p></article>').encode()


def map_of(tag, *urls):
    child = 'sitemap' if tag == 'sitemapindex' else 'url'
    return (f'<{tag}>' + ''.join(f'<{child}><loc>{url.replace("&", "&amp;")}</loc>'
                               f'<lastmod>2026-12-15</lastmod></{child}>' for url in urls) + f'</{tag}>').encode()


def note_list_page(url, next_page):
    rows = '{"__typename":"NoteListItem","common":' + json.dumps(
        {'link': {'absoluteUrl': url}, 'publishedAt': DATE}) + ',"openContents":{"title":"AKB48考察"}}'
    rows += '{"pageInfo":{"__typename":"PageInfo","hasNextPage":true}}'
    return (f'<script>self.__next_f.push({json.dumps([1, rows])})</script>'
            f'<link rel="next" href="{next_page}">').encode()


class AuthorArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.database = self.root/'archive.sqlite'
        self.cfg = read(ROOT/'config/author-archive.json', {})
        self.tax = read(ROOT/'config/taxonomy.json', {})
        write(self.root/'config/taxonomy.json', self.tax)
        self.hatena = source('hatena', HATENA, 'はてなブログ')
        self.note = source('note', NOTE, 'note')
        self.settings = {'enabled': True, 'autonomous': True}
        self.network = FixtureNetwork({})

    def archive(self, *sources, day=0):
        write(self.root/'config/sources.json', list(sources))
        worker = Archive(self.root, self.database, self.cfg, now=NOW+dt.timedelta(days=day), network=self.network)
        self.addCleanup(worker.close)
        return worker

    def test_historical_work_requires_performer_and_preserves_editorial_gate(self):
        write(self.root/'config/works.json', [
            {'id': 'speed-steady', 'name': 'STEADY', 'group_id': 'speed', 'quoted_only': True},
        ])
        worker = self.archive(self.hatena)
        essay = HATENA+'/entry/2015/01/02/001'
        notice = HATENA+'/entry/2015/01/02/002'
        unrelated = HATENA+'/entry/2015/01/02/003'
        self.network.routes.update({
            essay: document(essay, 'SPEED「STEADY」の歌唱', 'SPEEDの「STEADY」では歌声が一拍遅れる。だから歌唱の余韻が強く残ると思う。'),
            notice: document(notice, 'SPEED「STEADY」発売情報', '発売日は12月10日です。予約受付は公式サイト。販売価格は1000円です。'),
            unrelated: document(unrelated, '「STEADY」のランニングフォーム', '運動のテンポが一定になると、足音が変わると感じる。'),
        })
        cases = {essay: 'published', notice: 'excluded', unrelated: 'excluded'}
        for url, expected in cases.items():
            stage, _, record, _ = verify({'url': url, 'title': None, 'found': DATE}, self.hatena,
                                       self.network, worker.classifier, worker.fingerprint, NOW,
                                       works=worker.works)
            self.assertEqual(stage, expected, url)
            if url == essay:
                self.assertEqual(record['page_evidence']['classification']['group_ids'], ['speed'])

    def test_note_public_sitemap_beyond_rss_and_new_registration(self):
        articles = NOTE+'/n/n123', NOTE+'/n/n456'
        author_two = 'https://note.com/later'
        second = author_two+'/n/n789'
        self.network.routes.update({
            NOTE_INDEX: gzip.compress(map_of('sitemapindex', NOTE_MAP)),
            NOTE_MAP: gzip.compress(map_of('urlset', articles[0], second, 'https://note.com/other/n/n234')),
            NOTE+'/all': note_list_page(articles[1], NOTE+'/all?cursor=anchored'),
            NOTE+'/all?cursor=anchored': note_list_page(articles[0], NOTE+'/all'),
            articles[0]: document(articles[0], '前田敦子の歌唱について', POSITIVE),
            articles[1]: document(articles[1], 'AKB48出演情報', '出演者一覧は公式発表です。開催日時は12月10日。'),
            author_two+'/all': note_list_page(second, author_two+'/all'),
            second: document(second, 'AKB48備忘録', '間を一拍ずらすダンスが独特だ。'),
        })
        report = self.archive(self.note).run('all', 8)
        self.assertEqual(report['this_run']['discovered'], 2)
        self.assertEqual(report['articles']['published'], 1)
        self.assertEqual(report['articles']['excluded'], 1)
        self.assertNotIn('/rss', ' '.join(self.network.requested))
        report = self.archive(self.note, source('later', author_two, 'note'), day=1).run('all', 8)
        self.assertEqual(report['registered_sources'], 2)
        self.assertEqual(report['this_run']['published'], 1)

    def test_hatena_inactive_monthly_map_and_shifted_pagination_resume(self):
        self.cfg['pages_per_source'] = 1
        archive = HATENA+'/archive'
        map_url = HATENA+'/sitemap_periodical.xml?year=2015&month=1'
        old = HATENA+'/entry/2015/01/02/003000'
        another = HATENA+'/entry/2015/01/02/002900'
        page_two = archive+'?page=2'
        date_index = archive+'/2015/01/02'
        self.network.routes.update({
            HATENA+'/sitemap.xml': map_of('sitemapindex', map_url),
            map_url: map_of('urlset', old),
            archive: f'<a href="{another}">article</a><link rel="next" href="{page_two}">'
                     f'<a href="{date_index}">date</a>'.encode(),
            date_index: f'<a href="{old}">article</a>'.encode(),
            page_two: f'<a href="{another}">overlap after a new article</a><a href="{old}">old</a>'.encode(),
            old: document(old, '前田敦子の歌唱について', POSITIVE),
            another: document(another, 'AKB48備忘録', '間を一拍ずらすダンスが独特だ。'),
        })
        self.archive(self.hatena).run('discover', 1)
        self.assertEqual(self.network.requested.count(HATENA+'/sitemap.xml'), 1)
        self.archive(self.hatena, day=1).run('all', 1)
        self.archive(self.hatena, day=2).run('all', 1)
        self.network.routes[archive] = f'<a href="{old}">now moved</a>'.encode()
        checkpoint = self.archive(self.hatena, day=3)
        checkpoint.run('all', 1)
        self.assertEqual(self.network.requested.count(archive), 1)
        self.assertIn(page_two, self.network.requested)
        self.assertNotIn(date_index, [row[0] for row in checkpoint.db.execute('SELECT url FROM articles')])
        self.assertEqual(checkpoint.scalar("SELECT count(*) FROM articles WHERE stage='published'"), 2)
        self.assertEqual(checkpoint.scalar('SELECT oldest_date FROM sources WHERE id=?', ('hatena',)), DATE)

    def test_duplicate_catalog_blocks_fetch_and_moderation_survives_import_race(self):
        old = NOTE+'/n/n123'
        rejected = NOTE+'/n/n124'
        new = NOTE+'/n/n456'
        write_index(self.root, [{'url': old, 'author_id': 'note', 'status': 'published', 'group_ids': []}])
        moderation = {'articles': {rejected: {'status': 'excluded'}}}
        write(self.root/'config/moderation.json', moderation)
        self.network.routes[new] = document(new, '前田敦子の歌唱について', POSITIVE)
        worker = self.archive(self.note)
        worker.enqueue('note', [{'url': old}, {'url': rejected}, {'url': new}])
        worker.run('review', 1)
        self.assertEqual(self.network.requested, [])
        worker.admit()
        worker.run('review', 1)
        self.assertNotIn(rejected, self.network.requested)
        self.assertNotIn(old, self.network.requested)
        rss = {new: {'url': new, 'title': 'RSS selected', 'origin': 'rss'}}
        with patch.dict('os.environ', {'AUTHOR_ARCHIVE_DATABASE': str(self.database)}):
            receipt = import_outcomes(self.root, rss, [self.note], moderation)
            self.assertEqual(receipt['urls'], [])
            self.assertEqual(rss[new]['title'], 'RSS selected')
            receipt = import_outcomes(self.root, {}, [self.note], {'blocked_urls': [new]})
            self.assertEqual(receipt['urls'], [])

    def test_temporary_failure_retries_and_stored_decision_is_not_rechecked(self):
        url = NOTE+'/n/n123'
        down = HTTPError(url, 503, 'wait', {'Retry-After': '3600'}, None)
        self.network.routes[url] = down
        worker = self.archive(self.note)
        worker.enqueue('note', [{'url': url}])
        worker.admit()
        worker.run('review', 1)
        self.assertEqual(worker.scalar('SELECT stage FROM articles'), 'retry')
        worker.run('review', 1)
        self.assertEqual(self.network.requested.count(url), 1)
        self.network.routes[url] = document(url, '前田敦子の歌唱について', POSITIVE)
        worker = self.archive(self.note, day=1)
        worker.run('review', 1)
        self.assertEqual(worker.scalar('SELECT stage FROM articles'), 'published')
        worker.run('review', 1)
        self.assertEqual(self.network.requested.count(url), 2)

    def test_pressure_defers_ambiguous_article_without_stopping_auto_publication(self):
        self.cfg.update(pending_soft_limit=2, pending_hard_limit=3)
        write(self.root/'state/review.json', [{}, {}, {}])
        ambiguous, positive = NOTE+'/n/n123', NOTE+'/n/n456'
        self.network.routes.update({
            ambiguous: document(ambiguous, 'AKB48の歌唱とグループ', 'AKB48の歌唱と振付を見返す。グループを順に聴き直す。'),
            positive: document(positive, '前田敦子の歌唱について', POSITIVE),
        })
        worker = self.archive(self.note)
        worker.enqueue('note', [{'url': ambiguous}, {'url': positive}])
        worker.admit()
        report = worker.run('review', 1)
        self.assertEqual(report['articles']['deferred_pending'], 1)
        self.assertEqual(report['articles']['published'], 1)
        write(self.root/'state/review.json', [])
        worker = self.archive(self.note, day=1)
        report = worker.run('review', 1)
        self.assertEqual(report['articles']['pending'], 1)
        self.assertEqual(self.network.requested.count(ambiguous), 1)

    def test_review_flag_prevents_automatic_publication_for_mixed_diary(self):
        url = NOTE+'/n/n123'
        self.network.routes[url] = document(url, '12月15日・日記', POSITIVE)
        worker = self.archive(self.note)
        worker.enqueue('note', [{'url': url}])
        worker.admit()
        report = worker.run('review', 1)
        self.assertEqual(report['articles']['pending'], 1)
        with patch.dict('os.environ', {'AUTHOR_ARCHIVE_DATABASE': str(self.database)}):
            records = {}
            import_outcomes(self.root, records, [self.note], {})
        apply(records, [self.note], [], {}, self.tax, settings=self.settings, now=NOW)
        self.assertEqual(records[url]['status'], 'pending')
        self.assertEqual(records[url]['reason'], 'archive_mixed_diary_needs_confirmation')

    def test_normal_catalog_release_reuses_dated_evidence_and_person_search(self):
        new = NOTE+'/n/n456'
        self.network.routes[new] = document(new, '前田敦子の歌唱について', POSITIVE)
        worker = self.archive(self.note)
        worker.enqueue('note', [{'url': new}])
        worker.admit()
        worker.run('review', 1)
        records = {}
        with patch.dict('os.environ', {'AUTHOR_ARCHIVE_DATABASE': str(self.database)}):
            receipt = import_outcomes(self.root, records, [self.note], {})
        self.assertEqual(receipt['urls'], [new])
        apply(records, [self.note], [], {}, self.tax, settings=self.settings, now=NOW)
        self.assertEqual(records[new]['status'], 'archive')
        release_archives(records, NOW, daily_limit=3, author_limit=1, archive_limit=1)
        apply(records, [self.note], [], {}, self.tax, settings=self.settings, now=NOW)
        row = records[new]
        self.assertEqual(row['status'], 'published')
        self.assertEqual(row['published_at'], DATE)
        self.assertEqual(row['site_added_at'], NOW.isoformat())
        self.assertTrue(row['person_ids'])
        self.assertIn('performance', row['topic_ids'])
        self.assertIn('akb48', row['group_ids'])
        ingest(records, [{'url': new+'?utm_source=rss', 'title': row['title'], 'published_at': DATE, 'text': ''}], self.note)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[new]['origin'], 'author-archive')
        self.assertIn('page_evidence', records[new])

    def test_archive_release_progresses_after_existing_daily_limit_is_used(self):
        approved = {'author_id': 'normal', 'status': 'published', 'archive_released_on': NOW.date().isoformat()}
        discovered = {'author_id': 'other', 'origin': 'author-archive', 'status': 'archive', 'published_at': DATE}
        more_rss = {'author_id': 'rss', 'origin': 'rss', 'status': 'archive', 'published_at': DATE}
        rows = {'approved': approved, 'discovered': discovered, 'rss': more_rss}
        self.assertEqual(release_archives(rows, NOW, daily_limit=1, author_limit=5, archive_limit=1), 1)
        self.assertIn('archive_released_on', discovered)
        self.assertNotIn('archive_released_on', more_rss)

    def test_person_focus_titleless_comparison_and_generic_reaction(self):
        from archive_person_focus import assess as focus, hint
        from autopublication import Classifier
        classifier = Classifier(self.tax)
        def judge(title, body):
            ev = classifier.assess(title, body, origin='page')
            return focus(classifier, title, body, (), ev)
        good = judge('ステージを見返して', 'AKB48の前田敦子の視線が一拍遅れる。前田敦子の歌声は抑えた発声で余韻が残る。')
        self.assertEqual(good['label'], 'A')
        self.assertTrue(good['person_ids'])
        bad = judge('前田敦子の誕生日おめでとう', '前田敦子が大好き。AKB48最高。可愛い。')
        self.assertEqual(bad['label'], 'C')
        self.assertFalse(bad['person_ids'])
        self.assertGreater(hint(classifier, '前田敦子の歌唱について')[0], 0)
        self.assertEqual(hint(classifier, '前田敦子の出演情報')[0], 0)

    def test_person_focus_title_anchored_surname_and_transcript(self):
        from archive_person_focus import assess as focus
        from autopublication import Classifier
        c = Classifier(self.tax)
        title = '前田敦子の表現について'
        body = 'AKB48で前田さんの歌声が揺れる。前田さんの表情が変わる理由は視線の動きだと思う。前田さんの発言にも変化がある。'
        ev = c.assess(title,body,origin='page')
        self.assertEqual(focus(c,title,body,(),ev)['label'],'A')
        transcript = 'ラジオのコメントを文字起こししました。'+body
        ev = c.assess(title,transcript,origin='page')
        self.assertEqual(focus(c,title,transcript,(),ev)['label'],'C')

    def test_person_archive_duplicate_body_without_duplicate_url(self):
        worker = self.archive(self.note)
        first, second = NOTE+'/n/n123', NOTE+'/n/n456'
        body = POSITIVE * 5
        for url in (first,second):
            self.network.routes[url] = document(url,'前田敦子の歌唱について',body)
            worker.enqueue('note',[{'url':url}])
        worker.admit()
        report = worker.run('review',1)
        self.assertEqual(report['this_run']['body_duplicates'],1)
        self.assertEqual(report['articles']['published'],1)

    def test_person_priority_keeps_unknown_title_fifo_reserve(self):
        worker = self.archive(self.note)
        worker.cfg['daily_candidates'] = 16
        for i in range(8):
            worker.enqueue('note', [{'url': NOTE+'/n/n'+str(i), 'title':
                           None if i < 4 else '前田敦子の歌唱について'}])
        worker.refresh_hints()
        worker.admit()
        queued = list(worker.db.execute("SELECT title FROM articles WHERE stage='queued'"))
        self.assertEqual(len(queued), 4)
        self.assertEqual(sum(bool(r['title']) for r in queued), 3)
        self.assertEqual(worker.counters['metadata_person_candidates'], 3)

    def test_central_pending_upgrade_is_bounded_and_race_safe(self):
        url = NOTE+'/n/n123'
        self.network.routes[url] = document(url, '前田敦子の歌唱について', POSITIVE)
        pending = {'url':url,'author_id':'note','title':'前田敦子の歌唱について',
                   'published_at':DATE,'origin':'author-archive','status':'pending',
                   'decision':{'method':'automatic'},'reason':'no_verifiable_observation_uncertain',
                   'archive_review_required':True,'archive_review_reason':'no_verifiable_observation_uncertain'}
        write(self.root/'state/review.json',[pending])
        worker = self.archive(self.note)
        result = worker.run('review', 1)
        self.assertEqual(result['this_run']['central_person_auto_approved'], 1)
        worker.run('review', 1)
        self.assertEqual(self.network.requested.count(url), 1)
        with patch.dict('os.environ', {'AUTHOR_ARCHIVE_DATABASE':str(self.database)}):
            changed = {url:dict(pending,status='published')}
            self.assertEqual(import_outcomes(self.root,changed,[self.note],{})['urls'],[])
            records = {url:dict(pending)}
            self.assertEqual(import_outcomes(self.root,records,[self.note],{})['urls'],[url])
        self.assertNotIn('archive_review_reason',records[url])
        apply(records,[self.note],[],{},self.tax,settings=self.settings,now=NOW)
        self.assertEqual(records[url]['status'],'archive')

    def test_dated_news_reprint_requires_independent_writing(self):
        report = '短い前置き\n《元記事の見出し》\n' + ('開催日時と出演者一覧を発表した。' * 10)
        credit = '\n（2014/3/19-06:01 スポーツ報知）'
        self.assertTrue(news_reprint(report + credit + '\n書き手のSimplogを見る'))
        self.assertFalse(news_reprint(report + credit + '\nここから私自身の観察を書く。'))

    def test_invalid_sitemap_and_robots_never_fetch_restricted_paths(self):
        url = 'https://note.com/writer/archives'
        responses = []
        def fetch(url, *_args, **_kwargs):
            responses.append(url)
            return b'User-agent: *\nDisallow: /*/archives\nDisallow: /api/*', {}
        network = PublicNetwork(fetcher=fetch)
        with self.assertRaises(RobotsDenied):
            network.get(url)
        self.assertEqual(responses, ['https://note.com/robots.txt'])
        with self.assertRaises(ValueError):
            sitemap(b'<!DOCTYPE test [<!ENTITY e "bad">]><urlset/>')
        with self.assertRaises(ValueError):
            sitemap(b'<html>changed provider format</html>')
        self.assertEqual(self.archive(self.note).run('discover', 1)['this_run']['discovered'], 0)

    def test_supported_archive_url_shapes(self):
        cases = [
            ('ameba', 'https://ameblo.jp/writer', '/writer/entrylist.html', '/writer/entry-123.html'),
            ('FC2ブログ', 'https://example.blog.fc2.com', '/blog-date-201501.html', '/blog-entry-123.html'),
            ('livedoor Blog', 'https://example.blog.jp', '/archives/2015-01.html', '/archives/123.html'),
            ('Blogger', 'https://writer.blogspot.com', '/search?updated-max=2015', '/2015/01/old-post.html'),
            ('WordPress', 'https://examplesite.jp', '/wp-sitemap.xml', '/archive-essay'),
            ('個人ブログ', 'https://examplesite.jp', '/page/2', '/posts/essay'),
            ('商業媒体・専門資料', 'https://example.jp/author/123', '/author/123', '/articles/-/123'),
        ]
        for label, home, path, article in cases:
            with self.subTest(label=label):
                url, published = 'https://' + home.split('/')[2] + path, 'https://' + home.split('/')[2] + article
                body = map_of('urlset', published) if path.endswith('.xml') else f'<a href="{published}">過去記事</a>'.encode()
                rows, _, _ = listing(source(label, home, label), url, FixtureNetwork({url: body}))
                self.assertEqual(rows, [{'url': published}])

    def test_index_100000_rows_lookup_without_loading_catalog(self):
        def url(i):
            return NOTE+f'/n/n{i:06}'
        write_index(self.root, ({'url': url(i), 'author_id': 'note', 'status': 'pending'} for i in range(100_000)))
        index = CatalogIndex(self.root)
        self.addCleanup(index.close)
        started = time.monotonic()
        self.assertTrue(all(url(i) in index for i in range(0, 100_000, 51)))
        self.assertNotIn(url(100_000), index)
        self.assertEqual(len(index.mapping), 3_200_000)
        self.assertLess(time.monotonic() - started, 5)


if __name__ == '__main__':
    unittest.main()
