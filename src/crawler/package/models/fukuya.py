"""Django models for Fukuya Real Estate (福屋不動産販売 / fukuya)."""
from package.models.base import (
    KodateBaseModel,
    MansionBaseModel,
    TochiBaseModel,
)


class FukuyaMansion(MansionBaseModel):
    class Meta:
        db_table = "crawled_fukuya_mansion"


class FukuyaKodate(KodateBaseModel):
    class Meta:
        db_table = "crawled_fukuya_kodate"


class FukuyaTochi(TochiBaseModel):
    class Meta:
        db_table = "crawled_fukuya_tochi"
