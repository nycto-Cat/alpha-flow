"""Tests for four-stage publish pipeline status derivation."""

import unittest

from server.publish.stages import derive_stages_from_run


class DeriveStagesTests(unittest.TestCase):
    def test_published_maps_all_success(self) -> None:
        stages = derive_stages_from_run(status="published")
        for key in ("generate", "connect", "draft", "publish"):
            self.assertEqual(stages[key]["state"], "success", key)

    def test_drafted_maps_first_three_success_publish_skipped(self) -> None:
        stages = derive_stages_from_run(status="drafted", draft_id="media123")
        self.assertEqual(stages["generate"]["state"], "success")
        self.assertEqual(stages["connect"]["state"], "success")
        self.assertEqual(stages["draft"]["state"], "success")
        self.assertIn("media123", stages["draft"]["detail"])
        self.assertEqual(stages["publish"]["state"], "skipped")
        self.assertIn("自动发布已关闭", stages["publish"]["detail"])

    def test_failed_maps_error_step_prefix(self) -> None:
        stages = derive_stages_from_run(
            status="failed",
            error="[validated] 数字与事实块不一致；缺少 AI 标签",
        )
        self.assertEqual(stages["generate"]["state"], "failed")
        self.assertIn("数字与事实块", stages["generate"]["detail"])
        self.assertEqual(stages["connect"]["state"], "pending")
        self.assertEqual(stages["draft"]["state"], "pending")
        self.assertEqual(stages["publish"]["state"], "pending")

    def test_failed_connect_step(self) -> None:
        stages = derive_stages_from_run(
            status="failed",
            error="[connect] 登录态失效，请重新扫码",
        )
        self.assertEqual(stages["generate"]["state"], "success")
        self.assertEqual(stages["connect"]["state"], "failed")
        self.assertEqual(stages["draft"]["state"], "pending")

    def test_pending_maps_generate_running(self) -> None:
        stages = derive_stages_from_run(status="pending")
        self.assertEqual(stages["generate"]["state"], "running")
        self.assertEqual(stages["connect"]["state"], "pending")


if __name__ == "__main__":
    unittest.main()
