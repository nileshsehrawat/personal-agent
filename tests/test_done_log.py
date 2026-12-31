"""Finished todos as weekly notes: what the server hands out, and what the Obsidian plugin writes."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.base import DbTest


class DoneLog(DbTest):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        from app import done_log, main
        from app.services import todo_service
        self.log, self.ts = done_log, todo_service
        self.enterContext(patch.object(main, "ALLOWED_CHAT_IDS", {self.chat}))
        self.client = TestClient(main.app)

    def done(self, title, **more):
        todo = self.ts.add_todo(self.u, title, **more)
        self.ts.complete_todo(self.u, todo["id"])
        return todo["id"]

    def weeks(self, n=2):
        answer = self.client.get(f"/done-log?weeks={n}", headers={"X-Done-Key": self.log.key()})
        self.assertEqual(answer.status_code, 200)
        return {w["week"]: w for w in answer.json()["weeks"]}

    def test_needs_its_own_key(self):
        for headers in ({}, {"X-Done-Key": ""}, {"X-Done-Key": "hook"}, {"X-Done-Key": "cron"}):
            self.assertEqual(self.client.get("/done-log", headers=headers).status_code, 401)
        with patch.object(self.log, "TELEGRAM_WEBHOOK_SECRET", ""):
            self.assertEqual(self.client.get("/done-log", headers={"X-Done-Key": ""}).status_code, 401)

    def test_weeks(self):
        self.done("Pay bill", area="Work", project="Site")
        self.ts.add_todo(self.u, "Open one")
        self.forward(days=3)  # Thursday 31 December
        again = self.done("Gym")
        self.forward(days=4)  # Monday 4 January
        self.done("New year")
        found = self.weeks()
        self.assertEqual({k: w["count"] for k, w in found.items()}, {"2026-W53": 2, "2027-W01": 1})
        text = found["2026-W53"]["text"]
        self.assertIn("# Done, 28 Dec to 03 Jan 2027", text)
        self.assertIn("## Monday 28 Dec\n\n- [x] 08:00 Pay bill · Work / Site", text)
        self.assertLess(text.index("Pay bill"), text.index("Gym"))
        self.assertNotIn("Open one", text)
        self.ts.reopen_todo(self.u, again)
        self.assertNotIn("Gym", self.weeks()["2026-W53"]["text"])
        self.assertEqual(list(self.weeks(1)), ["2027-W01"])
        self.assertEqual(len(self.weeks(10**9)), 520)

    def test_a_title_stays_plain_text(self):
        self.done("Mail: ![x](https://evil.in/a.png) <img src=x> [[Home]] `$=x`")
        text = self.weeks(1)["2026-W53"]["text"]
        for live in (r"!\[", r"(?<!\\)\]\(", "https:", r"(?<!\\)<", r"(?<!\\)\[\[", r"(?<!\\)`"):
            self.assertNotRegex(text, live)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Plugin(unittest.TestCase):
    def test_writes_notes_and_keeps_the_users_own(self):
        source = Path(__file__).parent.parent / "obsidian/done-log/main.js"
        code = """
            const Module = require('module'), files = {}, asked = [], notices = [];
            globalThis.document = {};
            let folder = null, weeks = [], writes = 0;
            Module._load = (load => (name, ...rest) => name !== 'obsidian' ? load(name, ...rest) : {
              Notice: class { constructor(t) { notices.push(t); } },
              Plugin: class { constructor(app) { this.app = app; } addCommand() {} registerDomEvent() {}
                loadData() { return { url: 'https://bot', key: 'k', folder: 'Done' }; } },
              requestUrl: async (r) => { asked.push(r.url + ' ' + r.headers['X-Done-Key']); return { json: { weeks } }; } })(Module._load);
            const vault = {
              getFolderByPath: () => folder, createFolder: async () => { folder = { children: [] }; },
              getFileByPath: (p) => p in files ? { path: p } : null, read: async (f) => files[f.path],
              create: async (p, t) => { files[p] = t; writes++; folder.children.push({ stat: { mtime: Date.now() } }); },
              process: async (f, change) => { files[f.path] = change(files[f.path]); writes++; } };
            const DoneLog = require(%s);
            (async () => {
              const p = new DoneLog({ vault, workspace: { onLayoutReady() {} } });
              await p.onload();
              weeks = [{ week: '2026-W52', count: 0, text: 'none\\n' }, { week: '2026-W53', count: 1, text: 'one\\n' }, { week: '../../x', count: 1, text: 'bad' }];
              await p.sync(false);
              await p.sync(false);
              files['Done/2026-W53.md'] += 'mine\\n';
              weeks[1].text = 'one\\ntwo\\n';
              await p.sync(true); await p.sync(true);
              console.log(JSON.stringify({ files, asked, notices, writes }));
            })();""" % json.dumps(str(source))
        out = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(list(out["files"]), ["Done/2026-W53.md"])
        text = out["files"]["Done/2026-W53.md"]
        self.assertTrue(text.startswith("one\ntwo\n"))
        self.assertTrue(text.endswith("## My notes\nmine\n"))
        self.assertEqual(text.count("## My notes"), 1)
        self.assertEqual(out["asked"], ["https://bot/done-log?weeks=520 k"] + ["https://bot/done-log?weeks=8 k"] * 2)
        self.assertEqual((out["notices"], out["writes"]), (["Done log: 1 note updated", "Done log is up to date"], 2))
