"""PostgreSQL & FastAPI integration tests for Phase 6A Audit Trail Hardening & API.

Requires installed backend dependencies (`pip install -e .[dev]`), isolated PostgreSQL test DB
(`TEST_DATABASE_URL`, `ENVIRONMENT=integration-test`), `JWT_SECRET_KEY`, and Alembic migrations up to `20261126_0007`.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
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


class _RejectingGeminiClient:
    model_name = "gemini-4-hydrogen"

    def generate_disambiguation_json(self, request_payload: dict[str, object]) -> str:
        _ = request_payload
        return '{"bank_line_id": "wrong", "selected_candidate_id": "hallucinated-id"}'


def test_phase6a_audit_api_rbac_redaction_filters_pagination_and_actor_attribution() -> None:
    from fastapi.testclient import TestClient
    from sqlalchemy import delete

    from app.core.security import create_access_token, hash_password
    from app.main import app
    from app.models.reconciliation import (
        AuditEvent,
        BankLine,
        BankLineStatus,
        ImportSourceType,
        ImportStatus,
        LedgerEntry,
        Match,
        MatchStage,
        MatchStatus,
        Statement,
        TransactionDirection,
        User,
        WorkspaceMembership,
        WorkspaceRole,
    )
    from app.services.audit_service import record_audit_event
    from app.services.reconciliation_service import confirm_match

    SessionLocal = require_isolated_test_session_factory()
    client = TestClient(app)
    ws_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        # Unauthorized request must return 401
        unauth = client.get("/api/v1/audit-events")
        assert unauth.status_code == 401

        # Provision Workspace A (owner) and Workspace B (isolated tenant)
        reg_a = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"owner-a-{uuid.uuid4().hex[:6]}@example.com",
                "full_name": "Owner A",
                "password": "StrongPassword123!",
                "workspace_name": "Workspace A",
            },
        )
        assert reg_a.status_code == 201
        auth_a = reg_a.json()
        ws_a_id = uuid.UUID(auth_a["workspaces"][0]["workspace_id"])
        owner_a_id = uuid.UUID(auth_a["user"]["id"])
        ws_ids.append(ws_a_id)
        user_ids.append(owner_a_id)
        owner_a_headers = {
            "Authorization": f"Bearer {auth_a['access_token']}",
            "X-Workspace-ID": str(ws_a_id),
        }

        reg_b = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"owner-b-{uuid.uuid4().hex[:6]}@example.com",
                "full_name": "Owner B",
                "password": "StrongPassword123!",
                "workspace_name": "Workspace B",
            },
        )
        assert reg_b.status_code == 201
        auth_b = reg_b.json()
        ws_b_id = uuid.UUID(auth_b["workspaces"][0]["workspace_id"])
        owner_b_id = uuid.UUID(auth_b["user"]["id"])
        ws_ids.append(ws_b_id)
        user_ids.append(owner_b_id)
        owner_b_headers = {
            "Authorization": f"Bearer {auth_b['access_token']}",
            "X-Workspace-ID": str(ws_b_id),
        }

        # Owner B attempting to read Workspace A audit events receives 403
        cross_ws = client.get(
            "/api/v1/audit-events",
            headers={
                "Authorization": f"Bearer {auth_b['access_token']}",
                "X-Workspace-ID": str(ws_a_id),
            },
        )
        assert cross_ws.status_code == 403

        # Create Accountant, Reviewer, Viewer, and a transient Reviewer (to be deleted later)
        with SessionLocal() as db:
            accountant = User(
                email=f"acc-{uuid.uuid4().hex[:6]}@example.com",
                password_hash=hash_password("StrongPassword123!"),
                full_name="Accountant A",
                is_active=True,
            )
            reviewer = User(
                email=f"rev-{uuid.uuid4().hex[:6]}@example.com",
                password_hash=hash_password("StrongPassword123!"),
                full_name="Reviewer A",
                is_active=True,
            )
            viewer = User(
                email=f"view-{uuid.uuid4().hex[:6]}@example.com",
                password_hash=hash_password("StrongPassword123!"),
                full_name="Viewer A",
                is_active=True,
            )
            deleted_reviewer = User(
                email=f"temp-rev-{uuid.uuid4().hex[:6]}@example.com",
                password_hash=hash_password("StrongPassword123!"),
                full_name="Temp Reviewer",
                is_active=True,
            )
            db.add_all([accountant, reviewer, viewer, deleted_reviewer])
            db.flush()
            user_ids.extend([accountant.id, reviewer.id, viewer.id, deleted_reviewer.id])

            db.add_all(
                [
                    WorkspaceMembership(
                        workspace_id=ws_a_id, user_id=accountant.id, role=WorkspaceRole.ACCOUNTANT
                    ),
                    WorkspaceMembership(
                        workspace_id=ws_a_id, user_id=reviewer.id, role=WorkspaceRole.REVIEWER
                    ),
                    WorkspaceMembership(
                        workspace_id=ws_a_id, user_id=viewer.id, role=WorkspaceRole.VIEWER
                    ),
                    WorkspaceMembership(
                        workspace_id=ws_a_id, user_id=deleted_reviewer.id, role=WorkspaceRole.REVIEWER
                    ),
                ]
            )

            stmt_bank = Statement(
                workspace_id=ws_a_id,
                uploaded_by=owner_a_id,
                source_type=ImportSourceType.BANK_STATEMENT,
                filename="bank.csv",
                file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
                file_size_bytes=120,
                column_mapping={},
                row_count=1,
                status=ImportStatus.COMPLETED,
            )
            stmt_ledger = Statement(
                workspace_id=ws_a_id,
                uploaded_by=owner_a_id,
                source_type=ImportSourceType.LEDGER,
                filename="ledger.csv",
                file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
                file_size_bytes=120,
                column_mapping={},
                row_count=1,
                status=ImportStatus.COMPLETED,
            )
            db.add_all([stmt_bank, stmt_ledger])
            db.flush()

            bank_line = BankLine(
                workspace_id=ws_a_id,
                statement_id=stmt_bank.id,
                tx_date=datetime(2026, 11, 20, tzinfo=timezone.utc).date(),
                description_raw="AWS CLOUD",
                description_normalized="aws cloud",
                amount=Decimal("-100.00"),
                raw_amount_str="-100.00",
                direction=TransactionDirection.DEBIT,
                source_row_number=1,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                source_row={"raw": "should-not-leak"},
                reconciliation_status=BankLineStatus.NEEDS_REVIEW,
            )
            ledger_entry = LedgerEntry(
                workspace_id=ws_a_id,
                statement_id=stmt_ledger.id,
                entry_identifier="LED-1",
                counterparty_name="AWS",
                counterparty_normalized="aws",
                tx_date=datetime(2026, 11, 20, tzinfo=timezone.utc).date(),
                amount=Decimal("-100.00"),
                raw_amount_str="-100.00",
                direction=TransactionDirection.DEBIT,
                source_row_number=1,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                source_row={"raw": "should-not-leak"},
            )
            db.add_all([bank_line, ledger_entry])
            db.flush()

            match_row = Match(
                workspace_id=ws_a_id,
                bank_line_id=bank_line.id,
                ledger_entry_id=ledger_entry.id,
                match_stage=MatchStage.STAGE_2_AMOUNT_DATE,
                status=MatchStatus.NEEDS_REVIEW,
                confidence_score=Decimal("88.00"),
                evidence={},
            )
            db.add(match_row)
            db.flush()

            # System event (actor_user_id=None) + sensitive key test
            sys_event_id = uuid.uuid4()
            ts_tie = datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc)
            db.add(
                AuditEvent(
                    id=sys_event_id,
                    workspace_id=ws_a_id,
                    actor_user_id=None,
                    actor_type="system",
                    entity_type="match",
                    entity_id=match_row.id,
                    action="match.auto_matched",
                    previous_value={"bank_status": "unmatched"},
                    updated_value={"status": "auto_matched", "confidential_note": "alpha-secret"},
                    reason="System automated match note alpha-secret",
                    created_at=ts_tie,
                )
            )
            record_audit_event(
                db,
                workspace_id=ws_a_id,
                actor_user_id=None,
                entity_type="reconciliation_run",
                entity_id=uuid.uuid4(),
                action="reconciliation.ai_completed",
                previous_value=None,
                updated_value={
                    "status": "completed",
                    "password": "leaked-password",
                    "source_row": {"raw": "secret"},
                },
                reason="Sensitive Bearer eyJhbGciOiJIUzI1NiJ9.token",
            )
            db.commit()

            # Confirm match as transient reviewer, then delete that user account
            confirm_match(
                db,
                workspace_id=ws_a_id,
                user_id=deleted_reviewer.id,
                match_id=match_row.id,
                reason="Confidential human confirmation note zebra-42",
            )
            deleted_reviewer_id = deleted_reviewer.id
            db.execute(delete(User).where(User.id == deleted_reviewer_id))
            db.commit()

            acc_headers = {
                "Authorization": f"Bearer {create_access_token(accountant.id)}",
                "X-Workspace-ID": str(ws_a_id),
            }
            rev_headers = {
                "Authorization": f"Bearer {create_access_token(reviewer.id)}",
                "X-Workspace-ID": str(ws_a_id),
            }
            view_headers = {
                "Authorization": f"Bearer {create_access_token(viewer.id)}",
                "X-Workspace-ID": str(ws_a_id),
            }

        # Owner / Accountant / Reviewer see full diffs; Viewer sees redacted payloads
        for role_headers in (owner_a_headers, acc_headers, rev_headers):
            resp = client.get("/api/v1/audit-events", headers=role_headers)
            assert resp.status_code == 200
            body = resp.json()
            assert body["total"] >= 4
            assert any(item["actor_status"] == "system" and item["actor_user_id"] is None for item in body["items"])
            assert any(item["actor_status"] == "deleted_user" and item["actor_user_id"] is None for item in body["items"])
            assert any(item["payload_redacted"] is False and item["updated_value"] is not None for item in body["items"])
            # Sensitive fields were excluded before storage
            for item in body["items"]:
                if item["action"] == "reconciliation.ai_completed":
                    assert "password" not in (item["updated_value"] or {})
                    assert "source_row" not in (item["updated_value"] or {})
                    assert "eyJhbGciOiJIUzI1NiJ9" not in (item["reason"] or "")

        viewer_resp = client.get("/api/v1/audit-events", headers=view_headers)
        assert viewer_resp.status_code == 200
        viewer_body = viewer_resp.json()
        assert viewer_body["total"] >= 4
        for item in viewer_body["items"]:
            assert item["payload_redacted"] is True
            assert item["previous_value"] is None
            assert item["updated_value"] is None
            assert item["reason"] is None

        # Viewer search oracle check: searching redacted reason text must return 0 items for viewer
        viewer_oracle = client.get("/api/v1/audit-events?q=zebra-42", headers=view_headers)
        assert viewer_oracle.status_code == 200
        assert viewer_oracle.json()["total"] == 0

        owner_search = client.get("/api/v1/audit-events?q=zebra-42", headers=owner_a_headers)
        assert owner_search.status_code == 200
        assert owner_search.json()["total"] == 1

        # Filters: entity_type, action, actor_user_id, date range, and pagination limits
        filtered = client.get(
            f"/api/v1/audit-events?entity_type=workspace&action=workspace.created&actor_user_id={owner_a_id}",
            headers=owner_a_headers,
        )
        assert filtered.status_code == 200
        assert filtered.json()["total"] == 1

        page1 = client.get("/api/v1/audit-events?limit=2&offset=0", headers=owner_a_headers).json()
        page2 = client.get("/api/v1/audit-events?limit=2&offset=2", headers=owner_a_headers).json()
        assert page1["total"] == page2["total"]
        assert len(page1["items"]) == 2
        assert not ({i["id"] for i in page1["items"]} & {i["id"] for i in page2["items"]})

        # Pagination boundaries & invalid date range -> 422
        assert client.get("/api/v1/audit-events?limit=0", headers=owner_a_headers).status_code == 422
        assert client.get("/api/v1/audit-events?limit=201", headers=owner_a_headers).status_code == 422
        assert client.get("/api/v1/audit-events?offset=-1", headers=owner_a_headers).status_code == 422
        assert (
            client.get(
                "/api/v1/audit-events?date_from=2026-11-28&date_to=2026-11-20",
                headers=owner_a_headers,
            ).status_code
            == 422
        )

        # Workspace B cannot see Workspace A's events
        ws_b_resp = client.get("/api/v1/audit-events", headers=owner_b_headers).json()
        assert all(item["workspace_id"] == str(ws_b_id) for item in ws_b_resp["items"])
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)


def test_phase6a_postgresql_immutability_trigger_and_workspace_cascade_delete() -> None:
    from sqlalchemy import delete, select, text
    from sqlalchemy.exc import DBAPIError

    from app.core.security import hash_password
    from app.models.reconciliation import (
        AuditEvent,
        User,
        Workspace,
        WorkspaceMembership,
        WorkspaceRole,
    )
    from app.services.audit_service import record_audit_event

    SessionLocal = require_isolated_test_session_factory()
    ws_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        with SessionLocal() as db:
            owner = User(
                email=f"trig-owner-{uuid.uuid4().hex[:6]}@example.com",
                password_hash=hash_password("StrongPassword123!"),
                full_name="Trigger Owner",
                is_active=True,
            )
            ws = Workspace(name="Trigger WS", business_name="Trigger Biz")
            db.add_all([owner, ws])
            db.flush()
            db.add(WorkspaceMembership(workspace_id=ws.id, user_id=owner.id, role=WorkspaceRole.OWNER))
            ev = record_audit_event(
                db,
                workspace_id=ws.id,
                actor_user_id=owner.id,
                entity_type="workspace",
                entity_id=ws.id,
                action="workspace.created",
                updated_value={"name": "Trigger WS"},
                reason="Initial trigger test",
            )
            db.commit()
            ev_id = ev.id
            ws_id = ws.id
            owner_id = owner.id
            ws_ids.append(ws_id)
            user_ids.append(owner_id)

        # Direct UPDATE of audit_events must be rejected
        with SessionLocal() as db:
            with pytest.raises(DBAPIError):
                db.execute(
                    text("UPDATE audit_events SET reason = 'tampered' WHERE id = :id"),
                    {"id": ev_id},
                )
                db.commit()
            db.rollback()

        # Direct UPDATE clearing actor_user_id while user still exists must also be rejected
        with SessionLocal() as db:
            with pytest.raises(DBAPIError):
                db.execute(
                    text("UPDATE audit_events SET actor_user_id = NULL WHERE id = :id"),
                    {"id": ev_id},
                )
                db.commit()
            db.rollback()

        # Direct DELETE of audit_events while workspace exists must be rejected
        with SessionLocal() as db:
            with pytest.raises(DBAPIError):
                db.execute(delete(AuditEvent).where(AuditEvent.id == ev_id))
                db.commit()
            db.rollback()

        # Deleting the parent workspace MUST cascade cleanly to its audit_events
        with SessionLocal() as db:
            db.execute(delete(Workspace).where(Workspace.id == ws_id))
            db.commit()
            remaining = db.scalar(select(AuditEvent).where(AuditEvent.id == ev_id))
            assert remaining is None
            db.execute(delete(User).where(User.id == owner_id))
            db.commit()
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)


def test_phase6a_newly_covered_audit_events_and_no_duplicates() -> None:
    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.main import app
    from app.models.reconciliation import (
        AuditEvent,
        BankLine,
        ImportSourceType,
        ImportStatus,
        LedgerEntry,
        Match,
        MatchStage,
        MatchStatus,
        Statement,
        TransactionDirection,
    )
    from app.services.ai_reconciliation_service import execute_ai_reconciliation_run
    from app.services.reconciliation_service import (
        confirm_match,
        create_pending_reconciliation_run,
        execute_reconciliation_run,
    )

    SessionLocal = require_isolated_test_session_factory()
    client = TestClient(app)
    ws_ids: list[uuid.UUID] = []
    user_ids: list[uuid.UUID] = []

    try:
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"cov-{uuid.uuid4().hex[:6]}@example.com",
                "full_name": "Coverage Owner",
                "password": "StrongPassword123!",
                "workspace_name": "Coverage WS",
            },
        )
        assert reg.status_code == 201
        auth = reg.json()
        ws_id = uuid.UUID(auth["workspaces"][0]["workspace_id"])
        user_id = uuid.UUID(auth["user"]["id"])
        ws_ids.append(ws_id)
        user_ids.append(user_id)

        with SessionLocal() as db:
            from app.models.reconciliation import Workspace

            ws = db.scalar(select(Workspace).where(Workspace.id == ws_id))
            assert ws is not None

            stmt_b = Statement(
                workspace_id=ws_id,
                uploaded_by=user_id,
                source_type=ImportSourceType.BANK_STATEMENT,
                filename="b.csv",
                file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
                file_size_bytes=50,
                column_mapping={},
                row_count=2,
                status=ImportStatus.COMPLETED,
            )
            stmt_l = Statement(
                workspace_id=ws_id,
                uploaded_by=user_id,
                source_type=ImportSourceType.LEDGER,
                filename="l.csv",
                file_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
                file_size_bytes=50,
                column_mapping={},
                row_count=1,
                status=ImportStatus.COMPLETED,
            )
            db.add_all([stmt_b, stmt_l])
            db.flush()

            b_exact = BankLine(
                workspace_id=ws_id,
                statement_id=stmt_b.id,
                tx_date=datetime(2026, 10, 1, tzinfo=timezone.utc).date(),
                description_raw="AWS INV-1001",
                description_normalized="aws inv 1001",
                amount=Decimal("-420.00"),
                raw_amount_str="-420.00",
                direction=TransactionDirection.DEBIT,
                reference_number="INV-1001",
                source_row_number=1,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                source_row={},
            )
            b_orphan = BankLine(
                workspace_id=ws_id,
                statement_id=stmt_b.id,
                tx_date=datetime(2026, 10, 2, tzinfo=timezone.utc).date(),
                description_raw="BANK FEE",
                description_normalized="bank fee",
                amount=Decimal("-15.00"),
                raw_amount_str="-15.00",
                direction=TransactionDirection.DEBIT,
                source_row_number=2,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                source_row={},
            )
            l_exact = LedgerEntry(
                workspace_id=ws_id,
                statement_id=stmt_l.id,
                entry_identifier="LED-1",
                invoice_reference="INV-1001",
                counterparty_name="AWS",
                counterparty_normalized="aws",
                tx_date=datetime(2026, 10, 1, tzinfo=timezone.utc).date(),
                amount=Decimal("-420.00"),
                raw_amount_str="-420.00",
                direction=TransactionDirection.DEBIT,
                source_row_number=1,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                source_row={},
            )
            db.add_all([b_exact, b_orphan, l_exact])
            db.commit()

            run, _ = create_pending_reconciliation_run(db, workspace=ws, user_id=user_id)
            execute_reconciliation_run(db, run.id)
            execute_ai_reconciliation_run(db, run.id, gemini_client=_RejectingGeminiClient())
            # Second AI pass on same run must NOT duplicate match.ai_skipped event
            execute_ai_reconciliation_run(db, run.id, gemini_client=_RejectingGeminiClient())

            actions = list(
                db.scalars(
                    select(AuditEvent.action).where(AuditEvent.workspace_id == ws_id)
                ).all()
            )
            assert "match.auto_matched" in actions
            assert "reconciliation.completed" in actions
            assert actions.count("match.ai_skipped") == 1
            assert "reconciliation.ai_completed" in actions

            # Verify competing open proposal emits match.superseded upon confirm_match
            b_comp1 = BankLine(
                workspace_id=ws_id,
                statement_id=stmt_b.id,
                tx_date=datetime(2026, 10, 3, tzinfo=timezone.utc).date(),
                description_raw="DUP 1",
                description_normalized="dup 1",
                amount=Decimal("-50.00"),
                raw_amount_str="-50.00",
                direction=TransactionDirection.DEBIT,
                source_row_number=3,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                source_row={},
            )
            b_comp2 = BankLine(
                workspace_id=ws_id,
                statement_id=stmt_b.id,
                tx_date=datetime(2026, 10, 3, tzinfo=timezone.utc).date(),
                description_raw="DUP 2",
                description_normalized="dup 2",
                amount=Decimal("-50.00"),
                raw_amount_str="-50.00",
                direction=TransactionDirection.DEBIT,
                source_row_number=4,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                source_row={},
            )
            l_target = LedgerEntry(
                workspace_id=ws_id,
                statement_id=stmt_l.id,
                entry_identifier="LED-DUP",
                counterparty_name="DUP",
                counterparty_normalized="dup",
                tx_date=datetime(2026, 10, 3, tzinfo=timezone.utc).date(),
                amount=Decimal("-50.00"),
                raw_amount_str="-50.00",
                direction=TransactionDirection.DEBIT,
                source_row_number=2,
                occurrence_index=1,
                content_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                row_hash=uuid.uuid4().hex + uuid.uuid4().hex,
                source_row={},
            )
            db.add_all([b_comp1, b_comp2, l_target])
            db.flush()

            m1 = Match(
                workspace_id=ws_id,
                bank_line_id=b_comp1.id,
                ledger_entry_id=l_target.id,
                match_stage=MatchStage.STAGE_2_AMOUNT_DATE,
                status=MatchStatus.NEEDS_REVIEW,
                confidence_score=Decimal("82.00"),
                evidence={},
            )
            m2 = Match(
                workspace_id=ws_id,
                bank_line_id=b_comp2.id,
                ledger_entry_id=l_target.id,
                match_stage=MatchStage.STAGE_2_AMOUNT_DATE,
                status=MatchStatus.NEEDS_REVIEW,
                confidence_score=Decimal("82.00"),
                evidence={},
            )
            db.add_all([m1, m2])
            db.commit()

            confirm_match(db, workspace_id=ws_id, user_id=user_id, match_id=m1.id, reason="Pick DUP 1")
            actions_after = list(
                db.scalars(
                    select(AuditEvent.action).where(AuditEvent.workspace_id == ws_id)
                ).all()
            )
            assert "match.superseded" in actions_after
    finally:
        cleanup_test_workspaces_and_users(SessionLocal, ws_ids, user_ids)
