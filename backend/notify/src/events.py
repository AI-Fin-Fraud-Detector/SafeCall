"""Event types other services can send via POST /internal/notify, and their content.

Renderers build a channel-neutral Notification; each channel decides how to
present it (LINE: Flex Message card, others: plain `text`).
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

TAIPEI = timezone(timedelta(hours=8))


@dataclass
class Notification:
    event: str
    # Short label, e.g. "Scam alert".
    title: str
    # Plain-text version, for channels without rich formatting and as a fallback.
    text: str
    # Main subject line (e.g. the caller) and a one-line detail under it.
    headline: str
    detail: str = ""
    # "info", or a risk level from risk_level()
    level: str = "info"
    # 0-100 risk score, when the event has one.
    score: int | None = None
    # When the event happened, in the user's time zone.
    time: datetime = field(default_factory=lambda: datetime.now(TAIPEI))
    # Language of the user-facing text: 'en' or 'zh-TW' (the user's language_mode).
    language: str = "en"
    # Localized risk label; falls back to the capitalized level when empty.
    level_label: str = ""


def risk_level(score: int) -> str:
    """Risk level for a 0-100 scam score. Same bands as the frontend's
    _riskLabel (call_page.dart): keep the two in sync."""
    if score < 40:
        return "safe"
    if score < 60:
        return "caution"
    if score < 80:
        return "warning"
    return "danger"


# How the caller relates to the user, by fraud's caller_type.
CALLER_TYPE_LABELS = {
    "contact": "Saved contact",
    "non_contact": "Not in contacts",
    "private": "Hidden number",
}

# zh-TW strings for the user's language_mode. Keys mirror the English branch below.
_STRINGS = {
    "en": {
        "title": "Scam alert",
        "hidden": "Hidden number",
        "anonymous": "SafeCall user",
        "called": "called {name}",
        "warning": "SafeCall\n{name}'s phone scam warning!",
        "caller": "Caller: {phone}",
        "risk": "Scam risk: {score}%",
        "labels": {"contact": "Saved contact", "non_contact": "Not in contacts", "private": "Hidden number"},
        "levels": {"safe": "Safe", "caution": "Caution", "warning": "Warning", "danger": "Danger"},
    },
    "zh-TW": {
        "title": "詐騙警示",
        "hidden": "隱藏號碼",
        "anonymous": "SafeCall 使用者",
        "called": "撥打給{name}",
        "warning": "SafeCall\n{name} 的詐騙來電警示！",
        "caller": "來電：{phone}",
        "risk": "詐騙風險：{score}%",
        "labels": {"contact": "聯絡人", "non_contact": "非聯絡人", "private": "隱藏號碼"},
        "levels": {"safe": "安全", "caution": "注意", "warning": "警告", "danger": "危險"},
    },
}


def _scam_detected(user: dict, data: dict) -> Notification:
    lang = user.get("language_mode") if user.get("language_mode") in _STRINGS else "en"
    s = _STRINGS[lang]
    name = user.get("name") or s["anonymous"]
    phone = data.get("caller_phone")
    caller_name = data.get("caller_name")

    headline = caller_name or phone or s["hidden"]
    detail = [phone] if caller_name and phone else []
    if data.get("caller_type") in s["labels"]:
        detail.append(s["labels"][data["caller_type"]])
    detail.append(s["called"].format(name=name))

    level = "warning"
    score = None
    probability = data.get("scam_probability")
    if probability is not None:
        score = round(probability * 100)
        level = risk_level(score)

    lines = [s["warning"].format(name=name), s["caller"].format(phone=phone or s["hidden"])]
    if score is not None:
        lines.append(s["risk"].format(score=score))
    return Notification(
        event="scam_detected",
        title=s["title"],
        text="\n".join(lines),
        headline=headline,
        detail=" · ".join(detail),
        level=level,
        score=score,
        language=lang,
        level_label=s["levels"].get(level, ""),
    )


RENDERERS = {
    "scam_detected": _scam_detected,
}
