"""Trade-idea posts: caption, chart with the position box, Telegram channel and Green-API calls, and the WF08-04 hook.

The channel gets one read-only post per idea WF08-04 hands to a person; nothing here approves or places anything.
"""
from __future__ import annotations

import io
import json
from types import SimpleNamespace

from PIL import Image
from test_wf08_03 import idea
from test_wf08_04 import world  # noqa: F401 - fixture

from aurum.orchestration.signal_posts import GreenApi, SignalPoster, TelegramChannel, caption, price, render_chart

MSG = {"symbol": "EURUSD", "direction": "short", "timeframe": "M15", "strategy": "order_block", "entry": 1.08197,
       "entry_zone": [1.0816, 1.0824], "stop_loss": 1.08377, "take_profit": 1.07727, "risk_reward": 2.61,
       "evidence_grade": "A", "evidence_score": 78.4, "expires_at": "2026-12-30T09:00:00Z",
       "supporting_reasons": ["Bearish order block on H1."], "review_url": "https://aurum.example.test/approvals/x"}


def bars(n=120, start=1.0800):
    out, p = [], start
    for i in range(n):
        c = p + (0.0004 if i % 3 else -0.0005)
        out.append({"open": p, "high": max(p, c) + 0.0002, "low": min(p, c) - 0.0002, "close": c})
        p = c
    return out


# ---- caption and chart ----------------------------------------------------------------------------------------------------------
def test_caption_has_every_parameter_and_cannot_approve():
    text = caption(MSG, "whatsapp")
    for part in ("*SELL EURUSD*", "M15", "*Entry:* 1.08197", "*Stop loss:* 1.08377", "*Take profit:* 1.07727",
                 "1 : 2.61", "Setup grade: A (78/100)", "30 Dec 09:00 UTC", "Bearish order block", "not financial advice"):
        assert part in text, part
    assert "approvals/x" not in text                  # group members are not reviewers: no review link
    assert "*BUY XAUUSD*" in caption({**MSG, "symbol": "XAUUSD", "direction": "long"}, "whatsapp")
    tg = caption({**MSG, "supporting_reasons": ["Price < 1.09 & rising"]})
    assert "<b>SELL EURUSD</b>" in tg and "<b>Stop loss:</b> 1.08377" in tg and "Price &lt; 1.09 &amp; rising" in tg
    long = caption({**MSG, "supporting_reasons": ["x" * 400] * 3})
    assert len(long) <= 1024 and "<b>Take profit:</b>" in long
    assert price(2650.4) == "2,650.40" and price(1.1) == "1.10000" and price(44123.5) == "44,123.5"


def _box_rows(img, x=1060):
    """Mean y of the red (stop) and green (target) box pixels in one column right of the candles."""
    red = [y for y in range(img.height) if (p := img.getpixel((x, y)))[0] > p[1] + 15]
    green = [y for y in range(img.height) if (p := img.getpixel((x, y)))[1] > p[0] + 15]
    assert red and green
    return sum(red) / len(red), sum(green) / len(green)


def test_chart_is_a_png_with_the_position_box_coloured_by_side():
    img = Image.open(io.BytesIO(render_chart(MSG, bars()))).convert("RGB")
    assert img.size == (1280, 720)
    red, green = _box_rows(img)
    assert red < green                                # sell: stop box above entry, target box below
    buy = Image.open(io.BytesIO(render_chart({**MSG, "direction": "long", "stop_loss": 1.0790, "take_profit": 1.0880},
                                             bars()))).convert("RGB")
    red, green = _box_rows(buy)
    assert green < red                                # buy: target above, stop below
    assert Image.open(io.BytesIO(render_chart(MSG, []))).size == (1280, 720)    # no candles stored: box only


# ---- destinations and the poster ------------------------------------------------------------------------------------------------
def settings(**kw):
    base = dict(telegram_signals_enabled=True, telegram_signals_chat_id="@aurum_signals", telegram_bot_token="123:abc",
                whatsapp_enabled=False, whatsapp_api_url="https://7103.api.greenapi.com",
                whatsapp_media_url="https://7103.media.greenapi.com", whatsapp_instance_id="7103000001",
                whatsapp_api_token="tok-secret", whatsapp_group_id="120363000000000001@g.us")
    base.update(kw)
    return SimpleNamespace(**base)


TG_OK = b'{"ok": true, "result": {"message_id": 42}}'
WA_OK = b'{"idMessage": "BAE5F4886AC1"}'


class Opener:
    def __init__(self, status=200, body=TG_OK, fail_times=0):
        self.calls, self.status, self.body, self.fail_times = [], status, body, fail_times

    def __call__(self, req, timeout):
        self.calls.append(req)
        if self.fail_times:
            self.fail_times -= 1
            return 500, b'{"ok": false, "description": "busy"}'
        return self.status, self.body


def poster(s, tg=None, wa=None, candles=lambda sym, tf: bars()):
    return SignalPoster(s, candles=candles, telegram=TelegramChannel(s, tg or Opener()), whatsapp=GreenApi(s, wa or Opener(body=WA_OK)))


def test_off_and_not_configured_send_nothing():
    tg, wa = Opener(), Opener()
    assert poster(settings(telegram_signals_enabled=False), tg, wa).post(MSG)["status"] == "off"
    out = poster(settings(telegram_signals_chat_id=None), tg, wa).post(MSG)
    assert out["telegram"]["status"] == "not_configured" and out["status"] == "failed"
    out = poster(settings(telegram_signals_enabled=False, whatsapp_enabled=True, whatsapp_group_id=None), tg, wa).post(MSG)
    assert out["whatsapp"]["status"] == "not_configured"
    assert tg.calls == [] and wa.calls == []


def test_posts_the_chart_with_caption_to_the_telegram_channel():
    tg = Opener()
    out = poster(settings(), tg).post(MSG)
    assert out == {"telegram": {"status": "sent", "with_chart": True, "message_id": 42}, "status": "sent"}
    req = tg.calls[0]
    assert req.full_url == "https://api.telegram.org/bot123:abc/sendPhoto"
    body = req.data.replace(b"\r", b"")
    assert b'name="chat_id"\n\n@aurum_signals' in body and b'name="parse_mode"\n\nHTML' in body
    assert b"\x89PNG" in body and "<b>SELL EURUSD</b>".encode() in body
    assert len(tg.calls) == 1 and "whatsapp" not in out


def test_telegram_refusal_is_retried_once_and_never_shows_the_token():
    tg = Opener(fail_times=1)
    assert poster(settings(), tg).post(MSG)["telegram"]["status"] == "sent" and len(tg.calls) == 2
    bad = Opener(status=403, body=b'{"ok": false, "description": "Forbidden: bot is not a member of the channel chat"}')
    out = poster(settings(), bad).post(MSG)
    assert out["telegram"]["status"] == "failed" and "not a member" in out["telegram"]["reason"]
    assert "123:abc" not in str(out)

    def boom(req, timeout):
        raise OSError(f"cannot reach {req.full_url}")
    out = SignalPoster(settings(), candles=lambda a, b: bars(), telegram=TelegramChannel(settings(), boom)).post(MSG)
    assert out["telegram"]["status"] == "failed" and "123:abc" not in str(out)


def test_chart_problems_never_stop_the_post():
    tg = Opener()

    def broken(sym, tf):
        raise RuntimeError("no db")
    out = poster(settings(), tg, candles=broken).post(MSG)
    assert out["telegram"]["with_chart"] is True and "candles" in out["chart_error"]   # chart drawn without candles
    tg2 = Opener()
    out = poster(settings(), tg2, candles=lambda a, b: [{"open": "x"}]).post(MSG)
    assert out["telegram"] == {"status": "sent", "with_chart": False, "message_id": 42} and "chart_error" in out
    assert tg2.calls[0].full_url.endswith("/sendMessage") and json.loads(tg2.calls[0].data)["parse_mode"] == "HTML"


def test_whatsapp_group_via_green_api_when_switched_on():
    tg, wa = Opener(), Opener(body=WA_OK)
    out = poster(settings(whatsapp_enabled=True), tg, wa).post(MSG)
    assert out["status"] == "sent" and out["whatsapp"]["message_id"] == "BAE5F4886AC1"
    req = wa.calls[0]
    assert req.full_url == "https://7103.media.greenapi.com/waInstance7103000001/sendFileByUpload/tok-secret"
    assert b'name="chatId"\r\n\r\n120363000000000001@g.us' in req.data and b"*SELL EURUSD*" in req.data
    out = poster(settings(whatsapp_enabled=True), Opener(status=400, body=b'{"ok": false}'), Opener(body=WA_OK)).post(MSG)
    assert out["status"] == "partial"
    groups = Opener(body=json.dumps([{"id": "1@c.us", "name": "Bob"}, {"id": "9@g.us", "name": "Signals"}]).encode())
    assert GreenApi(settings(), groups).groups() == [{"chat_id": "9@g.us", "name": "Signals"}]


# ---- the WF08-04 hook -----------------------------------------------------------------------------------------------------------
class Recorder:
    def __init__(self, fail=False):
        self.posts, self.fail = [], fail

    def post(self, message):
        if self.fail:
            raise RuntimeError("boom")
        self.posts.append(message)
        return {"status": "sent"}


def test_notify_posts_each_idea_once_and_a_failure_never_undoes_the_request(world):  # noqa: F811
    h, pre, approvals, notifier = world
    rec = Recorder()
    notifier._poster = rec
    uid = idea(h)
    pre.passed(uid)
    out = notifier.notify(uid)
    assert out["status"] == "notified" and out["signal_posts"] == {"status": "sent"}
    assert rec.posts[0]["symbol"] == "EURUSD" and rec.posts[0]["stop_loss"] and rec.posts[0]["take_profit"]
    assert notifier.notify(uid)["status"] == "skipped" and len(rec.posts) == 1       # once per idea
    notifier._poster = Recorder(fail=True)
    other = idea(h, symbol="GBPUSD")
    pre.passed(other)
    out = notifier.notify(other)
    assert out["status"] == "notified" and out["signal_posts"]["status"] == "failed"


def test_test_post_uses_the_newest_idea_and_opens_no_request(world):  # noqa: F811
    h, pre, approvals, notifier = world
    rec = Recorder()
    notifier._poster = rec
    assert notifier.signal_posts_test()["status"] == "skipped"
    uid = idea(h)
    out = notifier.signal_posts_test()
    assert out["idea_id"] == uid and out["status"] == "sent" and rec.posts[0]["strategy"].startswith("TEST POST")
    assert notifier.pending()["count"] == 0
