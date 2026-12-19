import datetime as dt
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
from autopublication import VERSION
from editorial import RULE_VERSION
from note_popular_import import import_popular, popular_sources, revise_previous
from publication import digest, taxonomy_hash


class NotePopularImportTests(unittest.TestCase):
    def test_current_evidence_ownership_moderation_and_nondestructive_import(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            path = root / 'config/note-popular/batch.json'
            path.parent.mkdir(parents=True)
            now = dt.datetime.now(dt.timezone.utc)
            date = now.date().isoformat()
            taxonomy = {'groups': []}
            settings = {'enabled': True, 'autonomous': True}
            source = {'id':'writer', 'url':'https://note.com/writer','enabled':True}
            def row(key, author='writer', **extra):
                title = f'考察 {key}'
                return dict(url=f'https://note.com/{author}/n/n{key:012x}',title=title,author_id='writer',
                            published_at=date,page_evidence={
                                'version':VERSION,'taxonomy_hash':taxonomy_hash(taxonomy),
                                'title_hash':digest(title),'body_hash':digest(title+' body'),'body_length':800,
                                'result':'published','reason':'contextual_interpretation',
                                'editorial':{'version':RULE_VERSION,'class':'A','body_status':'public_body'}},
                            **extra)
            approved, existing, blocked, stale, writer_missing = [row(i) for i in range(1,6)]
            pending = row(6,archive_review_required=True,archive_review_reason='requires_editor')
            stale['page_evidence']['taxonomy_hash'] = 'outdated'
            writer_missing['url'] = writer_missing['url'].replace('/writer/', '/other/')
            path.write_text(json.dumps({'date':date,'sources':[source],
                                        'approved':[approved,existing,blocked,stale,writer_missing],
                                        'pending':[pending]}))
            previous = {'url':existing['url'].replace('/writer/', '/old_handle/'),'status':'excluded'}
            records = {previous['url']:previous}
            moderation = {'blocked_urls':[blocked['url']]}
            self.assertEqual(list(popular_sources(root)), [source])
            self.assertEqual(import_popular(root,records,[source],moderation,taxonomy,settings,now),
                             {'approved':1,'pending':1})
            self.assertEqual(set(records), {previous['url'],approved['url'],pending['url']})
            self.assertEqual(records[approved['url']]['archive_released_on'],date)
            self.assertTrue(records[pending['url']]['archive_review_required'])
            self.assertEqual(import_popular(root,records,[source],moderation,taxonomy,settings,now), {})

    def test_revisions_only_change_matching_popular_batch_records(self):
        today = dt.datetime.now(dt.timezone.utc).date()
        taxonomy = {'groups':[{'id':'correct','category_id':'jp-female'}], 'members':[], 'songs':[]}
        fingerprint = taxonomy_hash(taxonomy)
        title = 'ライブで聴いた声'
        url = 'https://note.com/writer/n/n000000000001'
        ev = {'version':VERSION,'taxonomy_hash':fingerprint,'title_hash':digest(title),'body_hash':'abc',
              'classification':{'group_ids':['old'], 'category_ids':['culture']}}
        row = {'url':url,'title':title,'page_evidence':ev,'discovery_channel':'note-popular-tag'}
        revision = {'url':url,'title':title,'body_hash':'abc','group_ids':['correct']}
        records = {url:row}
        moderation = {'articles':{url:{'status':'pending'}}}
        self.assertFalse(revise_previous(records,moderation,[revision],taxonomy,fingerprint,today))
        self.assertFalse(revise_previous(records,{},[{**revision,'body_hash':'stale'}],taxonomy,fingerprint,today))
        self.assertEqual(revise_previous(records,{},[revision],taxonomy,fingerprint,today), {'revised':1})
        self.assertEqual(ev['classification']['group_ids'],['correct'])
        self.assertEqual(ev['classification']['category_ids'],['jp-female'])
