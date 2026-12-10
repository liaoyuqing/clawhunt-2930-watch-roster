import csv
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_roster.py"
ROSTER = ROOT / "schedule" / "roster-14d.csv"
FIELDS = ["日期", "阶段", "班次", "时间段", "值守方式", "角色", "值班人代号", "备岗代号", "确认状态"]


def load_rows():
    with ROSTER.open(encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def run_check(path):
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.returncode, proc.stdout + proc.stderr


def write_rows(rows):
    fh = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8", newline="")
    writer = csv.DictWriter(fh, fieldnames=FIELDS)
    writer.writeheader()
    writer.writerows(rows)
    fh.close()
    return Path(fh.name)


def pick(rows, day, shift, role):
    for row in rows:
        if row["日期"].startswith(day) and row["班次"] == shift and row["角色"] == role:
            return row
    raise AssertionError(f"未找到 {day} {shift} {role}")


class RosterTest(unittest.TestCase):

    def test_baseline_passes(self):
        code, out = run_check(ROSTER)
        self.assertEqual(code, 0, out)
        self.assertIn("RESULT: PASS", out)
        self.assertIn("[C3] ok", out)

    def test_missing_role_row_detected(self):
        rows = [r for r in load_rows() if not (r["日期"].startswith("第一天") and r["班次"] == "早班" and r["角色"] == "负责人")]
        code, out = run_check(write_rows(rows))
        self.assertEqual(code, 1, out)
        self.assertIn("[C4]", out)

    def test_backup_equals_oncall_detected(self):
        rows = load_rows()
        pick(rows, "第五天", "晚班", "后端")["备岗代号"] = "B2"
        code, out = run_check(write_rows(rows))
        self.assertEqual(code, 1, out)
        self.assertIn("[C6]", out)

    def test_retired_code_detected(self):
        rows = load_rows()
        pick(rows, "第三天", "早班", "负责人")["值班人代号"] = "A4"
        code, out = run_check(write_rows(rows))
        self.assertEqual(code, 1, out)
        self.assertIn("[C5]", out)

    def test_illegal_shift_name_detected(self):
        rows = load_rows()
        pick(rows, "第一天", "早班", "业务支持")["班次"] = "白班"
        code, out = run_check(write_rows(rows))
        self.assertEqual(code, 1, out)
        self.assertIn("[C2]", out)

    def test_illegal_status_detected(self):
        rows = load_rows()
        pick(rows, "第五天", "白班", "前端与小程序")["确认状态"] = "未确认"
        code, out = run_check(write_rows(rows))
        self.assertEqual(code, 1, out)
        self.assertIn("[C7]", out)

    def test_shift_dropped_breaks_coverage(self):
        rows = [r for r in load_rows() if not (r["日期"].startswith("第二天") and r["班次"] == "夜班")]
        code, out = run_check(write_rows(rows))
        self.assertEqual(code, 1, out)
        self.assertIn("[C3]", out)
        self.assertIn("C1]", out)

    def test_wrong_shift_window_detected(self):
        rows = load_rows()
        row = pick(rows, "第四天", "白班", "后端")
        row["时间段"] = "10:00-21:00"
        code, out = run_check(write_rows(rows))
        self.assertEqual(code, 1, out)
        self.assertIn("[C2]", out)

    def test_long_shift_detected(self):
        rows = load_rows()
        row = pick(rows, "第十天", "白班", "负责人")
        row["时间段"] = "08:00-21:00"
        code, out = run_check(write_rows(rows))
        self.assertEqual(code, 1, out)
        self.assertIn("12", out)


if __name__ == "__main__":
    unittest.main()
