"""Django models for Century 21 (センチュリー21 / century21)."""
from package.models.base import (
    KodateBaseModel,
    MansionBaseModel,
    TochiBaseModel,
)


class Century21Mansion(MansionBaseModel):
    class Meta:
        db_table = "crawled_century21_mansion"


class Century21Kodate(KodateBaseModel):
    class Meta:
        db_table = "crawled_century21_kodate"


class Century21Tochi(TochiBaseModel):
    class Meta:
        db_table = "crawled_century21_tochi"
