"""Offline WSGI checks for the archive and freebie summaries."""

import json
import os
import unittest
from unittest.mock import MagicMock, patch

import app


class ReadRouteTests(unittest.TestCase):
    def request(self, path, *, signed=True, query="", method="GET"):
        start = MagicMock()
        env = {"PATH_INFO": path, "REQUEST_METHOD": method, "QUERY_STRING": query}
        if signed:
            env["HTTP_AUTHORIZATION"] = "Bearer fixture-key"
        with patch.dict(os.environ, {"INSIGHTS_API_KEY": "fixture-key"}):
            body = b"".join(app.app(env, start))
        status, headers = start.call_args.args
        self.assertEqual(dict(headers)["Cache-Control"], "no-store")
        return int(status.split()[0]), json.loads(body)

    def test_read_routes_require_authorization_before_group_lookup(self):
        with patch.object(app, "allowed_chat_ids") as allowed:
            for path in ("/api/messages", "/api/freebies/status"):
                self.assertEqual(self.request(path, signed=False)[0], 401)
                self.assertEqual(self.request(path, method="POST")[0], 405)
            allowed.assert_not_called()

    def test_message_filters_respect_the_approved_group_and_limit(self):
        with patch.object(app, "allowed_chat_ids", return_value={-5}), patch.object(
            app, "archive_messages", return_value=[]
        ) as read:
            self.assertEqual(self.request("/api/messages", query="group=-6")[0], 403)
            self.assertEqual(self.request("/api/messages", query="limit=501")[0], 400)
            read.assert_not_called()
            result = self.request("/api/messages", query="group=-5&limit=25&q=test")
            self.assertEqual(result, (200, {"ok": True, "messages": []}))
            self.assertEqual(read.call_args.args[0], {-5})
            self.assertEqual(read.call_args.kwargs["group"], -5)
            self.assertEqual(read.call_args.kwargs["limit"], 25)
            self.assertEqual(read.call_args.kwargs["query"], "test")

    def test_freebie_status_scopes_results_and_reports_an_outage(self):
        with patch.object(app, "allowed_chat_ids", return_value={-5}), patch.object(
            app, "freebie_status", return_value=[]
        ) as read:
            self.assertEqual(self.request("/api/freebies/status"), (200, {"ok": True, "groups": []}))
            self.assertEqual(read.call_args.args[0], {-5})
            read.side_effect = RuntimeError("offline")
            self.assertEqual(self.request("/api/freebies/status"), (503, {"ok": False}))
