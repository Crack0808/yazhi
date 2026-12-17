"""僅使用暫存目錄與模擬程序。測試不會呼叫 sudo、Nginx 或 Certbot。"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "deploy/serpwatch-site/nginx_adapter.py"
SPEC = importlib.util.spec_from_file_location("nginx_adapter", SCRIPT)
ng = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ng)
DOMAIN = "blog.example.com"
KEY = "a3" * 16


class BoundaryTests(unittest.TestCase):
    @patch.object(ng.subprocess, "run")
    def test_exact_sudo_invocation_and_safe_messages(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, b"ok\n")
        ng.web({"command": "other", "path": "/tmp/override"}, "route", DOMAIN, KEY)
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["/usr/bin/sudo", "-n", "/usr/bin/python3", "-I",
                                   "/opt/serpwatch-site/nginx_adapter.py"])
        self.assertEqual(json.loads(kwargs["input"]), {"action": "route", "domain": DOMAIN, "key": KEY})
        self.assertFalse(kwargs.get("shell"))
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertLessEqual(kwargs["timeout"], 210)
        for response in (subprocess.CompletedProcess([], 1, b"conflict\n"),
                         subprocess.CompletedProcess([], 0, KEY.encode()), subprocess.TimeoutExpired(KEY, 5)):
            run.side_effect = [response]
            with self.assertRaises(ValueError) as exc:
                ng.web({}, "check", "", "")
            self.assertIn(str(exc.exception), ng.MESSAGES.values())
            self.assertNotIn(KEY, str(exc.exception))
            self.assertLessEqual(run.call_args.kwargs["timeout"], 20)

    @patch.object(ng.subprocess, "run")
    def test_invalid_data_never_reaches_sudo(self, run):
        for action, name, key in (("bad", DOMAIN, KEY), ("check", "", KEY), ("route", "", ""),
                                  ("create", DOMAIN, "xyz"), ("check", DOMAIN, KEY.upper()),
                                  ("route", "abc.com;\ninclude /tmp/test", KEY), ("route", "../a.b", KEY),
                                  ("route", "-flag.com", KEY), ("route", "127.0.0.1", KEY),
                                  ("route", "a.中文", KEY), ("route", "a..com", KEY), ("check", None, "")):
            with self.assertRaises(ValueError):
                ng.web({}, action, name, key)
        run.assert_not_called()

    @patch.object(ng, "_environment")
    def test_privileged_input_rejects_duplicates_extra_fields_and_commands(self, environment):
        for body in (b"[]", b"{}", b'{"action":"check","domain":"","key":"","path":"other"}',
                     b'{"action":"check","action":"","domain":"","key":""}',
                     b'{"action":"check","domain":"","key":"unused"}', b'{"action":"reload","domain":"","key":""}',
                     b'{"action":"check","domain":"","key":""}{}', b" " * 1025, b"\xff"):
            with self.assertRaises(ValueError):
                ng._request(body)
        environment.assert_not_called()

    @patch.object(ng, "_request")
    def test_root_entry_requires_isolated_python_and_exact_arguments(self, request):
        with patch.object(ng.os, "geteuid", return_value=0) as uid, patch.object(ng, "sys") as runtime:
            runtime.flags.isolated = True
            runtime.argv = [str(ng.SCRIPT), "--extra"]
            self.assertEqual(ng._main(), "access")
            runtime.argv = [str(ng.SCRIPT)]
            runtime.flags.isolated = False
            self.assertEqual(ng._main(), "access")
            runtime.flags.isolated = True
            uid.return_value = 22
            self.assertEqual(ng._main(), "access")
            request.assert_not_called()
            uid.return_value = 0
            request.side_effect = ValueError(KEY)
            self.assertEqual(ng._main(), "unsafe")
            runtime.stdin.buffer.read.assert_called_once_with(1025)

    @patch.object(ng.Path, "lstat")
    def test_root_only_paths_refuse_writable_ancestors_links_and_non_root_files(self, lstat):
        file = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_uid=0, st_nlink=1)
        directory = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0, st_nlink=1)
        lstat.side_effect = [file, directory, directory]
        ng._trusted(Path("/dir/file"))
        for bad in (dict(st_uid=42), dict(st_mode=stat.S_IFLNK | 0o777), dict(st_nlink=2),
                    dict(st_mode=stat.S_IFREG | 0o664)):
            lstat.side_effect = [SimpleNamespace(**{**vars(file), **bad})]
            with self.assertRaises(ValueError):
                ng._trusted(Path("/dir/file"))
        lstat.side_effect = [file, SimpleNamespace(st_mode=stat.S_IFDIR | 0o777, st_uid=0)]
        with self.assertRaises(ValueError):
            ng._trusted(Path("/dir/file"))


class NginxTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        dirs = {"APP": "app", "SITES": "conf.d", "ACME": "acme", "LE": "letsencrypt"}
        files = {"MAIN": "nginx.conf", "SNIPPET": "wordpress.conf", "SCRIPT": "app/nginx_adapter.py",
                 "CERTBOT": "certbot", "WEBROOT_PLUGIN": "webroot.py", "NGINX": "nginx"}
        fixture = patch.multiple(ng, **{name: self.root / path for name, path in {**dirs, **files}.items()})
        fixture.start()
        self.addCleanup(fixture.stop)
        for name in dirs:
            getattr(ng, name).mkdir()
        for name in files:
            getattr(ng, name).touch(mode=0o755)
        (ng.APP / "config.json").write_text('{"network":"https://main.example.com"}')
        self.account = ng.LE / "accounts/acme-v02.api.letsencrypt.org/directory" / ("a" * 32)
        self.account.mkdir(parents=True)
        for name in ("regr.json", "private_key.json"):
            (self.account / name).touch()
        ng.MAIN.write_text(f"http {{include {ng.SITES}/*.conf;}}\n")
        self.file = ng.SITES / f"serpwatch-{DOMAIN}.conf"
        self.http, self.tls, self.lineage = ng._templates(DOMAIN, KEY)
        self.calls = []
        self.fail_once = ""
        for obj, name, fake in ((ng, "_trusted", self.trusted), (ng.subprocess, "run", self.command)):
            mocked = patch.object(obj, name, side_effect=fake)
            mocked.start()
            self.addCleanup(mocked.stop)

    def trusted(self, path, directory=False):
        self.assertTrue(path == self.root or self.root in path.parents)
        if path.is_symlink() or not (path.is_dir() if directory else path.is_file()):
            raise ValueError("unsafe")

    def issue(self):
        live, archive = ng.LE / "live" / self.lineage, ng.LE / "archive" / self.lineage
        for folder in (live, archive, ng.LE / "renewal"):
            folder.mkdir(parents=True, exist_ok=True)
        (ng.LE / "renewal" / (self.lineage + ".conf")).touch()
        for part in ("fullchain", "privkey"):
            source = archive / (part + "1.pem")
            source.touch(mode=0o600)
            (live / (part + ".pem")).symlink_to(source)

    def command(self, argv, **kwargs):
        self.assertNotIn(KEY, str(argv))
        self.assertFalse(kwargs.get("shell"))
        self.assertEqual(kwargs["cwd"], "/")
        self.assertEqual(kwargs["env"], ng.ENV)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        action = argv[1]
        self.calls.append(action)
        data = b""
        if argv[0] == str(ng.NGINX):
            self.assertIn(argv[1:], (["-T"], ["-t"], ["-s", "reload"]))
            if action == "-T":
                for file in (ng.MAIN, *ng.SITES.glob("*.conf")):
                    data += f"# configuration file {file}:\n".encode() + file.read_bytes() + b"\n"
        else:
            self.assertEqual(argv[0], str(ng.CERTBOT))
            self.assertEqual(action, "certonly")
            self.assertTrue({"--webroot", "--keep-until-expiring", "--no-directory-hooks",
                             "--non-interactive"}.issubset(argv))
            self.assertNotIn("--agree-tos", argv)
            self.assertEqual(argv[argv.index("--domains") + 1], DOMAIN)
            self.assertEqual(argv[argv.index("--webroot-path") + 1], str(ng.ACME))
            self.assertEqual(argv[argv.index("--cert-name") + 1], self.lineage)
            self.assertEqual(self.file.read_bytes(), self.http)
            if self.fail_once != action:
                self.issue()
        if self.fail_once == action or (self.fail_once == "tls" and action == "-s" and self.file.read_bytes() == self.tls):
            self.fail_once = ""
            return subprocess.CompletedProcess(argv, 1, data, KEY.encode())
        return subprocess.CompletedProcess(argv, 0, data, b"")

    def test_checks_and_create_are_read_only(self):
        ng._request(b'{"action":"check","domain":"","key":""}\n')
        ng._operate("check", DOMAIN, KEY)
        with self.assertRaisesRegex(ValueError, "missing"):
            ng._operate("create", DOMAIN, KEY)
        self.assertEqual(self.calls, ["-T"] * 3)
        self.assertEqual(list(ng.SITES.iterdir()), [])
        self.issue()
        self.file.write_bytes(self.tls)
        ng._operate("create", DOMAIN, KEY)
        self.assertEqual(self.calls, ["-T"] * 4)
        self.assertEqual(self.file.read_bytes(), self.tls)

    def test_route_issues_certificate_then_exposes_only_the_digest_and_keeps_renewal_path(self):
        ng._operate("route", DOMAIN, KEY)
        self.assertEqual(self.calls, ["-T", "-t", "-s", "certonly", "-t", "-s"])
        self.assertEqual(list(ng.SITES.iterdir()), [self.file])
        config = self.file.read_text()
        self.assertIn("location ^~ /.well-known/acme-challenge/", config)
        self.assertIn("location = /.well-known/serpwatch-site", config)
        self.assertIn('return 200 "' + hashlib.sha256(KEY.encode()).hexdigest() + '";', config)
        self.assertIn("listen 443 ssl;", config)
        self.assertIn(f"include {ng.SNIPPET};", config)
        self.assertNotIn(KEY, config)
        original = self.file.stat()
        ng._operate("route", DOMAIN, KEY)
        self.assertEqual(self.calls.count("certonly"), 1)
        self.assertTrue(os.path.samestat(original, self.file.stat()))
        with self.assertRaisesRegex(ValueError, "conflict"):
            ng._operate("create", DOMAIN, "b" * 32)

    def test_action_rejects_other_sites_or_modified_managed_files(self):
        for value in (b"# custom user site\n", self.http + b"# edit", self.tls.replace(b"443", b"444")):
            self.file.write_bytes(value)
            for action in ("check", "route", "create"):
                with self.assertRaisesRegex(ValueError, "conflict"):
                    ng._operate(action, DOMAIN, KEY)
                self.assertEqual(self.file.read_bytes(), value)
        self.file.unlink()
        self.file.symlink_to(ng.MAIN)
        with self.assertRaisesRegex(ValueError, "unsafe"):
            ng._operate("route", DOMAIN, KEY)
        self.assertEqual(self.calls, [])

    def test_rejects_overlap_and_missing_include(self):
        other = ng.SITES / "user.conf"
        for name in (DOMAIN, '"BLOG.EXAMPLE.COM"', "*.example.com", ".example.com", "blog.*", "~^blog"):
            other.write_text(f"server{{listen 80; server_name\n  other.example {name};}}")
            with self.assertRaisesRegex(ValueError, "conflict"):
                ng._operate("route", DOMAIN, KEY)
        other.write_text(f"# server_name {DOMAIN};\nserver {{ server_name different.example; }}")
        ng._operate("check", DOMAIN, KEY)
        ng.MAIN.write_text(f"# include {ng.SITES}/*.conf;\n")
        with self.assertRaisesRegex(ValueError, "nginx"):
            ng._operate("route", DOMAIN, KEY)
        self.assertFalse(self.file.exists())
        self.assertEqual(set(self.calls), {"-T"})

    def test_preflight_requires_the_account_plugin_and_protects_the_main_site(self):
        with self.assertRaisesRegex(ValueError, "conflict"):
            ng._operate("route", "main.example.com", KEY)
        for file in (ng.WEBROOT_PLUGIN, self.account / "regr.json"):
            file.unlink()
            with self.assertRaisesRegex(ValueError, "account"):
                ng._operate("check", "", "")
            file.touch()
        self.assertEqual(self.calls, [])

    def test_certificate_links_must_stay_in_the_matching_archive(self):
        self.issue()
        self.file.write_bytes(self.tls)
        link = ng.LE / "live" / self.lineage / "privkey.pem"
        link.unlink()
        link.symlink_to(ng.MAIN)
        with self.assertRaisesRegex(ValueError, "cert"):
            ng._operate("create", DOMAIN, KEY)
        self.assertEqual(self.calls, [])

    def test_failed_nginx_and_certbot_restore_original_state(self):
        for stage in ("-t", "-s", "certonly", "tls"):
            self.fail_once = stage
            with self.assertRaisesRegex(ValueError, "cert|nginx"):
                ng._operate("route", DOMAIN, KEY)
            self.assertEqual(self.calls[-2:], ["-t", "-s"])
            self.assertEqual(list(ng.SITES.iterdir()), [])
        self.file.write_bytes(self.http)
        self.fail_once = "certonly"
        with self.assertRaisesRegex(ValueError, "cert"):
            ng._operate("route", DOMAIN, KEY)
        self.assertEqual(self.file.read_bytes(), self.http)

    def test_never_overwrite_a_concurrent_user_change(self):
        self.file.write_bytes(b"custom")
        with self.assertRaises(FileExistsError):
            ng._publish(self.file, None, self.http)
        for target in (self.tls, None):
            with self.assertRaisesRegex(ValueError, "conflict"):
                ng._publish(self.file, self.http, target)
        self.assertEqual(self.file.read_bytes(), b"custom")
        self.assertEqual(list(ng.SITES.iterdir()), [self.file])


if __name__ == "__main__":
    unittest.main()
