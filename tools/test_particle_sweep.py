import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIPELINE = ROOT / "assets/resource/pipeline/base/创生微粒刷取.json"
INTERFACE = ROOT / "assets/interface.json"
SHARED = ROOT / "assets/resource/pipeline/base/通用-扫荡.json"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class ParticleSweepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pipeline = load(PIPELINE)
        cls.interface = load(INTERFACE)
        cls.shared = load(SHARED)
        cls.task = next(x for x in cls.interface["task"] if x.get("name") == "创生微粒刷取")

    def test_no_private_fixed_three_count_loop(self):
        raw = PIPELINE.read_text(encoding="utf-8")
        self.assertNotIn("^3$", raw)
        self.assertNotIn("创生微粒_次数校准为3", raw)
        self.assertNotIn("创生微粒_识别并点击加号", raw)

    def test_preserves_navigation_ticket_exit_and_home_cleanup(self):
        p = self.pipeline
        expected = ["创生微粒_入口导航出击", "创生微粒_入口导航每日探索", "创生微粒_每日探索分类页", "创生微粒_点击核心开发", "创生微粒_选择超维跃升", "创生微粒_进入超维跃升关卡01", "创生微粒_关卡01页面"]
        for name in expected:
            self.assertIn(name, p)
        page = p["创生微粒_关卡01页面"]
        self.assertIn("创生微粒_票数为0结束", page["next"])
        self.assertIn("票数数量：0", json.dumps(p["创生微粒_票数为0结束"], ensure_ascii=False))
        self.assertEqual(page["next"][0:2], ["创生微粒_票数为0结束", "创生微粒_点击扫荡"])
        self.assertEqual(page["next"][2], "创生微粒_扫荡上限返回")
        fallback = p["创生微粒_扫荡上限返回"]
        self.assertEqual(fallback["recognition"]["type"], "DirectHit")
        self.assertEqual(fallback["action"]["type"], "DoNothing")
        self.assertEqual(fallback["focus"], "已达单轮扫荡上限，返回主界面")
        self.assertEqual(fallback["next"], ["创生微粒_完成后返回主界面"])
        self.assertNotIn("max_hit", fallback)
        done = p["创生微粒_完成后返回主界面"]
        self.assertIn("[JumpBack]子任务_进入首页", done["next"])

    def test_sweep_enters_shared_battle_and_returns_for_ticket_recheck(self):
        p = self.pipeline
        self.assertIn("开始战斗", self.shared)
        self.assertIn("扫荡成功", self.shared)
        self.assertIn("扫荡结束", self.shared)
        task_entry = p["创生微粒刷取"]["next"]
        self.assertIn("开始战斗", task_entry)
        self.assertNotIn("每日探索_扫荡", task_entry)
        self.assertNotIn("每日探索_开始战斗", task_entry)
        self.assertEqual(task_entry.count("开始战斗"), 1)
        self.assertIn("扫荡成功", self.shared["开始战斗"]["next"])
        self.assertIn("扫荡成功-检查", self.shared["扫荡成功"]["next"])
        self.assertIn("扫荡结束", self.shared["扫荡成功-检查"]["next"])
        self.assertEqual(p["创生微粒_点击扫荡"]["next"], ["创生微粒_弹窗无票关闭", "开始战斗"])
        guard = p["创生微粒_弹窗无票关闭"]
        self.assertEqual(guard["recognition"]["type"], "ColorMatch")
        self.assertEqual(
            guard["recognition"]["param"],
            {
                "roi": [730, 545, 80, 40],
                "method": 4,
                "lower": [175, 40, 50],
                "upper": [225, 80, 90],
                "count": 15,
            },
        )
        self.assertEqual(guard["action"], {"type": "Click", "param": {"target_offset": [-660, -200, 0, 0]}})
        self.assertEqual(guard["next"], ["创生微粒_完成后返回主界面"])
        override = self.task["pipeline_override"]["扫荡结束"]["next"]
        self.assertEqual(override, ["创生微粒_关卡01页面"])
        self.assertLessEqual(p["创生微粒_点击扫荡"].get("max_hit", 0), 3)
        self.assertGreater(p["创生微粒_点击扫荡"].get("max_hit", 0), 0)
        self.assertEqual(self.shared["扫荡成功-检查"].get("max_hit"), 3)


if __name__ == "__main__":
    unittest.main()
