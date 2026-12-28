import json
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from api import messages, status, webhook
from cloud_http import delivery_paused
from test_wsgi import call_app


class DeploymentPauseTests(unittest.TestCase):
    def test_hosted_missing_or_invalid_flag_blocks_work(self):
        with patch.dict(os.environ, {"VERCEL": "1"}, clear=True):
            self.assertTrue(delivery_paused())
            self.assertEqual(call_app("/api/health"), (503, {"ok": False, "paused": True}))
            for flag in ("", "true", "unexpected"):
                os.environ["VEO_DELIVERY_PAUSED"] = flag
                self.assertTrue(delivery_paused())
            os.environ["VEO_DELIVERY_PAUSED"] = "false"
            self.assertFalse(delivery_paused())

    def test_direct_handlers_stop_before_storage_and_webhook_processing(self):
        for module, method in [(messages, "do_GET"), (status, "do_GET"), (webhook, "do_POST")]:
            with self.subTest(module=module.__name__), patch.dict(os.environ, {"VEO_DELIVERY_PAUSED": "true"}), \
                    patch.object(module, "send_json") as send, patch.object(module, "allowed_chat_ids") as groups:
                request = MagicMock()
                getattr(module.handler, method)(request)
                send.assert_called_once_with(request, 503, {"ok": False, "paused": True})
                groups.assert_not_called()
                request.rfile.read.assert_not_called()

    def test_paused_release_has_no_jobs_and_preserves_build_gate(self):
        root = Path(__file__).resolve().parents[1]
        active = json.loads((root / "vercel.json").read_text())
        paused = json.loads((root / "vercel.paused.json").read_text())
        scheduled = root / "vercel.scheduled.json"
        original = json.loads(scheduled.read_text())
        self.assertEqual(paused, {**original, "crons": []})
        self.assertEqual(paused["buildCommand"], "uv run --frozen python validate_project.py")
        self.assertEqual(paused["framework"], "python")
        self.assertEqual(set(paused["functions"]), {"app.py"})
        self.assertIs(paused["git"]["deploymentEnabled"], True)
        # Vercel adds these two fields when materializing the build config.
        self.assertEqual(active.pop("name", "veo-jaucian2"), "veo-jaucian2")
        self.assertEqual(active.pop("version", 2), 2)
        self.assertEqual(active, paused)
