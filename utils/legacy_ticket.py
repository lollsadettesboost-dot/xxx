"""Stable identifiers for ticket panels saved by the previous bot."""
import hashlib


def legacy_panel_id(guild_id, index):
    digest = hashlib.sha256(f'{guild_id}:{index}'.encode('ascii')).digest()
    return -1 - (int.from_bytes(digest[:8], 'big') % (2**63 - 1))
