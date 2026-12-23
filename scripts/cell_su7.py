#!/usr/bin/env python3
"""Run the bundled cell_su7 component with the project's isolated runtime."""

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / 'integrations/cell_su7'
SCRIPTS = COMPONENT / 'plugins/cell_su7/skills/cell_su7/scripts'


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {'-h', '--help'}:
        print('Usage: python scripts/cell_su7.py doctor|draw [component arguments]')
        print('Setup: see docs/cell-su7.md. Runtime: .local/cell-su7/venv')
        return 0
    action = args.pop(0)
    if action not in {'doctor', 'draw'}:
        print('Expected doctor or draw', file=sys.stderr)
        return 2
    python = ROOT / '.local/cell-su7/venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if not python.is_file():
        print('cell_su7 runtime is missing; follow docs/cell-su7.md', file=sys.stderr)
        return 2
    entry = COMPONENT / 'doctor.py' if action == 'doctor' else SCRIPTS / 'run_cell_su7.py'
    # Keep the caller's directory so relative image/output paths retain their meaning.
    return subprocess.run([str(python), str(entry), *args], check=False).returncode


if __name__ == '__main__':
    raise SystemExit(main())
