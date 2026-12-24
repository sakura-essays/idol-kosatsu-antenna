# 収集・公開の軽量監視

既存の `Collect, discover and publish`（6時間毎）を利用する。追加の定時ジョブは作らない。初回のみ健康記録がなければ収集を実施して基準時刻を記録する。以後、公開のみの実行は収集の時刻を更新しない。

- `state/update-health.json` と公開 `update-health.json` は同じ内容。collector が正常終了した時の実完了時刻、成功・失敗・延期件数、生成時刻、run ID/attempt、主要ファイルのハッシュを記録する。延期は失敗に加算しない。
- 実際に試みたフィードの半数以上が失敗した場合、または一件も取得できなかった場合は最後の RSS 成功時刻を進めない。成功・304の件数が失敗件数を上回った正常終了のみ記録する。新着ゼロは障害とみなさない。
- 最終RSS成功が10時間以上前、または試行の半数以上が失敗した場合は重大。部分エラーは degraded、未検証や不正な時刻は unknown。公開のみの実行でRSS障害を隠さない。古い状態の判定は現在時刻で再計算する。
- Deploy Pages 後に、キャッシュの影響を避けながらトップページ、主要JS/CSS、記事データの全分割、健康記録をローカル生成ファイルのSHA-256と照合する。最大3回で不一致ならジョブを失敗させる。公開照合の証拠は、健康記録の `publication_verification_jobs_url` にある当該run/attemptの「Verify live site matches the release」の成功。生成時刻は公開成功時刻ではない。
- 健康記録は公開される集計値とハッシュのみで、個別の本文・認証情報を含めない。照合は書き込み・再デプロイ・復旧要求をしない。
- GitHub Actions自体が停止すると内部記録が更新されないため、外部から定期的に取得し、時刻・公開版・実行結果を読み取る。単一の取得失敗は再確認し、同じ障害を重複通知しない。

ローカルでの判定（ネットワークアクセス・書き込み不要）:

```sh
python scripts/update_health.py check --health state/update-health.json
```

終了値: 0 = healthy/degraded、1 = critical、2 = unknown/読取不可。
公開照合: `python scripts/update_health.py verify`（GETのみ）。
