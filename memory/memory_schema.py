"""Validated output from one turn's long-term memory extraction."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
MemoryKey = Annotated[str, StringConstraints(
    max_length=160, pattern=r"^(undefined|[a-z][a-z0-9_]*(/[A-Za-z0-9_.-]+)+)$"
)]
ProfileKey = Annotated[str, StringConstraints(max_length=64, pattern=r"^[a-z][a-z0-9_]*$")]


class EpisodeDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document: Text
    memory_key: MemoryKey
    memory_type: Literal["fact", "action"]
    write_mode: Literal["replace", "append"]
    confidence: float = Field(ge=0, le=1)


class ProfilePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: ProfileKey
    value: Text
    mode: Literal["set", "add"]


class TurnMemoryDelta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    episodes: list[EpisodeDraft] = Field(default_factory=list, max_length=8)
    profile_patches: list[ProfilePatch] = Field(default_factory=list, max_length=8)
    profile_summary: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
