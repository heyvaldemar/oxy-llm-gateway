#!/usr/bin/env python3
"""prepare.py TAG [--repo PATH] - unpack a released version so it can be recorded.

Puts the tree of TAG into site/.release/TAG (ignored by git), writes the tag, the
commit and the version into its .oxy-release.json, and gives the stack
its own throwaway secrets with the release's own .devcontainer/stack_env.py. Then
prints the docker commands to run, one by one. Starts nothing itself.
"""
import argparse
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent
PROJECT = "oxyshow"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("tag", help="a release tag, such as v1.1.11")
    p.add_argument("--repo", default=SITE.parent, type=Path, help="the Oxy clone (default: the one this folder is in)")
    a = p.parse_args()
    if not re.fullmatch(r"v\d+\.\d+\.\d+", a.tag):
        sys.exit("a release tag looks like v1.2.3, not %r" % a.tag)

    commit = git(a.repo, "rev-parse", a.tag + "^{commit}")
    tree = SITE / ".release" / a.tag
    if not tree.exists():
        tree.mkdir(parents=True)
        with tempfile.TemporaryDirectory() as tmp:
            tar = Path(tmp) / "release.tar"
            git(a.repo, "archive", "--format=tar", "-o", str(tar), commit)
            with tarfile.open(tar) as t:
                t.extractall(tree, filter="data")
    note = {"tag": a.tag, "version": a.tag[1:], "commit": commit}
    (tree / ".oxy-release.json").write_text(json.dumps(note, indent=2) + "\n")
    subprocess.run([sys.executable, "-I", str(tree / ".devcontainer/stack_env.py"), "http://localhost:3080"], check=True)

    compose = ("docker compose -p %s --env-file %s/.devcontainer/.stack.env -f %s/docker-compose.yml "
               "-f %s/proofs/docker-compose.proofs.yml -f %s/.devcontainer/compose.codespaces.yml "
               "-f %s/recorder/compose.recorder.yml" % (PROJECT, tree, tree, tree, tree, SITE))
    print("%s is commit %s, unpacked into %s\n" % (a.tag, commit, tree))
    print("Start the stack (the first build takes a few minutes):\n  %s up -d --build --wait --wait-timeout 900\n" % compose)
    record = "run --rm recorder python -I /site/recorder/record.py"
    stand_in = "up -d --force-recreate --no-deps --wait fake-provider"
    print("Record the cases:\n  %s %s secret killed\n" % (compose, record))
    print("Give the stand-in the dashboard's usage, then take its pictures:\n  %s -f %s/recorder/compose.camera.yml %s\n  %s run --rm --no-deps camera\n"
          % (compose, SITE, stand_in, compose))
    print("Give the stand-in the large request's usage, then record the budget case:\n  %s -f %s/recorder/compose.budget.yml %s\n  %s %s budget\n"
          % (compose, SITE, stand_in, compose, record))
    print("Remove the stack and its data:\n  %s down -v" % compose)


if __name__ == "__main__":
    main()
