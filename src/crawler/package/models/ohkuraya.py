"""Django models for Okuraya Jutaku (オークラヤ住宅 / ohkuraya)."""
from package.models.base import MansionBaseModel


class OhkurayaMansion(MansionBaseModel):
    class Meta:
        db_table = "crawled_ohkuraya_mansion"
