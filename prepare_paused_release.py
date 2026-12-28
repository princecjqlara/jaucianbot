"""Prepare an isolated, scheduler-free Jaucian source tree for Vercel."""

import json
from pathlib import Path
import shutil
import sys


def prepare(destination: Path) -> None:
    root = Path(__file__).resolve().parent
    destination = destination.resolve()
    if destination.is_relative_to(root) or destination.exists():
        raise ValueError("Choose a new directory outside the manager checkout")
    link = json.loads((root / ".vercel/project.json").read_text(encoding="utf-8"))
    if link.get("projectName") != "veo-jaucian2" or not link.get("projectId") or not link.get("orgId"):
        raise ValueError("Expected a linked veo-jaucian2 project")
    scheduled = json.loads((root / "vercel.scheduled.json").read_text(encoding="utf-8"))
    paused = json.loads((root / "vercel.paused.json").read_text(encoding="utf-8"))
    if json.loads((root / "vercel.json").read_text(encoding="utf-8")) != paused:
        raise ValueError("Git deployments must match the paused release")
    if paused != {**scheduled, "crons": []} or paused["buildCommand"] != "uv run --frozen python validate_project.py":
        raise ValueError("Unexpected paused configuration")
    files = [root / name for name in (".python-version", "pyproject.toml", "uv.lock", "vercel.paused.json")]
    for folder in (root, root / "tests", root / "api"):
        files.extend(path for path in folder.glob("*.py") if path.name != "prepare_paused_release.py")
    destination.mkdir(parents=True)
    for source in files:
        if source.is_symlink() or not source.resolve().is_relative_to(root):
            raise ValueError("Unexpected source link")
        target = destination / source.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    shutil.copyfile(root / "vercel.scheduled.json", destination / "vercel.scheduled.json")
    shutil.copyfile(root / "vercel.paused.json", destination / "vercel.json")
    (destination / ".vercel").mkdir()
    (destination / ".vercel/project.json").write_text(json.dumps({
        k: link[k] for k in ("projectId", "orgId", "projectName")
    }), encoding="utf-8")
    (destination / ".vercelignore").write_text(
        ".vercel/\n.venv/\n__pycache__/\n*.pyc\n.env*\n.test-tmp/\n*.log\n", encoding="utf-8")
    print(f"Prepared {len(files)} files plus deployment configuration. No scheduled jobs.")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]))
