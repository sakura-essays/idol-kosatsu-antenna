import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from archive_records import archive_batches
from feed import write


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
