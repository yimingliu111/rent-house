"""Room-bound tenant sessions and independently signed-in management sessions."""
import json
from pathlib import Path
from unittest.mock import patch

from backend.auth import AuthError, AuthService, SESSION_SECONDS
from tests.support import RepairCase


class LoginTests(RepairCase):
    def setUp(self):
        super().setUp()
        self.rooms = self.store.fixture["rooms"]
        self.auth = AuthService(self.path, self.rooms)
        accounts = json.loads(Path(str(self.path) + ".accounts.json").read_text(encoding="utf-8"))
        self.manager = accounts["manager"]
        self.passwords = accounts["residents"]
        self.room, self.other = list(self.passwords)[:2]

    def resident_login(self, room, password):
        return self.auth.login("resident", {"room": room, "password": password})

    def test_room_selection_requires_its_own_password_after_restart(self):
        self.auth = AuthService(self.path, self.rooms)
        with self.assertRaises(AuthError):
            self.resident_login(self.other, self.passwords[self.room])
        _, user = self.resident_login(self.room, self.passwords[self.room])
        self.assertEqual((user["role"], user["room"]), ("resident", self.room))

    def test_portals_can_share_a_browser_and_log_out_independently(self):
        tenant_token, tenant = self.resident_login(self.room, self.passwords[self.room])
        admin_token, admin = self.auth.login("manager", self.manager)
        cookies = {"resident": tenant_token, "manager": admin_token}
        self.assertEqual(self.auth.resolve("resident", cookies)[1], tenant)
        self.assertEqual(self.auth.resolve("manager", cookies)[1], admin)
        with self.assertRaises(AuthError):
            self.auth.resolve(None, cookies)
        self.auth.logout("manager", admin_token)
        self.assertIsNone(self.auth.resolve("manager", cookies)[1])
        self.assertEqual(self.auth.resolve("resident", cookies)[1], tenant)

    def test_expired_tenant_session_requires_login(self):
        with patch("backend.auth.time.monotonic", return_value=100):
            token, _ = self.resident_login(self.room, self.passwords[self.room])
        with patch("backend.auth.time.monotonic", return_value=101 + SESSION_SECONDS):
            self.assertIsNone(self.auth.resolve("resident", {"resident": token})[1])
