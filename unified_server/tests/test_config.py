"""Verify settings resolution — run this first to check your environment."""
import os
import sys
import json
from pathlib import Path

# Add parent to path so we can import
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Settings


def test_defaults():
    s = Settings()
    print(f"  host:              {s.host}")
    print(f"  port:              {s.port}")
    print(f"  data_dir:          {s.data_dir}")
    print(f"  prism_root:        {s.prism_root}")
    print(f"  vsrunner:          {s.vsrunner}")
    print(f"  vsrunner exists:   {s.vsrunner.is_file()}")
    print(f"  lease_min:         {s.lease_min}")
    print(f"  reaper_sec:        {s.reaper_sec}")
    print(f"  spawn_attempts_max:{s.spawn_attempts_max}")
    print()
    assert s.host == "127.0.0.1"
    assert s.port == 4100
    print("  PASS: defaults correct")


def test_env_overrides():
    os.environ["UNIFIED_TASK_SERVICE_PORT"] = "9999"
    s = Settings.load()
    print(f"  port (env override): {s.port}")
    assert s.port == 9999
    del os.environ["UNIFIED_TASK_SERVICE_PORT"]
    print("  PASS: env override works")


def test_vsrunner_detection():
    print(f"  VSRUNNER env:      {os.environ.get('VSRUNNER', '(not set)')}")
    print(f"  VSRUNNER_BAT env:  {os.environ.get('VSRUNNER_BAT', '(not set)')}")
    print(f"  VSTOOLS env:       {os.environ.get('VSTOOLS', '(not set)')}")
    print(f"  VSPROJECT env:     {os.environ.get('VSPROJECT', '(not set)')}")
    print(f"  VSMAYA env:        {os.environ.get('VSMAYA', '(not set)')}")

    s = Settings.load()
    print(f"  Resolved vsrunner: {s.vsrunner}")
    print(f"  File exists:       {s.vsrunner.is_file()}")
    if not s.vsrunner.is_file():
        print("  WARNING: VsRunner.bat not found! Spawn will fail.")
        print("  Set VSRUNNER env var or place VsRunner.bat at C:\\vsRunner.bat")


if __name__ == "__main__":
    print("=== Settings Test ===\n")
    test_defaults()
    test_env_overrides()
    test_vsrunner_detection()
    print("\nAll config tests passed.")