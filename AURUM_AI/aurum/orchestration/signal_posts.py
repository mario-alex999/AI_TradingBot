"""Trade-idea posts to a Telegram channel (and later a WhatsApp group), each with a chart (docs/module08/SIGNAL_POSTS.md).

When WF08-04 opens a Module 07 approval request for a trade idea, AURUM can also post the idea to a broadcast
destination: a chart image of the idea's timeframe with the position drawn the way a Long / Short Position tool draws it
(green box from entry to take profit, red box from entry to stop loss), and a caption with the direction, entry, stop
loss, take profit, risk-reward, grade and expiry.

It is a read-only broadcast. The post has no buttons and cannot approve, place or change anything; approval stays in the
signed-in dashboard and each person's own Telegram chat. It posts only ideas that already reached a person through
WF08-04, so every limit on which ideas reach approval (risk screening, daily caps) applies to the channel too. Nothing
here talks to MT5 or a broker.

Destinations, each off until switched on:
* Telegram channel - ``TELEGRAM_SIGNALS_ENABLED=true`` and ``TELEGRAM_SIGNALS_CHAT_ID`` (``@channel`` or ``-100...``).
  Uses the existing ``TELEGRAM_BOT_TOKEN``; that bot must be an administrator of the channel with "Post messages".
* WhatsApp group (built, not in use) - ``WHATSAPP_ENABLED=true`` and the Green-API settings. Green-API links a WhatsApp
  number the way WhatsApp Web does, which Meta's terms do not allow, so that number can be banned.
"""
from __future__ import annotations

import html
import io
import json
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

GREEN_API_DEFAULT_URL = "https://api.green-api.com"
TELEGRAM_API = "https://api.telegram.org"
TELEGRAM_CAPTION_MAX = 1024
CANDLES = 90                 # candles shown left of the position box
BOX_BARS = 22                # width of the position box, in candles


# ---- caption ----------------------------------------------------------------------------------------------------------------
def price(v: Any, ref: float | None = None) -> str:
    """Price with as many decimals as the instrument needs (FX 5, JPY / gold 2-3, indices 1)."""
    if v is None:
        return "-"
    x = float(v)
    r = abs(ref if ref is not None else x)
    d = 5 if r < 20 else 3 if r < 200 else 2 if r < 5000 else 1
    return f"{x:,.{d}f}"


def _side(direction: str) -> str:
    return "BUY" if str(direction).upper() in ("LONG", "BUY") else "SELL"


def _when(v: Any) -> str:
    if not v:
        return "-"
    t = v if isinstance(v, datetime) else datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    t = t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
    return t.strftime("%d %b %H:%M UTC")


def pip_size(symbol: str, ref: float | None) -> tuple[float, str]:
    """Pip size and unit: FX 0.0001 (JPY pairs 0.01), gold 0.1, indices 1 point."""
    sym = str(symbol or "").upper()
    if sym.endswith("JPY"):
        return 0.01, "pips"
    if sym.startswith("XAU"):
        return 0.1, "pips"
    if ref is not None and abs(float(ref)) >= 500:
        return 1.0, "pts"
    return 0.0001, "pips"


def distance(m: dict[str, Any], level: Any) -> str:
    """`` (18.0 pips)`` from the entry to a level; empty when either is missing."""
    ref = m.get("entry")
    if ref is None or level is None:
        return ""
    size, unit = pip_size(m.get("symbol", ""), ref)
    return f" ({abs(float(level) - float(ref)) / size:,.1f} {unit})"


ZONES = {"order_block": "order block", "fair_value_gap": "fair value gap", "fvg": "fair value gap",
         "premium_discount_ote": "OTE zone", "breaker": "breaker block", "range_edge": "range edge",
         "liquidity_sweep": "sweep zone", "choch": "CHoCH zone", "bos": "BOS zone"}


def zone_name(template: Any) -> str:
    t = str(template or "").lower()
    return next((v for k, v in ZONES.items() if k in t), "entry zone")


def caption(m: dict[str, Any], style: str = "telegram") -> str:
    """Caption for one idea, from WF08-04's notification message. ``telegram`` = HTML, ``whatsapp`` = *bold* / _italic_."""
    tg = style == "telegram"

    def esc(t: Any) -> str:
        return html.escape(str(t), quote=False) if tg else str(t)

    def b(t: str) -> str:
        return f"<b>{esc(t)}</b>" if tg else f"*{t}*"

    def it(t: str) -> str:
        return f"<i>{esc(t)}</i>" if tg else f"_{t}_"

    side = _side(m.get("direction", ""))
    ref = m.get("entry")
    zone = m.get("entry_zone") or [None, None]
    title = f"{side} {m.get('symbol')}"
    head = [f"{'🟢' if side == 'BUY' else '🔴'} {b(title)} · {esc(m.get('timeframe'))}",
            f"Strategy: {esc(m.get('strategy') or '-')}", "", f"{b('Entry:')} {price(ref, ref)}"]
    if zone[0] is not None and zone[1] is not None and zone[0] != zone[1]:
        head.append(f"Entry zone ({zone_name(m.get('template') or m.get('strategy'))}): "
                    f"{price(min(zone), ref)} - {price(max(zone), ref)}")
    head += [f"{b('Stop loss:')} {price(m.get('stop_loss'), ref)}{distance(m, m.get('stop_loss'))}",
             f"{b('Take profit:')} {price(m.get('take_profit'), ref)}{distance(m, m.get('take_profit'))}"]
    if m.get("take_profit2") is not None:
        head.append(f"{b('Take profit 2:')} {price(m.get('take_profit2'), ref)}{distance(m, m.get('take_profit2'))}")
    rr = m.get("risk_reward")
    if rr:
        head.append(f"Risk-reward: 1 : {float(rr):.2f}")
    grade, score = m.get("evidence_grade"), m.get("evidence_score")
    if grade or score is not None:
        head.append(f"Setup grade: {esc(grade or '-')}" + (f" ({float(score):.0f}/100)" if score is not None else ""))
    head.append(f"Valid until: {_when(m.get('expires_at'))}")
    reasons = [r for r in (m.get("supporting_reasons") or [])[:3] if r]
    why = ["", "Why:"] + [f"• {esc(r)}" for r in reasons] if reasons else []
    foot = ["", it("AURUM demo signal for information only, not financial advice.")]
    text = "\n".join(head + why + foot)
    if tg and len(text) > TELEGRAM_CAPTION_MAX:                  # Telegram photo captions stop at 1024 characters
        text = "\n".join(head + foot)
    return text


# ---- chart ------------------------------------------------------------------------------------------------------------------
BG, GRID, TEXT, MUTED = (19, 23, 34), (42, 46, 57), (217, 220, 228), (130, 136, 150)
UP, DOWN = (38, 166, 154), (239, 83, 80)
TP_FILL, SL_FILL, TP2_FILL = (38, 166, 154, 70), (239, 83, 80, 70), (38, 166, 154, 32)
ZONE_FILL, ZONE_LINE = (66, 133, 244, 45), (66, 133, 244)
ENTRY = (200, 205, 215)


def _font(size: int) -> Any:
    from PIL import ImageFont
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def render_chart(m: dict[str, Any], candles: Sequence[dict[str, Any]], *, width: int = 1280, height: int = 720) -> bytes:
    """PNG of the last candles with a Long / Short Position box: entry line, green box to TP, red box to SL."""
    from PIL import Image, ImageDraw

    side = _side(m.get("direction", ""))
    entry, sl, tp = float(m["entry"]), float(m["stop_loss"]), float(m["take_profit"])
    bars = list(candles)[-CANDLES:]
    img = Image.new("RGBA", (width, height), BG + (255,))
    over = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d, o = ImageDraw.Draw(img), ImageDraw.Draw(over)
    f_s, f_m, f_l = _font(15), _font(18), _font(26)

    left, top, right_axis, bottom = 20, 70, 110, 40
    plot_r = width - right_axis
    plot_b = height - bottom
    n_slots = max(len(bars), 20) + BOX_BARS + 3
    slot = (plot_r - left) / n_slots

    tp2 = float(m["take_profit2"]) if m.get("take_profit2") is not None else None
    zone = [float(z) for z in (m.get("entry_zone") or []) if z is not None]
    zone = [min(zone), max(zone)] if len(zone) == 2 and zone[0] != zone[1] else None
    extra = ([tp2] if tp2 is not None else []) + (zone or [])
    lo = min([sl, tp, entry] + extra + [float(c["low"]) for c in bars])
    hi = max([sl, tp, entry] + extra + [float(c["high"]) for c in bars])
    pad = (hi - lo) * 0.08 or abs(entry) * 0.001 or 1.0
    lo, hi = lo - pad, hi + pad

    def y(p: float) -> float:
        return top + (hi - p) / (hi - lo) * (plot_b - top)

    # grid and price axis
    tags_y = [y(entry), y(sl), y(tp)] + ([y(tp2)] if tp2 is not None else [])
    for i in range(7):
        p = lo + (hi - lo) * i / 6
        yy = y(p)
        d.line([(left, yy), (plot_r, yy)], fill=GRID, width=1)
        if all(abs(yy - t) > 20 for t in tags_y):     # the TP / SL / entry tags take precedence on the axis
            d.text((plot_r + 8, yy - 8), price(p, entry), fill=MUTED, font=f_s)

    # candles
    for i, c in enumerate(bars):
        cx = left + slot * (i + 0.5)
        o_, h_, l_, c_ = (float(c[k]) for k in ("open", "high", "low", "close"))
        col = UP if c_ >= o_ else DOWN
        d.line([(cx, y(h_)), (cx, y(l_))], fill=col, width=1)
        y1, y2 = sorted((y(o_), y(c_)))
        hw = max(slot * 0.35, 1)
        d.rectangle([cx - hw, y1, cx + hw, max(y2, y1 + 1)], fill=col)

    # position box (Long / Short Position tool)
    x0 = left + slot * (len(bars) + 0.5)
    x1 = min(x0 + slot * BOX_BARS, plot_r - 4)
    if zone:  # the order block / FVG the entry sits in, shaded across the last candles and into the box
        zx0 = left + slot * max(len(bars) - 30, 0)
        o.rectangle([zx0, y(zone[1]), x1, y(zone[0])], fill=ZONE_FILL, outline=ZONE_LINE + (200,))
    if tp2 is not None:
        o.rectangle([x0, min(y(tp), y(tp2)), x1, max(y(tp), y(tp2))], fill=TP2_FILL)
    o.rectangle([x0, min(y(entry), y(tp)), x1, max(y(entry), y(tp))], fill=TP_FILL, outline=UP + (255,))
    o.rectangle([x0, min(y(entry), y(sl)), x1, max(y(entry), y(sl))], fill=SL_FILL, outline=DOWN + (255,))
    img = Image.alpha_composite(img, over)
    d = ImageDraw.Draw(img)
    d.line([(x0, y(entry)), (x1, y(entry))], fill=ENTRY, width=2)
    if bars:  # last close, dashed
        last = float(bars[-1]["close"])
        for xx in range(left, int(plot_r), 10):
            d.line([(xx, y(last)), (xx + 5, y(last))], fill=MUTED, width=1)

    def tag(p: float, label: str, col: tuple[int, int, int]) -> None:
        text = f"{label} {price(p, entry)}"
        yy = y(p)
        tw = d.textlength(text, font=f_m)
        bx = max(x0, x1 - tw - 16)
        d.rectangle([bx, yy - 13, bx + tw + 12, yy + 13], fill=col)
        d.text((bx + 6, yy - 10), text, fill=(255, 255, 255), font=f_m)
        d.rectangle([plot_r + 2, yy - 11, width - 4, yy + 11], fill=col)
        d.text((plot_r + 8, yy - 9), price(p, entry), fill=(255, 255, 255), font=f_s)

    if zone:
        zx0 = left + slot * max(len(bars) - 30, 0)
        d.text((zx0 + 6, y(zone[1]) - 20), zone_name(m.get("template") or m.get("strategy")).upper(), fill=ZONE_LINE, font=f_s)
    if tp2 is not None:
        tag(tp2, "TP2", UP)
    tag(tp, "TP", UP)
    tag(sl, "SL", DOWN)
    tag(entry, "ENTRY", (90, 98, 115))

    risk, reward = abs(entry - sl), abs(tp - entry)
    rr = f"  ·  RR 1:{reward / risk:.2f}" if risk else ""
    d.text((left, 18), f"{m.get('symbol')}  {m.get('timeframe')}", fill=TEXT, font=f_l)
    head_x = left + d.textlength(f"{m.get('symbol')}  {m.get('timeframe')}", font=f_l) + 18
    d.rounded_rectangle([head_x, 18, head_x + 90, 50], radius=6, fill=UP if side == "BUY" else DOWN)
    d.text((head_x + 45, 34), side, fill=(255, 255, 255), font=f_l, anchor="mm")
    d.text((head_x + 106, 26), f"Entry {price(entry, entry)}  ·  SL {price(sl, entry)}  ·  TP {price(tp, entry)}{rr}",
           fill=TEXT, font=f_m)
    if not bars:
        d.text((left + 10, top + 10), "No recent candles stored for this timeframe.", fill=MUTED, font=f_m)
    d.text((left, height - 28), "AURUM demo signal · not financial advice", fill=MUTED, font=f_s)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ---- provider: Green-API ----------------------------------------------------------------------------------------------------
class SignalPostError(Exception):
    pass


WhatsAppError = SignalPostError


def _multipart(fields: dict[str, str], file_field: str, filename: str, content: bytes, ctype: str) -> tuple[bytes, str]:
    boundary = f"aurum{uuid.uuid4().hex}"
    out = io.BytesIO()
    for k, v in fields.items():
        out.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    out.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; filename=\"{filename}\"\r\n"
              f"Content-Type: {ctype}\r\n\r\n".encode())
    out.write(content)
    out.write(f"\r\n--{boundary}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={boundary}"


def _open(req: urllib.request.Request, timeout: float) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - URL comes from server configuration
            return int(r.status), r.read()
    except urllib.error.HTTPError as e:
        return int(e.code), e.read()


class GreenApi:
    """Green-API REST calls: sendFileByUpload (image + caption), sendMessage (text), getContacts (find the group id)."""

    def __init__(self, settings: Any, opener: Callable[[urllib.request.Request, float], tuple[int, bytes]] | None = None):
        self.base = str(getattr(settings, "whatsapp_api_url", None) or GREEN_API_DEFAULT_URL).rstrip("/")
        self.media = str(getattr(settings, "whatsapp_media_url", None) or self.base).rstrip("/")
        self.instance = getattr(settings, "whatsapp_instance_id", None)
        tok = getattr(settings, "whatsapp_api_token", None)
        self.token = tok.get_secret_value() if hasattr(tok, "get_secret_value") else tok
        self._open = opener or _open

    def configured(self) -> bool:
        return bool(self.instance and self.token)

    def _url(self, base: str, method: str) -> str:
        return f"{base}/waInstance{self.instance}/{method}/{self.token}"

    def _done(self, method: str, status: int, body: bytes) -> dict[str, Any]:
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            data = {"raw": body[:200].decode("utf-8", "replace")}
        if status >= 300:
            raise SignalPostError(f"Green-API {method} HTTP {status}: {str(data)[:200]}")
        return data if isinstance(data, dict) else {"result": data}

    def send_image(self, chat_id: str, png: bytes, text: str, filename: str = "signal.png") -> dict[str, Any]:
        body, ctype = _multipart({"chatId": chat_id, "caption": text, "fileName": filename}, "file", filename, png, "image/png")
        req = urllib.request.Request(self._url(self.media, "sendFileByUpload"), data=body, method="POST",
                                     headers={"Content-Type": ctype, "User-Agent": "aurum-whatsapp"})
        return self._done("sendFileByUpload", *self._open(req, 30))

    def send_text(self, chat_id: str, text: str) -> dict[str, Any]:
        req = urllib.request.Request(self._url(self.base, "sendMessage"), method="POST",
                                     data=json.dumps({"chatId": chat_id, "message": text}).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": "aurum-whatsapp"})
        return self._done("sendMessage", *self._open(req, 20))

    def groups(self) -> list[dict[str, Any]]:
        req = urllib.request.Request(self._url(self.base, "getContacts"), headers={"User-Agent": "aurum-whatsapp"})
        status, body = self._open(req, 20)
        data = json.loads(body or b"[]") if status < 300 else None
        if data is None:
            raise SignalPostError(f"Green-API getContacts HTTP {status}")
        return [{"chat_id": c.get("id"), "name": c.get("name")} for c in data
                if isinstance(c, dict) and str(c.get("id", "")).endswith("@g.us")]


# ---- provider: Telegram channel ---------------------------------------------------------------------------------------------
class TelegramChannel:
    """Bot API sendPhoto / sendMessage to one channel. The token is part of the URL, so errors never include the URL."""

    def __init__(self, settings: Any, opener: Callable[[urllib.request.Request, float], tuple[int, bytes]] | None = None):
        tok = getattr(settings, "telegram_bot_token", None)
        self.token = tok.get_secret_value() if hasattr(tok, "get_secret_value") else tok
        chat = getattr(settings, "telegram_signals_chat_id", None)
        self.chat = str(chat).strip() if chat else None
        self.enabled = bool(getattr(settings, "telegram_signals_enabled", False))
        self._open = opener or _open

    def configured(self) -> bool:
        return bool(self.token and self.chat)

    def _done(self, method: str, status: int, body: bytes) -> dict[str, Any]:
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            data = {}
        if status >= 300 or not data.get("ok"):
            raise SignalPostError(f"Telegram {method} refused (HTTP {status}): {str(data.get('description') or '')[:200]}")
        return data.get("result") or {}

    def _call(self, method: str, req: urllib.request.Request, timeout: float) -> dict[str, Any]:
        try:
            status, body = self._open(req, timeout)
        except Exception as exc:  # noqa: BLE001 - never let the token (in the URL) reach a message or log
            raise SignalPostError(f"Telegram {method} failed: {type(exc).__name__}") from None
        return self._done(method, status, body)

    def send_image(self, png: bytes, text: str, filename: str = "signal.png") -> dict[str, Any]:
        body, ctype = _multipart({"chat_id": self.chat or "", "caption": text, "parse_mode": "HTML"},
                                 "photo", filename, png, "image/png")
        req = urllib.request.Request(f"{TELEGRAM_API}/bot{self.token}/sendPhoto", data=body, method="POST",
                                     headers={"Content-Type": ctype, "User-Agent": "aurum-signals"})
        return self._call("sendPhoto", req, 30)

    def send_text(self, text: str, reply_to: str | int | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"chat_id": self.chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
        if reply_to:   # threads under the idea's post; still sent if that post was deleted
            payload["reply_parameters"] = {"message_id": int(reply_to), "allow_sending_without_reply": True}
        req = urllib.request.Request(f"{TELEGRAM_API}/bot{self.token}/sendMessage", method="POST",
                                     data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": "aurum-signals"})
        return self._call("sendMessage", req, 20)


class _Store:
    """Mixin for SignalPoster: the signal_posts table (migration 0024)."""

    engine: Any
    telegram: TelegramChannel

    def _record(self, kind: str, ref: str, message_id: Any) -> None:
        from sqlalchemy import select

        from aurum.database.connection import session_scope
        from aurum.orchestration.signal_post_models import SignalPost
        with session_scope(self.engine) as s:
            row = s.execute(select(SignalPost).where(SignalPost.kind == kind, SignalPost.ref == ref,
                                                     SignalPost.destination == "telegram")).scalar_one_or_none()
            if row is None:
                s.add(SignalPost(kind=kind, ref=ref, destination="telegram", chat_id=str(self.telegram.chat),
                                 message_id=str(message_id) if message_id is not None else None,
                                 posted_at=datetime.now(timezone.utc)))


# ---- the poster -------------------------------------------------------------------------------------------------------------
class SignalPoster(_Store):
    """Posts one WF08-04 idea to every switched-on destination. Never raises: the result says what happened per destination."""

    def __init__(self, settings: Any, candles: Callable[[str, str], Sequence[dict[str, Any]]] | None = None,
                 telegram: TelegramChannel | None = None, whatsapp: GreenApi | None = None, engine: Any = None):
        self.settings = settings
        self.engine = engine            # with it, idea posts are stored for follow-up replies and the weekly scorecard
        self._candles = candles
        self.telegram = telegram or TelegramChannel(settings)
        self.whatsapp = whatsapp or GreenApi(settings)

    def _wa_enabled(self) -> bool:
        return bool(getattr(self.settings, "whatsapp_enabled", False))

    def _wa_group(self) -> str | None:
        g = getattr(self.settings, "whatsapp_group_id", None)
        return str(g).strip() if g else None

    def status(self) -> dict[str, Any]:
        return {"telegram": {"enabled": self.telegram.enabled, "configured": self.telegram.configured(),
                             "chat": self.telegram.chat},
                "whatsapp": {"enabled": self._wa_enabled(), "provider": "green-api",
                             "configured": self.whatsapp.configured() and bool(self._wa_group())}}

    def chart(self, message: dict[str, Any]) -> tuple[bytes | None, str | None]:
        err = None
        try:
            bars = list(self._candles(message["symbol"], message["timeframe"])) if self._candles else []
        except Exception as exc:  # noqa: BLE001 - no candles: the chart still shows the position
            bars, err = [], f"candles: {type(exc).__name__}: {exc}"[:200]
        try:
            return render_chart(message, bars), err
        except Exception as exc:  # noqa: BLE001 - no chart: the text still goes out
            return None, f"{type(exc).__name__}: {exc}"[:200]

    def post(self, message: dict[str, Any], record: bool = True) -> dict[str, Any]:
        """``record``: store the Telegram post (needs ``message['idea_id']`` and an engine) so outcomes reply under it."""
        out: dict[str, Any] = {}
        tg_on, wa_on = self.telegram.enabled, self._wa_enabled()
        if not tg_on and not wa_on:
            return {"status": "off", "reason": "Trade-idea posts are switched off (TELEGRAM_SIGNALS_ENABLED / WHATSAPP_ENABLED)."}
        png, chart_err = self.chart(message)
        name = f"{message['symbol']}_{_side(message['direction'])}.png"
        if tg_on:
            if not self.telegram.configured():
                out["telegram"] = {"status": "not_configured", "reason": "Needs TELEGRAM_BOT_TOKEN and TELEGRAM_SIGNALS_CHAT_ID."}
            else:
                text = caption(message, "telegram")
                out["telegram"] = _twice(lambda: self.telegram.send_image(png, text, name) if png is not None
                                         else self.telegram.send_text(text), png is not None, "message_id")
        if wa_on:
            group = self._wa_group()
            if not self.whatsapp.configured() or not group:
                out["whatsapp"] = {"status": "not_configured",
                                   "reason": "Needs WHATSAPP_INSTANCE_ID, WHATSAPP_API_TOKEN and WHATSAPP_GROUP_ID."}
            else:
                text = caption(message, "whatsapp")
                out["whatsapp"] = _twice(lambda: self.whatsapp.send_image(group, png, text, name) if png is not None
                                         else self.whatsapp.send_text(group, text), png is not None, "idMessage")
        tg = out.get("telegram") or {}
        if record and self.engine is not None and tg.get("status") == "sent" and message.get("idea_id"):
            try:
                self._record("idea", str(message["idea_id"]), tg.get("message_id"))
            except Exception as exc:  # noqa: BLE001 - posted but not stored: no follow-ups for this one
                out["record_error"] = f"{type(exc).__name__}: {exc}"[:200]
        states = {v["status"] for k, v in out.items() if isinstance(v, dict) and "status" in v}
        out["status"] = "sent" if states == {"sent"} else "partial" if "sent" in states else "failed"
        if chart_err:
            out["chart_error"] = chart_err
        return out


def _twice(send: Callable[[], dict[str, Any]], with_chart: bool, id_key: str) -> dict[str, Any]:
    """One retry: a post is a broadcast, not an order, so a duplicate is harmless and a miss is not."""
    last = None
    for _ in range(2):
        try:
            res = send()
            return {"status": "sent", "with_chart": with_chart, "message_id": res.get(id_key)}
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"[:300]
    return {"status": "failed", "reason": last}


# ---- stored posts: follow-up replies and the weekly scorecard ----------------------------------------------------------------
FINAL = ("tp", "sl", "expired", "ambiguous")
SCORECARD_WEEKDAY, SCORECARD_HOUR = 6, 18          # Sunday from 18:00 UTC, before the FX market reopens


def _utc(t: datetime) -> datetime:
    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)


def _r(v: Any) -> str:
    return f"{float(v):+.2f}R" if v is not None else ""


def followup_text(symbol: str, side: str, outcome: dict[str, Any], entry_new: bool, result_new: bool) -> str | None:
    """Reply under an idea's post: entry reached, and/or how it ended. ``None`` when there is nothing new to say."""
    head = f"{html.escape(side)} {html.escape(symbol)}"
    lines = []
    if entry_new:
        when = _when(outcome.get("filled_at")) if outcome.get("filled_at") else "now"
        lines.append(f"🎯 <b>{head}: entry reached</b> · {when}")
    if result_new:
        res, r = outcome.get("result"), outcome.get("r_multiple")
        px = f" at {price(outcome['exit_price'])}" if outcome.get("exit_price") is not None else ""
        if res == "tp":
            lines.append(f"✅ <b>{head}: take profit hit</b>{px} · {_r(r)}")
        elif res == "sl":
            lines.append(f"❌ <b>{head}: stop loss hit</b>{px} · {_r(r)}")
        elif res == "expired":
            lines.append(f"⌛ <b>{head}: closed at expiry</b>{px} · {_r(r)}" if outcome.get("filled")
                         else f"⌛ <b>{head}: expired</b> · entry never reached, no trade")
        elif res == "ambiguous":
            lines.append(f"⚠️ <b>{head}: take profit and stop loss in the same candle</b> · result unclear")
    return "\n".join(lines) if lines else None


def scorecard_text(week: str, rows: list[dict[str, Any]]) -> str:
    """Weekly summary of the ideas posted that week (hypothetical outcomes, as the follow-ups report them)."""
    n = len(rows)
    tp = sum(1 for r in rows if r["result"] == "tp")
    sl = sum(1 for r in rows if r["result"] == "sl")
    exp = sum(1 for r in rows if r["result"] == "expired" and not r["filled"])
    closed_exp = sum(1 for r in rows if r["result"] == "expired" and r["filled"])
    open_ = sum(1 for r in rows if r["result"] not in FINAL)
    unclear = sum(1 for r in rows if r["result"] == "ambiguous")
    total_r = sum(float(r["r_multiple"]) for r in rows if r["filled"] and r["result"] in ("tp", "sl", "expired")
                  and r["r_multiple"] is not None)
    decided = tp + sl
    lines = [f"📊 <b>AURUM weekly scorecard</b> · {html.escape(week)}", "",
             f"Ideas posted: {n}"]
    if n:
        lines += [f"✅ Take profit: {tp}", f"❌ Stop loss: {sl}"]
        if closed_exp:
            lines.append(f"⌛ Closed at expiry: {closed_exp}")
        lines.append(f"⏸ Expired, entry never reached: {exp}")
        if unclear:
            lines.append(f"⚠️ Unclear (TP and SL in one candle): {unclear}")
        if open_:
            lines.append(f"🔄 Still open: {open_}")
        lines += ["", f"Win rate: {tp / decided * 100:.0f}% of {decided} decided" if decided else "Win rate: no trade decided yet",
                  f"Total: <b>{total_r:+.2f}R</b>"]
        best = sorted((r for r in rows if r["r_multiple"] is not None and r["filled"]), key=lambda r: -float(r["r_multiple"]))
        if best:
            b0 = best[0]
            lines.append(f"Best: {html.escape(_side(b0['direction']))} {html.escape(b0['symbol'])} {_r(b0['r_multiple'])}")
    else:
        lines.append("No ideas met the bar this week.")
    lines += ["", "<i>Hypothetical results from stored prices (entry, stop and target as posted, spread included). "
                  "Demo signals, not financial advice.</i>"]
    return "\n".join(lines)


class SignalFollowups(_Store):
    """Worker step ``signal_posts``: replies under each posted idea when Module 05's outcome labelling says the entry was
    reached or the idea ended, and posts the weekly scorecard. Reads Module 05's ``candidate_outcomes`` only."""

    def __init__(self, settings: Any, engine: Any, telegram: TelegramChannel | None = None,
                 now: Callable[[], datetime] | None = None):
        self.settings, self.engine = settings, engine
        self.telegram = telegram or TelegramChannel(settings)
        self._now = now or (lambda: datetime.now(timezone.utc))

    def enabled(self) -> bool:
        return self.telegram.enabled and self.telegram.configured()

    def run(self, limit: int = 50) -> dict[str, Any]:
        if not self.enabled():
            return {"skipped": "Telegram channel posts are off."}
        out = self.followups(limit)
        sc = self.scorecard()
        if sc:
            out["scorecard"] = sc
        return out

    def followups(self, limit: int = 20) -> dict[str, Any]:
        from sqlalchemy import select

        from aurum.database.connection import session_scope
        from aurum.decision.db_models import CandidateOutcome, TradeCandidate
        from aurum.orchestration.signal_post_models import SignalPost
        with session_scope(self.engine) as s:
            rows = s.execute(select(SignalPost.id, SignalPost.message_id, SignalPost.entry_posted_at, TradeCandidate.symbol,
                                    TradeCandidate.direction, CandidateOutcome.filled, CandidateOutcome.filled_at,
                                    CandidateOutcome.result, CandidateOutcome.r_multiple, CandidateOutcome.exit_price)
                             .select_from(SignalPost)
                             .join(TradeCandidate, TradeCandidate.candidate_uid == SignalPost.ref)
                             .join(CandidateOutcome, CandidateOutcome.candidate_uid == SignalPost.ref)
                             .where(SignalPost.kind == "idea", SignalPost.destination == "telegram",
                                    SignalPost.result_posted_at.is_(None))
                             .order_by(SignalPost.id).limit(limit)).all()
        sent = failed = 0
        for pid, mid, entry_at, symbol, direction, filled, filled_at, result, r_mult, exit_px in rows:
            o = {"filled": filled, "filled_at": filled_at, "result": result, "r_multiple": r_mult, "exit_price": exit_px}
            entry_new = bool(filled) and entry_at is None
            result_new = result in FINAL
            text = followup_text(symbol, _side(direction), o, entry_new, result_new)
            if text is None:
                continue
            try:
                self.telegram.send_text(text, reply_to=mid)
            except Exception:  # noqa: BLE001 - tried again on the next pass
                failed += 1
                continue
            sent += 1
            now = self._now()
            with session_scope(self.engine) as s:
                row = s.get(SignalPost, pid)
                if entry_new:
                    row.entry_posted_at = now
                if result_new:
                    row.result, row.result_posted_at = result, now
        return {"replies_sent": sent, "replies_failed": failed}

    def scorecard(self) -> dict[str, Any] | None:
        """Once a week (Sunday from 18:00 UTC): the ideas posted in the 7 days before, and how each ended."""
        from datetime import timedelta

        from sqlalchemy import select

        from aurum.database.connection import session_scope
        from aurum.decision.db_models import CandidateOutcome, TradeCandidate
        from aurum.orchestration.signal_post_models import SignalPost
        now = _utc(self._now())
        if now.weekday() != SCORECARD_WEEKDAY or now.hour < SCORECARD_HOUR:
            return None
        y, w, _ = now.isocalendar()
        week = f"{y}-W{w:02d}"
        with session_scope(self.engine) as s:
            done = s.execute(select(SignalPost.id).where(SignalPost.kind == "scorecard", SignalPost.ref == week,
                                                         SignalPost.destination == "telegram")).first()
            if done:
                return None
            rows = [dict(r._mapping) for r in s.execute(
                select(TradeCandidate.symbol, TradeCandidate.direction, CandidateOutcome.filled, CandidateOutcome.result,
                       CandidateOutcome.r_multiple)
                .select_from(SignalPost)
                .join(TradeCandidate, TradeCandidate.candidate_uid == SignalPost.ref)
                .outerjoin(CandidateOutcome, CandidateOutcome.candidate_uid == SignalPost.ref)
                .where(SignalPost.kind == "idea", SignalPost.destination == "telegram",
                       SignalPost.posted_at >= now - timedelta(days=7)))]
        for r in rows:
            r["filled"] = bool(r["filled"])
            r["result"] = r["result"] or "open"
        start = (now - timedelta(days=6)).strftime("%d %b")
        try:
            res = self.telegram.send_text(scorecard_text(f"{start} - {now.strftime('%d %b %Y')}", rows))
        except Exception as exc:  # noqa: BLE001 - tried again on the next pass
            return {"status": "failed", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self._record("scorecard", week, res.get("message_id"))
        return {"status": "sent", "week": week, "ideas": len(rows)}
