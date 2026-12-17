"""在暫存目錄模擬 Linux /proc 與站點設定。所有 WP-CLI 及 Caddy 呼叫皆離線。"""
import fcntl
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "serpwatch-site" / "host.py"
SPEC = importlib.util.spec_from_file_location("site_host", SCRIPT)
host = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(host)

NETWORK = "https://main.example"
DOMAIN = "publisher.example"
KEY = "ab" * 16
TITLE = "編輯部 & 生活手記"
IP = "1.1.1.1"
LOGIN = {"username": "site-editor", "password": "private-application-password"}


def payload(action, **kwargs):
    request = dict(network=NETWORK, action=action, domain=DOMAIN, title=TITLE, key=KEY)
    return (json.dumps({**request, **kwargs}) + "\n").encode()


class HostTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sites = self.root / "sites"
        self.sites.mkdir()
        self.route = self.sites / (DOMAIN + ".caddy")
        self.main = self.root / "Caddyfile"
        self.main.write_text(f"(sw-multisite) {{\n    file_server\n}}\nimport {self.sites}/*.caddy\n")
        self.php = self.root / "wordpress.php"
        self.php.touch()
        self.cli = self.root / "wp"
        self.caddy = self.root / "caddy"
        for tool in (self.cli, self.caddy):
            tool.touch(mode=0o755)
        self.config = dict(network=NETWORK, public_ip=IP, wp_cli=str(self.cli), wp_path=str(self.root),
                           caddy=str(self.caddy), caddyfile=str(self.main), sites_dir=str(self.sites))
        self.configure()
        self.proc = self.root / "proc"
        self.processes("caddy", "caddy", "php-fpm")
        for name, path in (("ROOT", self.root), ("PROC", self.proc)):
            mock = patch.object(host, name, path)
            self.addCleanup(mock.stop)
            mock.start()
        mock = patch.object(host.subprocess, "run", side_effect=self.execute)
        self.addCleanup(mock.stop)
        self.run_cmd = mock.start()

    def configure(self, **changes):
        (self.root / "config.json").write_text(json.dumps({**self.config, **changes}))

    def processes(self, *names):
        for old in self.proc.glob("*/comm"):
            old.unlink()
        for i, name in enumerate(names, 1):
            path = self.proc / str(i)
            path.mkdir(parents=True, exist_ok=True)
            (path / "comm").write_text(name + "\n")

    def execute(self, cmd, **kwargs):
        self.assertFalse(kwargs.get("shell"))
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertNotIn("SSH_ORIGINAL_COMMAND", kwargs["env"])
        self.assertNotIn(KEY, str(cmd))
        self.assertNotIn(TITLE, str(cmd))
        if cmd[0] == str(self.cli):
            self.assertEqual(cmd, [str(self.cli), "--path=" + str(self.root), "--url=" + NETWORK,
                                   "--no-color", "eval-file", str(self.php)])
            req = json.loads(kwargs["input"])
            if req["action"] == "create":
                self.assert_locked()
            data = dict(ok=True, network=NETWORK, domain=req["domain"], **LOGIN)
            return subprocess.CompletedProcess(cmd, 0, json.dumps(data).encode())
        self.assert_locked()
        self.assertIn(cmd[1], ("validate", "reload"))
        self.assertEqual(cmd, [str(self.caddy), cmd[1], "--config", str(self.main), "--adapter", "caddyfile"])
        return subprocess.CompletedProcess(cmd, 0)

    def assert_locked(self):
        with (self.sites / ".serpwatch.lock").open() as lock:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def assert_error(self, result):
        self.assertEqual(set(result), {"ok", "error"})
        self.assertIs(result["ok"], False)
        self.assertTrue(result["error"].isprintable())
        for secret in (KEY, LOGIN["password"], "stderr-private"):
            self.assertNotIn(secret, result["error"])

    def test_empty_check_validates_wordpress_before_server_without_credentials_or_route(self):
        result = host.handle(payload("check", key="", domain="", title=""))
        self.assertEqual(result, dict(ok=True, network=NETWORK, domain="", ip=IP, server="caddy"))
        self.assertEqual([c.args[0][0] for c in self.run_cmd.call_args_list], [str(self.cli), str(self.caddy)])
        self.assertEqual(self.run_cmd.call_args.args[0][1], "validate")
        self.assertFalse(self.route.exists())

    def test_domain_check_never_reloads_or_publishes_any_config(self):
        self.configure(server="caddy")
        self.processes()
        self.assertTrue(host.handle(payload("check"))["ok"])
        self.assertEqual(self.run_cmd.call_count, 2)
        self.assertFalse(self.route.exists())

    def test_only_matching_key_can_create_and_route_retry_keeps_same_file(self):
        self.assert_error(host.handle(payload("create")))
        self.run_cmd.assert_not_called()
        before = self.main.read_bytes()
        route = host.handle(payload("route"))
        self.assertEqual(route, dict(ok=True, network=NETWORK, domain=DOMAIN, ip=IP, server="caddy"))
        self.assertEqual([c.args[0][1] for c in self.run_cmd.call_args_list], ["validate", "reload"])
        digest = hashlib.sha256(KEY.encode("ascii")).hexdigest()
        content = self.route.read_text()
        self.assertTrue(content.startswith(DOMAIN + " {\n"))
        self.assertIn("handle /.well-known/serpwatch-site {", content)
        self.assertIn(f'respond "{digest}" 200', content)
        self.assertIn("import sw-multisite", content)
        self.assertNotIn(KEY, content)
        ino = self.route.stat().st_ino
        self.assertEqual(host.handle(payload("route")), route)
        self.assertEqual(self.route.stat().st_ino, ino)
        self.assertEqual(self.main.read_bytes(), before)
        self.run_cmd.reset_mock()
        for action in ("route", "create"):
            self.assert_error(host.handle(payload(action, key="a" * 32)))
        self.run_cmd.assert_not_called()
        self.assertEqual(host.handle(payload("create")), {**route, **LOGIN})
        self.assertEqual(self.run_cmd.call_count, 1)
        self.assertEqual(json.loads(self.run_cmd.call_args.kwargs["input"]), json.loads(payload("create")))

    def test_invalid_configuration_and_non_public_addresses_never_run_commands(self):
        for ip in (None, "", "127.0.0.1", "192.168.0.1", "192.88.99.1", "224.0.0.1", "::1", 123):
            self.configure(public_ip=ip)
            result = host.handle(payload("check"))
            self.assert_error(result)
            self.assertIn("public_ip", result["error"])
        self.configure(wp_cli="bin/wp")
        self.assert_error(host.handle(payload("check")))
        self.run_cmd.assert_not_called()

    def test_invalid_requests_cannot_change_targets_or_add_commands(self):
        for changes in [dict(domain="main.example"), dict(domain="a.example\nimport other"),
                        dict(domain="../name.example"), dict(domain="invalid..example"),
                        dict(domain="127.0.0.1"), dict(domain=""), dict(title="\n"), dict(title=""),
                        dict(key="not-a-key"), dict(key="A" * 32), dict(network="https://wrong.example"),
                        dict(command="/bin/other"), dict(title=[]), dict(sites_dir="/another")]:
            with self.subTest(changes=changes):
                self.assert_error(host.handle(payload("route", **changes)))
        for raw in (payload("other"), b"[]", b"{}", b"X" * 8193,
                    payload("check") + payload("create"), b'{"action":"check",' + payload("route")[1:]):
            self.assert_error(host.handle(raw))
        self.run_cmd.assert_not_called()
        self.assertFalse(self.route.exists())

    def test_existing_file_or_symlink_is_not_overwritten(self):
        self.route.write_text("administrator content")
        self.assert_error(host.handle(payload("route")))
        self.assertEqual(self.route.read_text(), "administrator content")
        self.route.unlink()
        self.route.symlink_to(self.main)
        self.assert_error(host.handle(payload("route")))
        self.assertTrue(self.route.is_symlink())
        self.run_cmd.assert_not_called()

    def test_validate_and_reload_failures_roll_back_only_fresh_snippet(self):
        ok = subprocess.CompletedProcess([], 0)
        error = subprocess.CompletedProcess([], 1, b"stderr-private")
        for sequence in ([error], [ok, error], [subprocess.TimeoutExpired("stderr-private", 20)]):
            self.run_cmd.side_effect = sequence
            self.assert_error(host.handle(payload("route")))
            self.assertFalse(self.route.exists())
        self.run_cmd.side_effect = [ok, ok, error]
        self.assertTrue(host.handle(payload("route"))["ok"])
        original = self.route.read_bytes()
        self.assert_error(host.handle(payload("route")))
        self.assertEqual(self.route.read_bytes(), original)

    def test_caddyfile_must_include_snippet_and_sites_import(self):
        for text in ("(sw-multisite) {\n}\n", f"import {self.sites}/*.caddy\n"):
            self.main.write_text(text)
            self.assert_error(host.handle(payload("route")))
            self.assertFalse(self.route.exists())
        self.run_cmd.assert_not_called()

    def test_ambiguous_or_unsupported_services_stop_after_wordpress_check(self):
        for processes, expected in [((), "未偵測"), (("apache2", "httpd"), "Apache"),
                                    (("nginx", "caddy"), "nginx"), (("httpd", "nginx"), "Apache")]:
            self.processes(*processes)
            self.run_cmd.reset_mock()
            result = host.handle(payload("check"))
            self.assert_error(result)
            self.assertIn(expected, result["error"])
            self.assertEqual(self.run_cmd.call_count, 1)
            self.assertEqual(self.run_cmd.call_args.args[0][0], str(self.cli))

    def test_nginx_uses_fixed_local_adapter_and_reports_only_safe_errors(self):
        self.processes("nginx", "nginx")
        adapter = self.root / "nginx_adapter.py"
        adapter.write_text(
            'def web(config, action, domain, key):\n'
            '    assert config["server"] == "nginx"\n'
            '    if action == "route": raise ValueError("路由設定衝突。")\n'
            '    if action == "create": raise RuntimeError("stderr-private")\n'
        )
        self.assertEqual(host.handle(payload("check"))["server"], "nginx")
        self.assertEqual(host.handle(payload("route")), {"ok": False, "error": "路由設定衝突。"})
        self.assert_error(host.handle(payload("create")))
        self.assertEqual(self.run_cmd.call_count, 1)

    def test_invalid_wp_receipts_do_not_echo_secrets_or_trigger_caddy(self):
        for data in [b"stderr-private", b"[]", json.dumps(dict(ok=True, domain=DOMAIN,
                     network="https://elsewhere.example", **LOGIN)).encode()]:
            self.run_cmd.reset_mock()
            self.run_cmd.side_effect = [subprocess.CompletedProcess([], 0, data)]
            self.assert_error(host.handle(payload("check")))
            self.assertEqual(self.run_cmd.call_count, 1)
