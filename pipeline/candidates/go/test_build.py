import importlib.util
from pathlib import Path
import unittest


class GoBuildWiringTests(unittest.TestCase):
    def test_build_module_resolves_generation_helpers_without_shadowing(self):
        build_path = Path(__file__).resolve().with_name("build.py")
        spec = importlib.util.spec_from_file_location("go_candidate_build", build_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(hasattr(module.go_gen, "settings"))
        self.assertTrue(hasattr(module.go_gen, "generate_candidate"))
        self.assertTrue(hasattr(module.gen_common, "approved_generated_changes"))
        self.assertTrue(hasattr(module.gen_common, "archive_sdk"))
        self.assertTrue(callable(module.update_sdk_changelog))
        self.assertTrue(callable(module.build_go_candidate))


if __name__ == "__main__":
    unittest.main()
