import datetime as dt
import io
import json
import os
import unittest
import uuid
from unittest.mock import patch
import veo_intake as intake
from daily_automation import GROUPS

CHAT = next(iter(GROUPS))
TENANT = '00000000-0000-4000-8000-000000000001'
REFERENCE = '00000000-0000-4000-8000-000000000002'
ENV = {'VEO_WORKSPACE_ENABLED': 'true', 'VEO_TELEGRAM_INTAKE_ENABLED': 'true', 'VEO_WORKSPACE_TENANT_ID': TENANT,
       'VEO_WORKSPACE_URL': 'https://veoworkspace2.vercel.app', 'VEO_JAUCIAN_SECRET': 'private-test-only'}


class IntakeTests(unittest.TestCase):
    def test_dashboard_buttons_only_use_current_workspace(self):
        def button(url):
            return {"reply_markup": {"inline_keyboard": [[{"url": url}]]}}

        base = ENV["VEO_WORKSPACE_URL"]
        intake.validate_reply(button(base + "/dashboard/contacts"))
        for url in (base + ".other.test/dashboard/contacts", base + "/api/test",
                    "https://previous.invalid/dashboard/contacts"):
            with self.assertRaises(ValueError):
                intake.validate_reply(button(url))

    def setUp(self):
        self.now = dt.datetime.now(dt.timezone.utc)
        for mocked in (patch.dict(os.environ, ENV), patch('automation_controls.new_clients_enabled', return_value=True),
                       patch('veo_directory.verify_identity', return_value={'verified': True})):
            mocked.start()
            self.addCleanup(mocked.stop)

    def update(self, text='/ready', callback=None):
        message = {'chat': {'id': CHAT}, 'message_id': 99, 'date': int(self.now.timestamp()), 'text': text, 'from': {'id': 42, 'is_bot': False}}
        if callback:
            return {'update_id': 100, 'callback_query': {'id': 'callback-id', 'from': message['from'], 'message': message, 'data': callback}}
        return {'update_id': 100, 'message': message}

    def result(self):
        return {'ok': True, 'tenant_id': TENANT, 'request_id': REFERENCE, 'chat_id': CHAT, 'telegram_user_id': 42,
                'text': 'Current Tokko controls', 'reply_markup': {'inline_keyboard': [[{'text': 'Ready', 'callback_data': 'vi:' + REFERENCE}]]}}

    def test_ready_and_callbacks_use_verified_numeric_identity_and_stable_update_references(self):
        with patch.object(intake, 'call', return_value=self.result()) as source, patch.object(intake, 'enqueue_scheduled_action', return_value=True) as enqueue:
            for _ in range(2):
                self.assertIn('Saved in VEO', intake.handle(self.update(), {CHAT}, self.now))
            first, second = source.call_args_list
            self.assertEqual(first, second)
            self.assertEqual(first.args, ('ready',))
            self.assertEqual(first.kwargs['user'], 42)
            uuid.UUID(first.kwargs['data']['request_id'])
            self.assertEqual(enqueue.call_args_list[0].kwargs['dedupe_key'], enqueue.call_args_list[1].kwargs['dedupe_key'])
            intake.handle(self.update(callback='vi:' + REFERENCE), {CHAT}, self.now)
            self.assertEqual(source.call_args.args, ('callback',))
            self.assertEqual(source.call_args.kwargs['data']['token_id'], REFERENCE)

    def test_invalid_assignment_button_offers_recovery_without_queuing(self):
        with patch.object(intake, 'call') as source, patch.object(intake, 'enqueue_scheduled_action') as enqueue:
            for token in ('vi:' + '-' * 36, 'vi:expired', 'vi:'):
                self.assertIn('/clients', intake.handle(self.update(callback=token), {CHAT}, self.now))
            source.assert_not_called()
            enqueue.assert_not_called()

    def test_malformed_assignment_response_is_retryable(self):
        with patch.object(intake, 'open_request', return_value=io.BytesIO(b'null')):
            with self.assertRaisesRegex(RuntimeError, 'temporarily unavailable'):
                intake.call('pending')

    def test_unstructured_policy_response_closes_stream_and_suggests_refresh(self):
        stream = io.BytesIO(b'[]')
        error = intake.urllib.error.HTTPError('https://example.test', 409, 'Changed', {}, stream)
        with patch.object(intake, 'open_request', side_effect=error):
            with self.assertRaisesRegex(intake.IntakeScopeChanged, '/clients'):
                intake.call('callback')
        self.assertTrue(stream.closed)

    def test_disabled_unapproved_bot_forwarded_and_stale_messages_cannot_change_tokko(self):
        cases = [self.update(), self.update(), self.update(), self.update()]
        cases[0]['message']['chat']['id'] = -999
        cases[1]['message']['from']['is_bot'] = True
        cases[2]['message']['date'] -= 601
        cases[3]['message']['forward_origin'] = {'type': 'hidden_user'}
        with patch.object(intake, 'call') as source:
            for update in cases:
                self.assertIsNone(intake.handle(update, {CHAT}, self.now))
            with patch.dict(os.environ, {'VEO_TELEGRAM_INTAKE_ENABLED': 'false'}):
                self.assertIsNone(intake.handle(self.update(), {CHAT}, self.now))
            source.assert_not_called()

    def test_handover_opens_the_same_authoritative_assignment_menu_as_reassign(self):
        with patch.object(intake, 'call', return_value=self.result()) as source, patch.object(intake, 'enqueue_scheduled_action', return_value=True) as enqueue:
            for command in ['/handover', '/handover@VeoBot', '/reassign']:
                self.assertIn('Saved in VEO', intake.handle(self.update(text=command), {CHAT}, self.now))
                self.assertEqual(source.call_args.args, ('reassign',))
                self.assertEqual(source.call_args.kwargs['user'], 42)
                self.assertEqual(enqueue.call_args.kwargs['payload']['veo_intake_request_id'], REFERENCE)
            self.assertEqual(source.call_args_list[0].kwargs['data'], source.call_args_list[1].kwargs['data'])

    def test_ready_and_busy_accept_spaced_bot_mentions_without_accepting_extra_words(self):
        with patch.object(intake, 'call', return_value=self.result()) as source, patch.object(intake, 'enqueue_scheduled_action'):
            for command, action in [('/ready @Jaucianbot', 'ready'), ('/ready@Jaucianbot', 'ready'), ('/busy @Jaucianbot', 'busy')]:
                intake.handle(self.update(text=command), {CHAT}, self.now)
                self.assertEqual(source.call_args.args, (action,))
            source.reset_mock()
            self.assertIsNone(intake.handle(self.update(text='/ready@Jaucianbot extra'), {CHAT}, self.now))
            source.assert_not_called()

    def test_acceptance_returns_the_authoritative_confirmation(self):
        result = {**self.result(), 'feedback': 'Client accepted. Your status is now Busy.'}
        with patch.object(intake, 'call', return_value=result), patch.object(intake, 'enqueue_scheduled_action'):
            self.assertEqual(intake.handle(self.update(callback='vi:' + REFERENCE), {CHAT}, self.now), result['feedback'])

    def test_public_health_checks_the_live_offer_endpoint_without_writes_or_delivery(self):
        import app
        for result in ({'offers': [], 'notices': []}, {'offers': None, 'notices': []}, RuntimeError('unavailable')):
            with self.subTest(result=result), patch.dict(os.environ, {'SUPABASE_DB_URL': ''}), \
                    patch('veo_workspace.review_required', return_value=False), patch.object(app, 'allowed_chat_ids', return_value={CHAT}), \
                    patch.object(app, 'archive_status', return_value=[]), patch.object(intake, 'enqueue_scheduled_action') as enqueue, \
                    patch('telegram_sender.telegram_call') as telegram, \
                    patch.object(intake, 'call', **({'side_effect': result} if isinstance(result, Exception) else {'return_value': result})) as source:
                status = []
                body = json.loads(b''.join(app.health_route({}, lambda value, headers: status.append(value))))
                self.assertEqual(status[0].split()[0], '200' if result == {'offers': [], 'notices': []} else '503')
                self.assertEqual(body['ok'], result == {'offers': [], 'notices': []})
                source.assert_called_once_with('pending', timeout=15)
                enqueue.assert_not_called()
                telegram.assert_not_called()

    def test_old_assignment_buttons_cannot_write_a_parallel_owner(self):
        with patch.object(intake, 'call') as source, patch.object(intake, 'enqueue_scheduled_action') as enqueue:
            self.assertIn('Use /clients', intake.handle(self.update(callback='cw:take:old-offer'), {CHAT}, self.now))
            source.assert_not_called()
            enqueue.assert_not_called()

    def test_unmapped_accounts_get_generic_setup_help_and_network_failures_remain_retryable(self):
        with patch.object(intake, 'call', side_effect=intake.IntakeScopeChanged('Verify your identity')), patch.object(intake, 'enqueue_scheduled_action', return_value=True) as enqueue:
            intake.handle(self.update(), {CHAT}, self.now)
            self.assertTrue(enqueue.call_args.kwargs['payload']['veo_intake_help'])
            self.assertIn('team leader', enqueue.call_args.kwargs['payload']['text'])
            self.assertIn('A manager is optional', enqueue.call_args.kwargs['payload']['text'])
            self.assertNotIn('veo_intake_request_id', enqueue.call_args.kwargs['payload'])
            enqueue.reset_mock()
            intake.handle(self.update(callback='vi:' + REFERENCE), {CHAT}, self.now)
            enqueue.assert_not_called()
        with patch.object(intake, 'call', side_effect=RuntimeError('network')), patch.object(intake, 'enqueue_scheduled_action') as enqueue:
            with self.assertRaises(RuntimeError):
                intake.handle(self.update(), {CHAT}, self.now)
            enqueue.assert_not_called()

    def test_offer_notifications_are_deduplicated_by_offer_and_destination(self):
        offer = {'offer_id': REFERENCE, 'telegram_user_id': 42, 'chat_id': CHAT}
        key = f'veo-intake-offer:{TENANT}:{REFERENCE}:{CHAT}'
        with patch.object(intake, 'call', return_value={'offers': [offer]}), patch.object(intake, 'request', return_value=[]), patch.object(intake, 'enqueue_scheduled_action', return_value=True) as enqueue:
            self.assertEqual(intake.queue(self.now, {CHAT}), 1)
            self.assertEqual(enqueue.call_args.kwargs['dedupe_key'], key)
            self.assertEqual(enqueue.call_args.kwargs['payload']['veo_intake_offer_id'], REFERENCE)
            self.assertFalse({'contact_name', 'photo_url', 'client_details'} & enqueue.call_args.kwargs['payload'].keys())
        with patch.object(intake, 'call', return_value={'offers': [offer]}), patch.object(intake, 'request', return_value=[{'dedupe_key': key}]), patch.object(intake, 'enqueue_scheduled_action') as enqueue:
            self.assertEqual(intake.queue(self.now, {CHAT}), 0)
            enqueue.assert_not_called()

    def acknowledged_notice(self):
        return {'id': 7, 'chat_id': CHAT, 'updated_at': (self.now - dt.timedelta(days=1)).isoformat(),
                'telegram_message_id': None, 'payload': {'veo_tenant_id': TENANT, 'veo_intake_notice_id': REFERENCE,
                '_veo_message_id': 77, '_veo_sent_at': (self.now - dt.timedelta(days=2)).isoformat()}}

    def test_exhausted_acknowledgments_recover_by_revision_without_sending_or_enqueuing(self):
        from urllib.parse import parse_qs, urlsplit
        row = self.acknowledged_notice()
        with patch.object(intake, 'request', side_effect=[[row], [{'id': 7}]]) as database, \
                patch.object(intake, 'call', return_value={'acknowledged': True}) as source, \
                patch('telegram_sender.telegram_call') as send, patch.object(intake, 'enqueue_scheduled_action') as enqueue:
            self.assertEqual(intake.recover_acknowledged_notices(self.now, {CHAT}), 1)
            source.assert_called_once_with('ack_notice', chat=CHAT, data={'notice_id': REFERENCE, 'message_id': 77}, timeout=5)
            filters = parse_qs(urlsplit('https://db/' + database.call_args.args[0]).query)
            self.assertEqual(filters['status'], ['eq.failed'])
            self.assertEqual(filters['updated_at'], ['eq.' + row['updated_at']])
            change = database.call_args.args[1]
            self.assertEqual(change['status'], 'sent')
            self.assertEqual(change['telegram_message_id'], 77)
            self.assertEqual(change['sent_at'], row['payload']['_veo_sent_at'])
            self.assertIsNone(change['last_error'])
            send.assert_not_called()
            enqueue.assert_not_called()

    def test_acknowledgment_recovery_preserves_missing_conflicting_and_uncertain_evidence(self):
        original = self.acknowledged_notice()
        changes = [{'_veo_message_id': None}, {'_veo_message_id': True}, {'_veo_sent_at': None},
                   {'_veo_sent_at': '2026-11-01'}, {'veo_tenant_id': 'foreign'}, {'veo_delivery_unknown': True},
                   {'veo_intake_offer_id': REFERENCE}, {'veo_submission_id': REFERENCE}]
        rows = [{**original, 'payload': {**original['payload'], **change}} for change in changes]
        rows += [{**original, 'telegram_message_id': 88}, {**original, 'chat_id': -999}]
        with patch.object(intake, 'request', return_value=rows) as database, patch.object(intake, 'call') as source:
            self.assertEqual(intake.recover_acknowledged_notices(self.now, {CHAT}), 0)
            self.assertEqual(database.call_count, 1)
            source.assert_not_called()
        for result in ({'acknowledged': False}, {}, RuntimeError('outage'), intake.IntakeScopeChanged('conflict')):
            with self.subTest(result=result), patch.object(intake, 'request', return_value=[original]) as database, \
                    patch.object(intake, 'call', **({'side_effect': result} if isinstance(result, Exception) else {'return_value': result})):
                self.assertEqual(intake.recover_acknowledged_notices(self.now, {CHAT}), 0)
                self.assertEqual(database.call_count, 1)

    def test_acknowledgment_recovery_does_not_overwrite_newer_rows_or_block_new_work(self):
        with patch.object(intake, 'request', side_effect=[[self.acknowledged_notice()], []]), \
                patch.object(intake, 'call', return_value={'acknowledged': True}):
            self.assertEqual(intake.recover_acknowledged_notices(self.now, {CHAT}), 0)
        with patch.object(intake, 'request', side_effect=RuntimeError('archive outage')), patch.object(intake, 'call') as source:
            self.assertEqual(intake.recover_acknowledged_notices(self.now, {CHAT}), 0)
            source.assert_not_called()
        with patch.object(intake, 'recover_acknowledged_notices') as recover, \
                patch.object(intake, 'retire_expired_replies'), patch.object(intake, 'call', return_value={'offers': [], 'notices': []}):
            self.assertEqual(intake.queue(self.now, {CHAT}), 0)
            recover.assert_called_once_with(self.now, {CHAT})

    def test_expired_exhausted_menus_are_retired_by_revision_without_sending_or_replaying(self):
        from urllib.parse import parse_qs, urlsplit
        row = {**self.action(), 'id': 7, 'updated_at': self.now.isoformat()}
        with patch.object(intake, 'request', side_effect=[[row], [{'id': 7}]]) as database, \
                patch.object(intake, 'call', side_effect=intake.IntakeScopeChanged('Assignment menu expired')) as source, \
                patch('telegram_sender.telegram_call') as send, patch.object(intake, 'enqueue_scheduled_action') as enqueue:
            self.assertEqual(intake.retire_expired_replies(self.now, {CHAT}), 1)
            query = parse_qs(urlsplit('https://db/' + database.call_args_list[0].args[0]).query)
            self.assertEqual(query['status'], ['eq.failed'])
            self.assertEqual(query['attempts'], ['gte.5'])
            self.assertEqual(query['limit'], ['5'])
            updated = parse_qs(urlsplit('https://db/' + database.call_args.args[0]).query)
            self.assertEqual(updated['updated_at'], ['eq.' + row['updated_at']])
            self.assertEqual(database.call_args.args[1]['status'], 'cancelled')
            source.assert_called_once_with('render', user=42, chat=CHAT, data={'request_id': REFERENCE}, timeout=5)
            send.assert_not_called()
            enqueue.assert_not_called()

    def test_menu_cleanup_preserves_valid_menus_offers_and_uncertain_deliveries(self):
        row = {**self.action(), 'id': 7, 'updated_at': self.now.isoformat()}
        rows = [row] + [{**row, 'payload': {**row['payload'], key: True}} for key in
            ('_veo_message_id', '_veo_sending', 'veo_delivery_unknown', 'veo_intake_offer_id', 'veo_intake_notice_id', 'veo_submission_id')]
        with patch.object(intake, 'request', return_value=rows) as database, patch.object(intake, 'call', return_value=self.result()) as source:
            self.assertEqual(intake.retire_expired_replies(self.now, {CHAT}), 0)
            self.assertEqual(database.call_count, 1)
            self.assertEqual(source.call_count, 1)
        with patch.object(intake, 'request', return_value=[row, row]) as database, patch.object(intake, 'call', side_effect=RuntimeError('Outage')) as source:
            self.assertEqual(intake.retire_expired_replies(self.now, {CHAT}), 0)
            self.assertEqual(database.call_count, 1)
            self.assertEqual(source.call_count, 1)

    def test_fresh_inquiry_is_announced_once_before_any_editor_offer(self):
        notice = {'notice_id': REFERENCE, 'chat_id': CHAT}
        with patch.object(intake, 'call', return_value={'offers': [], 'notices': [notice]}), patch.object(intake, 'request', return_value=[]), patch.object(intake, 'enqueue_scheduled_action', return_value=True) as enqueue:
            self.assertEqual(intake.queue(self.now, {CHAT}), 1)
            self.assertEqual(enqueue.call_args.kwargs['payload']['veo_intake_notice_id'], REFERENCE)
            self.assertNotIn('veo_intake_user_id', enqueue.call_args.kwargs['payload'])
            self.assertEqual(enqueue.call_args.kwargs['dedupe_key'], f'veo-intake-notice:{TENANT}:{REFERENCE}:{CHAT}')
        with patch.object(intake, 'call', return_value={'offers': [], 'notices': [notice]}), patch.object(intake, 'request', return_value=[{'dedupe_key': f'veo-intake-notice:{TENANT}:{REFERENCE}:{CHAT}'}]), patch.object(intake, 'enqueue_scheduled_action') as enqueue:
            self.assertEqual(intake.queue(self.now, {CHAT}), 0)
            enqueue.assert_not_called()

    def test_announcements_use_live_group_scope_and_allow_only_bound_availability_buttons(self):
        action = {'chat_id': CHAT, 'payload': {'veo_tenant_id': TENANT, 'veo_intake_notice_id': REFERENCE}}
        result = {'chat_id': CHAT, 'text': 'New inquiry. First offer after one hour.', 'reply_markup': {'inline_keyboard': [[{'text': 'Ready', 'callback_data': 'cw:ready'}]]}}
        with patch('veo_directory.teams', return_value={CHAT}), patch.object(intake, 'call', return_value=result) as source, patch('telegram_sender.telegram_call', return_value={'message_id': 77}) as send:
            self.assertEqual(intake.send(action)['message_id'], 77)
            self.assertEqual(source.call_args.args, ('render_notice',))
            self.assertIn('one hour', send.call_args.args[1]['text'])
            result['reply_markup']['inline_keyboard'][0][0]['callback_data'] = 'cw:take:unbound'
            with self.assertRaises(ValueError):
                intake.send(action)

    def test_acknowledged_inquiry_retries_only_the_app_checkpoint_and_never_resends(self):
        import veo_workspace
        action = {'id': 1, 'chat_id': CHAT, 'payload': {'veo_tenant_id': TENANT, 'veo_intake_notice_id': REFERENCE, '_veo_message_id': 77}}
        with patch('cloud_store.claim_scheduled_actions', return_value=[action]), patch('cloud_store.finish_scheduled_action', return_value=True), patch.object(intake, 'call', return_value={'ok': True, 'acknowledged': True}) as source, patch.object(intake, 'send') as send:
            self.assertEqual(veo_workspace.deliver({CHAT}), (1, 1, 0))
            send.assert_not_called()
            source.assert_called_once_with('ack_notice', chat=CHAT, data={'notice_id': REFERENCE, 'message_id': 77})

    def test_offer_checkpoint_retry_preserves_the_telegram_delivery_time(self):
        import veo_workspace
        delivered_at = self.now.isoformat()
        action = {'id': 1, 'chat_id': CHAT, 'payload': {'veo_tenant_id': TENANT, 'veo_intake_offer_id': REFERENCE, '_veo_message_id': 77, '_veo_sent_at': delivered_at}}
        with patch('cloud_store.claim_scheduled_actions', return_value=[action]), patch('cloud_store.finish_scheduled_action', return_value=True), patch.object(intake, 'call', return_value={'ok': True, 'acknowledged': True}) as source, patch.object(intake, 'send') as send:
            self.assertEqual(veo_workspace.deliver({CHAT}), (1, 1, 0))
            send.assert_not_called()
            source.assert_called_once_with('ack_offer', chat=CHAT, data={'offer_id': REFERENCE, 'message_id': 77, 'sent_at': delivered_at})

    def test_refused_or_missing_delivery_acknowledgment_retries_without_another_telegram_message(self):
        import veo_workspace
        for key in ('veo_intake_offer_id', 'veo_intake_notice_id'):
            for acknowledgment in (False, None):
                action = {'id': 1, 'chat_id': CHAT, 'payload': {'veo_tenant_id': TENANT, key: REFERENCE, '_veo_message_id': 77}}
                with self.subTest(kind=key, acknowledgment=acknowledgment), \
                        patch('cloud_store.claim_scheduled_actions', return_value=[action]), patch('cloud_store._update_claim', return_value=True), \
                        patch('cloud_store.finish_scheduled_action', return_value=True) as finish, \
                        patch.object(intake, 'call', return_value={'ok': True, 'acknowledged': acknowledgment}) as source, patch.object(intake, 'send') as send:
                    self.assertEqual(veo_workspace.deliver({CHAT}), (1, 0, 1))
                    self.assertFalse(finish.call_args.kwargs['success'])
                    send.assert_not_called()
                    self.assertEqual(action['payload']['_veo_message_id'], 77)
                    source.return_value = {'ok': True, 'acknowledged': True}
                    self.assertEqual(veo_workspace.deliver({CHAT}), (1, 1, 0))
                    send.assert_not_called()

    def action(self):
        return {'chat_id': CHAT, 'payload': {'veo_intake_request_id': REFERENCE, 'veo_intake_user_id': 42, 'veo_tenant_id': TENANT}}

    def test_delivery_renders_current_access_before_sending_and_rejects_scope_or_identity_changes(self):
        with patch('veo_directory.teams', return_value={CHAT}), patch.object(intake, 'call', return_value=self.result()) as source, patch('telegram_sender.telegram_call', return_value={'message_id': 7}) as send:
            self.assertEqual(intake.send(self.action())['message_id'], 7)
            self.assertEqual(source.call_args.args, ('render',))
            self.assertEqual(send.call_args.args[0], 'sendMessage')
            self.assertEqual(send.call_args.args[1]['reply_markup'], self.result()['reply_markup'])
        with patch('veo_directory.teams', return_value={CHAT}), patch.object(intake, 'call', side_effect=intake.IntakeScopeChanged('Page revoked')), patch('telegram_sender.telegram_call') as send:
            with self.assertRaises(intake.IntakeScopeChanged):
                intake.send(self.action())
            send.assert_not_called()
        with patch('veo_directory.teams', return_value={CHAT}), patch.object(intake, 'call', return_value={**self.result(), 'telegram_user_id': 99}), patch('telegram_sender.telegram_call') as send:
            with self.assertRaises(intake.IntakeScopeChanged):
                intake.send(self.action())
            send.assert_not_called()

    def test_foreign_links_unbound_buttons_and_expired_help_are_not_sent(self):
        bad = {**self.result(), 'reply_markup': {'inline_keyboard': [[{'text': 'Wrong', 'callback_data': 'cw:take:anyone'}]]}}
        with patch('veo_directory.teams', return_value={CHAT}), patch.object(intake, 'call', return_value=bad), patch('telegram_sender.telegram_call') as send:
            with self.assertRaises(ValueError):
                intake.send(self.action())
            send.assert_not_called()
        help_action = {'chat_id': CHAT, 'payload': {'veo_intake_help': True, 'veo_tenant_id': TENANT, 'veo_intake_user_id': 42, 'expires_at': (self.now-dt.timedelta(seconds=1)).isoformat(), 'text': 'setup'}}
        with patch('veo_directory.teams', return_value={CHAT}), patch('telegram_sender.telegram_call') as send:
            with self.assertRaises(intake.IntakeScopeChanged):
                intake.send(help_action)
            send.assert_not_called()

    def test_acknowledged_assignment_messages_reuse_the_existing_outbox_checkpoint(self):
        import veo_workspace
        action = {**self.action(), 'id': 1}
        action['payload']['_veo_message_id'] = 77
        with patch('cloud_store.claim_scheduled_actions', return_value=[action]), patch('cloud_store.finish_scheduled_action', return_value=True) as finish, patch.object(intake, 'send') as send:
            self.assertEqual(veo_workspace.deliver({CHAT}), (1, 1, 0))
            send.assert_not_called()
            self.assertEqual(finish.call_args.kwargs['telegram_message_id'], 77)

    def test_bridge_is_authenticated_tenant_bound_and_does_not_follow_redirects(self):
        response = io.BytesIO(json.dumps(self.result()).encode())
        with patch.object(intake, 'open_request', return_value=response) as opened:
            self.assertTrue(intake.call('pool', user=42, chat=CHAT)['ok'])
            req = opened.call_args.args[0]
            self.assertEqual(req.full_url, 'https://veoworkspace2.vercel.app/api/workspace/handoff')
            self.assertEqual(req.get_header('Authorization'), 'Bearer private-test-only')
        with patch.object(intake, 'open_request', return_value=io.BytesIO(json.dumps({**self.result(), 'tenant_id': str(uuid.uuid4())}).encode())):
            with self.assertRaises(RuntimeError):
                intake.call('pool', user=42, chat=CHAT)
        with self.assertRaises(RuntimeError):
            intake.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://foreign.test')


if __name__ == '__main__':
    unittest.main()
