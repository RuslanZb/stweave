"""Parent-process checks after CODESYS exits, before directory publication."""
import os

from .apply_contract import prepare_application
from .apply_io import publish_application
from .local_variable import LEGACY_PROFILE, declaration_pair, local_profile, validate_pair
from .tree_package import (PROJECT_SNAPSHOT_HASH, confined_path, decode_json, digest, json_bytes,
                           load_package, read_bytes, read_json)
from .tree_plan import build_plan


def publish_verified_session(session_path):
    session = read_json(session_path)
    stage = session["staging"]
    if os.path.normcase(os.path.abspath(session_path)) != os.path.normcase(confined_path(stage, "session.json")):
        raise ValueError("Publish session must be staging/session.json")
    package, prepared, report, verified = check_application_artifacts(stage, session)
    operations = prepared['operations']
    status = 'verified_structural_application'
    if declaration_pair(operations):
        unused_texts, inserted = validate_pair(package, operations)
        status = ('verified_st_local_dint_application' if local_profile(inserted) == LEGACY_PROFILE
                  else 'verified_st_local_declarations_application')
    elif any(op['operation'] == 'edit_text' for op in operations):
        status = 'verified_st_implementation_application'
    outcome = publish_application(session, sorted(verified) + ["report.json", "launch.json", "stdout.log", "stderr.log"],
                                  verified_files=verified)
    return {"status": status, "destination": outcome["destination"],
            "files": len(outcome["files"]), "completion_sha256": outcome["completion_sha256"],
            "full_restoration_proven": False}


def check_application_artifacts(stage, session, load_tree=load_package, verified_hashes=None, payload=None):
    """Check frozen input, the recorded IDE run and the desired output."""
    package = load_tree(confined_path(stage, "input"))
    def artifact(name):
        if payload is not None:
            if name not in payload:
                raise ValueError("Result is missing " + name)
            return payload[name]
        return read_bytes(confined_path(stage, name))

    plan_raw = artifact("plan.json")
    plan = decode_json(plan_raw, "plan.json")
    prepared = prepare_application(package, plan)
    if (package["file_hashes"] != session.get("source_file_hashes") or
            digest(plan_raw) != session.get("plan_hash") or
            json_bytes(plan) != json_bytes(session.get("plan")) or
            json_bytes(prepared) != json_bytes(session.get("prepared"))):
        raise ValueError("Frozen input and plan do not match the Apply session")
    launch = decode_json(artifact("launch.json"), "launch.json")
    if launch.get("status") != "process_finished" or type(launch.get("exit_code")) is not int or launch["exit_code"] != 0:
        raise ValueError("Publish requires a successfully exited CODESYS process")
    if launch.get("profile") != "CODESYS V3.5 SP21 Patch 4" or launch.get("version") != "3.5.21.40":
        raise ValueError("Publish requires the checked CODESYS version/profile")
    if b"CODESYS_TREE_APPLY_FINISHED" not in artifact("stdout.log"):
        raise ValueError("Publish requires the CODESYS completion marker")
    report = decode_json(artifact("report.json"), "report.json")
    if (report.get("format") != "codesys-tree-apply-report-v1" or
            report.get("status") != "verified_pending_publication" or
            report.get("input_fingerprint") != package["fingerprint"] or
            report.get("plan_sha256") != session["plan_hash"] or
            json_bytes(report.get("operations")) != json_bytes(prepared["operations"])):
        raise ValueError("Publish report does not match the verified plan/session")
    phases = ["baseline", "after_operations", "reopened", "reimported", "reimported_reopened"]
    builds = report.get("builds", [])
    if [item.get("phase") for item in builds] != phases or any(
            type(item.get("result", {}).get(field)) is not int or item["result"][field] != 0
            for item in builds for field in ("errors", "warnings")):
        raise ValueError("Publish requires all five clean offline builds")
    final_check = ("final project snapshot restore" if PROJECT_SNAPSHOT_HASH in package["project"]
                   else "final tree reimport")
    labels = ["baseline restore", "baseline build"] + ["operation-{0:02d}".format(i + 1) for i in range(len(prepared["operations"]))] + ["build save reopen", final_check]
    checks = report.get("checks", [])
    if [item.get("label") for item in checks] != labels or any(item.get("native", {}).get("accepted") is not True for item in checks):
        raise ValueError("Publish requires every native preservation check")
    if report.get("repeat_export_identical") is not True:
        raise ValueError("Publish requires byte-repeatable final exports")
    final_tree = load_tree(confined_path(stage, "tree"))
    if build_plan(final_tree)["status"] != "no_changes":
        raise ValueError("Publish result is not a fresh baseline tree")
    if json_bytes(final_tree["objects"]) != json_bytes(package["objects"]) or json_bytes(final_tree["texts"]) != json_bytes(package["texts"]) or json_bytes(final_tree["task_calls"]) != json_bytes(package["task_calls"]):
        raise ValueError("Publish result tree differs from the desired project")
    project_hash = (digest(read_bytes(confined_path(stage, "result.project"))) if verified_hashes is None
                    else verified_hashes.get("result.project"))
    verified = {"result.project": project_hash}
    baseline_snapshot = package["project"].get(PROJECT_SNAPSHOT_HASH)
    final_snapshot = final_tree["project"].get(PROJECT_SNAPSHOT_HASH)
    if (bool(baseline_snapshot) != bool(final_snapshot)
            or final_snapshot and final_snapshot != verified["result.project"]):
        raise ValueError("Publish result project does not match the tree snapshot")
    verified.update(dict(("tree/" + key, value) for key, value in final_tree["file_hashes"].items()))
    if json_bytes(verified) != json_bytes(report.get("verified_files")):
        raise ValueError("Publish output changed after IDE validation")
    return package, prepared, report, verified
