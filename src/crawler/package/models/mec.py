"""Django models for Mitsubishi Estate House Net (三菱地所ハウスネット / mec)."""
from package.models.base import (
    InvestmentBaseModel,
    KodateBaseModel,
    MansionBaseModel,
    TochiBaseModel,
)


class MecMansion(MansionBaseModel):
    class Meta:
        db_table = "crawled_mec_mansion"


class MecKodate(KodateBaseModel):
    class Meta:
        db_table = "crawled_mec_kodate"


class MecTochi(TochiBaseModel):
    class Meta:
        db_table = "crawled_mec_tochi"


class MecInvestment(InvestmentBaseModel):
    class Meta:
        db_table = "crawled_mec_investment"
