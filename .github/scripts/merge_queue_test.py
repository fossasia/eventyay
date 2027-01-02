"""Regression checks for CI workflows on GitHub's synthetic merge commits."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


WORKFLOWS = Path(__file__).resolve().parents[1] / "workflows"
QUEUE_WORKFLOWS = (
    "deploy-docs",
    "enext-docker-pr",
    "github-scripts-tests",
    "talk-test-collection",
    "test-collection",
    "test-lockfile-constraints",
    "video-backend-ci",
)


def load_workflow(name: str) -> dict:
    # BaseLoader preserves the literal "on" key, which YAML 1.1 treats as a boolean.
    return yaml.load((WORKFLOWS / f"{name}.yml").read_text(), Loader=yaml.BaseLoader)


class MergeQueueTest(unittest.TestCase):
    def test_validation_workflows_handle_queue_events(self):
        for name in QUEUE_WORKFLOWS:
            with self.subTest(workflow=name):
                workflow = load_workflow(name)
                self.assertIn("checks_requested", workflow["on"]["merge_group"]["types"])
                self.assertNotIn("paths", workflow["on"]["merge_group"])
                self.assertIn("github.sha", workflow["concurrency"]["group"])

    def test_required_checks_are_available_for_every_dev_pr(self):
        for name in ("enext-docker-pr", "test-lockfile-constraints", "video-backend-ci"):
            with self.subTest(workflow=name):
                event = load_workflow(name)["on"]["pull_request"]
                self.assertIn("dev", event["branches"])
                self.assertNotIn("paths", event)
                self.assertNotIn("paths-ignore", event)

    def test_docker_build_mode_matches_pr_and_queue_base(self):
        workflow = load_workflow("enext-docker-pr")
        step = next(
            step for step in workflow["jobs"]["build_docker_image"]["steps"]
            if step.get("id") == "build_mode"
        )
        self.assertEqual(
            step["env"]["BASE_REF"],
            "${{ github.event.merge_group.base_ref || github.base_ref }}",
        )
        for base, mode in (
            ("dev", "dev"),
            ("refs/heads/dev", "dev"),
            ("main", "production"),
            ("refs/heads/main", "production"),
        ):
            with self.subTest(base=base), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "output"
                subprocess.run(
                    ["bash", "-e", "-c", step["run"]],
                    env={**os.environ, "BASE_REF": base, "GITHUB_OUTPUT": str(output)},
                    check=True,
                )
                values = dict(line.split("=", 1) for line in output.read_text().splitlines())
                self.assertEqual(values["mode"], mode)
                if mode == "production":
                    self.assertEqual(values["cache_bust"], "0")
                else:
                    self.assertGreater(int(values["cache_bust"]), 0)

    def test_queue_image_build_cannot_push_or_receive_pr_secret(self):
        steps = load_workflow("enext-docker-pr")["jobs"]["build_docker_image"]["steps"]
        build = next(step for step in steps if step.get("name") == "Build Docker image")
        self.assertEqual(build["with"]["push"], "false")
        self.assertIn(
            "GITHUB_TOKEN=${{ github.event_name == 'pull_request' && "
            "github.event.pull_request.head.repo.full_name == github.repository && "
            "secrets.EVENTYAY_TOKEN || '' }}",
            build["with"]["build-args"],
        )

    def test_integration_gate_reports_every_matrix_outcome(self):
        gate = load_workflow("video-backend-ci")["jobs"]["pytest-integration-result"]
        self.assertEqual(
            gate["if"],
            "${{ always() && (github.event_name == 'merge_group' || !cancelled()) }}",
        )
        self.assertEqual(gate["needs"], "pytest-integration")
        step = gate["steps"][0]
        self.assertEqual(
            step["env"]["MATRIX_RESULT"], "${{ needs.pytest-integration.result }}"
        )
        for result in ("success", "failure", "skipped", "cancelled"):
            with self.subTest(result=result):
                completed = subprocess.run(
                    ["bash", "-e", "-c", step["run"]],
                    env={**os.environ, "MATRIX_RESULT": result},
                    capture_output=True,
                )
                self.assertEqual(completed.returncode, 0 if result == "success" else 1)

    def test_queue_cannot_deploy_docs(self):
        workflow = load_workflow("deploy-docs")
        self.assertIn("docs-queue-{0}", workflow["concurrency"]["group"])
        self.assertEqual(workflow["jobs"]["deploy"]["if"], "github.event_name == 'push'")
        for step in workflow["jobs"]["build"]["steps"]:
            if step.get("name") in ("Prepare deployment", "Setup Pages", "Upload artifact"):
                self.assertEqual(step["if"], "github.event_name == 'push'")


if __name__ == "__main__":
    unittest.main()
