import io
import json
import os
import secrets
import sys
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import skillhub as hub


class Cli(unittest.TestCase):
    def setUp(self):
        td = TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name).resolve()
        base = patch.object(hub, "BASE", self.base)
        base.start()
        self.addCleanup(base.stop)
        self.tokens = {}
        for role in {r for roles in hub.ROUTES.values() for r in roles[1:]}:
            key = secrets.token_hex()
            self.tokens[role] = key
            file = self.base / (role + ".token")
            file.write_text(key)
            os.chmod(file, 0o600)
        self.data = self.base / "doc"
        self.data.write_text("{}")
        self.md = self.base / "in.md"
        self.md.write_text("Blender")
        conn = patch.object(hub.http.client, "HTTPConnection")
        self.connect = conn.start()
        self.addCleanup(conn.stop)
        self.response = self.connect.return_value.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = b'{"ok":true}'

    def test_routes(self):
        for cmd, (route, *roles) in hub.ROUTES.items():
            args = [cmd]
            if cmd in ("preview", "confirm"):
                args += ["--file", str(self.md), "--provenance", str(self.data)]
                if cmd == "confirm":
                    args += ["--preview-id", "test", "--key", "once"]
            elif cmd not in ("index", "catalog"):
                args += ["--input", str(self.data)]
            self.assertEqual(hub.request(args), ({"ok": True}, 0))
            self.connect.assert_called_with("127.0.0.1", 18770, timeout=35)
            method, path, body, headers = (
                self.connect.return_value.request.call_args.args
            )
            self.assertEqual(path, "/v1/" + route)
            self.assertEqual(method, "GET" if cmd in ("catalog", "index") else "POST")
            self.assertEqual(
                headers["Authorization"], "Bearer " + self.tokens[roles[0]]
            )
            if cmd == "confirm":
                self.assertIn(b'name="confirm"', body)

    def test_redirect(self):
        self.response.status = 307
        with self.assertRaises(ValueError):
            hub.request(["catalog"])
        self.connect.assert_called_once()

    def test_no_leak(self):
        self.response.read.return_value = json.dumps(
            {"debug": self.tokens["reader"]}
        ).encode()
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(hub.main(["catalog"]), 2)
        self.assertNotIn(self.tokens["reader"], out.getvalue())

    def test_reject(self):
        for argv in [
            ["catalog", "--role", "worker"],
            ["review", "--role", "manager"],
            ["index", "--role", "../worker"],
        ]:
            with self.assertRaises(ValueError):
                hub.request(argv)
        self.connect.assert_not_called()

    def test_folder(self):
        root = self.base / "layout-sample"
        root.mkdir()
        (root / "SKILL.md").write_bytes(b"Blender")
        self.assertEqual(hub.folder(root), hub.folder(root))
        with zipfile.ZipFile(io.BytesIO(hub.folder(root))) as z:
            self.assertEqual(z.namelist(), ["layout-sample/SKILL.md"])
        (root / "link").symlink_to(self.md)
        with self.assertRaises(ValueError):
            hub.folder(root)


if __name__ == "__main__":
    unittest.main()
