import unittest
from unittest.mock import patch
import zipfile
from core.project_builder import create_project_zip, is_project_build_request, safe_project_path, _plan

class AdvancedProjectBuilderTests(unittest.TestCase):
    def test_explicit_build_requests(self):
        self.assertTrue(is_project_build_request("Build a complete task management web app"))
        self.assertTrue(is_project_build_request("Create a Telegram bot project"))
        self.assertFalse(is_project_build_request("What is a Python project?"))

    def test_safe_paths(self):
        self.assertEqual(safe_project_path("src/services/user.py"), "src/services/user.py")
        self.assertEqual(safe_project_path("Dockerfile"), "Dockerfile")
        for path in ("../secret.py", "/etc/passwd", "src//main.py", "C:/temp/app.py"):
            self.assertIsNone(safe_project_path(path))

    def test_zip_is_rooted_and_complete(self):
        plan = {"project_name": "TaskBoard", "summary": "A task board", "setup": "npm install", "run": "npm run dev",
                "files": [{"path": "package.json", "purpose": "Dependencies"}, {"path": "src/main.js", "purpose": "Entry"}]}
        archive = create_project_zip(plan, {"package.json": '{"scripts":{"dev":"node src/main.js"}}', "src/main.js": "console.log('ready');"})
        with zipfile.ZipFile(archive) as bundle:
            names = bundle.namelist()
            self.assertIn("TaskBoard/package.json", names)
            self.assertIn("TaskBoard/src/main.js", names)
            self.assertIn("TaskBoard/README.md", names)
            self.assertIsNone(bundle.testzip())
            self.assertIn("npm run dev", bundle.read("TaskBoard/README.md").decode())

    @patch("core.project_builder._complete")
    def test_planner_retries_after_output_truncation(self, complete):
        valid = (
            '{"project_name":"StudentManager","summary":"Student administration",'
            '"files":[{"path":"frontend/index.html","purpose":"Responsive user interface"},'
            '{"path":"backend/app.py","purpose":"Backend API"},'
            '{"path":"backend/database.py","purpose":"Database integration"},'
            '{"path":"requirements.txt","purpose":"Python dependencies"}],'
            '"setup":"pip install -r requirements.txt","run":"python backend/app.py"}'
        )
        complete.side_effect = [("", "length"), (valid, "stop")]
        plan = _plan("Build a student management system with login, admin, CRUD and database",
                     "groq", "openai/gpt-oss-20b")
        self.assertEqual(plan["project_name"], "StudentManager")
        self.assertEqual(len(plan["files"]), 5)
        self.assertEqual(complete.call_count, 2)
        self.assertGreater(complete.call_args_list[1].args[3], complete.call_args_list[0].args[3])
        self.assertIn("fewest sensible modules", complete.call_args_list[1].args[2][0]["content"])

    @patch("core.project_builder._complete")
    def test_planner_uses_compact_fallback_after_malformed_json(self, complete):
        valid = (
            '{"project_name":"CompactApp","summary":"Small app",'
            '"files":[{"path":"app.py","purpose":"Application entry"}],'
            '"setup":"pip install -r requirements.txt","run":"python app.py"}'
        )
        complete.side_effect = [("not valid json", "stop"), (valid, "stop")]
        plan = _plan("Create a small app", "apinex", "test-model")
        self.assertEqual(plan["project_name"], "CompactApp")
        self.assertEqual(complete.call_count, 2)

    @patch("core.project_builder._complete")
    def test_planner_returns_actionable_error_after_three_truncated_attempts(self, complete):
        complete.return_value = ("", "length")
        with self.assertRaisesRegex(ValueError, "after 3 compact planning attempts"):
            _plan("Build a large app", "groq", "openai/gpt-oss-20b")
        self.assertEqual(complete.call_count, 3)

    def test_missing_manifest_file_is_rejected(self):
        plan = {"project_name": "Broken", "summary": "Incomplete", "files": [{"path": "src/main.py", "purpose": "Entry"}]}
        with self.assertRaisesRegex(ValueError, "missing required files"):
            create_project_zip(plan, {})

    def test_unsafe_path_is_rejected(self):
        plan = {"project_name": "Unsafe", "summary": "Unsafe", "files": [{"path": "src/main.py", "purpose": "Entry"}]}
        with self.assertRaisesRegex(ValueError, "Unsafe project path"):
            create_project_zip(plan, {"src/main.py": "ok", "../escape.py": "bad"})

if __name__ == "__main__":
    unittest.main()
