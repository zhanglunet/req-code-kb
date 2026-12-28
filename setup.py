"""Number each commit, so that a normal upgrade from GitHub fetches new code.

pip keeps the installed copy when the version has not changed. The last part
of the version is therefore the number of commits, followed by the commit.
Without the full history (an archive, a shallow clone) it stays the one in
`reqkb/__init__.py`.
"""
import subprocess
import sys
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from reqkb import __version__  # noqa: E402


def _git(*args):
    return subprocess.run(["git", "-C", str(HERE), *args], check=True, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.strip()


def numbered(base):
    # Only our own repository: not one that a copy of the sources lies in.
    if not (HERE / ".git").exists():
        return base
    try:
        if _git("rev-parse", "--is-shallow-repository") != "false":
            return base
        count, commit = _git("rev-list", "--count", "HEAD"), _git("rev-parse", "--short=7", "HEAD")
    except (OSError, subprocess.CalledProcessError):
        return base
    return f"{base.rpartition('.')[0]}.{count}+g{commit}"


VERSION = numbered(__version__)


class Build(build_py):
    """Tell the installed copy its version."""

    def run(self):
        super().run()
        if not getattr(self, "editable_mode", False):
            target = Path(self.build_lib, "reqkb", "_version.py")
            target.write_text(f'__version__ = "{VERSION}"\n', encoding="utf-8")


setup(version=VERSION, cmdclass={"build_py": Build})
