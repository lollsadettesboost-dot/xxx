"""Request Discord's mobile presence indicator for this bot's gateway session."""
from discord.gateway import DiscordWebSocket


def enable_mobile_presence(bot):
    # discord.py does not expose identify properties as a public setting. Keep the
    # library's identify implementation and change only its outgoing properties.
    bot._connection._liability_mobile_presence = True
    original = DiscordWebSocket.send_as_json
    if getattr(original, "_liability_mobile_wrapper", False) is True:
        return

    async def send_as_json(ws, payload):
        if payload.get("op") == ws.IDENTIFY and getattr(ws._connection, "_liability_mobile_presence", False):
            payload = {**payload, "d": {**payload["d"], "properties": {
                **payload["d"]["properties"], "browser": "Discord Android", "device": "Discord Android",
            }}}
        return await original(ws, payload)

    send_as_json._liability_mobile_wrapper = True
    DiscordWebSocket.send_as_json = send_as_json
