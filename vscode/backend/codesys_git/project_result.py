# -*- coding: utf-8 -*-
"""Verify a published result from its local files and recorded IDE evidence."""
from __future__ import unicode_literals

from .messages import english_message, message

import os

from .apply_io import _checked_absolute
from .apply_publish import check_application_artifacts
from .local_variable import LOCAL_PROFILE, declaration_pair, local_profile, validate_pair
from .tree_package import (PROJECT_SNAPSHOT, PROJECT_SNAPSHOT_HASH, _decode_package, _package_snapshot,
                           confined_path, decode_json, digest, read_bytes)


def _subtree(values, directory):
    prefix = directory + "/"
    return dict((path[len(prefix):], value) for path, value in values.items() if path.startswith(prefix))


def _retain_for_result(path):
    if path in ("session.json", "plan.json", "launch.json", "report.json", "stdout.log"):
        return True
    directory, _, relative = path.partition("/")
    return directory in ("input", "tree") and relative != PROJECT_SNAPSHOT


def inspect_result(path):
    root = _checked_absolute(path)
    if root.lower().endswith(".partial"):
        raise ValueError(english_message("Result refuses a partial directory: ",
                                         "Result: выбран незавершённый каталог: ") + root)
    manifest_path = confined_path(root, "completion.json")
    manifest_raw = read_bytes(manifest_path)
    manifest = decode_json(manifest_raw, manifest_path)
    manifest_hash = digest(manifest_raw)
    if (not isinstance(manifest, dict) or set(manifest) !=
            {"format", "status", "input_fingerprint", "plan_sha256", "file_hashes"} or
            manifest["format"] != "codesys-tree-application-v1" or manifest["status"] != "verified" or
            not isinstance(manifest["file_hashes"], dict) or "completion.json" in manifest["file_hashes"]):
        raise ValueError(english_message("Result has an invalid completion manifest: ",
                                         "Result: недопустимый манифест завершения: ") + root)
    expected = dict(manifest["file_hashes"])
    expected["completion.json"] = manifest_hash
    payload = {}
    actual, directories = _package_snapshot(root, payload, _retain_for_result)
    if actual != expected:
        differences = sorted(name for name in set(actual) | set(expected)
                             if actual.get(name) != expected.get(name))
        raise ValueError(english_message("Result manifest does not match files: ",
                                         "Result: файлы расходятся с манифестом: ") + ", ".join(differences))
    if "stderr.log" not in actual:
        raise ValueError(english_message("Result is missing the saved CODESYS stderr.log",
                                         "Result: отсутствует сохранённый журнал CODESYS stderr.log"))
    def load_verified_tree(tree):
        name = os.path.basename(tree)
        prefix = name + "/"
        subdirectories = set(path[len(prefix):] for path in directories if path.startswith(prefix))
        return _decode_package(tree, _subtree(actual, name), subdirectories, _subtree(payload, name))

    session_path = confined_path(root, "session.json")
    if "session.json" not in payload:
        raise ValueError(english_message("Result is missing session.json: ",
                                         "Result: в каталоге отсутствует session.json: ") + root)
    session = decode_json(payload["session.json"], session_path)
    package, prepared, report, unused_verified = check_application_artifacts(
        root, session, load_tree=load_verified_tree, verified_hashes=actual, payload=payload)
    snapshot_hash = package["project"].get(PROJECT_SNAPSHOT_HASH)
    if (manifest["input_fingerprint"] != package["fingerprint"] or
            manifest["plan_sha256"] != session["plan_hash"]):
        raise ValueError(english_message("Result manifest disagrees with the frozen input and plan",
                                         "Result: манифест расходится с зафиксированными входными данными и планом"))
    _check_recorded_evidence(root, prepared["operations"], report, actual, payload, snapshot_hash)
    changes = []
    for op in prepared["operations"]:
        fields = ["operation", "guid", "before_path", "after_path"]
        fields.extend(("part",) if op["operation"] == "edit_text" else ("before", "after"))
        changes.append(dict((field, op[field]) for field in fields))
    result = {"status": "verified_saved_result", "destination": root,
            "project": confined_path(root, "result.project"), "tree": confined_path(root, "tree"),
            "changes": changes,
            "builds": [dict(phase=item["phase"], errors=item["result"]["errors"],
                            warnings=item["result"]["warnings"]) for item in report["builds"]],
            "preservation_checks": [item["label"] for item in report["checks"]],
            "repeat_export_identical": True, "file_count": len(actual),
            "completion_sha256": manifest_hash, "codesys_started": False,
            "full_restoration_proven": False, "cryptographic_authenticity_verified": False,
            "summary": message("Verified file integrity and saved Apply evidence. Build and IDE checks come from the log. The manifest is unsigned.", "Проверена целостность файлов и сохранённые доказательства Apply. Сборки и проверки IDE взяты из журнала. Манифест не подписан."),
            "limitations": message("SP21 Patch 4 profile. Exact security IDs, user permissions, editor bookmarks, full restoration and PLC behavior remain unverified.", "Профиль SP21 Patch 4. Точные security ID, пользовательские права, закладки редактора, полное восстановление и семантика на ПЛК не подтверждены.")}
    if snapshot_hash:
        result["summary"] += message(" Restoration was checked by opening the binary .project snapshot.", " Восстановление проверено открытием бинарного снимка .project.")
        for build in result["builds"]:
            build["phase"] = {"reimported": "snapshot_restored",
                              "reimported_reopened": "snapshot_reopened"}.get(build["phase"], build["phase"])
        result["limitations"] = (message("SP21 Patch 4 profile. Compatible installed libraries and device descriptions are required. XML-only restoration and PLC behavior remain unverified.", "Профиль SP21 Patch 4. Нужны совместимые установленные библиотеки и описания устройств. Восстановление только из XML и работа на ПЛК не подтверждены."))
    if declaration_pair(prepared["operations"]):
        unused_texts, inserted = validate_pair(package, prepared["operations"])
        result["profile"] = local_profile(inserted)
        result["local_declarations"] = [dict(name=name, type=kind) for name, kind in inserted]
        if result["profile"] == LOCAL_PROFILE:
            result["summary"] += message(" Simple local declarations in PROGRAM ({0}).", " Простые локальные объявления в PROGRAM ({0}).").format(len(inserted))
    if _package_snapshot(root) != (expected, directories):
        raise ValueError(english_message("Result changed while being read: ",
                                         "Result: данные изменились во время чтения: ") + root)
    return result


def _check_recorded_evidence(root, operations, report, hashes, payload, snapshot_hash=None):
    if report.get("runtime_version") != "3.5.21.40" or report.get("full_restoration_proven") is not False:
        raise ValueError(english_message("Result has an invalid IDE version or restoration claim",
                                         "Result: недопустимая версия IDE или сведения о восстановлении"))
    imports = report.get("imports", [])
    if snapshot_hash:
        snapshot_hashes = [snapshot_hash, decode_json(payload["tree/project.json"], "tree/project.json").get(PROJECT_SNAPSHOT_HASH)]
        if not all(snapshot_hashes) or len(imports) != 2 or any(
                entry.get("result") != "opened_snapshot" or entry.get("sha256") != expected
                for entry, expected in zip(imports, snapshot_hashes)):
            raise ValueError(english_message("Result requires both completed project snapshot restores",
                                             "Result: должны быть завершены оба восстановления снимков проекта"))
    elif len(imports) != 2 or any(
            item.get("result") != "ok" or not isinstance(item.get("events"), list) or not item["events"] or any(
                event.get("kind") != "progress" or not event.get("name") or
                "error" not in event or event["error"] is not None
                for event in item["events"]) for item in imports):
        raise ValueError(english_message("Result requires both completed native imports",
                                         "Result: должны быть завершены оба импорта штатного XML"))
    labels = ["00-imported", "01-built"]
    labels.extend("operation-{0:02d}".format(i + 1) for i in range(len(operations)))
    labels.extend(("final-reopened", "roundtrip-reopened"))
    for index, (label, check) in enumerate(zip(labels, report["checks"])):
        for extension in (".export", ".json"):
            if "evidence/" + label + extension not in hashes:
                raise ValueError(english_message("Result is missing the saved capture: ",
                                                 "Result: отсутствует сохранённый файл проверки: ") + label + extension)
        phase = "restore" if not snapshot_hash and index in (0, len(labels) - 1) else "operation"
        native = check["native"]
        if native.get("phase") != phase or native.get("unexplained_differences") != []:
            raise ValueError(english_message("Result has inconsistent native guard evidence: ",
                                             "Result: расходятся данные проверки штатного XML: ") + label)
    final = hashes["tree/.native/baseline.export"]
    for name in ("final.export", "repeat.export", "final-reopened.export"):
        if hashes.get("evidence/" + name) != final:
            raise ValueError(english_message("Result final native evidence differs: ",
                                             "Result: расходятся данные итогового штатного экспорта: ") + name)
    if _subtree(hashes, "evidence/repeat") != _subtree(hashes, "tree"):
        raise ValueError(english_message("Result repeated export differs from the final tree",
                                         "Result: повторный экспорт расходится с итоговым деревом"))
    if "evidence/roundtrip.project" not in hashes:
        raise ValueError(english_message("Result is missing the roundtrip project",
                                         "Result: отсутствует проект после проверки цикла экспорта и импорта"))
