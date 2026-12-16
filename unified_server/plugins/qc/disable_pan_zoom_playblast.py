NAME = "qc.disable_pan_zoom_playblast"
INJECT = {"qc_engine": True}

def apply(ctx, config):
    from plugins.providers.qc_engine import QCRule

    dcc_script = '''
def check(cmds, ctx, payload):
    issues = []
    auto_fixed = 0
    all_cams = cmds.ls(type='camera')
    for cam in all_cams:
        if cmds.getAttr(cam + '.panZoomEnabled'):
            try:
                cmds.setAttr(cam + '.panZoomEnabled', False)
                auto_fixed += 1
                issues.append({
                    "code": "PANZOOM_ENABLED",
                    "severity": "warning",
                    "message": f"Camera {cam} had Pan/Zoom enabled and was disabled.",
                    "target": cam,
                    "auto_fixable": True
                })
            except Exception:
                issues.append({
                    "code": "PANZOOM_ENABLED",
                    "severity": "error",
                    "message": f"Camera {cam} has Pan/Zoom enabled and could not be disabled.",
                    "target": cam,
                    "auto_fixable": True
                })
    passed = not any(issue["severity"] == "error" for issue in issues)
    return {"passed": passed, "issues": issues, "auto_fixed": auto_fixed}
'''
    ctx.on_dispose(ctx.qc_engine.register(QCRule(
        name="disable_pan_zoom_playblast",
        target="dcc",
        app_name="Maya",
        triggers=["playblast", "manual"],
        description="Ensures 2D Pan/Zoom is disabled on all cameras before playblast.",
        dcc_script=dcc_script.strip()
    )))
