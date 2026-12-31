"""The deploys of the release history, one annotated tag each."""

from datetime import UTC
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, PlainSerializer, ValidationError

from shop_control.constants import Service
from shop_control.errors import ShopError
from shop_control.git_repo import GitRepo
from shop_control.times import format_utc

TAG_PREFIX = "refs/tags/deploy/"


class DeployRecord(BaseModel):
    """One deploy; stored as the message of its tag."""

    model_config = ConfigDict(frozen=True)

    service: Service
    sha: str
    previous_sha: str | None
    deployed_at: Annotated[AwareDatetime, PlainSerializer(format_utc, return_type=str)]
    image: str


class DeployLog(GitRepo):
    """Annotated tags `deploy/<service>/<time>` are deploys."""

    def has_commit(self, sha: str) -> bool:
        """True when the history holds a commit of this id."""
        try:
            return self.git("rev-parse", "--verify", f"{sha}^{{commit}}").strip() == sha
        except ShopError:
            return False

    def tag_deploy(self, record: DeployRecord) -> None:
        """Mark a deploy with an annotated tag."""
        stamp = f"{record.deployed_at.astimezone(UTC):%Y%m%dT%H%M%SZ}"
        name = f"deploy/{record.service}/{stamp}"
        self.git("tag", "-a", name, "-m", record.model_dump_json(), record.sha, at=record.deployed_at)

    def deploys(self, service: Service) -> list[DeployRecord]:
        """Return the deploys of a service, newest first."""
        output = self.git("for-each-ref", "--format=%(contents)%00", f"{TAG_PREFIX}{service}/")
        try:
            records = [DeployRecord.model_validate_json(text) for text in output.split("\0") if text.strip()]
        except ValidationError as exc:
            raise ShopError(f"the deploy repo has a malformed deploy tag of {service}") from exc
        return sorted(records, key=lambda record: record.deployed_at, reverse=True)

    def last_deploy(self, service: Service) -> DeployRecord | None:
        """Return what the service should be running, or None before its first deploy."""
        return next(iter(self.deploys(service)), None)
