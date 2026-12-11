"""Investigator settings: the repo-root `.env` is read, the environment wins, secrets stay hidden."""

import importlib.util
import io
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI

from agent_debugger_api import config, main
from agent_debugger_api.config import PROJECT_ROOT, InvestigatorSettings, get_investigator_settings
from agent_debugger_api.investigator import anthropic_messages, bedrock_converse, bedrock_provider, factory
from agent_debugger_api.investigator.attempts import InMemoryAttemptStore

KEY = "sk-ant-test-not-a-real-key"
SECRETS = {
    "ANTHROPIC_API_KEY": KEY,
    "AWS_BEARER_TOKEN_BEDROCK": "bearer-test-secret",
    "AWS_ACCESS_KEY_ID": "access-test-secret",
    "AWS_SECRET_ACCESS_KEY": "secret-test-secret",
    "AWS_SESSION_TOKEN": "session-test-secret",
}
ENV_FILE = InvestigatorSettings.model_config["env_file"]  # as tests/__init__.py left it


class SettingsCase(unittest.TestCase):
    # tests/__init__.py already removed every investigator variable from the environment.
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / ".env"
        for patch in (
            mock.patch.dict(InvestigatorSettings.model_config, env_file=self.path),
            mock.patch.dict(os.environ, {"AWS_EC2_METADATA_DISABLED": "true"}),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def dotenv(self, **values):
        self.path.write_text("".join(f"{name}={value}\n" for name, value in values.items()), encoding="utf-8")


class SourceTests(SettingsCase):
    def test_the_suite_never_reads_the_real_env_file(self):
        self.assertIsNone(ENV_FILE)

    def test_the_app_reads_the_repo_root_env_file(self):
        spec = importlib.util.spec_from_file_location("fresh_config", config.__file__)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.InvestigatorSettings.model_config["env_file"], PROJECT_ROOT / ".env")

    def test_defaults_without_a_file_or_environment(self):
        settings = get_investigator_settings()
        self.assertEqual((settings.investigator_mode, settings.investigator_provider), ("agent", "scripted"))
        self.assertEqual(
            (settings.investigator_max_concurrent, settings.investigator_daily_user_limit, settings.investigator_daily_global_limit),
            (1, 20, 200),
        )
        self.assertIsNone(settings.anthropic_api_key)

    def test_every_setting_only_in_the_file_is_used(self):
        values = {
            "INVESTIGATOR_MODE": "single", "INVESTIGATOR_PROVIDER": "bedrock", "INVESTIGATOR_MODEL_ID": "m",
            "INVESTIGATOR_MAX_CONCURRENT": "3", "INVESTIGATOR_DAILY_USER_LIMIT": "4",
            "INVESTIGATOR_DAILY_GLOBAL_LIMIT": "5", "INVESTIGATOR_MAX_ATTEMPTS": "6",
            "BEDROCK_MODEL_ID": "b", "AWS_REGION": "eu-west-1", "AWS_PROFILE": "p", **SECRETS,
        }  # fmt: skip
        self.assertEqual({name.lower() for name in values}, set(InvestigatorSettings.model_fields))
        self.dotenv(**values)
        self.assertEqual(dict(get_investigator_settings().environ()), values)
        self.assertEqual(factory.mode_from_env(), "single")
        self.assertEqual(InMemoryAttemptStore().max_attempts, 6)

    def test_the_environment_overrides_the_file_also_with_an_empty_value(self):
        self.dotenv(INVESTIGATOR_PROVIDER="anthropic", ANTHROPIC_API_KEY=KEY, INVESTIGATOR_DAILY_USER_LIMIT="4")
        os.environ.update(INVESTIGATOR_PROVIDER="scripted", ANTHROPIC_API_KEY="", INVESTIGATOR_DAILY_USER_LIMIT="9")
        settings = get_investigator_settings()
        self.assertEqual((settings.investigator_provider, settings.investigator_daily_user_limit), ("scripted", 9))
        self.assertNotIn("ANTHROPIC_API_KEY", settings.environ())
        self.assertIsInstance(factory.loop_provider_from_env(), factory.ScriptedReader)

    def test_a_count_that_is_no_number_is_the_default_and_one_too_low_is_raised(self):
        self.dotenv(INVESTIGATOR_MAX_CONCURRENT="many", INVESTIGATOR_DAILY_USER_LIMIT="", INVESTIGATOR_DAILY_GLOBAL_LIMIT="-5")
        settings = get_investigator_settings()
        self.assertEqual(
            (settings.investigator_max_concurrent, settings.investigator_daily_user_limit, settings.investigator_daily_global_limit),
            (1, 20, 0),
        )
        self.dotenv(INVESTIGATOR_MAX_CONCURRENT="0")
        self.assertEqual(get_investigator_settings().investigator_max_concurrent, 1)


class ProviderTests(SettingsCase):
    def test_an_anthropic_key_only_in_the_file_reaches_the_client(self):
        self.dotenv(INVESTIGATOR_PROVIDER="anthropic", ANTHROPIC_API_KEY=KEY, INVESTIGATOR_MODEL_ID="claude-test")
        provider = factory.loop_provider_from_env()  # builds a client; makes no call
        self.assertEqual((provider.model_id, provider._client.api_key), ("claude-test", KEY))
        self.assertNotIn("ANTHROPIC_API_KEY", os.environ)

    def test_the_environments_key_wins(self):
        self.dotenv(INVESTIGATOR_PROVIDER="anthropic", ANTHROPIC_API_KEY=KEY)
        os.environ["ANTHROPIC_API_KEY"] = "other-key"
        self.assertEqual(factory.loop_provider_from_env()._client.api_key, "other-key")

    def test_aws_settings_only_in_the_file_reach_boto3(self):
        for mode, model in (("agent", "INVESTIGATOR_MODEL_ID"), ("single", "BEDROCK_MODEL_ID")):
            with self.subTest(mode), mock.patch.dict(os.environ):
                self.dotenv(
                    INVESTIGATOR_PROVIDER="bedrock", AWS_REGION="us-west-2",
                    AWS_BEARER_TOKEN_BEDROCK=SECRETS["AWS_BEARER_TOKEN_BEDROCK"], **{model: "m"},
                )  # fmt: skip
                build = factory.loop_provider_from_env if mode == "agent" else factory.provider_from_env
                provider = build()
                self.assertEqual((provider.model_id, provider.region), ("m", "us-west-2"))
                sent = []

                def stop(request, **kwargs):
                    sent.append(request.headers.get("Authorization"))
                    raise RuntimeError("no network in tests")

                provider._client.meta.events.register("before-send.bedrock-runtime.Converse", stop)
                with self.assertRaises(RuntimeError):
                    provider._client.converse(modelId="m", messages=[{"role": "user", "content": [{"text": "x"}]}])
                header = sent[0].decode() if isinstance(sent[0], bytes) else sent[0]
                self.assertEqual(header, f"Bearer {SECRETS['AWS_BEARER_TOKEN_BEDROCK']}")

    def test_an_aws_variable_already_set_stays(self):
        self.dotenv(INVESTIGATOR_PROVIDER="bedrock", AWS_BEARER_TOKEN_BEDROCK="from-file", AWS_PROFILE="")
        os.environ["AWS_BEARER_TOKEN_BEDROCK"] = ""
        with mock.patch.object(bedrock_converse, "make_client", return_value=object()):
            factory.loop_provider_from_env()
        self.assertEqual(os.environ["AWS_BEARER_TOKEN_BEDROCK"], "")
        self.assertNotIn("AWS_PROFILE", os.environ)

    def test_aws_settings_are_not_exported_for_another_provider_or_an_explicit_mapping(self):
        self.dotenv(INVESTIGATOR_PROVIDER="anthropic", **SECRETS)
        before = dict(os.environ)
        factory.loop_provider_from_env()
        with mock.patch.object(bedrock_converse, "make_client", return_value=object()):
            factory.loop_provider_from_env({"INVESTIGATOR_PROVIDER": "bedrock", "AWS_REGION": "us-west-2"})
        with mock.patch.object(bedrock_provider, "make_client", return_value=object()):
            factory.provider_from_env({"INVESTIGATOR_PROVIDER": "bedrock", "BEDROCK_MODEL_ID": "m", "AWS_REGION": "us-west-2"})
        self.assertEqual(dict(os.environ), before)

    def test_the_warm_up_starts_for_a_provider_only_in_the_file(self):
        self.dotenv(INVESTIGATOR_PROVIDER="anthropic", ANTHROPIC_API_KEY=KEY)
        app = FastAPI()
        with mock.patch.object(main, "WarmUpGate") as gate:
            self.assertIs(main.start_investigator_warm_up(app), gate.return_value)
        mode, provider = app.state.investigator_provider
        self.assertEqual(mode, "agent")
        self.assertIsInstance(provider, anthropic_messages.AnthropicToolLoopProvider)


class SecrecyTests(SettingsCase):
    def assert_hidden(self, text):
        for secret in SECRETS.values():
            self.assertNotIn(secret, text)

    def test_no_secret_in_any_repr(self):
        self.dotenv(INVESTIGATOR_PROVIDER="anthropic", **SECRETS)
        settings = get_investigator_settings()
        environ = settings.environ()
        self.assertEqual(environ["ANTHROPIC_API_KEY"], KEY)
        provider = factory.loop_provider_from_env()
        for value in (settings, settings.model_dump(), settings.model_dump_json(), environ, [environ], provider, vars(provider)):
            self.assert_hidden(f"{value} {value!r}")
        self.assertIn("ANTHROPIC_API_KEY", repr(environ))

    def test_no_secret_in_a_settings_error(self):
        with self.assertRaises(ValueError) as raised:
            InvestigatorSettings(anthropic_api_key=[KEY])
        self.assert_hidden(f"{raised.exception} {raised.exception!r}")

    def test_no_secret_in_the_logs_when_the_provider_is_built_warmed_up_or_fails(self):
        out = io.StringIO()
        handler = logging.StreamHandler(out)
        root = logging.getLogger()
        level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.setLevel, level)
        self.addCleanup(root.removeHandler, handler)
        self.dotenv(INVESTIGATOR_PROVIDER="anthropic", **SECRETS)
        client = mock.Mock()
        client.messages.create.side_effect = RuntimeError(f"failed with {KEY}")
        with mock.patch.object(anthropic_messages, "make_client", return_value=client):
            gate = main.start_investigator_warm_up(FastAPI())
            self.addCleanup(gate.stop)
            self.assertTrue(gate.wait(5))
        with mock.patch.object(anthropic_messages, "make_client", side_effect=ValueError(KEY)):
            self.assertIsNone(main.start_investigator_warm_up(FastAPI()))
        self.dotenv(INVESTIGATOR_PROVIDER="bedrock", AWS_REGION="us-west-2", **SECRETS)
        with mock.patch.dict(os.environ):
            factory.loop_provider_from_env()
        self.assertIn("warm-up", out.getvalue())
        self.assert_hidden(out.getvalue())


if __name__ == "__main__":
    unittest.main()
