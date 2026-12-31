"""Stable identifiers for ticket panels saved by the previous bot."""
import hashlib
import re


def legacy_panel_id(guild_id, index):
    digest = hashlib.sha256(f'{guild_id}:{index}'.encode('ascii')).digest()
    return -1 - (int.from_bytes(digest[:8], 'big') % (2**63 - 1))


def closed_ticket_topic(topic, channel_name, *, now, created_at=None):
    """Read a proposed recovery record; the caller must verify provenance."""
    name = re.fullmatch(r'closed-([0-9]{1,12})', channel_name or '')
    if not name or not 0 < int(name[1]):
        return None
    number = int(name[1])
    source = re.fullmatch(r'xi-ticket:v1:([0-9]{15,20}):(-|[0-9]{1,4}):([0-9]{1,12}):([0-9]{13}):closed', topic or '')
    if source:
        owner, opened = int(source[1]), int(source[4]) // 1000
        if 0 < owner <= 2**63 - 1 and 0 < opened <= now and int(source[3]) == number:
            return owner, number, opened, None if source[2] == '-' else int(source[2]), 'Support'
        return None
    native = re.fullmatch(r'Ticket of [^\n]+ \(([0-9]{15,20})\) [·•] ([^\n]{1,100})', topic or '')
    if native and 0 < int(native[1]) <= 2**63 - 1:
        return int(native[1]), number, created_at or 1, None, native[2]
    return None
