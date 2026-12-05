import sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from jarvis import legacy_n8n_overrides


class RunnerPortabilityTests(unittest.TestCase):
    def test_fresh_profile_does_not_create_an_invalid_transport(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(legacy_n8n_overrides({'CODEX_HOME':home}), [])
            Path(home,'config.toml').write_text('model = "existing-model"\n')
            self.assertEqual(legacy_n8n_overrides({'CODEX_HOME':home}), [])

    def test_existing_optional_server_is_still_disabled_without_editing_config(self):
        with tempfile.TemporaryDirectory() as home:
            p=Path(home,'config.toml')
            for name in ['n8n','"n8n"',"'n8n'"]:
                content='[mcp_servers.'+name+']\nurl = "https://example.invalid/mcp"\n'
                p.write_text(content)
                self.assertEqual(legacy_n8n_overrides({'CODEX_HOME':home}),['-c','mcp_servers.n8n.enabled=false'])
                self.assertEqual(p.read_text(),content)
