"""Shared ticket close results and member permission updates."""
import logging
from enum import Enum

import discord
from utils.ui import error, neutral_box, success


class TicketCloseError(ValueError):
    """A close failure safe to explain in Discord."""


class ClosedTicket(Enum):
    ARCHIVED = 'Ticket closed. The transcript is in the configured transcript channel.'
    RETAINED = 'Ticket closed, but the transcript was not posted. Staff can fix the transcript channel or its permissions and run `ticket transcript`. The ticket channel was kept.'
    DELETED = 'Ticket closed and archived. The ticket channel was deleted.'


async def close_or_report(close, channel, actor):
    try:
        result = await close(channel, actor)
    except TicketCloseError as exc:
        return False, str(exc)
    except Exception:
        logging.exception('Could not close ticket %s in guild %s', channel.id, channel.guild.id)
        return False, 'Could not close this ticket. Ask staff to check the bot logs before trying again.'
    return True, result


def close_result_view(ok, outcome):
    if not ok:
        return error(outcome)
    if outcome is ClosedTicket.RETAINED:
        return neutral_box(discord.ui.TextDisplay(outcome.value))
    return success(outcome.value)


def owner_overwrite(channel, owner_id):
    member = channel.guild.get_member(owner_id)
    target = member if member is not None else discord.Object(owner_id, type=discord.Member)
    return member, channel.overwrites_for(target)


async def set_owner_overwrite(channel, owner_id, member, overwrite, *, reason):
    try:
        if member is not None:
            await channel.set_permissions(member, overwrite=overwrite, reason=reason)
        else:
            # discord.py's public setter rejects Object, even when typed as Member.
            # Use Discord's single-overwrite endpoint, without replacing other overwrites.
            http = channel._state.http
            if overwrite is None:
                await http.delete_channel_permissions(channel.id, owner_id, reason=reason)
            else:
                allow, deny = overwrite.pair()
                await http.edit_channel_permissions(channel.id, owner_id, str(allow.value),
                                                    str(deny.value), 1, reason=reason)
    except discord.Forbidden as exc:
        raise TicketCloseError('Could not update ticket access. Ask staff to check my Manage Roles permission in this channel.') from exc
    except discord.NotFound as exc:
        raise TicketCloseError('Could not update ticket access: Discord could not find the channel or its owner.') from exc
