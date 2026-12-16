import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from feed import write
from idol_coverage import LINEUPS, TifLineup, coverage, refresh_tif


class CoverageTests(unittest.TestCase):
    def test_references_do_not_fill_gaps_and_person_tags_are_counted_separately(self):
        groups = [{'id': 'band', 'sources': ['https://example.org/lineup']}]
        people = [{'id': 'artist', 'groups': ['band'], 'sources': ['https://example.org/artist']}]
        records = [
            {'url': 'https://example.org/reference', 'status': 'reference',
             'group_ids': ['band'], 'person_ids': ['artist']},
            {'url': 'https://example.org/essay', 'status': 'published', 'author_id': 'writer',
             'group_ids': ['band']},
        ]
        report = coverage({'groups': groups}, {'artist': {}}, records, groups, people, {})
        group = report['groups'][0]
        self.assertEqual(group['catalog_by_status'], {'published': 1, 'reference': 1})
        self.assertEqual(group['essays'], 1)
        self.assertTrue(group['person_coverage_gap'])
        self.assertEqual(report['summary']['people']['total']['represented'], 0)

    def test_lineup_retry_preserves_last_snapshot_and_has_weekly_limit(self):
        self.assertEqual(TifLineup(b'<li data-artist-name="A &amp; B"></li>').names, {'A & B'})
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = {'year': 2026, 'names': ['Old']}
            write(root / LINEUPS, {'year': 2026, 'attempted_on': '2026-07-15', 'snapshot': snapshot})

            class Network:
                calls = 0

                def get(self, url):
                    self.calls += 1
                    raise ValueError('temporarily unavailable')

            network = Network()
            report = refresh_tif(root, date(2026, 7, 23), network)
            self.assertEqual(report['snapshot'], snapshot)
            self.assertEqual(report['error'], 'temporarily unavailable')
            refresh_tif(root, date(2026, 7, 24), network)
            self.assertEqual(network.calls, 1)
