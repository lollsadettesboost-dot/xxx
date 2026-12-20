"""Resolve source shortcuts that share names with existing commands."""
import re

ROLE_MENTION = re.compile(r'<@&\d+>\Z')


def source_route(invoked, arguments):
    name = (invoked or '').lower()
    args = arguments.strip().split()
    if name == 'pin' and len(args) == 1 and args[0].isdigit() and 15 <= len(args[0]) <= 20:
        return 'pinmessage'
    if (name == 'rr' and len(args) == 3 and args[0].isdigit() and 15 <= len(args[0]) <= 20
            and ROLE_MENTION.fullmatch(args[2])):
        return 'reactionrole'
    if name == 'ar' and args:
        action = args[0].lower()
        if (action == 'add' and '|' in arguments or
                action == 'remove' and len(args) > 1 and not ROLE_MENTION.fullmatch(args[1]) or
                action == 'list' and len(args) == 1):
            return 'autorespond'
    if name == 'clear' and args and args[0].isdigit():
        return 'purge'
    if name == 'leave' and len(args) == 1 and args[0].lower() == 'server':
        return 'leaveguild'
    return None
