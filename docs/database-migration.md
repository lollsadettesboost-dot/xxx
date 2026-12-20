<!-- coderabbit-ai-generated:v1 -->

# Database migration

Stop every bot instance first. In a shell with the bot's data volume mounted, replace `EXISTING_DATABASE.db` with the current filename and run:

```bash
python tools/migrate_database.py data/EXISTING_DATABASE.db --bot-stopped
```

The command checks the database, copies it to `data/liability.db`, verifies the copy, and removes the original. It refuses to overwrite an existing destination. Restart the bot afterward. Until migration, the bot continues using the existing database.
