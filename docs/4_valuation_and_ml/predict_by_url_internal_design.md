# 物件詳細URL価格推定API 内部設計書

## 1. モジュール構成と責務

| モジュール / ファイル | 責務 |
|---|---|
| `package.models.candidate.CandidatePropertyUrl` | 未対応物件URLのクローリング候補を永続化するDjangoモデル |
| `package.utils.url_router.UrlRouter` | URL正規表現から `(site, property_type, parser_cls)` を解決 |
| `package.utils.property_type_detector.PropertyTypeDetector` | URL・タイトル・HTML構造・スペック辞書から物件種別を総合判定する再利用可能モジュール |
| `package.utils.url_security.UrlSecurityValidator` | SSRF防御（IP解決・プライベートIP除外）、HTTP疎通確認、不動産キーワード判定 |
| `package.utils.singleflight.SingleflightGroup` | 同一キー（URL）に対する多重非同期リクエストの合流・待機制御 |
| `package.utils.rate_limiter.SlidingWindowRateLimiter` | インメモリ・スライディングウィンドウ型レートリミッター |
| `routes.evaluation_routes.predict_by_url` | APIエンドポイントハンドラー（認証、制限、検証、推論オーケストレーション） |

---

## 2. データベースモデル設計 (`CandidatePropertyUrl`)

```python
from django.db import models

class CandidatePropertyUrl(models.Model):
    """未対応サイトの物件クローリング候補URLモデル"""
    url = models.CharField(max_length=500, unique=True, db_index=True, verbose_name="物件URL")
    domain = models.CharField(max_length=100, db_index=True, verbose_name="ドメイン")
    title = models.CharField(max_length=300, blank=True, default="", verbose_name="ページタイトル")
    matched_keywords = models.JSONField(default=list, verbose_name="検知された不動産キーワード")
    request_count = models.IntegerField(default=1, verbose_name="リクエスト要求回数")
    status = models.CharField(
        max_length=20,
        default="pending",
        choices=[
            ("pending", "未着手"),
            ("developing", "開発中"),
            ("rejected", "対象外"),
            ("implemented", "実装完了")
        ],
        verbose_name="開発ステータス"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="初回要求日時")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="最終更新日時")

    class Meta:
        db_table = "candidate_property_url"
        verbose_name = "クローリング候補URL"
        verbose_name_plural = "クローリング候補URL一覧"
```

---

## 3. URLルーター設計 (`UrlRouter`)

URL文字列の正規表現パターンマッチングにより、対応サイト・物件種別・パーサークラスを特定する。

```python
URL_ROUTES = [
    # 三井のリハウス (Mitsui)
    (r"rehouse\.co\.jp/buy/mansion/bkdetail/", "mitsui", "mansion", "MitsuiMansionParser"),
    (r"rehouse\.co\.jp/buy/kodate/bkdetail/", "mitsui", "kodate", "MitsuiKodateParser"),
    (r"rehouse\.co\.jp/buy/tochi/bkdetail/", "mitsui", "tochi", "MitsuiTochiParser"),
    (r"rehouse\.co\.jp/buy/tohshi/.*bkdetail/", "mitsui", "apartment", "MitsuiInvestApartmentParser"),
    
    # 東急リバブル (Tokyu)
    (r"livable\.co\.jp/kounyu/chuko-mansion/.*\/C[A-Z0-9]+", "tokyu", "mansion", "TokyuMansionParser"),
    (r"livable\.co\.jp/kounyu/kodate/.*\/C[A-Z0-9]+", "tokyu", "kodate", "TokyuKodateParser"),
    (r"livable\.co\.jp/kounyu/tochi/.*\/C[A-Z0-9]+", "tokyu", "tochi", "TokyuTochiParser"),
    (r"livable\.co\.jp/toushi/.*\/C[A-Z0-9]+", "tokyu", "apartment", "TokyuInvestApartmentParser"),

    # 住友不動産ステップ (Sumifu)
    (r"stepon\.co\.jp/mansion/detail[_/]", "sumifu", "mansion", "SumifuMansionParser"),
    (r"stepon\.co\.jp/kodate/detail[_/]", "sumifu", "kodate", "SumifuKodateParser"),
    (r"stepon\.co\.jp/tochi/detail[_/]", "sumifu", "tochi", "SumifuTochiParser"),
    (r"stepon\.co\.jp/pro/detail_", "sumifu", "apartment", "SumifuInvestmentApartmentParser"),

    # アットホーム (Athome)
    (r"athome\.co\.jp/mansion/chuko/\d+/", "athome", "mansion", "AthomeMansionParser"),
    (r"athome\.co\.jp/kodate/chuko/\d+/", "athome", "kodate", "AthomeKodateParser"),
    (r"athome\.co\.jp/tochi/\d+/", "athome", "tochi", "AthomeTochiParser"),

    # LIFULL HOME'S (Homes)
    (r"homes\.co\.jp/mansion/b-\d+/", "homes", "mansion", "HomesMansionParser"),
    (r"homes\.co\.jp/kodate/b-\d+/", "homes", "kodate", "HomesKodateParser"),
    (r"homes\.co\.jp/tochi/b-\d+/", "homes", "tochi", "HomesTochiParser"),

    # ミサワホーム (Misawa)
    (r"realestate\.misawa\.co\.jp/search/sale/detail/.*bukken_type=9", "misawa", "mansion", "MisawaMansionParser"),
    (r"realestate\.misawa\.co\.jp/search/sale/detail/.*bukken_type=10", "misawa", "kodate", "MisawaKodateParser"),

    # 三井住友トラスト (Smtrc)
    (r"smtrc\.jp/buy/detail/", "smtrc", "mansion", "SmtrcMansionParser"),

    # 野村不動産ノムコム (Nomura)
    (r"nomu\.com/mansion/id/[A-Z0-9]+/", "nomura", "mansion", "NomuraMansionParser"),
    (r"nomu\.com/house/id/[A-Z0-9]+/", "nomura", "kodate", "NomuraKodateParser"),
    (r"nomu\.com/land/id/[A-Z0-9]+/", "nomura", "tochi", "NomuraTochiParser"),

    # 住まい1 (Sumai1)
    (r"sumai1\.com/buyers/mansion/bukken/buk_", "sumai1", "mansion", "Sumai1MansionParser"),
    (r"sumai1\.com/buyers/kodate/bukken/buk_", "sumai1", "kodate", "Sumai1KodateParser"),
    (r"sumai1\.com/buyers/tochi/bukken/buk_", "sumai1", "tochi", "Sumai1TochiParser"),
    (r"sumai1\.com/buyers/investor/bukken/buk_", "sumai1", "apartment", "Sumai1InvestmentParser"),

    # セキスイハイム (Heim)
    (r"tokyo816\.jp/(?:plan_detail|bunjou/property)/|tokyo816\.jp/.*detail\.php|sumu-heim\.jp", "heim", "kodate", "HeimKodateParser"),
    (r"tokyo816\.jp/(?:plan_detail|bunjou/property)/|tokyo816\.jp/.*detail\.php|sumu-heim\.jp", "heim", "mansion", "HeimMansionParser"),
    (r"tokyo816\.jp/(?:plan_detail|bunjou/property)/|tokyo816\.jp/.*detail\.php|sumu-heim\.jp", "heim", "tochi", "HeimTochiParser"),
]
```

### 3.1 動的パーサー生成 (`UrlRouter.create_parser`)
詳細ページ到着時のHTML解析（`PropertyTypeDetector.detect`）によって判明した物件種別に基づき、対応するパーサーインスタンスを安全に生成して切り替える。

- ルート定義の `parser_cls` / `model_cls` は実在するクラス名でなければならず、全ルートの実在性を単体テスト（`test_parser_validation_failures_534.py`）で検証する（Issue #539: 三井投資ルートは `MitsuiInvestmentApartmentParser`）。

```python
@classmethod
def create_parser(
    cls,
    url: str,
    title: Optional[str] = None,
    html_text: Optional[str] = None,
    specs: Optional[Dict[str, Any]] = None,
    property_type: Optional[str] = None
) -> Optional[Any]:
    route = cls.resolve(url=url, title=title, html_text=html_text, specs=specs, property_type=property_type)
    if not route:
        return None
    import importlib
    parser_mod = importlib.import_module(route["parser_module"])
    parser_cls = getattr(parser_mod, route["parser_cls"])
    return parser_cls()
```

---


## 4. Singleflight（リクエスト合流制御）設計

同一キー（URL）に対する多重リクエストを合流させ、先行処理の完了を後続処理が待機する非同期制御。

```python
class SingleflightGroup:
    def __init__(self):
        self._calls = {}
        self._lock = asyncio.Lock()

    async def do(self, key: str, fn, *args, **kwargs):
        async with self._lock:
            if key in self._calls:
                call = self._calls[key]
                # 先行処理実行中のため待機
                return await call.wait()
            call = _Call()
            self._calls[key] = call

        try:
            result = await fn(*args, **kwargs)
            call.set_result(result)
            return result
        except Exception as e:
            call.set_error(e)
            raise e
        finally:
            async with self._lock:
                self._calls.pop(key, None)
```

---

## 5. SSRF防御 ＆ 到達性・物件判定設計 (`UrlSecurityValidator`)

### 5.1 SSRF防御
1. スキーム検証: `parsed.scheme in ('http', 'https')`
2. ポート検証: `parsed.port in (None, 80, 443)`
3. DNS名前解決: `socket.getaddrinfo(hostname, None)`
4. IPアドレス検証 (`ipaddress.ip_address(ip)`):
   - `ip.is_private`: `True` ➔ 拒否
   - `ip.is_loopback`: `True` ➔ 拒否
   - `ip.is_link_local`: `True` ➔ 拒否 (`169.254.169.254` メタデータ遮断)
   - `ip.is_reserved` / `ip.is_multicast`: `True` ➔ 拒否

### 5.2 到達性・物件コンテンツ判定
1. aiohttp HEAD / GET (Timeout: 3秒, Max Redirects: 3)
2. Content-Length ヘッダ検証 (上限 2MB)
3. HTML先頭100KBを取得しテキスト抽出
4. 不動産キーワード照合:
   ```python
   PROPERTY_KEYWORDS = [
       "価格", "販売価格", "専有面積", "建物面積", "土地面積",
       "間取り", "所在地", "築年月", "徒歩", "駅", "構造"
   ]
   ```
   - 3つ以上一致した場合に「物件ページ」と認定。

---

## 6. レートリミッター設計 (`SlidingWindowRateLimiter`)

スライディングウィンドウ方式でIPアドレスおよびAPIキーごとのリクエスト数をメモリ内で追跡。

```python
class SlidingWindowRateLimiter:
    def __init__(self, limit_per_minute: int = 60, burst_per_second: int = 5):
        self.limit_per_minute = limit_per_minute
        self.burst_per_second = burst_per_second
        self.requests = collections.defaultdict(list)
        self.lock = threading.Lock()

    def is_allowed(self, identifier: str) -> tuple[bool, int]:
        now = time.time()
        with self.lock:
            timestamps = self.requests[identifier]
            # 1分以前の古いログをパージ
            timestamps = [t for t in timestamps if now - t < 60]
            self.requests[identifier] = timestamps

            # 1秒あたりのバーストチェック
            recent_1s = sum(1 for t in timestamps if now - t < 1)
            if recent_1s >= self.burst_per_second:
                return False, 1

            # 1分あたりの上限チェック
            if len(timestamps) >= self.limit_per_minute:
                retry_after = int(60 - (now - timestamps[0])) + 1
                return False, max(retry_after, 1)

            timestamps.append(now)
            return True, 0
```

---

## 7. ロックアウトマネージャー設計 (`LockoutManager`)

悪質な接続元（SSRF試行、429違反継続、認証エラー連続など）を一定時間（デフォルト900秒）自動的にブロックする。

```python
class LockoutManager:
    def __init__(self, lockout_seconds: int = 900, strike_threshold: int = 3):
        self.lockout_seconds = lockout_seconds
        self.strike_threshold = strike_threshold
        self._strikes = collections.defaultdict(list)  # { ip: [timestamp, ...] }
        self._banned = {}  # { ip: unban_timestamp }
        self._lock = threading.Lock()

    def is_locked_out(self, ip: str) -> tuple[bool, int]:
        """ロックアウト中か判定。Trueの場合、残り秒数を返却"""
        now = time.time()
        with self._lock:
            if ip in self._banned:
                unban_time = self._banned[ip]
                if now < unban_time:
                    return True, int(unban_time - now) + 1
                else:
                    del self._banned[ip]
                    self._strikes.pop(ip, None)
            return False, 0

    def record_strike(self, ip: str, instant_ban: bool = False) -> tuple[bool, int]:
        """違反を記録し、閾値超過または重大違反時にロックアウト"""
        now = time.time()
        with self._lock:
            if instant_ban:
                self._banned[ip] = now + self.lockout_seconds
                return True, self.lockout_seconds

            strikes = [t for t in self._strikes[ip] if now - t < 300]  # 5分以内のストライク
            strikes.append(now)
            self._strikes[ip] = strikes

            if len(strikes) >= self.strike_threshold:
                self._banned[ip] = now + self.lockout_seconds
                return True, self.lockout_seconds
            return False, 0
```

---

## 8. URL正規化・クエリパラメータ突合モジュール設計 (`UrlMatcher`)

`yarl` ライブラリを採用し、URL正規化、同一性判定、Django ORM検索クエリ生成を一元化。
追跡・表示制御パラメータのみを除去し、物件識別子クエリ（`id` 等）は保持する（Issue #317 / Rearie 衝突防止）。

```python
from yarl import URL
from django.db.models import Q

TRACKING_QUERY_KEYS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "gclid", "fbclid", "yclid", "_ga", "ref", "from", "sort", "DOWN",
}

class UrlMatcher:
    @staticmethod
    def normalize(url: str) -> str:
        """追跡クエリ・フラグメントを除去し、識別子クエリは保持した正規化URLを生成"""
        if not url:
            return ""
        try:
            u = URL(url).with_fragment(None)
            kept = [(k, v) for k, v in u.query.items() if k.lower() not in {x.lower() for x in TRACKING_QUERY_KEYS}]
            return str(u.with_query(kept))
        except Exception:
            return url.split("#")[0]

    @staticmethod
    def is_same_url(url1: str, url2: str) -> bool:
        """追跡クエリ・末尾スラッシュの有無を無視して同一物件URLかを判定（識別子クエリは区別）"""
        if not url1 or not url2:
            return False
        n1 = UrlMatcher.normalize(url1).rstrip("/")
        n2 = UrlMatcher.normalize(url2).rstrip("/")
        return n1 == n2

    @staticmethod
    def build_db_filter(field_name: str, url: str) -> Q:
        """
        正規化後URL（識別子クエリ保持）でDB突合するQオブジェクトを生成。
        パス末尾スラッシュ差異にも双方向適合する。
        """
        norm = UrlMatcher.normalize(url)
        # path-only base + exact normalized forms
        ...
```

---

## 9. パーサー未対応エラーログ設計

パーサー未対応物件のログフォーマット:
```python
logging.error(
    f"[PARSER_UNAVAILABLE] No parser implemented for site domain '{parsed_domain}' "
    f"(URL: {clean_url}, Title: '{page_title}', Keywords: {matched_kws}). "
    f"Target registered to CandidatePropertyUrl backlog (count={req_count})."
)
```

パーサークラス読込失敗時のログフォーマット:
```python
logging.error(
    f"[PARSER_NOT_FOUND] Parser class '{parser_cls_name}' could not be loaded for URL: {url}: {e}",
    exc_info=True
)
```

---

## 10. 動的物件種別判別設計 (`PropertyTypeDetector`)

多様な入力シグナル（スペック辞書、タイトル、HTMLテキスト、URL）から物件種別を安全・確実に判定する。各所から単体・組合せで呼び出し可能。

```python
class PropertyTypeDetector:
    # 投資用絶対判定キーワード（最優先ガードレール）
    INVESTMENT_STRONG_SIGNALS = [
        "表面利回り", "実質利回り", "想定利回り", "現況利回り", "満室利回り", "満室時利回り",
        "利回り", "オーナーチェンジ", "サブリース", "想定年収", "満室想定", "年間予定賃料", "賃貸中"
    ]

    # 判定優先度付きキーワードマップ
    # ※「一棟マンション」等の複合語を「マンション」より先に判定するため順序を厳格化
    APARTMENT_KEYWORDS = [
        "一棟アパート", "一棟売りアパート", "一棟マンション", "一棟売りマンション",
        "一棟ビル", "一棟売りビル", "収益物件", "アパート", "収益アパート", "投資用アパート", "一棟売り", "一棟"
    ]
    MANSION_KEYWORDS = [
        "区分マンション", "中古マンション", "新築マンション", "マンション", "区分所有", "ライオンズマンション", "パークホームズ"
    ]
    KODATE_KEYWORDS = [
        "一戸建て", "一戸建", "新築戸建", "中古戸建", "戸建", "テラスハウス"
    ]
    TOCHI_KEYWORDS = [
        "売り土地", "売土地", "売地", "土地", "建築条件付土地"
    ]

    @classmethod
    def detect(
        cls,
        url: Optional[str] = None,
        title: Optional[str] = None,
        html_text: Optional[str] = None,
        specs: Optional[Dict[str, Any]] = None,
        default: Optional[str] = None,
        use_ai: bool = False
    ) -> Optional[str]:
        """
        1. 決定論的利回りガード (Yield Guard)
        2. スペック表 -> タイトル -> HTMLテキスト -> URL の優先順位でルール判定
        3. ルール判定不能時かつ use_ai=True の場合、Gemini Flash による AI フォールバック実行
        戻り値: 'apartment' | 'mansion' | 'kodate' | 'tochi' | default
        """
        ...

    @classmethod
    def detect_with_ai(
        cls,
        url: Optional[str] = None,
        title: Optional[str] = None,
        html_text: Optional[str] = None,
        specs: Optional[Dict[str, Any]] = None,
        default: str = "mansion"
    ) -> str:
        """
        Gemini 1.5 Flash を用いた高精度分類フォールバック。
        1物件につきAI呼び出しは最大1回（インメモリキャッシュで同一物件への重複実行を完全防止）。
        AI出力は事後サニタイザー (_sanitize_output) により利回り・物理制約を再検証。
        """
        ...

    @classmethod
    def detect_from_object(cls, property_obj: Any) -> str:
        """
        dict または Django Model インスタンスから物件種別を判定。
        （利回り、土地面積0のRC造是正ロジックを統合したSSOTメソッド）
        """
        ...

    @classmethod
    def detect_investment_type(cls, text: str, default: str = "Apartment") -> str:
        """
        投資物件の表題・テキスト等から Apartment / Mansion / Building を判定。
        各社投資パーサーの共通メソッド。
        """
        ...
```

### 連携ポイント
1. **`UrlRouter.ROUTES`**:
   - `toushi.homes.co.jp` を追加（デフォルト: `apartment` ➔ `HomesInvestmentApartmentParser` / `HomesInvestmentApartment`）。
2. **`UrlRouter.resolve(url, title=None, html_text=None, specs=None)`**:
   - URLによる解決に加え、タイトルやスペック表が渡された場合に動的に種別特定・検証を実行可能。
3. **`evaluation_routes.py`**:
   - URLセキュリティ判定で取得したタイトル・コンテンツ情報から `PropertyTypeDetector.detect` を呼び出し、種別を確定。
4. **`predict.py` (ML推論パイプライン)**:
   - `_detect_property_type` を `PropertyTypeDetector.detect_from_object` に一本化。
5. **各社投資パーサー**:
   - `PropertyTypeDetector.detect_investment_type` でサブ種別判定を一元化。

---

## 12. 健美家 (Kenbiya) 各種物件モデル＆パーサー内部設計

### 12.1 モデル設計 (`package.models.kenbiya`)
- **基底クラス**: `KenbiyaModel(PropertyBaseModel, TransportationMixin)`
- **各物件種別モデル**:
  1. `KenbiyaMansion`:
     - **テーブル名**: `kenbiya_mansion`
     - **主要フィールド**: `madori`, `senyuMenseki`, `balconyMenseki`, `chikunengetsu`, `chikunengetsuStr`, `kouzou`, `floor`, `floorStr`, `totalFloor`, `totalFloorStr`, `soukosu`, `direction`, `kanrihi`, `shuzenTsumitate`, `grossYield`, `annualRent`, `monthlyRent`, `currentStatus`, `propertyType = 'Mansion'`
  2. `KenbiyaInvestmentApartment`:
     - **テーブル名**: `kenbiya_investment_apartment`
     - **主要フィールド**: `grossYield`, `annualRent`, `monthlyRent`, `currentStatus`, `kouzou`, `soukosu`, `tochiMenseki`, `tatemonoMenseki`, `kenpei`, `youseki`, `setsudou`, `youtoChiiki`, `tochikenri`, `propertyType = 'Apartment'`
  3. `KenbiyaInvestmentBuilding`:
     - **テーブル名**: `kenbiya_investment_building`
     - **主要フィールド**: `grossYield`, `annualRent`, `monthlyRent`, `currentStatus`, `kouzou`, `soukosu`, `tochiMenseki`, `tatemonoMenseki`, `kenpei`, `youseki`, `setsudou`, `youtoChiiki`, `tochikenri`, `propertyType = 'Building'`
  4. `KenbiyaKodate`:
     - **テーブル名**: `kenbiya_kodate`
     - **主要フィールド**: `madori`, `tochiMenseki`, `tatemonoMenseki`, `chikunengetsu`, `kouzou`, `kenpei`, `youseki`, `setsudou`, `youtoChiiki`, `chimoku`, `grossYield`, `annualRent`, `propertyType = 'Kodate'`
  5. `KenbiyaTochi`:
     - **テーブル名**: `kenbiya_tochi`
     - **主要フィールド**: `tochiMenseki`, `kenpei`, `youseki`, `setsudou`, `youtoChiiki`, `chimoku`, `tochikenri`, `grossYield`, `propertyType = 'Tochi'`

### 12.2 パーサー階層設計 (`package.parser.kenbiyaParser`)
- **共通基底**: `KenbiyaParserBase(ParserBase)`
  - `_getContent`: ブラウザヘッダ（`Accept-Language`等）および429指数バックオフ処理
  - `_get_specs`: `<dl><dt>...<dd>` からスペック辞書をパース
  - 共通項目抽出: `_parsePropertyName`, `_parsePrice`, `_parsePriceStr`, `_parseAddress`, `_parseTransport1`, `_parseRights`, `_parseYoutoChiiki`, `_parseSetsudou`, `_parseHikiwatashi`, `_parseGenkyo`
- **物件種別パーサー**:
  1. `KenbiyaMansionParser(KenbiyaParserBase, MansionParserBase)`
  2. `KenbiyaInvestmentApartmentParser(KenbiyaParserBase, InvestmentParserBase)`
  3. `KenbiyaInvestmentBuildingParser(KenbiyaParserBase, InvestmentParserBase)`
  4. `KenbiyaKodateParser(KenbiyaParserBase, KodateParserBase)`
  5. `KenbiyaTochiParser(KenbiyaParserBase, TochiParserBase)`

- **DOM解析ロジック**:
  - 定義リスト（`dl > dt` と `dd`）からスペック辞書を生成
  - 価格: `価格` ➔ `5,980万円` ➔ `59800000`
  - 利回り: `満室時利回り` ➔ `5.67％...` ➔ `5.67`
  - 賃料: `満室時年収/月収` ➔ `339.6万円 / 28.3万円` ➔ annual: `3396000`, monthly: `283000`
  - 住所: `住所` ➔ 末尾の「地図」等のリンクテキストを除去
  - 築年月: `築年月` ➔ `1990年6月（築36年）` ➔ `1990-06-01`
  - 構造・戸数: `建物構造` ➔ `木造2階建 総戸数4戸` ➔ 構造: `木造2階建`, 総戸数: `4`
  - 交通: `交通` ➔ 各沿線・駅・徒歩分数を抽出して `station1`, `railway1`, `walkMinutes1` 等に設定

---

## 13. MySQL クエリ最適化設計 (Issue #2200)

本番 `mysql-slow.log` の実測分析に基づき、インデックス追加以前に以下のクエリ自体のボトルネックを解消する。

1. **`UrlMatcher` の 2 段階検索と `LIKE BINARY` 根絶 (`package/utils/url_matcher.py`)**:
   - **完全一致ファストパス (`build_exact_candidates`)**: `find_match_in_queryset` は最初に `field_name__in=[...]`（正規化 URL・末尾スラッシュ有無・元 URL の重複排除リスト）で完全一致検索を実行し、`UNIQUE KEY (property_url)` 等の B-Tree インデックスで 1 行引きする。
   - **フォールバック検索の `LIKE BINARY` 廃止**: 完全一致で未ヒットの場合のみ `build_db_filter` を使用する。Django の `__startswith` は MySQL で `LIKE BINARY` を生成し `utf8mb4_unicode_ci` インデックスを無効化するため、`__istartswith`（`LIKE`）へ置換し、`[:50]` の上限を付与する。
   - **0 件ヒット時の二重クエリ防止**: `_match_in_candidates` で Django `QuerySet` の反復が 0 件だった場合、`.first()` による 2 回目の同一クエリ発行を抑止する。
2. **Viewer API クエリ最適化 (`routes/viewer_api_routes.py`)**:
   - `company__iexact` / `property_type__iexact` は DB が既に `utf8mb4_unicode_ci` であるため `=` 比較へ変更。
   - `_serialize_evaluation` が参照しない長文 `TextField` 10 カラム（`ai_evaluation_summary`〜`ai_negative_points`）を `.defer()` で除外。
   - 2 段階 ID 取得（Deferred Join）: `values_list("id", flat=True)[:scan_limit]` で ID のみをソート取得した後に `filter(id__in=id_list).defer(...)` で本体を一括取得し、ソートバッファ消費を抑える。
3. **`PropertyEvaluation.save()` の部分更新化 (`api.py`, `data_validator.py`, `report_generator.py`)**:
   - 変更したフィールドのみを `update_fields=[...]` として明示し、全 89 カラム（長文 `TEXT` 含む）の不要な書き戻しと行ロック保持時間を削減する。
4. **地価検索の `LIKE BINARY` 排除 (`package/ml/investment_evaluator.py`)**:
   - `LandPricePotential.objects.filter` の `__contains` を `__icontains` へ変更する。


