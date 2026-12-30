# アイドル考察アンテナ

人気の大小を離れて、アイドルを読む。個人ブログ、note、商業媒体、研究資料に掲載された考察・批評・感想を探すリンク集です。

公開URL: https://sakura-essays.github.io/idol-kosatsu-antenna/

姉妹サイト: https://sakura-essays.github.io/sakurazaka-kosatsu-antenna/

**作業再開時は `docs/WORK_PROGRESS.md` → `docs/NEXT_WORK.md` を最初に読むこと。**

## 動かす

Python 3.12、Node 22。外部パッケージ不要。

```sh
python -m unittest discover -s tests -v
node tests/search.cjs
python scripts/collect.py
python scripts/build.py
```

`dist/index.html` を直接開いても検索可能。公開は独立したGitHub ActionsとPages。通常は6時間おきにRSS取得と必要な記事の再判定を行い、毎日新しい書き手を発掘します。対象に合う記事は自動掲載し、公開時点が古い記事は元の公開日時で段階追加します。詳細は [自動発掘と記事収集](docs/AUTONOMOUS_COLLECTION.md) を参照。

## データの所在

|ファイル|役割|
|---|---|
|`config/sources.json`|確認済み書き手・公開RSS/Atom。手動登録した書き手|
|`config/manual_articles.json`|元記事で確認した過去記事。確認日と根拠必須|
|`config/moderation.json`|記事単位の承認、訂正、URL・書き手の掲載停止|
|`config/taxonomy.json`|大分類・グループ・人物・楽曲の固有IDと表記揺れ|
|`config/group-colors.json`|表示用のグループ色、旧名の色、女性・男性・横断の絞り込み用設定|
|`config/pickups.json`|本文を読み選考したURLと紹介文。初期は空|
|`config/candidates.json`|初期候補。公開フィードと記事を再判定|
|`state/articles.json.gz`|蓄積メタデータ（可逆gzip圧縮）。本文は含めない。旧JSONは自動移行|
|`state/review.json`|明示的な手動確認案件|
|`state/status.json`|直近の取得成否|
|`web/`|画面編集元|
|`dist/`|生成済み公開ファイル。直接編集しない|

## グループの表示色を追加する

分類辞書のグループIDを `config/group-colors.json` の `groups` に登録し、`tones` の色名を指定します。通常の表記揺れには同じIDの色を使用します。新しい色を作る場合は、通常・ホバー時の淡い背景に対してラベル文字が4.5:1以上になる濃さを選びます。色未設定のIDには既定色が適用されます。

女性・男性の区分は `category_scopes` を基本とし、K-POP・海外・男女混合など、個別指定が必要な場合は `group_scopes` に設定します。色や閲覧用フィルターの設定は、掲載・収集の判定には使いません。

## 編集・取り下げ

商業媒体・研究資料の確認済み記事は `config/archive/publisher-*.json` に追加します。署名・元URL・公開日・掲載媒体を記録し、既存の著者ページ、グループ分類、人物別ページから探せます。インタビュー、座談会、研究論文などには記事形式のラベルを付けます。

`config/publisher_feeds.json` に登録したRSSから、対象と記事種別・署名が一致した候補を `state/publisher-candidates.json` に収集します。原文と署名の一致を確認してから収録し、記事単位の承認・掲載停止は既存の運用に従います。

`docs/OPERATIONS.md` に手順と承認形式を記録。通常記事を品質採点しません。短い感想も対象。記事の対象適合性と公開元・日付だけを確認し、読み応えによる判断はピックアップに限定します。

検索は登録済みメタデータのみ。辞書にないメンバー・曲はタイトルに含まれる場合だけ検索できます。全アイドルの人物辞書が完成したという意味ではありません。

## 元サイトとの独立性・再利用

元リポジトリの調査時点: `119bef51fe4a3e6cca17f5c8c10923df9f3009db`。
MITのRSS/Atomパーサー、URL正規化、安全な取得、原子的JSON保存、創作検出補助を `scripts/feed.py` へ移植。分類・画面・承認フローは総合アンテナ用に分離しました。旧サイトへの実行時アクセス、データ共有、GA4 IDの継承はありません。元サイトのリポジトリ・登録記事・設定・ワークフローは変更しません。

ソフトウェアはMIT。記事タイトル・筆者名等の権利は各権利者に帰属します。
