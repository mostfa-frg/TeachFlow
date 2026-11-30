"""Run offline tests and compare a freshly migrated SQLite schema to the models."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as directory:
    env = dict(os.environ, DATABASE_URL="sqlite:///" + (Path(directory)/"verify.db").as_posix(),
               TEACHFLOW_DATA_DIR=directory)
    for cwd, args in [(root, [sys.executable, "-m", "pytest", "-q"]),
                      (root, ["node", "--test", *map(str, sorted((root/"frontend/tests").glob("*.cjs")))]),
                      (root/"backend", [sys.executable, "-m", "alembic", "upgrade", "head"]),
                      (root/"backend", [sys.executable, "-m", "alembic", "check"])]:
        subprocess.run(args, cwd=cwd, env=env, check=True)
