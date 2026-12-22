import json, os, tempfile, unittest

from external_bank import app  # configures Django
import django
django.setup()
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

URL = "/bank/BANK001/RETAIL/credit/"


class BankTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["BANK_DATA_DIR"] = self.tmp.name
        self.client = Client()

    def tearDown(self):
        self.tmp.cleanup()

    def send(self, action, text, url=URL):
        return self.client.post(url + action, {"file": SimpleUploadedFile("a.csv", text.encode())})

    def rows(self, url=URL):
        return json.loads(b"".join(self.client.get(url + "data").streaming_content))["rows"]

    def test_upload_then_update(self):
        self.assertEqual(self.send("upload", "id;rate\n1;18,5").status_code, 201)
        self.assertEqual(self.send("update", "id;rate\n2;0.2\n").status_code, 201)
        self.assertEqual([r["id"] for r in self.rows()], ["1", "2"])

    def test_header_mismatch_keeps_old_data(self):
        self.send("upload", "id,rate\n1,2\n")
        self.assertEqual(self.send("update", "other\n3\n").status_code, 409)
        self.assertEqual(len(self.rows()), 1)

    def test_tenants_are_separate(self):
        self.send("upload", "id\n1\n")
        self.assertEqual(self.client.get("/bank/BANK002/RETAIL/credit/data").status_code, 404)

    def test_etag_reports_no_change(self):
        self.send("upload", "id\n1\n")
        first = self.client.get(URL + "data")
        b"".join(first.streaming_content)
        again = self.client.get(URL + "data", HTTP_IF_NONE_MATCH=first["ETag"])
        self.assertEqual(again.status_code, 304)

    def test_upload_supports_dashboard_cors_preflight(self):
        response = self.client.options(
            URL + "upload",
            HTTP_ORIGIN="http://127.0.0.1:8000",
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(
            response["Access-Control-Allow-Origin"],
            "http://127.0.0.1:8000",
        )
