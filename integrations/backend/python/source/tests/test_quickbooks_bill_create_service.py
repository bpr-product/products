from unittest.mock import MagicMock, patch

from source.Utils import constants as const
from source.Utils.webhook import _process_qbo_webhook
from source.quickbooks.QuickBooksBillCreateService import QuickBooksBillCreateService


def _make_service():
    svc = QuickBooksBillCreateService()
    svc.qbo_repo = MagicMock()
    svc.qbo_service = MagicMock()
    svc.receipt_repo = MagicMock()
    svc.receipt_map_repo = MagicMock()
    svc.vendor_map_repo = MagicMock()
    svc.bill_exporter = MagicMock()
    return svc


def test_create_bill_validation_tenant_id_required():
    svc = _make_service()

    out = svc.create_bill(
        tenant_id="",
        service_id="6",
        receipt_external_map_id=101,
        vendor_external_map_id=202,
    )

    assert out["ok"] is False
    assert "tenant_id is required" in out["message"]


def test_create_bill_receipt_mapping_not_found():
    svc = _make_service()
    svc.receipt_map_repo.get_by_mapping_id.return_value = None

    out = svc.create_bill(
        tenant_id="tn1",
        service_id="6",
        receipt_external_map_id=101,
        vendor_external_map_id=202,
    )

    assert out["ok"] is False
    assert "Receipt external map not found" in out["message"]


def test_create_bill_vendor_mapping_mismatch():
    svc = _make_service()
    svc.receipt_map_repo.get_by_mapping_id.return_value = {
        "id": 101,
        "receipt_id": 501,
        "service_id": 6,
        "sync_status": "PENDING_PUSH",
    }
    svc.receipt_repo.get_current_receipt_by_id.return_value = {
        "id": 501,
        "vendor_id": 20,
    }
    svc.vendor_map_repo.get_by_mapping_id.return_value = {
        "id": 202,
        "service_id": 6,
        "vendor_id": 99,
    }

    out = svc.create_bill(
        tenant_id="tn1",
        service_id="6",
        receipt_external_map_id=101,
        vendor_external_map_id=202,
    )

    assert out["ok"] is False
    assert "does not belong to this bill's vendor" in out["message"]


def test_create_bill_builds_payload_and_exports_single_bill():
    svc = _make_service()
    svc.qbo_repo.getServiceIdByName.return_value = "6"
    svc.receipt_map_repo.get_by_mapping_id.return_value = {
        "id": 101,
        "receipt_id": 501,
        "service_id": 6,
        "sync_status": "PENDING_PUSH",
    }
    svc.receipt_repo.get_current_receipt_by_id.return_value = {
        "id": 501,
        "vendor_id": 20,
    }
    svc.vendor_map_repo.get_by_mapping_id.return_value = {
        "id": 202,
        "service_id": 6,
        "vendor_id": 20,
        "external_vendor_id": "V-1",
        "sync_status": "SYNCED",
    }
    svc.qbo_repo.getAdditionalInfo.return_value = {
        const.KEY_STATUS: "connected",
        const.KEY_REALM_ID: "R1",
        const.KEY_ENV: "sandbox",
        const.KEY_REFRESH_TOKEN: "RT",
    }
    svc.qbo_service.get_quickbooks_config.return_value = {
        const.KEY_CLIENT_ID: "CID",
        const.KEY_CLIENT_SECRET: "SECRET",
    }
    svc.bill_exporter.refresh_access_token.return_value = "AT"
    svc.bill_exporter.get_qbo_api_base.return_value = "https://sandbox-quickbooks.api.intuit.com"
    svc.bill_exporter._build_qbo_bill_payload.return_value = {"DocNumber": "B-1"}
    svc._export_single_bill = MagicMock(return_value={"ok": True, "createdInQbo": 1})

    out = svc.create_bill(
        tenant_id="tn1",
        service_id=None,
        receipt_external_map_id=101,
        vendor_external_map_id=202,
    )

    assert out["ok"] is True
    svc.bill_exporter._build_qbo_bill_payload.assert_called_once()
    svc._export_single_bill.assert_called_once()


def test_webhook_process_imports_bills_by_ids():
    changes = [
        {"name": "Bill", "id": "9001", "operation": "Create"},
        {"name": "Customer", "id": "C1", "operation": "Create"},
    ]

    with patch("source.quickbooks.QuickBooksBillImportService.QuickBooksBillImportService") as bill_cls, \
         patch("source.quickbooks.QuickBooksCustomerImportService.QuickBooksCustomerImportService") as customer_cls:
        bill_importer = bill_cls.return_value
        customer_importer = customer_cls.return_value

        _process_qbo_webhook("tn1", "6", changes)

        bill_importer.import_bills_by_ids.assert_called_once_with(
            tenant_id="tn1",
            service_id="6",
            bill_ids=["9001"],
        )
        customer_importer.import_customers_by_ids.assert_called_once_with(
            tenant_id="tn1",
            service_id="6",
            customer_ids=["C1"],
        )


def test_webhook_process_imports_bill_updates_by_ids():
    changes = [
        {"name": "Bill", "id": "9002", "operation": "Update"},
    ]

    with patch("source.quickbooks.QuickBooksBillImportService.QuickBooksBillImportService") as bill_cls:
        bill_importer = bill_cls.return_value

        _process_qbo_webhook("tn1", "6", changes)

        bill_importer.import_bills_by_ids.assert_called_once_with(
            tenant_id="tn1",
            service_id="6",
            bill_ids=["9002"],
        )
