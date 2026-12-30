from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.kino_config import (
    KinoConfigError,
    apply_defaults,
    load_config,
    load_defaults,
    load_into_env,
    parse_duration_seconds,
    reload_if_changed,
    validate_config,
    worker_state,
)
from scripts.worker_jobs import JOBS
from scripts import kino_config as kino_config_module

YAML_AVAILABLE = kino_config_module.yaml is not None


EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "kino.example.yml"


@unittest.skipUnless(YAML_AVAILABLE, "PyYAML is required for config tests")
class KinoConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        kino_config_module.reset_for_tests()
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "kino.yml"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write(self, text: str) -> Path:
        self.path.write_text(text, encoding="utf-8")
        return self.path

    def test_missing_file_is_compatibility_mode(self) -> None:
        with patch.dict(os.environ, {"KINO_CONFIG_FILE": str(self.path)}, clear=False):
            self.assertIsNone(load_config())

    def test_yaml_overrides_environment(self) -> None:
        self.write(
            """
version: 1
app:
  public_url: https://config.example
  api:
    rate_limit_per_second: 12
database:
  host: db
  user: postgres
  password: secret
  name: movies
providers:
  kinopoisk:
    api_key: kp-key
"""
        )
        env = {"PUBLIC_BASE_URL": "https://env.example", "API_RATE_LIMIT_PER_SECOND": "8"}
        with patch.dict(os.environ, env, clear=False):
            config = load_config(self.path)
            assert config is not None
            applied = config.service_env()
            self.assertEqual(applied["PUBLIC_BASE_URL"], "https://config.example")
            self.assertEqual(applied["API_RATE_LIMIT_PER_SECOND"], "12")
            self.assertEqual(applied["KP_API_KEY"], "kp-key")
            self.assertEqual(applied["DATABASE_URL"], "postgresql://postgres:secret@db:5432/movies")

    def test_interpolation_and_defaults(self) -> None:
        self.write(
            """
version: 1
app:
  public_url: "${PUBLIC_URL}"
telegram:
  oidc_client_secret: "${MISSING_TOKEN}"
  admin_usernames: "${MISSING_USER:-fallback-user}"
  admin_telegram_ids:
    - "1"
    - "2"
env:
  CUSTOM_SETTING: "42"
"""
        )
        with patch.dict(os.environ, {"PUBLIC_URL": "https://env.example"}, clear=False):
            config = load_config(self.path)
            assert config is not None
            applied = config.service_env()
            self.assertEqual(applied["PUBLIC_BASE_URL"], "https://env.example")
            self.assertEqual(applied["TELEGRAM_OIDC_CLIENT_SECRET"], "")
            self.assertEqual(applied["ADMIN_USERNAMES"], "fallback-user")
            self.assertEqual(applied["ADMIN_TELEGRAM_IDS"], "1,2")
            self.assertEqual(applied["CUSTOM_SETTING"], "42")
            self.assertTrue(any("MISSING_TOKEN" in warning for warning in config.warnings))

    def test_database_url_quotes_credentials(self) -> None:
        self.write(
            """
version: 1
database:
  host: db
  port: 5433
  user: "user name"
  password: "p@ss/word"
  name: movies
"""
        )
        config = load_config(self.path)
        assert config is not None
        self.assertEqual(
            config.service_env()["DATABASE_URL"],
            "postgresql://user%20name:p%40ss%2Fword@db:5433/movies",
        )

    def test_worker_schedule_options_and_provider_gate(self) -> None:
        self.write(
            """
version: 1
timezone: Europe/Minsk
providers:
  kinopoisk:
    enabled: false
workers:
  kp-audit-worker:
    enabled: true
    schedule: "04:10"
    limit: 500
    rps: 7
  catalog-stats:
    enabled: false
  metadata-worker:
    enabled: true
    schedule: "06:00,18:00"
    every: 2h
"""
        )
        config = load_config(self.path)
        assert config is not None
        state = worker_state(config, JOBS["kp-audit-worker"])
        self.assertFalse(state["enabled"])
        self.assertFalse(state["requires_ok"])
        self.assertEqual(state["env"]["KP_AUDIT_RUN_AT"], "04:10")
        self.assertEqual(state["env"]["KP_AUDIT_LIMIT"], "500")
        self.assertEqual(state["env"]["KP_AUDIT_RPS"], "7")
        self.assertEqual(state["env"]["KP_AUDIT_TIMEZONE"], "Europe/Minsk")

        metadata = worker_state(config, JOBS["metadata-worker"])
        self.assertEqual(metadata["env"]["METADATA_WORKER_RUN_AT"], "06:00,18:00")
        self.assertNotIn("METADATA_WORKER_BATCH", metadata["env"])

        stats = worker_state(config, JOBS["catalog-stats"])
        self.assertFalse(stats["enabled"])

    def test_catalog_sync_env_gate_without_config(self) -> None:
        with patch.dict(os.environ, {"CATALOG_SYNC_ENABLED": "false", "CATALOG_SYNC_ROLE": "export"}, clear=False):
            state = worker_state(None, JOBS["catalog-sync-export"])
            self.assertFalse(state["enabled"])
            self.assertIn("source disabled", state["reason"])
        with patch.dict(os.environ, {"CATALOG_SYNC_ENABLED": "true", "CATALOG_SYNC_ROLE": "import"}, clear=False):
            state = worker_state(None, JOBS["catalog-sync-export"])
            self.assertFalse(state["enabled"])
            self.assertIn("role is import", state["reason"])

    def test_catalog_sync_role_gate(self) -> None:
        self.write(
            """
version: 1
sources:
  catalog_sync:
    enabled: true
    role: export
workers:
  catalog-sync-export:
    enabled: true
  catalog-sync-import:
    enabled: true
"""
        )
        config = load_config(self.path)
        assert config is not None
        exporter = worker_state(config, JOBS["catalog-sync-export"])
        importer = worker_state(config, JOBS["catalog-sync-import"])
        self.assertTrue(exporter["enabled"])
        self.assertFalse(importer["enabled"])
        self.assertIn("role is export", importer["reason"])

    def test_catalog_sync_requires_explicit_role(self) -> None:
        self.write(
            """
version: 1
sources:
  catalog_sync:
    enabled: true
workers:
  catalog-sync-export:
    enabled: true
  catalog-sync-import:
    enabled: true
"""
        )
        config = load_config(self.path)
        assert config is not None
        exporter = worker_state(config, JOBS["catalog-sync-export"])
        importer = worker_state(config, JOBS["catalog-sync-import"])
        self.assertFalse(exporter["enabled"])
        self.assertFalse(importer["enabled"])
        self.assertIn("role is not configured", exporter["reason"])
        self.assertIn("role is not configured", importer["reason"])

    def test_kp_collections_requires_api_keys_not_kinopoisk(self) -> None:
        self.write(
            """
version: 1
providers:
  kinopoisk:
    enabled: true
workers:
  kp-collections:
    enabled: true
"""
        )
        config = load_config(self.path)
        assert config is not None
        with patch.dict(os.environ, {"KP_API_KEY": "real-kp", "API_KEYS": ""}, clear=False):
            state = worker_state(config, JOBS["kp-collections"])
            self.assertFalse(state["enabled"])
            self.assertIn("API_KEYS", state["reason"])
        with patch.dict(os.environ, {"KP_API_KEY": "", "API_KEYS": "real-api-key"}, clear=False):
            state = worker_state(config, JOBS["kp-collections"])
            self.assertTrue(state["enabled"], state)

    def test_provider_key_from_config_is_seen_by_gate(self) -> None:
        self.write(
            """
version: 1
providers:
  tmdb:
    enabled: true
    api_key: literal-tmdb-key
workers:
  metadata-worker:
    enabled: true
"""
        )
        config = load_config(self.path, environ={})
        assert config is not None
        with patch.dict(os.environ, {"TMDB_API_KEY": ""}, clear=False):
            state = worker_state(config, JOBS["metadata-worker"])
            self.assertTrue(state["enabled"], state)

    def test_kp_gate_accepts_key_list(self) -> None:
        self.write(
            """
version: 1
workers:
  kp-audit-worker:
    enabled: true
"""
        )
        config = load_config(self.path)
        assert config is not None
        with patch.dict(os.environ, {"KP_API_KEY": "", "KP_API_KEYS": "key1,key2"}, clear=False):
            state = worker_state(config, JOBS["kp-audit-worker"])
            self.assertTrue(state["enabled"], state)

    def test_daily_updater_requires_only_core_providers(self) -> None:
        self.write(
            """
version: 1
providers:
  tmdb:
    enabled: true
  kinopoisk:
    enabled: false
  omdb:
    enabled: false
  alloha:
    enabled: false
  anime:
    enabled: true
workers:
  daily-updater:
    enabled: true
"""
        )
        config = load_config(self.path)
        assert config is not None
        with patch.dict(os.environ, {
            "DB_PASSWORD": "db-secret",
            "TMDB_API_KEY": "real-tmdb-key",
            "KP_API_KEY": "",
            "KP_API_KEYS": "",
            "OMDB_API_KEY": "",
            "APBUGALL_TOKEN": "",
            "INTRODB_API_KEYS": "",
            "MAL_CLIENT_ID": "",
        }, clear=False):
            state = worker_state(config, JOBS["daily-updater"])
            self.assertTrue(state["enabled"], state)
            self.assertEqual(state["reason"], "")
        with patch.dict(os.environ, {
            "DB_PASSWORD": "",
            "TMDB_API_KEY": "real-tmdb-key",
        }, clear=False):
            missing_db = worker_state(config, JOBS["daily-updater"])
            self.assertFalse(missing_db["enabled"])
            self.assertIn("DB_PASSWORD", missing_db["reason"])
        with patch.dict(os.environ, {
            "DB_PASSWORD": "db-secret",
            "TMDB_API_KEY": "",
        }, clear=False):
            missing_tmdb = worker_state(config, JOBS["daily-updater"])
            self.assertFalse(missing_tmdb["enabled"])
            self.assertIn("tmdb key", missing_tmdb["reason"])

    def test_worker_fingerprint_ignores_unrelated_config_keys(self) -> None:
        base = """
version: 1
app:
  public_url: https://one.example
telegram:
  oidc_client_secret: token-one
providers:
  tmdb:
    api_key: tmdb-one
  kinopoisk:
    api_key: kp-one
workers:
  kp-audit-worker:
    enabled: true
    limit: 100
  metadata-worker:
    enabled: true
"""
        self.write(base)
        config1 = load_config(self.path)
        assert config1 is not None
        kp1 = worker_state(config1, JOBS["kp-audit-worker"])["fingerprint"]
        metadata1 = worker_state(config1, JOBS["metadata-worker"])["fingerprint"]

        self.write(base.replace("https://one.example", "https://two.example")
                      .replace("token-one", "token-two")
                      .replace("tmdb-one", "tmdb-two"))
        config2 = load_config(self.path)
        assert config2 is not None
        self.assertEqual(worker_state(config2, JOBS["kp-audit-worker"])["fingerprint"], kp1)
        # metadata-worker depends on TMDB, so its fingerprint must change.
        self.assertNotEqual(worker_state(config2, JOBS["metadata-worker"])["fingerprint"], metadata1)

        self.write(base.replace("kp-one", "kp-two"))
        config3 = load_config(self.path)
        assert config3 is not None
        self.assertNotEqual(worker_state(config3, JOBS["kp-audit-worker"])["fingerprint"], kp1)
        self.assertEqual(worker_state(config3, JOBS["metadata-worker"])["fingerprint"], metadata1)

        self.write(base.replace("limit: 100", "limit: 200"))
        config4 = load_config(self.path)
        assert config4 is not None
        self.assertNotEqual(worker_state(config4, JOBS["kp-audit-worker"])["fingerprint"], kp1)

    def test_invalid_worker_type_is_reported(self) -> None:
        self.write(
            """
version: 1
workers:
  kp-audit-worker:
    enabled: "yes"
"""
        )
        config = load_config(self.path)
        assert config is not None
        errors, _ = validate_config(config, JOBS)
        self.assertTrue(any("workers.kp-audit-worker.enabled" in error for error in errors))

    def test_unknown_version_is_rejected(self) -> None:
        self.write("version: 2\n")
        with self.assertRaises(KinoConfigError):
            load_config(self.path)

    def test_parse_duration(self) -> None:
        self.assertEqual(parse_duration_seconds("30s"), 30)
        self.assertEqual(parse_duration_seconds("15m"), 900)
        self.assertEqual(parse_duration_seconds("6h"), 21600)
        self.assertEqual(parse_duration_seconds("2d"), 172800)
        self.assertEqual(parse_duration_seconds(45), 45)
        self.assertIsNone(parse_duration_seconds("nope"))

    def test_defaults_fill_missing_keys(self) -> None:
        defaults = load_defaults()
        self.assertEqual(defaults.get("UPDATER_RUN_AT"), "00:00")
        self.assertEqual(defaults.get("DB_PASSWORD"), "")
        target = {"SOME_EXISTING": "value"}
        applied = apply_defaults(target)
        self.assertEqual(target["UPDATER_RUN_AT"], "00:00")
        self.assertEqual(target["SOME_EXISTING"], "value")
        self.assertIn("UPDATER_RUN_AT", applied)

    def test_defaults_do_not_override_environment(self) -> None:
        target = {"UPDATER_RUN_AT": "05:05"}
        apply_defaults(target)
        self.assertEqual(target["UPDATER_RUN_AT"], "05:05")

    def test_defaults_cover_env_example(self) -> None:
        example = Path(__file__).resolve().parents[1] / ".env.example"
        expected = set()
        for raw in example.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                expected.add(line.split("=", 1)[0].strip())
        self.assertEqual(sorted(expected - set(load_defaults())), [])

    def test_load_into_env_applies_defaults_without_config(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            load_into_env()
            self.assertEqual(os.environ["UPDATER_RUN_AT"], "00:00")
            self.assertEqual(os.environ["DB_PASSWORD"], "")

    def test_reload_restores_previous_environment_value(self) -> None:
        self.write(
            """
version: 1
app:
  public_url: https://config.example
"""
        )
        with patch.dict(os.environ, {"PUBLIC_BASE_URL": "https://env.example"}, clear=False):
            load_into_env(self.path)
            self.assertEqual(os.environ["PUBLIC_BASE_URL"], "https://config.example")
            self.write("version: 1\n")
            self.assertTrue(reload_if_changed())
            self.assertEqual(os.environ["PUBLIC_BASE_URL"], "https://env.example")

    def test_explicit_missing_config_does_not_fall_back_to_default_paths(self) -> None:
        with tempfile.TemporaryDirectory() as cwd:
            default = Path(cwd) / "config" / "kino.yml"
            default.parent.mkdir(parents=True)
            default.write_text("version: 1\n", encoding="utf-8")
            missing = Path(cwd) / "missing.yml"
            previous = os.getcwd()
            os.chdir(cwd)
            try:
                with patch.dict(os.environ, {"KINO_CONFIG_FILE": str(missing)}, clear=False):
                    from scripts.kino_config import find_config_path

                    self.assertIsNone(find_config_path())
                    self.assertIsNone(load_config())
                self.assertIsNone(load_config(missing))
            finally:
                os.chdir(previous)

    def test_reload_literal_to_env_placeholder_uses_baseline_environment(self) -> None:
        self.write(
            """
version: 1
app:
  public_url: https://literal.example
"""
        )
        with patch.dict(os.environ, {"PUBLIC_BASE_URL": "https://env.example"}, clear=False):
            load_into_env(self.path)
            self.assertEqual(os.environ["PUBLIC_BASE_URL"], "https://literal.example")
            self.write(
                """
version: 1
app:
  public_url: "${PUBLIC_BASE_URL}"
"""
            )
            os.utime(self.path, (self.path.stat().st_atime, self.path.stat().st_mtime + 2))
            self.assertTrue(reload_if_changed())
            self.assertEqual(os.environ["PUBLIC_BASE_URL"], "https://env.example")

    def test_removed_config_keeps_current_values_and_worker_opt_in(self) -> None:
        self.write(
            """
version: 1
app:
  public_url: https://config.example
workers:
  catalog-stats:
    enabled: false
"""
        )
        with patch.dict(os.environ, {"PUBLIC_BASE_URL": "https://env.example"}, clear=False):
            load_into_env(self.path)
            self.assertEqual(os.environ["PUBLIC_BASE_URL"], "https://config.example")
            self.path.unlink()
            self.assertFalse(reload_if_changed())
            self.assertEqual(os.environ["PUBLIC_BASE_URL"], "https://config.example")
            config = kino_config_module.current_config()
            self.assertIsNotNone(config)
            assert config is not None
            state = worker_state(config, JOBS["kp-audit-worker"])
            self.assertFalse(state["enabled"])
            self.assertEqual(
                worker_state(config, JOBS["catalog-stats"])["enabled"],
                False,
            )

    def test_worker_is_opt_in_when_config_exists(self) -> None:
        self.write(
            """
version: 1
providers: {}
workers:
  catalog-stats: {}
"""
        )
        config = load_config(self.path)
        assert config is not None
        listed = worker_state(config, JOBS["catalog-stats"])
        missing = worker_state(config, JOBS["kp-audit-worker"])
        self.assertTrue(listed["enabled"])
        self.assertFalse(missing["enabled"])

    def test_missing_provider_key_disables_worker(self) -> None:
        self.write(
            """
version: 1
providers:
  tmdb:
    enabled: true
workers:
  metadata-worker:
    enabled: true
"""
        )
        config = load_config(self.path)
        assert config is not None
        with patch.dict(os.environ, {"TMDB_API_KEY": "replace-with-tmdb-key"}, clear=False):
            missing = worker_state(config, JOBS["metadata-worker"])
            self.assertFalse(missing["enabled"])
            self.assertIn("tmdb key", missing["reason"])
        with patch.dict(os.environ, {"TMDB_API_KEY": "real-tmdb-key"}, clear=False):
            ready = worker_state(config, JOBS["metadata-worker"])
            self.assertTrue(ready["enabled"])

    def test_legacy_mode_keeps_worker_enabled_without_config(self) -> None:
        with patch.dict(os.environ, {"ENABLE_DAILY_UPDATER": "false"}, clear=False):
            state = worker_state(None, JOBS["catalog-stats"])
            self.assertTrue(state["enabled"])
            daily = worker_state(None, JOBS["daily-updater"])
            self.assertFalse(daily["enabled"])

    def test_example_config_contains_every_job(self) -> None:
        config = load_config(EXAMPLE, environ={})
        assert config is not None
        missing = sorted(set(JOBS) - set(config.section("workers")))
        self.assertEqual(missing, [])
        errors, _ = validate_config(config, JOBS)
        self.assertEqual(errors, [])
        self.assertEqual(config.service_env().get("CACHE_EPOCH"), "1")
        idm = worker_state(config, JOBS["id-mappings-sync"])
        self.assertTrue(idm["enabled"])
        self.assertEqual(idm["env"]["ID_MAPPINGS_SYNC_RUN_AT"], "02:30")
        self.assertEqual(idm["env"]["ID_MAPPINGS_CACHE_TTL_DAYS"], "30")
        anime = worker_state(config, JOBS["anime-mappings-overlay"])
        self.assertTrue(anime["enabled"])
        self.assertEqual(anime["env"]["ANIME_OVERLAY_SYNC_RUN_AT"], "03:00")
        self.assertEqual(anime["env"]["ANIME_OVERLAY_CACHE_TTL_DAYS"], "30")

    def test_example_worker_limits_are_positive_defaults(self) -> None:
        config = load_config(EXAMPLE, environ={})
        assert config is not None
        expected = {
            "people-enrichment": ("PEOPLE_LIMIT", 200000),
            "kp-stills-sync": ("KP_STILLS_LIMIT", 2500),
            "kp-seasons-sync": ("KP_SEASONS_LIMIT", 1500),
            "tmdb-alias-backfill": ("TMDB_ALIAS_LIMIT", 80000),
            "kp-rich-sync": ("KP_RICH_LIMIT", 20000),
            "episode-backfill": ("EPISODE_BACKFILL_LIMIT", 500),
            "kp-collection-ids": ("KP_COLLECTION_IDS_LIMIT", 200),
        }
        for worker, (env_name, expected_value) in expected.items():
            with self.subTest(worker=worker):
                env = worker_state(config, JOBS[worker])["env"]
                self.assertIn(env_name, env)
                self.assertEqual(int(env[env_name]), expected_value)
                self.assertNotEqual(int(env[env_name]), 1)
        audit_env = worker_state(config, JOBS["imdb-graphql-audit"])["env"]
        if "IMDB_GRAPHQL_AUDIT_LIMIT" in audit_env:
            self.assertNotEqual(audit_env["IMDB_GRAPHQL_AUDIT_LIMIT"], "1")

    def test_env_example_matches_catalog_sync_gap_default(self) -> None:
        root = Path(__file__).resolve().parents[1]

        def read_value(path: Path, name: str) -> str:
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith(f"{name}="):
                    return line.split("=", 1)[1].strip()
            self.fail(f"{name} not found in {path}")

        example = read_value(root / ".env.example", "CATALOG_SYNC_MAX_GAP_HOURS")
        defaults = read_value(root / "config" / "defaults.env", "CATALOG_SYNC_MAX_GAP_HOURS")
        self.assertEqual(example, "24")
        self.assertEqual(defaults, "24")
        self.assertEqual(example, defaults)

    def test_load_into_env_uses_config(self) -> None:
        self.write(
            """
version: 1
app:
  public_url: https://from-config.example
"""
        )
        with patch.dict(os.environ, {"PUBLIC_BASE_URL": "https://from-env.example"}, clear=False):
            load_into_env(self.path)
            self.assertEqual(os.environ["PUBLIC_BASE_URL"], "https://from-config.example")


if __name__ == "__main__":
    unittest.main()
