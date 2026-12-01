from http.client import HTTPConnection
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.parse import urlencode

from observatory.archive import Archive
from observatory.demo import populate_demo
from observatory.server import ObservatoryServer


class WebTest(unittest.TestCase):
    def test_authentication_origin_scope_and_filter_agreement(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Archive.init(Path(temp).resolve() / "demo", "synthetic")
            project = populate_demo(archive)
            with ObservatoryServer(archive, [project]) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                self.addCleanup(thread.join, 2)
                self.addCleanup(server.shutdown)
                http = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                self.addCleanup(http.close)
                api = server.base + "api?view=overview"
                http.request("GET", api)
                self.assertEqual(http.getresponse().status, 401)
                http.close()
                body = urlencode({"secret": server.secret})
                headers = {"Origin": server.origin, "Content-Type": "application/x-www-form-urlencoded"}
                http.request("POST", server.base + "login", body=body, headers={**headers, "Origin": "http://example.test"})
                self.assertEqual(http.getresponse().status, 403)
                http.close()
                http.request("POST", server.base + "login", body=body, headers=headers)
                response = http.getresponse()
                self.assertEqual(response.status, 303)
                cookie = response.getheader("Set-Cookie")
                self.assertIn("HttpOnly", cookie)
                self.assertIn("SameSite=Strict", cookie)
                http.close()
                auth = {"Cookie": cookie.split(";")[0]}
                http.request("GET", api, headers={**auth, "Host": "example.test"})
                self.assertEqual(http.getresponse().status, 403)
                http.close()
                http.request("GET", api, headers={**auth, "Sec-Fetch-Site": "same-site"})
                self.assertEqual(http.getresponse().status, 403)
                http.close()
                http.request("GET", api, headers=auth)
                result = http.getresponse()
                self.assertEqual(result.status, 200)
                self.assertEqual(result.getheader("Cache-Control"), "no-store")
                self.assertIn("default-src 'none'", result.getheader("Content-Security-Policy"))
                import json
                report = json.loads(result.read())
                values = {item["id"]: item["value"] for item in report["metrics"]}
                self.assertEqual(values["total_tokens"], 1560)
                target = "f8045dcc-cdc2-4a3b-b54a-ab91f815bf01"
                http.request("GET", api + "&project=" + target, headers=auth)
                self.assertEqual(http.getresponse().status, 400)
