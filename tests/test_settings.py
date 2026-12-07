import unittest
from pathlib import Path

from schneider_plc_rtu_mcp.core.settings import Settings, env_value
from schneider_plc_rtu_mcp.core.tool_policy import ToolPolicy
from schneider_plc_rtu_mcp.pserver.broker import BrokerProfile, select_profile


class SettingsTests(unittest.TestCase):
    def test_legacy_names_are_aliases(self):
        settings = Settings.from_env({
            "CE_MCP_TOOL_PROFILE": "full", "CE_MCP_ENABLE_ONLINE": "1",
            "CE_MCP_XPDF_CONTEXT": "  C:\context.xpdf ", "REMOTECONNECT_HOME": "D:\RC",
        })
        self.assertEqual(settings.tool_profile, "full")
        self.assertEqual(settings.enable_online, "1")
        self.assertEqual(settings.xpdf_context, "C:\context.xpdf")
        self.assertEqual(settings.remoteconnect_home, "D:\RC")

    def test_prefixed_name_wins_even_when_empty(self):
        environment = {"SEMCP_TOOL_PROFILE": "inspect", "CE_MCP_TOOL_PROFILE": "full",
                       "SEMCP_ENABLE_ONLINE": "", "CE_MCP_ENABLE_ONLINE": "1"}
        self.assertEqual(Settings.from_env(environment).tool_profile, "inspect")
        self.assertEqual(env_value("ENABLE_ONLINE", environment), "")

    def test_defaults_match_v020(self):
        settings = Settings.from_env({}, cwd=Path.cwd())
        self.assertEqual(settings.tool_profile, "offline")
        self.assertEqual(settings.com_timeout_seconds, "120")
        self.assertEqual(settings.broker_progid, "PSBroker.PServerBroker.1")
        self.assertEqual(settings.broker_context_progid, "PServerBroker.PServerBrokerContext.1")

    def test_policy_accepts_prefixed_names(self):
        policy = ToolPolicy({"SEMCP_TOOL_PROFILE": "full", "SEMCP_ENABLE_ONLINE": "yes"})
        self.assertTrue(policy.online)


class BrokerProfileTests(unittest.TestCase):
    def test_xpdf_context_selects_scadapack_profile(self):
        settings = Settings.from_env({"CE_MCP_XPDF_CONTEXT": "x.xpdf", "CE_MCP_LIBSET_VERSION": "16.2"})
        self.assertEqual(select_profile(settings), BrokerProfile(xpdf="x.xpdf", libset="16.2"))
        self.assertEqual(select_profile(settings).product, "scadapack_x70")
        self.assertEqual(select_profile(settings, "control_expert"), BrokerProfile())

    def test_default_is_control_expert(self):
        settings = Settings.from_env({"CE_MCP_BROKER_PROGID": "Custom.Broker.1"})
        self.assertEqual(select_profile(settings), BrokerProfile(progid="Custom.Broker.1"))
        self.assertEqual(select_profile(settings).product, "control_expert")
        with self.assertRaises(ValueError):
            select_profile(settings, "unknown")


if __name__ == "__main__":
    unittest.main()


class RunPruningTests(unittest.TestCase):
    def test_runs_keep_setting(self):
        from schneider_plc_rtu_mcp.core.workspace import runs_to_keep

        self.assertEqual(runs_to_keep(Settings.from_env({})), 200)
        self.assertEqual(runs_to_keep(Settings.from_env({"SEMCP_RUNS_KEEP": " 5 "})), 5)
        self.assertEqual(runs_to_keep(Settings.from_env({"SEMCP_RUNS_KEEP": "0"})), 0)
        for bad in ("-1", "many", "2.5"):
            with self.subTest(value=bad), self.assertRaisesRegex(ValueError, "SEMCP_RUNS_KEEP"):
                runs_to_keep(Settings.from_env({"SEMCP_RUNS_KEEP": bad}))

    def test_prune_keeps_the_newest_runs_and_ignores_other_entries(self):
        import tempfile

        from schneider_plc_rtu_mcp.core.workspace import prune_runs

        with tempfile.TemporaryDirectory() as directory:
            runs = Path(directory)
            names = [f"2026010{day}T120000-0000000{day}" for day in range(1, 6)]
            for name in names:
                (runs / name).mkdir()
                (runs / name / "result.json").write_text("{}", encoding="utf-8")
            (runs / "notes").mkdir()
            (runs / "20260101T000000-loose.txt").write_text("x", encoding="utf-8")
            self.assertEqual(prune_runs(runs, 0), [])
            self.assertEqual(prune_runs(runs, 2), names[:3])
            remaining = sorted(entry.name for entry in runs.iterdir())
            self.assertEqual(remaining, sorted([*names[3:], "notes", "20260101T000000-loose.txt"]))
            self.assertEqual(prune_runs(runs, 2), [])
            self.assertEqual(prune_runs(runs / "missing", 2), [])
