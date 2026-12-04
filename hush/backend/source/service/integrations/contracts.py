"""Generic provider contract: business lifecycle stays separate from provider protocols."""
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class ProviderFailure(Exception):
    def __init__(self, message: str, unauthorized: bool = False):
        super().__init__(message)
        self.unauthorized = unauthorized


@dataclass(frozen=True, repr=False)
class Credential:
    access_token: str
    refresh_token: str
    expires_at: datetime
    refresh_expires_at: datetime
    scopes: tuple[str, ...] = ()


class IntegrationProvider(Protocol):
    id: str
    requires_selection: bool
    name: str
    resource_type: str
    description: str
    resource_label: str
    container_label: str
    install_label: str
    authorization_origin: str
    @property
    def configured(self) -> bool: ...
    @property
    def install_url(self) -> str | None: ...
    def authorize_url(self, state: str, challenge: str) -> str: ...
    def exchange(self, code: str, verifier: str) -> Credential: ...
    def refresh(self, refresh_token: str) -> Credential: ...
    def identity(self, token: str) -> tuple[str, str]: ...
    def list_containers(self, token: str, page: int) -> dict: ...
    def list_resources(self, token: str, container_id: str, page: int) -> dict: ...
    def verify_resource(self, token: str, resource: dict) -> bool: ...
    def revoke(self, token: str) -> bool: ...
