"""PostgreSQL + FastAPI integration tests for Phase 6B Reporting & Streaming CSV Export.

Requires an isolated PostgreSQL test database (`TEST_DATABASE_URL`, `ENVIRONMENT=integration-test`,
`JWT_SECRET_KEY`), installed backend dependencies (`pip install -e .[dev]`), and migrated schema.
Automatically skipped when `TEST_DATABASE_URL` or `JWT_SECRET_KEY` is absent (never falls back to `DATABASE_URL`).
"""
from __future__ import annotations

import csv
import io
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from tests._db_guard import (
    PG_INTEGRATION_SKIP_REASON,
    can_run_pg_integration_tests,
    cleanup_test_workspaces_and_users,
    require_isolated_test_session_factory,
)

pytestmark = pytest.mark.skipif(
    not can_run_pg_integration_tests(require_jwt=True, require_fastapi=True),
    reason=PG_INTEGRATION_SKIP_REASON,
)


def _register_workspace(client, email_prefix: str, ws_name: str):
    resp = client.post(
        "/api/v1/auth/register",
        json={
            "email": f"{email_prefix}-{uuid.uuid4().hex[:6]}@example.com",
            "full_name": "Reporting Tester",
            "password": "StrongPassword123!",
            "workspace_name": ws_name,
        },
    )
    assert resp.status_code == 201
    payload = resp.json()
    ws_id = uuid.UUID(payload["workspaces"][0]["workspace_id"])
    user_id = uuid.UUID(payload["user"]["id"])
    headers = {
        "Authorization": f"Bearer {payload['access_token']}",
        "X-Workspace-ID": str(ws_id),
    }
    return ws_id, user_id, headers


def _create_member_with_role(db, workspace_id: uuid.UUID, role) -> tuple[uuid.UUID, dict[str, str]]:
    from app.core.security import create_access_token, hash_password
    from app.models.reconciliation import User, WorkspaceMembership

    user = User(
        email=f"member-{role.value}-{uuid.uuid4().hex[:6]}@example.com",
        password_hash=hash_password("StrongPassword123!"),
        full_name=f"{role.value.title()} User",
        is_active=True,
    )
    db.add(user)
    db.flush()
    db.add(
        WorkspaceMembership(
            workspace_id=workspace_id,
            user_id=user.id,
            role=role,
        )
    )
    db.commit()
    token = create_access_token(str(user.id))
    return user.id, {
        "Authorization": f"Bearer {token}",
        "X-Workspace-ID": str(workspace_id),
    }


def test_reports_summary_and_streaming_csv_full_lifecycle_security_and_multi_currency() -> None:
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models.reconciliation import (
        BankLine,
        BankLineStatus,
        ImportSourceType,
        ImportStatus,
        LedgerEntry,
        LedgerPaymentStatus,
        Match,
        MatchStage,
        MatchStatus,
        Statement,
        TransactionDirection,
        WorkspaceRole,
    )

    SessionLocal = require_isolated_test_session_factory()
    client = TestClient(app)
    ws_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        ws_a_id, user_a_id, headers_a = _register_workspace(client, "p6b-a", "Workspace A")
        ws_ids.append(ws_a_id)
        user_ids.append(user_a_id)
        ws_b_id, user_b_id, headers_b = _register_workspace(client, "p6b-b", "Workspace B")
        ws_ids.append(ws_b_id)
        user_ids.append(user_b_id)

        # 1. Empty workspace returns exact zero summary and header-only CSV
        empty_summary = client.get("/api/v1/reports/summary", headers=headers_a)
        assert empty_summary.status_code == 200
        es = empty_summary.json()
        assert es["total_bank_transactions"] == 0
        assert es["matched_transactions"] == 0
        assert es["reconciliation_rate_pct"] == "0.00"
        assert es["currency_breakdown"] == []

        empty_csv = client.get("/api/v1/reports/export.csv", headers=headers_a)
        assert empty_csv.status_code == 200
        assert empty_csv.headers["content-type"].startswith("text/csv; charset=utf-8")
        assert empty_csv.headers["cache-control"] == "no-store"
        assert empty_csv.headers["x-content-type-options"] == "nosniff"
        assert "reconcileiq-report-full-all_dates.csv" in empty_csv.headers["content-disposition"]
        empty_rows = list(csv.reader(io.StringIO(empty_csv.text)))
        assert len(empty_rows) == 1

        with SessionLocal() as db:
            viewer_id, viewer_headers = _create_member_with_role(db, ws_a_id, WorkspaceRole.VIEWER)
            reviewer_id, reviewer_headers = _create_member_with_role(db, ws_a_id, WorkspaceRole.REVIEWER)
            accountant_id, accountant_headers = _create_member_with_role(db, ws_a_id, WorkspaceRole.ACCOUNTANT)
            user_ids.extend([viewer_id, reviewer_id, accountant_id])

            bank_stmt = Statement(
                workspace_id=ws_a_id,
                uploaded_by=user_a_id,
                source_type=ImportSourceType.BANK_STATEMENT,
                filename="bank_oct.csv",
                file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
                file_size_bytes=512,
                column_mapping={},
                row_count=5,
                status=ImportStatus.COMPLETED,
            )
            ledger_stmt = Statement(
                workspace_id=ws_a_id,
                uploaded_by=user_a_id,
                source_type=ImportSourceType.LEDGER,
                filename="ledger_oct.csv",
                file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
                file_size_bytes=512,
                column_mapping={},
                row_count=4,
                status=ImportStatus.COMPLETED,
            )
            ws_b_stmt = Statement(
                workspace_id=ws_b_id,
                uploaded_by=user_b_id,
                source_type=ImportSourceType.BANK_STATEMENT,
                filename="ws_b.csv",
                file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
                file_size_bytes=128,
                column_mapping={},
                row_count=1,
                status=ImportStatus.COMPLETED,
            )
            db.add_all([bank_stmt, ledger_stmt, ws_b_stmt])
            db.flush()

            # Bank lines in Workspace A covering USD, EUR, UNKNOWN, negative amounts, and formula injection
            b1 = BankLine(
                workspace_id=ws_a_id,
                statement_id=bank_stmt.id,
                account_identifier="=ACCT_USD",
                external_tx_id="EXT-1",
                tx_date=date(2026, 10, 1),
                description_raw="=CMD|' /C calc'!A0",
                description_normalized="cmd",
                amount=Decimal("-420.00"),
                raw_amount_str="-420.00",
                direction=TransactionDirection.DEBIT,
                reference_number="REF-1",
                source_row_number=1,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex,
                source_row={"currency": "USD"},
                reconciliation_status=BankLineStatus.CONFIRMED,
            )
            b2 = BankLine(
                workspace_id=ws_a_id,
                statement_id=bank_stmt.id,
                account_identifier="CHK-EUR",
                external_tx_id="EXT-2",
                tx_date=date(2026, 10, 5),
                description_raw="  +HYPERLINK(\"http://evil\",\"x\") Café Müller",
                description_normalized="hyperlink",
                amount=Decimal("850.50"),
                raw_amount_str="850.50",
                direction=TransactionDirection.CREDIT,
                reference_number="REF-2",
                source_row_number=2,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex,
                source_row={"ccy": "eur"},
                reconciliation_status=BankLineStatus.AUTO_MATCHED,
            )
            b3 = BankLine(
                workspace_id=ws_a_id,
                statement_id=bank_stmt.id,
                account_identifier="CHK-USD",
                external_tx_id="EXT-3",
                tx_date=date(2026, 10, 10),
                description_raw="@SUM(1+1)",
                description_normalized="sum",
                amount=Decimal("200.00"),
                raw_amount_str="200.00",
                direction=TransactionDirection.CREDIT,
                reference_number="REF-3",
                source_row_number=3,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex,
                source_row={},  # falls back to workspace USD
                reconciliation_status=BankLineStatus.AI_SUGGESTED,
            )
            b4 = BankLine(
                workspace_id=ws_a_id,
                statement_id=bank_stmt.id,
                account_identifier="CHK-UNK",
                external_tx_id="EXT-4",
                tx_date=date(2026, 10, 15),
                description_raw="\t=UNKNOWN_CCY_TX",
                description_normalized="unknown",
                amount=Decimal("-75.25"),
                raw_amount_str="-75.25",
                direction=TransactionDirection.DEBIT,
                reference_number="REF-4",
                source_row_number=4,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex,
                source_row={"currency": "ZZZ"},  # UNKNOWN
                reconciliation_status=BankLineStatus.UNMATCHED,
            )
            b5_out_of_range = BankLine(
                workspace_id=ws_a_id,
                statement_id=bank_stmt.id,
                account_identifier="CHK-USD",
                external_tx_id="EXT-5",
                tx_date=date(2026, 11, 2),
                description_raw="November Charge",
                description_normalized="november",
                amount=Decimal("-30.00"),
                raw_amount_str="-30.00",
                direction=TransactionDirection.DEBIT,
                reference_number="REF-5",
                source_row_number=5,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex,
                source_row={"currency": "USD"},
                reconciliation_status=BankLineStatus.NEEDS_REVIEW,
            )
            # Workspace B isolated row
            b_other = BankLine(
                workspace_id=ws_b_id,
                statement_id=ws_b_stmt.id,
                account_identifier="WSB",
                external_tx_id="B-1",
                tx_date=date(2026, 10, 3),
                description_raw="Secret Workspace B Tx",
                description_normalized="secret",
                amount=Decimal("9999.00"),
                raw_amount_str="9999.00",
                direction=TransactionDirection.CREDIT,
                reference_number="B-REF",
                source_row_number=1,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex,
                source_row={"currency": "USD"},
                reconciliation_status=BankLineStatus.UNMATCHED,
            )

            l1 = LedgerEntry(
                workspace_id=ws_a_id,
                statement_id=ledger_stmt.id,
                account_identifier="AP-USD",
                entry_identifier="LED-1",
                invoice_reference="INV-1",
                counterparty_name="-EVIL_VENDOR",
                counterparty_normalized="evil vendor",
                tx_date=date(2026, 10, 1),
                amount=Decimal("-400.00"),
                raw_amount_str="-400.00",
                direction=TransactionDirection.DEBIT,
                payment_status=LedgerPaymentStatus.PARTIAL,
                source_row_number=1,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex,
                source_row={"currency": "USD"},
                is_reconciled=True,
            )
            l2 = LedgerEntry(
                workspace_id=ws_a_id,
                statement_id=ledger_stmt.id,
                account_identifier="AR-EUR",
                entry_identifier="LED-2",
                invoice_reference="INV-2",
                counterparty_name="Berlin GmbH",
                counterparty_normalized="berlin",
                tx_date=date(2026, 10, 5),
                amount=Decimal("850.50"),
                raw_amount_str="850.50",
                direction=TransactionDirection.CREDIT,
                payment_status=LedgerPaymentStatus.PAID,
                source_row_number=2,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex,
                source_row={"currency": "EUR"},
                is_reconciled=True,
            )
            l3 = LedgerEntry(
                workspace_id=ws_a_id,
                statement_id=ledger_stmt.id,
                account_identifier="AR-USD",
                entry_identifier="LED-3",
                invoice_reference="INV-3",
                counterparty_name="Acme Co",
                counterparty_normalized="acme",
                tx_date=date(2026, 10, 10),
                amount=Decimal("200.00"),
                raw_amount_str="200.00",
                direction=TransactionDirection.CREDIT,
                payment_status=LedgerPaymentStatus.OPEN,
                source_row_number=3,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex,
                source_row={"currency": "USD"},
                is_reconciled=False,
            )
            db.add_all([b1, b2, b3, b4, b5_out_of_range, b_other, l1, l2, l3])
            db.flush()

            # Historical rejected match on b1 must NOT duplicate CSV row or inflate active counts
            m_hist = Match(
                workspace_id=ws_a_id,
                bank_line_id=b1.id,
                ledger_entry_id=l3.id,
                match_stage=MatchStage.STAGE_3_FUZZY,
                status=MatchStatus.REJECTED,
                confidence_score=Decimal("71.00"),
                evidence={},
                decision_reason="Wrong invoice",
                reviewed_by=user_a_id,
                reviewed_at=datetime(2026, 10, 2, tzinfo=timezone.utc),
            )
            m1 = Match(
                workspace_id=ws_a_id,
                bank_line_id=b1.id,
                ledger_entry_id=l1.id,
                match_stage=MatchStage.MANUAL,
                status=MatchStatus.CONFIRMED,
                confidence_score=Decimal("100.00"),
                evidence={},
                decision_reason="=OverrideReason",
                reviewed_by=user_a_id,
                reviewed_at=datetime(2026, 10, 3, tzinfo=timezone.utc),
            )
            m2 = Match(
                workspace_id=ws_a_id,
                bank_line_id=b2.id,
                ledger_entry_id=l2.id,
                match_stage=MatchStage.STAGE_1_EXACT,
                status=MatchStatus.AUTO_MATCHED,
                confidence_score=Decimal("100.00"),
                evidence={},
            )
            m3 = Match(
                workspace_id=ws_a_id,
                bank_line_id=b3.id,
                ledger_entry_id=l3.id,
                match_stage=MatchStage.STAGE_4_AI,
                status=MatchStatus.AI_SUGGESTED,
                confidence_score=Decimal("88.00"),
                evidence={},
            )
            m4 = Match(
                workspace_id=ws_a_id,
                bank_line_id=b4.id,
                ledger_entry_id=None,
                match_stage=MatchStage.STAGE_1_EXACT,
                status=MatchStatus.UNMATCHED,
                confidence_score=Decimal("0.00"),
                evidence={},
            )
            m4_hist_1 = Match(
                workspace_id=ws_a_id,
                bank_line_id=b4.id,
                ledger_entry_id=l1.id,
                match_stage=MatchStage.STAGE_3_FUZZY,
                status=MatchStatus.REJECTED,
                confidence_score=Decimal("64.00"),
                evidence={},
                decision_reason="Rejected candidate 1",
                reviewed_by=user_a_id,
                reviewed_at=datetime(2026, 10, 16, tzinfo=timezone.utc),
            )
            m4_hist_2 = Match(
                workspace_id=ws_a_id,
                bank_line_id=b4.id,
                ledger_entry_id=l3.id,
                match_stage=MatchStage.STAGE_4_AI,
                status=MatchStatus.REJECTED,
                confidence_score=Decimal("68.00"),
                evidence={},
                decision_reason="Rejected candidate 2",
                reviewed_by=user_a_id,
                reviewed_at=datetime(2026, 10, 17, tzinfo=timezone.utc),
            )
            db.add_all([m_hist, m1, m2, m3, m4, m4_hist_1, m4_hist_2])
            db.commit()

        # 2. RBAC & Auth checks
        assert client.get("/api/v1/reports/summary").status_code == 401
        assert client.get("/api/v1/reports/export.csv").status_code == 401
        # Cross-workspace denial
        assert (
            client.get(
                "/api/v1/reports/summary",
                headers={"Authorization": headers_a["Authorization"], "X-Workspace-ID": str(ws_b_id)},
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/reports/export.csv",
                headers={"Authorization": headers_a["Authorization"], "X-Workspace-ID": str(ws_b_id)},
            ).status_code
            == 403
        )
        # Viewer allowed summary, denied CSV export (403)
        assert client.get("/api/v1/reports/summary", headers=viewer_headers).status_code == 200
        assert client.get("/api/v1/reports/export.csv", headers=viewer_headers).status_code == 403
        # Reviewer & Accountant allowed CSV export
        assert client.get("/api/v1/reports/export.csv?scope=matched", headers=reviewer_headers).status_code == 200
        assert client.get("/api/v1/reports/export.csv?scope=matched", headers=accountant_headers).status_code == 200

        # 3. Date validation errors -> 422
        assert (
            client.get(
                "/api/v1/reports/summary?date_from=2026-10-31&date_to=2026-10-01",
                headers=headers_a,
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/v1/reports/export.csv?date_from=bad-date",
                headers=headers_a,
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/v1/reports/export.csv?scope=invalid",
                headers=headers_a,
            ).status_code
            == 422
        )

        # 4. Date-filtered summary verification (October only excludes Nov 2 row)
        oct_summary = client.get(
            "/api/v1/reports/summary?date_from=2026-10-01&date_to=2026-10-31",
            headers=headers_a,
        )
        assert oct_summary.status_code == 200
        s = oct_summary.json()
        assert s["total_bank_transactions"] == 4
        assert s["matched_transactions"] == 2
        assert s["needs_review_transactions"] == 1
        assert s["unmatched_transactions"] == 1
        assert s["reconciliation_rate_pct"] == "50.00"
        assert s["stage_breakdown"] == {
            "stage_1_exact": 1,
            "stage_2_amount_date": 0,
            "stage_3_fuzzy": 0,
            "stage_4_ai": 0,
            "manual": 1,
        }
        assert s["match_record_counts"]["active_total"] == 2
        assert s["match_record_counts"]["historical_rejected"] == 3
        assert s["currencies_detected"] == ["EUR", "USD", "UNKNOWN"]
        assert s["has_multiple_currencies"] is True
        assert s["has_unknown_currency"] is True

        by_ccy = {item["currency"]: item for item in s["currency_breakdown"]}
        assert by_ccy["USD"]["bank_inflows"] == "200.00"
        assert by_ccy["USD"]["bank_outflows"] == "-420.00"
        assert by_ccy["USD"]["bank_net_amount"] == "-220.00"
        assert by_ccy["EUR"]["bank_net_amount"] == "850.50"
        assert by_ccy["UNKNOWN"]["bank_net_amount"] == "-75.25"

        # 5. CSV export scopes + deduplication + sanitization + negative numbers + UTF-8
        csv_oct = client.get(
            "/api/v1/reports/export.csv?scope=full&date_from=2026-10-01&date_to=2026-10-31",
            headers=headers_a,
        )
        assert csv_oct.status_code == 200
        rows = list(csv.reader(io.StringIO(csv_oct.text)))
        assert len(rows) == 5  # 1 header + 4 Oct bank lines (b1 not duplicated by rejected history; Workspace B excluded)
        col = {name: idx for idx, name in enumerate(rows[0])}
        assert rows[1][col["bank_account_identifier"]] == "'=ACCT_USD"
        assert rows[1][col["bank_description_raw"]] == "'=CMD|' /C calc'!A0"
        assert rows[1][col["decision_reason"]] == "'=OverrideReason"
        assert rows[1][col["ledger_counterparty_name"]] == "'-EVIL_VENDOR"
        assert rows[1][col["bank_amount"]] == "-420.00"
        assert rows[1][col["ledger_amount"]] == "-400.00"
        assert rows[1][col["amount_delta_bank_minus_ledger"]] == "-20.00"
        assert "Café Müller" in rows[2][col["bank_description_raw"]]
        assert rows[2][col["bank_description_raw"]].startswith("'")

        # Scope partitions
        assert len(list(csv.reader(io.StringIO(client.get("/api/v1/reports/export.csv?scope=matched", headers=headers_a).text)))) == 3
        assert len(list(csv.reader(io.StringIO(client.get("/api/v1/reports/export.csv?scope=review", headers=headers_a).text)))) == 3
        assert len(list(csv.reader(io.StringIO(client.get("/api/v1/reports/export.csv?scope=unmatched", headers=headers_a).text)))) == 2
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)


def test_reports_large_dataset_over_500_rows_no_truncation() -> None:
    from fastapi.testclient import TestClient

    from app.main import app
    from app.models.reconciliation import (
        BankLine,
        BankLineStatus,
        ImportSourceType,
        ImportStatus,
        Statement,
        TransactionDirection,
    )

    SessionLocal = require_isolated_test_session_factory()
    client = TestClient(app)
    ws_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        ws_id, user_id, headers = _register_workspace(client, "p6b-large", "Large Dataset WS")
        ws_ids.append(ws_id)
        user_ids.append(user_id)

        with SessionLocal() as db:
            stmt = Statement(
                workspace_id=ws_id,
                uploaded_by=user_id,
                source_type=ImportSourceType.BANK_STATEMENT,
                filename="large.csv",
                file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
                file_size_bytes=4096,
                column_mapping={},
                row_count=625,
                status=ImportStatus.COMPLETED,
            )
            db.add(stmt)
            db.flush()

            db.add_all(
                [
                    BankLine(
                        workspace_id=ws_id,
                        statement_id=stmt.id,
                        account_identifier="CHK-1",
                        external_tx_id=f"L-{idx}",
                        tx_date=date(2026, 10, 1),
                        description_raw=f"Tx {idx}",
                        description_normalized=f"tx {idx}",
                        amount=Decimal("10.00"),
                        raw_amount_str="10.00",
                        direction=TransactionDirection.CREDIT,
                        reference_number=f"R-{idx}",
                        source_row_number=idx + 1,
                        occurrence_index=1,
                        content_hash=uuid.uuid4().hex,
                        row_hash=uuid.uuid4().hex,
                        source_row={"currency": "USD"},
                        reconciliation_status=(
                            BankLineStatus.AUTO_MATCHED if idx < 400 else BankLineStatus.UNMATCHED
                        ),
                    )
                    for idx in range(625)
                ]
            )
            db.commit()

        summary_resp = client.get("/api/v1/reports/summary", headers=headers)
        assert summary_resp.status_code == 200
        assert summary_resp.json()["total_bank_transactions"] == 625
        assert summary_resp.json()["matched_transactions"] == 400

        csv_resp = client.get("/api/v1/reports/export.csv?scope=full", headers=headers)
        assert csv_resp.status_code == 200
        csv_rows = list(csv.reader(io.StringIO(csv_resp.text)))
        assert len(csv_rows) == 626  # 1 header + all 625 rows
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)
