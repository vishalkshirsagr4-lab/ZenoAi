import unittest
import zipfile
from core.project_builder import create_project_zip, is_project_build_request, safe_project_path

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
