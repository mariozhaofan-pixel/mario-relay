"""Fetch and apply only a clean fast-forward from the canonical public main branch."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
REMOTE = "https://github.com/mariozhaofan-pixel/mario-relay.git"


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, check=True,
                          stdout=subprocess.PIPE, text=True, encoding="utf8").stdout.strip()


def main():
    if Path(git("rev-parse","--show-toplevel")).resolve() != ROOT:
        raise SystemExit("Use a dedicated clone of this repository.")
    if git("branch","--show-current") != "main" or git("status","--porcelain"):
        raise SystemExit("Use a clean main branch. Local changes were left untouched.")
    if git("remote","get-url","origin") != REMOTE:
        raise SystemExit("The origin must match the documented HTTPS clone URL.")
    git("fetch","--no-tags","origin","main")
    target=git("rev-parse","--verify","FETCH_HEAD^{commit}")
    if git("rev-parse","HEAD")==target:
        print("Already up to date.")
        return
    git("merge-base","--is-ancestor","HEAD",target)
    print(git("diff","--stat","HEAD",target))
    if input("Stop the console and review changes. Apply "+target+"? [y/N] ").lower()!="y":
        raise SystemExit("No changes applied.")
    if git("status","--porcelain") or git("branch","--show-current")!="main":
        raise SystemExit("Working tree changed. No update applied.")
    git("merge","--ff-only",target)
    print("Current commit",git("rev-parse","HEAD"))


if __name__=="__main__":
    main()
