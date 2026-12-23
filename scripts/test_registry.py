import tempfile
import unittest
from pathlib import Path

import registry
from registry import FILE, Refused, owners_of, parse, reviewless

GOOD = f'source = "https://github.com/a/b"\ncommit = "{"a" * 40}"\n'
ANN, BOB = {"login": "ann", "id": 1}, {"login": "bob", "id": 2}


class Entries(unittest.TestCase):
    def test_defaults(self):
        entry = parse(GOOD)
        self.assertEqual((entry["path"], entry["owners"], entry["yanked"]), (".", [], False))

    def test_refusals(self):
        for text in (
            "",
            GOOD + 'other = 1\n',
            GOOD + 'path = "../x"\n',
            GOOD + 'path = "/x"\n',
            GOOD + 'path = "a/../../x"\n',
            GOOD + 'owners = ["a b"]\n',
            GOOD + 'owners = "ann"\n',
            GOOD + 'yanked = 1\n',
            GOOD.replace("https://github.com", "https://github.com.evil.invalid"),
            GOOD.replace("https://github.com/a/b", "https://github.com/a/.."),
            GOOD.replace("https://", "ext::sh -c x https://"),
            GOOD.replace("a" * 40, "main"),
            GOOD.replace("a" * 40, "a" * 40 + "\\n"),
        ):
            with self.subTest(text), self.assertRaises(Refused):
                parse(text)

    def test_files(self):
        self.assertEqual(FILE.fullmatch("packages/ab_1/1.2.0-rc.1.toml").groups(), ("ab_1", "1.2.0-rc.1"))
        for path in ("packages/a/1.2.toml", "packages/A/1.2.0.toml", "packages/a/b/1.2.0.toml",
                     "packages/a/1.2.0.toml\n", "scripts/registry.py", "packages/a/1.2.0-../x.toml"):
            self.assertIsNone(FILE.fullmatch(path), path)

    def test_names(self):
        registry.check_name("left_pad", ["left_pad", "right"])
        with self.assertRaises(Refused):
            registry.check_name("leftpad", ["left_pad"])


class Links(unittest.TestCase):
    def test_a_link_is_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "src").mkdir()
            registry.refuse_links(root)
            for link in (root / "tests", root / "src/a.shiba"):
                link.symlink_to("/etc")
                with self.assertRaises(Refused):
                    registry.refuse_links(root)
                link.unlink()


class Merging(unittest.TestCase):
    def why(self, user=ANN, files=None, owners=(1,), pusher=1, fork=None):
        files = files or [{"filename": "packages/a/1.0.0.toml", "status": "added"}]
        pull = {"user": user, "head": {"repo": {"owner": fork or user}}}
        return reviewless(pull, files, lambda name: set(owners), pusher)

    def test_only_an_owner_of_the_package(self):
        self.assertIsNone(self.why())
        self.assertIn("does not own", self.why(BOB))
        self.assertIn("does not own", self.why(owners=()))
        # Someone who took over an owner's old name has another id.
        self.assertIn("does not own", self.why({"login": "ann", "id": 9}))

    def test_only_an_owner_may_have_pushed(self):
        self.assertIn("last push", self.why(pusher=2))
        self.assertIn("author's repository", self.why(fork=BOB))
        self.assertIsNone(self.why(owners=(1, 2), pusher=2))

    def test_only_one_version_file(self):
        version = {"filename": "packages/a/1.0.0.toml", "status": "added"}
        for files in (
            [version, {"filename": ".github/workflows/check.yml", "status": "modified"}],
            [{"filename": "scripts/registry.py", "status": "modified"}],
            [version | {"status": "removed"}],
            [version | {"status": "renamed"}],
        ):
            self.assertIsNotNone(self.why(files=files))


class Owners(unittest.TestCase):
    def test_a_known_name_keeps_its_id(self):
        def find(login):
            return {"ann": {"login": "ann", "id": 9}, "bob": BOB}[login]

        self.assertEqual(owners_of([], lambda: ANN, ["bob"], find), [ANN, BOB])
        self.assertEqual(owners_of([BOB, ANN], None, ["Ann"], find), [BOB, ANN])
        self.assertEqual(owners_of([ANN, BOB], None, [], find), [ANN])


class Environment(unittest.TestCase):
    def test_no_token_reaches_a_package(self):
        registry.os.environ.update(GH_TOKEN="x", ACTIONS_RUNTIME_URL="x", GITHUB_ENV="x")
        env = registry.plain_env()
        self.assertFalse({"GH_TOKEN", "ACTIONS_RUNTIME_URL", "GITHUB_ENV"} & set(env))


if __name__ == "__main__":
    unittest.main()
