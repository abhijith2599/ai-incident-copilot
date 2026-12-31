"""Attack test 27 on the running `mcp` container. Start it first, see infra/compose.yaml."""

import json
import shutil
import subprocess
from typing import Any

import pytest

pytestmark = pytest.mark.integration
SERVICE_LABEL = "com.docker.compose.service=mcp"


def _docker(*args: str) -> str:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker is not installed")
    done = subprocess.run([docker, *args], capture_output=True, text=True, check=True, timeout=60)  # noqa: S603  # fixed arguments
    return done.stdout


@pytest.fixture(scope="module")
def container() -> dict[str, Any]:  # `docker inspect` output
    found = _docker("ps", "--quiet", "--filter", f"label={SERVICE_LABEL}").split()
    if not found:
        pytest.skip("the mcp container is not running")
    inspected: dict[str, Any] = json.loads(_docker("inspect", found[0]))[0]
    return inspected


def test_27_the_process_has_no_key_and_runs_without_rights(container: dict[str, Any]) -> None:
    config, host = container["Config"], container["HostConfig"]
    names = [entry.partition("=")[0] for entry in config["Env"]]

    # GPG_KEY is the Python base image's release signing key id, which is public.
    assert {name for name in names if "KEY" in name} == {"MCP_PUBLIC_KEY_FILE", "GPG_KEY"}
    assert config["User"] == "copilot"
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"]
    assert not host["CapAdd"]
    assert not host["Privileged"]
    assert "no-new-privileges:true" in host["SecurityOpt"]
    assert host["Memory"] > 0


def test_27_only_the_public_key_snapshots_and_deploys_are_mounted_read_only(
    container: dict[str, Any],
) -> None:
    mounts = {mount["Destination"]: mount for mount in container["Mounts"]}

    assert set(mounts) == {"/run/mcp/public", "/data/snapshots", "/data/deploy-repo"}
    assert not any(mount["RW"] for mount in mounts.values())
    for mount in mounts.values():
        source = mount["Source"].replace("\\", "/").casefold()
        for forbidden in ("evals", "backend/data", "shoplite-runtime", "shoplite-control", "private"):
            assert forbidden not in source
    assert mounts["/run/mcp/public"]["Source"].endswith("public")


def test_27_the_port_is_published_on_loopback_only(container: dict[str, Any]) -> None:
    published = container["HostConfig"]["PortBindings"]

    assert list(published) == ["8100/tcp"]
    assert [binding["HostIp"] for binding in published["8100/tcp"]] == ["127.0.0.1"]


def test_27_the_image_holds_no_private_key_answers_or_fault_state(container: dict[str, Any]) -> None:
    # -xdev: the image's own files. The mounted key folder is listed by itself.
    script = (
        "find / -xdev \\( -name '*.pem' -path '*mcp*' -o -name ground_truth -o -name evals "
        "-o -name shoplite-runtime -o -name shoplite-control \\) 2>/dev/null; ls -A /run/mcp/public"
    )
    assert _docker("exec", container["Id"], "sh", "-c", script).split() == ["public.pem"]
