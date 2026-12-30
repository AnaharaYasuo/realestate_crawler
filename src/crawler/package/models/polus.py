"""Django models for Polus (ポラス・ポラスネット中古 / polus)."""
from package.models.base import (
    KodateBaseModel,
    MansionBaseModel,
    TochiBaseModel,
)


class PolusMansion(MansionBaseModel):
    class Meta:
        db_table = "crawled_polus_mansion"


class PolusKodate(KodateBaseModel):
    class Meta:
        db_table = "crawled_polus_kodate"


class PolusTochi(TochiBaseModel):
    class Meta:
        db_table = "crawled_polus_tochi"
