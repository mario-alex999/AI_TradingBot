"""Per-person Telegram: linking a chat, routing a person's trades there, and Approve / Reject buttons.

Telegram itself is faked (FakeBot records every Bot API call). Module 07 is real; Module 06 is the harness's FakeRisk.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from m07_harness import PASSWORD
from pydantic import SecretStr
from sqlalchemy import select

from aurum.approvals.db_models import ApprovalDecision, NotificationDelivery
from aurum.approvals.telegram import TelegramService, fingerprint
from aurum.approvals.worker import Worker
from aurum.auth.db_models import TelegramLink

SECRET = "test-webhook-secret"
CLINTON_TG, OTHER_TG = 7001, 7002


class FakeBot:
    def __init__(self, webhook: str = ""):
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.webhook = webhook
        self.next_id = 100

    def configured(self) -> bool:
        return True

    def call(self, method: str, payload: dict[str, Any]) -> Any:
        self.calls.append((method, payload))
        if method == "getMe":
            return {"username": "aurum_test_bot"}
        if method == "getWebhookInfo":
            return {"url": self.webhook, "allowed_updates": ["message", "callback_query"]}
        if method == "setWebhook":
            self.webhook = payload["url"]
            return True
        if method == "sendMessage":
            self.next_id += 1
            return {"message_id": self.next_id}
        return True

    def sent(self, method: str = "sendMessage") -> list[dict[str, Any]]:
        return [p for m, p in self.calls if m == method]


@pytest.fixture
def tg(h):
    s = h.settings
    s.notify_telegram_enabled = True
    s.telegram_bot_token = SecretStr("123:abc")
    s.telegram_chat_id = "-100shared"
    s.telegram_webhook_secret = SecretStr(SECRET)
    s.telegram_webhook_url = None
    s.aurum_internal_base_url = "https://api.example.test/api/v1"
    s.aurum_dashboard_url = "https://dash.example.test"
    s.telegram_link_code_minutes = 10
    h.user("clinton", "admin", ["486472520"])
    h.user("mario", "admin", ["492093735"])
    bot = FakeBot()
    return TelegramService(h.svc, s, bot=bot, clock=h.clock), bot


def start(svc: TelegramService, code: str, tg_user: int = CLINTON_TG, chat_type: str = "private") -> dict[str, Any]:
    return svc.handle({"update_id": 1, "message": {"message_id": 1, "text": f"/start {code}",
                                                   "chat": {"id": tg_user, "type": chat_type},
                                                   "from": {"id": tg_user, "first_name": "Clinton"}}})


def press(svc: TelegramService, data: str, tg_user: int = CLINTON_TG, chat: int | None = None, n: int = 1) -> dict[str, Any]:
    return svc.handle({"update_id": 2, "callback_query": {"id": f"cq-{data}-{n}", "data": data, "from": {"id": tg_user},
                                                          "message": {"message_id": 55, "chat": {"id": chat or tg_user}}}})


def link_clinton(h, svc) -> None:
    code = svc.create_code(h.users["clinton"])["code"]
    assert start(svc, code)["action"] == "linked"


def clinton_trade(h) -> str:
    h.risk.account = "486472520"
    return h.ingest(1)["approval_id"]


def test_link_code_sets_webhook_once_and_links_only_from_a_private_chat(h, tg):
    svc, bot = tg
    out = svc.create_code(h.users["clinton"])
    assert out["link"] == f"https://t.me/aurum_test_bot?start={out['code']}"
    hook = bot.sent("setWebhook")
    assert hook and hook[0]["url"] == "https://api.example.test/api/v1/telegram/webhook" and hook[0]["secret_token"] == SECRET
    assert start(svc, out["code"], chat_type="group") == {"handled": False}          # groups are never linked
    assert start(svc, out["code"])["action"] == "linked"
    assert start(svc, out["code"], tg_user=OTHER_TG)["action"] == "link_refused"   # one use only
    assert svc.status(h.users["clinton"])["linked"] is True
    svc.create_code(h.users["clinton"])
    assert len(bot.sent("setWebhook")) == 1


def test_expired_code_and_foreign_webhook_are_refused(h, tg):
    svc, bot = tg
    code = svc.create_code(h.users["clinton"])["code"]
    h.clock.advance(minutes=11)
    assert start(svc, code)["action"] == "link_refused"
    other = TelegramService(h.svc, h.settings, bot=FakeBot(webhook="https://elsewhere.example/hook"), clock=h.clock)
    from aurum.approvals.telegram import TelegramError
    with pytest.raises(TelegramError) as e:
        other.create_code(h.users["clinton"])
    assert e.value.code == "TELEGRAM_WEBHOOK_UNAVAILABLE"
    assert not other.bot.sent("setWebhook")


def test_linked_person_gets_their_own_trades_with_buttons_and_others_keep_the_shared_chat(h, tg):
    svc, bot = tg
    link_clinton(h, svc)
    aid = clinton_trade(h)
    with h.svc.repo.read() as s:
        rows = s.execute(select(NotificationDelivery).where(NotificationDelivery.channel == "telegram")).scalars().all()
        by_user = {r.user_id for r in rows}
    assert h.users["clinton"].id in by_user and h.users["mario"].id not in by_user     # mario's account is another one
    shared: list[tuple[str | None, str]] = []

    class Shared:
        name = "telegram"

        def configured(self) -> bool:
            return True

        def send(self, to, subject, body):
            shared.append((to, subject))

    out = Worker(h.svc, h.settings, channels={"telegram": Shared()}, telegram=svc).deliver_notifications()
    assert out["failed"] == 0
    mine = [p for p in bot.sent() if p["chat_id"] == CLINTON_TG and "reply_markup" in p]
    assert len(mine) == 1
    text, buttons = mine[0]["text"], mine[0]["reply_markup"]["inline_keyboard"][0]
    assert "Trade waiting for your approval" in text and "Account 486472520" in text and "BUY EURUSD" in text
    assert f"https://dash.example.test/approvals/{aid}" in text
    assert [b["callback_data"] for b in buttons] == [f"a:{aid}", f"r:{aid}"]
    assert len(shared) == 1                                       # unlinked people (alice, tom ...) share one message


def test_approve_takes_two_presses_and_goes_through_module_07(h, tg):
    svc, bot = tg
    link_clinton(h, svc)
    aid = clinton_trade(h)
    assert press(svc, f"a:{aid}")["action"] == "confirm_shown"
    edit = bot.sent("editMessageText")[-1]
    confirm = edit["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert confirm.startswith(f"c:{aid}:") and len(confirm) <= 64
    out = press(svc, confirm)
    assert out["action"] == "approved" and out["status"] == "EXECUTION_PENDING"
    with h.svc.repo.read() as s:
        dec = s.execute(select(ApprovalDecision).where(ApprovalDecision.approval_id == aid)).scalar_one()
        assert dec.method == "telegram" and dec.username == "clinton" and dec.decision == "APPROVED"
    assert press(svc, confirm, n=2)["action"] == "already_decided"  # a second press decides nothing


def test_confirm_is_refused_when_the_trade_changed(h, tg):
    svc, bot = tg
    link_clinton(h, svc)
    aid = clinton_trade(h)
    press(svc, f"a:{aid}")
    v = h.svc.detail(aid, h.users["clinton"])["request"]
    stale = f"c:{aid}:{'0' * 16}"
    assert stale != f"c:{aid}:{fingerprint(v)}"
    assert press(svc, stale)["action"] == "changed"
    assert h.view(aid)["status"] == "UNDER_REVIEW"


def test_module_07_checks_still_apply(h, tg):
    svc, bot = tg
    link_clinton(h, svc)
    aid = clinton_trade(h)
    press(svc, f"a:{aid}")
    confirm = bot.sent("editMessageText")[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    h.risk.quote_age = timedelta(minutes=10)                          # stale market data: Module 07 refuses
    out = press(svc, confirm)
    assert out == {"handled": True, "action": "refused", "code": "APPROVAL_CHECKS_FAILED"}
    assert h.view(aid)["status"] == "UNDER_REVIEW"


def test_reject_with_a_reason(h, tg):
    svc, bot = tg
    link_clinton(h, svc)
    aid = clinton_trade(h)
    assert press(svc, f"r:{aid}")["action"] == "reasons_shown"
    rows = bot.sent("editMessageText")[-1]["reply_markup"]["inline_keyboard"]
    first = rows[0][0]["callback_data"]
    assert first == f"x:{aid}:0"
    assert press(svc, first)["action"] == "rejected"
    assert h.view(aid)["status"] == "REJECTED"


def test_presses_from_anyone_else_decide_nothing(h, tg):
    svc, bot = tg
    link_clinton(h, svc)
    aid = clinton_trade(h)
    assert press(svc, f"a:{aid}", tg_user=OTHER_TG)["action"] == "not_linked"          # unknown Telegram user
    assert press(svc, f"a:{aid}", chat=-100999)["action"] == "not_linked"               # linked user, other chat
    # mario (account 492093735) links his own chat but cannot see or decide Clinton's trade
    code = svc.create_code(h.users["mario"])["code"]
    assert start(svc, code, tg_user=OTHER_TG)["action"] == "linked"
    assert press(svc, f"a:{aid}", tg_user=OTHER_TG)["action"] == "not_found"
    assert h.view(aid)["status"] == "PENDING"


def test_no_buttons_without_the_webhook_secret(h, tg):
    svc, bot = tg
    link_clinton(h, svc)
    h.settings.telegram_webhook_secret = None
    aid = clinton_trade(h)
    Worker(h.svc, h.settings, channels={}, telegram=svc).deliver_notifications()
    mine = [p for p in bot.sent() if p["chat_id"] == CLINTON_TG and "approval" in p["text"].lower()]
    assert mine and all("reply_markup" not in p for p in mine)
    assert press(svc, f"a:{aid}")["action"] == "disabled"


def test_unlink_from_telegram_and_from_the_dashboard(h, tg):
    svc, bot = tg
    link_clinton(h, svc)
    svc.handle({"message": {"text": "/unlink", "chat": {"id": CLINTON_TG, "type": "private"}, "from": {"id": CLINTON_TG}}})
    with h.svc.repo.read() as s:
        assert s.get(TelegramLink, h.users["clinton"].id) is None
    link_clinton(h, svc)
    assert svc.unlink(h.users["clinton"]) == {"linked": False}
    assert svc.status(h.users["clinton"])["linked"] is False


# ---- HTTP -------------------------------------------------------------------------------------------------------------------
@pytest.fixture
def api(h, tg):
    from aurum.api.app import create_app
    from aurum.config import Settings
    svc, bot = tg
    settings = Settings(_env_file=None, database_url="sqlite://", api_cors_origins=["http://localhost:5173"],
                        telegram_bot_token="123:abc", telegram_webhook_secret=SECRET)
    app = create_app(settings=settings, engine=h.engine, auth_service=h.auth, approval_service=h.svc)
    app.state.telegram_service = lambda: svc
    return TestClient(app), svc


def test_webhook_needs_the_secret_and_link_needs_a_signed_in_person(api, h):
    client, svc = api
    assert client.post("/api/v1/telegram/webhook", json={"update_id": 1}).status_code == 401
    assert client.post("/api/v1/telegram/webhook", json={"update_id": 1},
                       headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"}).status_code == 401
    ok = client.post("/api/v1/telegram/webhook", json={"update_id": 1},
                     headers={"X-Telegram-Bot-Api-Secret-Token": SECRET})
    assert ok.status_code == 200 and ok.json() == {"ok": True}
    assert client.get("/api/v1/telegram/link").status_code == 401
    r = client.post("/api/v1/auth/login", json={"username": "clinton", "password": PASSWORD})
    hdr = {"X-CSRF-Token": r.json()["csrfToken"]}
    st = client.get("/api/v1/telegram/link")
    assert st.status_code == 200 and st.json()["linked"] is False and st.json()["accountScope"] == ["486472520"]
    assert client.post("/api/v1/telegram/link").status_code == 403                      # CSRF required
    code = client.post("/api/v1/telegram/link", headers=hdr)
    assert code.status_code == 200 and code.json()["link"].startswith("https://t.me/aurum_test_bot?start=")
    token, _ = h.auth.create_service_token("svc-tg", "test", ["approvals:view"])
    assert client.post("/api/v1/telegram/link", headers={"Authorization": f"Bearer {token}"}).status_code == 403


def test_review_warnings_are_shown_and_acknowledged_by_confirm(h, tg):
    svc, bot = tg
    link_clinton(h, svc)
    h.risk.decision = "REVIEW"
    h.risk.warnings = [{"rule_id": "R031", "message": "Spread is wide", "severity": "warning"}]
    aid = clinton_trade(h)
    press(svc, f"a:{aid}")
    edit = bot.sent("editMessageText")[-1]
    assert "R031" in edit["text"] and "acknowledges" in edit["text"]
    out = press(svc, edit["reply_markup"]["inline_keyboard"][0][0]["callback_data"])
    assert out["action"] == "approved"
    with h.svc.repo.read() as s:
        assert s.execute(select(ApprovalDecision.acknowledged_warnings)).scalar_one() == ["R031"]


def test_late_tap_approves_after_a_fresh_module06_check(h, tg):
    """Pressing Approve 40 minutes after the request arrived: with review.auto_revalidate_on_approve the risk check is
    redone at that moment instead of the approval being refused for an assessment older than 300 s."""
    svc, bot = tg
    with h.svc.repo.write() as s:
        p, _ = h.svc._policy(s)
    p = p.model_copy(deep=True)
    p.review.auto_revalidate_on_approve = True
    p.expiry.until_idea_expiry = True
    h.svc.update_policy({"policy": p.dump(), "reason": "Early approval test"}, h.users["alice"], None)
    link_clinton(h, svc)
    aid = clinton_trade(h)
    h.clock.advance(minutes=40)
    press(svc, f"a:{aid}")
    confirm = bot.sent("editMessageText")[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    out = press(svc, confirm)
    assert out["action"] == "approved" and out["status"] == "EXECUTION_PENDING"


def test_near_entry_reminder_comes_with_buttons(h, tg):
    from decimal import Decimal

    from test_price_levels import FakePrices
    svc, bot = tg
    with h.svc.repo.write() as s:
        p, _ = h.svc._policy(s)
    p = p.model_copy(deep=True)
    p.review.near_entry_alert_fraction = Decimal("0.5")
    h.svc.update_policy({"policy": p.dump(), "reason": "Near-entry reminder test"}, h.users["alice"], None)
    h.svc.prices = FakePrices(h)
    link_clinton(h, svc)
    aid = clinton_trade(h)
    h.svc.prices.bid, h.svc.prices.ask = Decimal("1.10050"), Decimal("1.10060")
    assert h.svc.expire_due()["near_entry"] == 1
    Worker(h.svc, h.settings, channels={}, telegram=svc).deliver_notifications()
    mine = [m for m in bot.sent() if m["chat_id"] == CLINTON_TG and "near the entry" in m["text"]]
    assert len(mine) == 1 and mine[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"a:{aid}"
