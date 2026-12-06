from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from person_pages import JST, SAKAMICHI, generate, sitemap, title_subjects

BASE = 'https://example.com/project'
GROUPS = {'a': 'グループA', 'b': 'グループB'}
PEOPLE = [
    {'id': 'current', 'name': '試験花子', 'groups': {'a': {}}},
    {'id': 'former', 'name': '試験美子', 'aliases': ['旧芸名'], 'groups': {'a': {'status': 'former'}, 'b': {}}},
    {'id': 'unlisted', 'name': '未収録花子', 'groups': {}},
]


def article(i, *, person='current', author=None, url=None):
    author = author or ('a' if i % 2 else 'b')
    return {'id': str(i), 'writer': author, 'author_id': author, 'people': [person],
            'title': '<記事>歌唱論', 'url': url or f'https://note.com/example/n/n{i}',
            'published_at': f'{2000 + i}-01-01', 'groups': ['a'], 'topics': ['歌唱論']}


class PersonPages(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ('style.css', 'people.css', 'people.js', 'analytics.js'):
            (self.root / name).touch()
        self.day = datetime(2026, 12, 6, tzinfo=JST)
        self.tomorrow = datetime(2026, 12, 7, tzinfo=JST)

    def test_output_dedup_quality_and_persistent_urls(self):
        rows = [article(i) for i in range(5)] + [
            article(0, url='https://www.note.com/example/n/n0/?utm_source=share'),
            article(2, person='former'),
        ]
        eligible, state, active, groups = generate(
            self.root, BASE, '試験サイト', PEOPLE, rows, GROUPS, {}, now=self.day)
        self.assertEqual(eligible, [(BASE + '/people/current/', '2026-12-06')])
        self.assertEqual(active, {'current', 'former'})
        self.assertEqual(groups, {'a', 'b'})
        main = (self.root / 'people/current/index.html').read_text()
        self.assertIn('試験花子の考察記事（歌唱論）', main)
        self.assertEqual(main.count('&lt;記事&gt;'), 5)
        self.assertNotIn('noindex', main)
        self.assertIn('2人', main)
        tiny = (self.root / 'people/former/index.html').read_text()
        self.assertIn('noindex,follow', tiny)
        self.assertIn('旧芸名', tiny)
        self.assertIn('グループA（旧所属）', tiny)
        self.assertFalse((self.root / 'people/unlisted/index.html').exists())
        _, stable, *_ = generate(self.root, BASE, '試験サイト', PEOPLE,
                                 rows, GROUPS, state, now=self.tomorrow)
        self.assertEqual(stable, state)
        _, changed, *_ = generate(self.root, BASE, '試験サイト', PEOPLE,
                                  rows[:-1], GROUPS, state, now=self.tomorrow)
        self.assertEqual(changed['former']['lastmod'], '2026-12-07')
        self.assertTrue((self.root / 'people/former/index.html').is_file())

    def test_cross_site_identity_and_sitemap_split(self):
        rows = [article(i) for i in range(11)]
        import json
        generate(self.root, SAKAMICHI, '坂道', PEOPLE, rows, GROUPS, {}, now=self.day)
        coverage = json.loads((self.root / 'people/coverage.json').read_text())
        eligible, *_ = generate(self.root, BASE, '全般', PEOPLE, rows, GROUPS, {},
                                sister=coverage, now=self.day)
        self.assertEqual(eligible, [])
        html = (self.root / 'people/current/index.html').read_text()
        self.assertIn(f'rel="canonical" href="{SAKAMICHI}/people/current/"', html)
        self.assertNotIn('noindex', html)
        eligible, *_ = generate(self.root, BASE, '全般', PEOPLE, rows + [article(20), article(21)],
                                GROUPS, {}, sister=coverage, now=self.day)
        self.assertEqual(eligible, [(BASE + '/people/current/', '2026-12-06')])
        sitemap(self.root, BASE, eligible + [(BASE + '/people/', '')], max_urls=1)
        self.assertTrue(ET.parse(self.root / 'sitemap.xml').getroot().tag.endswith('sitemapindex'))
        self.assertIn('2026-12-06', (self.root / 'sitemap-part-1.xml').read_text())
        with self.assertRaises(ValueError):
            sitemap(self.root, BASE, eligible + eligible)
        with self.assertRaises(ValueError):
            sitemap(self.root, BASE, [(BASE + '/people/missing/', '')])

    def test_context_and_comparison(self):
        identities = {'a': ['藤吉夏鈴'], 'b': ['森田ひかる']}
        self.assertEqual(title_subjects('藤吉夏鈴と森田ひかるの表現を比較', identities, str.casefold), {'a', 'b'})
        self.assertEqual(title_subjects('藤吉夏鈴担が選ぶ櫻坂の名曲', identities, str.casefold), set())
        self.assertEqual(title_subjects('出演者一覧 藤吉夏鈴・森田ひかる', identities, str.casefold), set())


if __name__ == '__main__':
    unittest.main()
