import tempfile
import unittest

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from slack_clacks.configuration.database import (
    ensure_db_updated,
    get_engine,
    run_migrations,
)


class TestMigrations(unittest.TestCase):
    def test_initial_migration(self):
        engine = get_engine(config_dir=":memory:")
        self.addCleanup(engine.dispose)

        with engine.connect() as connection:
            run_migrations(connection)

            inspector = inspect(connection)

            table_names = inspector.get_table_names()
            self.assertIn("contexts", table_names)
            self.assertIn("current_context", table_names)

            contexts_columns = {
                col["name"] for col in inspector.get_columns("contexts")
            }
            self.assertEqual(
                contexts_columns,
                {
                    "name",
                    "access_token",
                    "user_id",
                    "workspace_id",
                    "app_type",
                    "timezone",
                },
            )

            current_context_columns = {
                col["name"] for col in inspector.get_columns("current_context")
            }
            self.assertEqual(current_context_columns, {"timestamp", "context_name"})

            contexts_pk = inspector.get_pk_constraint("contexts")
            self.assertEqual(contexts_pk["constrained_columns"], ["name"])

            current_context_pk = inspector.get_pk_constraint("current_context")
            self.assertEqual(current_context_pk["constrained_columns"], ["timestamp"])

            current_context_fks = inspector.get_foreign_keys("current_context")
            self.assertEqual(len(current_context_fks), 1)
            fk = current_context_fks[0]
            self.assertEqual(fk["constrained_columns"], ["context_name"])
            self.assertEqual(fk["referred_table"], "contexts")
            self.assertEqual(fk["referred_columns"], ["name"])
            self.assertEqual(fk["options"]["ondelete"], "CASCADE")

    def test_context_timezone_upgrade_and_downgrade_preserve_existing_data(self):
        previous = "a1b2c3d4e5f6"
        cfg = Config()
        cfg.set_main_option("script_location", "slack_clacks:alembic")
        with tempfile.TemporaryDirectory() as config_dir:
            engine = get_engine(config_dir)
            with engine.begin() as conn:
                cfg.attributes["connection"] = conn
                command.upgrade(cfg, previous)
                conn.exec_driver_sql(
                    "INSERT INTO contexts (name, access_token, user_id, workspace_id, "
                    "app_type) VALUES ('work', 'token', 'U1', 'T1', 'cookie')"
                )
                conn.exec_driver_sql(
                    "INSERT INTO current_context VALUES (CURRENT_TIMESTAMP, 'work')"
                )
                conn.exec_driver_sql(
                    "INSERT INTO aliases (alias, context, target_type, platform, "
                    "target_id) VALUES ('me', 'work', 'user', 'slack', 'U1')"
                )

            ensure_db_updated(config_dir)
            with engine.begin() as conn:
                self.assertEqual(
                    conn.exec_driver_sql("SELECT name, timezone FROM contexts").all(),
                    [("work", None)],
                )
                conn.exec_driver_sql("UPDATE contexts SET timezone='Europe/London'")
                cfg.attributes["connection"] = conn
                command.downgrade(cfg, previous)

            with engine.connect() as conn:
                columns = [c["name"] for c in inspect(conn).get_columns("contexts")]
                self.assertNotIn("timezone", columns)
                self.assertEqual(
                    conn.exec_driver_sql("SELECT access_token FROM contexts").all(),
                    [("token",)],
                )
                self.assertEqual(
                    conn.exec_driver_sql(
                        "SELECT context_name FROM current_context"
                    ).all(),
                    [("work",)],
                )
                self.assertEqual(
                    conn.exec_driver_sql("SELECT alias, context FROM aliases").all(),
                    [("me", "work")],
                )
                self.assertEqual(
                    conn.exec_driver_sql(
                        "SELECT version_num FROM alembic_version"
                    ).scalar_one(),
                    previous,
                )
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
