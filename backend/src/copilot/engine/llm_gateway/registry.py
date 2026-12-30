"""Model registry: which free-tier models the gateway may call, and each one's limits and call budget.

Loaded from `config/models.yaml`. Limits stay null until measured; every measured limit records when it was
checked and where the number came from.
"""

from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, NamedTuple, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    StringConstraints,
    field_validator,
    model_validator,
)

GOOGLE_RESET_TZ = "America/Los_Angeles"
Tier = Literal["fast", "strong", "classifier"]
LimitSource = Literal["console", "headers", "docs", "third-party"]
ReasoningEffort = Literal["none", "minimal", "low", "medium", "high"]
# A name for whose quota is used. No "@" and no capitals, so neither an address nor most keys fit.
AccountLabel = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,31}$")]


class _Endpoint(NamedTuple):
    base_url: str
    key_env: str


class Provider(StrEnum):
    """Free-tier LLM providers, each reached through its OpenAI-compatible endpoint."""

    GEMINI = "gemini"
    GROQ = "groq"
    NIM = "nim"
    OPENROUTER = "openrouter"

    @property
    def base_url(self) -> str:
        """OpenAI-compatible base URL."""
        return _ENDPOINTS[self].base_url

    @property
    def chat_completions_url(self) -> str:
        """Full URL of the chat completions endpoint."""
        return f"{self.base_url}/chat/completions"

    @property
    def key_env(self) -> str:
        """Name of the environment variable that holds this provider's API key."""
        return _ENDPOINTS[self].key_env

    @property
    def has_rolling_day(self) -> bool:
        """Whether day limits refill continuously instead of all at once at `reset_tz`'s midnight."""
        return self is Provider.GROQ


_ENDPOINTS = {
    Provider.GEMINI: _Endpoint("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    Provider.GROQ: _Endpoint("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    Provider.NIM: _Endpoint("https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY"),
    Provider.OPENROUTER: _Endpoint("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
}


class Limits(BaseModel):
    """Free-tier limits for one model. `None` means not measured yet, never zero."""

    # A typo such as "tmp" for "tpm" must fail loudly instead of silently disabling a check.
    model_config = ConfigDict(extra="forbid")

    rpm: PositiveInt | None = None
    rpd: PositiveInt | None = None
    tpm: PositiveInt | None = None
    tpd: PositiveInt | None = None
    reset_tz: str
    verified_on: date | None = None
    source: LimitSource | None = None

    @property
    def are_known(self) -> bool:
        """Whether calls can be counted: at least the requests per minute and per day are measured."""
        return self.rpm is not None and self.rpd is not None

    @field_validator("reset_tz")
    @classmethod
    def _known_time_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError(f"unknown time zone {value!r}; use an IANA name") from error
        return value

    @model_validator(mode="after")
    def _measured_limits_are_dated(self) -> Self:
        has_values = any(v is not None for v in (self.rpm, self.rpd, self.tpm, self.tpd))
        if has_values and (self.verified_on is None or self.source is None):
            raise ValueError("limits with values need verified_on and source")
        return self


class ModelQuota(BaseModel):
    """Whose limit a call uses up. Built by `Registry.quota`.

    It names the provider's model, not our alias, because two aliases of one model share its limit.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    account: AccountLabel
    provider: Provider
    model_id: str
    limits: Limits


class ModelSettings(BaseModel):
    """What decides a model's answer besides the request; a recording is only valid for the same settings."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: Provider
    model_id: str
    max_input_tokens_per_call: PositiveInt
    max_output_tokens: PositiveInt
    reasoning_effort: ReasoningEffort | None


class Route(BaseModel):
    """The models a request may be sent to, by our alias, in the order in which they are tried.

    A pinned route has one model: no failover, and an answer served by another model is not accepted.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    tier: Tier
    models: tuple[str, ...] = Field(min_length=1)
    pinned: bool = False

    @model_validator(mode="after")
    def _pinned_means_one_model(self) -> Self:
        if self.pinned and len(self.models) != 1:
            raise ValueError("a pinned route has exactly one model")
        return self


class ModelSpec(BaseModel):
    """One callable model under our own alias."""

    # A typo such as "tmp" for "tpm" must fail loudly instead of silently disabling a check.
    model_config = ConfigDict(extra="forbid")

    name: str
    provider: Provider
    model_id: str
    tier: Tier
    limits: Limits
    max_input_tokens_per_call: PositiveInt
    max_output_tokens: PositiveInt
    json_schema: bool
    tools: bool
    price_in_per_mtok: float | None = None
    price_out_per_mtok: float | None = None
    price_dated: date | None = None
    entitled: bool | None = None
    # Sent as `reasoning_effort`. None leaves the parameter out, so the provider's default applies.
    reasoning_effort: ReasoningEffort | None = None

    @property
    def settings(self) -> ModelSettings:
        """The settings that a recording keeps."""
        return ModelSettings.model_validate(self.model_dump(include=set(ModelSettings.model_fields)))

    @model_validator(mode="after")
    def _call_fits_token_budget(self) -> Self:
        whole_call = self.max_input_tokens_per_call + self.max_output_tokens
        if self.limits.tpm is not None and whole_call > self.limits.tpm:
            raise ValueError(f"{self.name}: one call ({whole_call} tokens) exceeds tpm ({self.limits.tpm})")
        return self

    @model_validator(mode="after")
    def _google_resets_at_pacific_midnight(self) -> Self:
        if self.provider is Provider.GEMINI and self.limits.reset_tz != GOOGLE_RESET_TZ:
            raise ValueError(f"{self.name}: Google free-tier quotas reset in {GOOGLE_RESET_TZ}")
        return self


class Registry(BaseModel):
    """All models, in preference order, and the explicit failover lists."""

    # A typo such as "tmp" for "tpm" must fail loudly instead of silently disabling a check.
    model_config = ConfigDict(extra="forbid")

    models: list[ModelSpec]
    routes: dict[Tier, list[str]] = Field(default_factory=dict)
    accounts: dict[Provider, AccountLabel] = Field(default_factory=dict)

    @field_validator("models")
    @classmethod
    def _names_are_unique(cls, models: list[ModelSpec]) -> list[ModelSpec]:
        seen: set[str] = set()
        for spec in models:
            if spec.name in seen:
                raise ValueError(f"duplicate model name {spec.name!r}")
            seen.add(spec.name)
        return models

    @model_validator(mode="after")
    def _routes_name_usable_models(self) -> Self:
        specs = {spec.name: spec for spec in self.models}
        for tier, names in self.routes.items():
            if not names or len(set(names)) != len(names):
                raise ValueError(f"route {tier!r} must name at least one model, and each only once")
            for name in names:
                spec = specs.get(name)
                if spec is None or spec.tier != tier or not spec.json_schema:
                    raise ValueError(f"route {tier!r}: {name!r} is no {tier} model with json_schema")
        return self

    def for_tier(self, tier: Tier) -> list[ModelSpec]:
        """Models of a tier that are not known to be unavailable, in file order."""
        return [m for m in self.models if m.tier == tier and m.entitled is not False]

    def model(self, name: str) -> ModelSpec:
        """The model with this alias; raise `KeyError` if there is none."""
        for spec in self.models:
            if spec.name == name:
                return spec
        raise KeyError(f"no model named {name!r}")

    def route(self, tier: Tier, *, pinned: bool = False) -> Route:
        """The route of a tier without the models known to be unavailable.

        A pinned route is the first model of the list. If that one is unavailable, the next must not
        silently take its place, so this raises `KeyError`, as it does when no model is left.
        """
        names = self.routes.get(tier, [])
        usable = [name for name in names if self.model(name).entitled is not False]
        if not usable or (pinned and usable[0] != names[0]):
            raise KeyError(f"no usable {'pinned model' if pinned else 'route'} for tier {tier!r}")
        return Route(tier=tier, models=tuple(usable[:1] if pinned else usable), pinned=pinned)

    def quota(self, name: str) -> ModelQuota:
        """What to reserve for a call of this model; raise `KeyError` without a model or account label."""
        spec = self.model(name)
        if spec.provider not in self.accounts:
            raise KeyError(f"no account label for {spec.provider.value}")
        return ModelQuota(
            account=self.accounts[spec.provider],
            provider=spec.provider,
            model_id=spec.model_id,
            limits=spec.limits,
        )


def load_registry(path: Path) -> Registry:
    """Read and validate a models.yaml file."""
    return Registry.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
