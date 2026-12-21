"""Persistent economy commands ported from the source bot."""
import asyncio
import math
import random
import time
from collections import OrderedDict
from contextlib import asynccontextmanager

import discord
from discord import ui
from discord.ext import commands

from utils import db
from utils.ui import box, error, neutral_box, success

MAX_COINS = 2**53 - 1


class Economy(commands.Cog):
    def __init__(self):
        self.conn = None
        self.lock = asyncio.Lock()
        self.completed_message_days = OrderedDict()
        self.seen_objective_messages = OrderedDict()
        self.objective_clean_day = None

    async def cog_load(self):
        self.conn = await db.open_connection()
        await self.conn.executescript('''
            CREATE TABLE IF NOT EXISTS economy_accounts (
                user_id INTEGER PRIMARY KEY, wallet INTEGER NOT NULL DEFAULT 0, bank INTEGER NOT NULL DEFAULT 0,
                daily INTEGER NOT NULL DEFAULT 0, weekly INTEGER NOT NULL DEFAULT 0, monthly INTEGER NOT NULL DEFAULT 0,
                work INTEGER NOT NULL DEFAULT 0, crime INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS economy_cooldowns (user_id INTEGER NOT NULL, kind TEXT NOT NULL, used_at INTEGER NOT NULL, PRIMARY KEY(user_id, kind));
            CREATE TABLE IF NOT EXISTS economy_loans (user_id INTEGER PRIMARY KEY, amount INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS economy_businesses (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, name TEXT NOT NULL, last_collect INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS economy_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
                kind TEXT NOT NULL, amount INTEGER NOT NULL, created INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS economy_tax (guild_id INTEGER PRIMARY KEY, rate INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS economy_objectives (
                user_id INTEGER NOT NULL, day INTEGER NOT NULL, messages INTEGER NOT NULL DEFAULT 0,
                daily INTEGER NOT NULL DEFAULT 0, coinflip INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(user_id, day));
        ''')
        await self.conn.commit()

    async def cog_unload(self):
        if self.conn:
            await self.conn.close()

    @asynccontextmanager
    async def transaction(self):
        async with self.lock:
            await self.conn.execute('BEGIN IMMEDIATE')
            try:
                yield
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise

    async def account(self, uid):
        await self.conn.execute('INSERT OR IGNORE INTO economy_accounts (user_id) VALUES (?)', (uid,))
        async with self.conn.execute('SELECT wallet, bank FROM economy_accounts WHERE user_id=?', (uid,)) as cur:
            return await cur.fetchone()

    async def change(self, uid, amount, kind):
        await self.conn.execute('UPDATE economy_accounts SET wallet=wallet+? WHERE user_id=?', (amount, uid))
        await self.conn.execute('INSERT INTO economy_transactions (user_id, kind, amount, created) VALUES (?, ?, ?, ?)',
                                (uid, kind, amount, int(time.time())))

    @commands.command(name='balance', aliases=['bal'], extras={'perm': 'None', 'usage': 'balance [user]'})
    async def balance(self, ctx, user: discord.User = None):
        """Show your coin balance."""
        target = user or ctx.author
        async with self.transaction():
            wallet, bank = await self.account(target.id)
        name = discord.utils.escape_markdown(target.display_name)
        await ctx.send(view=neutral_box(ui.TextDisplay(f'### {name}’s balance\n'
            f'💰 **Wallet** `{wallet:,}` coins\n🏦 **Bank** `{bank:,}` coins\n'
            f'**Total** `{wallet + bank:,}` coins\n-# User ID · `{target.id}`')),
                       allowed_mentions=discord.AllowedMentions.none())

    async def reward(self, ctx, kind, interval, amount):
        now = int(time.time())
        async with self.transaction():
            wallet, _ = await self.account(ctx.author.id)
            async with self.conn.execute(f'SELECT {kind} FROM economy_accounts WHERE user_id=?', (ctx.author.id,)) as cur:
                last = (await cur.fetchone())[0]
            remaining = last + interval - now
            if remaining > 0:
                message = f'Try again in **{math.ceil(remaining / 60)} minutes**.'
                ok = False
            elif wallet + amount > MAX_COINS:
                message, ok = 'Your balance is at the maximum.', False
            else:
                await self.change(ctx.author.id, amount, kind.title())
                await self.conn.execute(f'UPDATE economy_accounts SET {kind}=? WHERE user_id=?', (now, ctx.author.id))
                if kind == 'daily':
                    await self.conn.execute('INSERT INTO economy_objectives (user_id,day,daily) VALUES (?,?,1) '
                                            'ON CONFLICT(user_id,day) DO UPDATE SET daily=1', (ctx.author.id, now // 86400))
                message, ok = (f'**{kind.title()} reward**\nYou earned **{amount} coins**.\n'
                               f'**Wallet** `{wallet + amount:,}` coins\n-# Available again <t:{now + interval}:R>'), True
        await ctx.send(view=success(message) if ok else error(message))

    @commands.command(name='daily')
    async def daily(self, ctx):
        """Claim your daily reward."""
        await self.reward(ctx, 'daily', 86400, 500)

    @commands.Cog.listener()
    async def on_message(self, message):
        if not message.guild or message.author.bot:
            return
        if message.id in self.seen_objective_messages:
            return
        self.seen_objective_messages[message.id] = None
        if len(self.seen_objective_messages) > 10000:
            self.seen_objective_messages.popitem(last=False)
        day = int(time.time()) // 86400
        key = (message.author.id, day)
        if key in self.completed_message_days:
            self.completed_message_days.move_to_end(key)
            return
        try:
            async with self.transaction():
                if self.objective_clean_day != day:
                    await self.conn.execute('DELETE FROM economy_objectives WHERE day<?', (day - 1,))
                await self.conn.execute('INSERT INTO economy_objectives (user_id,day,messages) VALUES (?,?,1) '
                                        'ON CONFLICT(user_id,day) DO UPDATE SET messages=MIN(messages+1,5)', key)
                async with self.conn.execute('SELECT messages FROM economy_objectives WHERE user_id=? AND day=?', key) as cur:
                    count = (await cur.fetchone())[0]
        except BaseException:
            self.seen_objective_messages.pop(message.id, None)
            raise
        self.objective_clean_day = day
        if count >= 5:
            self.completed_message_days[key] = None
            self.completed_message_days.move_to_end(key)
            if len(self.completed_message_days) > 10000:
                self.completed_message_days.popitem(last=False)

    @commands.command(name='objectives')
    async def objectives(self, ctx):
        """Show today's progress on daily objectives, resetting at midnight UTC."""
        day = int(time.time()) // 86400
        async with self.lock:
            async with self.conn.execute('SELECT daily,coinflip,messages FROM economy_objectives WHERE user_id=? AND day=?',
                                         (ctx.author.id, day)) as cur:
                row = await cur.fetchone()
        daily, coinflip, messages = row or (0, 0, 0)
        mark = lambda done: '✅' if done else '⬜'
        text = (f'### Today’s Objectives\n{mark(daily)} Claim your daily reward\n'
                f'{mark(coinflip)} Win a coin-flip bet (`bet`)\n'
                f'{mark(messages >= 5)} Send 5 server messages ({messages}/5)\n-# Resets at midnight UTC.')
        await ctx.send(view=box(ui.TextDisplay(text)))

    @commands.command(name='tax')
    @commands.guild_only()
    async def tax(self, ctx, rate: int = None):
        """View or store the server's informational tax rate."""
        if rate is not None:
            if not ctx.author.guild_permissions.administrator:
                raise commands.MissingPermissions(['administrator'])
            if not 0 <= rate <= 50:
                return await ctx.send(view=error('Choose a rate from 0 to 50 percent.'))
            async with self.transaction():
                await self.conn.execute('INSERT OR REPLACE INTO economy_tax VALUES (?, ?)', (ctx.guild.id, rate))
        else:
            async with self.transaction():
                async with self.conn.execute('SELECT rate FROM economy_tax WHERE guild_id=?', (ctx.guild.id,)) as cursor:
                    row = await cursor.fetchone()
                rate = row[0] if row else 0
        await ctx.send(view=box(ui.TextDisplay(f'### Server Tax\nStored rate: **{rate}%**\n-# This rate is informational and is not applied to transactions.')))

    @commands.command(name='weekly')
    async def weekly(self, ctx):
        """Claim your weekly reward."""
        await self.reward(ctx, 'weekly', 604800, 2500)

    @commands.command(name='monthly')
    async def monthly(self, ctx):
        """Claim your monthly reward."""
        await self.reward(ctx, 'monthly', 2592000, 10000)

    @commands.command(name='work')
    async def work(self, ctx):
        """Work to earn coins once an hour."""
        await self.reward(ctx, 'work', 3600, random.randint(50, 249))

    @commands.command(name='transfer', aliases=['pay'], extras={'perm': 'None', 'usage': 'transfer <user> <amount>'})
    async def transfer(self, ctx, user: discord.User, amount: int):
        """Transfer coins to another user."""
        if not 0 < amount <= MAX_COINS or user.id == ctx.author.id:
            return await ctx.send(view=error('Choose another user and a positive amount.'))
        async with self.transaction():
            source, _ = await self.account(ctx.author.id)
            destination, _ = await self.account(user.id)
            if source < amount:
                result = 'You do not have enough coins.'
            elif destination + amount > MAX_COINS:
                result = 'The recipient cannot hold that many coins.'
            else:
                await self.change(ctx.author.id, -amount, 'Sent')
                await self.change(user.id, amount, 'Received')
                result = None
        if result:
            return await ctx.send(view=error(result))
        await ctx.send(view=success(f'Transferred **{amount} coins** to **{discord.utils.escape_markdown(user.display_name)}**.\n'
                                    f'**Wallet** `{source - amount:,}` coins'), allowed_mentions=discord.AllowedMentions.none())

    async def move_bank(self, ctx, raw, deposit):
        async with self.transaction():
            wallet, bank = await self.account(ctx.author.id)
            available, other = (wallet, bank) if deposit else (bank, wallet)
            try:
                amount = available if raw.lower() == 'all' else int(raw)
            except ValueError:
                amount = 0
            if amount <= 0 or amount > available or amount + other > MAX_COINS:
                result = None
            else:
                diff = -amount if deposit else amount
                await self.conn.execute('UPDATE economy_accounts SET wallet=wallet+?, bank=bank-? WHERE user_id=?',
                                        (diff, diff, ctx.author.id))
                result = amount
        if result is None:
            return await ctx.send(view=error('Enter an amount you can move, or `all`.'))
        diff = -result if deposit else result
        await ctx.send(view=success(f'{"Deposited" if deposit else "Withdrew"} **{result} coins**.\n'
                                    f'**Wallet** `{wallet + diff:,}` · **Bank** `{bank - diff:,}`'))

    @commands.command(name='deposit', extras={'usage': 'deposit <amount|all>'})
    async def deposit(self, ctx, amount: str):
        """Move coins to your bank."""
        await self.move_bank(ctx, amount, True)

    @commands.command(name='withdraw', extras={'usage': 'withdraw <amount|all>'})
    async def withdraw(self, ctx, amount: str):
        """Move coins from your bank."""
        await self.move_bank(ctx, amount, False)

    @commands.command(name='crime')
    async def crime(self, ctx):
        """Take a risk for a chance to earn coins."""
        now = int(time.time())
        amount = random.randint(100, 599)
        won = random.random() > 0.4
        async with self.transaction():
            wallet, _ = await self.account(ctx.author.id)
            async with self.conn.execute('SELECT crime FROM economy_accounts WHERE user_id=?', (ctx.author.id,)) as cur:
                last = (await cur.fetchone())[0]
            if last + 7200 > now:
                result = None
            else:
                delta = min(amount, MAX_COINS-wallet) if won else -min(amount, wallet)
                await self.change(ctx.author.id, delta, 'Crime')
                await self.conn.execute('UPDATE economy_accounts SET crime=? WHERE user_id=?', (now, ctx.author.id))
                result = delta
        if result is None:
            return await ctx.send(view=error('You can try again in two hours.'))
        await ctx.send(view=success(f'You earned **{result} coins**!') if won else error(f'You lost **{-result} coins**.'))

    async def play_bet(self, ctx, amount, delta, detail, *, coinflip_won=False):
        if not 0 < amount <= MAX_COINS:
            return await ctx.send(view=error('Enter a positive bet.'))
        async with self.transaction():
            wallet, _ = await self.account(ctx.author.id)
            if wallet < amount:
                message = 'You do not have enough coins.'
                ok = False
            elif wallet + delta > MAX_COINS or wallet + delta < 0:
                message = 'That payout cannot be processed.'
                ok = False
            else:
                await self.change(ctx.author.id, delta, 'Game')
                if coinflip_won:
                    await self.conn.execute('INSERT INTO economy_objectives (user_id,day,coinflip) VALUES (?,?,1) '
                                            'ON CONFLICT(user_id,day) DO UPDATE SET coinflip=1',
                                            (ctx.author.id, int(time.time()) // 86400))
                message = f'{detail}\n**Wager** `{amount:,}` · **Change** `{delta:+,}`\nBalance: **{wallet + delta}** coins.'
                ok = True
        view = success(message) if ok and delta >= 0 else neutral_box(ui.TextDisplay(message)) if ok else error(message)
        await ctx.send(view=view)

    @commands.command(name='bet', extras={'usage': 'bet <amount>'})
    async def bet(self, ctx, amount: int):
        """Bet on a coin flip."""
        won = random.random() < 0.5
        await self.play_bet(ctx, amount, amount if won else -amount, f'You {"won" if won else "lost"} **{amount}** coins', coinflip_won=won)

    @commands.command(name='gamble', extras={'usage': 'gamble <amount|all>'})
    async def gamble(self, ctx, amount: str):
        """Gamble coins on a random outcome."""
        if amount.lower() == 'all':
            async with self.transaction():
                amount, _ = await self.account(ctx.author.id)
        else:
            try:
                amount = int(amount)
            except ValueError:
                return await ctx.send(view=error('Enter an amount or `all`.'))
        won = random.random() < 0.45
        await self.play_bet(ctx, amount, amount if won else -amount, f'You {"won" if won else "lost"} **{amount}** coins')

    @commands.command(name='blackjack', aliases=['bj'], extras={'usage': 'blackjack <amount>'})
    async def blackjack(self, ctx, amount: int):
        """Play a quick round of blackjack."""
        card = lambda: min(random.randint(1, 13), 10)
        player, dealer = card() + card(), card() + card()
        won = player > dealer and player <= 21
        await self.play_bet(ctx, amount, amount if won else -amount,
                            f'You: **{player}** · Dealer: **{dealer}** — you {"won" if won else "lost"} **{amount}**')

    @commands.command(name='plinko', extras={'usage': 'plinko <amount>'})
    async def plinko(self, ctx, amount: int):
        """Drop a ball for a random payout."""
        numerator = random.choice((0, 1, 2, 3, 6, 3, 2, 1, 0))
        multiplier = numerator / 2
        delta = (amount * numerator + 1) // 2 - amount
        await self.play_bet(ctx, amount, delta, f'Landed on **{multiplier}x** — result **{delta:+}**')

    @commands.command(name='roulette', extras={'usage': 'roulette <amount> <red|black|green>'})
    async def roulette(self, ctx, amount: int, choice: str):
        """Bet on a roulette colour."""
        choice = choice.lower()
        if choice not in ('red', 'black', 'green'):
            return await ctx.send(view=error('Choose red, black or green.'))
        roll = random.random()
        result = 'green' if roll < .05 else 'red' if roll < .525 else 'black'
        delta = amount * (13 if choice == 'green' else 1) if choice == result else -amount
        await self.play_bet(ctx, amount, delta, f'Landed on **{result}** — result **{delta:+}**')

    @commands.command(name='highlow', aliases=['hl'], extras={'usage': 'highlow <amount> <high|low>'})
    async def highlow(self, ctx, amount: int, guess: str):
        """Guess whether the next card will be higher or lower."""
        guess = guess.lower()
        if guess not in ('high', 'low'):
            return await ctx.send(view=error('Choose high or low.'))
        current, next_card = random.randint(1, 13), random.randint(1, 13)
        actual = 'high' if next_card > current else 'low' if next_card < current else 'tie'
        won = actual == guess
        await self.play_bet(ctx, amount, amount if won else -amount,
                            f'**{current}** → **{next_card}** ({actual}) — you {"won" if won else "lost"} **{amount}**')

    @commands.command(name='bombs', extras={'usage': 'bombs <amount> [mines]'} )
    async def bombs(self, ctx, amount: int, mines: int = 3):
        """Try to avoid mines for a payout."""
        if not 0 < amount <= MAX_COINS:
            return await ctx.send(view=error('Enter a positive bet.'))
        mines = max(1, min(24, mines))
        safe = 25 - mines
        won = random.random() < safe / 25
        delta = math.floor(amount * ((25 / safe) * .95 - 1) + .5) if won else -amount
        await self.play_bet(ctx, amount, delta, f'{"Avoided" if won else "Hit"} **{mines}** mines — result **{delta:+}**')

    @commands.command(name='ladder', extras={'usage': 'ladder <amount> [rung]'})
    async def ladder(self, ctx, amount: int, rung: int = 1):
        """Bet on climbing a ladder."""
        if not 0 < amount <= MAX_COINS:
            return await ctx.send(view=error('Enter a positive bet.'))
        rung = max(1, min(5, rung))
        won = random.random() < 1 - rung * .15
        delta = (amount * rung * 8 + 5) // 10 if won else -amount
        await self.play_bet(ctx, amount, delta, f'Rung **{rung}** — result **{delta:+}**')

    @commands.command(name='crash', extras={'usage': 'crash <amount> [cashout]'})
    async def crash(self, ctx, amount: int, cashout: float = 2):
        """Choose when to cash out before a random crash."""
        if not 0 < amount <= MAX_COINS or not math.isfinite(cashout) or not 1 <= cashout <= 21:
            return await ctx.send(view=error('Enter a positive bet and a cashout from 1 to 21.'))
        point = 1 + random.random() * random.random() * 20
        delta = math.floor(amount * cashout + .5) - amount if cashout <= point else -amount
        await self.play_bet(ctx, amount, delta, f'Crashed at **{point:.2f}x** — result **{delta:+}**')

    @commands.command(name='rob', extras={'usage': 'rob <user>'})
    async def rob(self, ctx, user: discord.User):
        """Try to steal coins from another user's wallet."""
        if user.id == ctx.author.id:
            return await ctx.send(view=error('Choose another user.'))
        now = int(time.time())
        async with self.transaction():
            wallet, _ = await self.account(ctx.author.id)
            target, _ = await self.account(user.id)
            async with self.conn.execute("SELECT used_at FROM economy_cooldowns WHERE user_id=? AND kind='rob'", (ctx.author.id,)) as cur:
                cooldown = await cur.fetchone()
            if cooldown and cooldown[0] + 3600 > now:
                message, ok = 'You can try again in an hour.', False
            elif target < 100:
                message, ok = 'That user needs at least 100 coins.', False
            elif random.random() > .5:
                amount = min(target // 5, MAX_COINS - wallet)
                await self.change(user.id, -amount, 'Robbed')
                await self.change(ctx.author.id, amount, 'Robbery')
                message, ok = f'You stole **{amount}** coins.', True
            else:
                amount = min(wallet, target // 10)
                await self.change(ctx.author.id, -amount, 'Robbery fine')
                message, ok = f'You were caught and paid **{amount}** coins.', True
            if not cooldown or cooldown[0] + 3600 <= now:
                await self.conn.execute("INSERT OR REPLACE INTO economy_cooldowns VALUES (?, 'rob', ?)", (ctx.author.id, now))
        await ctx.send(view=success(message) if ok else error(message))

    @commands.command(name='scratch')
    async def scratch(self, ctx):
        """Buy a scratch card for 50 coins."""
        prize = math.floor(50 * (1 + random.random() * 4) + .5) if random.random() < .3 else 0
        await self.play_bet(ctx, 50, prize - 50, f'Scratch card prize: **{prize}**')

    @commands.command(name='tier')
    async def tier(self, ctx):
        """Show your economy tier."""
        async with self.transaction():
            wallet, bank = await self.account(ctx.author.id)
        total = wallet + bank
        tier = next(name for threshold, name in reversed(((0, 'Bronze'), (1000, 'Silver'), (10000, 'Gold'), (100000, 'Platinum'), (1000000, 'Diamond'))) if total >= threshold)
        await ctx.send(view=box(ui.TextDisplay(f'### {tier}\nNet worth: **{total}** coins.')))

    @commands.command(name='economy')
    async def economy(self, ctx):
        """Show economy totals and your balance."""
        async with self.transaction():
            wallet, bank = await self.account(ctx.author.id)
            async with self.conn.execute('SELECT COALESCE(SUM(wallet), 0) FROM economy_accounts') as cur:
                total = (await cur.fetchone())[0]
        await ctx.send(view=box(ui.TextDisplay(f'### Economy\nIn circulation: **{total}**\nWallet: **{wallet}** · Bank: **{bank}**')))

    async def admin_balance(self, ctx, user, amount, action):
        if amount is not None and not 0 <= amount <= MAX_COINS:
            return await ctx.send(view=error('Enter a non-negative amount.'))
        async with self.transaction():
            wallet, _ = await self.account(user.id)
            if action == 'add':
                if not amount or wallet + amount > MAX_COINS:
                    new = None
                else:
                    new = wallet + amount
            elif action == 'remove':
                if not amount:
                    new = None
                else:
                    new = max(0, wallet - amount)
            else:
                new = amount or 0
            if new is not None:
                await self.change(user.id, new - wallet, 'Adjustment')
                if action == 'resetbank':
                    await self.conn.execute('UPDATE economy_accounts SET bank=0 WHERE user_id=?', (user.id,))
        if new is None:
            return await ctx.send(view=error('That amount cannot be applied.'))
        await ctx.send(view=success(f'Balance for **{discord.utils.escape_markdown(user.display_name)}**: **{new}** coins.'))

    @commands.command(name='addbalance', aliases=['give'])
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def addbalance(self, ctx, user: discord.User, amount: int):
        """Add coins to a user."""
        await self.admin_balance(ctx, user, amount, 'add')

    @commands.command(name='removebalance', aliases=['take'])
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def removebalance(self, ctx, user: discord.User, amount: int):
        """Remove coins from a user."""
        await self.admin_balance(ctx, user, amount, 'remove')

    @commands.command(name='setbal')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def setbal(self, ctx, user: discord.User, amount: int):
        """Set a user's coin balance."""
        await self.admin_balance(ctx, user, amount, 'set')

    @commands.command(name='resetbalance')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def resetbalance(self, ctx, user: discord.User):
        """Reset a user's wallet and bank."""
        await self.admin_balance(ctx, user, None, 'resetbank')

    @commands.command(name='resetbal')
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def resetbal(self, ctx, user: discord.User):
        """Reset a user's wallet."""
        await self.admin_balance(ctx, user, None, 'set')

    @commands.command(name='bankrupt')
    async def bankrupt(self, ctx):
        """Reset your money and receive 50 relief coins once a day."""
        now = int(time.time())
        async with self.transaction():
            wallet, _ = await self.account(ctx.author.id)
            async with self.conn.execute("SELECT used_at FROM economy_cooldowns WHERE user_id=? AND kind='bankrupt'", (ctx.author.id,)) as cur:
                row = await cur.fetchone()
            if row and row[0] + 86400 > now:
                ok = False
            else:
                await self.change(ctx.author.id, 50-wallet, 'Bankruptcy')
                await self.conn.execute('UPDATE economy_accounts SET bank=0 WHERE user_id=?', (ctx.author.id,))
                await self.conn.execute("INSERT OR REPLACE INTO economy_cooldowns VALUES (?, 'bankrupt', ?)", (ctx.author.id, now))
                ok = True
        await ctx.send(view=success('Balance reset with **50** relief coins.') if ok else error('You can declare bankruptcy once per day.'))

    @commands.command(name='credit')
    async def credit(self, ctx):
        """Show your fictional economy credit score."""
        async with self.transaction():
            wallet, _ = await self.account(ctx.author.id)
            async with self.conn.execute('SELECT amount FROM economy_loans WHERE user_id=?', (ctx.author.id,)) as cur:
                row = await cur.fetchone()
        debt = row[0] if row else 0
        score = max(300, min(850, 500 + wallet // 100 - debt // 50))
        await ctx.send(view=box(ui.TextDisplay(f'### Credit Score\n**{score}** / 850\nOutstanding loan: **{debt}**')))

    @commands.command(name='loan', extras={'usage': 'loan <amount|repay>'})
    async def loan(self, ctx, value: str):
        """Take or repay an economy loan."""
        async with self.transaction():
            wallet, _ = await self.account(ctx.author.id)
            async with self.conn.execute('SELECT amount FROM economy_loans WHERE user_id=?', (ctx.author.id,)) as cur:
                row = await cur.fetchone()
            if value.lower() == 'repay':
                if not row:
                    message, ok = 'You have no outstanding loan.', False
                elif not wallet:
                    message, ok = 'You have no coins to repay with.', False
                else:
                    payment = min(wallet, row[0])
                    await self.change(ctx.author.id, -payment, 'Loan repayment')
                    if payment == row[0]:
                        await self.conn.execute('DELETE FROM economy_loans WHERE user_id=?', (ctx.author.id,))
                    else:
                        await self.conn.execute('UPDATE economy_loans SET amount=amount-? WHERE user_id=?', (payment, ctx.author.id))
                    message, ok = f'Repaid **{payment}** coins; **{row[0]-payment}** remain.', True
            else:
                try:
                    amount = int(value)
                except ValueError:
                    amount = 0
                debt = (amount * 115 + 50) // 100
                if row:
                    message, ok = 'Repay your existing loan first.', False
                elif not 0 < amount <= min(500 + wallet * 2, MAX_COINS-wallet) or debt > MAX_COINS:
                    message, ok = 'That loan amount is unavailable.', False
                else:
                    await self.conn.execute('INSERT INTO economy_loans VALUES (?, ?)', (ctx.author.id, debt))
                    await self.change(ctx.author.id, amount, 'Loan')
                    message, ok = f'Loaned **{amount}** coins; repay **{debt}**.', True
        await ctx.send(view=success(message) if ok else error(message))

    @commands.group(name='business', invoke_without_command=True, case_insensitive=True)
    async def business(self, ctx):
        """View your businesses and the available catalog."""
        async with self.lock:
            async with self.conn.execute('SELECT name FROM economy_businesses WHERE user_id=? ORDER BY id', (ctx.author.id,)) as cur:
                rows = await cur.fetchall()
        text = ', '.join(row[0] for row in rows) if rows else 'None yet.'
        await ctx.send(view=box(ui.TextDisplay(f'### Businesses\n{text}\n-# Catalog: lemonstand (500), cafe (2000), techstartup (10000)')))

    @business.command(name='buy', extras={'usage': 'business buy <name>'})
    async def business_buy(self, ctx, name: str):
        """Buy a business with your wallet balance."""
        catalog = {'lemonstand': 500, 'cafe': 2000, 'techstartup': 10000}
        name = name.lower()
        if name not in catalog:
            return await ctx.send(view=error('Choose lemonstand, cafe or techstartup.'))
        cost = catalog[name]
        async with self.transaction():
            wallet, _ = await self.account(ctx.author.id)
            if wallet < cost:
                ok = False
            else:
                await self.change(ctx.author.id, -cost, 'Business purchase')
                await self.conn.execute('INSERT INTO economy_businesses (user_id, name, last_collect) VALUES (?, ?, ?)', (ctx.author.id, name, int(time.time())))
                ok = True
        await ctx.send(view=success(f'Bought **{name}** for **{cost}** coins.') if ok else error('You do not have enough coins.'))

    @business.command(name='collect')
    async def business_collect(self, ctx):
        """Collect income from all your businesses."""
        rates = {'lemonstand': 20, 'cafe': 90, 'techstartup': 500}
        now = int(time.time())
        async with self.transaction():
            wallet, _ = await self.account(ctx.author.id)
            async with self.conn.execute('SELECT name, last_collect FROM economy_businesses WHERE user_id=?', (ctx.author.id,)) as cur:
                rows = await cur.fetchall()
            amount = sum(max(0, now-last) * rates[name] // 3600 for name, last in rows if name in rates)
            if wallet + amount <= MAX_COINS and rows:
                await self.change(ctx.author.id, amount, 'Business income')
                await self.conn.execute('UPDATE economy_businesses SET last_collect=? WHERE user_id=?', (now, ctx.author.id))
                ok = True
            else:
                ok = False
        await ctx.send(view=success(f'Collected **{amount}** coins.') if ok else error('No businesses or balance limit reached.'))

    @commands.command(name='market')
    async def market(self, ctx):
        """Show hourly market prices."""
        hour = int(time.time() // 3600)
        prices = {name: math.floor(base * (1 + math.sin(hour + len(name)) * .15) + .5)
                  for name, base in {'alpha': 100, 'beta': 250, 'gamma': 40}.items()}
        await ctx.send(view=box(ui.TextDisplay('### Market Prices\n' + '\n'.join(f'**{name.upper()}** — {price}' for name, price in prices.items()))))

    @commands.command(name='transactions')
    async def transactions(self, ctx):
        """View your recent transfers and rewards."""
        async with self.lock:
            async with self.conn.execute('SELECT kind, amount, created FROM economy_transactions WHERE user_id=? ORDER BY id DESC LIMIT 10', (ctx.author.id,)) as cur:
                rows = await cur.fetchall()
        text = '\n'.join(f'{kind}: **{amount:+}** · <t:{created}:R>' for kind, amount, created in rows)
        await ctx.send(view=box(ui.TextDisplay('### Recent Transactions\n' + (text or 'No transactions yet.'))))

    @commands.command(name='richlist')
    async def richlist(self, ctx):
        """Show the richest coin balances."""
        async with self.lock:
            async with self.conn.execute('SELECT user_id, wallet FROM economy_accounts ORDER BY wallet DESC, user_id LIMIT 10') as cur:
                rows = await cur.fetchall()
        lines = '\n'.join(f'`{i}.` <@{uid}> — **{amount}** coins' for i, (uid, amount) in enumerate(rows, 1))
        await ctx.send(view=box(ui.TextDisplay('### Rich List\n' + (lines or 'No economy data yet.'))), allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(Economy())
