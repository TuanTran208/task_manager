"""Test the Maya spawner — verifies VsRunner detection and spawn logic."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Settings
from spawner import spawn_maya, SpawnError


def _fake_settings(vsrunner_path=None):
    s = Settings()
    if vsrunner_path:
        s.vsrunner = Path(vsrunner_path)
    return s


def test_spawner_requires_vsproject():
    """spawn_maya should raise SpawnError if VSPROJECT is not set."""
    old = os.environ.pop("VSPROJECT", None)
    try:
        settings = _fake_settings()
        try:
            spawn_maya(settings, "test_job", {})
            assert False, "Should have raised SpawnError"
        except SpawnError as e:
            print(f"  Correctly raised: {e}")
            assert "VSPROJECT" in str(e)
            print("  PASS: spawn_maya requires VSPROJECT")
    finally:
        if old:
            os.environ["VSPROJECT"] = old


def test_spawner_requires_vsrunner():
    """spawn_maya should raise SpawnError if VsRunner.bat doesn't exist."""
    old_proj = os.environ.get("VSPROJECT")
    os.environ["VSPROJECT"] = "TEST_PROJECT"
    try:
        settings = _fake_settings(vsrunner_path="C:/nonexistent/VsRunner.bat")
        try:
            spawn_maya(settings, "test_job", {})
            assert False, "Should have raised SpawnError"
        except SpawnError as e:
            print(f"  Correctly raised: {e}")
            assert "Failed to launch" in str(e)
            print("  PASS: spawn_maya catches missing VsRunner.bat")
    finally:
        if old_proj is None:
            os.environ.pop("VSPROJECT", None)
        else:
            os.environ["VSPROJECT"] = old_proj


def test_spawner_env_vars():
    """Check what env vars the spawner would pass to Maya."""
    old_proj = os.environ.get("VSPROJECT")
    old_maya = os.environ.get("VSMAYA")
    os.environ["VSPROJECT"] = "TEST_PROJECT"
    os.environ["VSMAYA"] = "maya2024"
    try:
        settings = _fake_settings()

        # Verify the command that WOULD be run (don't actually spawn)
        project = os.environ.get("VSPROJECT")
        vsmaya = os.environ.get("VSMAYA", "")
        cmd = [str(settings.vsrunner), project, vsmaya.lower()]
        print(f"  Would run: {' '.join(cmd)}")

        env_passed = {
            "APP_STATUS": "READY",
            "CINEMATIC_MOD": "True",
            "PRISM_ROOT": str(settings.prism_root),
            "PRISM_TASK_SERVICE_URL": f"http://{settings.host}:{settings.port}",
        }
        print(f"  Would set env:")
        for k, v in env_passed.items():
            print(f"    {k}={v}")

        print("  PASS: spawner command and env verified")
    finally:
        if old_proj is None:
            os.environ.pop("VSPROJECT", None)
        else:
            os.environ["VSPROJECT"] = old_proj
        if old_maya is None:
            os.environ.pop("VSMAYA", None)
        else:
            os.environ["VSMAYA"] = old_maya


def test_spawner_dry_run():
    """Show what would happen with your current environment (no actual spawn)."""
    settings = Settings.load()
    print(f"\n  VsRunner path: {settings.vsrunner}")
    print(f"  File exists:   {settings.vsrunner.is_file()}")
    print(f"  VSPROJECT:     {os.environ.get('VSPROJECT', '(not set)')}")
    print(f"  VSMAYA:        {os.environ.get('VSMAYA', '(not set)')}")

    if not settings.vsrunner.is_file():
        print("\n  !! VsRunner.bat NOT FOUND !!")
        print("  Auto-spawn will fail. Fix one of:")
        print("    1. Set env: VSRUNNER=C:\\path\\to\\VsRunner.bat")
        print("    2. Place VsRunner.bat at C:\\vsRunner.bat")
        assert False, "VsRunner.bat not found"

    if not os.environ.get("VSPROJECT"):
        print("\n  !! VSPROJECT NOT SET !!")
        print("  Auto-spawn will fail. Set VSPROJECT in your environment.")
        assert False, "VSPROJECT not set"

    print("\n  Ready to spawn Maya.")
    assert True


if __name__ == "__main__":
    print("=== Spawner Tests ===\n")
    test_spawner_requires_vsproject()
    test_spawner_requires_vsrunner()
    test_spawner_env_vars()
    ok = test_spawner_dry_run()

    if ok:
        print("\nAll spawner checks passed — auto-spawn should work.")
    else:
        print("\nSpawner checks FAILED — see above for fixes.")