"""Goal planning through the normal Streamlit controls using synthetic records."""

from datetime import date, timedelta
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import pandas as pd
from streamlit.testing.v1 import AppTest

from . import test_progress_ui as progress_fixtures


class GoalPlanUiTests(unittest.TestCase):
    def setUp(self):
        self.fixture = progress_fixtures.ProgressUiTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.today = date.today()
        self.goal_file = self.fixture.data / "goal_plans.json"
        self.star = ("kentei", "4", "03")
        self.second = ("curriculum", "DEMO_C01", "03")
        self.omit = ("kentei", "4", "04")
        self.name = "同じ名前（架空）"
        self.goal = "4級に挑戦"
        self.lesson_date = (self.today.replace(day=1) + timedelta(days=32)).replace(day=1)
        self.deadline = self.lesson_date + timedelta(days=14)

        self.fixture.write("students.csv", [
            dict(student_id=sid, display_name=self.name, number_of_times="2", is_active="true")
            for sid in ("002", "2")
        ])
        self.fixture.write("curriculum_tasks.csv", [
            dict(course_id="DEMO_C01", task_id="03", task_name="作品を変更する", order=1,
                 is_active="true")
        ])
        self.fixture.write("kentei_tasks.csv", [
            dict(grade=grade, task_id=key, task_name=label, order=index)
            for index, (grade, key, label) in enumerate((
                ("4", "01", "実績で完了した課題"),
                ("4", "02", "実績で省いた課題"),
                ("4", "03", "条件を変えて試す"),
                ("4", "04", "今回は省く見本"),
                ("3", "01", "別級で同じIDの課題"),
            ), start=1)
        ])
        self.fixture.write("kentei_progress.csv", [
            dict(student_id="002", grade="4", task_id="01", is_done="true", done_date=str(self.today),
                 note="既存の完了メモ"),
            dict(student_id="002", grade="4", task_id="02", is_skip="true", note="既存の省略メモ"),
            dict(student_id="2", grade="4", task_id="03", is_done="true", done_date=str(self.today),
                 note="別の生徒の実績"),
        ])
        self.fixture.write("monthly_schedule.csv", [
            dict(student_id=sid, date=str(self.lesson_date), slot=slot, session_type=kind, reason="通常")
            for sid, slot, kind in (
                ("002", "1", "授業"), ("002", "2", "授業"),
                ("002", "3", "自習"), ("2", "1", "授業"),
            )
        ])
        (self.fixture.data / "monthly_schedule_confirmation.json").write_text(json.dumps({
            "version": 1,
            "confirmed_months": [str(self.today)[:7], str(self.lesson_date)[:7]],
            "confirmed_dates": [],
        }), encoding="utf-8")

    def run_app(self):
        app = AppTest.from_file(str(self.fixture.app), default_timeout=60)
        app.session_state["auth_ok"] = True
        app.run()
        self.check_app(app)
        return app

    def check_app(self, app):
        self.assertFalse(app.exception, [item.message for item in app.exception])

    def select_student(self, app, student_id):
        app.sidebar.selectbox(key="sidebar_student").select(f"{self.name}（{student_id}）").run()
        self.check_app(app)
        self.assertEqual(app.session_state["_sidebar_selected_student_id"], student_id)

    def next_task_text(self, app):
        return [item.value for item in app.text if item.value.startswith("次の課題")]

    def choose_task(self, app, task, decision):
        app.multiselect(key="goal_candidates_002").set_value([task]).run()
        app.button(key=f"goal_{decision}_002").click().run()
        self.check_app(app)

    def write_error_for(self, path):
        original_replace = Path.replace

        def fail_replace(source, destination):
            if Path(destination).resolve() == path.resolve():
                raise OSError("synthetic write failure")
            return original_replace(source, destination)

        return patch.object(Path, "replace", fail_replace)

    def test_attendance_shows_one_goal_task_only_for_the_open_student_and_lets_exam_take_priority(self):
        day = self.today.isoformat()
        self.fixture.write("monthly_schedule.csv", [
            dict(student_id=sid, date=day, slot=slot, session_type=kind, reason="通常")
            for sid, slot, kind in (("002", "1", "授業"), ("002", "2", "自習"), ("2", "1", "授業"))
        ])
        self.goal_file.write_text(json.dumps({
            "version": 1,
            "priorities": [self.star],
            "plans": [{
                "student_id": "002", "goal": self.goal, "deadline": self.deadline.isoformat(),
                "saved_at": f"{day}T00:00:00+00:00", "archived": False,
                "items": [
                    {"key": key, "decision": decision}
                    for key, decision in (
                        (("kentei", "4", "01"), "planned"), (("kentei", "4", "02"), "planned"),
                        (self.omit, "omit"), (self.star, "planned"), (self.second, "planned"),
                    )
                ],
            }],
        }), encoding="utf-8")
        protected = {
            self.fixture.data / name: (self.fixture.data / name).read_bytes()
            for name in (
                "goal_plans.json", "monthly_schedule.csv", "attendance_log.csv",
                "curriculum_progress.csv", "kentei_progress.csv",
            )
        }
        app = self.run_app()
        app.button(key="app_nav_出席").click().run()
        self.check_app(app)

        def task_lines(tree):
            return [
                item.value
                for elements in (tree.text, tree.caption, tree.success, tree.info, tree.markdown)
                for item in elements
                if "今日やる課題" in item.value
            ]

        def ordinary_hints(tree):
            return [item.value for item in tree.success if "今日やる予定" in item.value]

        def toggle_row(sid):
            app.button(key=f"att_details_{day}_{sid}").click().run()
            self.check_app(app)
            return app.main.get_by_key(f"att_row_{day}_{sid}")

        self.assertEqual(task_lines(app), [])
        plan_row = toggle_row("002")
        lines = task_lines(plan_row)
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("⭐ 条件を変えて試す", lines[0])
        self.assertEqual(task_lines(app), lines)
        self.assertEqual(ordinary_hints(plan_row), [])
        self.assertEqual(task_lines(toggle_row("002")), [])

        other_row = toggle_row("2")
        self.assertEqual(task_lines(app), [])
        self.assertEqual(len(ordinary_hints(other_row)), 1)
        self.assertIn("作品を変更する", ordinary_hints(other_row)[0])
        self.assertEqual({path: path.read_bytes() for path in protected}, protected)

        self.fixture.write("monthly_schedule.csv", [
            dict(student_id="002", date=day, slot="1", session_type="自習", reason="通常"),
        ])
        protected[self.fixture.data / "monthly_schedule.csv"] = (
            self.fixture.data / "monthly_schedule.csv"
        ).read_bytes()
        self.assertEqual(task_lines(toggle_row("002")), lines)

        self.fixture.write("kentei_exam_schedule.csv", [
            dict(student_id="002", grade="4", exam_date=day),
        ])
        app.run()
        self.check_app(app)
        plan_row = app.main.get_by_key(f"att_row_{day}_002")
        self.assertEqual(task_lines(app), [])
        self.assertEqual(len(ordinary_hints(plan_row)), 1)
        self.assertIn("検定（4級）", ordinary_hints(plan_row)[0])
        self.assertEqual({path: path.read_bytes() for path in protected}, protected)

    def test_star_choice_persisted_goal_and_ordinary_progress_save(self):
        protected = {
            self.fixture.data / filename: (self.fixture.data / filename).read_bytes()
            for filename in (
                "monthly_schedule.csv", "curriculum_tasks.csv", "kentei_tasks.csv",
                "curriculum_progress.csv", "kentei_progress.csv",
            )
        }
        app = self.run_app()
        app.sidebar.radio(key="page_widget").set_value("管理（入力）").run()
        app.selectbox(key="admin_section_selector").select("🎯 検定課題管理").run()
        app.toggle(key="goal_priority_editor_kentei").set_value(True).run()
        app.selectbox(key="goal_priority_task_kentei").select(self.star).run()
        app.button(key="goal_priority_save_kentei").click().run()
        self.check_app(app)
        self.assertIn(list(self.star), json.loads(self.goal_file.read_text())["priorities"])

        app.button(key="app_nav_進捗").click().run()
        self.select_student(app, "002")
        self.assertEqual(self.next_task_text(app), [])
        app.toggle(key="goal_editor_002").set_value(True).run()
        app.text_input(key="goal_name_002").set_value(self.goal)
        app.date_input(key="goal_deadline_002").set_value(self.deadline).run()
        self.check_app(app)
        candidates = app.multiselect(key="goal_candidates_002").options
        self.assertTrue(any("条件を変えて試す" in label and "⭐" in label for label in candidates), candidates)
        self.assertTrue(any("別級で同じIDの課題" in label for label in candidates), candidates)
        self.assertFalse(any("実績で完了した課題" in label for label in candidates), candidates)
        self.assertFalse(any("実績で省いた課題" in label for label in candidates), candidates)

        self.assertTrue(any("登録済み 2回" in item.value and "見込み 0回" in item.value
                            for item in app.caption))

        self.choose_task(app, self.second, "add")
        self.choose_task(app, self.star, "add")
        app.selectbox(key="goal_edit_item_002").select(self.star).run()
        app.button(key="goal_up_002").click().run()
        self.check_app(app)
        self.choose_task(app, self.omit, "omit")
        before_plan_save = self.goal_file.read_bytes()
        with self.write_error_for(self.goal_file):
            app.button(key="goal_save_002").click().run()
        self.check_app(app)
        self.assertTrue(any("保存" in item.value for item in app.error))
        self.assertEqual(self.goal_file.read_bytes(), before_plan_save)
        self.assertEqual(app.text_input(key="goal_name_002").value, self.goal)
        self.assertEqual(self.next_task_text(app), [])

        app.button(key="goal_save_002").click().run()
        self.check_app(app)
        saved_goal_bytes = self.goal_file.read_bytes()
        state = json.loads(saved_goal_bytes)
        plan, = [saved for saved in state["plans"] if not saved["archived"]]
        self.assertEqual(plan["student_id"], "002")
        self.assertEqual(plan["goal"], self.goal)
        self.assertEqual(plan["deadline"], self.deadline.isoformat())
        self.assertEqual(
            [(tuple(item["key"]), item["decision"]) for item in plan["items"]],
            [(self.star, "planned"), (self.second, "planned"), (self.omit, "omit")],
        )
        self.assertEqual({path: path.read_bytes() for path in protected}, protected)

        app = self.run_app()
        app.button(key="app_nav_進捗").click().run()
        self.select_student(app, "2")
        self.assertEqual(self.next_task_text(app), [])
        self.select_student(app, "002")
        self.assertEqual(len(self.next_task_text(app)), 1)
        self.assertIn("⭐ 条件を変えて試す", self.next_task_text(app)[0])
        app.radio(key="view_mode_trial").set_value("検定課題").run()
        app.selectbox(key="kentei_grade_002").select("4").run()
        app.selectbox(key="kentei_state_002_4_03").set_value("完了").run()
        self.assertIn("条件を変えて試す", self.next_task_text(app)[0])

        progress_file = self.fixture.data / "kentei_progress.csv"
        before_progress_save = progress_file.read_bytes()
        with self.write_error_for(progress_file):
            self.save_progress(app)
        self.check_app(app)
        self.assertEqual(progress_file.read_bytes(), before_progress_save)
        self.assertEqual(app.selectbox(key="kentei_state_002_4_03").value, "完了")
        self.assertIn("条件を変えて試す", self.next_task_text(app)[0])

        self.save_progress(app)
        self.check_app(app)
        self.assertEqual(len(self.next_task_text(app)), 1)
        self.assertIn("作品を変更する", self.next_task_text(app)[0])
        stored = pd.read_csv(progress_file, dtype=str, keep_default_na=False)
        # The ordinary progress save may create an 未実施 row for untouched tasks.
        # The planning decision must never turn that row into a completed or skipped result.
        omitted_progress = stored.loc[stored["student_id"].eq("002") & stored["task_id"].eq("04")]
        for flag in ("is_done", "is_skip"):
            self.assertFalse(omitted_progress[flag].str.lower().isin(("true", "1", "yes")).any())
        self.assertEqual(
            stored.loc[stored["student_id"].eq("2") & stored["task_id"].eq("03"), "note"].tolist(),
            ["別の生徒の実績"],
        )
        self.assertEqual(self.goal_file.read_bytes(), saved_goal_bytes)

    def save_progress(self, app):
        next(button for button in app.button if button.label == "💾 保存（検定課題）").click().run()
