from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic.alias_generators import to_camel


class Contract(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


CardId = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class AreaPreference(Contract):
    order: list[CardId] = Field(max_length=500)
    hidden: list[CardId] = Field(max_length=500)
    track_hidden: list[CardId] = Field(max_length=500)
    pinned: list[CardId] = Field(max_length=500)


class OverviewPreferences(Contract):
    operations: AreaPreference
    library: AreaPreference
    after_sales: AreaPreference
    listing: AreaPreference
    actors: AreaPreference


class SaveOverviewPreferences(Contract):
    expected_version: int = Field(strict=True, ge=0, le=9007199254740990)
    preferences: OverviewPreferences


class OverviewPreferencesRead(Contract):
    version: int
    preferences: OverviewPreferences | None
