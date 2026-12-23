import contextlib
import io
import tempfile
import unittest
from unittest import mock

import handoff_ledger_mcp.cli as cli_module
import handoff_ledger_mcp.server as server_module
from handoff_ledger_mcp.cli import main


class IsolatedInstanceCliTests(unittest.TestCase):
    """Regression tests for `handoff_ledger_mcp` CLI `--isolated-instance`."""

    @contextlib.contextmanager
    def _patch_serve(self):
        original_serve = server_module.serve
        mock_serve = mock.MagicMock(return_value=0)
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(server_module, "serve", mock_serve)
            )
            if getattr(cli_module, "serve", None) is original_serve:
                stack.enter_context(
                    mock.patch.object(cli_module, "serve", mock_serve)
                )
            yield mock_serve

    def _run_serve_cli(self, project_dir: str, *extra_serve_args: str):
        with self._patch_serve() as mock_serve:
            rc = main(
                [
                    "--project",
                    project_dir,
                    "serve",
                    "--agent",
                    "codex",
                    *extra_serve_args,
                ]
            )
        self.assertIn(rc, (0, None))
        self.assertEqual(mock_serve.call_count, 1)
        args, kwargs = mock_serve.call_args
        self.assertEqual(len(args), 1)
        self.assertIsNotNone(args[0])
        self.assertEqual(kwargs.get("client"), "codex")
        self.assertIn("home", kwargs)
        self.assertIn("instance", kwargs)
        self.assertIn("archive_task", kwargs)
        return args[0], kwargs

    def _assert_valid_isolated_instance(self, value: object) -> str:
        self.assertIsInstance(value, str)
        assert isinstance(value, str)
        self.assertTrue(value.strip(), "isolated instance must not be blank")
        self.assertEqual(value, value.strip())
        for forbidden in (":", "/", "\\"):
            self.assertNotIn(forbidden, value)
        return value

    def test_isolated_instance_generates_distinct_partition_per_startup(self):
        with tempfile.TemporaryDirectory() as tmp_project:
            _, first_kwargs = self._run_serve_cli(
                tmp_project, "--isolated-instance"
            )
            _, second_kwargs = self._run_serve_cli(
                tmp_project, "--isolated-instance"
            )

            first_instance = self._assert_valid_isolated_instance(
                first_kwargs["instance"]
            )
            second_instance = self._assert_valid_isolated_instance(
                second_kwargs["instance"]
            )
            self.assertNotEqual(first_instance, second_instance)

    def test_explicit_instance_remains_stable_across_startups(self):
        with tempfile.TemporaryDirectory() as tmp_project:
            _, first_kwargs = self._run_serve_cli(
                tmp_project, "--instance", "author"
            )
            _, isolated_kwargs = self._run_serve_cli(
                tmp_project, "--isolated-instance"
            )
            _, second_kwargs = self._run_serve_cli(
                tmp_project, "--instance", "author"
            )
            _, default_kwargs = self._run_serve_cli(tmp_project)

            self.assertEqual(first_kwargs["instance"], "author")
            self.assertEqual(second_kwargs["instance"], "author")
            self.assertNotEqual(isolated_kwargs["instance"], "author")
            self.assertIn(default_kwargs["instance"], (None, ""))

    def test_isolated_instance_and_explicit_instance_are_mutually_exclusive(self):
        conflict_argvs = (
            ("--isolated-instance", "--instance", "author"),
            ("--instance", "author", "--isolated-instance"),
            ("--instance", "", "--isolated-instance"),
        )
        with tempfile.TemporaryDirectory() as tmp_project:
            for extra_args in conflict_argvs:
                with self.subTest(extra_args=extra_args):
                    with self._patch_serve() as mock_serve:
                        stderr_buffer = io.StringIO()
                        with contextlib.redirect_stderr(stderr_buffer):
                            with self.assertRaises(SystemExit) as ctx:
                                main(
                                    [
                                        "--project",
                                        tmp_project,
                                        "serve",
                                        "--agent",
                                        "codex",
                                        *extra_args,
                                    ]
                                )
                    self.assertEqual(ctx.exception.code, 2)
                    mock_serve.assert_not_called()


if __name__ == "__main__":
    unittest.main()
