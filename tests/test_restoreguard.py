import os
import tempfile
import unittest

from utils import db
from utils.restoreguard import referenced_files, referenced_tables


class RestoreGuardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old = os.getcwd()
        self.directory = tempfile.TemporaryDirectory()
        os.chdir(self.directory.name)
        await db.init()
        self.gid, self.channel, self.role = 123456789012345678, 223456789012345678, 323456789012345678

    async def asyncTearDown(self):
        await db.conn.close()
        db.conn = None
        db.DB_PATH = db.DEFAULT_DB_PATH
        os.chdir(self.old)
        self.directory.cleanup()

    async def test_guild_prefix_alone_is_safe_but_role_and_json_references_block(self):
        await db.execute('INSERT INTO guilds VALUES (?,?)', self.gid, ',')
        await db.execute('CREATE TABLE settings (guild_id INTEGER, channel_id INTEGER, config TEXT)')
        await db.execute('INSERT INTO settings VALUES (?,?,?)', 999, self.channel, '{}')
        await db.execute('CREATE TABLE labels (guild_id INTEGER, data TEXT)')
        await db.execute('INSERT INTO labels VALUES (?,?)', 999, '{"role": "' + str(self.role) + '"}')
        found = await referenced_tables(db.DB_PATH, self.gid, {self.channel, self.role})
        self.assertEqual(found, {'settings', 'labels'})

    async def test_message_references_and_cross_server_configuration_block(self):
        await db.execute('CREATE TABLE panel (guild_id INTEGER, message_id INTEGER)')
        await db.execute('INSERT INTO panel VALUES (?,?)', self.gid, 423456789012345678)
        await db.execute('CREATE TABLE cross_config (source_id INTEGER, value TEXT)')
        await db.execute('INSERT INTO cross_config VALUES (?,?)', self.gid, 'x')
        found = await referenced_tables(db.DB_PATH, self.gid, set())
        self.assertEqual(found, {'panel', 'cross_config'})

    async def test_backup_payloads_and_credentials_are_not_scanned(self):
        await db.execute('CREATE TABLE server_backups (data TEXT)')
        await db.execute('INSERT INTO server_backups VALUES (?)', str(self.role))
        await db.execute('CREATE TABLE credentials (guild_id INTEGER, token TEXT)')
        await db.execute('INSERT INTO credentials VALUES (?,?)', 999, str(self.role))
        self.assertEqual(await referenced_tables(db.DB_PATH, self.gid, {self.role}), set())

    async def test_restart_and_emoji_files_block_invalidating_saved_ids(self):
        with open('data/restart.json', 'w') as file:
            file.write('{"channel": %d}' % self.channel)
        with open('data/emojis.json', 'w') as file:
            file.write('{"help": "<:example:%d>"}' % self.role)
        self.assertEqual(referenced_files('data', self.gid, {self.channel, self.role}), {'restart.json', 'emojis.json'})
