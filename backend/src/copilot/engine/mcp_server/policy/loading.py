"""Reads the policy file. Any mistake stops the server, because a rule that is ignored could widen access."""

from collections.abc import Hashable
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from copilot.engine.mcp_server.contracts import Policy
from copilot.engine.mcp_server.errors import PolicyFileError


class _UniqueKeyLoader(yaml.SafeLoader):
    """YAML keeps the last of two equal keys, so a pasted second block would silently replace the first."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        keys = [self.construct_object(key, deep=True) for key, _ in node.value]
        repeated = sorted({str(key) for key in keys if keys.count(key) > 1})
        if repeated:
            raise yaml.constructor.ConstructorError(
                None, None, f"repeated key: {', '.join(repeated)}", node.start_mark
            )
        return super().construct_mapping(node, deep)


def load_policy(path: Path) -> Policy:
    """Read and validate the policy; raise `PolicyFileError` that says what is wrong."""
    try:
        document = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)  # noqa: S506  # safe subclass
        return Policy.model_validate(document)
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError) as exc:
        raise PolicyFileError(f"{path.name}: {exc}") from exc
