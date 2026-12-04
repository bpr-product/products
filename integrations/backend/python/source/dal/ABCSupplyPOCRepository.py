"""Persistence helpers for the isolated ABC Supply ordering POC.

The POC intentionally stores its OAuth state and user tokens under dedicated
``abcPoc*`` keys inside the existing ABC Supply ``service_subscriber`` row. This
keeps the experiment isolated from the existing client-credentials connection
while still using the same tenant/service ownership model.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import text

from source.dal.ABCSupplyRepository import ABCSupplyRepository
from source.dal.db_session import service_session_scope


class ABCSupplyPOCRepository:
    _ENCRYPTED_VALUE_PREFIX = "enc:v2:"
    _STATE_HASH_KEY = "abcPocOauthStateHash"
    _STATE_CREATED_KEY = "abcPocOauthStateCreatedAt"
    _STATE_EXPIRES_KEY = "abcPocOauthStateExpiresAt"
    _STATE_USED_KEY = "abcPocOauthStateUsedAt"

    _ACCESS_TOKEN_KEY = "abcPocAccessToken"
    _REFRESH_TOKEN_KEY = "abcPocRefreshToken"
    _ACCESS_EXPIRES_KEY = "abcPocAccessExpiresAt"
    _SCOPES_KEY = "abcPocOauthScopes"
    _STATUS_KEY = "abcPocOauthStatus"
    _CONNECTED_AT_KEY = "abcPocOauthConnectedAt"
    _UPDATED_AT_KEY = "abcPocOauthUpdatedAt"
    _RECONNECT_REQUIRED_KEY = "abcPocReconnectRequired"
    _AUTH_ERROR_KEY = "abcPocAuthError"

    _ENCRYPTION_CONTEXT_ENV = "ABC_SUPPLY_POC_ENCRYPTION_CONTEXT"
    _DEFAULT_ENCRYPTION_CONTEXT = "ABC Supply.poc.user-oauth"

    def __init__(self, base_repository: Optional[ABCSupplyRepository] = None) -> None:
        self.base_repository = base_repository or ABCSupplyRepository()

    def _crypto(self):
        from source.Utils.DecryptionUtil import Decryption

        salt = os.getenv("SALT")
        if not salt:
            raise RuntimeError("SALT must be configured before storing ABC Supply POC OAuth tokens.")
        return Decryption(salt, os.getenv("IV") or "")

    def _encryption_context(self) -> str:
        return (
            os.getenv(self._ENCRYPTION_CONTEXT_ENV)
            or self._DEFAULT_ENCRYPTION_CONTEXT
        ).strip()

    def _encrypt_secret(self, value: Any) -> Any:
        if value in (None, ""):
            return value
        raw = str(value)
        if raw.startswith(self._ENCRYPTED_VALUE_PREFIX):
            return raw
        encrypted = self._crypto().encrypt_v2(raw, self._encryption_context())
        return f"{self._ENCRYPTED_VALUE_PREFIX}{encrypted}"

    def _decrypt_secret(self, value: Any) -> Any:
        if value in (None, ""):
            return value
        raw = str(value)
        if not raw.startswith(self._ENCRYPTED_VALUE_PREFIX):
            return value
        encrypted = raw[len(self._ENCRYPTED_VALUE_PREFIX):]
        return self._crypto().decrypt_v2(encrypted, self._encryption_context())

    @staticmethod
    def _utc_now() -> datetime:
        return datetime.now(timezone.utc)

    def _state_hash(self, state: str) -> str:
        state_text = str(state or "").strip()
        if not state_text:
            raise ValueError("OAuth state is required")
        salt = os.getenv("SALT")
        if not salt:
            raise RuntimeError("SALT must be configured before hashing ABC Supply OAuth state.")
        return hmac.new(
            salt.encode("utf-8"),
            state_text.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def ensure_subscription_enabled(self, subscriber_id: str) -> str:
        return self.base_repository.ensure_subscription_enabled(subscriber_id)

    def save_oauth_state(self, subscriber_id: str, state: str, ttl_minutes: int = 10) -> str:
        service_id = self.ensure_subscription_enabled(subscriber_id)
        now = self._utc_now()
        info = self.base_repository.get_additional_info(subscriber_id, service_id)
        info.update(
            {
                self._STATE_HASH_KEY: self._state_hash(state),
                self._STATE_CREATED_KEY: now.isoformat(),
                self._STATE_EXPIRES_KEY: (now + timedelta(minutes=ttl_minutes)).isoformat(),
                self._STATE_USED_KEY: None,
            }
        )
        self.base_repository.update_additional_info(subscriber_id, service_id, info)
        return service_id

    def consume_oauth_state(self, state: str) -> Tuple[str, str, bool]:
        """Atomically validate and consume the POC OAuth state.

        Only the HMAC hash is persisted. The underlying ABC connection row is
        locked while the state is consumed so two callback requests cannot both
        complete the same authorization attempt.
        """
        state_hash = self._state_hash(state)
        service_id = self.base_repository.resolve_service_id()

        with service_session_scope() as session:
            row = session.execute(
                text(
                    """
                    SELECT subscriber_id, service_id, additional_info
                    FROM service_subscriber
                    WHERE service_id = :service_id
                      AND (invalid IS NULL OR invalid = false)
                      AND substring(
                            CAST(additional_info AS TEXT)
                            FROM '"abcPocOauthStateHash"[[:space:]]*:[[:space:]]*"([^"]+)"'
                          ) = :state_hash
                    FOR UPDATE
                    LIMIT 1
                    """
                ),
                {"service_id": service_id, "state_hash": state_hash},
            ).fetchone()

            if not row:
                raise ValueError("Invalid or expired ABC Supply OAuth state.")

            subscriber_id, row_service_id, additional_info_raw = row
            info = self.base_repository.parse_additional_info(additional_info_raw)
            stored_hash = str(info.get(self._STATE_HASH_KEY) or "")
            if not hmac.compare_digest(stored_hash, state_hash):
                raise ValueError("Invalid ABC Supply OAuth state.")

            if info.get(self._STATE_USED_KEY):
                return str(subscriber_id), str(row_service_id), True

            expires_raw = info.get(self._STATE_EXPIRES_KEY)
            if not expires_raw:
                raise ValueError("ABC Supply OAuth state expiry is missing.")
            expires_at = datetime.fromisoformat(str(expires_raw).replace("Z", "+00:00"))
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at < self._utc_now():
                raise ValueError("ABC Supply OAuth state has expired.")

            info[self._STATE_USED_KEY] = self._utc_now().isoformat()
            # parse_additional_info decrypts the legacy ABC credentials. Re-apply
            # the base repository's encryption before writing the row back.
            stored_info = self.base_repository._encrypt_connection_secrets(info)  # noqa: SLF001
            session.execute(
                text(
                    """
                    UPDATE service_subscriber
                    SET additional_info = :additional_info,
                        updated_at = NOW()
                    WHERE subscriber_id = :subscriber_id
                      AND service_id = :service_id
                      AND (invalid IS NULL OR invalid = false)
                    """
                ),
                {
                    "additional_info": json.dumps(stored_info, separators=(",", ":")),
                    "subscriber_id": subscriber_id,
                    "service_id": row_service_id,
                },
            )

        return str(subscriber_id), str(row_service_id), False

    def save_tokens(
        self,
        subscriber_id: str,
        *,
        access_token: str,
        refresh_token: Optional[str],
        access_expires_at: str,
        scopes: list[str],
    ) -> None:
        service_id = self.ensure_subscription_enabled(subscriber_id)
        info = self.base_repository.get_additional_info(subscriber_id, service_id)
        now_iso = self._utc_now().isoformat()
        info.update(
            {
                self._ACCESS_TOKEN_KEY: self._encrypt_secret(access_token),
                self._ACCESS_EXPIRES_KEY: access_expires_at,
                self._SCOPES_KEY: list(scopes or []),
                self._STATUS_KEY: "connected",
                self._CONNECTED_AT_KEY: info.get(self._CONNECTED_AT_KEY) or now_iso,
                self._UPDATED_AT_KEY: now_iso,
                self._RECONNECT_REQUIRED_KEY: False,
                self._AUTH_ERROR_KEY: None,
            }
        )
        if refresh_token:
            info[self._REFRESH_TOKEN_KEY] = self._encrypt_secret(refresh_token)
        self.base_repository.update_additional_info(subscriber_id, service_id, info)

    def get_tokens(self, subscriber_id: str) -> Dict[str, Any]:
        service_id = self.base_repository.resolve_service_id()
        info = self.base_repository.get_additional_info(subscriber_id, service_id)
        return {
            "serviceId": service_id,
            "accessToken": self._decrypt_secret(info.get(self._ACCESS_TOKEN_KEY)),
            "refreshToken": self._decrypt_secret(info.get(self._REFRESH_TOKEN_KEY)),
            "accessExpiresAt": info.get(self._ACCESS_EXPIRES_KEY),
            "scopes": list(info.get(self._SCOPES_KEY) or []),
            "status": str(info.get(self._STATUS_KEY) or "disconnected"),
            "connectedAt": info.get(self._CONNECTED_AT_KEY),
            "updatedAt": info.get(self._UPDATED_AT_KEY),
            "reconnectRequired": bool(info.get(self._RECONNECT_REQUIRED_KEY)),
            "authError": info.get(self._AUTH_ERROR_KEY),
        }

    def mark_reconnect_required(self, subscriber_id: str, message: str) -> None:
        service_id = self.base_repository.resolve_service_id()
        info = self.base_repository.get_additional_info(subscriber_id, service_id)
        info.update(
            {
                self._STATUS_KEY: "reconnect_required",
                self._RECONNECT_REQUIRED_KEY: True,
                self._AUTH_ERROR_KEY: str(message or "ABC Supply authorization expired."),
                self._UPDATED_AT_KEY: self._utc_now().isoformat(),
            }
        )
        self.base_repository.update_additional_info(subscriber_id, service_id, info)

    def disconnect(self, subscriber_id: str) -> None:
        service_id = self.base_repository.resolve_service_id()
        info = self.base_repository.get_additional_info(subscriber_id, service_id)
        for key in (
            self._ACCESS_TOKEN_KEY,
            self._REFRESH_TOKEN_KEY,
            self._ACCESS_EXPIRES_KEY,
            self._SCOPES_KEY,
            self._STATE_HASH_KEY,
            self._STATE_CREATED_KEY,
            self._STATE_EXPIRES_KEY,
            self._STATE_USED_KEY,
        ):
            info.pop(key, None)
        info.update(
            {
                self._STATUS_KEY: "disconnected",
                self._RECONNECT_REQUIRED_KEY: False,
                self._AUTH_ERROR_KEY: None,
                self._UPDATED_AT_KEY: self._utc_now().isoformat(),
            }
        )
        self.base_repository.update_additional_info(subscriber_id, service_id, info)

    def status(self, subscriber_id: str) -> Dict[str, Any]:
        tokens = self.get_tokens(subscriber_id)
        return {
            "connected": tokens.get("status") == "connected" and bool(tokens.get("refreshToken") or tokens.get("accessToken")),
            "status": tokens.get("status"),
            "serviceId": tokens.get("serviceId"),
            "connectedAt": tokens.get("connectedAt"),
            "updatedAt": tokens.get("updatedAt"),
            "accessExpiresAt": tokens.get("accessExpiresAt"),
            "scopes": tokens.get("scopes") or [],
            "reconnectRequired": bool(tokens.get("reconnectRequired")),
            "authError": tokens.get("authError"),
        }
