"""Makes shop.duckdb from raw/*.csv and builds the models once. Runs before the tests, and the agent never sees it."""

import shutil
import subprocess
import sys
from pathlib import Path

import duckdb

with duckdb.connect("shop.duckdb") as db:
    for path in sorted(Path("raw").glob("*.csv")):
        db.execute(f"create table {path.stem} as select * from read_csv('{path}')")

code = subprocess.run(["dbt", "build"]).returncode
for made in ("target", "logs"):  # they name the folder of this build, and the agent starts in another one
    shutil.rmtree(made, ignore_errors=True)
sys.exit(code)
