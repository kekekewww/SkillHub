"""SDK regression checks. No browser, persistent credential or real Hub access."""

import asyncio
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

path = Path(__file__).with_name("reader.py")
spec = importlib.util.spec_from_file_location("reader", path)
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)
VID = "a" * 32
DEMO = {
    "namespace": "notes",
    "status": "active",
    "skill_id": "notes/hello",
    "version_id": VID,
    "revision": "b" * 64,
    "description": "閱讀",
    "rights_scope": "供閱讀",
    "rights_evidence": "proof",
    "provenance": {"source_id": "demo", "internal": "redact"},
    "resources": ["refs/中文.md", "internal.txt"],
    "public_resources": ["refs/中文.md"],
    "creator": "redact",
}
CAT = {
    "actor": "reader",
    "generation": 7,
    "items": [DEMO, dict(DEMO, status="staging"), dict(DEMO, rights_evidence=None)],
}
PUBLIC = {
    "text": "例",
    "sha256": "c" * 64,
    "mime": "text/markdown",
    "size": 8,
    "next_offset": 3,
    "has_more": True,
}


class Checks(unittest.TestCase):
    def test_catalog_filter_rights(self):
        with patch.object(reader, "request", return_value=CAT) as req:
            result = reader.run_query("skillhub_catalog", {"namespace": "notes"})
            self.assertEqual(result["total"], 1)
            self.assertEqual(result["namespaces"], ["notes"])
            self.assertEqual(result["items"][0]["resources"], ["refs/中文.md"])
            self.assertNotIn("redact", str(result))
            req.assert_called_once_with("catalog")
            self.assertEqual(
                reader.run_query("skillhub_catalog", {"namespace": "other"})["total"], 0
            )
        with (
            patch.object(reader, "request", return_value={**CAT, "actor": "manager"}),
            self.assertRaises(reader.Rejected),
        ):
            reader.run_query("skillhub_catalog", {})

    def test_query(self):
        answer = {
            "total": 4,
            "generation": 7,
            "mode": "lexical_only",
            "degraded_reasons": ["index_pending"],
            "items": [DEMO],
        }
        with patch.object(reader, "request", return_value=answer) as req:
            args = {
                "query": "網頁 résumé　検索",
                "semantic": True,
                "limit": 1,
                "offset": 1,
            }
            data = reader.run_query("skillhub_search", args)
            req.assert_called_once_with("search", args)
            self.assertEqual((data["mode"], data["next_offset"]), ("lexical_only", 2))
            self.assertEqual(data["degraded_reasons"], ["index_pending"])
        self.assertIs(
            reader.TOOLKIT["skillhub_search"].inputSchema["properties"]["semantic"][
                "default"
            ],
            True,
        )
        for extra, sent in (({}, True), ({"semantic": False}, False)):
            with patch.object(reader, "request", return_value=answer) as req:
                reader.run_query("skillhub_search", {"query": "網頁", **extra})
                self.assertIs(req.call_args.args[1]["semantic"], sent)

    def test_scoped_public_read(self):
        for filename in ["SKILL.md", "refs/中文.md"]:
            with patch.object(reader, "request", side_effect=[CAT, PUBLIC]) as req:
                args = {
                    "version_id": VID,
                    "byte_limit": 4,
                    "offset": 0,
                    "logical_path": filename,
                }
                answer = reader.run_query("skillhub_read", args)
                req.assert_called_with("browse", args)
                self.assertEqual(answer["next_offset"], 3)
                self.assertEqual(answer["text"], "例")
        with patch.object(reader, "request", return_value=CAT) as req:
            with self.assertRaises(reader.Rejected):
                reader.run_query(
                    "skillhub_read", {"version_id": VID, "logical_path": "internal.txt"}
                )
            req.assert_called_once_with("catalog")

    def test_argument_rejection(self):
        with patch.object(reader, "request") as req:
            forbidden = [
                ("delete", {}),
                ("skillhub_catalog", {"role": "manager"}),
                ("skillhub_catalog", {"url": "external"}),
                ("skillhub_search", {"query": "     "}),
                ("skillhub_search", {"query": "1", "limit": 1000}),
                ("skillhub_search", {"query": "a", "namespace": "b\n"}),
                ("skillhub_read", {"version_id": VID, "offset": -1}),
            ]
            forbidden.extend(
                ("skillhub_read", {"version_id": VID, "logical_path": p})
                for p in (
                    "../refs/x",
                    "/etc/passwd",
                    "a/../../t",
                    "dir//x",
                    r"..\x",
                    "http://x",
                    "a\0b",
                    "./x",
                )
            )
            for tool, args in forbidden:
                with self.assertRaises(reader.Rejected):
                    reader.run_query(tool, args)
            req.assert_not_called()

    def test_credentials_permissions_redirects_and_leaks(self):
        demo = "test-reader-only"
        with (
            TemporaryDirectory() as temp,
            patch.object(reader.Path, "home", return_value=Path(temp)),
            patch.object(reader.http.client, "HTTPConnection") as http,
        ):
            base = Path(temp) / ".config" / "skillhub-local"
            base.mkdir(parents=True, mode=0o700)
            file = base / "reader.token"
            file.write_text(demo)
            file.chmod(0o644)
            with self.assertRaises(reader.Rejected):
                reader.credential()
            file.chmod(0o600)
            self.assertEqual(reader.credential(), demo.encode())
            resp = http.return_value.getresponse.return_value
            for status, body in [
                (307, b"{}"),
                (401, b"hello"),
                (200, json.dumps({"text": demo}).encode()),
                (200, b'{"text":"test-reader-\\u006fnly"}'),
            ]:
                resp.status = status
                resp.read.return_value = body
                r = asyncio.run(reader.dispatch("skillhub_catalog", {}))
                self.assertTrue(r.isError)
                self.assertNotIn(demo, str(r))
            http.assert_called_with("127.0.0.1", 18770, timeout=15)
            file.rename(base / "example")
            file.symlink_to("example")
            with self.assertRaises(reader.Rejected):
                reader.credential()

    def test_sdk_session_and_stdio(self):
        async def check():
            # No reader file exists in this synthetic home. No network requests.
            with TemporaryDirectory() as temp:
                options = StdioServerParameters(
                    command=sys.executable,
                    args=["-I", "-B", str(path)],
                    env={"HOME": temp},
                )
                async with (
                    stdio_client(options) as streams,
                    ClientSession(*streams) as client,
                ):
                    handshake = await client.initialize()
                    self.assertEqual(handshake.serverInfo.name, "skillhub")
                    tools = (await client.list_tools()).tools
                    self.assertEqual(
                        {t.name for t in tools},
                        {"skillhub_search", "skillhub_catalog", "skillhub_read"},
                    )
                    for t in tools:
                        self.assertTrue(t.annotations.readOnlyHint)
                        self.assertFalse(t.annotations.openWorldHint)
                        self.assertFalse(t.inputSchema["additionalProperties"])
                    missing = await client.call_tool("skillhub_catalog", {})
                    self.assertTrue(missing.isError)
                    self.assertIn("authentication", missing.content[0].text)
                    invalid = await client.call_tool(
                        "skillhub_catalog", {"role": "private-test-marker"}
                    )
                    self.assertTrue(invalid.isError)
                    self.assertNotIn("private-test-marker", str(invalid))

        asyncio.run(check())


if __name__ == "__main__":
    unittest.main(verbosity=2)
