import io
import unittest
import zipfile

from routes import webhook


class SmartCodeDeliveryTests(unittest.TestCase):
    def test_small_single_file_stays_in_chat(self):
        answer = "```python main.py\nprint('hello')\n```"
        self.assertIsNone(webhook._build_code_artifact(answer, "Write a small Python script"))

    def test_small_multi_file_answer_stays_copyable(self):
        answer = (
            "```html index.html\n<h1>Hello</h1>\n```\n"
            "```css style.css\nh1 { color: blue; }\n```\n"
            "```javascript app.js\nconsole.log('hello');\n```"
        )
        self.assertIsNone(webhook._build_code_artifact(answer, "Create a tiny web page"))

    def test_large_project_becomes_zip_with_readme(self):
        source = "print('generated')\n" * 1200
        answer = "```python src/main.py\n" + source + "```"
        artifact = webhook._build_code_artifact(answer, "Create a Python application")
        self.assertIsNotNone(artifact)
        self.assertEqual(artifact[0], "zip")
        with zipfile.ZipFile(artifact[1]) as archive:
            self.assertIn("src/main.py", archive.namelist())
            self.assertIn("README.md", archive.namelist())
            readme = archive.read("README.md").decode()
            self.assertIn("Setup instructions", readme)
            self.assertIn("requirements.txt", readme)

    def test_explicit_zip_request_packages_even_small_code(self):
        answer = "```python bot.py\nprint('ok')\n```"
        artifact = webhook._build_code_artifact(answer, "Create this as a ZIP file")
        self.assertIsNotNone(artifact)
        self.assertEqual(artifact[0], "zip")

    def test_many_small_files_are_packaged(self):
        answer = "\n".join(
            f"```python src/file{i}.py\nprint({i})\n```"
            for i in range(1, 5)
        )
        artifact = webhook._build_code_artifact(answer, "Build a small project")
        self.assertIsNotNone(artifact)
        with zipfile.ZipFile(artifact[1]) as archive:
            self.assertIn("src/file4.py", archive.namelist())


    def test_small_multi_file_app_is_always_zipped(self):
        answer = (
            "PROJECT STRUCTURE\\n"
            "src/main.py\\n"
            "static/style.css\\n"
            "README.md\\n\\n"
            "```python src/main.py\\nprint('app')\\n```\\n"
            "```css static/style.css\\nbody { margin: 0; }\\n```"
        )
        artifact = webhook._build_code_artifact(answer, "Build a small web app")
        self.assertIsNotNone(artifact)
        with zipfile.ZipFile(artifact[1]) as archive:
            self.assertIn("src/main.py", archive.namelist())
            self.assertIn("static/style.css", archive.namelist())
            self.assertIn("README.md", archive.namelist())

    def test_project_tree_supplies_missing_fence_filenames(self):
        answer = (
            "PROJECT STRUCTURE\\n"
            "src/main.py\\n"
            "src/helpers.py\\n\\n"
            "```python\\nprint('main')\\n```\\n"
            "```python\\ndef helper(): return True\\n```"
        )
        artifact = webhook._build_code_artifact(answer, "Create a Python project")
        self.assertIsNotNone(artifact)
        with zipfile.ZipFile(artifact[1]) as archive:
            self.assertIn("src/main.py", archive.namelist())
            self.assertIn("src/helpers.py", archive.namelist())

    def test_project_without_reliable_paths_is_not_given_fake_file_names(self):
        answer = (
            "```python\\nprint('one')\\n```\\n"
            "```python\\nprint('two')\\n```"
        )
        self.assertIsNone(webhook._build_code_artifact(answer, "Build a Python project"))

    def test_special_project_files_are_valid_paths(self):
        self.assertEqual(webhook._safe_output_path("Dockerfile"), "Dockerfile")
        self.assertEqual(webhook._safe_output_path("Makefile"), "Makefile")

    def test_path_traversal_filename_is_replaced_with_safe_name(self):
        answer = "```python ../outside.py\nprint('safe')\n```"
        artifact = webhook._build_code_artifact(answer, "Generate a ZIP project")
        with zipfile.ZipFile(artifact[1]) as archive:
            self.assertNotIn("../outside.py", archive.namelist())
            self.assertIn("file_01.py", archive.namelist())


if __name__ == "__main__":
    unittest.main()
