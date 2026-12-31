"""The compose `--env-file` that holds what currently differs from the defaults of the stack."""

import os
import re
from pathlib import Path

from shop_control.constants import TOKEN_VARIABLE
from shop_control.errors import ShopError

KEY = re.compile(r"SHOPLITE_(GATEWAY|ORDERS|PAYMENTS|INVENTORY)_(IMAGE|RELEASE_SHA|REDIS_URL)")
# Compose expands `$` and strips quotes and ` #` comments, so none of them may appear.
VALUE = re.compile(r"[\w.:/@+-]+")


def shell_token() -> str:
    """Return the token set in the shell, as the server reads it: without surrounding blanks."""
    return os.environ.get(TOKEN_VARIABLE, "").strip()


class RuntimeEnv:
    """Overrides stored as `KEY=value` lines; an empty file means the defaults of `infra/compose.yaml`."""

    def __init__(self, path: Path) -> None:
        """Use the file at `path`, which need not exist yet."""
        self.path = path

    def ensure(self) -> Path:
        """Create the file when it is missing, because compose rejects a missing env file."""
        if not self.path.exists():
            self.replace({})
        return self.path

    def values(self) -> dict[str, str]:
        """Return the current overrides."""
        if not self.path.exists():
            return {}
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return dict(line.split("=", 1) for line in lines if "=" in line)

    def set(self, key: str, value: str) -> None:
        """Override one compose variable."""
        if not (KEY.fullmatch(key) or key == TOKEN_VARIABLE) or not VALUE.fullmatch(value):
            raise ShopError(f"{key} is not a ShopLite setting, or its value is not a plain word")
        self.replace({**self.values(), key: value})

    def unset(self, key: str) -> None:
        """Go back to the default of one compose variable."""
        values = self.values()
        if values.pop(key, None) is not None:
            self.replace(values)

    def replace(self, values: dict[str, str]) -> None:
        """Write exactly these overrides."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = "".join(f"{key}={value}\n" for key, value in sorted(values.items()))
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(text, encoding="utf-8", newline="\n")
        temporary.replace(self.path)
