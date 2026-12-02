"""Entry point for run_all.sh: puts the running factory's src folder on sys.path.

run_all.sh starts Python with -I and an allow-listed environment, so no PYTHON* variable,
user site folder, script folder or working folder is on sys.path. The factory's source
goes first: a package of the same name elsewhere must not stand in for the policy code.
"""

import sys
from pathlib import Path

if not sys.flags.isolated:
    sys.exit("gate_main.py: start the gates with tools/gates/run_all.sh")

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

try:
    from grithstow.gates.cli import main
except ImportError:
    print("run_all.sh: this python cannot import what the gates need", file=sys.stderr)
    sys.exit(2)

sys.exit(main())
