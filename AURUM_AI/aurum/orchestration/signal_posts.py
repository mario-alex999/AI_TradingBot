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
        head.append(f"Entry zone: {price(zone[0], ref)} - {price(zone[1], ref)}")
    head += [f"{b('Stop loss:')} {price(m.get('stop_loss'), ref)}", f"{b('Take profit:')} {price(m.get('take_profit'), ref)}"]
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
TP_FILL, SL_FILL = (38, 166, 154, 70), (239, 83, 80, 70)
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

    lo = min([sl, tp, entry] + [float(c["low"]) for c in bars])
    hi = max([sl, tp, entry] + [float(c["high"]) for c in bars])
    pad = (hi - lo) * 0.08 or abs(entry) * 0.001 or 1.0
    lo, hi = lo - pad, hi + pad

    def y(p: float) -> float:
        return top + (hi - p) / (hi - lo) * (plot_b - top)

    # grid and price axis
    tags_y = [y(entry), y(sl), y(tp)]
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

    def send_text(self, text: str) -> dict[str, Any]:
        req = urllib.request.Request(f"{TELEGRAM_API}/bot{self.token}/sendMessage", method="POST",
                                     data=json.dumps({"chat_id": self.chat, "text": text, "parse_mode": "HTML",
                                                      "disable_web_page_preview": True}).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": "aurum-signals"})
        return self._call("sendMessage", req, 20)


# ---- the poster -------------------------------------------------------------------------------------------------------------
class SignalPoster:
    """Posts one WF08-04 idea to every switched-on destination. Never raises: the result says what happened per destination."""

    def __init__(self, settings: Any, candles: Callable[[str, str], Sequence[dict[str, Any]]] | None = None,
                 telegram: TelegramChannel | None = None, whatsapp: GreenApi | None = None):
        self.settings = settings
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

    def post(self, message: dict[str, Any]) -> dict[str, Any]:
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
        states = {v["status"] for v in out.values()}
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
