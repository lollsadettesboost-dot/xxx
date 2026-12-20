"""Math and conversion commands using the bot's existing response style."""
from cogs.texttools import TextTools
from utils.mathtools import MATH_COMMANDS


class MathTools(TextTools):
    def __init__(self, bot):
        self.bot = bot
        self.registered = []
        for name, (description, transform) in MATH_COMMANDS.items():
            if not bot.get_command(name):
                self._register(name, description, transform)


async def setup(bot):
    await bot.add_cog(MathTools(bot))
