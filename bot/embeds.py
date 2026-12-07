"""Discord 길이 제한과 외부 문자열을 고려해 Embed를 만든다."""

import discord

from database.db import Delivery
from utils.validators import parse_time, web_url

MENTIONS = discord.AllowedMentions.none()
NEUTRAL = 0x607284
CVE_COLORS = {
    "NONE": NEUTRAL,
    "LOW": 0x298055,
    "MEDIUM": 0xC18514,
    "HIGH": 0xD45524,
    "CRITICAL": 0xBA2140,
}
UNKNOWN = "제공되지 않음"


def _limit(text: str, limit: int) -> str:
    units = text.encode("utf-16-le", errors="replace")
    if len(units) <= 2 * limit:
        return units.decode("utf-16-le")
    return (
        units[: 2 * (limit - 1)].decode("utf-16-le", errors="ignore").rstrip()
        + "…"
    )


def _safe(value: str | None, limit: int) -> str:
    if not value:
        return UNKNOWN
    cleaned = "".join(
        char for char in value if char in "\n\t" or ord(char) >= 32
    )
    escaped = discord.utils.escape_markdown(
        discord.utils.escape_mentions(cleaned), ignore_links=False
    )
    return _limit(escaped.strip(), limit) or UNKNOWN


def _time(value: str | None) -> str:
    moment = parse_time(value)
    return (
        f"<t:{int(moment.timestamp())}:f>" if moment is not None else UNKNOWN
    )


def _url(value: object, limit: int = 2048) -> str | None:
    result = web_url(value)
    return (
        result
        if result
        and len(result.encode("utf-16-le", errors="replace")) <= 2 * limit
        else None
    )


def _link_field(embed: discord.Embed, name: str, value: object) -> None:
    url = _url(value, 1022)
    embed.add_field(
        name=name, value=f"<{url}>" if url else UNKNOWN, inline=False
    )


def _news(data: dict) -> discord.Embed:
    embed = discord.Embed(
        title=_safe(data["title"], 256), url=_url(data["link"]), color=0x247DAB
    )
    if data["summary"]:
        embed.description = _safe(data["summary"], 1600)
    embed.add_field(name="출처", value=_safe(data["source_name"], 256))
    embed.add_field(name="발행 시각", value=_time(data["published_at"]))
    return embed


def _cve(data: dict) -> discord.Embed:
    score = data["cvss_score"]
    severity = data["severity"]
    color = CVE_COLORS.get(severity, NEUTRAL) if score is not None else NEUTRAL
    embed = discord.Embed(
        title=_safe(data["cve_id"], 256), url=_url(data["link"]), color=color
    )
    if data["description"]:
        embed.description = _safe(data["description"], 3000)
    if data["title"]:
        embed.add_field(
            name="요약", value=_safe(data["title"], 512), inline=False
        )
    embed.add_field(
        name="영향받는 제품",
        value=_safe(data["affected_products"], 1024),
        inline=False,
    )
    embed.add_field(
        name="CVSS", value=f"{score:.1f}" if score is not None else UNKNOWN
    )
    embed.add_field(name="위험도", value=severity or UNKNOWN)
    embed.add_field(name="공개 시각", value=_time(data["published_at"]))
    return embed


def _ctf(data: dict) -> discord.Embed:
    embed = discord.Embed(
        title=_safe(data["title"], 256),
        url=_url(data["ctftime_link"]),
        color=0x7352AE,
    )
    embed.add_field(name="시작 시각", value=_time(data["start_at"]))
    embed.add_field(name="종료 시각", value=_time(data["finish_at"]))
    embed.add_field(name="대회 형식", value=_safe(data["event_format"], 512))
    embed.add_field(name="개최 방식", value=_safe(data["location"], 512))
    _link_field(embed, "홈페이지", data["link"])
    _link_field(embed, "CTFtime", data["ctftime_link"])
    return embed


def make_embed(delivery: Delivery) -> discord.Embed:
    """전송 레코드의 유형에 맞는 Embed를 만든다."""
    return {"news": _news, "cve": _cve, "ctf": _ctf}[delivery.kind](
        delivery.payload
    )
