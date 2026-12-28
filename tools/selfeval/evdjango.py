"""manage.py test, traced."""
import os
import runpy
import sys

sys.path.insert(0, os.getcwd())
import evtrace  # noqa: F401  starts tracing

sys.argv = ["manage.py", *sys.argv[1:]]
runpy.run_path("manage.py", run_name="__main__")
