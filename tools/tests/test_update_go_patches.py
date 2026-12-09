import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parents[1]


def archive(version):
    return f"source archive for Go {version}\n".encode()


def release(version, stable=True):
    return {
        "version": f"go{version}",
        "stable": stable,
        "files": [{
            "kind": "source",
            "filename": f"go{version}.src.tar.gz",
            "sha256": hashlib.sha256(archive(version)).hexdigest(),
        }],
    }


def manifest(version):
    filename = f"go{version}.src.tar.gz"
    return (
        f"# https://go.dev/dl/{filename}\n"
        f"SHA512 ({filename}) = {hashlib.sha512(archive(version)).hexdigest()}\n"
    ).encode()


class GoPatchUpdates(unittest.TestCase):
    def prepare(self, versions=("1.26.11", "1.27.4")):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.root = self.directory / "sdk"
        (self.root / "tools").mkdir(parents=True)
        (self.root / "hashes").mkdir()
        for filename in ("update-go.sh", "update-go-patches.py"):
            shutil.copy2(TOOLS / filename, self.root / "tools" / filename)
        self.assertEqual(
            (self.root / "tools/update-go.sh").read_bytes(),
            (TOOLS / "update-go.sh").read_bytes(),
        )
        self.dockerfile = b"FROM scratch\n"
        for version in versions:
            line = version.rsplit(".", 1)[0]
            self.dockerfile += f'ENV GO{line.replace(".", "")}VER="{version}"\n'.encode()
            (self.root / f"hashes/go-{line}").write_bytes(manifest(version))
        (self.root / "Dockerfile").write_bytes(self.dockerfile)
        (self.root / "README").write_text("Unrelated tracked content.\n")
        (self.root / "hashes/go-old").write_text("Not a carried release line.\n")
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.commit()
        self.downloads = self.directory / "downloads.json"
        self.requests = self.directory / "requests.jsonl"
        self.bin = self.directory / "bin"
        self.bin.mkdir()
        curl = self.bin / "curl"
        curl.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, pathlib, sys\n"
            "directory = pathlib.Path(os.environ['GO_PATCH_FIXTURE'])\n"
            "config = json.loads((directory / 'downloads.json').read_text())\n"
            "url = sys.argv[-1]\n"
            "with (directory / 'requests.jsonl').open('a') as log:\n"
            "    log.write(json.dumps([url, os.getcwd()]) + '\\n')\n"
            "if url in config.get('fail', []):\n"
            "    sys.exit(22)\n"
            "if '?mode=json' in url:\n"
            "    print(config['feed'])\n"
            "elif '-O' in sys.argv:\n"
            "    filename = url.rsplit('/', 1)[-1]\n"
            "    pathlib.Path(filename).write_text(config['archives'][filename])\n"
            "elif url == 'https://go.dev/dl/':\n"
            "    print(config['page'])\n"
            "else:\n"
            "    sys.exit(23)\n"
        )
        curl.chmod(0o755)
        self.environment = dict(
            os.environ,
            PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            GO_PATCH_FIXTURE=str(self.directory),
        )

    def git(self, *args):
        return subprocess.check_output(
            ["git", *args], cwd=self.root, stderr=subprocess.PIPE
        )

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "Fixture")

    def feed(self, releases=None, *, raw=None, fail=(), bad_page=False):
        if releases is None:
            releases = [release("1.26.12"), release("1.27.5")]
        archives = {
            f"{item['version']}.src.tar.gz": archive(item["version"][2:]).decode()
            for item in releases
            if isinstance(item, dict) and isinstance(item.get("version"), str)
        }
        page = "\n".join(
            f"{name}\n{hashlib.sha256(content.encode()).hexdigest()}"
            for name, content in archives.items()
        )
        self.downloads.write_text(json.dumps({
            "feed": json.dumps(releases) if raw is None else raw,
            "archives": archives,
            "page": "invalid checksum" if bad_page else page,
            "fail": list(fail),
        }))

    def run_update(self):
        return subprocess.run(
            [sys.executable, "-B", str(self.root / "tools/update-go-patches.py")],
            cwd=self.directory,
            env=self.environment,
            capture_output=True,
            text=True,
        )

    def requested_archives(self):
        if not self.requests.exists():
            return []
        return [
            (url.rsplit("/", 1)[-1], cwd)
            for url, cwd in map(json.loads, self.requests.read_text().splitlines())
            if url.endswith(".src.tar.gz")
        ]

    def assert_failed(self, result, *, before_updates=False):
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        if before_updates:
            self.assertEqual(self.requested_archives(), [])
            self.assertEqual(self.git("status", "--porcelain"), b"")

    def assert_updated(self, replacements):
        expected = self.dockerfile
        for before, after in replacements:
            expected = expected.replace(before.encode(), after.encode())
            line = before.rsplit(".", 1)[0]
            self.assertEqual(
                (self.root / f"hashes/go-{line}").read_bytes(), manifest(after)
            )
        self.assertEqual((self.root / "Dockerfile").read_bytes(), expected)
        self.assertEqual(
            set(self.git("diff", "--name-only").decode().splitlines()),
            {"Dockerfile"} | {
                f"hashes/go-{before.rsplit('.', 1)[0]}" for before, _ in replacements
            },
        )
        self.assertEqual(self.git("ls-files", "--others", "--exclude-standard"), b"")
        for _, cwd in self.requested_archives():
            self.assertNotEqual(Path(cwd), self.root)
            self.assertFalse(Path(cwd).is_relative_to(self.root))

    def test_two_lines_and_committed_noop(self):
        self.prepare()
        self.feed()
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_updated([("1.26.11", "1.26.12"), ("1.27.4", "1.27.5")])
        self.assertIn("Go 1.26.11 to 1.26.12", result.stdout)
        self.assertIn("runtime tests have not run", result.stdout)
        self.assertNotIn("upstream", result.stdout.lower())
        self.assertNotIn("toolchain updated", result.stdout)
        self.assertIn("toolchain updated", result.stderr)
        self.commit()
        self.requests.unlink()
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.requested_archives(), [])
        self.assertEqual(self.git("status", "--porcelain"), b"")

    def test_one_line_changes(self):
        self.prepare()
        self.feed([release("1.26.11"), release("1.27.5")])
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_updated([("1.27.4", "1.27.5")])
        self.assertEqual(
            (self.root / "hashes/go-1.26").read_bytes(), manifest("1.26.11")
        )

    def test_numeric_order_prereleases_new_lines_and_historical_records(self):
        self.prepare(("1.26.8", "1.27.4"))
        self.feed([
            release("1.26.9"), release("1.28.1"), release("2.0.1"),
            release("1.26.11rc1", stable=False), release("1.26.10"),
            release("1.20"), {"version": "go1", "stable": True, "files": []},
            release("1.27.5"),
        ])
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_updated([("1.26.8", "1.26.10"), ("1.27.4", "1.27.5")])

    def test_third_carried_line(self):
        self.prepare(("1.25.1", "1.26.11", "1.27.4"))
        self.feed([release("1.25.2"), release("1.26.12"), release("1.27.5")])
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_updated([
            ("1.25.1", "1.25.2"), ("1.26.11", "1.26.12"), ("1.27.4", "1.27.5")
        ])

    def test_historical_selected_release_keeps_its_archive_spelling(self):
        self.prepare(("1.20.0",))
        self.feed([release("1.20")])
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.requested_archives(), [])
        self.assertEqual(self.git("status", "--porcelain"), b"")

    def test_declaration_text_in_a_comment_is_unchanged(self):
        self.prepare()
        comment = b'# Previous declaration: ENV GO126VER="1.26.11"\n'
        (self.root / "Dockerfile").write_bytes(self.dockerfile + comment)
        self.commit()
        self.feed()
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.root / "Dockerfile").read_bytes(),
            b'FROM scratch\nENV GO126VER="1.26.12"\nENV GO127VER="1.27.5"\n' + comment,
        )

    def test_invalid_metadata_fails_before_any_update(self):
        conflicting = release("1.27.5")
        conflicting["files"][0]["sha256"] = "0" * 64
        cases = [
            [],
            {},
            [None],
            [{"version": "go1.27.5", "stable": "true"}],
            [release("not-a-version")],
            [release("1.26.12")],
            [release("1.26.12"), release("1.27.3")],
            [release("1.26.12"), release("1.27.5"), conflicting],
        ]
        for case in cases:
            with self.subTest(case=case):
                self.prepare()
                self.feed(raw=json.dumps(case))
                self.assert_failed(self.run_update(), before_updates=True)
        self.prepare()
        self.feed(raw="not JSON")
        self.assert_failed(self.run_update(), before_updates=True)

    def test_selected_source_validation_precedes_all_updates(self):
        for mutation in ("missing", "filename", "checksum", "duplicates", "not-list"):
            with self.subTest(mutation=mutation):
                self.prepare()
                invalid = release("1.27.5")
                if mutation == "missing":
                    invalid["files"] = []
                elif mutation == "filename":
                    invalid["files"][0]["filename"] = "other.tar.gz"
                elif mutation == "checksum":
                    invalid["files"][0]["sha256"] = "invalid"
                elif mutation == "duplicates":
                    invalid["files"] *= 2
                else:
                    invalid["files"] = None
                self.feed([release("1.26.12"), invalid])
                self.assert_failed(self.run_update(), before_updates=True)

    def test_invalid_checkout_fails_before_download(self):
        for mutation in ("missing", "manifest", "variable", "duplicate", "syntax", "none"):
            with self.subTest(mutation=mutation):
                self.prepare()
                path = self.root / "Dockerfile"
                if mutation == "missing":
                    (self.root / "hashes/go-1.27").unlink()
                elif mutation == "manifest":
                    (self.root / "hashes/go-1.27").write_bytes(manifest("1.27.3"))
                elif mutation == "variable":
                    path.write_bytes(self.dockerfile.replace(b"GO127VER", b"GO128VER"))
                elif mutation == "duplicate":
                    path.write_bytes(self.dockerfile + b'ENV GO127VER="1.27.4"\n')
                elif mutation == "syntax":
                    path.write_bytes(self.dockerfile.replace(b'"1.27.4"', b"1.27.4"))
                else:
                    path.write_bytes(b"FROM scratch\n")
                self.commit()
                self.feed()
                self.assert_failed(self.run_update(), before_updates=True)
                self.assertFalse(self.requests.exists())

    def test_dirty_checkout_fails_before_download(self):
        for name in ("README", "untracked"):
            with self.subTest(name=name):
                self.prepare()
                (self.root / name).write_text("dirty\n")
                self.feed()
                self.assert_failed(self.run_update())
                self.assertFalse(self.requests.exists())

    def test_feed_http_failure(self):
        self.prepare()
        self.feed(fail=["https://go.dev/dl/?mode=json&include=all"])
        self.assert_failed(self.run_update(), before_updates=True)

    def test_existing_updater_rejects_download_page_checksum(self):
        self.prepare()
        self.feed(bad_page=True)
        self.assert_failed(self.run_update())
        self.assertEqual(self.git("status", "--porcelain"), b"")
        self.assertEqual(len(self.requested_archives()), 1)

    def test_official_json_checksum_mismatch(self):
        self.prepare()
        invalid = release("1.27.5")
        invalid["files"][0]["sha256"] = "0" * 64
        self.feed([release("1.26.12"), invalid])
        self.assert_failed(self.run_update())
        self.assertEqual(len(self.requested_archives()), 2)

    def test_second_download_failure_leaves_no_successful_report(self):
        self.prepare()
        self.feed(fail=["https://go.dev/dl/go1.27.5.src.tar.gz"])
        self.assert_failed(self.run_update())
        self.assertEqual(
            (self.root / "hashes/go-1.26").read_bytes(), manifest("1.26.12")
        )
        self.assertEqual(
            (self.root / "hashes/go-1.27").read_bytes(), manifest("1.27.4")
        )

    def test_zero_exit_does_not_bypass_output_checks(self):
        suffixes = [
            'git -C "$ROOTDIR" checkout -- Dockerfile\n',
            'echo changed > "$ROOTDIR/README"\n',
            'echo extra > "$ROOTDIR/hashes/go-new"\n',
            'echo corrupt > "$OUTPUT"\n',
            'chmod +x "$ROOTDIR/Dockerfile"\n',
            'chmod +x "$ROOTDIR/README"\n',
            'git -C "$ROOTDIR" add Dockerfile\n',
        ]
        for suffix in suffixes:
            with self.subTest(suffix=suffix):
                self.prepare()
                updater = self.root / "tools/update-go.sh"
                updater.write_text(updater.read_text() + suffix)
                self.commit()
                self.git("config", "core.filemode", "false")
                self.feed()
                self.assert_failed(self.run_update())


if __name__ == "__main__":
    unittest.main()
