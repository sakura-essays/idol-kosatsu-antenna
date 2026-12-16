"""Shared person identities and article-level matching for RSS, discovery and search."""
import collections
import re

from catalog import norm
from feed import read
from person_pages import INCIDENTAL_NAME, NON_EDITORIAL, title_subjects

SUBJECT_RULE = 2
KANJI = r'[一-龯々㐀-䶿豈-﫿𠀀-𪛖]'
EDITORIAL = re.compile(
    r'考察|批評|評論|分析|人物論|演技論|表現論|歌唱論|比較|キャリア|振り返|'
    r'魅力|違和感|という問い|とは何|なぜ|誰なのか|どこが|何を|の(?:話|記憶|変化|表現|演技|'
    r'歌唱|歌声|ダンス|振付|作詞|作曲|発言|視線|台詞|声|間|身体|仕草|仕事|選択|卒業|生き方)|'
    r'役者解剖|演技解説|ソロコン|ソロ公演|ライブレポ|卒業|感想|雑感|レポート|について')
ARTS = re.compile(
    r'演[技じ出]|俳優|芝居|役柄|発声|声[のがを]|歌[唱声いっのをが]|唄|ダンス|踊|台詞|セリフ|視線|'
    r'表[現情]|まなざし|沈黙|仕草|立ち姿|身体|呼吸|余韻|動き|振り付け|振付|作[詞曲]|'
    r'プロデュ[ーウ]ス|楽曲|歌詞|ライブ|ステージ|公演|客席|センター|メンバー|アイドル|'
    r'卒業|脱退|兼任|移籍|独立|キャリア|インタビュー|発言|言葉|ソロ|推し')
OBSERVATION = re.compile(
    r'思[うっいえ]|と考|と感じ|に(?:見|聞|聴)こ?え|好き|印象|魅力|違和感|面白|'
    r'心に|よかった|良かった|素晴らし|惜し|比べ|対照|対比|異な|違っ|変わ|残る|'
    r'強い|弱い|丁寧|独特|あえて|自然|不自然|緊張|間を|呼吸|抑え|ずら|'
    r'目を(?:伏せ|逸ら)|視線[をが]|声[をが]|言い方|言い切|抑揚|なぜ|だろう|ではないか|'
    r'と読め|と取れ|読み取|のだと思|描いて|際立|させる|にある|を読む|考察|批評|分析')
OFF_TOPIC = re.compile(
    r'選手(?:権|が|の|は|を|、|$)|(?:陸上|野球|柔道|卓球|サッカー|競馬).{0,8}(?:選手|大会|試合)|'
    r'研究者|研究室|教授|市長|議員|税理士|公認会計士|医師|院長|スタートアップ')
LISTING = re.compile(
    r'(?:出演者|キャスト|メンバー)(?:一覧|リスト)|プロフィールまとめ|'
    r'(?:作詞曲|出演作|出演番組)(?:まとめ|一覧)|^[【［\[]文字起こし|'
    r'放送日程|チケット(?:販売|発売|譲)|出演決定|発売決定|販売開始|商品紹介|'
    r'【(?:PR|広告|速報)】|あらすじ(?:紹介|まとめ)|(?:リーク|不倫|熱愛|暴露|やらかし|いじめ).{0,15}(?:疑惑|説|真相|噂)|'
    r'(?:実家|自宅|家族構成).{0,15}(?:住所|場所|経営|特定)|自宅住所')
READING_PREFIX = re.compile(r'^([ぁ-ゖー]+(?:\s+[ぁ-ゖー]+)*)\s+(.+)$')
CONTEXT_ONLY = re.compile(r'(?:さん|氏)?(?:以外|風に|風の|抜きで|不在)')


def person_key(name):
    return re.sub(r'[\s\u200b]+', '', norm(name))


def split_name(name):
    reading = READING_PREFIX.fullmatch(name)
    if reading and re.search(KANJI, reading[2]):
        return re.sub(r'\s+', '', reading[2]), reading[1]
    if re.search(KANJI, name) and not name.isascii():
        return re.sub(r'\s+', '', name), ''
    return name, ''


def trusted_name(name):
    key = person_key(name)
    if re.search(r'さん$|くん$|ちゃん$|さま$|たん$|推し$', key):
        return False
    return (bool(re.fullmatch(KANJI + r'{3,}', key))
            or len(key) >= 4 and bool(re.search(KANJI, key))
            or bool(re.fullmatch(r"[A-Za-z][A-Za-z.'’-]+(?: +[A-Za-z][A-Za-z.'’-]+)+", name)))


def _affiliations(row):
    declared = {a['group_id']: a for a in row.get('affiliations', [])}
    return {group: ({'status': 'former'} if declared.get(group, {}).get('ended') else {'status': 'unknown'})
            | {dest: declared[group][field] for field, dest in (('started', 'start'), ('ended', 'end'))
               if field in declared.get(group, {})}
            for group in row.get('group_ids', [])}


class PersonIndex:
    def __init__(self, taxonomy, roster=None, curated=()):
        self.people = {}
        self.identities = {}
        declared = collections.defaultdict(set)
        for row in [*taxonomy.get('members', []), *curated]:
            name, reading = split_name(row['name'])
            memberships = _affiliations(row)
            self._add(row['id'], row, name, reading, memberships)
            for group in memberships:
                declared[group, person_key(name)].add(row['id'])
        for ident, row in (roster or {}).items():
            name, reading = split_name(row['name'])
            memberships = row.get('memberships', {})
            matches = {target for group in memberships for target in declared[group, person_key(name)]}
            target = next(iter(matches)) if len(matches) == 1 else ident
            self._add(target, row, name, reading, memberships)
            self.identities[ident] = target
            # Normalise historical rows with an embedded reading within a group.
            for group in memberships:
                declared[group, person_key(name)].add(target)
        self.terms = collections.defaultdict(dict)
        for ident, row in self.people.items():
            for name in [row['name'], *row['aliases']]:
                key = person_key(name)
                if len(key) >= 2:
                    self.terms[key][ident] = bool(
                        (row['strong'] and name == row['name']) or name in row['strong_aliases'] or trusted_name(name))
            for name in row['nicknames']:
                key = person_key(name)
                if len(key) >= 3:
                    self.terms[key].setdefault(ident, False)
        patterns = []
        for key in sorted(self.terms, key=lambda item: (-len(item), item)):
            term = re.escape(key)
            if key.isascii():
                term = r'(?<![a-z0-9])' + r'\s*'.join(map(re.escape, key)) + r'(?![a-z0-9])'
            patterns.append(term)
        self.pattern = re.compile('|'.join(patterns) or r'(?!)')

    def _add(self, ident, row, name, reading, memberships):
        person = self.people.setdefault(ident, {
            'id': ident, 'name': name, 'aliases': [], 'nicknames': [], 'memberships': {},
            'roles': [], 'sources': [], 'strong': False, 'strong_aliases': [],
        })
        person['aliases'] = sorted(set([*person['aliases'], *row.get('aliases', []), name]) - {person['name']})
        if row.get('group_nicknames'):
            person['group_nicknames'] = person.get('group_nicknames', {}) | {
                group: names for group, names in row['group_nicknames'].items() if group in memberships
            }
        if row.get('subject_search_only'):
            person['subject_search_only'] = True
        for field in ('nicknames', 'roles', 'sources', 'strong_aliases'):
            person[field] = sorted(set(person[field]) | set(row.get(field, [])))
        person['strong'] |= bool(row.get('strong'))
        if row.get('reading') or reading:
            person['reading'] = row.get('reading') or reading
        for group, relation in memberships.items():
            previous = person['memberships'].get(group, {})
            merged = previous | relation
            if previous.get('end'):
                merged.update(status='former', end=previous['end'])
            elif previous.get('status') not in (None, 'unknown') and relation.get('status') == 'unknown':
                merged['status'] = previous['status']
            person['memberships'][group] = merged

    def hits(self, text, groups=(), *, strong_only=False, subject=False):
        result = set()
        groups = set(groups)
        normalized = re.sub(r'(?<=[^\x00-\x7f\s])\s+(?=[^\x00-\x7f\s])', '', norm(text))
        for match in self.pattern.finditer(normalized):
            if subject and (CONTEXT_ONLY.match(normalized, match.end()) or INCIDENTAL_NAME.match(normalized, match.end())):
                continue
            options = self.terms[person_key(match[0])]
            contextual = [ident for ident in options if self.people[ident]['memberships'].keys() & groups]
            if not strong_only and len(contextual) == 1:
                result.add(contextual[0])
            elif len(options) == 1:
                ident, strong = next(iter(options.items()))
                if strong:
                    result.add(ident)
        return result

    def title_hints(self, title):
        if LISTING.search(title) or OFF_TOPIC.search(title):
            return set()
        return self.hits(title, strong_only=True, subject=True)

    def from_title(self, title, groups):
        if LISTING.search(title) or OFF_TOPIC.search(title):
            return set()
        contextual = self.hits(title, groups, subject=True)
        terms = {ident: [self.people[ident]['name'], *self.people[ident]['aliases'], *self.people[ident]['nicknames']]
                 for ident in contextual}
        return title_subjects(title, terms, person_key)

    def assess(self, title, sections, title_groups, *, truncated=False, identity_groups=(), section_groups=()):
        if LISTING.search(title) or OFF_TOPIC.search(title) or NON_EDITORIAL.search(person_key(title)):
            return set()
        title_ids = self.hits(title, title_groups | identity_groups, subject=True)
        attributed = collections.Counter()
        observed = collections.Counter()
        artistic_observations = 0
        all_title_people = set(title_ids)
        for index, (section, groups) in enumerate(zip(sections, section_groups)):
            if OFF_TOPIC.search(section) and not ARTS.search(section):
                if index < 3 and self.hits(section) & title_ids:
                    title_ids -= self.hits(section)
                continue
            artistic = bool(ARTS.search(section))
            observation = bool(OBSERVATION.search(section))
            if artistic and observation:
                artistic_observations += 1
            if not artistic:
                continue
            # An alias in an article about a group requires group context even
            # when the group was named in the title or another paragraph.
            people = self.hits(section, title_groups | groups | identity_groups)
            for ident in people:
                attributed[ident] += 1
                observed[ident] += observation
        explicit_form = bool(EDITORIAL.search(title))
        sole_explicit_subject = len(all_title_people) == 1 and explicit_form and not re.search(
            r'出演(?:映画|ドラマ|作品|番組)|も出演|キャスト|あらすじ|相関図', title)
        found = {
            ident for ident in title_ids
            if observed[ident] or (explicit_form and attributed[ident] and artistic_observations)
            or (sole_explicit_subject and artistic_observations and not truncated)
        }
        found.update(ident for ident, number in observed.items()
                     if number >= max(2, len(sections) // 12) and (not all_title_people or ident in title_ids))
        return found


def load_people(root, taxonomy, state=None):
    if state is None:
        state = read(root / 'state/person-discovery.json', {})
    curated = read(root / 'config/people.json', [])
    return PersonIndex(taxonomy, state.get('people', {}), curated)
