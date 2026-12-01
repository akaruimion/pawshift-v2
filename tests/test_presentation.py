"""Targeted presentation workflow tests with mocked model responses."""

from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest

import cv2
import numpy as np
from starlette.testclient import TestClient

from pawshift import pawmemory, pawmonitor
from presentation_app import make_app

def observation(activity):
    visible = activity != "unknown"
    return {"status": "success", "attempts": [{"status": "valid", "seconds": 0}],
            "observation": {"dog_visible": visible, "activity": activity, "secondary": [],
                            "posture": "standing", "region": "open_floor", "location": "Rug",
                            "objects": ["ball"], "interaction": "Muzzle near ball",
                            "description": f"Dog activity in samples · {activity}", "strength": "strong",
                            "uncertainty": "", "evidence": [{"frame": 1, "cue": "Muzzle near ball"},
                                                            {"frame": 2, "cue": "Changed paw position"}]}}


class PresentationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.fixtures = self.root / "fixtures"
        self.fixtures.mkdir()
        for index, name in enumerate(("dog_playing_ball.mp4", "dog_walking.mp4", "dog_sitting.mp4"), start=1):
            path = self.fixtures / name
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 12.0, (160, 120))
            self.assertTrue(writer.isOpened())
            try:
                for frame in range(24):
                    image = np.full((120, 160, 3), index * 40, dtype=np.uint8)
                    cv2.circle(image, (30 + frame * 3, 60), 10, (15, 100, 245), -1)
                    writer.write(image)
            finally:
                writer.release()
        self.database = self.root / "test.db"
        self.model_calls = []
        self.activity = "playing"

        def monitor(path, dog_id, **kwargs):
            def analyze(_window):
                label = self.activity
                self.model_calls.append(label)
                return observation(label)
            return pawmonitor.run_monitoring(path, dog_id, analyzer=analyze, **kwargs)

        app = make_app(database=self.database, staging=self.root / "uploads",
                       reports=self.root / "reports", monitor=monitor)
        self.client = self.enterContext(TestClient(app))

    def upload(self, filename, *, name="Example dog", dog=None, content=None):
        if content is None:
            content = (self.fixtures / filename).read_bytes()
        response = self.client.post("/api/analyze", content=content, params={
            "file": filename, "name": name, "dog": dog or "", "source": "real_public_video",
        })
        self.assertEqual(response.status_code, 202, response.text)
        job = response.json()["job"]
        deadline = monotonic() + 25
        while monotonic() < deadline:
            outcome = self.client.get(f"/api/jobs/{job}").json()
            if outcome["state"] != "working":
                return outcome
            sleep(0.05)
        self.fail("Recording job did not finish")

    def test_live_view_example_comparison_image_and_grounded_chat(self):
        outcome = self.upload("dog_playing_ball.mp4")
        self.assertTrue(outcome["fresh"])
        identifier = outcome["recording_id"]
        dog = outcome["dog_id"]
        url = f"/api/recordings/{dog}/{identifier}"
        personal = self.client.get(url).json()
        example = self.client.get(url, params={"example": "14:00"}).json()
        self.assertEqual((personal["routine"], personal["unusual"]), (None, None))
        self.assertEqual((example["routine"], example["unusual"]), (1, 0))
        self.assertEqual(example["timeline"][0]["time"], personal["timeline"][0]["time"])

        self.activity = "jumping"
        rare = self.upload("dog_walking.mp4", name="Other dog")
        url = f"/api/recordings/{rare['dog_id']}/{rare['recording_id']}"
        compared = self.client.get(url, params={"example": "14:00"}).json()
        self.assertEqual(compared["unusual"], 1)
        self.assertEqual(compared["alerts"][0]["title"], "Jumping")
        evidence = self.client.get(compared["alerts"][0]["image"])
        self.assertEqual(evidence.headers["content-type"], "image/jpeg")
        self.assertTrue(evidence.content.startswith(b"\xff\xd8"))
        self.assertEqual(self.client.get(f"/api/recordings/{dog}/{rare['recording_id']}").status_code, 404)
        with closing(pawmemory.connect(self.database)) as connection:
            saved = json.loads(connection.execute("SELECT analysis FROM v2_recordings WHERE recording_id=?",
                                                  (rare["recording_id"],)).fetchone()[0])
        self.assertNotIn("example_time", saved["comparison"])
        for question, phrase in [("Did my dog do anything unusual?", "fictional example routine"),
                                 ("How long did my dog sleep?", "cannot establish"),
                                 ("What was my dog interacting with?", "Muzzle near ball")]:
            answer = self.client.post(url + "/ask", json={"question": question, "example": "14:00"})
            self.assertIn(phrase, answer.json()["answer"])
        report = self.client.get(url + "/report", params={"example": "14:00"})
        self.assertIn("fictional prior days", report.text)
        self.assertIn("Jumping".lower(), report.text)

    def test_repeat_corruption_and_empty_evidence(self):
        self.activity = "unknown"
        uploaded = self.upload("dog_sitting.mp4")
        self.assertEqual(uploaded["state"], "complete")
        url = f"/api/recordings/{uploaded['dog_id']}/{uploaded['recording_id']}"
        view = self.client.get(url).json()
        self.assertEqual(view["observed"], 0)
        self.assertEqual(view["timeline"], [])
        analyzed = len(self.model_calls)
        duplicate = self.upload("dog_sitting.mp4", dog=uploaded["dog_id"])
        self.assertFalse(duplicate["fresh"])
        self.assertEqual(duplicate["recording_id"], uploaded["recording_id"])
        self.assertEqual(len(self.model_calls), analyzed)
        corrupt = self.upload("damaged.mp4", content=b"not video")
        self.assertEqual(corrupt["state"], "failed")
        self.assertIn("could not be opened", corrupt["message"])
        unsupported = self.client.post("/api/analyze?file=notes.txt&name=Scout", content=b"not video")
        self.assertEqual(unsupported.status_code, 400)


if __name__ == "__main__":
    unittest.main()
