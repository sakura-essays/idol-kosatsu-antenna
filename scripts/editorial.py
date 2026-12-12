"""Separate relevance and editorial eligibility. Evidence is metadata, not prose."""
import datetime as dt
import re

RULE_VERSION = 'editorial-1.0'
# These are linguistic cues, not an additive quality score. A concrete observation
# can be short, and a long article with only promotional copy is not an essay.
TOPIC = re.compile(r'アイドル|推し活|ファンダム|ハロプロ|ハロー[！!]プロジェクト|ジャニーズ|STARTO|坂道シリーズ|K[ -]?POP|地下アイドル|オーディション', re.I)
DOMAIN = re.compile(r'発声|息遣い|歌唱|歌声|歌詞|歌い方|歌う|声[がをの]|ダンス|踊り|動き|振付|振り付け|表情|目線|視線|身体|演技|台詞|セリフ|沈黙|間[がをの]|パフォーマンス|ステージ|ライブ|公演|楽曲|MV|演出|カメラ|映像|選抜|センター|メンバー|リーダー|発信|ブログ|卒業|活動|キャリア|人気|売上|視聴率|再生数|数字|ファン|オタク|ヲタク|推し|運営|制作|事務所|番組|ラジオ|握手|ミーグリ|特典会|歴史|文化|消費|制度|世代|年齢|成熟|個性|衣装|立ち位置|発言|言葉|曲|役柄|俳優|歌手|グループ|コンセプト|バズ|評価|関係|表現|構造')
RELATION = re.compile(r'なぜ|どうして|ということ|という意味|という点|という違い|というより|というか|ではなく|じゃなく|ではない|のでは|んじゃない|だろう|かもしれ|と[思考]う|と考え|と感じ|と思[っえい]|に見え|に聞こえ|に聴こえ|と読[めむ]|読み取|比較|対比|対照|比べ|一方|それに対|だから|だからこそ|に対し|にもかかわらず|なのに|違い|異なる|違って|変わ[るっ]|変化|背景|理由|要因|影響|につなが|を示[すし]|を生[むみ]|を感じさせ|によって|により|することで|というより|とは何|なのだ|ことになる|反映|象徴|役割|機能|関係性|共通|特徴|傾向|矛盾|違和感|疑問|問い|価値|ではある|に近い|に似て|意識的|無意識|印象が|印象を|ように[見聞思感]|に過ぎ|だけでなく|だけでは|なのか|のか[？?]|[？?]$')
OBSERVE = re.compile(r'重な[るっり]|揃[うっわ]|ずれ[るた]|ズレ|ずら|揺れ|外す|戻す|言わない|言い切ら|影のある|抑え|強調|際立|途切|伸ば|引[くい]|遅[いれ]|早[いく]|一拍|半拍|目を(?:伏せ|逸ら)|に向け|目が|伏し|切り替|変わ|違[うっい]|残[るっ]|弱[いく]|強[いく]|浅[いく]|深[いく]|重[いく]|軽[いく]|細[いく]|長[いく]|短[いく]|高[いく]|低[いく]|独特|不安定|自然|不自然|緊張|丁寧|表情が|視線が|動きが|動き|声が|響[くい]|重心|まとま|間が|間を|余白|余韻|呼吸|対比|個人差|共通|特徴|繰り返|感じさせ|のように|まるで|目立|意外|雰囲気|空気|テンポ|トーン')
UTILITY_TITLE = re.compile(r'プロフィール|出演者一覧|出演情報|(?:食事|持ち物|服装|防寒|荷物預け|入会|チケット|交通|予約|購入|予習|初心者向け|アクセス|聖地巡礼).{0,12}(?:ガイド|完全ガイド|まとめ|一覧)|(?:交通|購入|入会|宿泊|荷物|預け|持ち物).{0,10}ガイド|(?:関連動画|関連ニュース)$')
UTILITY_BODY = re.compile(r'この記事で分かること|よくある質問|FAQ|目次|チェックリスト|おすすめの人|購入方法|会場アクセス|コインロッカー|公式サイト|プロフィール|予約|税込|販売期間|会費|基本情報|楽天市場')
WRITER = re.compile(r'私(?:は|が|には|にとって)|僕(?:は|が|には)|筆者(?:は|が)|個人的|自分(?:は|が|には)|と思[うっえい]|と感じ[たる]|に見え[たる]|に聴こえ|に聞こえ|違和感|疑問')
ARTISTIC = re.compile(r'歌声|歌唱|歌詞|歌い方|発声|ダンス|踊り|振付|視線|表情|台詞|セリフ|演技|演出|カメラ|身体|動き|沈黙|選抜|センター|ファン心理|ファン文化|制度|人気|数字|年齢|成熟|キャリア|卒業|制作|事務所|消費|構造|表現')
REPORT = re.compile(r'感想|レポ(?:ート)?|備忘録|雑記|日記|参戦|観覧|参加記|振り返|行ってきた|見てきた|観てきた')
INFO = re.compile(r'出演情報|出演者一覧|セットリスト|セトリ|プロフィール|(?:発売|放送|開催|配信|出演)(?:日程|情報|決定|予定|開始|日時)|お知らせ|告知|ニュース|速報|チケット|商品紹介|購入報告|ランキング|まとめ|一覧|情報解禁|公式発表|予約受付|販売価格|円[（(]|\d+[月日時分]|\d{1,2}:\d{2}|\d+位|\d+枚|\d+万回')
REFERENCE = re.compile(r'インタビュー|対談|座談会|一問一答|講演録|研究資料|聞き手|聞き書き|証言|公式記録')
INTERVIEW_BODY = re.compile(r'^[ー―─－]{1,3}|^(?:Q[.：:]|質問[：:]|聞き手[：:]|[一-龯ぁ-んァ-ン]{2,10}[：:])', re.M)
PRAISE = re.compile(r'楽しかった|最高(?:だった|です)|可愛[いか]|かわい[いか]|かっこ(?:いい|よかった)|大好き|良かった|よかった|素晴らし|嬉し|応援して|おめでとう|楽しみ|頑張って|幸せ|好き|すごかった|ありがとう|また行きたい|行ってきた|参加した')
# Quoted speech alone cannot establish the writer's own conclusion. Keep short
# work-title quotations so a sentence such as 「曲名」の歌唱が... still works.
QUOTE = re.compile(r'「[^」]{18,}」|『[^』]{25,}』')
SAFETY = {'explicit_privacy_or_reprint','fiction','fictional_subject'}


def assess(title, text, *, groups=(), people=(), title_subject=False, title_person=False,
           section_subjects=(), tags=(), history=(), origin='rss', truncated=False, legacy_reason=''):
    text = text.strip()
    observed_at = dt.datetime.now(dt.timezone.utc).isoformat()
    complete = origin == 'page' and not truncated
    sentences = [s.strip() for s in re.split(r'[。！？!?\n]+', text) if s.strip()]
    domain_count = sum(bool(DOMAIN.search(s)) for s in sentences)
    topical_count = sum(bool(TOPIC.search(s)) for s in sentences)
    # Classifier's alias recognizer provides groups/people but frequency alone
    # is not enough. Require context near the beginning or sustained discussion.
    intro = '\n'.join(sentences[:5])
    initial_subject = any(section_subjects[:4])
    related = bool(title_subject or (title_person and domain_count) or
                   (TOPIC.search(intro) and (domain_count or topical_count >= 2)) or
                   (initial_subject and (domain_count or len(sentences) <= 2)) or
                   (groups and domain_count >= 2 and (sum(bool(x) for x in section_subjects) >= 2 or domain_count >= max(2,len(sentences)//4))) or
                   (people and domain_count >= 2) or
                   (TOPIC.search(title) and topical_count) or
                   (history and TOPIC.search(text) and domain_count))
    incidental = not title_subject and not title_person and len(sentences) >= 8 and domain_count < max(2,len(sentences)//8) and topical_count <= 1
    if incidental or legacy_reason in ('unrelated_topic','non_editorial_or_other_person') and not (groups or topical_count): related = False
    # Link a concrete observation and an interpretation in the same or adjacent
    # sentence, rather than accepting a document-wide match of unrelated cues.
    own = [QUOTE.sub(' ', s) for s in sentences]
    paired = []
    concrete = []
    for idx, sentence in enumerate(own):
        local = ' '.join(own[max(idx-1,0):idx+1])
        scope = DOMAIN.search(sentence) or (DOMAIN.search(local) and len(sentence) >= 9)
        if scope and RELATION.search(sentence) and len(sentence) >= 10:
            paired.append(idx)
        if DOMAIN.search(sentence) and OBSERVE.search(sentence) and len(sentence) >= 7:
            concrete.append(idx)
        elif DOMAIN.search(sentence) and re.search(r'違和感|疑問',sentence):
            concrete.append(idx)
    own_analysis = sum(bool(ARTISTIC.search(sentence) and (RELATION.search(sentence) or OBSERVE.search(sentence))
                            and WRITER.search(sentence)) for sentence in own)
    utility = sum(bool(UTILITY_BODY.search(s)) for s in own)
    repost = bool(re.search(r'引用元|出典[：:]|出典\s|転載元', text) and not any(WRITER.search(s) and ARTISTIC.search(s) for s in own))
    info_dominant = bool(UTILITY_TITLE.search(title) and utility >= 2 and own_analysis == 0)
    if related and not paired and not concrete:
        fragments = re.split(r'[。！？!?]+',text)
        for idx, chunk in enumerate(fragments):
            compact=' '.join(chunk.splitlines())
            if 10 <= len(compact) <= 240 and DOMAIN.search(compact) and RELATION.search(compact) and (
                    WRITER.search(compact) or re.search(r'リーダー|歌唱|演出|表情|視線',compact)):
                paired.append(idx)
    info_count = sum(bool(INFO.search(s)) for s in own)
    praise_count = sum(bool(PRAISE.search(s)) for s in own)
    interview = bool((REFERENCE.search(title) and (len(INTERVIEW_BODY.findall(text)) >= 2 or re.search(r'語って(?:くれ|もら)|聞い(?:た|て)|インタビュー|対談', text[:450])))
                     or (re.search(r'書き出し|文字起こし|一部抜粋',title) and len(re.findall(r'一部抜粋|放送|ラジオ',text))>=3))
    # Repeated attributions are not independent author interpretation; quoted
    # speakers can be misread as the author in unmarked social-media snippets.
    syndicated = len(re.findall(r'Xより|Instagramより|公式SNSより|投稿より|ニュースより',text)) >= 2
    biographical = bool(re.search(r'ご紹介します|紹介します|紹介していきます',text[:500]) and
                       len(re.findall(r'によれば|によると|と語って|と説明|と明記|所属発表|本人の振り返り',text))>=3)
    diary = bool(len(sentences)>=12 and re.search(r'[＆&]',title) and
                 len(re.findall(r'寝[たる]|ココア|掃除|洗面台|キッチン|昼寝|朝食|夕食|冷蔵庫|写真を送',text))>=3
                 and own_analysis==0)

    # An interview may itself contain the interviewee's analyses; archive it
    # as source material unless it clearly contains independent writer analysis.
    editorial_intro = bool(re.search(r'筆者(?:は|が)|私は.{0,25}(?:考え|思[うっ])', '\n'.join(own[:5])))
    rule = 'insufficient_evidence'
    section = 'E'
    eligibility = 'uncertain'
    if legacy_reason in SAFETY or (legacy_reason == 'news_roundup' and complete):
        section, eligibility, rule = 'D','no',legacy_reason
    elif not text or len(text) < 5:
        rule = 'body_missing'
    elif related and interview and not editorial_intro:
        section, eligibility, rule = 'C','reference','interview_format'
    elif related and complete and (info_dominant or repost or syndicated or (biographical and own_analysis==0) or diary):
        section, eligibility, rule = 'D','no','information_dominant_without_independent_observation'
    elif related and (paired or concrete):
        section = 'B' if REPORT.search(title) or (not paired and len(concrete) <= 1) else 'A'
        eligibility, rule = 'yes', 'contextual_interpretation' if paired else 'specific_observation'
    elif related and complete and (INFO.search(title) or UTILITY_TITLE.search(title) or info_count >= 2 or (praise_count and len(sentences) <= 8)):
        section, eligibility, rule = 'D','no','information_or_generic_reaction_without_observation'
    elif complete and not related and not (groups or people or topical_count):
        section, eligibility, rule = 'D','no','no_idol_subject'
    elif not related:
        rule = 'subject_not_established'
    elif not complete:
        rule = 'incomplete_content_requires_recheck'
    else:
        rule = 'no_verifiable_observation_uncertain'
    return {'version':RULE_VERSION,'class':section,'relevance':'related' if related else 'uncertain' if not complete or groups or people else 'not_established',
            'eligibility':eligibility,'rule':rule,'confidence':'high' if section in ('A','B','C') and complete else 'moderate' if section!='E' else 'low',
            'body_status':'public_body' if complete else 'public_preview' if origin=='page' else 'rss_excerpt',
            'body_length':len(text),'sentence_count':len(sentences),'interpretation_count':len(set(paired)),
            'observation_count':len(set(concrete)),'information_count':info_count,'generic_reaction_count':praise_count,'own_analysis_count':own_analysis,'utility_count':utility,
            'needs_recheck':section=='E' or not complete,'judged_at':observed_at}
