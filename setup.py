"""Number each commit, so that a normal upgrade from GitHub fetches new code.

pip keeps the installed copy when the version has not changed. The last part
of the version is therefore the number of commits, followed by the commit.
Without the full history (an archive, a shallow clone) it stays the one in
`reqkb/__init__.py`. A source package built from a checkout keeps the version
it was built with. PyPI does not accept the commit part, so
.github/workflows/publish.yml sets REQKB_RELEASE=1 to leave it out.
"""
import os
import subprocess
import sys
from email import message_from_string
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
    packaged = HERE / "PKG-INFO"  # only in a source package
    if packaged.exists():
        return message_from_string(packaged.read_text(encoding="utf-8"))["Version"]
    # Only our own repository: not one that a copy of the sources lies in.
    if not (HERE / ".git").exists():
        return base
    try:
        if _git("rev-parse", "--is-shallow-repository") != "false":
            return base
        count, commit = _git("rev-list", "--count", "HEAD"), _git("rev-parse", "--short=7", "HEAD")
    except (OSError, subprocess.CalledProcessError):
        return base
    version = f"{base.rpartition('.')[0]}.{count}"
    return version if os.environ.get("REQKB_RELEASE") == "1" else f"{version}+g{commit}"


VERSION = numbered(__version__)


class Build(build_py):
    """Tell the installed copy its version."""

    def run(self):
        super().run()
        if not getattr(self, "editable_mode", False):
            target = Path(self.build_lib, "reqkb", "_version.py")
            target.write_text(f'__version__ = "{VERSION}"\n', encoding="utf-8")


setup(version=VERSION, cmdclass={"build_py": Build})
