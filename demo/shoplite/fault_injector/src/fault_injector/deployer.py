"""Building and rolling out ShopLite releases, the way a small team's pipeline would."""

import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from fault_injector.changes import CHANGES, MESSAGES
from fault_injector.compose import DEPLOY_SETTINGS, MANAGED_SETTINGS, ComposeRunner
from fault_injector.constants import Service
from fault_injector.deploy_repo import DeployRecord, DeployRepo
from fault_injector.errors import InjectorError
from fault_injector.runtime_env import RuntimeEnv

SHORT_SHA = 12
# Breaking changes touch one to three places of a file, so some ordinary ones touch several too.
MAX_CHANGES = 2
NOT_SET_UP = "ShopLite has no release history yet; run `setup` first"


@dataclass(frozen=True)
class Deployer:
    """Deploys commits of the deploy repo to the running stack."""

    repo: DeployRepo
    compose: ComposeRunner
    runtime_env: RuntimeEnv
    now: Callable[[], datetime]
    rng: random.Random = field(default_factory=random.Random)

    def current(self, service: Service) -> DeployRecord:
        """Return the last deploy of a service."""
        record = self.repo.last_deploy(service) if self.repo.exists() else None
        if record is None:
            raise InjectorError(NOT_SET_UP)
        return record

    def deploy(self, service: Service, sha: str) -> DeployRecord:
        """Roll a commit out. It counts as deployed when Docker starts the replacement container."""
        previous = self.repo.last_deploy(service)
        image = self._point_to(service, sha)
        container = self.compose.recreate(service, changing=DEPLOY_SETTINGS)
        record = DeployRecord(
            service=service,
            sha=sha,
            previous_sha=previous.sha if previous else None,
            deployed_at=container.started_at,
            image=image,
        )
        self.repo.tag_deploy(record)
        return record

    def restore(self, service: Service) -> bool:
        """Bring the container back to the last deploy; return whether it was running something else."""
        self._point_to(service, self.current(service).sha)
        if not self.compose.is_outdated(service, DEPLOY_SETTINGS):
            return False
        self.compose.recreate(service, changing=MANAGED_SETTINGS)
        return True

    def ship_change(self, service: Service) -> DeployRecord:
        """Commit and deploy the next ordinary change of a service."""
        self.current(service)
        return self.deploy(service, self.commit_change(service))

    def commit_change(self, service: Service) -> str:
        """Commit one or two ordinary changes of a service; return the commit id."""
        contents: dict[str, str] = {}
        for change in self.rng.sample(CHANGES[service], k=self.rng.randint(1, MAX_CHANGES)):
            text = contents.get(change.file) or (self.repo.path / change.file).read_text(encoding="utf-8")
            contents[change.file] = change.next_version(text)
        return self.repo.commit_files(contents, self.next_message(service), self.now())

    def next_message(self, service: Service) -> str:
        """Pick the message of the next commit, whatever the commit does."""
        return self.rng.choice(MESSAGES).format(service=service)

    def set_up(self, source: Path) -> list[DeployRecord]:
        """Take over the ShopLite source and deploy it where it isn't running yet."""
        self.repo.sync(source, self.now())
        release, head = self.repo.last_release().sha, self.repo.head()
        deployed = []
        # Dependencies first, so a caller is never newer than what it calls.
        for service in reversed(Service):
            last = self.repo.last_deploy(service)
            if last is None or not self.repo.is_included(release, last.sha):
                deployed.append(self.deploy(service, head))
            else:
                self.restore(service)
        return deployed

    def build(self, service: Service, sha: str, image: str) -> None:
        """Build the image of one service from the files of a commit."""
        with TemporaryDirectory() as folder:
            context = Path(folder) / "context"
            self.repo.export(sha, context)
            self.compose.build_image(context, service, image)

    def _point_to(self, service: Service, sha: str) -> str:
        """Make sure the image exists, then select it for the next recreate."""
        image = f"shoplite-{service}:{sha[:SHORT_SHA]}"
        if not self.compose.has_image(image):
            self.build(service, sha, image)
        self.runtime_env.set(f"SHOPLITE_{service.upper()}_IMAGE", image)
        self.runtime_env.set(f"SHOPLITE_{service.upper()}_RELEASE_SHA", sha)
        return image
