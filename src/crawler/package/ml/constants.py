"""ML パイプライン共通定数定義 (Issue #710, #714)"""

PROPERTY_TYPES: tuple[str, ...] = ("mansion", "kodate", "apartment", "tochi")
STAGES: tuple[str, ...] = ("first", "second")
ALGOS: tuple[str, ...] = ("lgb", "xgb", "cat", "rf")

COMPANIES = [
    "mitsui", "sumifu", "tokyu", "nomura", "misawa", "smtrc", "sumai1",
    "mizuho", "odakyu", "afr", "sekisui", "daiwa", "totate", "athome",
    "homes", "seibu", "keikyu", "sotetsu", "keisei", "daikyo", "rearie",
    "heim", "sumirin", "keio", "kenbiya", "ietan", "haseko", "adcast", "toho",
    "reguide", "ohkuraya", "mec", "polus", "century21", "fukuya",
]

DEFAULT_ENSEMBLE_WEIGHTS: dict[str, dict[str, float]] = {
    "mansion": {"lgb": 0.35, "xgb": 0.35, "cat": 0.15, "rf": 0.15},
    "kodate": {"lgb": 0.35, "xgb": 0.45, "cat": 0.1, "rf": 0.1},
    "apartment": {"lgb": 0.35, "xgb": 0.45, "cat": 0.1, "rf": 0.1},
    "tochi": {"lgb": 0.3, "xgb": 0.25, "cat": 0.25, "rf": 0.2},
}

# PropertyEvaluation 等の DB 一括書き込み (bulk_create / bulk_update) の batch_size (原則 100)。
# ProxySQL 経由の接続断 (2013) / 接続タイムアウト (9001) を避けるため、書き込み系はこの定数を参照すること。
EVAL_DB_WRITE_BATCH_SIZE: int = 100

# 評価対象物件を DB から走査・取得し、ML 推論に渡す 1 チャンクの件数 (読み込み側)。
# 書き込み側 (EVAL_DB_WRITE_BATCH_SIZE) とは独立に調整する。
EVAL_DB_READ_CHUNK_SIZE: int = 1000

# 10年保有 DCF 理論価格モデル前提定数 (SSOT: dcf_valuation.py / viewer_api_routes.py 共有)
DCF_HOLDING_YEARS: int = 10
DCF_DISCOUNT_ILLIQUIDITY_SPREAD_PCT: float = 0.40
DCF_SELLING_COST_RATIO: float = 0.035
DCF_RENTABLE_RATIO_DEV: float = 0.82

DCF_STRUCT_RENT_FACTOR: dict[str, float] = {
    "SRC": 1.07,
    "RC": 1.05,
    "S": 1.01,
    "LS": 0.99,
    "W": 0.95,
    "default": 0.98,
}

DCF_STRUCT_AGE_DECAY: dict[str, tuple[float, float]] = {
    "SRC": (0.0070, 0.66),
    "RC": (0.0075, 0.65),
    "S": (0.0090, 0.60),
    "LS": (0.0095, 0.58),
    "W": (0.0110, 0.54),
    "default": (0.0095, 0.58),
}

DCF_STRUCT_CAP_SPREAD: dict[str, float] = {
    "SRC": -0.10,
    "RC": 0.00,
    "S": 0.30,
    "LS": 0.45,
    "W": 0.70,
    "default": 0.35,
}

# 耐用年数超過時の構造別標準解体単価（万円/㎡, Issue #2599）
DCF_DEMOLITION_UNIT_COST_MAN: dict[str, float] = {
    "SRC": 3.5,
    "RC": 3.0,
    "S": 2.2,
    "LS": 1.8,
    "W": 1.5,
    "default": 2.0,
}
DCF_MIN_DEMOLITION_COST_MAN: float = 80.0
DCF_PHYSICAL_FLOOR_HAIRCUT: float = 0.85


