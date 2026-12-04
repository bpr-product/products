from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from source.service.ABCSupplyPOCService import (
    ABCSupplyPOCAmbiguousOrderError,
    ABCSupplyPOCConfigError,
    ABCSupplyPOCService,
)


@pytest.fixture(autouse=True)
def _poc_env(monkeypatch):
    monkeypatch.setenv("ABC_SUPPLY_POC_ENV", "sandbox")
    monkeypatch.setenv("ABC_SUPPLY_POC_CLIENT_ID", "sandbox-client")
    monkeypatch.setenv("ABC_SUPPLY_POC_CLIENT_SECRET", "sandbox-secret")
    monkeypatch.setenv(
        "ABC_SUPPLY_POC_REDIRECT_URI",
        "https://example.test/extsvc/api/v1/abc-supply/poc/oauth/callback",
    )
    monkeypatch.setenv(
        "ABC_SUPPLY_POC_FRONTEND_RETURN_URI",
        "https://tenant.example.test/abc-supply-poc/oauth-return",
    )
    monkeypatch.delenv("ABC_SUPPLY_POC_ALLOW_PRODUCTION", raising=False)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None, text=None):
        self.status_code = status_code
        self._payload = {} if payload is None else payload
        self.headers = headers or {}
        self.text = text if text is not None else "{}"

    def json(self):
        return self._payload


class FakeRepository:
    def __init__(self):
        self.state = None
        self.tokens = {
            "status": "connected",
            "accessToken": "user-access",
            "refreshToken": "user-refresh",
            "accessExpiresAt": (datetime.now(timezone.utc) + timedelta(minutes=20)).isoformat(),
            "scopes": ["account.read", "pricing.read", "order.write"],
            "reconnectRequired": False,
        }
        self.saved_tokens = []

    def save_oauth_state(self, tenant_id, state, ttl_minutes=10):
        self.state = (tenant_id, state, ttl_minutes)
        return "7"

    def consume_oauth_state(self, state):
        assert self.state and self.state[1] == state
        return self.state[0], "7", False

    def save_tokens(self, tenant_id, **kwargs):
        self.saved_tokens.append((tenant_id, kwargs))
        self.tokens.update(
            {
                "status": "connected",
                "accessToken": kwargs["access_token"],
                "refreshToken": kwargs.get("refresh_token") or self.tokens.get("refreshToken"),
                "accessExpiresAt": kwargs["access_expires_at"],
                "scopes": kwargs.get("scopes") or [],
                "reconnectRequired": False,
            }
        )

    def get_tokens(self, tenant_id):
        return dict(self.tokens)

    def mark_reconnect_required(self, tenant_id, message):
        self.tokens["status"] = "reconnect_required"
        self.tokens["reconnectRequired"] = True

    def status(self, tenant_id):
        return {
            "connected": self.tokens.get("status") == "connected",
            "status": self.tokens.get("status"),
            "serviceId": "7",
            "scopes": self.tokens.get("scopes") or [],
            "reconnectRequired": self.tokens.get("reconnectRequired", False),
        }

    def disconnect(self, tenant_id):
        self.tokens.update(
            {
                "status": "disconnected",
                "accessToken": None,
                "refreshToken": None,
                "reconnectRequired": False,
            }
        )


class RoutingSession:
    def __init__(self):
        self.calls = []
        self.token_calls = []
        self.order_calls = 0
        self.fail_order_with_timeout = False
        self.order_first_401 = False
        self.order_first_500 = False
        self._order_401_sent = False
        self._order_500_sent = False
        self.ship_to_sellable = True
        self.ship_to_status = "Active"
        self.branch_status = "active"

    def post(self, url, headers=None, data=None, json=None, timeout=None):
        self.token_calls.append({"url": url, "headers": headers, "data": data})
        return FakeResponse(
            payload={
                "access_token": f"refreshed-{len(self.token_calls)}",
                "refresh_token": "rotated-refresh",
                "expires_in": 1800,
                "scope": "account.read product.read pricing.read order.read order.write location.read offline_access",
            }
        )

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append(
            {"method": method, "url": url, "params": params, "json": json, "headers": headers}
        )
        path = urlparse(url).path

        if path.endswith("/api/account/v1/shiptos/1001"):
            return FakeResponse(
                payload={
                    "shipTo": {
                        "number": "1001",
                        "name": "Sandbox Roofing",
                        "status": self.ship_to_status,
                        "isSellable": self.ship_to_sellable,
                        "address": {
                            "line1": "123 Test St",
                            "city": "Madison",
                            "state": "WI",
                            "postal": "53719",
                            "country": "USA",
                        },
                        "branches": [{"number": "18", "name": "ABC Test", "status": "active"}],
                    }
                }
            )
        if path.endswith("/api/location/v1/branches/18"):
            return FakeResponse(
                payload={
                    "branch": {"number": "18", "name": "ABC Test", "status": self.branch_status},
                    "locale": {"timeZoneCode": "CT"},
                    "services": [{"type": "local", "value": ["Customer Pickup", "Our Truck Ground"]}],
                }
            )
        if path.endswith("/api/product/v1/search/availability/items"):
            requested = set((json or {}).get("filters", [])[0].get("values", []))
            availability = []
            if "ITEM-1" in requested:
                availability.append(
                    {
                        "branchNumber": 18,
                        "itemNumber": "ITEM-1",
                        "conversionFactor": 1,
                        "isDimensional": False,
                    }
                )
            if "DIM-1" in requested:
                availability.append(
                    {
                        "branchNumber": 18,
                        "itemNumber": "DIM-1",
                        "conversionFactor": 1,
                        "isDimensional": True,
                        "length": {"value": "10", "uomCode": "ft"},
                    }
                )
            return FakeResponse(payload={"availability": availability, "pagination": {"totalItems": len(availability)}})
        if path.endswith("/api/pricing/v2/prices"):
            lines = []
            for line in (json or {}).get("lines", []):
                unit_price = 0.0 if line.get("itemNumber") == "ZERO-PRICE" else 12.5
                lines.append(
                    {
                        **line,
                        "unitPrice": unit_price,
                        "uom": line.get("uom") or "EA",
                        "status": {"code": "OK", "message": "Priced successfully"},
                    }
                )
            return FakeResponse(payload={"lines": lines})
        if path.endswith("/api/order/v2/orders") and method.upper() == "POST":
            self.order_calls += 1
            if self.fail_order_with_timeout:
                raise requests.Timeout("timeout")
            if self.order_first_401 and not self._order_401_sent:
                self._order_401_sent = True
                return FakeResponse(status_code=401, payload={"error": "invalid_token"})
            if self.order_first_500 and not self._order_500_sent:
                self._order_500_sent = True
                return FakeResponse(status_code=500, payload={"message": "upstream failure"})
            return FakeResponse(
                status_code=202,
                payload={
                    "request": {
                        "batchId": "B-1",
                        "ordersReceived": 1,
                        "ordersFailed": 0,
                        "ordersSucceded": 1,
                    },
                    "orders": [
                        {
                            "requestId": "POC-1",
                            "confirmationNumber": "C10-TEST-1",
                            "message": "Ordered successfully",
                        }
                    ],
                },
            )
        if path.endswith("/api/order/v2/orders") and method.upper() == "GET":
            return FakeResponse(payload={"orders": [{"confirmationNumber": params["confirmationNumber"]}]})
        if path.endswith("/api/order/v2/orders/orderHistory"):
            return FakeResponse(payload={"orders": []})
        return FakeResponse(payload={"ok": True})


def _valid_draft(item_number="ITEM-1"):
    return {
        "purchaseOrder": "POC-1001",
        "shipToNumber": "1001",
        "branchNumber": "18",
        "deliveryService": "CPU",
        "dates": {"deliveryRequestedFor": "2026-10-01"},
        "deliveryAppointment": {
            "instructionsTypeCode": "AT",
            "instructions": "Sandbox POC only",
            "fromTime": "10:00",
            "toTime": "11:00",
        },
        "contacts": [
            {
                "name": "Sandbox Tester",
                "functionCode": "SM",
                "email": "sandbox@example.test",
                "phones": [{"number": "5551112222", "type": "MOBILE", "ext": ""}],
            }
        ],
        "lines": [
            {
                "id": "1",
                "itemNumber": item_number,
                "description": "Sandbox material",
                "quantity": 1,
                "uom": "EA",
            }
        ],
    }


def test_oauth_url_uses_abc_sandbox_authorization_server():
    repo = FakeRepository()
    service = ABCSupplyPOCService(session=RoutingSession(), repository=repo)

    result = service.start_oauth("tenant-1")

    parsed = urlparse(result["authorizationUrl"])
    qs = parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.netloc == "sandbox.auth.partners.abcsupply.com"
    assert parsed.path.endswith("/oauth2/aus1vp07knpuqf6Xz0h8/v1/authorize")
    assert qs["client_id"] == ["sandbox-client"]
    assert qs["response_type"] == ["code"]
    assert qs["redirect_uri"] == ["https://example.test/extsvc/api/v1/abc-supply/poc/oauth/callback"]
    assert "order.write" in qs["scope"][0]
    assert "offline_access" in qs["scope"][0]
    assert repo.state[0] == "tenant-1"


def test_production_is_blocked_by_default(monkeypatch):
    monkeypatch.setenv("ABC_SUPPLY_POC_ENV", "production")
    with pytest.raises(ABCSupplyPOCConfigError):
        ABCSupplyPOCService(repository=FakeRepository()).status("tenant-1")


def test_expired_user_token_is_refreshed_before_api_call():
    repo = FakeRepository()
    repo.tokens["accessExpiresAt"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    session = RoutingSession()
    service = ABCSupplyPOCService(session=session, repository=repo)

    result = service.get_ship_to("tenant-1", "1001")

    assert result["shipTo"]["number"] == "1001"
    assert len(session.token_calls) == 1
    assert session.token_calls[0]["data"]["grant_type"] == "refresh_token"
    assert repo.saved_tokens[-1][1]["access_token"] == "refreshed-1"


def test_validate_order_reports_unavailable_material_as_blocker():
    service = ABCSupplyPOCService(session=RoutingSession(), repository=FakeRepository())

    result = service.validate_order("tenant-1", _valid_draft("NOT-AT-BRANCH"))

    assert result["ready"] is False
    assert any("not available to order" in message for message in result["blockers"])
    assert result["lineChecks"][0]["availableToOrder"] is False


def test_validate_order_requires_length_for_dimensional_item():
    service = ABCSupplyPOCService(session=RoutingSession(), repository=FakeRepository())

    result = service.validate_order("tenant-1", _valid_draft("DIM-1"))

    assert result["ready"] is False
    assert any("dimensional" in message for message in result["blockers"])
    assert result["lineChecks"][0]["isDimensional"] is True


def test_zero_price_is_warning_not_stock_failure():
    session = RoutingSession()
    original = session.request

    def route_with_zero_price(method, url, params=None, json=None, headers=None, timeout=None):
        if urlparse(url).path.endswith("/api/product/v1/search/availability/items"):
            return FakeResponse(
                payload={
                    "availability": [
                        {
                            "branchNumber": 18,
                            "itemNumber": "ZERO-PRICE",
                            "conversionFactor": 1,
                            "isDimensional": False,
                        }
                    ]
                }
            )
        return original(method, url, params=params, json=json, headers=headers, timeout=timeout)

    session.request = route_with_zero_price
    service = ABCSupplyPOCService(session=session, repository=FakeRepository())

    result = service.validate_order("tenant-1", _valid_draft("ZERO-PRICE"))

    assert result["ready"] is True
    assert any("$0.00" in message for message in result["warnings"])
    assert result["lineChecks"][0]["availableToOrder"] is True


def test_place_order_revalidates_and_requires_confirmation_number():
    session = RoutingSession()
    service = ABCSupplyPOCService(session=session, repository=FakeRepository())

    result = service.place_order("tenant-1", draft=_valid_draft(), confirm=True)

    assert result["ok"] is True
    assert result["confirmationNumbers"] == ["C10-TEST-1"]
    assert session.order_calls == 1
    order_call = next(call for call in session.calls if call["url"].endswith("/api/order/v2/orders") and call["method"] == "POST")
    assert order_call["json"][0]["purchaseOrder"] == "POC-1001"
    assert order_call["json"][0]["shipTo"]["number"] == "1001"
    assert order_call["json"][0]["lines"][0]["unitPrice"]["value"] == 12.5


def test_order_timeout_is_not_blindly_retried():
    session = RoutingSession()
    session.fail_order_with_timeout = True
    service = ABCSupplyPOCService(session=session, repository=FakeRepository())

    with pytest.raises(ABCSupplyPOCAmbiguousOrderError):
        service.place_order("tenant-1", draft=_valid_draft(), confirm=True)

    assert session.order_calls == 1


def test_order_401_refreshes_once_then_submits_once_more():
    repo = FakeRepository()
    session = RoutingSession()
    session.order_first_401 = True
    service = ABCSupplyPOCService(session=session, repository=repo)

    result = service.place_order("tenant-1", draft=_valid_draft(), confirm=True)

    assert result["confirmationNumbers"] == ["C10-TEST-1"]
    assert session.order_calls == 2
    assert len(session.token_calls) == 1


def test_ship_to_search_uses_user_token_and_filters_retired_accounts():
    repo = FakeRepository()
    session = RoutingSession()
    original = session.request

    def route_accounts(method, url, params=None, json=None, headers=None, timeout=None):
        if urlparse(url).path.endswith("/api/account/v1/search/accounts"):
            assert json["filters"][0] == {
                "key": "accountType",
                "condition": "equals",
                "values": ["Ship-to"],
                "joinCondition": "and",
            }
            assert json["filters"][1]["values"] == ["abc"]
            return FakeResponse(
                payload={
                    "shipTos": [
                        {"number": "1001", "branches": [{"number": "18"}]},
                        {"number": "retired", "branches": []},
                    ],
                    "pagination": {"totalItems": 2},
                }
            )
        return original(method, url, params=params, json=json, headers=headers, timeout=timeout)

    session.request = route_accounts
    service = ABCSupplyPOCService(session=session, repository=repo)

    result = service.search_ship_tos("tenant-1")

    assert [item["number"] for item in result["shipTos"]] == ["1001"]
    assert result["retiredAccountsFiltered"] == 1


def test_validation_rejects_branch_not_assigned_to_ship_to():
    service = ABCSupplyPOCService(session=RoutingSession(), repository=FakeRepository())
    draft = _valid_draft()
    draft["branchNumber"] = "999"

    result = service.validate_order("tenant-1", draft)

    assert result["ready"] is False
    assert any("not assigned as an active branch" in message for message in result["blockers"])


def test_validation_blocks_ship_to_on_credit_hold():
    session = RoutingSession()
    session.ship_to_sellable = False
    service = ABCSupplyPOCService(session=session, repository=FakeRepository())

    result = service.validate_order("tenant-1", _valid_draft())

    assert result["ready"] is False
    assert any("credit hold" in message.lower() for message in result["blockers"])


def test_validation_blocks_closed_branch():
    session = RoutingSession()
    session.branch_status = "closed"
    service = ABCSupplyPOCService(session=session, repository=FakeRepository())

    result = service.validate_order("tenant-1", _valid_draft())

    assert result["ready"] is False
    assert any("not open for ordering" in message.lower() for message in result["blockers"])


def test_order_server_error_is_treated_as_ambiguous_and_not_retried():
    session = RoutingSession()
    session.order_first_500 = True
    service = ABCSupplyPOCService(session=session, repository=FakeRepository())

    with pytest.raises(ABCSupplyPOCAmbiguousOrderError):
        service.place_order("tenant-1", draft=_valid_draft(), confirm=True)

    assert session.order_calls == 1
