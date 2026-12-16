import datetime as dt
import os
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
import veo_mode
import veo_workspace as workspace
import veo_shift_reports as shifts
import veo_workforce as workforce
from daily_automation import GROUPS

CHAT = next(iter(GROUPS))
ENV = {'VEO_WORKSPACE_ENABLED':'true','VEO_NEW_CLIENTS_ONLY':'true','VEO_AVAILABILITY_ENABLED':'true','VEO_WORKSPACE_TENANT_ID':'tenant'}


class AvailabilityModeTests(unittest.TestCase):
    def expired_poll(self, now):
        return {'id':7,'chat_id':CHAT,'action_type':'poll','updated_at':(now-dt.timedelta(days=1)).isoformat(),
                'last_error':'Source unavailable','payload':{'veo_tenant_id':'tenant','veo_availability_date':'2026-11-20'}}

    def test_expired_failed_polls_retire_at_philippine_midnight_without_delivery_and_keep_the_error(self):
        from urllib.parse import parse_qs, urlsplit
        now=dt.datetime(2026,11,19,16,0,tzinfo=dt.timezone.utc)
        row=self.expired_poll(now)
        with patch.dict(os.environ,ENV),patch.object(shifts,'request',side_effect=[[row],[{'id':7}]]) as request,patch('telegram_sender.telegram_call') as telegram:
            self.assertEqual(shifts.retire_expired_availability(now,{CHAT}),1)
            filters=parse_qs(urlsplit('https://db/'+request.call_args.args[0]).query)
            self.assertEqual(filters['updated_at'],['eq.'+row['updated_at']])
            self.assertEqual(request.call_args.args[1]['status'],'cancelled')
            self.assertIn('Source unavailable',request.call_args.args[1]['last_error'])
            telegram.assert_not_called()

    def test_expiry_preserves_current_future_acknowledged_uncertain_and_mixed_deliveries(self):
        now=dt.datetime(2026,11,19,15,59,tzinfo=dt.timezone.utc)
        original=self.expired_poll(now)
        rows=[original]+[{**original,'payload':{**original['payload'],'veo_availability_date':'2026-11-18',key:True}}
            for key in ['_veo_message_id','_veo_poll_id','_veo_sending','veo_delivery_unknown','veo_submission_id','veo_intake_offer_id']]
        rows += [{**original,'payload':{**original['payload'],'veo_availability_date':date}} for date in ['bad','20261118','2026-W46-1']]
        rows += [{**original,'payload':{**original['payload'],'veo_tenant_id':'foreign'}},
                 {**original,'telegram_message_id':77}]
        with patch.dict(os.environ,ENV),patch.object(shifts,'request',return_value=rows) as request:
            self.assertEqual(shifts.retire_expired_availability(now,{CHAT}),0)
            self.assertEqual(request.call_count,1)

    def test_expiry_revision_conflicts_and_archive_failures_do_not_hide_unresolved_work(self):
        now=dt.datetime(2026,11,21,tzinfo=dt.timezone.utc)
        with patch.dict(os.environ,ENV),patch.object(shifts,'request',side_effect=[[self.expired_poll(now)],[]]):
            self.assertEqual(shifts.retire_expired_availability(now,{CHAT}),0)
        with patch.dict(os.environ,ENV),patch.object(shifts,'request',side_effect=RuntimeError('Outage')):
            self.assertEqual(shifts.retire_expired_availability(now,{CHAT}),0)
        with patch.object(shifts,'retire_expired_availability') as retire,patch.dict(os.environ,ENV),patch.object(shifts,'queue_availability',return_value=0):
            workspace.queue_reports(now,{CHAT})
            retire.assert_called_once_with(now,{CHAT})

    def test_disabled_workspace_does_not_change_expired_poll_records(self):
        with patch.dict(os.environ,{**ENV,'VEO_WORKSPACE_ENABLED':'false'}),patch.object(shifts,'request') as request:
            self.assertEqual(shifts.retire_expired_availability(dt.datetime.now(dt.timezone.utc),{CHAT}),0)
            request.assert_not_called()

    def test_mode_accepts_only_unmixed_availability_and_keeps_reports_disabled(self):
        with patch.dict(os.environ, ENV):
            action = {'payload':{'veo_availability_date':'2026-11-14','veo_tenant_id':'tenant'}}
            self.assertTrue(veo_mode.availability_action(action))
            for key in ['veo_report_date','veo_submission_id','veo_intake_help']:
                self.assertFalse(veo_mode.availability_action({'payload':{**action['payload'],key:'mixed'}}))
            with patch('veo_shift_reports.queue_availability',return_value=2) as queue, patch('veo_shift_reports.queue') as reports:
                self.assertEqual(workspace.queue_reports(dt.datetime.now(dt.timezone.utc),{CHAT}),2)
                queue.assert_called_once()
                reports.assert_not_called()

    def test_queue_starts_at_four_pm_and_deduplicates_only_current_mapped_groups(self):
        now=dt.datetime(2026,11,13,16,0,tzinfo=ZoneInfo('Asia/Manila'))
        directory={'teams':[{'telegram_groups_managed':True,'telegram_groups':[{'chat_id':CHAT}]}],
            'accounts':[{'role':'member','telegram_user_id':42,'telegram_groups':[{'chat_id':CHAT}]}]}
        with patch.dict(os.environ,ENV),patch('veo_directory.workspace_directory',return_value=directory) as source,patch('veo_directory.teams',return_value={CHAT}),patch.object(shifts,'request',return_value=[]) as read,patch.object(shifts,'enqueue_scheduled_action',return_value=True) as enqueue:
            self.assertEqual(shifts.queue_availability(now-dt.timedelta(minutes=1),{CHAT}),0)
            source.assert_not_called()
            self.assertEqual(shifts.queue_availability(now,{CHAT}),1)
            self.assertEqual(enqueue.call_args.kwargs['payload']['veo_availability_date'],'2026-11-14')
            self.assertEqual(enqueue.call_args.kwargs['dedupe_key'],f'veo-active:tenant:{CHAT}:2026-11-14')
            read.return_value=[{'poll_id':'existing'}]
            self.assertEqual(shifts.queue_availability(now,{CHAT}),0)
            self.assertEqual(enqueue.call_count,1)
            directory['teams'][0]['telegram_groups']=[]
            read.return_value=[]
            self.assertEqual(shifts.queue_availability(now,{CHAT}),0)

    def test_poll_delivery_uses_normal_checkpoint_and_registration(self):
        action={'id':1,'chat_id':CHAT,'payload':{'veo_availability_date':'2026-11-14','veo_tenant_id':'tenant'}}
        with patch.dict(os.environ,ENV),patch('cloud_store.claim_scheduled_actions',return_value=[action]),patch('cloud_store._update_claim',return_value=True),patch('cloud_store.finish_scheduled_action',return_value=True) as finish,patch.object(shifts,'send_availability',return_value={'message_id':77,'poll':{'id':'poll'}}) as send,patch.object(shifts,'register_availability') as register:
            self.assertEqual(workspace.deliver({CHAT}),(1,1,0))
            send.assert_called_once()
            register.assert_called_once()
            self.assertEqual(finish.call_args.kwargs['telegram_message_id'],77)

    def test_votes_are_saved_in_new_client_mode(self):
        tomorrow=str(dt.datetime.now(workforce.MANILA).date()+dt.timedelta(days=1))
        with patch.dict(os.environ,ENV),patch.object(workforce,'request',side_effect=[[{'poll_id':'poll','chat_id':CHAT,'work_date':tomorrow}],[{'id':1}]]) as query:
            workforce.observe_vote({'update_id':10,'poll_answer':{'poll_id':'poll','user':{'id':42,'is_bot':False},'option_ids':[0]}},{CHAT})
        self.assertTrue(query.call_args.args[1]['payload']['active'])
        self.assertEqual(query.call_args.args[1]['payload']['update_id'],10)
