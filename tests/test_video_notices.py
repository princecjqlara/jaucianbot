import datetime as dt
import os
import unittest
import uuid
from unittest.mock import patch

import veo_intake as intake
from daily_automation import GROUPS


class VideoNotices(unittest.TestCase):
    def test_assignment_rechecked_and_checkpoint_reused(self):
        chat = next(iter(GROUPS))
        tenant, notice = str(uuid.uuid4()), str(uuid.uuid4())
        item = {"notice_id": notice, "chat_id": chat, "telegram_user_id": 42}
        env = {"VEO_WORKSPACE_ENABLED": "true", "VEO_VIDEO_NOTICES": "true",
               "VEO_TELEGRAM_INTAKE_ENABLED": "true", "VEO_WORKSPACE_TENANT_ID": tenant,
               "VEO_WORKSPACE_URL": "https://veo.example"}
        with (patch.dict(os.environ, env),
              patch("automation_controls.new_clients_enabled", return_value=True),
              patch("veo_directory.teams", return_value=[chat]),
              patch("veo_directory.verify_identity") as verify,
              patch("telegram_sender.telegram_call", return_value={"message_id": 77}) as post,
              patch.object(intake, "recover_acknowledged_notices"),
              patch.object(intake, "retire_expired_replies"),
              patch.object(intake, "request", return_value=[]),
              patch.object(intake, "enqueue_scheduled_action", return_value=True) as queue,
              patch.object(intake, "call") as bridge):
            bridge.side_effect = [{"offers": [], "notices": []}, {"items": [item]},
                                  dict(item, text="Video approved"), {"acknowledged": True},
                                  dict(item, telegram_user_id=88)]
            self.assertEqual(intake.queue(dt.datetime.now(dt.timezone.utc), {chat}), 1)
            action = queue.call_args.kwargs
            self.assertTrue(action["payload"]["veo_video_notice"])
            self.assertEqual(intake.send(action)["message_id"], 77)
            verify.assert_called_once_with(chat, 42)
            self.assertIn("https://veo.example/dashboard/video", str(post.call_args))
            intake.acknowledge_delivery(action, 77)
            self.assertEqual(bridge.call_args.args[0], "video_ack")
            with self.assertRaises(intake.IntakeScopeChanged):
                intake.send(action)
            self.assertEqual(post.call_count, 1)
