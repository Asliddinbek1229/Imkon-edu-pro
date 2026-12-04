"""To'lov webhooki: xatodan keyin takror ishlanadi, muvaffaqiyatdan keyin — yo'q.

    python -m unittest tests.unit.test_payment_server

Baza va Telegram soxta — tarmoqqa chiqmaydi.
"""

import json
import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch


def _load():
    fake_loader = types.ModuleType("loader")
    fake_loader.bot, fake_loader.db = MagicMock(), MagicMock()
    fake_config = types.ModuleType("data.config")
    fake_config.BOT_PAYMENT_SERVER_SECRET = "s"
    fake_gifts = types.ModuleType("utils.misc.gifts")
    fake_gifts.deliver_course_gifts = AsyncMock()
    for name in ("utils", "utils.misc", "data"):
        sys.modules.setdefault(name, types.ModuleType(name))
    with patch.dict(sys.modules, {"loader": fake_loader, "data.config": fake_config, "utils.misc.gifts": fake_gifts}):
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parents[2] / "utils" / "misc" / "payment_server.py"
        spec = importlib.util.spec_from_file_location("payment_server_under_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


server = _load()


class FakeDb:
    def __init__(self):
        self.events = set()
        self.approve = AsyncMock(return_value=None)
        self.approved_before = False

    async def try_claim_webhook_event(self, key, payload):
        if key in self.events:
            return False
        self.events.add(key)
        return True

    async def release_webhook_event(self, key):
        self.events.discard(key)

    async def is_click_order_approved(self, order_id):
        return self.approved_before

    async def approve_click_purchase(self, **kwargs):
        return await self.approve(**kwargs)

    async def approve_early_repayment(self, **kwargs):
        return None

    async def approve_installment_by_click(self, **kwargs):
        return None


class WebhookTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = FakeDb()
        for target in (patch.object(server, "db", self.db),
                       patch.object(server, "_notify_regular_approved", AsyncMock())):
            target.start()
            self.addCleanup(target.stop)

    async def call(self, secret="s"):
        request = MagicMock()
        request.headers = {"X-Bot-Secret": secret}
        request.json = AsyncMock(return_value={"click_order_id": 7, "invite_link": ""})
        response = await server.handle_purchase_confirm(request)
        return response.status, json.loads(response.body)

    async def test_db_error_is_retried(self):
        self.db.approve.side_effect = RuntimeError
        self.assertEqual((await self.call())[0], 500)
        self.db.approve.side_effect = None
        self.db.approve.return_value = {"id": 1}
        self.assertEqual(await self.call(), (200, {"success": True, "purchase_id": 1}))

    async def test_duplicate_is_processed_once(self):
        self.db.approve.return_value = {"id": 1}
        await self.call()
        self.assertEqual((await self.call())[1]["note"], "already_processed")
        self.assertEqual(self.db.approve.await_count, 1)

    async def test_unknown_order_is_retried_later(self):
        self.assertFalse((await self.call())[1]["success"])
        self.assertEqual(self.db.events, set())

    async def test_approved_by_polling(self):
        self.db.approved_before = True
        self.assertTrue((await self.call())[1]["success"])

    async def test_wrong_secret(self):
        self.assertEqual((await self.call("x"))[0], 403)


if __name__ == "__main__":
    unittest.main()
