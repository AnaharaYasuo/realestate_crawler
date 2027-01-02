# 外部設計書: ProxySQL中断判定におけるトラフィック閾値チェック機能 (#901)

## 1. システム構成とインターフェース
- **コンポーネント**: `src/crawler/scripts/ensure_resources_stopped.py`
- **外部サービス**: Google Cloud Monitoring API (`monitoring_v3` / REST API `monitoring.googleapis.com`)
  - メトリクス: `compute.googleapis.com/instance/network/received_bytes_count`
  - 集計期間: 過去 10 分間（`window_sec = 600`）
  - アライメント: `ALIGN_SUM`
  - 判定閾値: 1 MB (`1_048_576` バイト)

## 2. 判定フロー
```
[ProxySQL インスタンスが RUNNING]
       │
       ▼
[起動猶予期間 (grace_period) 内？] ──(YES)──> 停止スキップ (grace_period)
       │ (NO)
       ▼
[Cloud Run Job が実行中？] ──(YES)──> 正常実行中として停止スキップ（ハング超過時のみ Dual Kill）
       │ (NO: 0件)
       ▼
[最大連続稼働時間 (max_uptime: 48h / 172,800s) 超過？] ──(YES)──> 【強制停止】(max_uptime_exceeded)
       │ (NO)
       ▼
[直近10分間のネットワーク受信量 >= 1MB？]
       ├── (YES: アクティブトラフィックあり) ──> 停止スキップ (active_traffic)
       └── (NO: アイドル/ヘルスチェックのみ) ──> 【通常停止】(orphaned_instance)
```
- **48時間上限の根拠 (#2216, #2899)**: 日次本番クローラー（ローカル/リモート実行含む）は朝〜`--stop-time=21:30` JST まで長時間稼働し、さらに複数日跨ぎの大規模クロール・バッチ実行時に旧上限 20 時間（`72,000s`）で誤停止が発生し得たため、上限を 48 時間（`172,800s`、環境変数 `PROXYSQL_MAX_UPTIME_SEC` / CLI `--max-uptime-sec` で上書き可能）へ引き上げる。アイドル時は引き続き直近 10 分間のトラフィック閾値（1 MB 未満）で即時停止するためアイドル課金は増加しない。

## 3. Slack アラート仕様
- アクティブトラフィック検知時:
  - メッセージ: `:information_source: *【Safety-Net】アクティブな外部クエリ通信を検知したためProxySQLの起動を継続しました* (受信量: X.XX MB)`
- 最大稼働時間超過時:
  - メッセージ: `:warning: *【ゾンビ課金アラート】ProxySQL連続稼働時間上限超過検知* (稼働時間: Xs / 上限: 172800s)`
