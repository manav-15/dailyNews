"""Coverage for scheduled refreshes and Expo push delivery."""
import importlib
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
MODULES = ("config", "db", "models", "cache", "notifications", "main")


class ScheduledRefreshTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.old_env = {key: os.environ.get(key) for key in ("DATABASE_URL", "API_KEY", "DIGEST_REFRESH_CRON")}
        os.environ.update(
            DATABASE_URL=f"sqlite:///{Path(self.tempdir.name) / 'digest.db'}",
            API_KEY="test-key",
            DIGEST_REFRESH_CRON="0 13 * * *",
        )
        for name in MODULES:
            sys.modules.pop(name, None)
        self.config = importlib.import_module("config")
        self.main = importlib.import_module("main")
        self.models = importlib.import_module("models")
        self.notifications = importlib.import_module("notifications")
        self.client = TestClient(self.main.app)
        self.client.__enter__()
        self.headers = {"X-API-Key": "test-key"}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.tempdir.cleanup()
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        for name in MODULES:
            sys.modules.pop(name, None)

    def content(self, topics=2):
        return {
            "date": self.main._today(),
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "topics": [{} for _ in range(topics)],
        }

    def register(self, token="ExpoPushToken[device]"):
        response = self.client.put("/push-token", headers=self.headers, json={"token": token})
        self.assertEqual(response.status_code, 204)

    def push_response(self, tickets):
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"data": tickets}
        return response

    def test_shared_completion_caches_and_sends_exact_payload(self):
        self.register()
        digest = self.content()
        with patch.object(self.main, "run_pipeline", return_value=digest), patch.object(
            self.notifications.httpx,
            "post",
            return_value=self.push_response([{"status": "ok"}]),
        ) as post:
            self.main.inflight.acquire(self.main.FIXED_USER_ID)
            self.main._complete_refresh(self.main.FIXED_USER_ID)

        self.assertEqual(self.main.cache.get((self.main.FIXED_USER_ID, digest["date"])), digest)
        post.assert_called_once_with(
            self.config.EXPO_PUSH_URL,
            json=[
                {
                    "channelId": "digest-ready",
                    "to": "ExpoPushToken[device]",
                    "title": "Your DailyNews digest is ready",
                    "body": f"2 topics refreshed for {digest['date']}.",
                    "sound": "default",
                    "data": {"date": digest["date"]},
                }
            ],
            headers=None,
            timeout=10.0,
        )
        self.assertFalse(self.main.inflight.is_active(self.main.FIXED_USER_ID))

    def test_manual_and_scheduled_generation_each_notify_once(self):
        self.register()
        digest = self.content()
        with patch.object(self.main, "run_pipeline", return_value=digest), patch.object(
            self.notifications.httpx,
            "post",
            return_value=self.push_response([{"status": "ok"}]),
        ) as post:
            manual = self.client.post("/refresh", headers=self.headers)
            self.assertEqual(manual.status_code, 202)
            self.main.cache.invalidate((self.main.FIXED_USER_ID, digest["date"]))
            self.main.run_scheduled_refresh()

        self.assertEqual(post.call_count, 2)

    def test_fresh_inflight_failed_and_empty_runs_do_not_notify(self):
        fresh = self.content()
        self.main.cache.set((self.main.FIXED_USER_ID, fresh["date"]), fresh)
        with patch.object(self.notifications.httpx, "post") as post:
            self.assertEqual(self.client.post("/refresh", headers=self.headers).status_code, 200)
            self.main.cache.invalidate((self.main.FIXED_USER_ID, fresh["date"]))
            self.main.inflight.acquire(self.main.FIXED_USER_ID)
            self.assertEqual(self.client.post("/refresh", headers=self.headers).status_code, 202)
            self.main.inflight.release(self.main.FIXED_USER_ID)
            with patch.object(self.main, "run_pipeline", side_effect=RuntimeError("boom")):
                self.assertEqual(self.client.post("/refresh", headers=self.headers).status_code, 202)
        post.assert_not_called()

    def test_device_not_registered_removes_only_invalid_token(self):
        self.register("ExpoPushToken[invalid]")
        self.register("ExpoPushToken[valid]")
        digest = self.content()
        with patch.object(
            self.notifications.httpx,
            "post",
            return_value=self.push_response(
                [
                    {"status": "error", "details": {"error": "DeviceNotRegistered"}},
                    {"status": "error", "details": {"error": "MessageTooBig"}},
                ]
            ),
        ):
            self.main.inflight.acquire(self.main.FIXED_USER_ID)
            with patch.object(self.main, "run_pipeline", return_value=digest):
                self.main._complete_refresh(self.main.FIXED_USER_ID)

        db = self.main.SessionLocal()
        try:
            self.assertEqual([row.token for row in db.query(self.models.PushToken).all()], ["ExpoPushToken[valid]"])
        finally:
            db.close()

    def test_push_provider_failure_keeps_tokens_and_cached_digest(self):
        self.register()
        digest = self.content()
        malformed_response = Mock()
        malformed_response.raise_for_status.return_value = None
        malformed_response.json.return_value = {}
        with patch.object(self.main, "run_pipeline", return_value=digest), patch.object(
            self.notifications.httpx,
            "post",
            return_value=malformed_response,
        ):
            self.main.inflight.acquire(self.main.FIXED_USER_ID)
            self.main._complete_refresh(self.main.FIXED_USER_ID)

        self.assertEqual(self.main.cache.get((self.main.FIXED_USER_ID, digest["date"])), digest)
        db = self.main.SessionLocal()
        try:
            self.assertEqual(db.query(self.models.PushToken).count(), 1)
        finally:
            db.close()

    def test_push_token_api_is_validated_and_idempotent(self):
        self.register()
        self.register()
        self.assertEqual(
            self.client.put("/push-token", headers=self.headers, json={"token": "not-an-expo-token"}).status_code,
            422,
        )
        db = self.main.SessionLocal()
        try:
            self.assertEqual(db.query(self.models.PushToken).count(), 1)
        finally:
            db.close()
        self.assertEqual(
            self.client.request(
                "DELETE",
                "/push-token",
                headers=self.headers,
                json={"token": "ExpoPushToken[missing]"},
            ).status_code,
            204,
        )
        self.assertEqual(
            self.client.request(
                "DELETE",
                "/push-token",
                headers=self.headers,
                json={"token": "ExpoPushToken[device]"},
            ).status_code,
            204,
        )

    def test_default_cron_and_invalid_startup(self):
        trigger = self.main.CronTrigger.from_crontab(self.config.DIGEST_REFRESH_CRON, timezone=timezone.utc)
        next_fire = trigger.get_next_fire_time(None, datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(next_fire.hour, 13)
        self.assertEqual(next_fire.minute, 0)

        env = os.environ | {"DIGEST_REFRESH_CRON": "invalid cron"}
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "from fastapi.testclient import TestClient; from main import app; "
                "\nwith TestClient(app): pass",
            ],
            cwd=BACKEND_DIR,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Wrong number of fields", result.stderr)


if __name__ == "__main__":
    unittest.main()
