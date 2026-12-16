"""Playblast handler for the unified server Maya worker.

Ported from TaskService/client/handlers/playblast.py.
All file operations use maya.cmds instead of pymel for compatibility.
"""
from __future__ import print_function

import logging
import os

logger = logging.getLogger("maya_worker")

_OUTPUT_EXTENSIONS = (".mp4", ".mov", ".avi", ".jpg", ".png", ".exr")
_SOURCE_SCENE_KEY = "Source scene"


def _norm(path):
    return os.path.normcase(os.path.normpath(str(path))).replace("\\", "/")


def _source_scene(versioninfo_path):
    """The 'Source scene' value from a Prism versioninfo.yml, or None."""
    if not os.path.isfile(versioninfo_path):
        return None
    try:
        from ruamel.yaml import YAML
        with open(versioninfo_path, "r", encoding="utf-8") as f:
            data = YAML(typ="safe").load(f)
        if isinstance(data, dict):
            info = data.get("information")
            if isinstance(info, dict) and info.get(_SOURCE_SCENE_KEY):
                return str(info[_SOURCE_SCENE_KEY])
            if data.get(_SOURCE_SCENE_KEY):
                return str(data[_SOURCE_SCENE_KEY])
        return None
    except ImportError:
        pass
    with open(versioninfo_path, "r", encoding="utf-8") as f:
        for line in f:
            key, sep, value = line.strip().partition(":")
            if sep and key.strip() == _SOURCE_SCENE_KEY:
                return value.strip().strip("'\"") or None
    return None


def already_done(expected_output_dir, scenefile):
    """True if the dir holds a playblast output AND was made from scenefile."""
    try:
        if not expected_output_dir or not scenefile or not os.path.isdir(expected_output_dir):
            return False
        if not any(os.path.splitext(name)[1].lower() in _OUTPUT_EXTENSIONS
                   for name in os.listdir(expected_output_dir)):
            return False
        source = _source_scene(os.path.join(expected_output_dir, "versioninfo.yml"))
        return bool(source) and _norm(source) == _norm(scenefile)
    except Exception:
        return False


def read_qc(scenefile):
    """False if <scene>.qclog exists and contains 'Error'; True otherwise."""
    try:
        qclog = os.path.splitext(scenefile)[0] + ".qclog"
        if not os.path.exists(qclog):
            return True
        with open(qclog, "r") as f:
            return "Error" not in f.read()
    except Exception:
        return True


def _find_existing_output(expected_output_dir):
    """Return the first existing media file inside expected_output_dir, or the dir itself."""
    try:
        if not expected_output_dir or not os.path.isdir(expected_output_dir):
            return None
        for name in sorted(os.listdir(expected_output_dir)):
            if os.path.splitext(name)[1].lower() in _OUTPUT_EXTENSIONS:
                return os.path.join(expected_output_dir, name).replace("\\", "/")
        return str(expected_output_dir).replace("\\", "/")
    except Exception:
        return None


def run(payload, ctx):
    """Execute a Prism playblast for the given scene.

    `ctx` is the Prism core object (pcore). Runs on Maya's main thread.
    """
    expected = payload.get("expected_output_dir")
    force = bool(payload.get("force") or (payload.get("config") or {}).get("force"))
    if not force and already_done(expected, payload.get("scenefile")):
        existing_out = _find_existing_output(expected)
        print("[playblast] Already done -- skipping {} (existing: {})".format(
            payload.get("scenefile", ""), existing_out or expected))
        return {
            "output": existing_out,
            "qc": True,
            "skipped": True,
            "skip_reason": "Playblast already exists for this scene version (enable Force Re-Playblast to re-render)",
            "playblast_result": True,
        }

    import maya.cmds as cmds

    # Force viewport (from background_task_utils if available)
    try:
        import background_task_utils
        force_viewport = background_task_utils.force_viewport_for_playblast
    except ImportError:
        try:
            import background_task_utils_v2
            force_viewport = background_task_utils_v2.force_viewport_for_playblast
        except ImportError:
            def force_viewport():
                pass

    pcore = ctx
    scenefile = str(payload["scenefile"]).strip().strip('"').strip("'").replace("\\", "/")
    configuration = dict(payload.get("config") or {})
    configuration.pop("force", None)

    print("[playblast] Opening {} ...".format(scenefile))

    # Save current prompt state, disable prompts, open scene (all via cmds)
    old_prompt = cmds.file(q=True, prompt=True)
    cmds.file(prompt=False)
    cmds.file(scenefile, open=True, force=True)

    force_viewport()
    pcore.autoSaveDone(action=3)
    pcore.getStateManager()

    playblast_task = [x for x in pcore.sm.states
                      if x.ui.className == 'Playblast' and x.ui.state.checkState(0)]

    messages = []
    if not playblast_task:
        print("[playblast] Creating new Playblast state...")
        a = pcore.sm.createState("Playblast", parent=None)
        a.ui.loadData(configuration)
        result = a.ui.executeState(pcore.sm, useVersion='next')
        messages = list(result) if isinstance(result, (list, tuple)) else [str(result)]
        executed = [a]
    else:
        print("[playblast] Found {} existing Playblast state(s)".format(len(playblast_task)))
        [x.ui.loadData(configuration) for x in playblast_task]
        for x in playblast_task:
            r = x.ui.executeState(pcore.sm, useVersion='next')
            messages.extend(list(r) if isinstance(r, (list, tuple)) else [str(r)])
        executed = playblast_task

    playblast_result = bool(messages) and all("success" in str(m) for m in messages)
    if not playblast_result:
        cmds.file(prompt=old_prompt)
        raise RuntimeError("Playblast failed: " + "; ".join(str(m) for m in messages))

    output = None
    ui = executed[0].ui
    if hasattr(ui, "l_pathLast"):
        output = ui.l_pathLast.text()

    cmds.file(prompt=old_prompt)
    print("[playblast] Done -> {}".format(output or "(no output path)"))

    return {
        "output": output,
        "qc": read_qc(scenefile),
        "skipped": False,
        "playblast_result": playblast_result,
    }