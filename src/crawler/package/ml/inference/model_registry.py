"""スレッドセーフな機械学習モデルおよびマスタ管理レジストリ (Issue #714, #1380)"""

import logging
import os
import threading
from typing import Any

import joblib

from package.ml.constants import ALGOS, DEFAULT_ENSEMBLE_WEIGHTS, PROPERTY_TYPES
from package.utils.storage import get_storage_manager

logger = logging.getLogger(__name__)


_SYNCED_MODEL_DIRS: set[str] = set()


def _needs_storage_sync(
    model_dir: str,
    existing_files: set[str],
    required_files: tuple[str, ...] | list[str] | None,
    force_sync: bool,
) -> bool:
    if force_sync:
        return True
    if not required_files:
        return not existing_files
    if all(name in existing_files for name in required_files):
        return False
    return model_dir not in _SYNCED_MODEL_DIRS


def _download_missing_joblibs(
    storage: Any,
    model_dir: str,
    existing_files: set[str],
    force_sync: bool,
) -> int:
    files = storage.list_files("ml_models/")
    downloaded = 0
    for key in files:
        if not key.endswith(".joblib"):
            continue
        fname = os.path.basename(key)
        if not force_sync and fname in existing_files:
            continue
        storage.download_file(key, os.path.join(model_dir, fname))
        existing_files.add(fname)
        downloaded += 1
    _SYNCED_MODEL_DIRS.add(model_dir)
    return downloaded


def ensure_models_available(
    model_dir: str | None = None,
    storage_manager_getter: Any = None,
    *,
    required_files: tuple[str, ...] | list[str] | None = None,
    force_sync: bool = False,
) -> None:
    """ローカルモデルディレクトリに不足 joblib がある場合、オブジェクトストレージから差分ダウンロード"""
    if model_dir is None:
        model_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")
    model_dir = os.path.abspath(model_dir)
    os.makedirs(model_dir, exist_ok=True)

    existing_files = {f for f in os.listdir(model_dir) if f.endswith(".joblib")}
    if not _needs_storage_sync(model_dir, existing_files, required_files, force_sync):
        return

    try:
        getter = storage_manager_getter or get_storage_manager
        storage = getter()
        downloaded = _download_missing_joblibs(storage, model_dir, existing_files, force_sync)
        if downloaded > 0:
            logger.info("ML: Successfully downloaded %d models from storage to %s", downloaded, model_dir)
        elif not existing_files:
            logger.warning("ML: No models found in storage prefix 'ml_models/'")
    except Exception as e:
        logger.warning("ML: Failed to download models from storage: %s", e)


_ORIG_ENSURE_MODELS_AVAILABLE = ensure_models_available


class ModelRegistry:
    """スレッド安全・遅延ロード対応の ML モデル & マスタ管理レジストリ"""

    def __init__(self, model_dir: str | None = None) -> None:
        if model_dir is None:
            model_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models")
        self.model_dir = os.path.abspath(model_dir)
        self._lock = threading.Lock()
        self._models: dict[tuple[str, str], dict[str, Any]] = {}
        self._p10_models: dict[tuple[str, str], Any] = {}
        self._market_master: dict[str, Any] | None = None
        self._smearing_factors: dict[str, Any] | None = None
        self._ensemble_weights: dict[str, Any] | None = None
        self._location_encoders: dict[str, Any] | None = None
        self._p10_conformal: dict[str, Any] | None = None
        self._residual_bias_corrections: dict[str, Any] | None = None
        self._teacher_price_bias_corrections: dict[str, Any] | None = None
        self._incompatible_model_paths: set[str] = set()

    def _normalize_stage(self, stage: str) -> str:
        s = stage.lower()
        if "first" in s:
            return "first_stage"
        if "second" in s:
            return "second_stage"
        return s

    def _configure_single_thread(self, model: Any) -> None:
        if hasattr(model, "set_params") and hasattr(model, "n_jobs"):
            try:
                model.set_params(n_jobs=1)
            except Exception:
                pass

    def _load_legacy_lgb_model(self, ptype: str, stage_key: str) -> Any:
        legacy_path = os.path.join(self.model_dir, f"{ptype}_{stage_key}_model.joblib")
        if not os.path.exists(legacy_path):
            return None
        try:
            model = joblib.load(legacy_path)
            logger.info("ML: Loaded %s %s legacy model as lgb.", ptype, stage_key)
            return model
        except Exception:
            return None

    def _load_single_model(self, ptype: str, stage_key: str, algo: str) -> Any:
        path = os.path.join(self.model_dir, f"{ptype}_{stage_key}_{algo}.joblib")
        if path in self._incompatible_model_paths:
            return None
        if os.path.exists(path):
            try:
                model = joblib.load(path)
                self._configure_single_thread(model)
                logger.info("ML: Loaded %s %s %s model.", ptype, stage_key, algo)
                return model
            except (TypeError, ValueError, AttributeError, ModuleNotFoundError) as exc:
                self._incompatible_model_paths.add(path)
                logger.warning(
                    "ML: Skipping incompatible %s %s %s model (%s: %s); awaiting next retrain.",
                    ptype,
                    stage_key,
                    algo,
                    type(exc).__name__,
                    exc,
                )
                return None
            except Exception:
                logger.exception("ML: Failed to load %s %s %s model", ptype, stage_key, algo)

        if algo == "lgb":
            return self._load_legacy_lgb_model(ptype, stage_key)
        return None

    def _ensure_files(self, *required_files: str) -> None:
        if ensure_models_available is _ORIG_ENSURE_MODELS_AVAILABLE:
            ensure_models_available(self.model_dir, required_files=required_files or None)
        else:
            ensure_models_available(self.model_dir)

    def models(self, ptype: str, stage: str) -> dict[str, Any]:
        """指定された種別とステージのモデル辞書を取得（初回時自動ロード）"""
        stage_key = self._normalize_stage(stage)
        cache_key = (ptype, stage_key)

        with self._lock:
            existing = self._models.get(cache_key)
            if existing:
                return existing

            self._ensure_files(f"{ptype}_{stage_key}_lgb.joblib")
            loaded_dict: dict[str, Any] = {}
            for algo in ALGOS:
                m = self._load_single_model(ptype, stage_key, algo)
                if m is not None:
                    loaded_dict[algo] = m

            self._models[cache_key] = loaded_dict
            return self._models[cache_key]

    def clear_models(self) -> None:
        """キャッシュ済みの学習済みモデル（一次・二次・P10）を解放して2GiB RAM制約下のピークメモリを抑える (Issue #1872)"""
        import gc

        from package.ml.inference.ensemble import clear_feature_names_cache

        with self._lock:
            self._models.clear()
            self._p10_models.clear()
            clear_feature_names_cache()
        gc.collect()

    def market_master(self) -> dict[str, Any]:
        """取引事例比準マスタを取得"""
        with self._lock:
            if self._market_master is not None:
                return self._market_master

            self._ensure_files("mkt_comparison_master.joblib")
            master_path = os.path.join(self.model_dir, "mkt_comparison_master.joblib")
            if os.path.exists(master_path):
                try:
                    self._market_master = joblib.load(master_path)
                    logger.info("ML: Loaded market comparison master.")
                except Exception:
                    logger.exception("ML: Failed to load market comparison master")
                    self._market_master = {}
            else:
                logger.warning("ML: Market comparison master not found. Run train.py first.")
                self._market_master = {}
            return self._market_master

    def smearing(self, ptype: str, stage: str) -> float:
        """スミアリング補正係数を取得 (既定 1.0)"""
        s_key = "first" if "first" in stage.lower() else "second"
        with self._lock:
            if self._smearing_factors is None:
                self._ensure_files("smearing_factors.joblib")
                path = os.path.join(self.model_dir, "smearing_factors.joblib")
                if os.path.exists(path):
                    try:
                        self._smearing_factors = joblib.load(path)
                        logger.info("ML: Loaded smearing factors.")
                    except Exception:
                        logger.exception("ML: Failed to load smearing factors")
                        self._smearing_factors = {}
                else:
                    self._smearing_factors = {}

            factors = self._smearing_factors.get(ptype, {})
            val = factors.get(s_key, 1.0)
            return float(val) if val and float(val) > 0 else 1.0

    def weights(self, ptype: str, stage: str) -> dict[str, float]:
        """アンサンブル重みを取得（未設定時は既定値）"""
        s_key = "first" if "first" in stage.lower() else "second"
        with self._lock:
            if self._ensemble_weights is None:
                self._ensure_files("ensemble_weights.joblib")
                path = os.path.join(self.model_dir, "ensemble_weights.joblib")
                if os.path.exists(path):
                    try:
                        self._ensemble_weights = joblib.load(path)
                        logger.info("ML: Loaded dynamic ensemble weights.")
                    except Exception:
                        logger.exception("ML: Failed to load ensemble weights")
                        self._ensemble_weights = {}
                else:
                    self._ensemble_weights = {}

            dynamic = self._ensemble_weights.get(ptype, {}).get(s_key)
            if dynamic:
                return dict(dynamic)
            return dict(DEFAULT_ENSEMBLE_WEIGHTS.get(ptype, DEFAULT_ENSEMBLE_WEIGHTS["tochi"]))

    def set_custom_models(self, ptype: str, stage: str, models: dict[str, Any]) -> None:
        """テスト等でインメモリのモックモデル辞書を明示的に注入"""
        stage_key = self._normalize_stage(stage)
        with self._lock:
            self._models[(ptype, stage_key)] = dict(models)

    def set_custom_weights(self, weights: dict[str, Any]) -> None:
        """テスト等で動的重み辞書を注入"""
        with self._lock:
            self._ensemble_weights = weights

    def set_custom_smearing_factors(self, factors: dict[str, Any]) -> None:
        """テスト等でスミアリング係数辞書を注入"""
        with self._lock:
            self._smearing_factors = factors

    def set_custom_market_master(self, master: dict[str, Any]) -> None:
        """テスト等で取引事例比準マスタを注入"""
        with self._lock:
            self._market_master = master

    def location_encoder(self, ptype: str, stage: str) -> Any:
        """階層ベイズ空間ターゲットエンコーダを取得（未保存時は None）"""
        s_key = "first" if "first" in stage.lower() else "second"
        with self._lock:
            if self._location_encoders is None:
                self._ensure_files("location_encoders.joblib")
                path = os.path.join(self.model_dir, "location_encoders.joblib")
                if os.path.exists(path):
                    try:
                        self._location_encoders = joblib.load(path)
                        logger.info("ML: Loaded hierarchical location encoders.")
                    except Exception:
                        logger.exception("ML: Failed to load location encoders")
                        self._location_encoders = {}
                else:
                    self._location_encoders = {}
            return self._location_encoders.get(ptype, {}).get(s_key)

    def set_custom_location_encoders(self, encoders: dict[str, Any]) -> None:
        """テスト等で空間ターゲットエンコーダ辞書を注入"""
        with self._lock:
            self._location_encoders = encoders

    def p10_model(self, ptype: str, stage: str) -> Any:
        """P10 分位点回帰モデルを取得（未保存時は None）"""
        stage_key = self._normalize_stage(stage)
        cache_key = (ptype, stage_key)
        with self._lock:
            if cache_key in self._p10_models:
                return self._p10_models[cache_key]
            self._ensure_files(f"{ptype}_{stage_key}_p10.joblib")
            m = self._load_single_model(ptype, stage_key, "p10")
            self._p10_models[cache_key] = m
            return m

    def p10_conformal_offset(self, ptype: str, stage: str) -> float:
        """Split Conformal 較正オフセット q90 を取得（既定 0.0）"""
        s_key = "first" if "first" in stage.lower() else "second"
        with self._lock:
            if self._p10_conformal is None:
                self._ensure_files("p10_conformal.joblib")
                path = os.path.join(self.model_dir, "p10_conformal.joblib")
                if os.path.exists(path):
                    try:
                        self._p10_conformal = joblib.load(path)
                        logger.info("ML: Loaded P10 conformal offsets.")
                    except Exception:
                        logger.exception("ML: Failed to load P10 conformal offsets")
                        self._p10_conformal = {}
                else:
                    self._p10_conformal = {}
            val = self._p10_conformal.get(ptype, {}).get(s_key, 0.0)
            return float(val) if val is not None else 0.0

    def residual_bias_factor(self, ptype: str, area_key: str = "") -> float:
        """前日推定結果から算出された種別・エリア別残差バイアス補正係数を取得（既定 1.0）"""
        from package.ml.training.daily_feedback import resolve_residual_bias_factor

        with self._lock:
            if self._residual_bias_corrections is None:
                self._ensure_files("residual_bias_corrections.joblib")
                path = os.path.join(self.model_dir, "residual_bias_corrections.joblib")
                if os.path.exists(path):
                    try:
                        loaded = joblib.load(path)
                        self._residual_bias_corrections = loaded if isinstance(loaded, dict) else {}
                        logger.info("ML: Loaded residual bias corrections.")
                    except Exception:
                        logger.exception("ML: Failed to load residual bias corrections")
                        self._residual_bias_corrections = {}
                else:
                    self._residual_bias_corrections = {}
            return resolve_residual_bias_factor(self._residual_bias_corrections, ptype, area_key=area_key)

    def teacher_bias_factor(self, ptype: str, area_key: str = "") -> float:
        """教師フィードバックから算出された種別・エリア別過大評価ダンピング係数を取得（既定 1.0）"""
        from package.ml.training.daily_feedback import resolve_residual_bias_factor

        with self._lock:
            if self._teacher_price_bias_corrections is None:
                self._ensure_files("teacher_price_bias_corrections.joblib")
                path = os.path.join(self.model_dir, "teacher_price_bias_corrections.joblib")
                if os.path.exists(path):
                    try:
                        loaded = joblib.load(path)
                        self._teacher_price_bias_corrections = loaded if isinstance(loaded, dict) else {}
                        logger.info("ML: Loaded teacher price bias corrections.")
                    except Exception:
                        logger.exception("ML: Failed to load teacher price bias corrections")
                        self._teacher_price_bias_corrections = {}
                else:
                    self._teacher_price_bias_corrections = {}
            return resolve_residual_bias_factor(
                self._teacher_price_bias_corrections, ptype, area_key=area_key
            )

    def preload(self) -> None:
        """全モデルおよびマスタを事前ウォームアップ"""
        self.market_master()
        for ptype in PROPERTY_TYPES:
            self.residual_bias_factor(ptype)
            self.teacher_bias_factor(ptype)
            self.location_encoder(ptype, "first_stage")
            self.location_encoder(ptype, "second_stage")
            self.p10_conformal_offset(ptype, "first_stage")
            self.p10_conformal_offset(ptype, "second_stage")
            self.weights(ptype, "first_stage")
            self.weights(ptype, "second_stage")
            self.smearing(ptype, "first_stage")
            self.smearing(ptype, "second_stage")
            self.models(ptype, "first_stage")
            self.models(ptype, "second_stage")
            self.p10_model(ptype, "first_stage")
            self.p10_model(ptype, "second_stage")

    def clear(self) -> None:
        """キャッシュクリア（テストまたはモデル再学習時）"""
        with self._lock:
            self._models.clear()
            self._p10_models.clear()
            self._market_master = None
            self._smearing_factors = None
            self._ensemble_weights = None
            self._location_encoders = None
            self._p10_conformal = None
            self._residual_bias_corrections = None
            self._teacher_price_bias_corrections = None


_DEFAULT_REGISTRY: ModelRegistry | None = None
_DEFAULT_LOCK = threading.Lock()


def get_default_registry() -> ModelRegistry:
    """シングルトン既定レジストリを取得"""
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        with _DEFAULT_LOCK:
            if _DEFAULT_REGISTRY is None:
                _DEFAULT_REGISTRY = ModelRegistry()
    return _DEFAULT_REGISTRY


def set_default_registry(registry: ModelRegistry | None) -> None:
    """テスト用に既定レジストリを差し替え"""
    global _DEFAULT_REGISTRY
    with _DEFAULT_LOCK:
        _DEFAULT_REGISTRY = registry
