import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from archive_backfill import listing, usable
from archive_records import apply_person_reviews, archive_batches
from article_page import Page
from build import FIELDS, write_article_data
from feed import write
from people import PersonIndex
from publication import taxonomy_hash


class ArchiveRecordsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.source = {'id': 'writer', 'url': 'https://note.com/writer'}
        self.row = {
            'author_id': 'writer', 'url': 'https://note.com/writer/n/nabc',
            'title': '過去記事', 'published_at': '2024-04-02', 'verified_at': '2026-12-03',
            'verification': 'checked', 'classification': {'category_ids': ['culture']},
        }
        write(self.root / 'config/archive/batch.json', [self.row])
        self.url = self.row['url']

    def load(self, records=None, moderation=None):
        return archive_batches(self.root, records or {}, [self.source], [], moderation or {})

    def test_review_uses_original_article_date_and_keeps_existing_title(self):
        records = {self.url: {'author_id': 'writer', 'status': 'archive', 'title': '改題後'}}
        articles, moderation = self.load(records)
        self.assertEqual(articles[0]['published_at'], '2024-04-02')
        self.assertEqual(articles[0]['verified_at'], '2026-12-03')
        self.assertEqual(records[self.url]['title'], '改題後')
        self.assertEqual(moderation['articles'][self.url]['reviewed_title'], '過去記事')

    def test_explicit_exclusion_and_blocks_take_priority(self):
        for moderation in (
            {'articles': {self.url + '?utm_source=rss': {'status': 'excluded'}}},
            {'blocked_urls': [self.url]},
        ):
            articles, _ = self.load(moderation=moderation)
            self.assertEqual(articles, [])

    def test_current_publication_and_existing_exclusion_take_priority(self):
        for status in ('published', 'excluded'):
            records = {self.url: {'author_id': 'writer', 'status': status, 'decision': {'method': 'automatic'}}}
            articles, _ = self.load(records)
            self.assertEqual(articles, [])
        # An archive published through its reviewed metadata stays approved on rebuild.
        records = {self.url: {'author_id': 'writer', 'status': 'published', 'decision': {'method': 'human'}}}
        articles, _ = self.load(records)
        self.assertEqual(len(articles), 1)

    def test_manually_classified_archive_groups_preserve_feed_evidence(self):
        base = {'groups': [{'id': 'old', 'search_only': True}]}
        group = {'id': 'historical', 'search_only': True, 'archive_only': True}
        self.assertEqual(taxonomy_hash(base), taxonomy_hash({'groups': [*base['groups'], group]}))
        active = dict(group, search_only=False)
        self.assertNotEqual(taxonomy_hash(base), taxonomy_hash({'groups': [*base['groups'], active]}))

    def test_signed_archive_author_correction_requires_matching_prior_record(self):
        corrected = {**self.row, 'corrects_author_id': 'old', 'byline': '確認した署名'}
        write(self.root / 'config/archive/batch.json', [corrected])
        for origin in ('manual', 'rss'):
            with self.subTest(origin=origin):
                previous = {**self.row, 'author_id': 'old', 'origin': origin,
                            'status': 'published', 'decision': {'method': 'human'}}
                additions, _ = self.load({self.url: previous})
                if origin == 'manual':
                    self.assertEqual(previous['author_id'], 'writer')
                    self.assertEqual(previous['byline'], '確認した署名')
                    self.assertNotIn('corrects_author_id', additions[0])
                else:
                    self.assertEqual(previous['author_id'], 'old')
                    self.assertEqual(additions, [])

    def test_subject_review_updates_only_matching_published_metadata(self):
        tax = {'members': [{'id': 'person', 'name': '山田次郎', 'group_ids': []}],
               'topics': [{'id': 'member'}, {'id': 'media'}],
               'groups': [{'id': 'known', 'category_id': 'culture'}]}
        write(self.root / 'config/person-subjects/batch.json', [
            {**self.row, 'person_ids': ['person'], 'topic_ids': ['media'], 'add_group_ids': ['known']}
        ])
        decision = {'method': 'human', 'reason': 'previous decision'}
        for status, title in [('published', '過去記事'), ('published', '改題後'), ('excluded', '過去記事')]:
            with self.subTest(status=status, title=title):
                article = {**self.row, 'status': status, 'title': title, 'topic_ids': [], 'decision': decision}
                apply_person_reviews(self.root, {self.url: article}, PersonIndex(tax), tax)
                self.assertEqual(article['status'], status)
                self.assertEqual(article['decision'], decision)
                if status == 'published' and title == '過去記事':
                    self.assertEqual(article['person_ids'], ['person'])
                    self.assertEqual(article['group_ids'], ['known'])
                    self.assertEqual(article['category_ids'], ['culture'])
                    self.assertEqual(article['topic_ids'], ['media', 'member'])
                else:
                    self.assertNotIn('person_ids', article)
                    self.assertNotIn('group_ids', article)


    def test_legacy_pages_use_the_visible_publication_day(self):
        entries = [
            ('https://sample.blog.fc2.com/blog-entry-12.html',
             '<span class="blog_content_date"><span>2006</span>/<span>11</span>/<span>03</span>23:37</span>'
             '<div class="blog_entry_body">ステージについて</div>', '2006-11-03'),
            ('https://sample.tea-nifty.com/pine/2005/12/article.html',
             '<h2>2005年12月27日 (火)</h2><div class="entry-body">ステージについて</div>', '2005-12-27'),
        ]
        for url, markup, day in entries:
            with self.subTest(url=url):
                self.assertEqual(Page(url, markup).article()[:2], ('ステージについて', day))
                without_day = '<div class="entry-body">2005年12月25日公演について</div>'
                self.assertIsNone(Page(url, without_day).article()[1])

    def test_legacy_blog_lists_are_distinct_from_article_links(self):
        source = {'url': 'https://sample.tea-nifty.com/pine', 'platform': 'ココログ'}

        class Example:
            def get(self, url):
                return (b'<a href="/pine/2005/12/index.html">Dec</a>'
                        b'<a href="/pine/2005/12/article.html">Essay</a>'
                        b'<a href="/other/2005/12/article.html">Other</a>'), {}

        items, links, _, _ = listing(source, source['url'], Example())
        self.assertEqual(items, [{'url': source['url'] + '/2005/12/article.html'}])
        self.assertEqual(links, [source['url'] + '/2005/12/index.html'])
        self.assertFalse(usable(links[0], source))

    def test_public_archive_chunks_and_author_data_keep_every_row_in_order(self):
        output = self.root / 'dist'
        (output / 'authors').mkdir(parents=True)
        records = [
            {field: (self.row['published_at'] if field == 'published_at' else index)
             for field in FIELDS}
            for index in range(4350)
        ]
        own = records[300:302]
        parts = write_article_data(output, records, {'writer': own, 'empty': []})
        self.assertEqual(len(parts), 3)

        def rows(path):
            script = (output / path).read_text()
            return json.loads(script.split('=', 1)[1].strip().removesuffix(';'))

        flat = [record for path in parts for record in rows(path)]
        self.assertEqual([r[0] for r in flat], list(range(300, 4350)))
        self.assertEqual(flat[0][FIELDS.index('published_at')], '2024-04-02')
        self.assertEqual(rows('authors/writer.js'), flat[:2])
        self.assertFalse((output / 'authors/empty.js').exists())
