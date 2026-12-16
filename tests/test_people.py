import datetime as dt
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
from autopublication import Classifier
from catalog import apply
from collect import ingest
from feed import ROOT, read
from people import PersonIndex, load_people
from publication import taxonomy_hash


class PersonSubjectsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.taxonomy = read(ROOT / 'config/taxonomy.json', {})
        cls.people = load_people(ROOT, cls.taxonomy)
        cls.classifier = Classifier(cls.taxonomy, cls.people)

    def assess(self, title, body, *args, **kwargs):
        return self.classifier.assess(title, body, *args, **kwargs)

    def test_rss_name_only_commentary_spans_careers(self):
        cases = [
            ('藤吉夏鈴の「作品」をどう読むか', '藤吉夏鈴は最後に視線を外す。その間に私は違和感を覚えた。',
             '藤吉夏鈴'),
            ('前田敦子の演技', '前田敦子は声を抑えて演じる。台詞を言い切らない間が独特だ。',
             '前田敦子'),
            ('大野智のダンス', '大野智は足の動きと手の動きをずらす。その踊りが好きだ。',
             '大野智'),
            ('アイナ・ジ・エンドの歌声', 'アイナ・ジ・エンドが発声を抑える。息の混ぜ方が独特に聞こえた。',
             'アイナ・ジ・エンド'),
            ('松浦亜弥の昔と今', '松浦亜弥のデビュー時の歌声と近年のライブを比べると、歌い方が変わったと思う。',
             '松浦亜弥'),
            ('秋元康の作詞を読む', '秋元康の歌詞は問いで終わる。言い切らない歌詞に違和感を覚えた。',
             '秋元康'),
            ('MIKIKOの振付', 'MIKIKOの振付で、観客の視線が変わる。私は振付の間に魅力を感じた。',
             'MIKIKO'),
            ('セントチヒロ・チッチの歌唱', 'セントチヒロ・チッチの声が一瞬揺れる。歌声の変化が心に残る。',
             'CENT'),
        ]
        for title, body, name in cases:
            with self.subTest(title=title):
                result = self.assess(title, body, truncated=True)
                self.assertEqual(result['result'], 'published')
                self.assertEqual(result['legacy_reason'], 'original_person_commentary')
                names = [self.people.people[x]['name'] for x in result['classification']['person_ids']]
                self.assertEqual(names, [name])
                self.assertEqual(result['classification']['group_ids'],
                                 ['matsuura-aya'] if name == '松浦亜弥' else [])

    def test_nickname_in_cast_list_is_not_a_person_subject(self):
        matches = self.people.from_title("なぜ面白い？ キムタクら豪華共演をレビュー", [])
        self.assertNotIn("kimura-takuya", matches)

    def test_arashi_names_require_context_for_nicknames(self):
        self.assertEqual(self.people.hits('桜井翔'), {'sakurai-sho'})
        self.assertNotIn('ninomiya-kazunari', self.people.hits('ニノさんの新番組'))
        self.assertEqual(self.people.hits('ニノの歌声と松潤の演出', {'arashi'}),
                         {'ninomiya-kazunari', 'matsumoto-jun'})
        self.assertFalse({'ohno-satoshi', 'matsumoto-jun'} &
                         self.people.hits('大ちゃん、リーダー、MJ', {'arashi'}))

    def test_comparison_and_whitespace_spellings(self):
        result = self.assess('前田 敦子と藤吉夏鈴の演技を比べる',
                             '前田敦子の台詞を置く位置が独特で面白い。藤吉夏鈴の視線を外すタイミングも面白い。')
        self.assertEqual(result['result'], 'published')
        self.assertEqual({self.people.people[x]['name'] for x in result['classification']['person_ids']},
                         {'前田敦子', '藤吉夏鈴'})

    def test_homonym_incidental_fiction_and_advertising(self):
        cases = [
            ('研究者の前田敦子の発言', '前田敦子教授が研究室で実験結果を発表した。発言が面白い。'),
            ('映画の感想', '主演者の芝居は素晴らしく、台詞と演技がよかった。出演者に前田敦子もいる。'),
            ('前田敦子出演映画の感想', '主演者の演技に感動した。ラストの台詞が好き。前田敦子も出演した。'),
            ('【夢小説】大野智の歌声', '大野智の歌声が好きという設定の夢小説です。私と架空の恋。'),
            ('【PR】前田敦子 出演決定', 'ご予約は販売ページから。購入はこちら。'),
            ('秋元康以外の作詞曲まとめ', '曲と作詞者の一覧。秋元康以外の歌詞を集めました。'),
        ]
        for title, body in cases:
            with self.subTest(title=title):
                result = self.assess(title, body)
                self.assertNotEqual(result['result'], 'published')
                self.assertEqual(result['classification']['person_ids'], [])

    def test_same_normalized_name_requires_the_right_group(self):
        taxonomy = {'groups': [{'id':'one', 'name':'グループ甲', 'category_id':'culture'},
                               {'id':'two', 'name':'グループ乙', 'category_id':'culture'}],
                    'members': [{'id':'first', 'name':'芸能花子', 'group_ids':['one']},
                                {'id':'second', 'name':'芸能花子', 'group_ids':['two']}]}
        people = PersonIndex(taxonomy)
        self.assertEqual(people.hits('芸能花子'), set())
        self.assertEqual(people.hits('芸能花子', {'one'}), {'first'})

    def test_page_review_with_sales_footer_and_copied_news(self):
        title = '【役者解剖】錦戸亮が捨てたもの'
        body = ('錦戸亮の役者としての動きを見る。怒鳴る前に身体が答えを出す演技が独特だ。'
                '言葉より先に手が動く。その順番が視線を変える。\n購入はこちら')
        self.assertEqual(self.assess(title, body, origin='page')['result'], 'published')
        headline = '草彅剛のダンスにファンから反響'
        digest = '草彅剛のダンスにファンから反響。ファンが素晴らしいと絶賛。\nYahoo! ニュース 引用'
        self.assertEqual(self.assess(headline, digest, origin='page')['reason'], 'news_roundup')

    def test_evidence_rss_or_page_and_editorial_stop(self):
        url = 'https://note.com/person-example/n/n123'
        source = {'id':'writer', 'url':'https://note.com/person-example',
                  'feed':'https://note.com/person-example/rss', 'enabled':True, 'auto_class':'C'}
        now = dt.datetime.now(dt.timezone.utc)
        title = '前田敦子の演技'
        fingerprint = taxonomy_hash(self.taxonomy)
        records = {}
        ingest(records, [{'url':url, 'title':title, 'published_at':now.isoformat(),
                          'text':'前田敦子の影のある発声が好き。台詞を言わない時間が心に残る。', 'truncated':True}],
               source, classifier=self.classifier, fingerprint=fingerprint, now=now)
        old_page = dict(records[url]['auto_evidence'], result='pending', reason='insufficient_context',
                        origin='page', person_subject_rule=0)
        records[url]['page_evidence'] = old_page
        settings = {'autonomous':True, 'enabled':True}
        apply(records, [source], [], {}, self.taxonomy, settings=settings, now=now, people=self.people)
        self.assertEqual(records[url]['status'], 'published')
        self.assertEqual(records[url]['person_ids'], ['maeda-atsuko'])
        apply(records, [source], [], {'articles':{url:{'status':'excluded'}}}, self.taxonomy,
              settings=settings, now=now, people=self.people)
        self.assertEqual(records[url]['status'], 'excluded')
        self.assertNotIn('person_ids', records[url])
