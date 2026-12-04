"""Sandbox-first ABC Supply ordering proof of concept.

This module is intentionally separate from ``ABCSupplyService``. The existing
service uses the legacy tenant client-credentials model for catalog import. This
POC proves the TPA user-authenticated purchase flow required for customer
accounts, negotiated pricing, and order placement.

The POC is sandbox-only by default. Production calls are blocked unless
``ABC_SUPPLY_POC_ALLOW_PRODUCTION=true`` is explicitly configured.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import secrets
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote, urlencode

import requests

from source.dal.ABCSupplyPOCRepository import ABCSupplyPOCRepository

logger = logging.getLogger(__name__)


class ABCSupplyPOCError(Exception):
    """Base exception for the ABC Supply ordering POC."""


class ABCSupplyPOCConfigError(ABCSupplyPOCError):
    """Raised when the POC runtime configuration is incomplete or unsafe."""


class ABCSupplyPOCAuthRequiredError(ABCSupplyPOCError):
    """Raised when the ABC customer must reconnect their myABCSupply account."""


class ABCSupplyPOCAPIError(ABCSupplyPOCError):
    """Raised when an ABC Supply API call fails."""

    def __init__(self, message: str, *, status_code: Optional[int] = None, payload: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


class ABCSupplyPOCAmbiguousOrderError(ABCSupplyPOCError):
    """Order submission outcome is unknown; callers must not retry blindly."""


class ABCSupplyPOCValidationError(ABCSupplyPOCError):
    """The order draft failed local/API preflight validation."""

    def __init__(self, validation: Dict[str, Any]):
        super().__init__("ABC Supply order draft is not ready to submit.")
        self.validation = validation


class ABCSupplyPOCService:
    DEFAULT_AUTH_BASE_SANDBOX = "https://sandbox.auth.partners.abcsupply.com/oauth2/aus1vp07knpuqf6Xz0h8/v1"
    DEFAULT_AUTH_BASE_PRODUCTION = "https://auth.partners.abcsupply.com/oauth2/ausvvp0xuwGKLenYy357/v1"
    DEFAULT_API_BASE_SANDBOX = "https://partners-sb.abcsupply.com"
    DEFAULT_API_BASE_PRODUCTION = "https://partners.abcsupply.com"
    DEFAULT_SCOPES = (
        "account.read product.read pricing.read order.read order.write "
        "location.read offline_access"
    )

    SAFE_RETRY_STATUS_CODES = {429, 502, 503, 504}
    MAX_SAFE_ATTEMPTS = 3
    RETRY_BASE_SECONDS = 0.35
    TOKEN_TIMEOUT_SECONDS = 30
    API_TIMEOUT_SECONDS = 30

    ORDER_LINE_LIMIT = 99
    PRICE_LINE_LIMIT = 50
    PURCHASE_ORDER_MAX_LENGTH = 20
    DELIVERY_SERVICE_CODES = {"COM", "CPU", "EXP", "OTR", "OTG", "OTW", "TPC"}
    APPOINTMENT_CODES = {"AT", "AM", "PM", "FS", "ST", "TR"}

    def __init__(
        self,
        session: Optional[requests.Session] = None,
        repository: Optional[ABCSupplyPOCRepository] = None,
    ) -> None:
        self.session = session or requests.Session()
        self.repository = repository or ABCSupplyPOCRepository()

    @staticmethod
    def _is_true(value: Optional[str]) -> bool:
        return str(value or "").strip().lower() in {"1", "true", "yes", "on"}

    def _config(self) -> Dict[str, Any]:
        env = str(os.getenv("ABC_SUPPLY_POC_ENV", "sandbox") or "sandbox").strip().lower()
        if env == "prod":
            env = "production"
        if env not in {"sandbox", "production"}:
            raise ABCSupplyPOCConfigError("ABC_SUPPLY_POC_ENV must be sandbox or production.")
        if env == "production" and not self._is_true(os.getenv("ABC_SUPPLY_POC_ALLOW_PRODUCTION")):
            raise ABCSupplyPOCConfigError(
                "ABC Supply POC production access is disabled. Set ABC_SUPPLY_POC_ALLOW_PRODUCTION=true only after certification."
            )

        client_id = str(os.getenv("ABC_SUPPLY_POC_CLIENT_ID") or "").strip()
        client_secret = str(os.getenv("ABC_SUPPLY_POC_CLIENT_SECRET") or "").strip()
        redirect_uri = str(os.getenv("ABC_SUPPLY_POC_REDIRECT_URI") or "").strip()
        frontend_return_uri = str(os.getenv("ABC_SUPPLY_POC_FRONTEND_RETURN_URI") or "").strip()
        scopes = str(os.getenv("ABC_SUPPLY_POC_SCOPES") or self.DEFAULT_SCOPES).strip()

        missing = [
            name
            for name, value in {
                "ABC_SUPPLY_POC_CLIENT_ID": client_id,
                "ABC_SUPPLY_POC_CLIENT_SECRET": client_secret,
                "ABC_SUPPLY_POC_REDIRECT_URI": redirect_uri,
                "ABC_SUPPLY_POC_FRONTEND_RETURN_URI": frontend_return_uri,
            }.items()
            if not value
        ]
        if missing:
            raise ABCSupplyPOCConfigError(f"Missing ABC Supply POC configuration: {', '.join(missing)}")

        auth_base = (
            os.getenv("ABC_SUPPLY_POC_AUTH_BASE_PRODUCTION", self.DEFAULT_AUTH_BASE_PRODUCTION)
            if env == "production"
            else os.getenv("ABC_SUPPLY_POC_AUTH_BASE_SANDBOX", self.DEFAULT_AUTH_BASE_SANDBOX)
        )
        api_base = (
            os.getenv("ABC_SUPPLY_POC_API_BASE_PRODUCTION", self.DEFAULT_API_BASE_PRODUCTION)
            if env == "production"
            else os.getenv("ABC_SUPPLY_POC_API_BASE_SANDBOX", self.DEFAULT_API_BASE_SANDBOX)
        )

        return {
            "env": env,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "frontend_return_uri": frontend_return_uri,
            "scopes": scopes,
            "auth_base": str(auth_base).rstrip("/"),
            "api_base": str(api_base).rstrip("/"),
        }

    @staticmethod
    def _basic_auth(client_id: str, client_secret: str) -> str:
        token = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("utf-8")
        return f"Basic {token}"

    @staticmethod
    def _json_or_text(response: requests.Response) -> Any:
        try:
            return response.json()
        except Exception:
            body = (response.text or "").strip()
            return body[:2000] if body else {}

    def _token_request(self, data: Dict[str, Any]) -> Dict[str, Any]:
        config = self._config()
        response = self.session.post(
            f"{config['auth_base']}/token",
            headers={
                "Authorization": self._basic_auth(config["client_id"], config["client_secret"]),
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data=data,
            timeout=self.TOKEN_TIMEOUT_SECONDS,
        )
        payload = self._json_or_text(response)
        if response.status_code >= 400:
            logger.warning(
                "[ABC-POC] token request rejected status=%s payload=%r",
                response.status_code,
                payload,
            )
            raise ABCSupplyPOCAuthRequiredError("ABC Supply authorization was rejected. Please reconnect.")
        if not isinstance(payload, dict) or not payload.get("access_token"):
            raise ABCSupplyPOCAPIError("ABC Supply token response did not include an access token.")
        return payload

    def start_oauth(self, tenant_id: str) -> Dict[str, Any]:
        tenant = str(tenant_id or "").strip()
        if not tenant:
            raise ValueError("tenant_id is required")
        config = self._config()
        state = secrets.token_urlsafe(32)
        service_id = self.repository.save_oauth_state(tenant, state, ttl_minutes=10)
        params = {
            "client_id": config["client_id"],
            "response_type": "code",
            "redirect_uri": config["redirect_uri"],
            "state": state,
            "scope": config["scopes"],
        }
        authorization_url = f"{config['auth_base']}/authorize?{urlencode(params, quote_via=quote)}"
        logger.info("[ABC-POC] OAuth started tenant=%s env=%s", tenant, config["env"])
        return {
            "authorizationUrl": authorization_url,
            "environment": config["env"],
            "serviceId": service_id,
            "requestedScopes": config["scopes"].split(),
        }

    def handle_oauth_callback(self, *, code: str, state: str) -> Dict[str, Any]:
        tenant_id, service_id, state_already_used = self.repository.consume_oauth_state(state)
        if state_already_used:
            status = self.repository.status(tenant_id)
            if status.get("connected"):
                return {"ok": True, "tenantId": tenant_id, "serviceId": service_id, "idempotent": True}
            raise ABCSupplyPOCAuthRequiredError("This ABC Supply authorization link has already been used.")

        config = self._config()
        token_payload = self._token_request(
            {
                "grant_type": "authorization_code",
                "redirect_uri": config["redirect_uri"],
                "code": code,
            }
        )
        expires_in = int(token_payload.get("expires_in") or 1800)
        access_expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
        scopes = str(token_payload.get("scope") or config["scopes"]).split()
        self.repository.save_tokens(
            tenant_id,
            access_token=str(token_payload["access_token"]),
            refresh_token=token_payload.get("refresh_token"),
            access_expires_at=access_expires_at,
            scopes=scopes,
        )
        logger.info("[ABC-POC] OAuth completed tenant=%s env=%s", tenant_id, config["env"])
        return {
            "ok": True,
            "tenantId": tenant_id,
            "serviceId": service_id,
            "environment": config["env"],
            "grantedScopes": scopes,
            "refreshTokenPresent": bool(token_payload.get("refresh_token")),
        }

    @staticmethod
    def _parse_dt(value: Any) -> Optional[datetime]:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except Exception:
            return None

    def _refresh_user_token(self, tenant_id: str) -> str:
        tokens = self.repository.get_tokens(tenant_id)
        refresh_token = str(tokens.get("refreshToken") or "").strip()
        if not refresh_token:
            self.repository.mark_reconnect_required(tenant_id, "Refresh token is missing.")
            raise ABCSupplyPOCAuthRequiredError("ABC Supply connection expired. Please reconnect.")

        config = self._config()
        try:
            payload = self._token_request(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "scope": config["scopes"],
                }
            )
        except Exception as exc:
            self.repository.mark_reconnect_required(tenant_id, "ABC Supply refresh token was rejected.")
            raise ABCSupplyPOCAuthRequiredError("ABC Supply connection expired. Please reconnect.") from exc

        expires_in = int(payload.get("expires_in") or 1800)
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
        scopes = str(payload.get("scope") or config["scopes"]).split()
        self.repository.save_tokens(
            tenant_id,
            access_token=str(payload["access_token"]),
            refresh_token=str(payload.get("refresh_token") or refresh_token),
            access_expires_at=expires_at,
            scopes=scopes,
        )
        return str(payload["access_token"])

    def _user_access_token(self, tenant_id: str, *, force_refresh: bool = False) -> str:
        tokens = self.repository.get_tokens(tenant_id)
        if tokens.get("status") != "connected" or tokens.get("reconnectRequired"):
            raise ABCSupplyPOCAuthRequiredError("Connect your ABC Supply sandbox user before continuing.")
        access_token = str(tokens.get("accessToken") or "").strip()
        expires_at = self._parse_dt(tokens.get("accessExpiresAt"))
        if (
            not force_refresh
            and access_token
            and expires_at
            and expires_at > datetime.now(timezone.utc) + timedelta(seconds=60)
        ):
            return access_token
        return self._refresh_user_token(tenant_id)

    def _request_user_api(
        self,
        tenant_id: str,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Any] = None,
        retry_safe: bool = True,
        raw_trace: bool = False,
    ) -> Dict[str, Any]:
        config = self._config()
        token = self._user_access_token(tenant_id)
        refreshed_after_401 = False
        max_attempts = self.MAX_SAFE_ATTEMPTS if retry_safe else 2

        url = f"{config['api_base']}{path}"

        for attempt in range(1, max_attempts + 1):
            if raw_trace:
                print("\n" + "=" * 90)
                print(f"[ABC-POC RAW REQUEST] {method.upper()} {url}")
                if params:
                    print("PARAMS:")
                    print(json.dumps(params, indent=2, ensure_ascii=False, default=str))
                if json_body is not None:
                    print("BODY:")
                    print(json.dumps(json_body, indent=2, ensure_ascii=False, default=str))
                else:
                    print("BODY: <empty>")
                print("=" * 90)

            try:
                response = self.session.request(
                    method.upper(),
                    url,
                    params=params,
                    json=json_body,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                    },
                    timeout=self.API_TIMEOUT_SECONDS,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                if not retry_safe:
                    raise ABCSupplyPOCAmbiguousOrderError(
                        "ABC Supply did not return an order response. Do not submit again automatically; check order history before retrying."
                    ) from exc
                if attempt >= max_attempts:
                    raise ABCSupplyPOCAPIError("ABC Supply could not be reached after retries.") from exc
                time.sleep(self.RETRY_BASE_SECONDS * (2 ** (attempt - 1)))
                continue

            payload = self._json_or_text(response)

            if raw_trace:
                print("\n" + "-" * 90)
                print(f"[ABC-POC RAW RESPONSE] HTTP {response.status_code}")
                raw_text = getattr(response, "text", None)
                if raw_text is not None and str(raw_text).strip():
                    print(raw_text)
                elif isinstance(payload, (dict, list)):
                    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
                else:
                    print(str(payload))
                print("-" * 90 + "\n")

            if response.status_code == 401 and not refreshed_after_401:
                token = self._user_access_token(tenant_id, force_refresh=True)
                refreshed_after_401 = True
                # This refresh retry is allowed even for order placement because ABC
                # explicitly rejected the request before accepting the order.
                continue

            if 200 <= response.status_code < 300:
                if isinstance(payload, dict):
                    return payload
                return {"data": payload}

            if retry_safe and response.status_code in self.SAFE_RETRY_STATUS_CODES and attempt < max_attempts:
                retry_after = response.headers.get("Retry-After")
                try:
                    delay = min(float(retry_after), 5.0) if retry_after else self.RETRY_BASE_SECONDS * (2 ** (attempt - 1))
                except Exception:
                    delay = self.RETRY_BASE_SECONDS * (2 ** (attempt - 1))
                time.sleep(delay)
                continue

            if not retry_safe and response.status_code >= 500:
                raise ABCSupplyPOCAmbiguousOrderError(
                    f"ABC Supply returned HTTP {response.status_code} while submitting the order. "
                    "The final order state is unknown; check order history before retrying."
                )

            logger.warning(
                "[ABC-POC] upstream error method=%s path=%s status=%s payload=%r",
                method,
                path,
                response.status_code,
                payload,
            )
            raise ABCSupplyPOCAPIError(
                f"ABC Supply request failed for {path}.",
                status_code=response.status_code,
                payload=payload,
            )

        raise ABCSupplyPOCAPIError(f"ABC Supply request failed for {path} after retries.")

    def status(self, tenant_id: str) -> Dict[str, Any]:
        status = self.repository.status(tenant_id)
        config = self._config()
        status.update(
            {
                "environment": config["env"],
                "sandboxOnly": config["env"] == "sandbox" and not self._is_true(os.getenv("ABC_SUPPLY_POC_ALLOW_PRODUCTION")),
                "requestedScopes": config["scopes"].split(),
            }
        )
        return status

    def disconnect(self, tenant_id: str) -> Dict[str, Any]:
        self.repository.disconnect(tenant_id)
        return self.status(tenant_id)

    def search_ship_tos(self, tenant_id: str, *, page_number: int = 1, items_per_page: int = 100) -> Dict[str, Any]:
        payload = {
            "filters": [
                {"key": "accountType", "condition": "equals", "values": ["Ship-to"], "joinCondition": "and"},
                {"key": "storefront", "condition": "equals", "values": ["abc"]},
            ],
            "pagination": {"itemsPerPage": items_per_page, "pageNumber": page_number},
        }
        response = self._request_user_api(
            tenant_id,
            "POST",
            "/api/account/v1/search/accounts",
            json_body=payload,
        )
        ship_tos = [
            item
            for item in (response.get("shipTos") or [])
            if isinstance(item, dict) and item.get("branches")
        ]
        return {
            "shipTos": ship_tos,
            "pagination": response.get("pagination") or {},
            "retiredAccountsFiltered": max(0, len(response.get("shipTos") or []) - len(ship_tos)),
        }

    def get_ship_to(self, tenant_id: str, ship_to_number: str) -> Dict[str, Any]:
        number = str(ship_to_number or "").strip()
        if not number:
            raise ValueError("ship_to_number is required")
        return self._request_user_api(
            tenant_id,
            "GET",
            f"/api/account/v1/shiptos/{quote(number, safe='')}",
        )

    def get_branch(self, tenant_id: str, branch_number: str) -> Dict[str, Any]:
        number = str(branch_number or "").strip()
        if not number:
            raise ValueError("branch_number is required")
        return self._request_user_api(
            tenant_id,
            "GET",
            f"/api/location/v1/branches/{quote(number, safe='')}",
        )

    def search_items(
        self,
        tenant_id: str,
        *,
        query: Optional[str],
        item_number: Optional[str],
        branch_number: str,
        page_number: int = 1,
        items_per_page: int = 20,
    ) -> Dict[str, Any]:
        branch = str(branch_number or "").strip()
        if not branch:
            raise ValueError("branch_number is required before searching products")
        filters: List[Dict[str, Any]] = []
        if str(item_number or "").strip():
            filters.append({"key": "itemNumber", "condition": "contains", "values": [str(item_number).strip()]})
        elif str(query or "").strip():
            filters.append({"key": "itemDescription", "condition": "contains", "values": [str(query).strip()]})
        filters.append({"key": "branchNumber", "condition": "equals", "values": [branch]})
        return self._request_user_api(
            tenant_id,
            "POST",
            "/api/product/v1/search/items",
            json_body={
                "filters": filters,
                "embed": ["branches"],
                "pagination": {"itemsPerPage": items_per_page, "pageNumber": page_number},
            },
        )

    def search_availability(self, tenant_id: str, *, item_numbers: List[str], branch_number: str) -> Dict[str, Any]:
        items = [str(value or "").strip() for value in item_numbers if str(value or "").strip()]
        if not items:
            return {"availability": [], "pagination": {"totalItems": 0}}
        branch = str(branch_number or "").strip()
        if not branch:
            raise ValueError("branch_number is required")
        return self._request_user_api(
            tenant_id,
            "POST",
            "/api/product/v1/search/availability/items",
            json_body={
                "filters": [
                    {"key": "itemNumber", "condition": "equals", "values": items},
                    {"key": "branchNumber", "condition": "equals", "values": [branch]},
                ],
                "pagination": {"itemsPerPage": min(max(len(items) * 5, 20), 1000), "pageNumber": 1},
            },
            raw_trace=True,
        )

    def price_items(
        self,
        tenant_id: str,
        *,
        ship_to_number: str,
        branch_number: str,
        lines: List[Dict[str, Any]],
        purpose: str = "ordering",
        request_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not lines:
            return {"lines": []}
        if len(lines) > self.PRICE_LINE_LIMIT:
            raise ValueError(f"ABC pricing supports at most {self.PRICE_LINE_LIMIT} lines per request.")
        if purpose not in {"estimating", "quoting", "ordering"}:
            raise ValueError("purpose must be estimating, quoting, or ordering")
        return self._request_user_api(
            tenant_id,
            "POST",
            "/api/pricing/v2/prices",
            json_body={
                "requestId": request_id or f"PLATFORM-POC-PRICE-{uuid.uuid4().hex[:12]}",
                "shipToNumber": str(ship_to_number).strip(),
                "branchNumber": str(branch_number).strip(),
                "purpose": purpose,
                "lines": lines,
            },
            raw_trace=True,
        )

    @staticmethod
    def _chunked(values: List[Dict[str, Any]], size: int) -> Iterable[List[Dict[str, Any]]]:
        for index in range(0, len(values), size):
            yield values[index:index + size]

    @staticmethod
    def _item_number(line: Dict[str, Any]) -> str:
        return str(line.get("itemNumber") or "").strip()

    @staticmethod
    def _is_custom_item(item_number: str) -> bool:
        return not item_number or item_number.upper() == "CUSTOM"

    @staticmethod
    def _safe_float(value: Any) -> Optional[float]:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _safe_int(value: Any) -> Optional[int]:
        try:
            parsed = int(value)
            return parsed
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _address_from_ship_to(ship_to: Dict[str, Any]) -> Dict[str, Any]:
        address = ship_to.get("address") or {}
        return {
            "line1": address.get("line1") or "",
            "line2": address.get("line2") or "",
            "line3": address.get("line3") or "",
            "city": address.get("city") or "",
            "state": address.get("state") or "",
            "postal": address.get("postal") or "",
            "country": address.get("country") or "USA",
        }

    def validate_order(self, tenant_id: str, draft: Dict[str, Any]) -> Dict[str, Any]:
        print("\n" + "=" * 90)
        print("[ABC-POC PREFLIGHT INPUT]")
        print(json.dumps(draft, indent=2, ensure_ascii=False, default=str))
        print("=" * 90 + "\n")

        blockers: List[str] = []
        warnings: List[str] = []
        lines = [dict(line or {}) for line in (draft.get("lines") or [])]
        ship_to_number = str(draft.get("shipToNumber") or "").strip()
        branch_number = str(draft.get("branchNumber") or "").strip()
        purchase_order = str(draft.get("purchaseOrder") or "").strip()
        delivery_service = str(draft.get("deliveryService") or "").strip().upper()
        appointment = dict(draft.get("deliveryAppointment") or {})
        appointment_code = str(appointment.get("instructionsTypeCode") or "AT").strip().upper()

        if not ship_to_number:
            blockers.append("Select a Ship-To account.")
        if not branch_number:
            blockers.append("Select an ABC Supply branch.")
        if not lines:
            blockers.append("Add at least one material to the order.")
        if len(lines) > self.ORDER_LINE_LIMIT:
            blockers.append(f"ABC Supply allows at most {self.ORDER_LINE_LIMIT} lines in one order.")
        if not purchase_order:
            blockers.append("Purchase order/reference is required for this POC.")
        elif len(purchase_order) > self.PURCHASE_ORDER_MAX_LENGTH:
            blockers.append(f"Purchase order is limited to {self.PURCHASE_ORDER_MAX_LENGTH} characters.")
        if delivery_service not in self.DELIVERY_SERVICE_CODES:
            blockers.append("Select a supported ABC delivery service.")
        if appointment_code not in self.APPOINTMENT_CODES:
            blockers.append("Select a supported delivery appointment type.")

        requested_date = str((draft.get("dates") or {}).get("deliveryRequestedFor") or "").strip()
        if requested_date:
            try:
                parsed_delivery_date = date.fromisoformat(requested_date)
                if parsed_delivery_date < date.today():
                    blockers.append("Delivery requested date cannot be in the past.")
            except ValueError:
                blockers.append("Delivery requested date must use YYYY-MM-DD format.")

        from_time = str(appointment.get("fromTime") or "").strip()
        to_time = str(appointment.get("toTime") or "").strip()
        if not from_time or not to_time:
            blockers.append("Delivery appointment from/to times are required by the ABC order contract.")

        contacts = [dict(item or {}) for item in (draft.get("contacts") or [])]
        submitter = next((contact for contact in contacts if str(contact.get("functionCode") or "").upper() == "SM"), None)
        if not submitter:
            blockers.append("Add a submitting contact (function code SM).")
        else:
            if not str(submitter.get("name") or "").strip():
                blockers.append("Submitting contact name is required.")
            if not str(submitter.get("email") or "").strip():
                blockers.append("Submitting contact email is required.")
            phones = submitter.get("phones") or []
            if not any(str(phone.get("number") or "").strip() for phone in phones if isinstance(phone, dict)):
                blockers.append("Submitting contact phone number is required.")

        if blockers and (not ship_to_number or not branch_number):
            result = {
                "ready": False,
                "blockers": blockers,
                "warnings": warnings,
                "lineChecks": [],
                "branch": None,
                "shipTo": None,
            }
            print("\n" + "-" * 90)
            print("[ABC-POC PREFLIGHT RESULT]")
            print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
            print("-" * 90 + "\n")
            return result

        ship_to_response = self.get_ship_to(tenant_id, ship_to_number)
        ship_to = ship_to_response.get("shipTo") or ship_to_response.get("shipto") or ship_to_response
        if not isinstance(ship_to, dict):
            blockers.append("ABC Supply did not return the selected Ship-To account.")
            ship_to = {}
        ship_to_status = str(ship_to.get("status") or "").strip().lower()
        if ship_to_status and ship_to_status != "active":
            blockers.append(f"Ship-To {ship_to_number} is not active (status: {ship_to.get('status')}).")
        if ship_to.get("isSellable") is False:
            blockers.append(
                f"Ship-To {ship_to_number} is not currently sellable. ABC indicates the account may be on credit hold."
            )

        allowed_branches = {
            str(item.get("number") or "").strip()
            for item in (ship_to.get("branches") or [])
            if isinstance(item, dict)
            and str(item.get("status") or "active").strip().lower() not in {"inactive", "closed"}
        }
        if allowed_branches and branch_number not in allowed_branches:
            blockers.append(f"Branch {branch_number} is not assigned as an active branch for Ship-To {ship_to_number}.")

        branch_response = self.get_branch(tenant_id, branch_number)
        branch = branch_response.get("branch") or {}
        branch_status = str(branch.get("status") or "").strip().lower()
        if branch_status and branch_status not in {"active", "open"}:
            blockers.append(f"Selected branch is not open for ordering (status: {branch.get('status')}).")

        api_item_numbers = [
            self._item_number(line)
            for line in lines
            if not self._is_custom_item(self._item_number(line))
        ]
        availability_response = self.search_availability(
            tenant_id,
            item_numbers=api_item_numbers,
            branch_number=branch_number,
        ) if api_item_numbers else {"availability": []}
        availability_rows = availability_response.get("availability") or []
        availability_by_item: Dict[str, List[Dict[str, Any]]] = {}
        for row in availability_rows:
            if not isinstance(row, dict):
                continue
            row_branch = str(row.get("branchNumber") or "").strip()
            if row_branch and row_branch != branch_number:
                continue
            item_number = str(row.get("itemNumber") or "").strip()
            if item_number:
                availability_by_item.setdefault(item_number, []).append(row)

        pricing_input: List[Dict[str, Any]] = []
        for index, line in enumerate(lines, start=1):
            item_number = self._item_number(line)
            if self._is_custom_item(item_number):
                continue
            quantity = self._safe_int(line.get("quantity"))
            if quantity is None or quantity <= 0:
                blockers.append(f"Line {index}: quantity must be a positive whole number for ABC pricing.")
                continue
            price_line: Dict[str, Any] = {
                "id": str(line.get("id") or index),
                "itemNumber": item_number,
                "quantity": quantity,
            }
            uom = str(line.get("uom") or "").strip()
            if uom:
                price_line["uom"] = uom
            length_value = self._safe_float(line.get("lengthValue"))
            length_uom = str(line.get("lengthUom") or "").strip()
            if length_value is not None and length_uom:
                price_line["length"] = {"value": length_value, "uom": length_uom}
            pricing_input.append(price_line)

        pricing_lines: List[Dict[str, Any]] = []
        for chunk in self._chunked(pricing_input, self.PRICE_LINE_LIMIT):
            priced = self.price_items(
                tenant_id,
                ship_to_number=ship_to_number,
                branch_number=branch_number,
                lines=chunk,
                purpose="ordering",
            )
            pricing_lines.extend(priced.get("lines") or [])
        pricing_by_id = {str(line.get("id")): line for line in pricing_lines if isinstance(line, dict)}

        line_checks: List[Dict[str, Any]] = []
        for index, line in enumerate(lines, start=1):
            line_id = str(line.get("id") or index)
            item_number = self._item_number(line)
            custom = self._is_custom_item(item_number)
            availability_matches = availability_by_item.get(item_number, []) if not custom else []
            available = custom or bool(availability_matches)
            is_dimensional = any(bool(item.get("isDimensional")) for item in availability_matches)
            length_value = self._safe_float(line.get("lengthValue"))
            length_uom = str(line.get("lengthUom") or "").strip()
            priced_line = pricing_by_id.get(line_id)
            unit_price = self._safe_float((priced_line or {}).get("unitPrice"))
            status = (priced_line or {}).get("status") or {}

            if custom:
                warnings.append(f"Line {index}: custom item will be reviewed by the ABC branch.")
            elif not available:
                blockers.append(f"Line {index}: item {item_number} is not available to order at branch {branch_number}.")
            if is_dimensional and (length_value is None or not length_uom):
                blockers.append(f"Line {index}: item {item_number} is dimensional and requires a valid length.")
            if priced_line is None and not custom:
                blockers.append(f"Line {index}: ABC pricing was not returned for item {item_number}.")
            elif not custom and unit_price == 0:
                warnings.append(
                    f"Line {index}: ABC returned $0.00 for item {item_number}; the branch must confirm pricing."
                )
            if status and str(status.get("code") or "").upper() not in {"", "OK"}:
                blockers.append(
                    f"Line {index}: pricing failed for item {item_number}: {status.get('message') or status.get('code')}."
                )

            line_checks.append(
                {
                    "id": line_id,
                    "itemNumber": item_number or "CUSTOM",
                    "description": line.get("description") or line.get("itemDescription") or "",
                    "availableToOrder": available,
                    "isDimensional": is_dimensional,
                    "unitPrice": unit_price,
                    "priceUom": (priced_line or {}).get("uom") or line.get("uom"),
                    "pricingStatus": status,
                    "availability": availability_matches,
                    "customItem": custom,
                }
            )

        local_services: List[str] = []
        for group in branch_response.get("services") or []:
            if isinstance(group, dict) and str(group.get("type") or "").lower() == "local":
                local_services.extend(str(value) for value in (group.get("value") or []))
        if local_services:
            warnings.append(
                "Branch services reported by ABC: " + ", ".join(local_services[:8])
                + ("…" if len(local_services) > 8 else "")
            )

        result = {
            "ready": not blockers,
            "blockers": blockers,
            "warnings": warnings,
            "lineChecks": line_checks,
            "branch": branch_response,
            "shipTo": ship_to,
            "pricingLines": pricing_lines,
            "availability": availability_response,
        }

        # Validate the final ABC order shape during preflight too. This keeps
        # "ready" aligned with what the Place Order endpoint actually requires.
        order_payload = self._build_order_payload(draft, result)
        for line_index, order_line in enumerate((order_payload[0].get("lines") or []), start=1):
            unit_price = order_line.get("unitPrice")
            if unit_price is None:
                if not self._is_custom_item(str(order_line.get("itemNumber") or "")):
                    blockers.append(f"Line {line_index}: unitPrice is required for the ABC order payload.")
                continue
            for key in ("value", "uom", "instructions"):
                value = unit_price.get(key)
                if value is None or (isinstance(value, str) and not value.strip()):
                    blockers.append(
                        f"Line {line_index}: unitPrice.{key} is required by the ABC Place Order contract."
                    )

        result["ready"] = not blockers
        result["blockers"] = blockers

        print("\n" + "-" * 90)
        print("[ABC-POC PREFLIGHT RESULT]")
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
        print("-" * 90 + "\n")
        return result

    def _build_order_payload(self, draft: Dict[str, Any], validation: Dict[str, Any]) -> List[Dict[str, Any]]:
        pricing_by_id = {
            str(line.get("id")): line
            for line in (validation.get("pricingLines") or [])
            if isinstance(line, dict)
        }
        ship_to = validation.get("shipTo") or {}
        branch_response = validation.get("branch") or {}
        locale = branch_response.get("locale") or {}
        time_zone_code = str(locale.get("timeZoneCode") or "CT")

        order_lines: List[Dict[str, Any]] = []
        for index, source_line in enumerate(draft.get("lines") or [], start=1):
            line = dict(source_line or {})
            line_id = str(line.get("id") or index)
            item_number = self._item_number(line)
            custom = self._is_custom_item(item_number)
            ordered_uom = str(line.get("uom") or "EA").strip()
            quantity = self._safe_float(line.get("quantity")) or 0
            out: Dict[str, Any] = {
                "id": line_id,
                "itemNumber": item_number if not custom else "CUSTOM",
                "itemDescription": str(line.get("description") or line.get("itemDescription") or "Custom material request").strip(),
                "orderedQty": {"value": quantity, "uom": ordered_uom},
            }
            length_value = self._safe_float(line.get("lengthValue"))
            length_uom = str(line.get("lengthUom") or "").strip()
            if length_value is not None and length_uom:
                out["dimensions"] = {"length": {"value": length_value, "uom": length_uom}}
            priced_line = pricing_by_id.get(line_id)
            if priced_line is not None:
                out["unitPrice"] = {
                    "value": self._safe_float(priced_line.get("unitPrice")) or 0.0,
                    "uom": str(priced_line.get("uom") or ordered_uom),
                    # ABC requires this key on every unitPrice object. The Pricing
                    # API does not return a quote/instruction string, so identify
                    # the source of the price without inventing a quote number.
                    "instructions": "ABC Pricing API",
                }
            comment = str(line.get("comment") or "").strip()
            if comment:
                out["comments"] = {"code": "D", "description": comment[:255]}
            order_lines.append(out)

        appointment = dict(draft.get("deliveryAppointment") or {})
        contacts = [dict(contact or {}) for contact in (draft.get("contacts") or [])]
        address = dict(draft.get("shipToAddress") or self._address_from_ship_to(ship_to))
        request_id = str(draft.get("requestId") or f"PLATFORM-ABC-{uuid.uuid4().hex[:16]}")

        order: Dict[str, Any] = {
            "requestId": request_id,
            "purchaseOrder": str(draft.get("purchaseOrder") or "").strip(),
            "branchNumber": str(draft.get("branchNumber") or "").strip(),
            "deliveryService": str(draft.get("deliveryService") or "").strip().upper(),
            "typeCode": "SO",
            "dates": dict(draft.get("dates") or {}),
            "deliveryAppointment": {
                "instructionsTypeCode": str(appointment.get("instructionsTypeCode") or "AT").upper(),
                "instructions": str(appointment.get("instructions") or "")[:255],
                "fromTime": str(appointment.get("fromTime") or ""),
                "toTime": str(appointment.get("toTime") or ""),
                "timeZoneCode": str(appointment.get("timeZoneCode") or time_zone_code),
            },
            "currency": "USD",
            "shipTo": {
                "name": str(draft.get("jobName") or ship_to.get("name") or "PLATFORM Sandbox POC")[:100],
                "number": str(draft.get("shipToNumber") or "").strip(),
                "address": address,
                "contacts": contacts,
            },
            "lines": order_lines,
        }
        comments = [dict(comment or {}) for comment in (draft.get("orderComments") or [])]
        if comments:
            order["orderComments"] = comments
        return [order]

    def place_order(self, tenant_id: str, *, draft: Dict[str, Any], confirm: bool) -> Dict[str, Any]:
        config = self._config()
        if config["env"] != "sandbox" and not self._is_true(os.getenv("ABC_SUPPLY_POC_ALLOW_PRODUCTION")):
            raise ABCSupplyPOCConfigError("Production order placement is disabled for the POC.")
        if not confirm:
            raise ValueError("Explicit sandbox order confirmation is required.")

        validation = self.validate_order(tenant_id, draft)
        if not validation.get("ready"):
            raise ABCSupplyPOCValidationError(validation)

        payload = self._build_order_payload(draft, validation)
        response = self._request_user_api(
            tenant_id,
            "POST",
            "/api/order/v2/orders",
            json_body=payload,
            retry_safe=False,
            raw_trace=True,
        )
        request_summary = response.get("request") or {}
        order_results = response.get("orders") or []
        failed = int(request_summary.get("ordersFailed") or 0)
        succeeded = int(request_summary.get("ordersSucceded") or request_summary.get("ordersSucceeded") or 0)
        confirmation_numbers = [
            str(item.get("confirmationNumber"))
            for item in order_results
            if isinstance(item, dict) and item.get("confirmationNumber")
        ]
        if failed > 0 or succeeded < 1 or not confirmation_numbers:
            raise ABCSupplyPOCAPIError(
                "ABC Supply received the request but did not confirm the sandbox order.",
                status_code=202,
                payload=response,
            )
        return {
            "ok": True,
            "environment": config["env"],
            "confirmationNumbers": confirmation_numbers,
            "request": request_summary,
            "orders": order_results,
            "validation": validation,
        }

    def get_order(self, tenant_id: str, *, confirmation_number: str) -> Dict[str, Any]:
        confirmation = str(confirmation_number or "").strip()
        if not confirmation:
            raise ValueError("confirmation_number is required")
        return self._request_user_api(
            tenant_id,
            "GET",
            "/api/order/v2/orders",
            params={"confirmationNumber": confirmation},
            raw_trace=True,
        )

    def order_history(
        self,
        tenant_id: str,
        *,
        start_date: str,
        end_date: str,
        page_number: int = 1,
        items_per_page: int = 20,
    ) -> Dict[str, Any]:
        try:
            start = date.fromisoformat(start_date)
            end = date.fromisoformat(end_date)
        except ValueError as exc:
            raise ValueError("start_date and end_date must use YYYY-MM-DD format") from exc
        if end < start:
            raise ValueError("end_date must be on or after start_date")
        return self._request_user_api(
            tenant_id,
            "GET",
            "/api/order/v2/orders/orderHistory",
            params={
                "startDate": start.isoformat(),
                "endDate": end.isoformat(),
                "itemsPerPage": items_per_page,
                "pageNumber": page_number,
            },
            raw_trace=True,
        )

    def frontend_return_url(self, result: str) -> str:
        config = self._config()
        separator = "&" if "?" in config["frontend_return_uri"] else "?"
        return f"{config['frontend_return_uri']}{separator}{urlencode({'provider': 'abc-supply-poc', 'result': result})}"
