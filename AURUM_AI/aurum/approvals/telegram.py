"""Per-person Telegram for Module 07: link a chat, receive approval requests there, approve or reject with buttons.

How it fits (docs/module07/TELEGRAM.md):

* **Linking.** A signed-in person asks for a one-time code (``POST /api/v1/telegram/link``) and sends it to the bot
  (``/start <code>``, in a private chat). Their Telegram user id and chat are then stored in ``telegram_links``.
  Only the code's hash is stored; a code works once and for a few minutes.
* **Messages.** Notifications for a linked person go to their own chat instead of the shared ``TELEGRAM_CHAT_ID``.
  Recipients are still chosen by Module 07 (each person only for the trading accounts they may use), so a person
  limited to one account receives only that account's trades. Unlinked people keep the shared chat as before.
* **Buttons.** New approval requests (and "expiring soon" reminders) carry Approve / Reject buttons when the webhook
  secret is configured. A press is accepted only from the linked Telegram user in the linked chat, and is decided by
  Module 07's own ``approve`` / ``reject`` with every dashboard check (risk still valid, fresh quote, no lock, account
  permission, idea version, ...). Approve takes two presses: the first shows the exact values, the second confirms
  exactly those values; if anything changed in between, nothing is approved and the new values are shown instead.
* **Nothing else.** This module never places, modifies or closes an order, and never talks to MT5 or the broker. An
  approved trade still goes through Module 07's final validation and Module 09's checks at the moment of sending.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select

from aurum.auth import roles as perm
from aurum.auth.db_models import TelegramLink, TelegramLinkCode, User
from aurum.auth.passwords import token_hash
from aurum.auth.roles import Role, permissions_for
from aurum.auth.service import Principal

log = logging.getLogger("aurum.telegram")
API = "https://api.telegram.org"
BUTTON_EVENTS = frozenset({"approval.requested", "approval.expiring_soon", "approval.near_entry"})


class TelegramError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---- Bot API ---------------------------------------------------------------------------------------------------------------
class TelegramBot:
    """Minimal Bot API client. The token is part of the URL, so errors only ever carry the exception type."""

    def __init__(self, settings: Any, opener: Callable[..., Any] | None = None):
        self.s = settings
        self.opener = opener or urllib.request.urlopen

    def configured(self) -> bool:
        t = getattr(self.s, "telegram_bot_token", None)
        return bool(t is not None and t.get_secret_value())

    def call(self, method: str, payload: dict[str, Any]) -> Any:
        if not self.configured():
            raise TelegramError(503, "TELEGRAM_NOT_CONFIGURED", "TELEGRAM_BOT_TOKEN is not set on the server.")
        url = f"{API}/bot{self.s.telegram_bot_token.get_secret_value()}/{method}"
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
        try:
            with self.opener(req, timeout=15) as resp:
                body = json.loads(resp.read() or b"{}")
        except Exception as exc:  # noqa: BLE001 - never let the token reach a message or log
            raise RuntimeError(f"Telegram {method} failed: {type(exc).__name__}") from None
        if not body.get("ok"):
            raise RuntimeError(f"Telegram {method} refused: {str(body.get('description') or '')[:200]}")
        return body.get("result")


# ---- message text ----------------------------------------------------------------------------------------------------------
def num(v: Any) -> str:
    if v is None:
        return "-"
    d = v if isinstance(v, Decimal) else Decimal(str(v))
    s = format(d.normalize(), "f")
    return s if s not in ("-0",) else "0"


def warning_ids(v: dict[str, Any]) -> list[str]:
    return sorted({str(w.get("rule_id")) for w in v.get("risk_warnings") or [] if w.get("rule_id")})


def fingerprint(v: dict[str, Any]) -> str:
    """Binds a Confirm button to exactly the values shown with it."""
    parts = [v["approval_id"], v["version"], v.get("evidence_hash"), v["symbol"], v["direction"], num(v["entry"]),
             num(v["stop_loss"]), num(v["take_profit"]), num(v.get("position_size")), num(v.get("risk_amount")),
             ",".join(warning_ids(v))]
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


def _when(v: Any) -> str:
    if isinstance(v, datetime):
        return v.astimezone(UTC).strftime("%H:%M UTC")
    return str(v or "-")


def request_text(v: dict[str, Any], dashboard_url: str | None, heading: str) -> str:
    lines = [heading, "",
             f"{v['direction']} {v['symbol']} · {v['strategy']} on {v['timeframe']}",
             f"Account {v.get('account_login') or '-'}",
             f"Entry {num(v['entry'])}   SL {num(v['stop_loss'])}   TP {num(v['take_profit'])}",
             f"Size {num(v.get('position_size'))} lots · risk {num(v.get('risk_amount'))}"
             + (f" ({num(v.get('risk_pct'))}%)" if v.get("risk_pct") is not None else "")
             + (f" · R:R {num(v.get('risk_reward'))}" if v.get("risk_reward") is not None else ""),
             f"Module 06 risk decision: {v['risk_decision']}"]
    for w in v.get("risk_warnings") or []:
        lines.append(f"  ! {w.get('rule_id')}: {str(w.get('message') or '')[:160]}")
    if v.get("ai_confidence") is not None:
        lines.append(f"AI confidence {num(v['ai_confidence'])}")
    lines.append(f"Expires {_when(v.get('expires_at'))} · status {v['status']}")
    if dashboard_url:
        lines.append(f"Full evidence: {dashboard_url.rstrip('/')}/approvals/{v['approval_id']}")
    return "\n".join(lines)[:4000]


def request_keyboard(v: dict[str, Any]) -> dict[str, Any] | None:
    if v["status"] not in ("PENDING", "UNDER_REVIEW"):
        return None
    row = []
    if v.get("can_approve"):
        row.append({"text": "✅ Approve", "callback_data": f"a:{v['approval_id']}"})
    row.append({"text": "❌ Reject", "callback_data": f"r:{v['approval_id']}"})
    return {"inline_keyboard": [row]}


# ---- service ---------------------------------------------------------------------------------------------------------------
class TelegramService:
    def __init__(self, approvals: Any, settings: Any, bot: TelegramBot | None = None,
                 clock: Callable[[], datetime] | None = None, decisions_per_minute: int = 10):
        self.approvals, self.s = approvals, settings
        self.engine = approvals.engine
        self.bot = bot or TelegramBot(settings)
        self.now = clock or approvals.now
        self.limit = decisions_per_minute
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        self._webhook_ok = False
        self._username: str | None = None

    # ---- configuration ---------------------------------------------------------------------------------------------------
    def secret(self) -> str | None:
        v = getattr(self.s, "telegram_webhook_secret", None)
        return v.get_secret_value() if v is not None and v.get_secret_value() else None

    def buttons_enabled(self) -> bool:
        return self.bot.configured() and self.secret() is not None

    def webhook_url(self) -> str:
        url = getattr(self.s, "telegram_webhook_url", None)
        if url:
            return url
        return str(getattr(self.s, "aurum_internal_base_url", "")).rstrip("/") + "/telegram/webhook"

    def secret_ok(self, sent: str | None) -> bool:
        want = self.secret()
        return bool(want and sent and hmac.compare_digest(sent, want))

    def bot_username(self) -> str | None:
        if self._username is None and self.bot.configured():
            try:
                self._username = (self.bot.call("getMe", {}) or {}).get("username")
            except Exception as exc:  # noqa: BLE001 - shown as "unknown"; linking still works with the code
                log.warning("Telegram getMe failed: %s", exc)
        return self._username

    def ensure_webhook(self) -> dict[str, Any]:
        """Points the bot at this API, once. Never replaces a different webhook someone else set on the bot."""
        if not self.buttons_enabled():
            return {"ok": False, "reason": "TELEGRAM_BOT_TOKEN or TELEGRAM_WEBHOOK_SECRET is not set."}
        if self._webhook_ok:
            return {"ok": True}
        want = self.webhook_url()
        info = self.bot.call("getWebhookInfo", {}) or {}
        current = info.get("url") or ""
        if current and current != want:
            return {"ok": False, "reason": "The bot already sends its updates to another address; AURUM did not change it.",
                    "current": current}
        if current != want or "callback_query" not in (info.get("allowed_updates") or ["callback_query"]):
            self.bot.call("setWebhook", {"url": want, "secret_token": self.secret(),
                                         "allowed_updates": ["message", "callback_query"], "drop_pending_updates": True})
        self._webhook_ok = True
        return {"ok": True}

    # ---- links -----------------------------------------------------------------------------------------------------------
    def status(self, who: Principal) -> dict[str, Any]:
        with self.approvals.repo.read() as s:
            link = s.get(TelegramLink, who.id)
            out = {"linked": link is not None, "telegram_name": link.telegram_name if link else None,
                   "linked_at": link.linked_at if link else None}
        out.update({"available": self.bot.configured(), "buttons": self.buttons_enabled(),
                    "can_decide": who.can(perm.DECIDE), "bot_username": self.bot_username() if self.bot.configured() else None,
                    "account_scope": list(who.account_scope) if who.account_scope is not None else None})
        return out

    def create_code(self, who: Principal) -> dict[str, Any]:
        if not who.is_human:
            raise TelegramError(403, "HUMAN_REQUIRED", "Only a signed-in person can link a Telegram chat.")
        if not self.bot.configured():
            raise TelegramError(503, "TELEGRAM_NOT_CONFIGURED", "Telegram is not set up on the server (TELEGRAM_BOT_TOKEN).")
        hook = {"ok": False, "reason": "TELEGRAM_WEBHOOK_SECRET is not set."}
        try:
            hook = self.ensure_webhook()
        except Exception as exc:  # noqa: BLE001 - reported to the person; the link itself still needs the webhook
            hook = {"ok": False, "reason": str(exc)[:200]}
        if not hook.get("ok"):
            raise TelegramError(503, "TELEGRAM_WEBHOOK_UNAVAILABLE",
                                "Telegram cannot reach AURUM yet: " + str(hook.get("reason") or "unknown reason"))
        code = secrets.token_urlsafe(18)
        now = self.now()
        expires = now + timedelta(minutes=int(getattr(self.s, "telegram_link_code_minutes", 10) or 10))
        with self.approvals.repo.write() as s:
            s.execute(delete(TelegramLinkCode).where(TelegramLinkCode.user_id == who.id))
            s.add(TelegramLinkCode(code_hash=token_hash(code), user_id=who.id, created_at=now, expires_at=expires))
        username = self.bot_username()
        return {"code": code, "expires_at": expires, "bot_username": username,
                "link": f"https://t.me/{username}?start={code}" if username else None}

    def unlink(self, who: Principal) -> dict[str, Any]:
        with self.approvals.repo.write() as s:
            link = s.get(TelegramLink, who.id)
            if link is not None:
                s.delete(link)
                self._audit(s, who.username, "telegram.unlinked", who.id, {"telegram_user_id": link.telegram_user_id})
        return {"linked": False}

    def _audit(self, s: Any, actor: str, action: str, user_id: str, details: dict[str, Any]) -> None:
        self.approvals.repo.audit(s, actor=actor, actor_kind="user", action=action, entity_type="telegram_link",
                                  entity_id=user_id, at=self.now(), details=details)

    def principal(self, telegram_user_id: int, chat_id: int) -> Principal | None:
        """The AURUM person behind a button press: only the linked Telegram user, in the linked chat, still active."""
        with self.approvals.repo.read() as s:
            link = s.execute(select(TelegramLink).where(TelegramLink.telegram_user_id == int(telegram_user_id))).scalar_one_or_none()
            if link is None or int(link.chat_id) != int(chat_id):
                return None
            u = s.get(User, link.user_id)
            if u is None or not u.is_active:
                return None
            role = Role(u.role)
            return Principal(id=u.id, username=u.username, display_name=u.display_name, role=role, kind="user",
                             permissions=permissions_for(role),
                             account_scope=tuple(u.account_scope) if u.account_scope is not None else None,
                             extra={"via": "telegram"})

    def chat_for(self, user_id: str) -> int | None:
        with self.approvals.repo.read() as s:
            link = s.get(TelegramLink, user_id)
            return int(link.chat_id) if link else None

    # ---- outgoing notifications (called by the Module 07 delivery step) --------------------------------------------------
    def send_notification(self, user_id: str, chat_id: int, event_type: str, title: str, message: str,
                          approval_id: str | None) -> None:
        text, markup = f"[AURUM] {title}\n\n{message}", None
        if approval_id and event_type in BUTTON_EVENTS:
            who = self._user_principal(user_id)
            if who is not None:
                try:
                    v = self.approvals.detail(approval_id, who)["request"]
                except Exception:  # noqa: BLE001 - fall back to the plain message
                    v = None
                if v is not None:
                    heading = {"approval.requested": "Trade waiting for your approval",
                               "approval.near_entry": "Price is near the entry, still waiting for your approval"}.get(
                        event_type, "Expiring soon, still waiting for your approval")
                    if v["status"] not in ("PENDING", "UNDER_REVIEW"):
                        heading = f"{title} (now {v['status']})"
                    text = request_text(v, getattr(self.s, "aurum_dashboard_url", None), heading)
                    if self.buttons_enabled() and who.can(perm.DECIDE):
                        markup = request_keyboard(v)
                    else:
                        text += "\n\nReview and decide in AURUM."
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True}
        if markup:
            payload["reply_markup"] = markup
        self.bot.call("sendMessage", payload)

    def _user_principal(self, user_id: str) -> Principal | None:
        with self.approvals.repo.read() as s:
            u = s.get(User, user_id)
            if u is None or not u.is_active:
                return None
            role = Role(u.role)
            return Principal(id=u.id, username=u.username, display_name=u.display_name, role=role, kind="user",
                             permissions=permissions_for(role),
                             account_scope=tuple(u.account_scope) if u.account_scope is not None else None,
                             extra={"via": "telegram"})

    # ---- incoming updates ------------------------------------------------------------------------------------------------
    def handle(self, update: dict[str, Any]) -> dict[str, Any]:
        """One Telegram update. Never raises for bad input: Telegram would retry it forever."""
        try:
            if isinstance(update.get("callback_query"), dict):
                return self._callback(update["callback_query"])
            if isinstance(update.get("message"), dict):
                return self._message(update["message"])
        except Exception as exc:
            log.exception("Telegram update failed")
            return {"handled": False, "error": type(exc).__name__}
        return {"handled": False}

    def _say(self, chat_id: int, text: str) -> None:
        try:
            self.bot.call("sendMessage", {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True})
        except Exception as exc:  # noqa: BLE001
            log.warning("Telegram reply failed: %s", exc)

    def _message(self, m: dict[str, Any]) -> dict[str, Any]:
        chat, sender = m.get("chat") or {}, m.get("from") or {}
        if chat.get("type") != "private" or not sender.get("id"):
            return {"handled": False}                 # groups and channels: never linked, never answered
        text = str(m.get("text") or "").strip()
        cmd, _, arg = text.partition(" ")
        cmd = cmd.split("@")[0].lower()
        if cmd == "/start" and arg.strip():
            return self._link(arg.strip(), int(sender["id"]), int(chat["id"]), sender)
        if cmd in ("/unlink", "/stop"):
            with self.approvals.repo.write() as s:
                link = s.execute(select(TelegramLink).where(TelegramLink.telegram_user_id == int(sender["id"]))).scalar_one_or_none()
                if link is not None:
                    u = s.get(User, link.user_id)
                    s.delete(link)
                    self._audit(s, u.username if u else "unknown", "telegram.unlinked", link.user_id,
                                {"telegram_user_id": int(sender["id"]), "from": "telegram"})
            self._say(int(chat["id"]), "This chat is no longer linked to AURUM. You will get no more AURUM messages here.")
            return {"handled": True, "action": "unlinked"}
        linked = self.principal(int(sender["id"]), int(chat["id"]))
        if linked is None:
            self._say(int(chat["id"]), "This chat is not linked to AURUM. Sign in to AURUM, open Settings > Notifications "
                                       "and press \"Link Telegram\".")
        else:
            self._say(int(chat["id"]), f"Linked to AURUM login {linked.username}. Trades waiting for your approval arrive "
                                       "here with Approve and Reject buttons. Send /unlink to stop.")
        return {"handled": True, "action": "help"}

    def _link(self, code: str, tg_user: int, chat_id: int, sender: dict[str, Any]) -> dict[str, Any]:
        now = self.now()
        name = " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x) or None
        if sender.get("username"):
            name = f"{name or ''} @{sender['username']}".strip()
        with self.approvals.repo.write() as s:
            row = s.get(TelegramLinkCode, token_hash(code[:64]))
            if row is None or row.used_at is not None or row.expires_at <= now:
                msg = "This link has expired or was already used. Make a new one in AURUM > Settings > Notifications."
                result = {"handled": True, "action": "link_refused"}
            else:
                other = s.execute(select(TelegramLink).where(TelegramLink.telegram_user_id == tg_user)).scalar_one_or_none()
                u = s.get(User, row.user_id)
                if other is not None and other.user_id != row.user_id:
                    msg = ("This Telegram account is already linked to another AURUM login. Send /unlink first, "
                           "then use the link again.")
                    result = {"handled": True, "action": "link_refused"}
                elif u is None or not u.is_active:
                    msg = "That AURUM login is not active."
                    result = {"handled": True, "action": "link_refused"}
                else:
                    row.used_at = now
                    link = s.get(TelegramLink, row.user_id)
                    if link is None:
                        s.add(TelegramLink(user_id=row.user_id, telegram_user_id=tg_user, chat_id=chat_id,
                                           telegram_name=(name or "")[:128] or None, linked_at=now))
                    else:
                        link.telegram_user_id, link.chat_id, link.linked_at = tg_user, chat_id, now
                        link.telegram_name = (name or "")[:128] or None
                    self._audit(s, u.username, "telegram.linked", u.id, {"telegram_user_id": tg_user})
                    accounts = ", ".join(u.account_scope) if u.account_scope else "every account"
                    msg = (f"Linked to AURUM login {u.username} ({accounts}). Trade signals and trades waiting for your "
                           "approval will arrive here" + (" with Approve and Reject buttons." if self.buttons_enabled()
                                                          and perm.DECIDE in permissions_for(Role(u.role)) else ".")
                           + " Send /unlink to stop.")
                    result = {"handled": True, "action": "linked", "user": u.username}
        self._say(chat_id, msg)
        return result

    def _allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if now - t < 60]
            ok = len(hits) < self.limit
            if ok:
                hits.append(now)
            self._hits[key] = hits
            return ok

    def _answer(self, cq_id: str, text: str, alert: bool = False) -> None:
        try:
            self.bot.call("answerCallbackQuery", {"callback_query_id": cq_id, "text": text[:190], "show_alert": alert})
        except Exception as exc:  # noqa: BLE001
            log.warning("Telegram answerCallbackQuery failed: %s", exc)

    def _edit(self, chat_id: int, message_id: int, text: str, markup: dict[str, Any] | None) -> None:
        payload: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id, "text": text[:4000],
                                   "disable_web_page_preview": True, "reply_markup": markup or {"inline_keyboard": []}}
        try:
            self.bot.call("editMessageText", payload)
        except Exception as exc:  # noqa: BLE001 - e.g. "message is not modified"
            log.info("Telegram editMessageText: %s", exc)

    def _callback(self, cq: dict[str, Any]) -> dict[str, Any]:
        cq_id = str(cq.get("id") or "")
        msg = cq.get("message") or {}
        chat_id, message_id = (msg.get("chat") or {}).get("id"), msg.get("message_id")
        sender = (cq.get("from") or {}).get("id")
        if not (cq_id and chat_id and message_id and sender):
            return {"handled": False}
        if not self.buttons_enabled():
            self._answer(cq_id, "Buttons are switched off on the server. Decide in AURUM.", True)
            return {"handled": True, "action": "disabled"}
        who = self.principal(int(sender), int(chat_id))
        if who is None:
            self._answer(cq_id, "This Telegram account is not linked to an AURUM login in this chat.", True)
            return {"handled": True, "action": "not_linked"}
        if not who.can(perm.DECIDE):
            self._answer(cq_id, "Your AURUM role cannot approve or reject trades.", True)
            return {"handled": True, "action": "forbidden"}
        if not self._allow(who.id):
            self._answer(cq_id, "Too many presses in a minute. Wait a moment.", True)
            return {"handled": True, "action": "rate_limited"}
        data = str(cq.get("data") or "")
        kind, _, rest = data.partition(":")
        approval_id, _, extra = rest.partition(":")
        from aurum.approvals.service import ApprovalError
        dash = getattr(self.s, "aurum_dashboard_url", None)
        try:
            v = self.approvals.detail(approval_id, who)["request"]
        except ApprovalError:
            self._answer(cq_id, "This trade is not available to you.", True)
            self._edit(chat_id, message_id, "This trade is not available to your AURUM login.", None)
            return {"handled": True, "action": "not_found"}
        try:
            if kind == "a":
                if v["status"] == "PENDING":
                    v = self.approvals.start_review(approval_id, who)
                if not v.get("can_approve"):
                    blocked = v["risk_decision"] == "BLOCK" and v["status"] in ("PENDING", "UNDER_REVIEW")
                    head = (f"Blocked by risk. Limit blocks can be overridden in AURUM after you review the risk; "
                            f"open the link below." if blocked else
                            f"Cannot be approved (status {v['status']}, risk {v['risk_decision']})")
                    self._edit(chat_id, message_id, request_text(v, dash, head), None)
                    self._answer(cq_id, "Review the risk in AURUM to override it." if blocked else "This trade cannot be approved.")
                    return {"handled": True, "action": "not_approvable"}
                self._confirm_view(chat_id, message_id, v, dash, "Confirm approval of exactly these values:")
                self._answer(cq_id, "Check the values, then press Confirm.")
                return {"handled": True, "action": "confirm_shown"}
            if kind in ("c", "x") and v["status"] not in ("PENDING", "UNDER_REVIEW"):
                self._edit(chat_id, message_id, request_text(v, dash, f"Already decided: status {v['status']}."), None)
                self._answer(cq_id, f"Nothing changed: this trade is already {v['status']}.", True)
                return {"handled": True, "action": "already_decided", "status": v["status"]}
            if kind == "c":
                if extra != fingerprint(v):
                    self._confirm_view(chat_id, message_id, v, dash,
                                       "The trade changed since you pressed Approve. Nothing was approved. New values:")
                    self._answer(cq_id, "The trade changed. Check the new values.", True)
                    return {"handled": True, "action": "changed"}
                if self.approvals.policy_obj().review.require_comment_on_approve:
                    self._answer(cq_id, "Policy requires a comment to approve. Approve in AURUM.", True)
                    return {"handled": True, "action": "comment_required"}
                body = {"client_request_id": f"tg:{cq_id}"[:128], "request_version": v["version"],
                        "evidence_hash": v.get("evidence_hash"), "acknowledged_warnings": warning_ids(v),
                        "comment": "Approved from Telegram.",
                        "confirmation": {"symbol": v["symbol"], "direction": v["direction"], "entry": num(v["entry"]),
                                         "stop_loss": num(v["stop_loss"]), "take_profit": num(v["take_profit"]),
                                         "position_size": None if v.get("position_size") is None else num(v["position_size"]),
                                         "max_risk_amount": None if v.get("risk_amount") is None else num(v["risk_amount"])}}
                out = self.approvals.approve(approval_id, who, body, method="telegram")
                self._edit(chat_id, message_id, request_text(out, dash, f"✅ Approved by {who.display_name} at "
                                                                         f"{_when(self.now())}. Status {out['status']}."), None)
                self._answer(cq_id, "Approved.")
                return {"handled": True, "action": "approved", "status": out["status"]}
            if kind == "r":
                reasons = list(self.approvals.policy_obj().review.rejection_reasons)
                rows = [[{"text": r.replace("_", " "), "callback_data": f"x:{approval_id}:{i}"}]
                        for i, r in enumerate(reasons) if r != "other"]
                rows.append([{"text": "↩ Back", "callback_data": f"b:{approval_id}"}])
                self._edit(chat_id, message_id, request_text(v, dash, "Choose why you reject this trade:"),
                           {"inline_keyboard": rows})
                self._answer(cq_id, "Choose a reason.")
                return {"handled": True, "action": "reasons_shown"}
            if kind == "x":
                reasons = list(self.approvals.policy_obj().review.rejection_reasons)
                if not extra.isdigit() or int(extra) >= len(reasons) or reasons[int(extra)] == "other":
                    self._answer(cq_id, "Unknown reason.", True)
                    return {"handled": True, "action": "bad_reason"}
                reason = reasons[int(extra)]
                body = {"client_request_id": f"tg:{cq_id}"[:128], "request_version": v["version"], "reason_code": reason,
                        "comment": "Rejected from Telegram."}
                out = self.approvals.reject(approval_id, who, body, method="telegram")
                self._edit(chat_id, message_id, request_text(out, dash, f"❌ Rejected by {who.display_name} "
                                                                         f"({reason.replace('_', ' ')})."), None)
                self._answer(cq_id, "Rejected.")
                return {"handled": True, "action": "rejected"}
            if kind == "b":
                self._edit(chat_id, message_id, request_text(v, dash, "Trade waiting for your approval"), request_keyboard(v))
                self._answer(cq_id, "")
                return {"handled": True, "action": "back"}
        except ApprovalError as exc:
            problems = exc.details if isinstance(exc.details, list) else []
            text = f"Nothing was decided. {exc.message}" + "".join(f"\n- {p}" for p in problems[:8])
            try:
                v = self.approvals.detail(approval_id, who)["request"]
            except ApprovalError:
                pass
            self._edit(chat_id, message_id, request_text(v, dash, text), request_keyboard(v))
            self._answer(cq_id, exc.message[:190], True)
            return {"handled": True, "action": "refused", "code": exc.code}
        self._answer(cq_id, "Unknown button.")
        return {"handled": True, "action": "unknown"}

    def _confirm_view(self, chat_id: int, message_id: int, v: dict[str, Any], dash: str | None, heading: str) -> None:
        warn = warning_ids(v)
        if warn:
            heading += "\nConfirming also acknowledges the risk warnings " + ", ".join(warn) + "."
        markup = {"inline_keyboard": [[{"text": "✅ Confirm approve", "callback_data": f"c:{v['approval_id']}:{fingerprint(v)}"},
                                       {"text": "↩ Back", "callback_data": f"b:{v['approval_id']}"}]]}
        self._edit(chat_id, message_id, request_text(v, dash, heading), markup)
