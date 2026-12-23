#!/usr/bin/env python3
"""Check submitted packages, merge the ones that need no review, and publish.

  registry.py check <base>     check the version files changed since <base>
  registry.py merge            merge the pull request at $HEAD_SHA if its author owns the package
  registry.py publish <site>   bring the published files in <site> up to date
"""

import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path

FILE = re.compile(r"packages/([a-z][a-z0-9_]{0,63})/(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\.toml")
SOURCE = re.compile(r"https://github\.com/[A-Za-z0-9-]+/(?!\.)[A-Za-z0-9._-]+")
COMMIT = re.compile(r"[0-9a-f]{40}")
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
KEYS = {"source", "commit", "path", "owners", "yanked"}
# What a merged version file may still change.
MUTABLE = {"owners", "yanked"}


class Refused(Exception):
    pass


def parse(text):
    """The checked content of a version file."""
    try:
        entry = tomllib.loads(text)
    except tomllib.TOMLDecodeError as why:
        raise Refused(f"not valid TOML: {why}")
    if unknown := set(entry) - KEYS:
        raise Refused(f"unknown keys: {', '.join(sorted(unknown))}")
    for key, pattern in (("source", SOURCE), ("commit", COMMIT)):
        if not isinstance(entry.get(key), str) or not pattern.fullmatch(entry[key]):
            raise Refused(f"`{key}` must match {pattern.pattern}")
    path = entry.setdefault("path", ".")
    if (
        not isinstance(path, str)
        or not path.isprintable()
        or "\\" in path
        or path.startswith("/")
        or ".." in path.split("/")
    ):
        raise Refused("`path` must be a folder inside the repository")
    owners = entry.setdefault("owners", [])
    if not isinstance(owners, list) or len(owners) > 20 or not all(
        isinstance(name, str) and LOGIN.fullmatch(name) for name in owners
    ):
        raise Refused("`owners` must be a list of GitHub user names")
    if not isinstance(entry.setdefault("yanked", False), bool):
        raise Refused("`yanked` must be true or false")
    return entry


def run(args, cwd=None, env=None):
    print("+", " ".join(map(str, args)), flush=True)
    subprocess.run(args, cwd=cwd, env=env, check=True)


def output(args, cwd=None, env=None):
    return subprocess.run(
        args, cwd=cwd, env=env, check=True, stdout=subprocess.PIPE, text=True
    ).stdout


def plain_env(**extra):
    """The environment for commands that read a package: no tokens."""
    keep = {
        name: value
        for name, value in os.environ.items()
        if not re.search(r"TOKEN|SECRET|^ACTIONS_|^GITHUB_|^SHIBA_REGISTRY$", name)
    }
    return {
        **keep,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_LFS_SKIP_SMUDGE": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "https",
        **extra,
    }


def fetch(entry, into):
    """The package folder at the entry's commit, cloned into `into`."""
    env = plain_env()
    git = ["git", "-c", "core.hooksPath=/dev/null"]
    run([*git, "clone", "--quiet", "--filter=blob:none", "--no-checkout", entry["source"], into], env=env)
    commit = entry["commit"]
    # GitHub also serves the commits of a repository's forks.
    refs = output(
        [*git, "for-each-ref", "--contains", commit, "refs/remotes", "refs/tags"], cwd=into, env=env
    )
    if not refs.strip():
        raise Refused(f"{commit} is on no branch or tag of {entry['source']}")
    run([*git, "checkout", "--quiet", "--detach", commit], cwd=into, env=env)
    root = (Path(into) / entry["path"]).resolve()
    if not root.is_relative_to(Path(into).resolve()) or not (root / "shiba.toml").is_file():
        raise Refused(f"`{entry['path']}` holds no shiba.toml")
    refuse_links(root)
    return root


def refuse_links(root):
    """A link could name a file of this machine, which packing would then copy."""
    for folder, folders, files in os.walk(root):
        for name in folders + files:
            path = Path(folder) / name
            if path.is_symlink():
                raise Refused(f"`{path.relative_to(root)}` is a symbolic link")


def check_manifest(root, name, version):
    package = tomllib.loads((root / "shiba.toml").read_text()).get("package", {})
    for key, want in (("name", name), ("version", version)):
        if package.get(key) != want:
            raise Refused(f"`{key}` is {package.get(key)!r} in shiba.toml, not {want!r}")
    for key in ("description", "license"):
        if not str(package.get(key) or "").strip():
            raise Refused(f"shiba.toml has no `{key}`")


def check_name(name, others):
    for other in others:
        if other != name and other.replace("_", "") == name.replace("_", ""):
            raise Refused(f"`{name}` is too close to the package `{other}`")


def pack(root, site, home):
    env = plain_env(SHIBA_REGISTRY=f"file://{Path(site).resolve()}", SHIBA_HOME=str(home))
    run(["shibac", "publish"], cwd=root, env=env)


def try_package(name, version, archive, work):
    """Build and test the archive as a user would get it."""
    env = plain_env(SHIBA_HOME=str(work / "home"))
    unpacked = work / "unpacked"
    with tarfile.open(archive) as tar:
        tar.extractall(unpacked, filter="data")
    run(["shibac", "check"], cwd=unpacked, env=env)
    run(["shibac", "test"], cwd=unpacked, env=env)
    user = work / "user"
    (user / "src").mkdir(parents=True)
    (user / "shiba.toml").write_text(
        f'[package]\nname = "registry_check"\nversion = "0.1.0"\n\n'
        f'[dependencies]\n{name} = {{ path = "../unpacked" }}\n'
    )
    (user / "src/main.shiba").write_text("fn main() {}\n")
    run(["shibac", "build"], cwd=user, env=env)


def changed(base):
    text = output(["git", "diff", "--name-status", "--no-renames", "-z", f"{base}...HEAD"])
    parts = text.split("\0")[:-1]
    return list(zip(parts[::2], parts[1::2]))


def check(base):
    changes = changed(base)
    versions = [(status, FILE.fullmatch(path)) for status, path in changes]
    if not any(path.startswith("packages/") for _, path in changes):
        print("no package changed")
        return
    if not all(match for _, match in versions):
        raise Refused("a package change may only touch packages/<name>/<version>.toml")
    for status, match in versions:
        path, name, version = match[0], match[1], match[2]
        print(f"== {name} {version}", flush=True)
        if status not in "AM":
            raise Refused(f"{path}: a published version cannot be removed; set `yanked = true`")
        entry = parse(Path(path).read_text())
        if status == "M":
            before = parse(output(["git", "show", f"{base}:{path}"]))
            if any(before[key] != entry[key] for key in KEYS - MUTABLE):
                raise Refused(f"{path}: only {' and '.join(sorted(MUTABLE))} may change")
            continue
        check_name(name, [held.name for held in Path("packages").iterdir() if held.is_dir()])
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            root = fetch(entry, work / "source")
            check_manifest(root, name, version)
            pack(root, work / "site", work / "home")
            try_package(name, version, work / f"site/packages/{name}/{name}-{version}.tar", work)


# ---- the jobs that may write -------------------------------------------------


def api(path, *args):
    return json.loads(output(["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}", *args]))


def owner_ids(name):
    """The GitHub ids that own `name`, or none for a new package."""
    try:
        text = output(
            ["gh", "api", "-H", "Accept: application/vnd.github.raw",
             f"repos/{os.environ['GITHUB_REPOSITORY']}/contents/owners/{name}.json?ref=site"]
        )
    except subprocess.CalledProcessError:
        return set()
    return {owner["id"] for owner in json.loads(text)}


def reviewless(pull, files, ids_of, pusher):
    """Why `pull` needs a person, or None: one version file, by its package's owner."""
    if len(files) != 1:
        return "it changes more than one file"
    match = FILE.fullmatch(files[0]["filename"])
    if not match or files[0]["status"] not in ("added", "modified"):
        return "it changes something other than a version file"
    owners = ids_of(match[1])
    if pull["user"]["id"] not in owners:
        return f"{pull['user']['login']} does not own `{match[1]}`"
    # Others may be able to push to the branch of an owner's pull request.
    fork = pull["head"]["repo"]
    if not fork or fork["owner"]["id"] != pull["user"]["id"]:
        return "its branch is not in its author's repository"
    if pusher not in owners:
        return f"the last push was not by an owner of `{match[1]}`"
    return None


def merge():
    head = os.environ["HEAD_SHA"]
    pulls = [
        pull
        for pull in api("pulls?state=open&base=main&per_page=100", "--paginate")
        if pull["head"]["sha"] == head and not pull["draft"]
    ]
    if len(pulls) != 1:
        print(f"{len(pulls)} open pull requests at {head}: nothing to merge")
        return
    number = pulls[0]["number"]
    # The files of `head`, not of the pull request, whose branch may move.
    files = api(f"compare/main...{head}")["files"]
    if why := reviewless(pulls[0], files, owner_ids, int(os.environ["PUSHER_ID"])):
        print(f"#{number} needs a review: {why}")
        return
    # `sha`: refused if the branch has moved since the checks ran.
    api(f"pulls/{number}/merge", "-X", "PUT", "-f", f"sha={head}", "-f", "merge_method=squash")
    # A merge made with the workflow's token starts no other workflow.
    run(["gh", "workflow", "run", "publish.yml", "-R", os.environ["GITHUB_REPOSITORY"]])
    print(f"merged #{number}")


def submitter(path):
    """Who added `path`: the author of its pull request, else of its commit."""
    commit = output(["git", "log", "-1", "--diff-filter=A", "--format=%H", "--", path]).strip()
    pulls = [pull for pull in api(f"commits/{commit}/pulls") if pull["merged_at"]]
    user = pulls[0]["user"] if pulls else api(f"commits/{commit}")["author"]
    if not user:
        raise Refused(f"{path}: the commit names no GitHub user")
    return {"login": user["login"], "id": user["id"]}


def user_of(login):
    user = json.loads(output(["gh", "api", f"users/{login}"]))
    return {"login": user["login"], "id": user["id"]}


def owners_of(held, first, wanted, find):
    """The owners after a change. A known name keeps its id: a name can be
    given up and taken by someone else."""
    ids = {owner["login"].lower(): owner for owner in held}
    out = [held[0] if held else first()]
    for login in wanted:
        owner = ids.get(login.lower()) or find(login)
        if all(owner["id"] != have["id"] for have in out):
            out.append(owner)
    return out


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n")


def publish_package(folder, site, work):
    name = folder.name
    files = sorted(folder.glob("*.toml"))
    index = site / f"index/{name}.json"
    held = {}
    if index.is_file():
        held = {release["version"]: release for release in json.loads(index.read_text())["versions"]}
    env = plain_env(SHIBA_REGISTRY=f"file://{site}", SHIBA_HOME=str(work / "home"))
    wanted = []
    for file in files:
        version, entry = file.stem, parse(file.read_text())
        wanted += entry["owners"]
        if version not in held:
            root = fetch(entry, work / f"{name}-{version}")
            check_manifest(root, name, version)
            pack(root, site, work / "home")
        if entry["yanked"] != held.get(version, {}).get("yanked", False):
            undo = [] if entry["yanked"] else ["--undo"]
            run(["shibac", "yank", name, version, *undo], cwd=work, env=env)
    record = site / f"owners/{name}.json"
    known = json.loads(record.read_text()) if record.is_file() else []
    first = lambda: submitter(min(files, key=added_at).as_posix())
    write_json(record, owners_of(known, first, wanted, user_of))


def added_at(file):
    when = output(["git", "log", "-1", "--diff-filter=A", "--format=%ct", "--", file.as_posix()])
    return int(when or 0)


def publish(site):
    site = Path(site).resolve()
    failed = []
    for folder in sorted(path for path in Path("packages").iterdir() if path.is_dir()):
        with tempfile.TemporaryDirectory() as temp:
            try:
                publish_package(folder, site, Path(temp))
            except (Refused, subprocess.CalledProcessError, OSError, ValueError) as why:
                print(f"error: {folder.name}: {why}")
                failed.append(folder.name)
    if failed:
        raise Refused(f"not published: {', '.join(failed)}")


def main():
    match sys.argv[1:]:
        case ["check", base]:
            check(base)
        case ["merge"]:
            merge()
        case ["publish", site]:
            publish(site)
        case _:
            sys.exit(__doc__)


if __name__ == "__main__":
    try:
        main()
    except (Refused, subprocess.CalledProcessError) as why:
        sys.exit(f"error: {why}")
