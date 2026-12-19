"""Conservative subject evidence for the existing writer archive (no AI/API)."""
import collections
import hashlib
import re

from editorial import ARTISTIC, OBSERVE, RELATION, QUOTE, UTILITY_TITLE
from people import EDITORIAL, LISTING, OFF_TOPIC

VERSION = 1
PERSON_DOMAIN = re.compile(r'言葉|発言|話し方|コメント|ブログ|ラジオ|関係性|成熟|成長|独立|転身|選択|キャリア|行動|立ち位置')
NON_ANALYSIS = re.compile(r'文字起こし|書き起こし|誕生日おめでとう|生誕お祝い|購入報告|出演情報|活動予定|プロフィール|文字起こし|写真まとめ|SNSまとめ|(?:熱愛|不倫|整形).{0,10}(?:疑惑|噂)')


def hint(classifier, title='', description='', tags=(), rarity=None):
    """Title/preview only: absence of a name is not negative evidence."""
    text = '\n'.join((title or '', description or '', ' '.join(tags or ())))
    groups = classifier.subjects(text)
    ids = classifier.people.hits(text, groups, subject=True)
    if not ids or LISTING.search(title or '') or NON_ANALYSIS.search(title or ''):
        return 0, []
    rarity = rarity or {}
    score = 3 + int(bool(EDITORIAL.search(text) or ARTISTIC.search(text)))
    score += int(min(rarity.get(i, 0) for i in ids) < 3)
    return score, sorted(ids)


def assess(classifier, title, body, tags, evidence):
    """Separate person subject confidence from site editorial eligibility.

    Only the shared dictionary supplies identities. A requires an existing
    subject match plus locally attributable concrete evidence. General essays
    remain eligible under the existing editorial policy.
    """
    ed = evidence['editorial']
    cls = evidence['classification']
    titles = classifier.people.hits(title, classifier.subjects(title), subject=True)
    context = classifier.subjects(' '.join(tags)) | classifier.subjects(title)
    sections = [QUOTE.sub(' ', x).strip() for x in re.split(r'[。！？\n]+', body[:45000]) if x.strip()]
    # Resolve a repeated surname/honorific only within a title with exactly
    # one unambiguous full-name subject. Never add global short aliases.
    anchor = None
    if len(titles) == 1:
        ident = next(iter(titles))
        name = classifier.people.people[ident]['name']
        if re.fullmatch(r'[一-龯々]{4,}', name) and name in title:
            surname = name[:2]
            anchor = (ident, re.compile(re.escape(surname) + r'(?=くん|君|ちゃん|さん|氏|[がはのをにと])'))
    attributed = collections.Counter()
    observed = collections.Counter()
    concrete = collections.Counter()
    observed_sections = collections.defaultdict(list)
    first = {}
    for i, s in enumerate(sections):
        local = context | classifier.subjects(s)
        ids = classifier.people.hits(s, local, subject=True)
        if anchor and anchor[1].search(s):
            ids.add(anchor[0])
        for ident in ids:
            attributed[ident] += 1
            first.setdefault(ident, i)
            if (ARTISTIC.search(s) or PERSON_DOMAIN.search(s)) and (OBSERVE.search(s) or RELATION.search(s)):
                observed[ident] += 1
                observed_sections[ident].append(s)
                concrete[ident] += bool(OBSERVE.search(s))
    candidate = set(cls.get('person_ids', ())) | titles | {i for i,n in observed.items() if n >= max(2, len(sections)//12)}
    accepted = set()
    direct = set(cls.get('person_ids', ())) | ({anchor[0]} if anchor and observed[anchor[0]] >= 2 else set())
    for ident in direct:
        # The title or early/recurring local observations establish centrality.
        # A single concrete short observation may be sufficient.
        central = ident in titles or (first.get(ident, 99999) < 5 and
                                     (len(sections) <= 4 or attributed[ident] >= 2))
        sustained = observed[ident] >= max(2, len(sections)//12)
        if observed[ident] and (central or sustained) and (concrete[ident] or sustained):
            accepted.add(ident)
    unsuitable = bool(LISTING.search(title) or OFF_TOPIC.search(title) or UTILITY_TITLE.search(title))
    transcript = bool(re.search(r'文字起こししました|文字起こしをしました|書き起こしました', body[:1000]))
    if ed.get('class') in ('C', 'D') or unsuitable or transcript or (NON_ANALYSIS.search(title) and not accepted):
        label, reason, accepted = 'C', 'non_commentary_or_reference', set()
    elif accepted and ed.get('class') in ('A', 'B') and evidence.get('result') == 'published' and not evidence.get('truncated'):
        label, reason = 'A', 'attributed_concrete_person_analysis'
    elif candidate:
        label, reason, accepted = 'B', 'person_centrality_or_quality_uncertain', set()
    else:
        label, reason = 'C', 'no_established_person_subject'
    from archive_backfill import themes
    topic_ids = sorted({'member', *(topic for ident in accepted for section in observed_sections[ident]
                                    for topic in themes(section))}) if accepted else []
    return {'version': VERSION, 'label': label, 'person_ids': sorted(accepted),
            'candidates': sorted(candidate), 'reason': reason, 'topic_ids': topic_ids,
            'evidence_count': sum(observed[i] for i in accepted),
            'body_hash': evidence.get('body_hash'),
            'full_public_body_hash': hashlib.sha256(body.encode('utf-8')).hexdigest()}
