import json
import re
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from tools.oversee.pipeline import PipelineRunner
from tools.oversee.test_pipeline import FakeBB
from tools.oversee.web import create_app


class WebTests(unittest.TestCase):
    def setUp(self):
        self.commit_check = patch("tools.oversee.pipeline.verify_commit")
        self.commit_check.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.bb = FakeBB()
        self.runner = PipelineRunner(Path(self.tmp.name) / "state.db", self.bb)
        self.app = create_app(self.runner.database, runner=self.runner)
        self.client = self.app.test_client()
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.token = re.search(r'name="oversee-token" content="([^"]+)"', page.get_data(as_text=True)).group(1)
        self.headers = {"X-Oversee-Token": self.token}
        self.config = {"task_id": "WEB-TEST", "project": "proj_test", "verification_exemption": "Legacy web fixture",
                       "roles": {"worker": {"provider": "codex", "model": "model-a", "reasoning": "low"}},
                       "stages": [{"id": "one", "role": "worker", "prompt": "Inspect"},
                                  {"id": "two", "role": "worker", "prompt": "Verify {{previous_output}}"}]}

    def tearDown(self):
        for worker in self.app.extensions["oversee_workers"].values():
            worker.join(timeout=5)
        self.tmp.cleanup()
        self.commit_check.stop()

    def test_validate_save_start_and_explicit_dispatch(self):
        self.assertEqual(self.client.post("/api/validate", json=self.config).status_code, 403)
        self.assertEqual(self.client.post("/api/validate", json=self.config,
                                          headers=self.headers).status_code, 200)
        self.assertEqual(self.client.put("/api/templates/smoke", json=self.config,
                                         headers=self.headers).status_code, 200)
        self.assertEqual(len(self.client.get("/api/templates").json["templates"]), 1)
        started = self.client.post("/api/runs", json=self.config, headers=self.headers)
        self.assertEqual(started.status_code, 201)
        run_id = started.json["run_id"]
        self.assertEqual(self.bb.calls, [])
        url = f"/api/runs/{run_id}/dispatch"
        self.assertEqual(self.client.post(url, json={}, headers=self.headers).status_code, 400)
        self.assertEqual(self.bb.calls, [])
        self.assertEqual(self.client.post(url, json={"confirm": True}, headers=self.headers).status_code, 202)
        for _ in range(100):
            state = self.client.get(f"/api/runs/{run_id}").json
            if state["run"]["state"] == "completed":
                break
            time.sleep(.02)
        self.assertEqual(state["run"]["state"], "completed")
        self.assertEqual([x[0] for x in self.bb.calls], ["spawn", "submit"])
        self.assertEqual(state["stages"][0]["thread_id"], state["stages"][1]["thread_id"])
        self.assertIn(state["stages"][0]["output"], state["stages"][1]["prompt_text"])

    def test_invalid_input_and_origin_are_rejected(self):
        bad = json.loads(json.dumps(self.config))
        bad["stages"][0] = {"id": "one", "role": "worker", "prompt_file": "../../secret"}
        self.assertEqual(self.client.post("/api/runs", json=bad, headers=self.headers).status_code, 400)
        self.assertEqual(self.client.post("/api/runs", json=self.config,
                         headers={**self.headers, "Origin": "http://attacker.example"}).status_code, 403)
        self.assertEqual(self.client.get("/", headers={"Host": "attacker.example"}).status_code, 403)
        self.assertEqual(self.bb.calls, [])

    def test_api_errors_are_json(self):
        missing = self.client.get('/api/missing')
        self.assertEqual(missing.status_code, 404)
        self.assertTrue(missing.is_json)
        self.bb.providers = lambda: (_ for _ in ()).throw(RuntimeError('catalog unavailable'))
        failed = self.client.get('/api/catalog')
        self.assertEqual(failed.status_code, 500)
        self.assertTrue(failed.is_json)
        self.assertIn('catalog unavailable', failed.json['error'])

    def test_identifier_whitespace_is_normalized(self):
        dirty = json.loads(json.dumps(self.config))
        dirty['project'] = ' \tproj_test \n'
        dirty['roles'] = {'\tworker ': {'provider': ' codex ', 'model': '\tmodel-a ',
                                       'reasoning': 'low', 'environment': '\tenv_test '}}
        dirty['stages'][0]['role'] = ' worker\t'
        dirty['stages'][1]['role'] = '\tworker '
        checked = self.client.post('/api/validate', json=dirty, headers=self.headers).json['config']
        self.assertEqual(checked['project'], 'proj_test')
        self.assertEqual(checked['roles']['worker']['environment'], 'env_test')
        self.assertEqual(checked['roles']['worker']['provider'], 'codex')
        self.assertEqual(checked['roles']['worker']['model'], 'model-a')
        self.assertEqual(checked['stages'][0]['role'], 'worker')
        created = self.client.post('/api/runs', json=dirty, headers=self.headers)
        self.assertEqual(created.status_code, 201)
        saved = json.loads(self.runner.inspect(created.json['run_id'])['run']['config'])
        self.assertEqual(saved, checked)
        seen = []
        self.bb.models = lambda provider, environment=None: seen.append((provider, environment)) or []
        self.assertEqual(self.client.get('/api/models/%09codex%20?environment=%09env_test%20').status_code, 200)
        self.assertEqual(seen, [('codex', 'env_test')])

    def test_batch_is_atomic_and_task_details_preserve_history(self):
        invalid = json.loads(json.dumps(self.config))
        invalid['stages'][0]['prompt_file'] = 'untrusted.txt'
        rejected = self.client.post('/api/queue/batch', json=[self.config, invalid], headers=self.headers)
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(self.client.get('/api/queue').json['entries'], [])
        invalid_title = {**self.config, 'title': 123}
        rejected = self.client.post('/api/queue/batch', json=[self.config, invalid_title], headers=self.headers)
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(self.client.get('/api/queue').json['entries'], [])
        self.assertEqual(self.client.post('/api/validate', json=invalid_title, headers=self.headers).status_code, 400)
        titled = {**self.config, 'title': 'A task title'}
        created = self.client.post('/api/queue/batch', json=[titled, {**self.config, 'allow_rerun': True}], headers=self.headers)
        self.assertEqual(created.status_code, 201)
        entries = self.client.get('/api/queue').json['entries']
        self.assertEqual([x['id'] for x in entries], [x['id'] for x in created.json['entries']])
        self.assertEqual(entries[0]['stage_count'], 2)
        self.assertEqual(entries[0]['completed_count'], 0)
        self.assertEqual(entries[0]['config']['title'], 'A task title')
        self.assertEqual([x['position'] for x in entries], [0, 1])
        entry_id = entries[0]['id']
        reordered = self.client.post(f"/api/queue/{entries[1]['id']}/reorder",
                                     json={'before_id': entry_id}, headers=self.headers)
        self.assertEqual(reordered.status_code, 200)
        self.assertEqual([x['id'] for x in self.client.get('/api/queue').json['entries']],
                         [entries[1]['id'], entry_id])
        self.assertIsNone(self.client.get(f'/api/queue/{entry_id}').json['execution'])
        claimed = self.client.post(f'/api/queue/{entry_id}/claim', headers=self.headers).json
        detail = self.client.get(f'/api/queue/{entry_id}').json
        self.assertEqual(detail['execution']['run']['id'], claimed['run_id'])
        self.assertEqual(len(detail['execution']['stages']), 2)
        self.assertEqual(detail['execution']['stage_history'], [])
        self.assertEqual(self.bb.calls, [])

    def test_template_delete_is_persistent(self):
        url = '/api/templates/smoke'
        self.assertEqual(self.client.put(url, json=self.config, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.delete(url).status_code, 403)
        self.assertEqual(self.client.delete(url, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get('/api/templates').json['templates'], [])
        self.assertEqual(self.client.delete(url, headers=self.headers).status_code, 404)


if __name__ == "__main__":
    unittest.main()
