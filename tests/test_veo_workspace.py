import datetime as dt
import io
import json
import os
import unittest
from unittest.mock import patch, MagicMock

import veo_workspace as workspace
from daily_automation import GROUPS, SUNO_GROUPS
import automation_controls
import app


def fixture():
    row = {key: "00000000-0000-4000-8000-000000000001" for key in
           ("submission_id", "tenant_id", "team_id", "seller_id", "page_id", "contact_id", "order_id")}
    row.update(telegram_chat_id=next(iter(GROUPS)), telegram_user_id=10, total_minor=10000, paid_minor=10000,
               closed_at="2026-11-01T01:00:00Z", done_at="2026-11-01T02:00:00Z",
               expires_at=(dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)).isoformat(),
               currency="PHP", seller_name="Worker", contact_name="Client", description="Video", photo_url="https://example.org/private")
    return row


class WorkspaceTests(unittest.TestCase):
    def test_workspace_webhook_routes_assignment_buttons_without_legacy_client_ownership(self):
        chat = next(iter(GROUPS))
        update = {'update_id': 101, 'callback_query': {'id': 'callback-1', 'data': 'vi:00000000-0000-4000-8000-000000000001', 'message': {'chat': {'id': chat}}}}
        env = {'HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN': 'test-hook'}
        with patch.dict(os.environ, {'TELEGRAM_WEBHOOK_SECRET': 'test-hook', 'VEO_WORKSPACE_ENABLED': 'true'}), patch.object(app, 'read_json_body', return_value=update), patch.object(app, 'allowed_chat_ids', return_value={chat}), patch.object(automation_controls, 'enabled_chat_ids', return_value={chat}), patch.object(app, 'save_update') as archive, patch('veo_intake.handle', return_value='Saved in Tokko') as intake, patch.object(app.client_workflow, 'handle') as legacy:
            status = MagicMock()
            body = json.loads(b''.join(app.webhook_route(env, status)))
        self.assertEqual(body['method'], 'answerCallbackQuery')
        self.assertEqual(body['callback_query_id'], 'callback-1')
        archive.assert_called_once_with(update, {chat})
        intake.assert_called_once()
        legacy.assert_not_called()

    def test_explicit_receipt_deletion_is_permanent_but_other_photo_errors_keep_their_existing_retry_policy(self):
        env = {"VEO_WORKSPACE_URL": "https://veo.test", "VEO_JAUCIAN_SECRET": "secret"}
        import urllib.error
        for body, expected in (({"code": "RECEIPT_DELETED"}, workspace.ReceiptDeleted), ({"error": "Photo expired"}, urllib.error.HTTPError)):
            error = urllib.error.HTTPError("https://veo.test/api/workspace/handoff", 410, "Gone", {}, io.BytesIO(json.dumps(body).encode()))
            with patch.dict(os.environ, env), patch.object(workspace.urllib.request, "urlopen", side_effect=error):
                with self.assertRaises(expected):
                    workspace.authoritative(fixture()["submission_id"])

    def test_deleted_receipt_cancels_the_scheduled_delivery_without_sending_or_accumulating_retry_failures(self):
        row = fixture()
        action = {"id": 1, "chat_id": row["telegram_chat_id"], "payload": {"veo_submission_id": row["submission_id"], "veo_order_id": row["order_id"]}}
        with patch("cloud_store.claim_scheduled_actions", return_value=[action]), patch("cloud_store._update_claim", return_value=True) as checkpoint, patch("cloud_store.finish_scheduled_action") as finish, patch.object(workspace, "send", side_effect=workspace.ReceiptDeleted("Deleted")), patch("telegram_sender.telegram_call") as telegram:
            self.assertEqual(workspace.deliver({row["telegram_chat_id"]}), (1, 0, 0))
        self.assertEqual(checkpoint.call_args.args[1]["status"], "cancelled")
        self.assertTrue(checkpoint.call_args.args[1]["payload"]["veo_receipt_deleted"])
        finish.assert_not_called()
        telegram.assert_not_called()

    def test_stage_closed_receipt_needs_no_order_or_verified_financial_payment(self):
        row = {**fixture(), "receipt_kind": "closed", "closed_deal_id": fixture()["submission_id"], "order_id": None,
               "lead_stage": "qualified", "closed_amount_minor": 4000, "paid_minor": 0, "payment_verified": False, "done_at": None}
        with patch.object(workspace, "allowed_chat_ids", return_value={row["telegram_chat_id"]}), patch.object(workspace, "chat_enabled", return_value=True):
            workspace.validate(row)
            workspace.validate({**row, "lead_stage": "converted"})
            with self.assertRaises(ValueError):
                workspace.validate({**row, "lead_stage": "new"})
            with self.assertRaises(ValueError):
                workspace.validate({**row, "receipt_kind": "done"})

    def test_done_settlement_accepts_only_a_two_peso_php_difference(self):
        row = {**fixture(), "settlement_tolerance_minor": 200}
        with patch.object(workspace, "allowed_chat_ids", return_value={row["telegram_chat_id"]}), patch.object(workspace, "chat_enabled", return_value=True):
            for difference in (-200, -100, 0, 100, 200):
                workspace.validate({**row, "paid_minor": 10000 + difference})
            for data in ({**row, "paid_minor": 9799}, {**row, "paid_minor": 10201}, {**row, "currency": "USD"}, {**row, "settlement_tolerance_minor": 201}, {**row, "payment_verified": False}):
                with self.assertRaises(ValueError):
                    workspace.validate(data)

    def test_stage_closed_caption_distinguishes_reported_receipt_from_verified_salary(self):
        row = {**fixture(), "receipt_kind": "closed", "closed_deal_id": fixture()["submission_id"], "order_id": None,
               "lead_stage": "qualified", "closed_amount_minor": 4000, "paid_minor": 0, "payment_verified": False, "done_at": None}
        action = {"chat_id": row["telegram_chat_id"], "payload": {"veo_submission_id": row["submission_id"], "veo_order_id": None,
                  "veo_closed_deal_id": row["closed_deal_id"], "veo_tenant_id": row["tenant_id"], "veo_receipt_kind": "closed"}}
        with patch.object(workspace, "enabled", return_value=True), patch.object(workspace, "authoritative", return_value=row), patch("veo_directory.verify_identity"), patch("telegram_sender.telegram_call", return_value={"message_id": 1}) as sender:
            workspace.send(action)
        caption = sender.call_args.args[1]["caption"]
        self.assertIn("no salary yet", caption)
        self.assertIn("review VEO order link", caption)
        self.assertNotIn("not required", caption)
        self.assertNotIn("VERIFIED CLOSED DEAL", caption)
        self.assertEqual(sender.call_args.args[1]["message_thread_id"], GROUPS[row["telegram_chat_id"]]["close"])

    def test_done_receipts_default_to_the_existing_done_topic_and_respect_an_explicit_topic(self):
        for explicit in (None, 777):
            row = {**fixture(), "telegram_thread_id": explicit}
            action = {"chat_id": row["telegram_chat_id"], "payload": {"veo_submission_id": row["submission_id"], "veo_order_id": row["order_id"], "veo_tenant_id": row["tenant_id"]}}
            with patch.object(workspace, "enabled", return_value=True), patch.object(workspace, "authoritative", return_value=row), patch("veo_directory.verify_identity"), patch("telegram_sender.telegram_call", return_value={"message_id": 1}) as sender:
                workspace.send(action)
            self.assertEqual(sender.call_args.args[1]["message_thread_id"], explicit or GROUPS[row["telegram_chat_id"]]["done"])

    def test_receipt_details_use_the_same_closed_done_topic_or_override_as_the_photo(self):
        linked = "00000000-0000-4000-8000-000000000099"
        for kind in ("closed", "done"):
            for explicit in (None, 777):
                row = {**fixture(), "receipt_kind": kind, "telegram_thread_id": explicit, "lead_stage": "qualified", "closed_amount_minor": 4000,
                       "linked_order_id": linked, "closed_deal_id": linked if kind == "closed" else None}
                action = {"chat_id": row["telegram_chat_id"], "payload": {"veo_submission_id": row["submission_id"],
                          "veo_order_id": row["order_id"], "veo_tenant_id": row["tenant_id"], "veo_receipt_kind": kind,
                          "veo_closed_deal_id": row["closed_deal_id"]}}
                with patch.object(workspace, "enabled", return_value=True), patch.object(workspace, "authoritative", return_value=row), \
                        patch("veo_directory.verify_identity"), patch("telegram_sender.telegram_call", return_value={"message_id": 1}) as sender:
                    workspace.send(action)
                    photo = sender.call_args.args[1]
                    workspace.send_receipt_details(action)
                    details = sender.call_args.args[1]
                expected = explicit or GROUPS[row["telegram_chat_id"]]["close" if kind == "closed" else "done"]
                self.assertEqual(photo["message_thread_id"], expected)
                self.assertEqual(details["message_thread_id"], expected)
                self.assertIn(linked, details["text"])
                if kind == "closed":
                    self.assertIn(linked, photo["caption"])

    def test_receipt_details_reject_changed_tenant_milestone_or_closed_deal_before_sending(self):
        row = fixture()
        action = {"chat_id": row["telegram_chat_id"], "payload": {"veo_submission_id": row["submission_id"],
                  "veo_order_id": row["order_id"], "veo_tenant_id": row["tenant_id"]}}
        for changed in ({"tenant_id": "another"}, {"receipt_kind": "closed"}, {"closed_deal_id": "another"}):
            with patch.object(workspace, "authoritative", return_value={**row, **changed}), \
                    patch("veo_directory.verify_identity"), patch("telegram_sender.telegram_call") as sender:
                with self.assertRaises(ValueError):
                    workspace.send_receipt_details(action)
                sender.assert_not_called()

    def test_closed_receipt_accepts_verified_deposit_but_done_requires_full_settlement(self):
        row = fixture()
        row.update(receipt_kind="closed", paid_minor=4000, done_at=None)
        with patch.object(workspace, "allowed_chat_ids", return_value={row["telegram_chat_id"]}), patch.object(workspace, "chat_enabled", return_value=True):
            workspace.validate(row)
            with self.assertRaises(ValueError):
                workspace.validate({**row, "receipt_kind": "done"})
            with self.assertRaises(ValueError):
                workspace.validate({**row, "paid_minor": 0})

    def test_closed_and_done_handoffs_use_distinct_idempotency_keys_without_creating_sales(self):
        keys = []
        for kind in ("closed", "done"):
            row = {**fixture(), "receipt_kind": kind}
            raw = json.dumps(row).encode()
            saved = {"id": 1, "status": "pending", "chat_id": row["telegram_chat_id"], "payload": {"veo_submission_id": row["submission_id"]}}
            with patch.dict(os.environ, {"VEO_WORKSPACE_ENABLED": "true", "VEO_JAUCIAN_SECRET": "secret"}), patch.object(workspace, "validate"), patch.object(workspace, "authoritative", return_value=row), patch.object(workspace, "request", side_effect=[[], [saved]]), patch.object(workspace, "enqueue_scheduled_action") as enqueue:
                result = workspace.receive({"HTTP_AUTHORIZATION": "Bearer secret", "CONTENT_LENGTH": str(len(raw)), "wsgi.input": io.BytesIO(raw)}, None, lambda _, status, payload: payload)
            self.assertTrue(result["ok"])
            keys.append(enqueue.call_args.kwargs["dedupe_key"])
        self.assertTrue(keys[0].endswith(":closed"))
        self.assertFalse(keys[1].endswith(":closed"))
        self.assertNotEqual(keys[0], keys[1])

    def test_existing_summary_endpoint_reads_only_verified_veo_sales_and_scopes_active_teams(self):
        chat = next(iter(GROUPS))
        env = {"VEO_WORKSPACE_ENABLED": "true", "INSIGHTS_API_KEY": "test-key", "ALLOWED_CHAT_IDS": str(chat), "AUTOMATION_CHAT_IDS": str(chat)}
        data = {"tenant_id": "tenant", "work_date": "2026-11-06", "teams": [
            {"id": "visible", "chat_id": chat}, {"id": "unmapped", "chat_id": None}, {"id": "archived", "chat_id": next(iter(SUNO_GROUPS))}]}
        statuses = []
        with patch.dict(os.environ, env), patch.object(workspace, "reporting", return_value=data) as report, \
                patch("done_deal_summary.summarize") as legacy:
            body = app.app({"PATH_INFO": "/api/reports/daily-summary", "REQUEST_METHOD": "GET",
                "HTTP_AUTHORIZATION": "Bearer test-key", "QUERY_STRING": "date=2026-11-06"}, lambda status, headers: statuses.append(status))
        self.assertTrue(statuses[0].startswith("200"))
        result = json.loads(b"".join(body))
        self.assertEqual([t["id"] for t in result["teams"]], ["visible"])
        self.assertIn("Telegram receipts excluded", result["source"])
        report.assert_called_once_with("2026-11-06")
        legacy.assert_not_called()

    def test_team_report_uses_authoritative_quotas_and_combined_capacity_without_changing_personal_rates(self):
        capacity = {"capacity": 8, "average_worker_capacity": 4, "participating": 1, "attendance_unknown": 0,
            "closed": 3, "done": 2, "quota": {"closed": 4, "done": 4},
            "history": {"average_done_per_day": 1.5, "completed_days": 14, "best_three_average": 5},
            "tomorrow": {"work_date": "2026-11-07", "active": 1, "capacity": 3, "average_active_capacity": 3, "full_capacity": 7, "unknown": 1}}
        team = {"id": "team", "name": "VEO team", "chat_id": 123, "capacity": capacity, "workers": [
            {"name": "Worker", "salary": {"closed": 0, "done": 2, "target": 1, "rate": 35, "totals": []}, "active_tomorrow": True, "tomorrow_target": 99}]}
        with patch.object(workspace, "reporting", return_value={"work_date": "2026-11-06", "source": "Verified VEO ledger", "teams": [team]}), \
                patch("telegram_sender.telegram_call", return_value={"message_id": 1}) as send:
            workspace.send_report({"chat_id": 123, "payload": {"veo_report_date": "2026-11-06", "veo_team_id": "team"}})
        text = send.call_args.args[1]["text"]
        self.assertIn("TEAM QUOTAS: Closed 3/4 · Done 2/4", text)
        self.assertIn("Combined full capacity: 8 per day · average 4 per worker", text)
        self.assertIn("1.5 Done Deals over 14 completed PHT dates", text)
        self.assertIn("CD and DD team quota: 3 each", text)
        self.assertNotIn("target: 99", text)
        self.assertIn("CD 0/1 · DD 2/1 · 35%", text)

    def test_team_report_missing_history_stays_explicitly_unavailable(self):
        team = {"id": "team", "name": "Empty", "chat_id": 123, "workers": [], "capacity": {
            "capacity": 0, "average_worker_capacity": None, "participating": 0, "attendance_unknown": 0, "closed": 0, "done": 0,
            "quota": {"closed": 0, "done": 0}, "history": {"average_done_per_day": None, "completed_days": 0, "best_three_average": None},
            "tomorrow": {"work_date": "2026-11-07", "active": 0, "capacity": 0, "average_active_capacity": None, "full_capacity": 0, "unknown": 0}}}
        with patch.object(workspace, "reporting", return_value={"work_date": "2026-11-06", "source": "Verified", "teams": [team]}), patch("telegram_sender.telegram_call", return_value={"message_id": 2}) as send:
            workspace.send_report({"chat_id": 123, "payload": {"veo_report_date": "2026-11-06", "veo_team_id": "team"}})
        self.assertIn("insufficient history", send.call_args.args[1]["text"])
        self.assertIn("average unavailable per worker", send.call_args.args[1]["text"])

    def test_health_fails_for_an_unacknowledged_delivery_hold(self):
        statuses = []
        with patch.dict(os.environ, {"VEO_WORKSPACE_ENABLED": "true"}), patch.object(workspace, "review_required", return_value=True):
            body = app.app({"PATH_INFO": "/api/health", "REQUEST_METHOD": "GET"}, lambda status, headers: statuses.append(status))
        self.assertTrue(statuses[0].startswith("503"))
        self.assertEqual(json.loads(b"".join(body))["reason"], "veo_delivery_reconciliation_required")

    def test_reupload_recovers_a_failed_outbox_without_losing_an_acknowledgment(self):
        row = fixture()
        raw = json.dumps(row).encode()
        def environ():
            return {"HTTP_AUTHORIZATION": "Bearer secret", "CONTENT_LENGTH": str(len(raw)), "wsgi.input": io.BytesIO(raw)}
        failed = {"id": 1, "chat_id": row["telegram_chat_id"], "status": "failed", "attempts": 5,
            "payload": {"veo_submission_id": "old-submission", "_veo_sending": False}, "telegram_message_id": None}
        with patch.dict(os.environ, {"VEO_WORKSPACE_ENABLED": "true", "VEO_JAUCIAN_SECRET": "secret"}), \
                patch.object(workspace, "validate"), patch.object(workspace, "authoritative", return_value=row), \
                patch.object(workspace, "request", return_value=[failed]) as store, patch.object(workspace, "enqueue_scheduled_action") as enqueue:
            result = workspace.receive(environ(), None, lambda _, status, payload: payload)
        enqueue.assert_not_called()
        update = store.call_args
        self.assertEqual(update.args[1]["attempts"], 0)
        self.assertEqual(update.args[1]["status"], "pending")
        self.assertEqual(update.args[1]["payload"]["veo_submission_id"], row["submission_id"])
        self.assertIn("_veo_message_id", update.args[0])
        self.assertIn("is.null", update.args[0])
        self.assertEqual(result["status"], "pending")

    def test_known_telegram_acknowledgment_finishes_without_replacing_or_resending(self):
        row = fixture()
        raw = json.dumps(row).encode()
        environ = {"HTTP_AUTHORIZATION": "Bearer secret", "CONTENT_LENGTH": str(len(raw)), "wsgi.input": io.BytesIO(raw)}
        acknowledged = {"id": 1, "status": "failed", "payload": {"veo_submission_id": "old-photo", "_veo_message_id": 99}, "telegram_message_id": None}
        with patch.dict(os.environ, {"VEO_WORKSPACE_ENABLED": "true", "VEO_JAUCIAN_SECRET": "secret"}), \
                patch.object(workspace, "validate"), patch.object(workspace, "authoritative", return_value=row), \
                patch.object(workspace, "request", return_value=[acknowledged]) as store, patch.object(workspace, "enqueue_scheduled_action") as enqueue:
            result = workspace.receive(environ, None, lambda _, status, payload: payload)
        self.assertEqual(result["status"], "sent")
        self.assertEqual(store.call_args.args[1]["telegram_message_id"], 99)
        self.assertNotIn("payload", store.call_args.args[1])
        enqueue.assert_not_called()

    def test_handoff_rejects_another_tenant_before_delivery(self):
        with patch.dict(os.environ, {"VEO_WORKSPACE_TENANT_ID": "00000000-0000-4000-8000-000000000099"}):
            with self.assertRaisesRegex(ValueError, "another tenant"):
                workspace.validate(fixture())

    def test_incomplete_telegram_response_is_not_safe_to_resend(self):
        from telegram_sender import telegram_call, TelegramError
        response = MagicMock()
        response.__enter__.return_value = io.BytesIO(b'{"ok":true,')
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "test-token"}), patch("telegram_sender.chat_enabled", return_value=True), patch("telegram_sender.urllib.request.urlopen", return_value=response):
            with self.assertRaises(TelegramError) as caught:
                telegram_call("sendPhoto", {"chat_id": 1, "photo": "test"})
        self.assertTrue(caught.exception.delivery_uncertain)

    def test_success_without_a_message_id_requires_reconciliation(self):
        from telegram_sender import telegram_call, TelegramError
        response = MagicMock()
        response.__enter__.return_value = io.BytesIO(b'{"ok":true,"result":{}}')
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "test-token"}), patch("telegram_sender.chat_enabled", return_value=True), patch("telegram_sender.urllib.request.urlopen", return_value=response):
            with self.assertRaises(TelegramError) as caught:
                telegram_call("sendPhoto", {"chat_id": 1, "photo": "test"})
        self.assertTrue(caught.exception.delivery_uncertain)

    def test_suno_disabled_even_if_previously_approved(self):
        with patch.dict(os.environ, {"VEO_WORKSPACE_ENABLED": "true"}, clear=True):
            active = automation_controls.enabled_chat_ids(set(GROUPS) | set(SUNO_GROUPS))
        self.assertEqual(active, set(GROUPS))
        with patch.dict(os.environ, {"VEO_WORKSPACE_ENABLED": "true"}, clear=True), patch("makata_automation.enabled", return_value=True), patch("makata_automation.private_enabled", return_value=True):
            self.assertFalse(automation_controls.chat_enabled(99))

    def test_receiver_requires_authentication_and_never_sends_directly(self):
        raw = json.dumps(fixture()).encode()
        environ = {"PATH_INFO": "/api/veo/handoff", "REQUEST_METHOD": "POST", "CONTENT_LENGTH": str(len(raw)), "wsgi.input": io.BytesIO(raw)}
        statuses = []
        with patch.dict(os.environ, {"VEO_WORKSPACE_ENABLED": "true", "VEO_JAUCIAN_SECRET": "secret"}), patch("telegram_sender.telegram_call") as send:
            app.app(environ, lambda status, headers: statuses.append(status))
            self.assertTrue(statuses[0].startswith("401"))
            send.assert_not_called()

    def test_duplicate_handoff_returns_saved_delivery(self):
        row = fixture()
        raw = json.dumps(row).encode()
        environ = {"HTTP_AUTHORIZATION": "Bearer secret", "CONTENT_LENGTH": str(len(raw)), "wsgi.input": io.BytesIO(raw)}
        saved = {"id": 1, "status": "sent", "payload": {"veo_submission_id": row["submission_id"]}, "telegram_message_id": 99}
        with patch.dict(os.environ, {"VEO_WORKSPACE_ENABLED": "true", "VEO_JAUCIAN_SECRET": "secret"}), \
                patch.object(workspace, "validate"), patch.object(workspace, "authoritative", return_value=row), \
                patch.object(workspace, "request", return_value=[saved]), patch.object(workspace, "enqueue_scheduled_action") as enqueue:
            result = workspace.receive(environ, None, lambda _, status, payload: (status, payload))
        self.assertEqual(result[1]["status"], "sent")
        enqueue.assert_not_called()

    def test_delivery_rechecks_settlement_and_uses_temporary_photo(self):
        row = fixture()
        action = {"id": 1, "chat_id": row["telegram_chat_id"], "payload": {"veo_submission_id": row["submission_id"], "veo_order_id": row["order_id"], "veo_tenant_id": row["tenant_id"]}}
        with patch.dict(os.environ, {"VEO_WORKSPACE_ENABLED": "true"}), \
                patch.object(workspace, "authoritative", return_value=row) as read, \
                patch("veo_directory.verify_identity", return_value={"verified": True}) as identity, \
                patch("telegram_sender.telegram_call", return_value={"message_id": 8}) as send:
            workspace.send(action)
            read.assert_called_once()
            identity.assert_called_once_with(row["telegram_chat_id"], row["telegram_user_id"])
            self.assertEqual(send.call_args.args[0], "sendPhoto")
            self.assertEqual(send.call_args.args[1]["photo"], row["photo_url"])
        row["paid_minor"] = 9999
        with patch.object(workspace, "allowed_chat_ids", return_value=set(GROUPS)), patch.object(workspace, "chat_enabled", return_value=True):
            with self.assertRaises(ValueError):
                workspace.validate(row)

    def test_receipt_details_are_sent_after_photo_checkpoint_and_include_source_and_notes(self):
        row = {**fixture(), "receipt_kind": "done", "receipt_id": "receipt-id", "page_name": "VEO One", "lead_stage": "qualified",
               "invoice_id": "123456", "receipt_notes": "Balance received through bank transfer", "source_evidence": {"source": "messenger_event", "stage_occurred_at": "2026-11-07T01:00:00Z"}}
        action = {"id": 1, "chat_id": row["telegram_chat_id"], "payload": {"veo_submission_id": row["submission_id"], "veo_order_id": row["order_id"],
                  "veo_tenant_id": row["tenant_id"], "veo_receipt_details": True, "_veo_message_id": 8}}
        with patch("cloud_store.claim_scheduled_actions", return_value=[action]), patch("cloud_store.finish_scheduled_action", return_value=True) as finish, \
                patch("cloud_store._update_claim", return_value=True) as checkpoint, patch.object(workspace, "authoritative", return_value=row), \
                patch("veo_directory.verify_identity", return_value={"verified": True}), patch("telegram_sender.telegram_call", return_value={"message_id": 9}) as send:
            self.assertEqual(workspace.deliver({row["telegram_chat_id"]}), (1, 1, 0))
        self.assertEqual(send.call_args.args[0], "sendMessage")
        text = send.call_args.args[1]["text"]
        for detail in ("VEO One", "123456", "Balance received through bank transfer", "messenger_event"):
            self.assertIn(detail, text)
        self.assertTrue(any(call.args[1].get("payload", {}).get("_veo_details_message_id") == 9 for call in checkpoint.call_args_list))
        finish.assert_called_once()

    def test_worker_leaving_or_team_remapping_blocks_a_queued_photo_before_telegram_send(self):
        row = fixture()
        action = {"chat_id": row["telegram_chat_id"], "payload": {"veo_submission_id": row["submission_id"],
                  "veo_order_id": row["order_id"], "veo_tenant_id": row["tenant_id"]}}
        with patch.dict(os.environ, {"VEO_WORKSPACE_ENABLED": "true"}), patch.object(workspace, "authoritative", return_value=row), \
                patch("veo_directory.verify_identity", side_effect=ValueError("Not a current human member")), \
                patch("telegram_sender.telegram_call") as send:
            with self.assertRaises(ValueError):
                workspace.send(action)
        send.assert_not_called()

    def test_retry_reuses_acknowledged_message_and_archives_old_jobs(self):
        actions = [{"id": 1, "chat_id": 1, "payload": {"veo_submission_id": "x", "_veo_message_id": 99}},
                   {"id": 2, "chat_id": 1, "payload": {"text": "old receipt summary"}}]
        with patch("cloud_store.claim_scheduled_actions", return_value=actions), patch("cloud_store.finish_scheduled_action", return_value=True) as finish, \
                patch("cloud_store._update_claim", return_value=True) as update, patch.object(workspace, "send") as send:
            counts = workspace.deliver({1})
        self.assertEqual(counts, (2, 1, 0))
        send.assert_not_called()
        self.assertEqual(finish.call_args.kwargs["telegram_message_id"], 99)
        self.assertEqual(update.call_args.args[1]["status"], "cancelled")

    def test_guard_failure_does_not_block_due_delivery(self):
        with patch("database_scheduler.ensure_scheduler", side_effect=RuntimeError), patch.object(workspace, "queue_reports", return_value=0), patch.object(workspace, "request"), \
                patch.object(workspace, "allowed_chat_ids", return_value=set(GROUPS)), patch.object(workspace, "deliver", return_value=(1, 1, 0)) as deliver:
            result = workspace.dispatch({}, None, lambda _, status, payload: payload)
        deliver.assert_called_once()
        self.assertEqual(result["sent"], 1)
        self.assertTrue(result["scheduler_guard_failed"])

    def test_uncertain_delivery_is_held_instead_of_duplicated(self):
        failure = RuntimeError("No acknowledgment")
        failure.delivery_uncertain = True
        actions = [{"id": 1, "chat_id": 1, "payload": {"veo_submission_id": "x"}}]
        with patch("cloud_store.claim_scheduled_actions", return_value=actions), patch("cloud_store._update_claim", return_value=True) as update, \
                patch.object(workspace, "send", side_effect=failure), patch("cloud_store.finish_scheduled_action") as finish:
            workspace.deliver({1})
        self.assertEqual(update.call_args.args[1]["status"], "cancelled")
        finish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
