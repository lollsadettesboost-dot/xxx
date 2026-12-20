import discord

VARIABLES = {
    "{user}": "Member's username",
    "{user.mention}": "Mentions the member",
    "{user.name}": "Member's username",
    "{user.display}": "Member's display name",
    "{user.id}": "Member's ID",
    "{user.avatar}": "Member's avatar URL",
    "{user.created}": "When the account was created",
    "{guild.name}": "Server name",
    "{guild.id}": "Server ID",
    "{guild.count}": "Server member count",
    "{guild.icon}": "Server icon URL",
}


def fill(text: str | None, member: discord.Member) -> str | None:
    if not text:
        return text
    g = member.guild
    values = {
        "{user}": member.name,
        "{user.mention}": member.mention, "{user.name}": member.name,
        "{user.display}": member.display_name, "{user.id}": str(member.id),
        "{user.avatar}": member.display_avatar.url,
        "{user.created}": discord.utils.format_dt(member.created_at, "R"),
        "{guild.name}": g.name, "{guild.id}": str(g.id), "{guild.count}": str(g.member_count),
        "{guild.icon}": g.icon.url if g.icon else "",
    }
    for k, v in values.items():
        text = text.replace(k, v)
    return text
