import os
os.environ["AION_MIGRATION_DATABASE_URL"] = "sqlite:///D:\\protofolo projectzzz\\AION\\backups\\test-migrations\\aion-test.db"

import subprocess
result = subprocess.run(
    ["alembic", "current"],
    cwd="D:\\protofolo projectzzz\\AION\\apps\\api",
    capture_output=True,
    text=True
)
print("STDOUT:", result.stdout)
print("STDERR:", result.stderr)
print("RC:", result.returncode)