import pathlib, sys, unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
from autopublication import Classifier
from feed import ROOT,read
from people import load_people

class EditorialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tax=read(ROOT/'config/taxonomy.json',{})
        cls.cl=Classifier(tax,load_people(ROOT,tax))
    def check(self,title,body,wanted,**kw):
        e=self.cl.assess(title,body,origin='page',**kw)
        self.assertEqual(e['editorial']['class'],wanted,e)
        self.assertNotIn('text',e)
    def test_short_observation(self):
        self.check('AKB48備忘録','間を一拍ずらすダンスが独特だ。','B')
    def test_title_is_not_analysis(self):
        self.check('AKB48徹底考察：出演情報まとめ','開催日時は12月10日。出演者一覧は公式発表です。','D')
    def test_interview(self):
        self.check('AKB48 インタビュー','インタビューで聞いた。\n―歌唱について？\n回答：表情を変えた。\n―なぜ？','C')
    def test_news_and_praise(self):
        self.check('AKB48のライブ感想','AKB48のライブに行った。最高だった。楽しかった。','D')
    def test_context_without_group_title(self):
        self.check('ふたつの距離','AKB48の歌唱は声が重なるが、櫻坂46は声を抑える。だからカメラの距離が違って見える。','A')
    def test_missing_body(self):
        self.check('AKB48の考察','','E')
    def test_paid_preview(self):
        self.check('AKB48の考察','開催日時は12月10日。','E',truncated=True)

    def test_interview_about_interview_is_critique(self):
        self.check('前田敦子の取材を通して見えた魅力','インタビューを読み、前田敦子の演技は視線を外すことで距離を作ると思った。','A')
    def test_setlist_with_observation(self):
        self.check('AKB48 セットリスト 感想','曲順はA、B、C。歌唱は前半と後半で声が重なる。だから公演の印象が変わった。','B')
