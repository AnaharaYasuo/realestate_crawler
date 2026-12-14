from unittest.mock import patch

from package.parser.tokyuParser import TokyuKodateParser
from scripts.ops import run_ml_pipeline


def test_tokyu_get_property_list_dest_url_excludes_external_domains():
    """東急リバブル一覧の外部デベロッパー特設サイトURLを除外し livable.co.jp のみ許可すること (Issue #2206)"""
    parser = TokyuKodateParser()

    assert parser.getPropertyListDestUrl("/kounyu/kodate/C12345678/") == "https://www.livable.co.jp/kounyu/kodate/C12345678/"
    assert parser.getPropertyListDestUrl("https://www.livable.co.jp/kounyu/bunjou/D1226Z001/") == "https://www.livable.co.jp/kounyu/bunjou/D1226Z001/"
    assert parser.getPropertyListDestUrl("https://geo.8984.jp/house/ichikawayawata5/") is None
    assert parser.getPropertyListDestUrl("https://list.co.jp/list-r/ahc-mark-hills-shinyokohama/") is None
    assert parser.getPropertyListDestUrl("https://evil-livable.co.jp/fake") is None


def test_run_ml_pipeline_skips_sync_auto_heal_when_gh_missing():
    """Cloud Run コンテナ等 gh CLI 不在環境では sync_auto_heal_issues.py を呼ばずエラー抑止すること (Issue #2206)"""
    called_descs: list[str] = []

    def fake_run_command(cmd, desc, **kwargs):
        called_descs.append(desc)
        if "Step 1/5" in desc:
            raise RuntimeError("validation failed")

    with patch.object(run_ml_pipeline, "run_command", side_effect=fake_run_command), \
         patch.object(run_ml_pipeline.shutil, "which", return_value=None):
        try:
            run_ml_pipeline._run_self_healing_recrawl_and_validation(
                maintenance_dir="dummy",
                debug_tools_dir="dummy",
                skip_recrawl=True,
                skip_url_check=True,
            )
        except RuntimeError:
            pass

    assert not any("Early Sync Auto-Heal Issues" in d for d in called_descs)
