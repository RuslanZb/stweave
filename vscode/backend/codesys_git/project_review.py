# -*- coding: utf-8 -*-
"""Read a tree draft without starting the IDE or editing the package."""
from __future__ import unicode_literals

from .messages import english_message, message

import difflib
import os

from .apply_contract import ApplyProfileError, NATIVE_TYPES, TRANSIENT_TYPES, prepare_built_plan
from .apply_io import _contains, _write_new, new_directory_path
from .local_variable import LEGACY_PROFILE, LOCAL_PROFILE, declaration_pair, local_profile, validate_pair
from .model import TEXT_PARTS
from .native_guard import _parse
from .st_edit import DECLARATION, IMPLEMENTATION, require_native_target, require_target
from .tree_package import (PROJECT_SNAPSHOT_HASH, confined_path, digest, json_bytes, load_package,
                           package_matches, read_bytes, text_bytes, text_type)
from .tree_plan import build_plan


def _lines(text):
    lines = text.split("\n")
    return [line + "\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])


class BaselineTextError(ValueError):
    pass


def _baseline_implementation(key, package, entries, records):
    entry = entries.get(key)
    if entry is None:
        raise BaselineTextError(english_message("Native baseline is missing object ",
                                                "В исходном штатном XML отсутствует объект ") + key)
    hashes = package["base_objects"][key]["text_hashes"]
    original = {}
    for part, path in (("implementation", IMPLEMENTATION), ("declaration", DECLARATION)):
        if part not in hashes:
            continue
        fields = entry.findall(path)
        if len(fields) != 1 or len(fields[0]):
            raise BaselineTextError(english_message("Native baseline {0} is missing or malformed for {1}",
                                                    "В исходном штатном XML отсутствует или повреждён раздел {0} объекта {1}").format(part, key))
        raw = text_bytes(fields[0].text or "")
        if digest(raw) != hashes[part]:
            raise BaselineTextError(english_message("Native baseline {0} hash differs for {1}",
                                                    "В исходном штатном XML расходится хеш раздела {0} объекта {1}").format(part, key))
        original[part] = raw.decode("utf-8")
    require_target(package["objects"][key], package["texts"], package["objects"])
    require_native_target(entry, records[key], entries, records)
    return original["implementation"]


def _document_diff(operation, before, package):
    key = operation["guid"]
    part = operation["part"]
    after = text_bytes(package["texts"][key][part]).decode("utf-8")
    return unified_diff(before, after, "a/" + operation["before_path"] + "/" + part + ".st",
                        "b/" + operation["after_path"] + "/" + part + ".st")


def unified_diff(before, after, before_path, after_path):
    lines = difflib.unified_diff(_lines(before), _lines(after), before_path, after_path)
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                   for line in lines)


def review(package_path, output):
    return review_package(load_package(package_path), output)


def review_package(package, output):
    destination = new_directory_path(output)
    if _contains(package["root"], destination) or _contains(destination, package["root"]):
        raise ValueError(english_message("Review destination must be outside the package: ",
                                         "Каталог результата Review должен находиться вне пакета: ") + destination)
    paths = dict((name, confined_path(destination, name))
                 for name in ("plan.json", "review.json", "review.txt"))
    plan = build_plan(package)
    blocking_issues = any(issue["severity"] == "blocking" for issue in plan["issues"])
    no_changes = plan["status"] == "no_changes" and not plan["operations"] and not blocking_issues
    findings = []
    apply_limitations = []
    try:
        prepare_built_plan(package, plan)
    except ApplyProfileError as error:
        apply_limitations = error.limitations
    except ValueError as error:
        findings.append(text_type(error))
    if not findings and (blocking_issues or (not no_changes and
                        (plan["status"] != "review_required" or not plan["operations"]))):
        findings.append(message("The plan has blockers or its status is inconsistent with its operations.", "План содержит блокировки или его статус расходится с операциями."))
    local_baseline = None
    if not findings and not apply_limitations and declaration_pair(plan["operations"]):
        local_baseline, inserted = validate_pair(package, plan["operations"])

    st_targets = sorted(key for key, parts in package["texts"].items() if "implementation" in parts)
    entries, records, baseline_error = {}, {}, None
    if st_targets:
        native = read_bytes(confined_path(package["root"], ".native/baseline.export"))
        if digest(native) != package["project"]["baseline_sha256"]:
            raise ValueError(english_message("Review baseline changed while reading",
                                             "Исходный экспорт изменился во время чтения для Review"))
        try:
            unused_root, records, entries, unused_views = _parse(native)
        except ValueError as error:
            baseline_error = text_type(error)
            findings.append(baseline_error)
    before, unavailable = {}, {}
    for key in st_targets:
        try:
            if baseline_error is not None:
                raise ValueError(baseline_error)
            before[key] = _baseline_implementation(key, package, entries, records)
        except BaselineTextError as error:
            unavailable[key] = text_type(error)
            findings.append("{0}: {1}".format(package["paths"][key], unavailable[key]))
        except (ValueError, KeyError) as error:
            unavailable[key] = text_type(error)
    operations = []
    for op in plan["operations"]:
        key = op["guid"]
        item = dict((field, value) for field, value in op.items() if field != "after_text")
        item["name"] = package["objects"][key]["name"]
        if op["operation"] == "edit_text":
            if local_baseline is not None:
                item["diff"] = _document_diff(op, local_baseline[op["part"]], package)
            elif op["part"] != "implementation":
                item["diff_unavailable"] = message("Declaration edit outside the Apply profile", "Изменение объявления вне профиля Apply")
            else:
                if key in unavailable:
                    item["diff_unavailable"] = unavailable[key]
                    finding = "{0}: {1}".format(item["after_path"], unavailable[key])
                    if finding not in findings:
                        findings.append(finding)
                else:
                    item["diff"] = _document_diff(op, before[key], package)
        operations.append(item)

    inventory = []
    use_snapshot = PROJECT_SNAPSHOT_HASH in package["project"]
    for key, obj in sorted(package["objects"].items()):
        item = dict(obj, path=package["paths"][key])
        item["known_profile_type"] = obj["type_guid"] in TEXT_PARTS or obj["type_guid"] in NATIVE_TYPES
        if use_snapshot and obj["storage"] == "native_only" and not item["known_profile_type"]:
            item["preserved_in_snapshot"] = True
        item["implementation_candidate"] = key in before
        if key in unavailable:
            item["implementation_unavailable"] = unavailable[key]
        inventory.append(item)
    unserialized = [dict(obj, known_profile_type=obj["type_guid"] in TRANSIENT_TYPES)
                    for obj in package["inventory"]["unserialized_objects"]]
    status = ("blocked" if findings or (apply_limitations and not no_changes)
              else ("no_changes" if no_changes else "offline_review_passed"))
    result = {"status": status, "input_fingerprint": package["fingerprint"],
              "plan_status": plan["status"], "operations": operations,
              "path_changes": plan["path_changes"], "issues": plan["issues"], "findings": findings,
              "apply_limitations": apply_limitations,
              "objects": inventory, "unserialized_objects": unserialized,
              "codesys_started": False, "full_restoration_proven": False}
    if use_snapshot:
        result["project_snapshot"] = True
    if local_baseline is not None:
        result["profile"] = local_profile(inserted)
        if result["profile"] == LOCAL_PROFILE:
            result["local_declarations"] = [dict(name=name, type=kind) for name, kind in inserted]
    text = _review_text(result)
    if not package_matches(package["root"], package["file_hashes"]):
        raise ValueError(english_message("Review input changed while reading",
                                         "Входные данные Review изменились во время чтения"))
    os.mkdir(destination)
    _write_new(paths["plan.json"], json_bytes(plan))
    _write_new(paths["review.txt"], text.encode("utf-8"))
    _write_new(paths["review.json"], json_bytes(result))
    return {"status": status, "plan": paths["plan.json"], "report": paths["review.txt"],
            "details": paths["review.json"], "operations": len(operations)}


def _issue_text(issue):
    # The plan keeps stable codes, object identifiers and the original diagnostic.
    code = issue["code"]
    original = issue["message"]
    explanations = {
        "case_or_normalization_only_rename": "Переименование меняет только регистр или нормализацию Unicode. Такая операция не поддерживается.",
        "folder_outside_application": "Переименовать можно только папку внутри Application.",
        "references_not_checked": "Для переименования объекта кода требуется проверить ссылки и обновить объявления. Замены не выполнялись.",
        "unsupported_rename_type": "Переименование этого типа объекта штатного XML не поддерживается.",
        "unsupported_move_type": "Перемещать можно обычные папки и текстовые POU, DUT и GVL. Вложенные элементы должны сохранить владельца.",
        "unsupported_move_parent": "Выберите обычную папку или её Application как место назначения.",
        "cross_application_move": "Перемещать объекты можно только в пределах одного Application.",
        "unsupported_moved_descendant": "В поддереве есть объект штатного XML, перенос которого не проверен.",
        "inherited_properties_not_checked": "Перед применением проверьте в CODESYS участие объекта в сборке и его унаследованные свойства.",
    }
    if code in ("symbol_collision", "sibling_name_collision"):
        translated = "В этой области CODESYS имя совпадает с именами объектов: " + original.rsplit(": ", 1)[-1]
    elif code == "occupied_source_name":
        translated = ("В исходном дереве имя было занято. Обмен именами и цепочки переименований не поддерживаются: " +
                      original.rsplit(": ", 1)[-1])
    elif code == "unresolved_conflict_marker":
        location, _, description = original.rpartition(", line ")
        line, _, reason = description.partition(": ")
        if location and line.isdigit() and reason == "unresolved merge conflict marker":
            translated = "{0}, строка {1}: остался маркер конфликта слияния".format(location, line)
        else:
            translated = original
    else:
        translated = explanations.get(code, original)
    return english_message(original, translated)


def _review_text(result):
    outcomes = {"blocked": message("Review is blocked. See plan.json for diagnostics.", "Есть блокировки. plan.json сохранён для диагностики."),
                "offline_review_passed": message("Changes passed the preliminary checks.", "Предварительные проверки правок пройдены."),
                "no_changes": message("No changes. Apply requires edits.", "Изменений нет. Apply недоступен без правок.")}
    lines = ["Review", outcomes[result["status"]],
             message("Input SHA-256 — ", "SHA-256 входа — ") + result["input_fingerprint"],
             message("Builds, import, permissions and restoration require verification in CODESYS.", "Сборки, импорт, права и восстановление требуют проверки в CODESYS."), ""]
    if result.get("project_snapshot"):
        lines.append(message("Apply opens a copy of the binary .project snapshot. Only ST implementation edits are supported.", "Apply открывает копию бинарного снимка .project. Допустимы только правки реализаций на ST."))
    if result.get("profile") == LEGACY_PROFILE:
        lines.append(message("Passed the profile for adding one local DINT to a PROGRAM with an implementation edit.", "Пройдена проверка добавления одной локальной переменной DINT в PROGRAM с правкой реализации."))
    elif result.get("profile") == LOCAL_PROFILE:
        lines.append(message("Passed the profile for simple local declarations in a PROGRAM with an implementation edit.", "Пройдена проверка простых локальных объявлений в PROGRAM с правкой реализации."))
    for issue in result["issues"]:
        severity = (message("Blocker", "Блокировка") if issue["severity"] == "blocking"
                    else message("Review required", "Требуется проверка"))
        lines.append("{0} [{1}, {2}] — {3}".format(severity, issue["code"], issue["guid"], _issue_text(issue)))
    for finding in result["findings"]:
        lines.append(message("Blocker — ", "Блокировка — ") + finding)
    for limitation in result["apply_limitations"]:
        lines.append(message("Apply limitation — ", "Ограничение Apply — ") + limitation)
    operations = {"edit_text": message("Edit text", "Изменение текста"),
                  "move": message("Move", "Перемещение"), "rename": message("Rename", "Переименование")}
    for op in result["operations"]:
        lines.extend(["", "{0} {1} [{2}]".format(operations[op["operation"]], op["name"], op["guid"]),
                      "  {before_path} -> {after_path}".format(**op)])
        if "diff" in op:
            lines.append(op["diff"].rstrip("\n"))
        if "diff_unavailable" in op:
            lines.append(message("  Diff unavailable — ", "  Diff недоступен — ") + op["diff_unavailable"])
    lines.extend(["", message("Objects in native XML. Implementation eligibility is preliminary and checked for each object.", "Объекты в штатном XML. Возможность изменения реализации предварительно проверяется для каждого объекта.")])
    storage_labels = {"native_only": message("Native XML", "Штатный XML"),
                      "native_plus_text": message("Native XML and text", "Штатный XML и текст")}
    for obj in result["objects"]:
        implementation = (message("implementation passed structure and baseline checks", "реализация прошла проверку структуры и исходного текста") if obj["implementation_candidate"]
                          else obj.get("implementation_unavailable"))
        profile_note = ""
        if obj.get("preserved_in_snapshot"):
            profile_note = message(" (preservation checked in the snapshot)", " (проверка сохранности в снимке)")
        elif not obj["known_profile_type"]:
            profile_note = message(" (type outside the profile)", " (тип вне профиля)")
        lines.append("  {display_storage} {path} [{type_guid}]{unknown}{implementation}".format(
            display_storage=storage_labels.get(obj["storage"], obj["storage"]), unknown=profile_note,
            implementation=" — " + implementation if implementation else "", **obj))
    lines.append(message("API objects absent from native XML", "Объекты API, отсутствующие в штатном XML"))
    for obj in result["unserialized_objects"]:
        lines.append(message("  {name} [{type_guid}], parent {parent_guid}{unknown}", "  {name} [{type_guid}], родитель {parent_guid}{unknown}").format(
            unknown="" if obj["known_profile_type"] else message(" (type outside the profile)", " (тип вне профиля)"), **obj))
    return "\n".join(lines) + "\n"
