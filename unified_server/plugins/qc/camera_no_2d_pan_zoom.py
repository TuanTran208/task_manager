import maya.cmds as cmds
from plugins.providers.qc_engine import QCIssue, QCResult, QCRule

NAME = "qc.camera_no_2d_pan_zoom"
INJECT = {"qc_engine": True}

DCC_SCRIPT = '''
def check(cmds, ctx, payload):
    issues = []
    for cam in cmds.ls(type='camera'):
        if not cmds.getAttr(cam + '.renderable'):
            continue
        if cmds.getAttr(cam + '.panZoomEnabled'):
            h = cmds.getAttr(cam + '.horizontalPan')
            v = cmds.getAttr(cam + '.verticalPan')
            z = cmds.getAttr(cam + '.zoom')
            transform = cmds.listRelatives(cam, parent=True)
            transform = transform[0] if transform else cam
            if h != 0 or v != 0 or z != 1:
                issues.append({
                    "code": "2D_PAN_ZOOM_NONZERO",
                    "severity": "error",
                    "message": f"Camera '{transform}' has 2D Pan/Zoom enabled with non-zero values (Pan={h},{v}, Zoom={z})",
                    "target": transform,
                    "auto_fixable": False
                })
    passed = not any(i["severity"] == "error" for i in issues)
    return {"passed": passed, "issues": issues, "auto_fixed": 0}
'''

def apply(ctx, config):
    ctx.on_dispose(
        ctx.qc_engine.register(
            QCRule(
                name="camera_no_2d_pan_zoom",
                target="dcc",
                app_name="Maya",
                triggers=["playblast", "manual"],
                description="Detect enabled 2D pan/zoom on renderable cameras.",
                explanation="Checks all renderable Maya cameras for non-zero 2D Pan/Zoom values that could affect renders.",
                dcc_script=DCC_SCRIPT,
            )
        )
    )
