"""
Swagger / OpenAPI 3.0 仕様書自動生成スクリプト
(src/crawler/scripts/generate_swagger_spec.py)

このスクリプトは、最新のモデルスキーマ・特徴量・推論API仕様を統合し、
docs/api/openapi.yaml を自動生成・同期します。

Usage:
    python src/crawler/scripts/generate_swagger_spec.py          # 仕様書を自動生成・更新
    python src/crawler/scripts/generate_swagger_spec.py --check  # 差分がないか検証 (CI用)
"""
import os
import sys

import yaml

MIME_APPLICATION_JSON = "application/json"
REF_INTERIOR_SCORE = "#/components/schemas/InteriorScore"
REF_LAYOUT_SCORE = "#/components/schemas/LayoutScore"
REF_SUCCESS_RESPONSE = "#/components/responses/SuccessResponse"
REF_ERROR_RESPONSE = "#/components/responses/ErrorResponse"
REF_COMMON_PROPERTY_DATA = "#/components/schemas/CommonPropertyData"
LABEL_SETUDO_MAGUCHI = "接道間口 (m)"
LABEL_ZENMEN_DOURO_FUKUIN = "前面道路幅員 (m)"
TYPE_OBJECT = "object"
TYPE_STRING = "string"
TYPE_INTEGER = "integer"
TYPE_NUMBER = "number"
TYPE_BOOLEAN = "boolean"
TYPE_ARRAY = "array"
TAG_VIEWER = "Viewer & Tax Simulation"
REF_VIEWER_PROFILE = "#/components/schemas/ViewerSearchProfile"
REF_VIEWER_PROFILE_INPUT = "#/components/schemas/ViewerSearchProfileInput"
IN_QUERY = "query"
IN_PATH = "path"
FORMAT_DATE_TIME = "date-time"


def _get_viewer_api_paths():
    viewer_security = [
        {"ApiKeyAuth": [], "BearerAuth": []},
        {"ApiKeyAuth": [], "ViewerUserId": []},
        {"ApiKeyAuth": [], "IapJwtAuth": []},
        {"ApiKeyAuth": [], "ViewerUserEmail": []},
    ]
    error_responses = {
        "400": {"$ref": REF_ERROR_RESPONSE},
        "401": {"$ref": REF_ERROR_RESPONSE},
        "403": {"$ref": REF_ERROR_RESPONSE},
        "500": {"$ref": REF_ERROR_RESPONSE},
    }
    return {
        "/api/viewer/properties": {
            "get": {
                "tags": [TAG_VIEWER],
                "summary": "評価済み物件一覧を取得（高速インデックス＋カーソルページネーション＋仕分け統合）",
                "description": (
                    "ViewerActiveProperty（7 日限定ホットテーブル。未同期時は PropertyEvaluation へフォールバック）から評価済み物件一覧を取得します。"
                    "デフォルトで外れ値（isAnomaly=true）を自動隔離し、tab・profile_id・cursor による高速フィルタリングを行います。"
                    "※金額単位: price/annualRent は円、priceMan/annualRentMan および evaluation 内の理論価格・積算・CF は万円です。"
                ),
                "security": viewer_security,
                "parameters": [
                    {
                        "name": "company",
                        "in": IN_QUERY,
                        "required": False,
                        "schema": {"type": TYPE_STRING, "default": "all"},
                        "description": "不動産会社コード（例: kenbiya, sumifu, mitsui, all）",
                    },
                    {
                        "name": "property_type",
                        "in": IN_QUERY,
                        "required": False,
                        "schema": {
                            "type": TYPE_STRING,
                            "enum": ["all", "mansion", "kodate", "tochi", "apartment", "invest_apartment", "invest_kodate", "investment"],
                            "default": "all",
                        },
                        "description": "物件種別フィルタ",
                    },
                    {
                        "name": "q",
                        "in": IN_QUERY,
                        "required": False,
                        "schema": {"type": TYPE_STRING},
                        "description": "物件名・住所・駅名・会社コードに対する部分一致検索クエリ",
                    },
                    {
                        "name": "limit",
                        "in": IN_QUERY,
                        "required": False,
                        "schema": {"type": TYPE_INTEGER, "minimum": 1, "maximum": 200, "default": 50},
                        "description": "取得件数上限（1〜200）",
                    },
                    {
                        "name": "cursor",
                        "in": IN_QUERY,
                        "required": False,
                        "schema": {"type": TYPE_STRING},
                        "description": "次ページ取得用 Base64 カーソル（レスポンスの nextCursor を指定）",
                    },
                    {
                        "name": "tab",
                        "in": IN_QUERY,
                        "required": False,
                        "schema": {
                            "type": TYPE_STRING,
                            "enum": [
                                "all",
                                "daily_picks",
                                "unreviewed",
                                "shortlisted",
                                "watching",
                                "passed",
                                "price_dropped",
                                "near_pass",
                            ],
                            "default": "all",
                        },
                        "description": "仕分け・フィードタブ絞り込み（daily_picks で Slack 日次割安ピックアップのみ配信日降順＋AI多面鑑定レポート付きで取得）",
                    },
                    {
                        "name": "recommended_only",
                        "in": IN_QUERY,
                        "required": False,
                        "schema": {"type": TYPE_BOOLEAN, "default": False},
                        "description": "true の場合、Slack日次目玉ピックアップ配信済み物件（is_slack_notified=true）のみを配信日降順・AI多面鑑定レポート付きで返却",
                    },
                    {
                        "name": "pickup_track",
                        "in": IN_QUERY,
                        "required": False,
                        "schema": {
                            "type": TYPE_STRING,
                            "enum": ["asset_bargain", "high_cf", "sekisan_over", "price_drop"],
                        },
                        "description": "4大投資家ペルソナ・マルチトラック絞り込み（asset_bargain: 資産割安 / high_cf: 高CF・高利回り / sekisan_over: 積算オーバー / price_drop: 値下げ・指値チャンス）",
                    },
                    {
                        "name": "profile_id",
                        "in": IN_QUERY,
                        "required": False,
                        "schema": {"type": TYPE_INTEGER},
                        "description": "合格/指値準合格判定に適用するユーザー保存済み事前条件プロファイルID",
                    },
                    {
                        "name": "include_anomalies",
                        "in": IN_QUERY,
                        "required": False,
                        "schema": {"type": TYPE_BOOLEAN, "default": False},
                        "description": "true の場合、外れ値隔離済み（isAnomaly=true）の物件も結果に含める",
                    },
                ],
                "responses": {
                    "200": {
                        "description": "物件一覧取得成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {"$ref": "#/components/schemas/ViewerPropertiesResponse"}
                            }
                        },
                    },
                    "401": {"$ref": REF_ERROR_RESPONSE},
                    "403": {"$ref": REF_ERROR_RESPONSE},
                    "500": {"$ref": REF_ERROR_RESPONSE},
                },
            }
        },
        "/api/viewer/properties/count": {
            "post": {
                "tags": [TAG_VIEWER],
                "summary": "事前条件プロファイルに対する市場ヒット件数をシミュレーション",
                "description": (
                    "事前条件3点セット（constraints / financing / criteria）に対して、"
                    "即時合格件数（exactPassCount）・指値準合格件数（nearPassCount）・隔離異常件数（quarantinedAnomalyCount）を高速返却します (Issue #2504)。"
                ),
                "security": viewer_security,
                "requestBody": {
                    "required": True,
                    "content": {
                        MIME_APPLICATION_JSON: {
                            "schema": {"$ref": REF_VIEWER_PROFILE_INPUT}
                        }
                    },
                },
                "responses": {
                    "200": {
                        "description": "件数シミュレーション成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {"$ref": "#/components/schemas/ViewerPropertyCountResponse"}
                            }
                        },
                    },
                    **error_responses,
                },
            }
        },
        "/api/viewer/me": {
            "get": {
                "tags": [TAG_VIEWER],
                "summary": "認証済みビューワーユーザー情報と外部プロバイダ連携一覧を取得",
                "description": "Firebase ID Token / X-Viewer-User-Id で識別された現在のユーザー情報（uid, role, email, identities）を返却します (Issue #2711)。",
                "security": viewer_security,
                "responses": {
                    "200": {
                        "description": "ユーザー情報取得成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": TYPE_OBJECT,
                                    "required": ["uid", "role", "email", "status", "identities"],
                                    "properties": {
                                        "uid": {"type": TYPE_STRING},
                                        "role": {"type": TYPE_STRING, "enum": ["guest", "member", "owner"]},
                                        "email": {"type": TYPE_STRING},
                                        "displayName": {"type": TYPE_STRING},
                                        "status": {"type": TYPE_STRING, "enum": ["active", "deleted"]},
                                        "identities": {
                                            "type": TYPE_ARRAY,
                                            "items": {
                                                "type": TYPE_OBJECT,
                                                "properties": {
                                                    "provider": {"type": TYPE_STRING, "enum": ["google", "line", "apple"]},
                                                    "providerSub": {"type": TYPE_STRING},
                                                    "email": {"type": TYPE_STRING, "nullable": True},
                                                    "linkedAt": {"type": TYPE_STRING, "format": FORMAT_DATE_TIME, "nullable": True},
                                                },
                                            },
                                        },
                                    },
                                }
                            }
                        },
                    },
                    "401": {"$ref": REF_ERROR_RESPONSE},
                    "403": {"$ref": REF_ERROR_RESPONSE},
                    "500": {"$ref": REF_ERROR_RESPONSE},
                },
            }
        },
        "/api/viewer/users/sync": {
            "post": {
                "tags": [TAG_VIEWER],
                "summary": "ログイン成功時のユーザー情報・外部プロバイダ紐付けを同期（Upsert）",
                "description": "Firebase Authentication ログイン後に BFF から ViewerUser / ViewerUserIdentity を Upsert します (Issue #2711)。",
                "security": viewer_security,
                "requestBody": {
                    "required": True,
                    "content": {
                        MIME_APPLICATION_JSON: {
                            "schema": {
                                "type": TYPE_OBJECT,
                                "properties": {
                                    "email": {"type": TYPE_STRING},
                                    "displayName": {"type": TYPE_STRING},
                                    "provider": {"type": TYPE_STRING, "enum": ["google", "line", "apple"]},
                                    "providerSub": {"type": TYPE_STRING},
                                },
                            }
                        }
                    },
                },
                "responses": {
                    "200": {
                        "description": "ユーザー同期成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": TYPE_OBJECT,
                                    "required": ["uid", "role", "status", "identities"],
                                    "properties": {
                                        "uid": {"type": TYPE_STRING},
                                        "role": {"type": TYPE_STRING},
                                        "email": {"type": TYPE_STRING},
                                        "displayName": {"type": TYPE_STRING},
                                        "status": {"type": TYPE_STRING},
                                        "identities": {"type": TYPE_ARRAY, "items": {"type": TYPE_OBJECT}},
                                    },
                                }
                            }
                        },
                    },
                    **error_responses,
                },
            }
        },
        "/api/viewer/users/me": {
            "delete": {
                "tags": [TAG_VIEWER],
                "summary": "退会処理（ユーザー紐付けデータの削除およびアカウント削除マーク）",
                "description": "認証済みユーザーの検索プロファイル・トリアージ・メモ・外部ID紐付けを削除し、ViewerUser を退会状態に更新します (Issue #2711)。",
                "security": viewer_security,
                "responses": {
                    "200": {
                        "description": "退会データ削除完了",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": TYPE_OBJECT,
                                    "required": ["deleted", "uid", "deletedCounts"],
                                    "properties": {
                                        "deleted": {"type": TYPE_BOOLEAN},
                                        "uid": {"type": TYPE_STRING},
                                        "deletedCounts": {
                                            "type": TYPE_OBJECT,
                                            "properties": {
                                                "profiles": {"type": TYPE_INTEGER},
                                                "triages": {"type": TYPE_INTEGER},
                                                "notes": {"type": TYPE_INTEGER},
                                                "identities": {"type": TYPE_INTEGER},
                                            },
                                        },
                                    },
                                }
                            }
                        },
                    },
                    "401": {"$ref": REF_ERROR_RESPONSE},
                    "403": {"$ref": REF_ERROR_RESPONSE},
                    "500": {"$ref": REF_ERROR_RESPONSE},
                },
            }
        },
        "/api/viewer/identities/resolve": {
            "post": {
                "tags": [TAG_VIEWER],
                "summary": "外部プロバイダ ID（LINE 等）の正規 UID 解決・明示アカウント連携",
                "description": "LINE Login 等の外部プロバイダ ID を正規 firebase_uid へ解決（新規時は自動マージせず独立作成）、または linkToUserId 指定時にログイン済みユーザーへ明示連携します (Issue #2725)。",
                "security": viewer_security,
                "requestBody": {
                    "required": True,
                    "content": {
                        MIME_APPLICATION_JSON: {
                            "schema": {
                                "type": TYPE_OBJECT,
                                "required": ["provider", "providerSub"],
                                "properties": {
                                    "provider": {"type": TYPE_STRING, "enum": ["google", "line", "apple"]},
                                    "providerSub": {"type": TYPE_STRING},
                                    "email": {"type": TYPE_STRING},
                                    "displayName": {"type": TYPE_STRING},
                                    "linkToUserId": {"type": TYPE_STRING},
                                },
                            }
                        }
                    },
                },
                "responses": {
                    "200": {
                        "description": "解決または連携完了",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": TYPE_OBJECT,
                                    "required": ["uid", "created", "linked", "user"],
                                    "properties": {
                                        "uid": {"type": TYPE_STRING},
                                        "created": {"type": TYPE_BOOLEAN},
                                        "linked": {"type": TYPE_BOOLEAN},
                                        "user": {"type": TYPE_OBJECT},
                                    },
                                }
                            }
                        },
                    },
                    "400": {"$ref": REF_ERROR_RESPONSE},
                    "401": {"$ref": REF_ERROR_RESPONSE},
                    "409": {"$ref": REF_ERROR_RESPONSE},
                    "500": {"$ref": REF_ERROR_RESPONSE},
                },
            }
        },
        "/api/viewer/identities/{provider}": {
            "delete": {
                "tags": [TAG_VIEWER],
                "summary": "連携済み外部プロバイダの解除",
                "description": "認証済みユーザーに紐付いた外部プロバイダを解除します。最後の 1 件はロックアウト防止のため 400 を返します (Issue #2725)。",
                "security": viewer_security,
                "parameters": [
                    {
                        "name": "provider",
                        "in": "path",
                        "required": True,
                        "schema": {"type": TYPE_STRING, "enum": ["google", "line", "apple"]},
                    }
                ],
                "responses": {
                    "200": {
                        "description": "解除完了",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": TYPE_OBJECT,
                                    "required": ["unlinked", "provider", "user"],
                                    "properties": {
                                        "unlinked": {"type": TYPE_BOOLEAN},
                                        "provider": {"type": TYPE_STRING},
                                        "user": {"type": TYPE_OBJECT},
                                    },
                                }
                            }
                        },
                    },
                    "400": {"$ref": REF_ERROR_RESPONSE},
                    "401": {"$ref": REF_ERROR_RESPONSE},
                    "404": {"$ref": REF_ERROR_RESPONSE},
                    "500": {"$ref": REF_ERROR_RESPONSE},
                },
            }
        },
        "/api/viewer/profiles": {
            "get": {
                "tags": [TAG_VIEWER],
                "summary": "ログインユーザーの事前条件プロファイル一覧を取得",
                "description": "Firebase ID Token / X-Viewer-User-Id / IAP JWT / X-Viewer-User-Email で識別されたユーザー自身の事前条件プロファイル一覧を返却します (Issue #2504, #2711)。",
                "security": viewer_security,
                "responses": {
                    "200": {
                        "description": "プロファイル一覧取得成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": TYPE_OBJECT,
                                    "required": ["profiles"],
                                    "properties": {
                                        "profiles": {
                                            "type": TYPE_ARRAY,
                                            "items": {"$ref": REF_VIEWER_PROFILE},
                                        }
                                    },
                                }
                            }
                        },
                    },
                    "401": {"$ref": REF_ERROR_RESPONSE},
                    "403": {"$ref": REF_ERROR_RESPONSE},
                    "500": {"$ref": REF_ERROR_RESPONSE},
                },
            },
            "post": {
                "tags": [TAG_VIEWER],
                "summary": "事前条件プロファイルを新規作成",
                "description": "ログインユーザー用の新しい事前条件3点セットプロファイルを作成します (Issue #2504)。",
                "security": viewer_security,
                "requestBody": {
                    "required": True,
                    "content": {
                        MIME_APPLICATION_JSON: {
                            "schema": {"$ref": REF_VIEWER_PROFILE_INPUT}
                        }
                    },
                },
                "responses": {
                    "201": {
                        "description": "プロファイル作成成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {"$ref": REF_VIEWER_PROFILE}
                            }
                        },
                    },
                    **error_responses,
                },
            },
        },
        "/api/viewer/profiles/{profile_id}": {
            "put": {
                "tags": [TAG_VIEWER],
                "summary": "事前条件プロファイルを更新",
                "description": "自身が所有する事前条件プロファイルを更新します。他ユーザー所有IDの場合は 404 を返却します (Issue #2504)。",
                "security": viewer_security,
                "parameters": [
                    {
                        "name": "profile_id",
                        "in": IN_PATH,
                        "required": True,
                        "schema": {"type": TYPE_INTEGER},
                        "description": "対象プロファイルID",
                    }
                ],
                "requestBody": {
                    "required": True,
                    "content": {
                        MIME_APPLICATION_JSON: {
                            "schema": {"$ref": REF_VIEWER_PROFILE_INPUT}
                        }
                    },
                },
                "responses": {
                    "200": {
                        "description": "プロファイル更新成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {"$ref": REF_VIEWER_PROFILE}
                            }
                        },
                    },
                    "404": {"$ref": REF_ERROR_RESPONSE},
                    **error_responses,
                },
            },
            "delete": {
                "tags": [TAG_VIEWER],
                "summary": "事前条件プロファイルを削除",
                "description": "自身が所有する事前条件プロファイルを削除します (Issue #2504)。",
                "security": viewer_security,
                "parameters": [
                    {
                        "name": "profile_id",
                        "in": IN_PATH,
                        "required": True,
                        "schema": {"type": TYPE_INTEGER},
                        "description": "削除対象プロファイルID",
                    }
                ],
                "responses": {
                    "200": {
                        "description": "プロファイル削除成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": TYPE_OBJECT,
                                    "properties": {
                                        "success": {"type": TYPE_BOOLEAN, "example": True},
                                        "id": {"type": TYPE_INTEGER, "example": 1},
                                    },
                                }
                            }
                        },
                    },
                    "404": {"$ref": REF_ERROR_RESPONSE},
                    "401": {"$ref": REF_ERROR_RESPONSE},
                    "403": {"$ref": REF_ERROR_RESPONSE},
                    "500": {"$ref": REF_ERROR_RESPONSE},
                },
            },
        },
        "/api/viewer/triage/{evaluation_id}": {
            "put": {
                "tags": [TAG_VIEWER],
                "summary": "物件の仕分け状態（検討中・値下げ待ち・見送り）を登録/更新",
                "description": (
                    "対象評価レコードに対するユーザー別仕分け状態（shortlisted/watching/passed/unreviewed）、目標指値、見送り理由・再浮上価格を永続化します。"
                    "shortlisted 登録時に triggerAiBrief=true の場合は AI 審査ブリーフ生成ステータスを queued へ遷移させます (Issue #2504)。"
                ),
                "security": viewer_security,
                "parameters": [
                    {
                        "name": "evaluation_id",
                        "in": IN_PATH,
                        "required": True,
                        "schema": {"type": TYPE_INTEGER},
                        "description": "対象 PropertyEvaluation ID",
                    }
                ],
                "requestBody": {
                    "required": True,
                    "content": {
                        MIME_APPLICATION_JSON: {
                            "schema": {"$ref": "#/components/schemas/ViewerTriageRequest"}
                        }
                    },
                },
                "responses": {
                    "200": {
                        "description": "仕分け状態更新成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {"$ref": "#/components/schemas/ViewerTriageResponse"}
                            }
                        },
                    },
                    "404": {"$ref": REF_ERROR_RESPONSE},
                    **error_responses,
                },
            }
        },
        "/api/viewer/tax-profile/schema": {
            "get": {
                "tags": [TAG_VIEWER],
                "summary": "投資家税務・融資設定フォームスキーマと現在プロファイルを取得",
                "description": (
                    "管理画面（UI設定フォーム）の動的描画用スキーマ定義（5グループ・35項目）と、"
                    "現在サーバーで有効な投資家税務プロファイルを返却します (Issue #2490)。"
                ),
                "security": viewer_security,
                "responses": {
                    "200": {
                        "description": "スキーマおよび現在プロファイル取得成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {"$ref": "#/components/schemas/TaxProfileSchemaResponse"}
                            }
                        },
                    },
                    "401": {"$ref": REF_ERROR_RESPONSE},
                    "403": {"$ref": REF_ERROR_RESPONSE},
                    "500": {"$ref": REF_ERROR_RESPONSE},
                },
            }
        },
        "/api/viewer/tax-simulate": {
            "post": {
                "tags": [TAG_VIEWER],
                "summary": "税引後CF・減価償却・名義配分/扶養枠シミュレーションを実行",
                "description": (
                    "物件スペックおよび任意の UI 設定オーバーライド（profile_override）に基づき、"
                    "中古簡便法減価償却・デッドクロス年・一棟アパート30:35:35共有スキームの実効税率/税引後CF、"
                    "または区分/戸建ての配偶者健保扶養枠フィット判定を決定論的に算出します (Issue #2490)。"
                ),
                "security": viewer_security,
                "requestBody": {
                    "required": True,
                    "content": {
                        MIME_APPLICATION_JSON: {
                            "schema": {"$ref": "#/components/schemas/TaxSimulateRequest"}
                        }
                    },
                },
                "responses": {
                    "200": {
                        "description": "税引後シミュレーション成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {"$ref": "#/components/schemas/TaxSimulateResponse"}
                            }
                        },
                    },
                    **error_responses,
                },
            }
        },
        "/api/viewer/recommendation-filters": _get_recommendation_filters_path_spec(viewer_security),
        "/api/viewer/valuation-model-config": {
            "get": {
                "tags": ["Viewer"],
                "summary": "DCF・ML計算モデル前提パラメータ取得",
                "description": "10年保有DCF理論価格モデル（構造別解体単価含む）および4モデルアンサンブルML査定（P10下限予測）の計算前提・採用定数を返却します。",
                "security": viewer_security,
                "responses": {
                    "200": {
                        "description": "計算モデル前提パラメータ取得成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "dcf": {"type": "object"},
                                        "ml": {"type": "object"},
                                        "reference_masters": {
                                            "type": "array",
                                            "items": {"type": "object"},
                                        },
                                    },
                                }
                            }
                        },
                    },
                    **error_responses,
                },
            }
        },
        "/api/viewer/reference-masters/{master_key}": {
            "get": {
                "tags": [TAG_VIEWER],
                "summary": "保有参照マスタ詳細レコード一覧取得（検索・ページング対応）",
                "description": (
                    "周辺賃料相場マスタ・期待利回り・地価公示/標準地・ハザード・用途地域・駅乗降客数・"
                    "自治体人口/所得・将来人口・マクロ経済・マンション建物マスタ（全11種）の保有レコード詳細を"
                    "キーワード検索およびページネーション付きで取得します (Issue #2603)。"
                ),
                "security": viewer_security,
                "parameters": [
                    {
                        "name": "master_key",
                        "in": IN_PATH,
                        "required": True,
                        "schema": {"type": TYPE_STRING},
                        "description": "参照マスタキー（例: rent_market_potential, land_price_point_potential）",
                    },
                    {
                        "name": "q",
                        "in": "query",
                        "required": False,
                        "schema": {"type": TYPE_STRING},
                        "description": "検索キーワード（部分一致・最大100文字）",
                    },
                    {
                        "name": "limit",
                        "in": "query",
                        "required": False,
                        "schema": {"type": TYPE_INTEGER, "default": 50, "minimum": 1, "maximum": 200},
                        "description": "取得件数上限（1〜200）",
                    },
                    {
                        "name": "offset",
                        "in": "query",
                        "required": False,
                        "schema": {"type": TYPE_INTEGER, "default": 0, "minimum": 0},
                        "description": "取得開始オフセット",
                    },
                ],
                "responses": {
                    "200": {
                        "description": "参照マスタ詳細レコード取得成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": TYPE_OBJECT,
                                    "properties": {
                                        "master": {"type": TYPE_OBJECT},
                                        "columns": {"type": "array", "items": {"type": TYPE_OBJECT}},
                                        "search_hint": {"type": TYPE_STRING},
                                        "total_count": {"type": TYPE_INTEGER},
                                        "filtered_count": {"type": TYPE_INTEGER},
                                        "limit": {"type": TYPE_INTEGER},
                                        "offset": {"type": TYPE_INTEGER},
                                        "q": {"type": TYPE_STRING},
                                        "rows": {"type": "array", "items": {"type": TYPE_OBJECT}},
                                    },
                                }
                            }
                        },
                    },
                    **error_responses,
                },
            }
        },
        "/api/viewer/properties/{evaluation_id}/dcf-breakdown": {
            "get": {
                "tags": [TAG_VIEWER],
                "summary": "単一物件の10年DCF理論価格 完全計算内訳を取得",
                "description": (
                    "対象評価レコードの元物件データから決定論的・AI不使用で10年保有DCF理論価格を再算出し、"
                    "10年純収益PV・10年後出口PV（収益復帰価格 vs 土地建物残存フロア・解体費、"
                    "および10年後土地・建物売却価格の算出根拠 land_basis / building_basis）・初期改修/開発費・"
                    "採用前提パラメータ・1〜10年次キャッシュフロー推移を返却します (Issue #2599, #2625)。"
                ),
                "security": viewer_security,
                "parameters": [
                    {
                        "name": "evaluation_id",
                        "in": IN_PATH,
                        "required": True,
                        "schema": {"type": TYPE_INTEGER},
                        "description": "PropertyEvaluation レコード ID",
                    }
                ],
                "responses": {
                    "200": {
                        "description": "DCF完全計算内訳取得成功",
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": TYPE_OBJECT,
                                    "properties": {
                                        "success": {"type": TYPE_BOOLEAN},
                                        "evaluation_id": {"type": TYPE_INTEGER},
                                        "company": {"type": TYPE_STRING},
                                        "property_type": {"type": TYPE_STRING},
                                        "property_name": {"type": TYPE_STRING},
                                        "stored_dcf_theoretical_price_man": {
                                            "type": TYPE_INTEGER,
                                            "nullable": True,
                                        },
                                        "breakdown": {"type": TYPE_OBJECT},
                                    },
                                }
                            }
                        },
                    },
                    "404": {"$ref": REF_ERROR_RESPONSE},
                    **error_responses,
                },
            }
        },
    }


def _get_recommendation_filters_path_spec(viewer_security):
    ref_response = "#/components/schemas/RecommendationFilterConfigResponse"
    ref_write_request = "#/components/schemas/RecommendationFilterConfigWriteRequest"
    ref_conflict = "#/components/schemas/RecommendationFilterConfigConflictResponse"

    def _config_key_param():
        return {
            "name": "config_key",
            "in": "query",
            "required": False,
            "schema": {"type": TYPE_STRING, "default": "default"},
            "description": "対象の設定キー（デフォルト: default）",
        }

    def _write_request_body():
        return {
            "required": True,
            "content": {MIME_APPLICATION_JSON: {"schema": {"$ref": ref_write_request}}},
        }

    def _write_responses():
        return {
            "200": {
                "description": "フィルタ設定更新成功",
                "content": {MIME_APPLICATION_JSON: {"schema": {"$ref": ref_response}}},
            },
            "400": {"$ref": REF_ERROR_RESPONSE},
            "401": {"$ref": REF_ERROR_RESPONSE},
            "403": {"$ref": REF_ERROR_RESPONSE},
            "409": {
                "description": "楽観ロックバージョン競合",
                "content": {MIME_APPLICATION_JSON: {"schema": {"$ref": ref_conflict}}},
            },
            "500": {"$ref": REF_ERROR_RESPONSE},
        }

    return {
        "get": {
            "tags": [TAG_VIEWER],
            "summary": "割安物件ピックアップ用フィルタ設定・デフォルト値・UIスキーマを取得",
            "description": (
                "Cloud SQL（recommendation_filter_config）に永続化された割安物件ピックアップ一次フィルタ設定、"
                "ビルトインデフォルト値、および将来UI編集画面向けのフォームスキーマ定義を返却します (Issue #2495)。"
            ),
            "security": viewer_security,
            "parameters": [_config_key_param()],
            "responses": {
                "200": {
                    "description": "フィルタ設定取得成功",
                    "content": {MIME_APPLICATION_JSON: {"schema": {"$ref": ref_response}}},
                },
                "401": {"$ref": REF_ERROR_RESPONSE},
                "403": {"$ref": REF_ERROR_RESPONSE},
                "500": {"$ref": REF_ERROR_RESPONSE},
            },
        },
        "put": {
            "tags": [TAG_VIEWER],
            "summary": "割安物件ピックアップ用フィルタ設定を全量更新または初期値リセット",
            "description": (
                "割安物件ピックアップ一次フィルタ設定をバリデーションの上 Cloud SQL に保存します。"
                "expected_version 指定時は楽観ロックを検証し、競合時は 409 Conflict を返します。"
                "reset=true 指定時はビルトインデフォルト値へリセットします (Issue #2495)。"
            ),
            "security": viewer_security,
            "parameters": [_config_key_param()],
            "requestBody": _write_request_body(),
            "responses": _write_responses(),
        },
        "patch": {
            "tags": [TAG_VIEWER],
            "summary": "割安物件ピックアップ用フィルタ設定を部分更新",
            "description": (
                "現在の Cloud SQL 設定をベースに指定フィールドのみ部分マージ更新します。"
                "expected_version による楽観ロックに対応します (Issue #2495)。"
            ),
            "security": viewer_security,
            "parameters": [_config_key_param()],
            "requestBody": _write_request_body(),
            "responses": _write_responses(),
        },
    }


def _get_viewer_api_schemas():
    return {
        "ViewerPropertyItem": {
            "type": TYPE_OBJECT,
            "properties": {
                "id": {"type": TYPE_INTEGER, "example": 12345},
                "propertyId": {"type": TYPE_INTEGER, "nullable": True, "example": 987},
                "company": {"type": TYPE_STRING, "example": "kenbiya"},
                "propertyType": {"type": TYPE_STRING, "example": "invest_apartment"},
                "propertyName": {"type": TYPE_STRING, "example": "練馬区一棟アパート"},
                "pageUrl": {"type": TYPE_STRING, "example": "https://www.kenbiya.com/pp2/example/"},
                "price": {"type": TYPE_INTEGER, "nullable": True, "description": "売出価格（円）", "example": 70000000},
                "priceMan": {"type": TYPE_INTEGER, "nullable": True, "description": "売出価格（万円）", "example": 7000},
                "priceStr": {"type": TYPE_STRING, "example": "7,000万円"},
                "address": {"type": TYPE_STRING, "example": "東京都練馬区光が丘1-1-1"},
                "prefecture": {"type": TYPE_STRING, "example": "東京都"},
                "city": {"type": TYPE_STRING, "example": "練馬区"},
                "stationName": {"type": TYPE_STRING, "example": "光が丘"},
                "walkMin": {"type": TYPE_INTEGER, "nullable": True, "example": 7},
                "structure": {"type": TYPE_STRING, "example": "RC"},
                "ageYears": {"type": TYPE_INTEGER, "nullable": True, "example": 18},
                "units": {"type": TYPE_INTEGER, "nullable": True, "example": 8},
                "routes": {
                    "type": TYPE_ARRAY,
                    "items": {
                        "type": TYPE_OBJECT,
                        "properties": {
                            "railway": {"type": TYPE_STRING},
                            "station": {"type": TYPE_STRING},
                            "walkMinute": {"type": TYPE_INTEGER, "nullable": True},
                        },
                    },
                },
                "senyuMenseki": {"type": TYPE_NUMBER, "nullable": True},
                "tochiMenseki": {"type": TYPE_NUMBER, "nullable": True},
                "tatemonoMenseki": {"type": TYPE_NUMBER, "nullable": True},
                "kenpei": {"type": TYPE_STRING, "nullable": True, "description": "建ぺい率（例: '60%'）"},
                "youseki": {"type": TYPE_STRING, "nullable": True, "description": "容積率（例: '200%'）"},
                "youtoChiiki": {"type": TYPE_STRING, "nullable": True, "description": "用途地域"},
                "madori": {"type": TYPE_STRING, "nullable": True},
                "kouzou": {"type": TYPE_STRING, "nullable": True},
                "kaisu": {"type": TYPE_STRING, "nullable": True},
                "chikunengetsu": {"type": TYPE_STRING, "nullable": True},
                "chikunengetsuStr": {"type": TYPE_STRING, "nullable": True},
                "kanrihi": {"type": TYPE_INTEGER, "nullable": True, "description": "管理費（円/月）"},
                "syuzenTsumitate": {"type": TYPE_INTEGER, "nullable": True, "description": "修繕積立金（円/月）"},
                "chidai": {"type": TYPE_INTEGER, "nullable": True, "description": "月額地代（円/月）"},
                "grossYield": {"type": TYPE_NUMBER, "nullable": True, "description": "掲載表面利回り（%）"},
                "grossYieldPct": {"type": TYPE_NUMBER, "nullable": True, "description": "掲載表面利回り（%）"},
                "annualRent": {"type": TYPE_INTEGER, "nullable": True, "description": "掲載年間賃料（円/年）"},
                "annualRentMan": {"type": TYPE_NUMBER, "nullable": True, "description": "掲載年間賃料（万円/年）"},
                "currentStatus": {"type": TYPE_STRING, "nullable": True},
                "daysOnMarket": {"type": TYPE_INTEGER, "nullable": True},
                "priceDropCount": {"type": TYPE_INTEGER, "example": 1},
                "latestPriceDropMan": {"type": TYPE_INTEGER, "nullable": True, "example": -500},
                "isPublished": {"type": TYPE_BOOLEAN, "example": True},
                "delistedAt": {"type": TYPE_STRING, "format": FORMAT_DATE_TIME, "nullable": True},
                "isDailyPick": {"type": TYPE_BOOLEAN, "example": True, "description": "サイト用ピックアップ（Slack厳選またはトラック内上位P%該当）"},
                "isSlackNotified": {"type": TYPE_BOOLEAN, "example": True, "description": "Slack日次厳選・AI多面鑑定済みフラグ"},
                "slackNotifiedAt": {"type": TYPE_STRING, "format": FORMAT_DATE_TIME, "nullable": True},
                "recommendationReason": {"type": TYPE_STRING, "example": "【💰高CF・高利回り: 実質利回り 8.6% / DSCR 1.45】"},
                "pickupTracks": {
                    "type": TYPE_ARRAY,
                    "items": {
                        "type": TYPE_STRING,
                        "enum": ["asset_bargain", "high_cf", "sekisan_over", "price_drop"],
                    },
                    "description": "該当した4大投資家ペルソナ・ピックアップトラック一覧（複数該当時はマルチバッジ表示）",
                },
                "primaryPickupTrack": {
                    "type": TYPE_STRING,
                    "nullable": True,
                    "enum": ["asset_bargain", "high_cf", "sekisan_over", "price_drop"],
                    "description": "最優先ピックアップトラックID",
                },
                "isAnomaly": {"type": TYPE_BOOLEAN, "example": False},
                "anomalyReason": {"type": TYPE_STRING, "nullable": True},
                "qualificationTier": {
                    "type": TYPE_STRING,
                    "enum": ["exact_pass", "near_pass", "below_threshold"],
                },
                "targetBidPriceMan": {"type": TYPE_INTEGER, "nullable": True, "example": 6500},
                "targetBidDiscountPct": {"type": TYPE_NUMBER, "nullable": True, "example": 8.5},
                "inputDate": {"type": TYPE_STRING, "nullable": True},
                "updateDateTime": {"type": TYPE_STRING, "nullable": True},
                "evaluation": {"type": TYPE_OBJECT, "description": "ML/DCF/積算評価（価格・CF系は万円、estimatedAnnualRentは円）"},
                "riskFlags": {"type": TYPE_OBJECT, "description": "再建築不可・借地・調整区域・擁壁等の構造化リスクフラグ"},
                "triage": {"type": TYPE_OBJECT, "description": "ユーザー別仕分け状態"},
                "briefStatus": {
                    "type": TYPE_STRING,
                    "enum": ["not_started", "queued", "ready", "failed"],
                },
                "municipalPotential": {"type": TYPE_OBJECT, "nullable": True},
                "stationPotential": {"type": TYPE_OBJECT, "nullable": True},
            },
        },
        "ViewerPropertiesResponse": {
            "type": TYPE_OBJECT,
            "required": ["items", "syncedAt"],
            "properties": {
                "items": {
                    "type": TYPE_ARRAY,
                    "items": {"$ref": "#/components/schemas/ViewerPropertyItem"},
                },
                "nextCursor": {"type": TYPE_STRING, "nullable": True},
                "summary": {
                    "type": TYPE_OBJECT,
                    "properties": {
                        "unreviewedCount": {"type": TYPE_INTEGER},
                        "priceDroppedCount": {"type": TYPE_INTEGER},
                        "nearPassCount": {"type": TYPE_INTEGER},
                        "quarantinedAnomalyCount": {"type": TYPE_INTEGER},
                        "dailyPicksCount": {"type": TYPE_INTEGER},
                        "todayDailyPicksCount": {"type": TYPE_INTEGER},
                        "latestSlackNotifiedAt": {"type": TYPE_STRING, "format": FORMAT_DATE_TIME, "nullable": True},
                    },
                },
                "syncedAt": {"type": TYPE_STRING, "format": FORMAT_DATE_TIME},
            },
        },
        "ViewerSearchProfileInput": {
            "type": TYPE_OBJECT,
            "properties": {
                "name": {"type": TYPE_STRING, "example": "5棟10室アパート"},
                "isDefault": {"type": TYPE_BOOLEAN, "example": True},
                "constraints": {
                    "type": TYPE_OBJECT,
                    "description": "物件制約条件（prefectures, cities, propertyTypes, maxPriceMan, minUnits, maxWalkMin, maxAgeYears, excludeUnbuildable等）",
                },
                "financing": {
                    "type": TYPE_OBJECT,
                    "description": "融資・税務前提（downPaymentRatio, interestRate, loanYears等）",
                },
                "criteria": {
                    "type": TYPE_OBJECT,
                    "description": "合格ライン（minNetYieldPct, minAnnualCfMan, minDscr, minSekisanRatioPct, nearPassBidGapPct等）",
                },
            },
        },
        "ViewerSearchProfile": {
            "allOf": [
                {"$ref": REF_VIEWER_PROFILE_INPUT},
                {
                    "type": TYPE_OBJECT,
                    "required": ["id", "name"],
                    "properties": {
                        "id": {"type": TYPE_INTEGER, "example": 1},
                        "createdAt": {"type": TYPE_STRING, "format": FORMAT_DATE_TIME, "nullable": True},
                        "updatedAt": {"type": TYPE_STRING, "format": FORMAT_DATE_TIME, "nullable": True},
                    },
                },
            ]
        },
        "ViewerPropertyCountResponse": {
            "type": TYPE_OBJECT,
            "required": ["exactPassCount", "nearPassCount", "quarantinedAnomalyCount", "totalActiveMarketCount"],
            "properties": {
                "exactPassCount": {"type": TYPE_INTEGER, "example": 12},
                "nearPassCount": {"type": TYPE_INTEGER, "example": 28},
                "quarantinedAnomalyCount": {"type": TYPE_INTEGER, "example": 14},
                "totalActiveMarketCount": {"type": TYPE_INTEGER, "example": 4120},
            },
        },
        "ViewerTriageRequest": {
            "type": TYPE_OBJECT,
            "required": ["status"],
            "properties": {
                "status": {
                    "type": TYPE_STRING,
                    "enum": ["unreviewed", "shortlisted", "watching", "passed"],
                    "example": "shortlisted",
                },
                "passReason": {"type": TYPE_STRING, "nullable": True, "example": "overpriced"},
                "passReasonMemo": {"type": TYPE_STRING, "nullable": True},
                "targetBidPriceMan": {"type": TYPE_INTEGER, "nullable": True, "example": 6400},
                "reappearPriceMan": {"type": TYPE_INTEGER, "nullable": True, "example": 6000},
                "triggerAiBrief": {"type": TYPE_BOOLEAN, "default": True},
            },
        },
        "ViewerTriageResponse": {
            "type": TYPE_OBJECT,
            "required": ["evaluationId", "status", "briefStatus"],
            "properties": {
                "evaluationId": {"type": TYPE_INTEGER, "example": 12345},
                "status": {"type": TYPE_STRING, "enum": ["unreviewed", "shortlisted", "watching", "passed"]},
                "passReason": {"type": TYPE_STRING, "nullable": True},
                "passReasonMemo": {"type": TYPE_STRING},
                "targetBidPriceMan": {"type": TYPE_INTEGER, "nullable": True},
                "reappearPriceMan": {"type": TYPE_INTEGER, "nullable": True},
                "briefStatus": {"type": TYPE_STRING, "enum": ["not_started", "queued", "ready", "failed"]},
                "updatedAt": {"type": TYPE_STRING, "format": FORMAT_DATE_TIME, "nullable": True},
            },
        },
        "TaxProfileSchemaResponse": {
            "type": TYPE_OBJECT,
            "required": ["schema", "profile"],
            "properties": {
                "schema": {
                    "type": TYPE_OBJECT,
                    "properties": {
                        "version": {"type": TYPE_STRING, "example": "1.0.0"},
                        "groups": {"type": TYPE_ARRAY, "items": {"type": TYPE_OBJECT}},
                        "fields": {"type": TYPE_ARRAY, "items": {"type": TYPE_OBJECT}},
                    },
                },
                "profile": {"type": TYPE_OBJECT, "description": "5グループ構成の現在有効な投資家税務プロファイル"},
            },
        },
        "TaxSimulateRequest": {
            "type": TYPE_OBJECT,
            "required": ["property"],
            "properties": {
                "property": {
                    "type": TYPE_OBJECT,
                    "description": "シミュレーション対象物件オブジェクト",
                    "properties": {
                        "propertyType": {"type": TYPE_STRING, "example": "investmentapartment"},
                        "price": {"type": TYPE_INTEGER, "description": "売出価格（円）", "example": 70000000},
                        "grossYield": {"type": TYPE_NUMBER, "example": 7.5},
                        "annualRent": {"type": TYPE_INTEGER, "example": 5250000},
                        "kouzou": {"type": TYPE_STRING, "example": "RC造"},
                        "chikunengetsuStr": {"type": TYPE_STRING, "example": "1999年1月"},
                        "soukosu": {"type": TYPE_INTEGER, "example": 8},
                        "tochiMenseki": {"type": TYPE_NUMBER, "example": 200.0},
                        "tatemonoMenseki": {"type": TYPE_NUMBER, "example": 250.0},
                        "address": {"type": TYPE_STRING, "example": "東京都練馬区光が丘1-1-1"},
                        "kanrihi": {"type": TYPE_INTEGER, "example": 0},
                        "shuzenTsumitatekin": {"type": TYPE_INTEGER, "example": 0},
                    },
                },
                "asking_price_man": {"type": TYPE_NUMBER, "nullable": True, "description": "売出価格の明示指定（万円）", "example": 7000},
                "annual_rent_man": {"type": TYPE_NUMBER, "nullable": True, "description": "年間賃料の明示指定（万円）", "example": 525},
                "building_ratio_override": {"type": TYPE_NUMBER, "nullable": True, "description": "建物割合の任意上書き（0.0〜1.0）", "example": 0.5},
                "depreciation_years_override": {"type": TYPE_INTEGER, "nullable": True, "description": "減価償却年数の任意上書き（年）", "example": 20},
                "profile_override": {
                    "type": TYPE_OBJECT,
                    "nullable": True,
                    "description": "UI画面入力による投資家プロファイル部分上書き（GET /api/viewer/tax-profile/schema 準拠）",
                },
            },
        },
        "TaxSimulateResponse": {
            "type": TYPE_OBJECT,
            "required": ["simulation", "profile"],
            "properties": {
                "simulation": {
                    "type": TYPE_OBJECT,
                    "properties": {
                        "mode": {
                            "type": TYPE_STRING,
                            "enum": ["shared_apartment_scheme", "spouse_dependent_fit"],
                        },
                        "asking_price_man": {"type": TYPE_NUMBER, "example": 7000.0},
                        "annual_rent_yen": {"type": TYPE_INTEGER, "example": 5250000},
                        "annual_noi_yen": {"type": TYPE_INTEGER, "example": 4305000},
                        "depreciation": {"type": TYPE_OBJECT},
                        "shared_scheme": {"type": TYPE_OBJECT, "nullable": True},
                        "spouse_dependent_fit": {"type": TYPE_OBJECT, "nullable": True},
                    },
                },
                "profile": {"type": TYPE_OBJECT},
            },
        },
        "RecommendationFilterConfigWriteRequest": {
            "type": TYPE_OBJECT,
            "properties": {
                "config": {
                    "type": TYPE_OBJECT,
                    "description": "更新対象のフィルタ設定（common / categories / tracks）。reset=true でない場合は必須。",
                },
                "expected_version": {
                    "type": TYPE_INTEGER,
                    "nullable": True,
                    "minimum": 0,
                    "description": "楽観ロック用の期待バージョン番号",
                },
                "reset": {
                    "type": TYPE_BOOLEAN,
                    "default": False,
                    "description": "true の場合はビルトインデフォルト値へリセット",
                },
                "note": {
                    "type": TYPE_STRING,
                    "description": "変更理由・運用メモ",
                },
            },
        },
        "RecommendationFilterConfigResponse": {
            "type": TYPE_OBJECT,
            "required": ["config_key", "source", "version", "config", "defaults", "schema"],
            "properties": {
                "config_key": {"type": TYPE_STRING, "example": "default"},
                "source": {"type": TYPE_STRING, "enum": ["db", "default"]},
                "version": {"type": TYPE_INTEGER, "example": 1},
                "updated_by": {"type": TYPE_STRING, "nullable": True},
                "updated_at": {"type": TYPE_STRING, "format": "date-time", "nullable": True},
                "note": {"type": TYPE_STRING, "nullable": True},
                "config": {"type": TYPE_OBJECT, "description": "現在有効なフィルタ設定（common / categories / tracks）"},
                "defaults": {"type": TYPE_OBJECT, "description": "ビルトインデフォルト設定"},
                "schema": {"type": TYPE_OBJECT, "description": "将来UIフォーム描画用メタデータ・スキーマ（common / categories / tracks / track_fields）"},
            },
        },
        "RecommendationFilterConfigConflictResponse": {
            "type": TYPE_OBJECT,
            "required": ["success", "message", "expected_version", "actual_version"],
            "properties": {
                "success": {"type": TYPE_BOOLEAN, "example": False},
                "message": {"type": TYPE_STRING},
                "expected_version": {"type": TYPE_INTEGER},
                "actual_version": {"type": TYPE_INTEGER},
            },
        },
    }


def get_openapi_spec_dict():
    return {
        "openapi": "3.0.0",
        "info": {
            "title": "Realestate Price Estimation API",
            "description": "不動産の価格推定（ML/DCF）・評価済み物件取得（Viewer）・税引後CF/減価償却/名義配分シミュレーションを提供する統合API。",
            "version": "1.2.0"
        },
        "servers": [
            {
                "url": "/",
                "description": "Current Host"
            },
            {
                "url": "http://localhost:8000",
                "description": "Local Development Server"
            }
        ],
        "security": [
            {
                "ApiKeyAuth": []
            }
        ],
        "paths": {
            "/api/evaluation/predict/mansion": {
                "post": {
                    "summary": "マンション推定価格予測を実行",
                    "description": "送信されたマンションデータをもとに価格推定を行います。周辺地価や地域統計情報は自動補完されます。",
                    "requestBody": {
                        "required": True,
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": "object",
                                    "required": ["property_data"],
                                    "properties": {
                                        "property_data": {
                                            "$ref": "#/components/schemas/MansionPropertyData"
                                        },
                                        "interior_score": {
                                            "$ref": REF_INTERIOR_SCORE
                                        },
                                        "layout_score": {
                                            "$ref": REF_LAYOUT_SCORE
                                        }
                                    }
                                }
                            }
                        }
                    },
                    "responses": {
                        "200": {
                            "$ref": REF_SUCCESS_RESPONSE
                        },
                        "400": {
                            "$ref": REF_ERROR_RESPONSE
                        },
                        "500": {
                            "$ref": REF_ERROR_RESPONSE
                        }
                    }
                }
            },
            "/api/evaluation/predict/kodate": {
                "post": {
                    "summary": "戸建推定価格予測を実行",
                    "description": "送信された戸建データをもとに価格推定を行います。",
                    "requestBody": {
                        "required": True,
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": "object",
                                    "required": ["property_data"],
                                    "properties": {
                                        "property_data": {
                                            "$ref": "#/components/schemas/KodatePropertyData"
                                        },
                                        "interior_score": {
                                            "$ref": REF_INTERIOR_SCORE
                                        },
                                        "layout_score": {
                                            "$ref": REF_LAYOUT_SCORE
                                        }
                                    }
                                }
                            }
                        }
                    },
                    "responses": {
                        "200": {
                            "$ref": REF_SUCCESS_RESPONSE
                        },
                        "400": {
                            "$ref": REF_ERROR_RESPONSE
                        },
                        "500": {
                            "$ref": REF_ERROR_RESPONSE
                        }
                    }
                }
            },
            "/api/evaluation/predict/apartment": {
                "post": {
                    "summary": "一棟アパート（投資用）推定価格予測を実行",
                    "description": "送信されたアパートデータをもとに価格推定を行います。収益還元用の年間賃料や利回りを含めることができます。",
                    "requestBody": {
                        "required": True,
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": "object",
                                    "required": ["property_data"],
                                    "properties": {
                                        "property_data": {
                                            "$ref": "#/components/schemas/ApartmentPropertyData"
                                        },
                                        "interior_score": {
                                            "$ref": REF_INTERIOR_SCORE
                                        },
                                        "layout_score": {
                                            "$ref": REF_LAYOUT_SCORE
                                        }
                                    }
                                }
                            }
                        }
                    },
                    "responses": {
                        "200": {
                            "$ref": REF_SUCCESS_RESPONSE
                        },
                        "400": {
                            "$ref": REF_ERROR_RESPONSE
                        },
                        "500": {
                            "$ref": REF_ERROR_RESPONSE
                        }
                    }
                }
            },
            "/api/evaluation/predict/tochi": {
                "post": {
                    "summary": "土地推定価格予測を実行",
                    "description": "送信された土地データをもとに価格推定を行います。",
                    "requestBody": {
                        "required": True,
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": "object",
                                    "required": ["property_data"],
                                    "properties": {
                                        "property_data": {
                                            "$ref": "#/components/schemas/TochiPropertyData"
                                        },
                                        "interior_score": {
                                            "$ref": REF_INTERIOR_SCORE
                                        },
                                        "layout_score": {
                                            "$ref": REF_LAYOUT_SCORE
                                        }
                                    }
                                }
                            }
                        }
                    },
                    "responses": {
                        "200": {
                            "$ref": REF_SUCCESS_RESPONSE
                        },
                        "400": {
                            "$ref": REF_ERROR_RESPONSE
                        },
                        "500": {
                            "$ref": REF_ERROR_RESPONSE
                        }
                    }
                }
            },
            "/api/evaluation/predict-by-url": {
                "post": {
                    "summary": "物件詳細URLから価格推定を実行",
                    "description": "不動産ポータル等の個別物件詳細URLをもとに、自動パースおよび機械学習アンサンブルモデルによる推定理論価格を算出します。3段階キャッシュ（推論キャッシュ、DB物件データ、リアルタイムクローリング）により高速応答します。",
                    "requestBody": {
                        "required": True,
                        "content": {
                            MIME_APPLICATION_JSON: {
                                "schema": {
                                    "type": "object",
                                    "required": ["url"],
                                    "properties": {
                                        "url": {
                                            "type": "string",
                                            "description": "不動産物件詳細ページのURL",
                                            "example": "https://www.rehouse.co.jp/buy/mansion/bkdetail/FKPBAA05/"
                                        },
                                        "property_type": {
                                            "type": "string",
                                            "enum": ["mansion", "kodate", "tochi", "apartment"],
                                            "description": "物件種別の明示指定（省略時はURLまたはページ内容から自動判別）",
                                            "example": "mansion"
                                        },
                                        "force_refresh": {
                                            "type": "boolean",
                                            "default": False,
                                            "description": "true の場合、キャッシュをバイパスして強制再取得"
                                        },
                                        "interior_score": {
                                            "$ref": REF_INTERIOR_SCORE
                                        },
                                        "layout_score": {
                                            "$ref": REF_LAYOUT_SCORE
                                        }
                                    }
                                }
                            }
                        }
                    },
                    "responses": {
                        "200": {
                            "description": "価格推定成功",
                            "content": {
                                MIME_APPLICATION_JSON: {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "success": {
                                                "type": "boolean",
                                                "example": True
                                            },
                                            "url": {
                                                "type": "string",
                                                "example": "https://www.rehouse.co.jp/buy/mansion/bkdetail/FKPBAA05/"
                                            },
                                            "data_source": {
                                                "type": "string",
                                                "example": "evaluation_cache"
                                            },
                                            "site": {
                                                "type": "string",
                                                "example": "mitsui"
                                            },
                                            "property_type": {
                                                "type": "string",
                                                "example": "mansion"
                                            },
                                            "property_info": {
                                                "type": "object"
                                            },
                                            "prediction": {
                                                "type": "object",
                                                "properties": {
                                                    "first_stage_predicted_price": {
                                                        "type": "integer",
                                                        "example": 4850
                                                    },
                                                    "second_stage_predicted_price": {
                                                        "type": "integer",
                                                        "example": 4920
                                                    },
                                                    "price_gap": {
                                                        "type": "integer",
                                                        "example": 350
                                                    },
                                                    "divergence_ratio": {
                                                        "type": "number",
                                                        "example": 1.078
                                                    },
                                                    "is_bargain": {
                                                        "type": "boolean",
                                                        "example": False
                                                    },
                                                    "expected_gross_yield": {
                                                        "type": "number",
                                                        "description": "地域・物件状態から算定した期待表面利回り (%) ※AI不使用",
                                                        "example": 5.45
                                                    },
                                                    "expected_net_yield": {
                                                        "type": "number",
                                                        "description": "地域・物件状態から算定した期待実質利回り / NCF Cap Rate (%) ※AI不使用",
                                                        "example": 3.92
                                                    },
                                                    "estimated_annual_rent": {
                                                        "type": "integer",
                                                        "description": "周辺賃料相場＋物件スペック補正による推定適正年間賃料（円/年） ※AI不使用",
                                                        "example": 2480000
                                                    },
                                                    "dcf_theoretical_price": {
                                                        "type": "integer",
                                                        "description": "10年保有DCF法により逆算したDCF理論価格（万円） ※AI不使用",
                                                        "example": 4520
                                                    },
                                                    "dcf_breakdown": {
                                                        "type": "object",
                                                        "description": "10年保有DCF理論価格の完全計算内訳（10年純収益PV・10年後出口PV・10年後土地/建物売却根拠 land_basis/building_basis・解体費・年次CF推移）"
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        },
                        "400": {
                            "$ref": REF_ERROR_RESPONSE
                        },
                        "403": {
                            "$ref": REF_ERROR_RESPONSE
                        },
                        "410": {
                            "$ref": REF_ERROR_RESPONSE
                        },
                        "422": {
                            "$ref": REF_ERROR_RESPONSE
                        },
                        "429": {
                            "$ref": REF_ERROR_RESPONSE
                        },
                        "500": {
                            "$ref": REF_ERROR_RESPONSE
                        }
                    }
                }
            },
            **_get_viewer_api_paths(),
        },
        "components": {
            "schemas": {
                **_get_viewer_api_schemas(),
                "InteriorScore": {
                    "type": "number",
                    "description": "内装評価スコア (1.0〜5.0)。二次予測で使用。",
                    "default": 3.0,
                    "example": 4.2
                },
                "LayoutScore": {
                    "type": "number",
                    "description": "間取り評価スコア (1.0〜5.0)。二次予測で使用。",
                    "default": 3.0,
                    "example": 3.8
                },
                "CommonPropertyData": {
                    "type": "object",
                    "required": ["price", "address"],
                    "properties": {
                        "price": {
                            "type": "integer",
                            "description": "販売価格（円）。※必須",
                            "example": 45000000
                        },
                        "address": {
                            "type": "string",
                            "description": "物件の住所（市区町村地価・所得・ハザードマスタ自動引き当て用）。※必須",
                            "example": "東京都世田谷区桜丘1-1"
                        },
                        "address1": {
                            "type": "string",
                            "description": "都道府県名",
                            "example": "東京都"
                        },
                        "address2": {
                            "type": "string",
                            "description": "市区町村名",
                            "example": "世田谷区"
                        },
                        "station1": {
                            "type": "string",
                            "description": "最寄り駅名（駅ポテンシャル・乗降客数引き当て用）",
                            "example": "経堂"
                        },
                        "railway1": {
                            "type": "string",
                            "description": "最寄り沿線名",
                            "example": "小田急小田原線"
                        },
                        "railwayWalkMinute1": {
                            "type": "integer",
                            "description": "最寄り駅からの徒歩分数（分）。デフォルト 15 分",
                            "example": 8
                        },
                        "traffic": {
                            "type": "string",
                            "description": "交通テキスト（バス乗車分数や停歩が自動抽出されます）",
                            "example": "小田急線 経堂駅 徒歩8分"
                        },
                        "busStation1": {
                            "type": "string",
                            "description": "最寄りバス停名",
                            "example": "桜丘一丁目"
                        },
                        "busWalkMinute1": {
                            "type": "integer",
                            "description": "バス停徒歩分数（分）",
                            "example": 2
                        },
                        "chikunengetsuStr": {
                            "type": "string",
                            "description": "築年月（和暦・西暦どちらも可）",
                            "example": "平成15年10月"
                        },
                        "chikunen": {
                            "type": "number",
                            "description": "築年数（年）。chikunengetsuStrの代わりに数値を直接渡すことも可能",
                            "example": 21.0
                        },
                        "kouzou": {
                            "type": "string",
                            "description": "建物の構造（RC, SRC, 鉄骨造, 軽量鉄骨造, 木造など）",
                            "example": "RC"
                        },
                        "yousekiStr": {
                            "type": "string",
                            "description": "指定容積率（%不要。文字列。例: \"200\"）",
                            "example": "200"
                        },
                        "youseki": {
                            "type": "number",
                            "description": "指定容積率数値（%不要。例: 200）",
                            "example": 200
                        },
                        "kenpeiStr": {
                            "type": "string",
                            "description": "指定建ぺい率（%不要。文字列。例: \"60\"）",
                            "example": "60"
                        },
                        "kenpei": {
                            "type": "number",
                            "description": "指定建ぺい率数値（%不要。例: 60）",
                            "example": 60
                        },
                        "youtoChiiki": {
                            "type": "string",
                            "description": "用途地域（第一種住居地域、商業地域など）",
                            "example": "第一種低層住居専用地域"
                        },
                        "kuiki": {
                            "type": "string",
                            "description": "都市計画区域（市街化区域、市街化調整区域など）",
                            "example": "市街化区域"
                        },
                        "tochikenri": {
                            "type": "string",
                            "description": "土地権利形態（所有権、借地権、定期借地権、底地など。借地割合を自動補正）",
                            "example": "所有権"
                        },
                        "chimoku": {
                            "type": "string",
                            "description": "地目（宅地、畑、山林など）",
                            "example": "宅地"
                        },
                        "biko": {
                            "type": "string",
                            "description": "備考（再建築不可、市街化調整区域、定期借地、旗竿地などの判定キー）",
                            "example": "閑静な住宅街、日当たり良好"
                        }
                    }
                },
                "MansionPropertyData": {
                    "allOf": [
                        {"$ref": REF_COMMON_PROPERTY_DATA},
                        {
                            "type": "object",
                            "required": ["senyuMenseki"],
                            "properties": {
                                "senyuMenseki": {
                                    "type": "number",
                                    "description": "専有面積 (㎡)。※必須",
                                    "example": 72.5
                                },
                                "balconyMenseki": {
                                    "type": "number",
                                    "description": "バルコニー面積 (㎡)",
                                    "example": 11.2
                                },
                                "floorPlan": {
                                    "type": "string",
                                    "description": "間取り（3LDK, 2LDK, 1Kなど）",
                                    "example": "3LDK"
                                },
                                "shozaikai": {
                                    "type": "integer",
                                    "description": "所在階",
                                    "example": 5
                                },
                                "souKaisu": {
                                    "type": "integer",
                                    "description": "総階数",
                                    "example": 12
                                },
                                "muki": {
                                    "type": "string",
                                    "description": "主要採光方角（南, 南東, 東など）",
                                    "example": "南"
                                },
                                "kanrihi": {
                                    "type": "integer",
                                    "description": "月額管理費（円）",
                                    "example": 12000
                                },
                                "syuzenTsumitate": {
                                    "type": "integer",
                                    "description": "月額修繕積立金（円）",
                                    "example": 15000
                                },
                                "kanriKeitai": {
                                    "type": "string",
                                    "description": "管理形態（全部委託、日勤など）",
                                    "example": "全部委託"
                                }
                            }
                        }
                    ]
                },
                "KodatePropertyData": {
                    "allOf": [
                        {"$ref": REF_COMMON_PROPERTY_DATA},
                        {
                            "type": "object",
                            "required": ["tatemonoMenseki", "tochiMenseki"],
                            "properties": {
                                "tatemonoMenseki": {
                                    "type": "number",
                                    "description": "建物延床面積 (㎡)。※必須",
                                    "example": 95.0
                                },
                                "tochiMenseki": {
                                    "type": "number",
                                    "description": "土地有効面積 (㎡)。※必須",
                                    "example": 120.0
                                },
                                "floorPlan": {
                                    "type": "string",
                                    "description": "間取り（4LDK, 3LDKなど）",
                                    "example": "4LDK"
                                },
                                "maguchi": {
                                    "type": "number",
                                    "description": LABEL_SETUDO_MAGUCHI,
                                    "example": 7.2
                                },
                                "roadWidth": {
                                    "type": "number",
                                    "description": LABEL_ZENMEN_DOURO_FUKUIN,
                                    "example": 4.5
                                },
                                "roadDirection": {
                                    "type": "string",
                                    "description": "道路方角（南、北、東、西など）",
                                    "example": "南"
                                },
                                "roadType": {
                                    "type": "string",
                                    "description": "道路種別（公道、私道）",
                                    "example": "公道"
                                },
                                "roadStructure": {
                                    "type": "string",
                                    "description": "接道構造（角地、準角地、二方道路など）",
                                    "example": "角地"
                                },
                                "setsudou": {
                                    "type": "string",
                                    "description": "接道状況詳細テキスト (例: \"南側道路 幅員4.5m 公道\")",
                                    "example": "南側道路 幅員4.5m 公道"
                                },
                                "setback": {
                                    "type": "string",
                                    "description": "セットバック情報（例: \"要セットバック2.0㎡\"）",
                                    "example": "無"
                                }
                            }
                        }
                    ]
                },
                "ApartmentPropertyData": {
                    "allOf": [
                        {"$ref": REF_COMMON_PROPERTY_DATA},
                        {
                            "type": "object",
                            "required": ["tatemonoMenseki", "tochiMenseki", "grossYield", "annualRent"],
                            "properties": {
                                "tatemonoMenseki": {
                                    "type": "number",
                                    "description": "建物延床面積 (㎡)。※必須",
                                    "example": 220.0
                                },
                                "tochiMenseki": {
                                    "type": "number",
                                    "description": "土地面積 (㎡)。※必須",
                                    "example": 180.0
                                },
                                "grossYield": {
                                    "type": "number",
                                    "description": "表面利回り (%) ※収益価格特徴量。※必須",
                                    "example": 6.8
                                },
                                "annualRent": {
                                    "type": "integer",
                                    "description": "年間想定賃料（円） ※収益価格特徴量。※必須",
                                    "example": 8160000
                                },
                                "monthlyRent": {
                                    "type": "integer",
                                    "description": "月額想定賃料（円）",
                                    "example": 680000
                                },
                                "genkyo": {
                                    "type": "string",
                                    "description": "現況（満室賃貸中、一部空室など）",
                                    "example": "満室賃貸中"
                                },
                                "maguchi": {
                                    "type": "number",
                                    "description": LABEL_SETUDO_MAGUCHI,
                                    "example": 12.0
                                },
                                "roadWidth": {
                                    "type": "number",
                                    "description": LABEL_ZENMEN_DOURO_FUKUIN,
                                    "example": 5.0
                                },
                                "setsudou": {
                                    "type": "string",
                                    "description": "接道状況詳細テキスト",
                                    "example": "東側幅員5m公道"
                                }
                            }
                        }
                    ]
                },
                "TochiPropertyData": {
                    "allOf": [
                        {"$ref": REF_COMMON_PROPERTY_DATA},
                        {
                            "type": "object",
                            "required": ["tochiMenseki"],
                            "properties": {
                                "tochiMenseki": {
                                    "type": "number",
                                    "description": "土地面積 (㎡)。※必須",
                                    "example": 100.0
                                },
                                "maguchi": {
                                    "type": "number",
                                    "description": LABEL_SETUDO_MAGUCHI,
                                    "example": 6.5
                                },
                                "roadWidth": {
                                    "type": "number",
                                    "description": LABEL_ZENMEN_DOURO_FUKUIN,
                                    "example": 4.0
                                },
                                "roadDirection": {
                                    "type": "string",
                                    "description": "道路方角（南、北、東、西など）",
                                    "example": "北"
                                },
                                "roadType": {
                                    "type": "string",
                                    "description": "道路種別（公道、私道）",
                                    "example": "公道"
                                },
                                "roadStructure": {
                                    "type": "string",
                                    "description": "接道構造（角地、一方道路など）",
                                    "example": "一方"
                                },
                                "setsudou": {
                                    "type": "string",
                                    "description": "接道状況詳細テキスト",
                                    "example": "北側道路4m公道"
                                },
                                "setback": {
                                    "type": "string",
                                    "description": "セットバック情報（例: \"要セットバック2.0㎡\"）",
                                    "example": "無"
                                },
                                "is_furuya": {
                                    "type": "number",
                                    "description": "古家ありフラグ (1.0: あり, 0.0: なし)。未指定でも備考や現況から自動抽出",
                                    "example": 0.0
                                },
                                "has_demolition_condition": {
                                    "type": "number",
                                    "description": "更地渡し・解体条件フラグ (1.0: 売主解体更地渡し, 0.0: 買主負担解体)",
                                    "example": 0.0
                                },
                                "furuya_bldg_area": {
                                    "type": "number",
                                    "description": "古家建物延床面積 (㎡)",
                                    "example": 80.0
                                },
                                "kagechi_ratio": {
                                    "type": "number",
                                    "description": "かげ地割合 (0.0〜1.0)。旗竿地や不整形地ペナルティ計算用",
                                    "example": 0.0
                                }
                            }
                        }
                    ]
                }
            },
            "responses": {
                "SuccessResponse": {
                    "description": "推定成功",
                    "content": {
                        MIME_APPLICATION_JSON: {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "success": {
                                        "type": "boolean",
                                        "example": True
                                    },
                                    "property_type": {
                                        "type": "string",
                                        "example": "mansion"
                                    },
                                    "first_stage_predicted_price": {
                                        "type": "integer",
                                        "description": "一次推定理論価格（万円）",
                                        "example": 4420
                                    },
                                    "second_stage_predicted_price": {
                                        "type": "integer",
                                        "description": "二次推定精密理論価格（万円）",
                                        "example": 4580
                                    },
                                    "expected_gross_yield": {
                                        "type": "number",
                                        "description": "地域・物件状態から算定した期待表面利回り (%) ※AI不使用",
                                        "example": 5.45
                                    },
                                    "expected_net_yield": {
                                        "type": "number",
                                        "description": "地域・物件状態から算定した期待実質利回り / NCF Cap Rate (%) ※AI不使用",
                                        "example": 3.92
                                    },
                                    "estimated_annual_rent": {
                                        "type": "integer",
                                        "description": "周辺賃料相場＋物件スペック補正による推定適正年間賃料（円/年） ※AI不使用",
                                        "example": 2480000
                                    },
                                    "dcf_theoretical_price": {
                                        "type": "integer",
                                        "description": "10年保有DCF法により逆算したDCF理論価格（万円） ※AI不使用",
                                        "example": 4520
                                    },
                                    "dcf_breakdown": {
                                        "type": "object",
                                        "description": "10年保有DCF理論価格の完全計算内訳（10年純収益PV・10年後出口PV・10年後土地/建物売却根拠 land_basis/building_basis・解体費・年次CF推移）"
                                    },
                                    "message": {
                                        "type": "string",
                                        "example": "Estimation completed successfully"
                                    }
                                }
                            }
                        }
                    }
                },
                "ErrorResponse": {
                    "description": "エラー発生",
                    "content": {
                        MIME_APPLICATION_JSON: {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "success": {
                                        "type": "boolean",
                                        "example": False
                                    },
                                    "message": {
                                        "type": "string",
                                        "example": "Missing or invalid JSON request body"
                                    }
                                }
                            }
                        }
                    }
                }
            },
            "securitySchemes": {
                "ApiKeyAuth": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-API-KEY",
                    "description": "API Key authentication header"
                },
                "IapJwtAuth": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-Goog-IAP-JWT-Assertion",
                    "description": "Cloud Run Identity-Aware Proxy (IAP) signed JWT assertion verified against IAP_AUDIENCE"
                },
                "BearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT",
                    "description": "Firebase Authentication ID Token or Google OAuth2 / OIDC ID Token (Authorization: Bearer <token>)"
                },
                "ViewerUserId": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-Viewer-User-Id",
                    "description": "BFF-forwarded authenticated Firebase UID header (takes precedence over IAP/email headers)"
                },
                "ViewerUserEmail": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-Viewer-User-Email",
                    "description": "BFF-forwarded authenticated viewer email header (optional / legacy fallback)"
                }
            }
        }
    }

def generate_yaml(output_path=None, check_only=False):
    base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    target_path = output_path or os.path.join(base_dir, "docs", "api", "openapi.yaml")

    spec = get_openapi_spec_dict()
    yaml_content = yaml.dump(spec, allow_unicode=True, sort_keys=False, width=120)

    if check_only:
        if not os.path.exists(target_path):
            print(f"Error: {target_path} does not exist.")
            return False
        with open(target_path, encoding="utf-8") as f:
            existing_content = f.read()
        existing_data = yaml.safe_load(existing_content)
        new_data = yaml.safe_load(yaml_content)
        if existing_data != new_data:
            print(f"Error: {target_path} is out of date with generated specification.")
            return False
        print("Success: OpenAPI spec is up-to-date.")
        return True

    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    with open(target_path, "w", encoding="utf-8") as f:
        f.write(yaml_content)
    print(f"Successfully generated OpenAPI specification at {target_path}")
    return True

if __name__ == "__main__":
    check_mode = "--check" in sys.argv
    success = generate_yaml(check_only=check_mode)
    if not success:
        sys.exit(1)
    sys.exit(0)
