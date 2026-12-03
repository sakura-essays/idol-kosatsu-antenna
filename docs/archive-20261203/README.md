# 過去記事収録 2026-12-03

開始時の総合版 main は `053f9e42b91cfe6f9da423e06c00660c6c675214`。公開2,703記事、849人、登録952件、RSS設定902件。姉妹サイトは `ed5b625` を読み取り専用で参照した。

総合版の登録済み書き手を候補とする。プロフィールURLで照合し、過去の同じ記事をURLでまとめる。総合版が公開、除外、停止、個別判定している記事を上書きしない。姉妹サイトの採録済み記録からは、対象グループと分析・批評が見出し等から確認できるものを再利用する。見出しだけで判断できない記事は公開本文を個別に確認する。既存の総合版の本文判定も再利用する。本文、抜粋、画像はデータに保存しない。

承認済みバッチは `config/archive/` の JSON または gzip JSON。元記事の公開日・URL・書き手と確認根拠が入る。既存の `config/moderation.json` が優先される。新着RSSの段階公開設定は通常どおり。有効な承認済みアーカイブにはその件数枠を適用しない。

## 再開

最新の総合版 main を使用する。姉妹版は読み取り専用のチェックアウトを渡す。

```sh
python scripts/archive_backfill.py --sister ../sakurazaka-kosatsu-antenna \
  --progress docs/archive-20261203/progress.json.gz --scan 100 --pages 3 --review 250 --seconds 240
python scripts/archive_backfill.py --sister ../sakurazaka-kosatsu-antenna \
  --progress docs/archive-20261203/progress.json.gz --export config/archive/YYYYMMDD-next.json.gz
python -m unittest discover -s tests
node tests/search.cjs
python scripts/build.py
```

時間と件数の指定は1回の通信量の上限。書き手や収録記事の累計上限ではない。 `--author` で書き手を指定できる。 `--rescan` は公開一覧の入口を再取得する。判定保留や取得不能の再確認は、対象URLの進捗レコードを取り除いて理由を確認したうえで再開する。公開プロフィールやマガジンの続きが通常のリンクで確認できない場合は、既知のリンクや検索で補う。全期間の収録率は公開記事総数と掲載対象の確認がそろった書き手について算出する。

Actionsが最新 main から記事データと公開ページを生成する。 `state/` および `dist/` の生成差分を古いローカル環境から上書きしない。
