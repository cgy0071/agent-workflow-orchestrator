import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from urllib import request, error

from dashboard import open_server
from project_board import load
from service_access import root_hash


class BoardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.index = root / "index.json"
        self.index.write_text(json.dumps({"projects":{"demo":{"repository":".","scheduler":{"state":".","project_id":"one"}}, "other":{}}}))
        self.db = root / "workflow.sqlite3"
        c = sqlite3.connect(self.db)
        c.executescript("""CREATE TABLE v2_project(project_id,root_path);
            CREATE TABLE v2_project_content_root(project_id,root_path,root_sha256);
            CREATE TABLE v2_task(project_id,task_state,task_id,accepted_evidence_id,updated_at);
            CREATE TABLE v2_agent(project_id,role,lifecycle);
            INSERT INTO v2_task VALUES('one','review_ready','secret-title',NULL,1),
            ('two','blocked','secret-title','secret-token',2);""")
        c.execute("INSERT INTO v2_project VALUES('one',?)",(str(root),))
        c.execute("INSERT INTO v2_project_content_root VALUES('one',?,?)",(str(root),root_hash(root)))
        c.commit()
        c.close()
        out = root / ".maid-outbox"
        out.mkdir()
        (out/"secret-name.json").write_text('{"board_event":"delivery","body":"secret-token"}')

    def test_scope_redaction_and_read_only(self):
        before = self.db.read_bytes()
        rows = load(self.index)
        self.assertEqual([r["state"] for r in rows], ["review","unknown"])
        self.assertIn("Delivery reported", rows[0]["brief"])
        detail = load(self.index,"demo")[0]
        self.assertEqual(detail["active"],1)
        self.assertEqual(len(detail["tasks"]),1)
        self.assertNotIn("secret",json.dumps(detail))
        self.assertEqual(before,self.db.read_bytes())

    def test_web_gate_and_no_writes(self):
        with open_server("127.0.0.1",0,None) as server:
            server.board_index = self.index
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = server.origin()+"/api/board"
                with self.assertRaises(error.HTTPError) as ctx:
                    request.urlopen(url)
                self.assertEqual(ctx.exception.code,403)
                headers = {"X-Dashboard-Token":server.token}
                with request.urlopen(request.Request(url,headers=headers)) as response:
                    self.assertEqual(json.load(response),load(self.index))
                with self.assertRaises(error.HTTPError) as ctx:
                    request.urlopen(request.Request(url,headers=headers,data=b"{}"))
                self.assertEqual(ctx.exception.code,405)
            finally:
                server.shutdown()
                worker.join()
