import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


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

    def test_auto_major_regenerates_next_major_when_apidiff_reports_break(self):
        build_path = Path(__file__).resolve().with_name("build.py")
        spec = importlib.util.spec_from_file_location("go_candidate_build_auto", build_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sdk = root / "sdk"
            source = root / "source"
            output = root / "out"
            (sdk / ".fern").mkdir(parents=True)
            (sdk / ".fern/metadata.json").write_text('{"sdkVersion": "v51.2.0", "originGitCommit": "' + "a" * 40 + '"}')
            (source / "fern").mkdir(parents=True)
            (source / "2020-09-14.yml").write_text("openapi: 3.0.0\n")
            (source / "fern/openapi-overlay.yml").write_text("overlay: 1.0.0\nactions: []\n")

            generated_versions = []
            rewrites = []

            def fake_generate(s, data, ver, vals, work_dir):
                generated_versions.append(ver)

            def fake_rewrite(s, old_m, new_m):
                rewrites.append((old_m, new_m))

            def fake_archive(s, path):
                path.write_bytes(b"tar")

            with patch.object(module, "validate_overlay"), \
                 patch.object(module, "assert_go_checkout"), \
                 patch.object(module, "update_sdk_changelog"), \
                 patch.object(module.go_gen, "settings", return_value={"major": 49}), \
                 patch.object(module.go_gen, "current_major", return_value=51), \
                 patch.object(module.go_gen, "rewrite_module", side_effect=fake_rewrite), \
                 patch.object(module.go_gen, "generate_candidate", side_effect=fake_generate), \
                 patch.object(module.go_gen, "compatibility_gate", return_value=b"Incompatible change\n"), \
                 patch.object(module.go_gen, "sanitize_metadata"), \
                 patch.object(module.gen_common, "git", return_value="b" * 40), \
                 patch.object(module.gen_common, "run"), \
                 patch.object(module.gen_common, "approved_generated_changes"), \
                 patch.object(module.gen_common, "archive_sdk", side_effect=fake_archive):
                res = module.build_go_candidate(
                    sdk, source, output, "51.3.0", "c" * 40,
                    breaking_from_inputs=False, auto_major=True,
                )
            self.assertEqual(generated_versions, ["51.3.0", "52.0.0"])
            self.assertEqual(rewrites, [(51, 52)])
            self.assertTrue(res["breaking"])
            self.assertEqual(res["version"], "52.0.0")
            self.assertTrue((output / "plaid-go-v52.0.0.tar.gz").is_file())


if __name__ == "__main__":
    unittest.main()
