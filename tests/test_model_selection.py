import tempfile
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import review
import store


class ModelSelectionTests(unittest.TestCase):
    def test_visual_cli_explicitly_requests_max(self):
        result = subprocess.CompletedProcess([], 0, '{"type":"item.completed","item":{"type":"agent_message","text":"{}"}}', "")
        with patch("review.shutil.which", return_value="codex.exe"), patch("review.subprocess.run", return_value=result) as run:
            review.invoke_images(["frame.png"], "review", "schema.json")
            args = run.call_args.args[0]
            self.assertEqual(args[args.index("-m") + 1], "gpt-6.2-sol")
            self.assertEqual(args[args.index("-c") + 1], 'model_reasoning_effort="max"')

    def test_new_matrix_reviews_require_sol_and_do_not_rewrite_historical_models(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "DATA", Path(tmp)):
            gid = "ps1-test"
            group = {"id": gid, "reviewed": False, "candidates": [], "note": ""}
            store.save_group(group)
            with patch("matrix_review.review_groups") as call:
                with self.assertRaises(ValueError):
                    review.set_model("gpt-6.2-astra")
                with self.assertRaises(ValueError):
                    review.run(gid, "gpt-6.2-astra")
                review.set_model("gpt-6.2-sol")
                self.assertEqual(review.active_model(), "gpt-6.2-sol")
                group.update(reviewed=True, review={"model": "gpt-6.2-astra"})
                store.save_group(group)
                self.assertEqual(review.run(gid)["review"]["model"], "gpt-6.2-astra")
                call.assert_not_called()
