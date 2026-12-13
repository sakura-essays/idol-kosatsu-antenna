import datetime as dt
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
from autopublication import Classifier
from catalog import apply
from feed import ROOT, read, write
from network import Deferred, RobotsDenied
from person_discovery import (CHANNELS, HATENA_GROUP, OPEN_LIMIT, QUERIES, STATE, Discovery, merge_articles,
                              merge_sources, search_kind, search_query)
from person_roster import Roster, RosterLinks, RosterTable
from person_articles import RULE_VERSION
from publication import taxonomy_hash

HOME = 'https://note.com/essaywriter'
FIRST = HOME + '/n/n123'
SECOND = HOME + '/n/n456'
THIRD = HOME + '/n/n789'
DATE = '2026-01-03T00:00:00+00:00'


def entry(url, title, body, author='初めての書き手'):
    schema = json.dumps({'@type':'BlogPosting', 'headline':title, 'author':{'name':author},
                         'datePublished':DATE}, ensure_ascii=False)
    return (f'<link rel="canonical" href="{url}"><script type="application/ld+json">{schema}</script>'
            f'<div id="note-body"><p>{body}</p></div>').encode()


class FixtureNetwork:
    def __init__(self, routes):
        self.routes = routes
        self.requested = []

    def get(self, url, headers=None):
        self.requested.append(url)
        value = self.routes.get(url, b'')
        if isinstance(value, Exception):
            raise value
        return value, {}


class PersonDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.tax = read(ROOT/'config/taxonomy.json', {})
        self.tax['members'] = []
        self.fingerprint = taxonomy_hash(self.tax)
        self.classifier = Classifier(self.tax)
        self.now = dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)
        self.config = {'seeds':[{'name':'稲熊ひな', 'group_ids':['sakurazaka46']}]}
        write(self.root/'config/person-discovery.json', self.config)
        self.now_routes = {search_kind(CHANNELS[0], '稲熊ひな', ''):
                           (f'<a href="{FIRST}?utm_source=tag">発見</a>'
                            f'<a href="{FIRST}">重複</a><a href="{THIRD}">創作</a>').encode(),
                           search_kind(CHANNELS[1], '稲熊ひな', ''):b'',
                           search_kind(CHANNELS[2], '稲熊ひな', ''):b'<rss><channel/></rss>',
                           'https://query.wikidata.org/sparql':b'',
                           HATENA_GROUP:b'',
                           FIRST:entry(FIRST, '稲熊ひなはちいかわなのか',
                                       '稲熊ひなが黙った直後に視線だけを戻す座り方が好きだ。私はあの姿をもう一度見た。'),
                           SECOND:entry(SECOND, 'AKB48の公演で拾った声',
                                        'AKB48の劇場公演に行った。声の重なりで客席の聞こえ方が変わったと思う。'),
                           THIRD:entry(THIRD, '【夢小説】稲熊ひな', '稲熊ひなと僕の架空の恋。表情が好きだ。'),
                           HOME:b'', HOME+'/rss':(
                               '<rss><channel><title>初めての書き手</title>'
                               f'<item><title>AKB48の感想</title><link>{SECOND}</link></item></channel></rss>').encode()}
        self.network = FixtureNetwork(self.now_routes)

    def discovery(self, *, records=None, sources=(), moderation=None, now=None, network=None):
        return Discovery(self.root, records or {}, sources, self.tax, self.classifier,
                         self.fingerprint, now or self.now, moderation or {}, network or self.network)

    def test_automatic_name_only_discovery_and_writer_promotion(self):
        d = self.discovery()
        d.roster.refresh = lambda *_: None
        report = d.run()
        self.assertEqual(report['new_writers'], 1)
        self.assertEqual(report['person_articles_added'], 1)
        self.assertEqual(report['archive_articles_added'], 1)
        self.assertEqual(report['new_continuous_writers'], 1)
        self.assertEqual(report['statuses_cumulative']['excluded'], 1)
        self.assertEqual(d.writers['note.com/essaywriter']['feed'], HOME+'/rss')
        articles = {}
        sources = []
        merge_sources(sources, d.writers)
        self.assertEqual(merge_articles(articles,sources,d.state,self.fingerprint), 2)
        apply(articles, sources, [], {}, self.tax, settings={'autonomous':True, 'enabled':True}, now=self.now,
              people=d.classifier.people)
        self.assertEqual(articles[FIRST]['status'], 'archive')
        articles[FIRST]['archive_released_on'] = self.now.date().isoformat()
        apply(articles, sources, [], {}, self.tax, settings={'autonomous':True, 'enabled':True}, now=self.now,
              people=d.classifier.people)
        self.assertEqual(articles[FIRST]['status'], 'published')
        self.assertEqual(articles[FIRST]['group_ids'], [])
        self.assertEqual(articles[FIRST]['person_ids'], d.queue[FIRST]['people'])
        self.assertEqual(merge_articles(articles,sources,d.state,self.fingerprint), 0)
        self.assertEqual(self.discovery().run(), report)

    def test_reference_is_archived_without_promoting_essay_writer(self):
        self.now_routes[FIRST] = entry(FIRST, '稲熊ひなインタビュー',
                                       'インタビューで聞いた。<br>―歌唱について？<br>本人：表情を変えた。<br>―なぜ？')
        d = self.discovery()
        d.roster.refresh = lambda *_: None
        d.run()
        self.assertEqual(d.queue[FIRST]['status'],'reference')
        self.assertEqual(d.accepted[FIRST]['page_evidence']['editorial']['class'],'C')
        self.assertFalse(d.archives.get('note.com/essaywriter',{}).get('qualified'))

    def test_same_name_other_person_does_not_publish(self):
        self.now_routes[FIRST] = entry(FIRST, '稲熊ひなの一日',
                                       '稲熊ひな選手が陸上大会で走った。表情の変化が面白いと思う。')
        d = self.discovery()
        d.roster.refresh = lambda *_: None
        d.run()
        self.assertNotIn(FIRST, d.accepted)
        self.assertEqual(d.queue[FIRST]['status'], 'pending')

    def test_blocked_writer_and_explicit_exclusion(self):
        for moderation in ({'blocked_urls':[FIRST+'?utm_source=x']},
                           {'blocked_authors':[HOME]},
                           {'articles':{FIRST:{'status':'excluded'}}}):
            with self.subTest(moderation=moderation):
                (self.root/STATE).unlink(missing_ok=True)
                d = self.discovery(moderation=moderation)
                d.roster.refresh = lambda *_: None
                d.run()
                self.assertNotIn(FIRST, d.queue)
                self.assertFalse(d.writers)

    def test_missing_body_weekly_retry_and_bounded_dead_letter(self):
        self.now_routes[FIRST] = entry(FIRST, '稲熊ひなはちいかわなのか', '')
        d = self.discovery()
        d.roster.refresh = lambda *_: None
        d.run()
        self.assertEqual(d.queue[FIRST]['attempts'], 1)
        for days, attempts, status in ((1,1,'pending'),(7,2,'pending'),(14,3,'closed'),(22,3,'closed')):
            retry = self.discovery(now=self.now+dt.timedelta(days=days))
            retry.roster.refresh = lambda *_: None
            retry.run()
            self.assertEqual(retry.queue[FIRST]['attempts'], attempts)
            self.assertEqual(retry.queue[FIRST]['status'], status)
            self.assertNotIn(FIRST, retry.accepted)

    def test_network_denial_leaves_other_media_working_and_defers_on_budget(self):
        note = search_kind(CHANNELS[0], '稲熊ひな', '')
        hatena = search_kind(CHANNELS[2], '稲熊ひな', '')
        self.now_routes[note] = RobotsDenied('robots')
        self.now_routes[hatena] = (
            f'<rss><channel><item><title>稲熊ひな</title><link>{FIRST}</link></item></channel></rss>').encode()
        self.now_routes[FIRST] = Deferred('budget')
        d = self.discovery()
        d.roster.refresh = lambda *_: None
        report = d.run()
        self.assertIn('note-person:RobotsDenied', report['errors'])
        self.assertEqual(d.queue[FIRST]['status'], 'pending')
        self.assertNotIn('attempts', d.queue[FIRST])
        self.assertEqual(d.queue[FIRST]['channel'], 'hatena-bookmark-person')

    def test_roster_merges_verified_spelling_and_keeps_historical_member(self):
        state = {}
        r = Roster(state, self.tax, self.now)
        first = r.update('sakurazaka46','稲熊ひな','https://example.com/member/1',
                         reading='いなぐま ひな',relation={'status':'current'})
        self.assertEqual(first, r.update('sakurazaka46','稲熊 ひな','https://www.wikidata.org/wiki/Q1',
                                       qid='Q1',relation={'end':'2020-03-08','status':'former'}))
        self.assertEqual(r.people[first]['memberships']['sakurazaka46']['status'], 'current')
        self.assertEqual(r.people[first]['memberships']['sakurazaka46']['end'], '2020-03-08')
        self.assertEqual(r.people[first]['reading'], 'いなぐま ひな')
        parser = RosterLinks('https://example.com/roster',
                             '<a href="/member/1"><p>稲熊 ひな</p><p>いなぐま ひな</p></a>'.encode(),
                             r'/member/\d+')
        self.assertEqual(next(iter(parser.rows.values()))[0], '稲熊ひな')

    def test_reprint_and_merchandise_cannot_use_a_quote_as_original_voice(self):
        story = entry(FIRST, '稲熊ひな出演情報',
                      '稲熊ひなをテレビで見た。表情が好きだと感じる。').decode()
        self.now_routes[FIRST] = (story.replace('<p>', '<blockquote>以下ニュース記事の転載。')
                                  .replace('</p>', '</blockquote><p>番組の放送が決まった。</p>')).encode()
        self.now_routes[THIRD] = entry(THIRD, '稲熊ひな DVD BOX 限定特典',
                                       '私は表情の切り替わりを見るのが好きだと思いました。稲熊ひな最高。')
        d = self.discovery()
        d.roster.refresh = lambda *_: None
        d.run()
        self.assertEqual(d.queue[FIRST]['status'], 'excluded')
        self.assertEqual(d.queue[THIRD]['status'], 'excluded')
        self.assertFalse(d.writers)

    def test_revalidates_before_rereleasing_previous_person_discovery(self):
        d = self.discovery()
        d.roster.refresh = lambda *_: None
        d.run()
        d.state.pop('rule_version')
        d.state['accepted'][FIRST]['page_evidence'].pop('person_rule')
        d.save()
        self.now_routes[FIRST] = entry(FIRST, '稲熊ひなの実家はどこ？店の場所と父親の職業',
                                       '私は稲熊ひなの番組を見た。話し方が好きだと思う。')
        retry = self.discovery()
        retry.roster.refresh = lambda *_: None
        retry.run()
        self.assertEqual(retry.queue[FIRST]['status'], 'excluded')
        self.assertNotIn(FIRST, retry.accepted)

    def test_existing_backlog_is_processed_before_admitting_more(self):
        d = self.discovery()
        d.state.update(day='2026-11-29', rule_version=RULE_VERSION)
        for i in range(OPEN_LIMIT):
            url = f'https://note.com/olderwriter/n/n{i}'
            d.queue[url] = {'url':url, 'title':'未確認', 'people':[], 'status':'pending',
                            'candidate':{'id':'olderwriter', 'url':'https://note.com/olderwriter',
                                         'platform':'note', 'feed':None}, 'channel':'writer-archive',
                            'first_seen_at':self.now.isoformat()}
        d.save()
        retry = self.discovery()
        retry.roster.refresh = lambda *_: None
        report = retry.run()
        self.assertEqual(report.get('new_article_candidates', 0), 0)
        self.assertGreater(report['checked'], 0)
        self.assertNotIn(search_kind(CHANNELS[0], '稲熊ひな', ''), self.network.requested)

    def test_public_roster_keeps_named_history_without_birth_data(self):
        data = """<h2>元メンバー</h2><table>
          <tr><th>元</th><th>名前</th><th>ニックネーム</th><th>生年月日</th>
          <th>最終在籍日</th><th>備考</th></tr>
          <tr><td>AKB</td><td><a href="/前田敦子">前田敦子</a><br>（まえだ あつこ）</td>
          <td>あっちゃん</td><td>1991年7月10日</td><td>2012年8月27日</td><td></td></tr>
        </table>""".encode()
        [row] = RosterTable(data, 'unknown').rows
        self.assertEqual(row, ('前田敦子', 'まえだ あつこ', ['あっちゃん'], [],
                               {'status':'former', 'end':'2012-08-27'}))

    def test_one_article_is_publishable_without_a_feed(self):
        del self.now_routes[HOME+'/rss']
        d = self.discovery()
        d.roster.refresh = lambda *_: None
        d.run()
        self.assertIn(FIRST, d.accepted)
        self.assertIsNone(d.writers['note.com/essaywriter']['feed'])
        self.assertNotIn('continuously_collected', d.writers['note.com/essaywriter'])

    def test_formal_name_and_topic_lanes(self):
        person = {'name':'稲熊ひな','aliases':['稲熊 ひな']}
        generated = [search_query(person,i) for i in range(2*len(QUERIES))]
        self.assertEqual(generated[0], ('稲熊ひな',''))
        self.assertEqual(generated[2], ('稲熊 ひな',''))
        self.assertEqual({q for _,q in generated}, set(QUERIES))


if __name__ == '__main__':
    unittest.main()
