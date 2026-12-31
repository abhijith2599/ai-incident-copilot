"""Rolling out a release that has its image already. Nothing here builds one."""

from dataclasses import dataclass

from shop_control.compose import DEPLOY_SETTINGS, ComposeRunner
from shop_control.constants import Service
from shop_control.deploy_log import DeployLog, DeployRecord
from shop_control.errors import RefusedError, ShopError, UnknownStateError
from shop_control.runtime_env import RuntimeEnv

SHORT_SHA = 12


def image_name(service: Service, sha: str) -> str:
    """Return the tag of the image of one service at a commit."""
    return f"shoplite-{service}:{sha[:SHORT_SHA]}"


def select_release(runtime_env: RuntimeEnv, service: Service, sha: str) -> None:
    """Make the next recreate of a service use the image of a commit."""
    runtime_env.set(f"SHOPLITE_{service.upper()}_IMAGE", image_name(service, sha))
    runtime_env.set(f"SHOPLITE_{service.upper()}_RELEASE_SHA", sha)


@dataclass(frozen=True)
class Rollout:
    """Replaces a service's container by another release and records the deploy."""

    log: DeployLog
    compose: ComposeRunner
    runtime_env: RuntimeEnv

    def deploy(self, service: Service, sha: str) -> DeployRecord:
        """Roll a commit out. It counts as deployed when Docker starts the replacement container.

        Raises:
            RefusedError: there is no image of this release.
            UnknownStateError: the change had begun when something failed, the deploy tag included.
        """
        image = image_name(service, sha)
        if not self.compose.has_image(image):
            raise RefusedError(f"there is no image of that release of {service}, and none is built")
        previous = self.log.last_deploy(service)
        select_release(self.runtime_env, service, sha)
        container = self.compose.recreate(service, changing=DEPLOY_SETTINGS)
        record = DeployRecord(
            service=service,
            sha=sha,
            previous_sha=previous.sha if previous else None,
            deployed_at=container.started_at,
            image=image,
        )
        try:
            self.log.tag_deploy(record)
        except ShopError as exc:
            raise UnknownStateError(str(exc)) from exc
        return record
