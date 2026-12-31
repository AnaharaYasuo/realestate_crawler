# Viewer API Firebase Authentication 対応・ユーザー識別スキーマ仕様書 (Issue #2711)

- **関連 Issue**: `realestate_crawler#2711` / 親設計書: `realestate_viewer/docs/architecture/firebase_auth_architecture_design.md`
- **対象コンポーネント**:
  - `src/crawler/package/models/viewer.py`
  - `src/crawler/package/migrations/0085_add_viewer_firebase_auth_models.py`
  - `src/crawler/package/ml/viewer_service.py`
  - `src/crawler/routes/viewer_api_routes.py`
  - `src/crawler/scripts/generate_swagger_spec.py` / `docs/api/openapi.yaml`

---

## 1. 目的とスコープ

EstateScope の認証基盤を Firebase Authentication（外部アカウント専用: Google / LINE / 将来 Sign in with Apple）へ移行するための Phase 1 バックエンド基盤を整備する。

1. **ユーザー識別主キーを `email` から `firebase_uid`（`user_id`）へ移行**し、LINE ログインのメール未提供ユーザーでも安全に利用できるようにする。
2. **複数外部プロバイダ連携・退会対応**のための `viewer_user` / `viewer_user_identity` テーブルを新設する。
3. **認証解決の優先順位を刷新**し、BFF からの `X-Viewer-User-Id` および将来のモバイル直接呼び出し用 `Authorization: Bearer <Firebase ID Token>` に対応する（既存 `X-Viewer-User-Email` との後方互換は移行期間中維持）。

---

## 2. データモデル仕様

### 2.1 新規テーブル

| モデル / テーブル | 主なカラム | 制約・インデックス |
| :--- | :--- | :--- |
| `ViewerUser` (`viewer_user`) | `id` (PK, `varchar(128)`, canonical `firebase_uid`), `role` (`member`/`owner`), `email` (`varchar(254)`, optional), `display_name` (`varchar(120)`), `status` (`active`/`deleted`), `created_at`, `updated_at`, `deleted_at` | `PK(id)`, `INDEX(email)`, `INDEX(status)` |
| `ViewerUserIdentity` (`viewer_user_identity`) | `id` (PK), `user` (FK `ViewerUser`, `CASCADE`), `provider` (`google`/`line`/`apple`), `provider_sub` (`varchar(255)`), `provider_email` (`varchar(254)`, optional), `linked_at` | `UNIQUE(provider, provider_sub)` |

### 2.2 既存 3 テーブルの拡張（無停止マイグレーション）

対象: `ViewerSearchProfile` (`viewer_search_profile`), `ViewerPropertyTriage` (`viewer_property_triage`), `ViewerPropertyNote` (`viewer_property_note`)

- `user_id = CharField(max_length=128, blank=True, default="", db_index=True)` を追加。
- `user_email` を `blank=True, default=""` に緩和（LINE メール未提供対応）。
- データマイグレーション（`0085`）で既存行の `user_id` が空のレコードへ `user_id = user_email` をバックフィル。
- `ViewerPropertyTriage` の `unique_together` を `("user_email", "evaluation")` から `("user_id", "evaluation")` へ切り替え、`email=""` の複数 LINE ユーザーが同一物件をトリアージしても衝突しないことを保証する。

---

## 3. 認証解決仕様（`routes/viewer_api_routes.py`）

`/api/viewer/*` の `before_request` フックは以下の順でリクエスト主体を解決する：

1. **API キー検証（必須・`ESTIMATION_API_KEY` 設定時）**: `X-API-KEY` を `hmac.compare_digest` で検証。
2. **主体解決（優先順位）**:
   1. **`Authorization: Bearer <token>`**:
      - `FIREBASE_PROJECT_ID`（または `REQUIRE_FIREBASE_AUTH=true`）が有効な場合、`google.oauth2.id_token.verify_firebase_token(token, Request(), audience=project_id)` で検証。`uid = claims["user_id"] or claims["sub"]`、`email = claims.get("email", "")`、`role = "owner" if claims.get("role") == "owner" else "member"` を抽出。
      - `REQUIRE_FIREBASE_AUTH` が未設定で Firebase 検証に失敗した場合、既存の Google OAuth ID Token 検証（`verify_oauth2_token`）へ後方互換フォールバック。
   2. **信頼済み BFF ヘッダー `X-Viewer-User-Id`**:
      - `X-Viewer-User-Id` が非空の場合、`user_id` として最優先採用する（クローズド期間中に `X-Goog-IAP-JWT-Assertion` が残存していても IAP へフォールバックせず、Firebase ユーザーを正しく識別する）。
      - `X-Viewer-User-Email`（任意）および `X-Viewer-Role`（`guest` / `member` / `owner`）を補助メタデータとして保持。
   3. **旧 IAP JWT (`X-Goog-IAP-JWT-Assertion`)**: `X-Viewer-User-Id` が未指定かつ IAP ヘッダーがある場合の移行互換パス。
   4. **旧 `X-Viewer-User-Email`**: 移行互換パス（`user_id = user_email`）。
3. **リクエストコンテキスト**:
   - `g.viewer_user_id`, `g.viewer_user_email`, `g.viewer_role` に格納し、サービス層は `user_id` を主キーとしてクエリを実行する。

---

## 4. 新規 API エンドポイント（OpenAPI 3.0 同期対象）

| Method & Path | 用途 | 認証・挙動 |
| :--- | :--- | :--- |
| `GET /api/viewer/me` | 現在の認証済みユーザー情報・紐付きプロバイダ一覧を返却 | `user_id` に紐づく `ViewerUser` および `identities` を返す（未作成時は解決済みメタデータを返却） |
| `POST /api/viewer/users/sync` | ログイン成功時に BFF から `ViewerUser` / `ViewerUserIdentity` を同期（Upsert） | `provider` + `provider_sub` を自動マージ禁止原則に従って安全に紐付け、ロール・表示名を同期 |
| `DELETE /api/viewer/users/me` | 退会（アカウント関連データ削除・App Store 5.1.1(v) 準拠） | 当該 `user_id` の `ViewerSearchProfile`, `ViewerPropertyTriage`, `ViewerPropertyNote`, `ViewerUserIdentity` を削除し、`ViewerUser` を `status="deleted"`・個人情報クリアへ更新 |
| `POST /api/viewer/identities/resolve` | Phase 2（LINE Login 等）の外部プロバイダ ID 解決および明示アカウント連携 (Issue #2725) | 通常ログイン時は `(provider, providerSub)` から既存 `user_id` を解決、未登録なら `{provider}:{providerSub}` で新規作成（メール自動統合禁止）。`linkToUserId` 指定時は別ユーザー紐付き衝突を `409` で拒否して明示連携 |
| `DELETE /api/viewer/identities/<provider>` | 連携済み外部プロバイダの解除 (Issue #2725) | 紐付きプロバイダが 2 件以上ある場合のみ指定プロバイダを解除（最後の 1 件はロックアウト防止のため `400` で拒否） |
