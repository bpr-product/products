"""Isolated ABC Supply sandbox ordering POC endpoints.

The existing ABC Supply endpoints remain unchanged. This router proves the
Third-Party Aggregator user-OAuth purchase flow in separate `/poc/*` routes so
we can validate the sandbox end to end before connecting it to Project BOM.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from source.Utils.authenticationService import verify_bearer_token
from source.Utils.security import verify_api_key
from source.service.ABCSupplyPOCService import (
    ABCSupplyPOCAmbiguousOrderError,
    ABCSupplyPOCAPIError,
    ABCSupplyPOCAuthRequiredError,
    ABCSupplyPOCConfigError,
    ABCSupplyPOCService,
    ABCSupplyPOCValidationError,
)

logger = logging.getLogger(__name__)

ABC_SUPPLY_POC_PUBLIC_API = APIRouter(tags=["ABC Supply Ordering POC"])
ABC_SUPPLY_POC_API = APIRouter(
    tags=["ABC Supply Ordering POC"],
    dependencies=[Depends(verify_api_key), Depends(verify_bearer_token)],
)


class TenantRequest(BaseModel):
    tenant_id: str = Field(min_length=1)


class DisconnectRequest(TenantRequest):
    pass


class ShipToSearchRequest(TenantRequest):
    page_number: int = Field(default=1, ge=1)
    items_per_page: int = Field(default=100, ge=1, le=1000)


class ShipToRequest(TenantRequest):
    ship_to_number: str = Field(min_length=1)


class BranchRequest(TenantRequest):
    branch_number: str = Field(min_length=1)


class ItemSearchRequest(TenantRequest):
    branch_number: str = Field(min_length=1)
    query: Optional[str] = None
    item_number: Optional[str] = None
    page_number: int = Field(default=1, ge=1)
    items_per_page: int = Field(default=20, ge=1, le=100)


class AvailabilityRequest(TenantRequest):
    branch_number: str = Field(min_length=1)
    item_numbers: List[str] = Field(min_length=1, max_length=1000)


class PriceRequest(TenantRequest):
    ship_to_number: str = Field(min_length=1)
    branch_number: str = Field(min_length=1)
    lines: List[Dict[str, Any]] = Field(min_length=1, max_length=50)
    purpose: str = "ordering"
    request_id: Optional[str] = None


class OrderDraftRequest(TenantRequest):
    draft: Dict[str, Any]


class PlaceOrderRequest(OrderDraftRequest):
    confirm: bool = False


class GetOrderRequest(TenantRequest):
    confirmation_number: str = Field(min_length=1)


class OrderHistoryRequest(TenantRequest):
    start_date: str = Field(min_length=10, max_length=10)
    end_date: str = Field(min_length=10, max_length=10)
    page_number: int = Field(default=1, ge=1)
    items_per_page: int = Field(default=20, ge=1, le=100)


def _safe_api_detail(exc: ABCSupplyPOCAPIError) -> Dict[str, Any]:
    """Return useful but bounded upstream diagnostics to authenticated POC UI."""
    detail: Dict[str, Any] = {
        "code": "ABC_UPSTREAM_ERROR",
        "message": "ABC Supply rejected or could not process the request.",
    }
    if exc.status_code:
        detail["upstreamStatus"] = exc.status_code

    payload = exc.payload
    if isinstance(payload, dict):
        for key in ("message", "error", "error_description", "errorDescription"):
            value = payload.get(key)
            if value:
                detail["upstreamMessage"] = str(value)[:500]
                break
    elif payload:
        detail["upstreamMessage"] = str(payload)[:500]
    return detail


def _handle_error(exc: Exception) -> None:
    if isinstance(exc, ABCSupplyPOCValidationError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "ORDER_NOT_READY", **exc.validation},
        ) from exc
    if isinstance(exc, ABCSupplyPOCAmbiguousOrderError):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ORDER_OUTCOME_UNKNOWN",
                "message": str(exc),
                "action": "Check ABC order history before attempting another submission.",
            },
        ) from exc
    if isinstance(exc, ABCSupplyPOCAuthRequiredError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "ABC_RECONNECT_REQUIRED",
                "message": str(exc),
                "reconnectRequired": True,
            },
        ) from exc
    if isinstance(exc, (ABCSupplyPOCConfigError, ValueError)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if isinstance(exc, ABCSupplyPOCAPIError):
        logger.warning("[ABC-POC-API] ABC upstream request failed: %s", exc)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=_safe_api_detail(exc)) from exc

    logger.exception("[ABC-POC-API] Unexpected error")
    raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal Server Error") from exc


def _redirect_to_frontend(result: str) -> RedirectResponse:
    service = ABCSupplyPOCService()
    response = RedirectResponse(
        url=service.frontend_return_url(result),
        status_code=status.HTTP_303_SEE_OTHER,
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@ABC_SUPPLY_POC_PUBLIC_API.get("/extsvc/api/v1/abc-supply/poc/oauth/callback")
def abc_supply_poc_oauth_callback(
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    error_description: Optional[str] = None,
):
    """ABC browser callback. Never returns tokens or provider details to the UI."""
    if error:
        logger.info("[ABC-POC] OAuth denied error=%s description=%s", error, error_description)
        return _redirect_to_frontend("denied")
    if not code or not state:
        return _redirect_to_frontend("incomplete")

    try:
        ABCSupplyPOCService().handle_oauth_callback(code=code, state=state)
        return _redirect_to_frontend("success")
    except ValueError:
        logger.warning("[ABC-POC] OAuth callback rejected invalid/expired state")
        return _redirect_to_frontend("invalid_state")
    except ABCSupplyPOCAuthRequiredError:
        logger.warning("[ABC-POC] OAuth callback token exchange rejected")
        return _redirect_to_frontend("failed")
    except Exception:
        logger.exception("[ABC-POC] OAuth callback failed")
        return _redirect_to_frontend("failed")


@ABC_SUPPLY_POC_API.post("/extsvc/api/v1/abc-supply/poc/oauth/start")
def start_oauth(request: TenantRequest):
    try:
        return ABCSupplyPOCService().start_oauth(request.tenant_id)
    except Exception as exc:
        _handle_error(exc)


@ABC_SUPPLY_POC_API.post("/extsvc/api/v1/abc-supply/poc/status")
def poc_status(request: TenantRequest):
    try:
        return ABCSupplyPOCService().status(request.tenant_id)
    except Exception as exc:
        _handle_error(exc)


@ABC_SUPPLY_POC_API.post("/extsvc/api/v1/abc-supply/poc/disconnect")
def disconnect(request: DisconnectRequest):
    try:
        return ABCSupplyPOCService().disconnect(request.tenant_id)
    except Exception as exc:
        _handle_error(exc)


@ABC_SUPPLY_POC_API.post("/extsvc/api/v1/abc-supply/poc/accounts/ship-tos")
def search_ship_tos(request: ShipToSearchRequest):
    try:
        return ABCSupplyPOCService().search_ship_tos(
            request.tenant_id,
            page_number=request.page_number,
            items_per_page=request.items_per_page,
        )
    except Exception as exc:
        _handle_error(exc)


@ABC_SUPPLY_POC_API.post("/extsvc/api/v1/abc-supply/poc/accounts/ship-to")
def get_ship_to(request: ShipToRequest):
    try:
        return ABCSupplyPOCService().get_ship_to(request.tenant_id, request.ship_to_number)
    except Exception as exc:
        _handle_error(exc)


@ABC_SUPPLY_POC_API.post("/extsvc/api/v1/abc-supply/poc/branches/get")
def get_branch(request: BranchRequest):
    try:
        return ABCSupplyPOCService().get_branch(request.tenant_id, request.branch_number)
    except Exception as exc:
        _handle_error(exc)


@ABC_SUPPLY_POC_API.post("/extsvc/api/v1/abc-supply/poc/items/search")
def search_items(request: ItemSearchRequest):
    try:
        return ABCSupplyPOCService().search_items(
            request.tenant_id,
            query=request.query,
            item_number=request.item_number,
            branch_number=request.branch_number,
            page_number=request.page_number,
            items_per_page=request.items_per_page,
        )
    except Exception as exc:
        _handle_error(exc)


@ABC_SUPPLY_POC_API.post("/extsvc/api/v1/abc-supply/poc/items/availability")
def search_availability(request: AvailabilityRequest):
    try:
        return ABCSupplyPOCService().search_availability(
            request.tenant_id,
            item_numbers=request.item_numbers,
            branch_number=request.branch_number,
        )
    except Exception as exc:
        _handle_error(exc)


@ABC_SUPPLY_POC_API.post("/extsvc/api/v1/abc-supply/poc/prices")
def price_items(request: PriceRequest):
    try:
        return ABCSupplyPOCService().price_items(
            request.tenant_id,
            ship_to_number=request.ship_to_number,
            branch_number=request.branch_number,
            lines=request.lines,
            purpose=request.purpose,
            request_id=request.request_id,
        )
    except Exception as exc:
        _handle_error(exc)


@ABC_SUPPLY_POC_API.post("/extsvc/api/v1/abc-supply/poc/orders/validate")
def validate_order(request: OrderDraftRequest):
    try:
        return ABCSupplyPOCService().validate_order(request.tenant_id, request.draft)
    except Exception as exc:
        _handle_error(exc)


@ABC_SUPPLY_POC_API.post("/extsvc/api/v1/abc-supply/poc/orders/place")
def place_order(request: PlaceOrderRequest):
    try:
        return ABCSupplyPOCService().place_order(
            request.tenant_id,
            draft=request.draft,
            confirm=request.confirm,
        )
    except Exception as exc:
        _handle_error(exc)


@ABC_SUPPLY_POC_API.post("/extsvc/api/v1/abc-supply/poc/orders/get")
def get_order(request: GetOrderRequest):
    try:
        return ABCSupplyPOCService().get_order(
            request.tenant_id,
            confirmation_number=request.confirmation_number,
        )
    except Exception as exc:
        _handle_error(exc)


@ABC_SUPPLY_POC_API.post("/extsvc/api/v1/abc-supply/poc/orders/history")
def order_history(request: OrderHistoryRequest):
    try:
        return ABCSupplyPOCService().order_history(
            request.tenant_id,
            start_date=request.start_date,
            end_date=request.end_date,
            page_number=request.page_number,
            items_per_page=request.items_per_page,
        )
    except Exception as exc:
        _handle_error(exc)
