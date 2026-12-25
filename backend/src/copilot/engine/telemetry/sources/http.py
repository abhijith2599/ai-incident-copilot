"""One GET path for all HTTP telemetry backends, with uniform error handling."""

from collections.abc import Mapping
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, ValidationError

from copilot.engine.telemetry.sources.errors import source_error

QueryParams = Mapping[str, str | int]


@dataclass(frozen=True, slots=True)
class HttpBackend:
    """A backend reached through a shared client; the client's owner sets the timeout."""

    name: str
    client: httpx.AsyncClient
    base_url: str

    async def fetch(self, path: str, params: QueryParams) -> httpx.Response:
        """Send the request and return whatever status came back; raise only when nothing did."""
        try:
            return await self.client.get(f"{self.base_url.rstrip('/')}{path}", params=dict(params))
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise source_error(self.name, type(exc).__name__) from exc

    def parse[M: BaseModel](self, response: httpx.Response, model: type[M]) -> M:
        """Validate a 2xx JSON body against `model`."""
        if not response.is_success:
            raise source_error(self.name, f"HTTP {response.status_code}")
        try:
            return model.model_validate_json(response.content)
        except ValidationError as exc:
            raise source_error(self.name, "unexpected response body") from exc

    async def get[M: BaseModel](self, path: str, params: QueryParams, model: type[M]) -> M:
        """Fetch and parse in one step."""
        return self.parse(await self.fetch(path, params), model)
