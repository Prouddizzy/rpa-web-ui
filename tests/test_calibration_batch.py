from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import MethodType
from unittest.mock import patch

import kydw.calibration as calibration_module
from kydw.calibration import CalibrationManager
from kydw.config import Settings


def _settings(root: Path) -> Settings:
    return Settings(
        root_dir=root,
        data_dir=root / "data",
        log_dir=root / "logs",
        database_url=f"sqlite:///{(root / 'test.db').as_posix()}",
        web_host="127.0.0.1",
        web_port=8787,
        secret_key="test",
        admin_username="admin",
        admin_password="admin",
        operator_username="dzh",
        operator_password="000000",
        keyscoops_username="",
        keyscoops_password="",
        edge_path=root / "msedge.exe",
        edge_cdp_port=9223,
        headless=False,
        allow_reveal=False,
        reveal_limit_per_run=3,
        legacy_xlsx=None,
    )


class CalibrationBatchTests(unittest.TestCase):
    def test_open_pending_project_automatically_advances_completed_page(self) -> None:
        page = type("FakePage", (), {"url": "https://keyscoops.com/centerIndex/engineeringInfo"})()
        completed = {"items": [{"dedupe_status": "complete_skip"}]}
        pending = {"items": [{"dedupe_status": "new", "name": "待采项目"}]}
        opened = {"message": "已按去重结果打开本页第一个待采项目：待采项目", "node_results": []}
        with (
            patch.object(calibration_module, "_pick_engineering_page", return_value=page),
            patch.object(calibration_module, "_ensure_session_ok"),
            patch.object(calibration_module, "_extract_list_projects", return_value=[]),
            patch.object(calibration_module, "_match_list_projects_with_db", side_effect=[completed, pending]),
            patch.object(calibration_module, "_active_page_number", side_effect=[1, 2]),
            patch.object(calibration_module, "_next_page", return_value={"node_results": [{"label": "分页变化"}]} ) as next_page,
            patch.object(calibration_module, "_open_first_detail", return_value=opened) as open_detail,
        ):
            result = calibration_module._open_next_pending_project(object(), page)

        next_page.assert_called_once()
        open_detail.assert_called_once()
        self.assertIn("智能扫描跳过 1 个已完成分页", result["message"])
        self.assertEqual(result["node_results"][0]["target_page"], 2)

    def test_open_pending_project_finishes_at_last_completed_page(self) -> None:
        page = type("FakePage", (), {"url": "https://keyscoops.com/centerIndex/engineeringInfo"})()
        completed = {"items": [{"dedupe_status": "complete_skip"}]}
        with (
            patch.object(calibration_module, "_pick_engineering_page", return_value=page),
            patch.object(calibration_module, "_ensure_session_ok"),
            patch.object(calibration_module, "_extract_list_projects", return_value=[]),
            patch.object(calibration_module, "_match_list_projects_with_db", return_value=completed),
            patch.object(calibration_module, "_active_page_number", return_value=8),
            patch.object(calibration_module, "_next_page", return_value={"node_results": [{"loop_complete": True}]}) as next_page,
        ):
            result = calibration_module._open_next_pending_project(object(), page)

        next_page.assert_called_once()
        self.assertTrue(result["node_results"][0]["loop_complete"])
        self.assertIn("所有项目均已有完整联系人和电话", result["message"])

    def test_selected_steps_run_in_flow_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = CalibrationManager(_settings(Path(directory)))
            executed: list[str] = []

            def fake_run_current_step(this: CalibrationManager):
                with this._lock:
                    step = this._current_step_locked()
                    executed.append(step.key)
                    step.last_run_status = "success"
                    this.state.status = "running"
                    this.state.control_released = True
                    this._persist()
                return this.snapshot()

            manager._run_current_step_impl = MethodType(fake_run_current_step, manager)
            manager.run_steps(["verify_list", "open_filter"], repeat=1)
            assert manager._batch_thread is not None
            manager._batch_thread.join(timeout=3)

            self.assertEqual(executed, ["open_filter", "verify_list"])
            self.assertEqual(manager.snapshot()["batch_status"], "completed")
            self.assertEqual(manager.snapshot()["batch_completed"], 2)

    def test_continuous_batch_jumps_to_next_project_on_same_page(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = CalibrationManager(_settings(Path(directory)))
            executed: list[str] = []
            remaining_checks = 0

            def fake_run_current_step(this: CalibrationManager):
                nonlocal remaining_checks
                with this._lock:
                    step = this._current_step_locked()
                    executed.append(step.key)
                    step.last_run_status = "success"
                    step.node_results = []
                    if step.key == "check_page_remaining":
                        remaining_checks += 1
                        if remaining_checks == 1:
                            step.node_results = [{"batch_next_key": "open_next_pending_project"}]
                    elif step.key == "next_page":
                        step.node_results = [{"loop_complete": True}]
                    this.state.status = "running"
                    this.state.control_released = True
                    this._persist()
                return this.snapshot()

            manager._run_current_step_impl = MethodType(fake_run_current_step, manager)
            manager.run_steps(
                ["open_next_pending_project", "check_page_remaining", "next_page"],
                repeat=0,
            )
            assert manager._batch_thread is not None
            manager._batch_thread.join(timeout=3)

            self.assertEqual(
                executed,
                [
                    "open_next_pending_project",
                    "check_page_remaining",
                    "open_next_pending_project",
                    "check_page_remaining",
                    "next_page",
                ],
            )
            self.assertEqual(manager.snapshot()["batch_status"], "completed")

    def test_single_sequence_also_honors_smart_jump(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = CalibrationManager(_settings(Path(directory)))
            executed: list[str] = []
            remaining_checks = 0

            def fake_run_current_step(this: CalibrationManager):
                nonlocal remaining_checks
                with this._lock:
                    step = this._current_step_locked()
                    executed.append(step.key)
                    step.last_run_status = "success"
                    step.node_results = []
                    if step.key == "check_page_remaining":
                        remaining_checks += 1
                        if remaining_checks == 1:
                            step.node_results = [{"batch_next_key": "open_next_pending_project"}]
                    elif step.key == "next_page":
                        step.node_results = [{"loop_complete": True}]
                    this.state.status = "running"
                    this.state.control_released = True
                    this._persist()
                return this.snapshot()

            manager._run_current_step_impl = MethodType(fake_run_current_step, manager)
            manager.run_steps(
                ["open_next_pending_project", "check_page_remaining", "next_page"],
                repeat=1,
            )
            assert manager._batch_thread is not None
            manager._batch_thread.join(timeout=3)

            self.assertEqual(
                executed,
                [
                    "open_next_pending_project",
                    "check_page_remaining",
                    "open_next_pending_project",
                    "check_page_remaining",
                    "next_page",
                ],
            )
            self.assertEqual(manager.snapshot()["batch_status"], "completed")


if __name__ == "__main__":
    unittest.main()
