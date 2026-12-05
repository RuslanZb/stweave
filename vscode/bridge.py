# -*- coding: utf-8 -*-
"""VS Code adapter over the unchanged 0.4.0 backend."""
from __future__ import unicode_literals

from codesys_git.messages import language, message

import json
import os
import re
import uuid
import xml.etree.ElementTree as ET

from codesys_git.apply_contract import DEVICE
from codesys_git.apply_io import _checked_absolute, _contains, _write_new
from codesys_git.desktop_state import DesktopState, _reference
from codesys_git.export_compare import _native_changes, _object_changes, compare_exports, load_export
from codesys_git.ide_worker import VERSION, run_worker
from codesys_git.ide_workflow import ReviewedDraft, copy_for_inspection, new_output
from codesys_git.model import APPLICATION, DUT, FOLDER, GVL, POU, TASK
from codesys_git.native_guard import ENTRY_PATH
from codesys_git.project_result import inspect_result
from codesys_git.tree_package import PROJECT_SNAPSHOT, confined_path, digest, load_package, read_bytes, read_json
from ethercat_merge import hardware_candidates, prove_hardware, require_independent_st
from merge_proof import prove


KINDS = {
    APPLICATION: "Application", DUT: "DUT", FOLDER: "Folder", GVL: "GVL",
    DEVICE: "Device", TASK: "Task",
    "40b404f9-e5dc-42c6-907f-c89f4a517386": "PLC Logic",
    "adb5cb65-8e1d-4a00-b70a-375ea27582f3": "Library Manager",
    "ae1de277-a207-4a28-9efb-456c06bd52f3": "Task Configuration",
}


def outside_artifacts(path):
    current = path
    while True:
        if any(os.path.isfile(os.path.join(current, name)) for name in
               ("project.json", "completion.json", "export.json", "session.json", "plan.json")):
            raise ValueError(message("Choose a path outside the tree, export, Review and result directories: ", "Выберите путь вне дерева, экспорта, Review или результата: ") + current)
        parent = os.path.dirname(current)
        if parent == current:
            return
        current = parent


def part_files(package, key):
    return {part: package["paths"][key] + "/" + part + ".st"
            for part in sorted(package["texts"][key])}


def describe(package):
    raw = read_bytes(confined_path(package["root"], ".native/baseline.export"))
    if digest(raw) != package["project"]["baseline_sha256"]:
        raise ValueError(message("Native XML changed while it was being read.", "Native XML изменился во время чтения."))
    order = [entry.find("Single[@Name='MetaObject']/Single[@Name='Guid']").text
             for entry in ET.fromstring(raw).findall(ENTRY_PATH)]
    nodes = []
    for key in order:
        node = package["objects"][key]
        files = part_files(package, key)
        kind = KINDS.get(node["type_guid"], message("Object", "Объект"))
        if node["type_guid"] == POU:
            header = package["texts"][key].get("declaration", "").lstrip()
            match = re.match(r"^(PROGRAM|FUNCTION_BLOCK|FUNCTION)\b", header, re.I)
            kind = match.group(1).upper() if match else "POU"
        nodes.append(dict(node, kind=kind, files=files,
                          file_hashes={part: package["file_hashes"][relative]
                                       for part, relative in files.items()},
                          task_calls=package["task_calls"].get(key)))
    return dict(_reference(package), objects=nodes,
                unserialized=package["inventory"]["unserialized_objects"])


def structured_comparison(old, new, text):
    matched, _ = _native_changes(old["native_xml"], new["native_xml"],
                                 set(old["objects"]) & set(new["objects"]))
    entries = []
    for key in sorted(set(old["objects"]) | set(new["objects"]),
                      key=lambda key: (new["paths"].get(key, old["paths"].get(key)), key)):
        notes = _object_changes(old, new, key, key in matched)
        if not notes:
            continue
        before, after = old["texts"].get(key, {}), new["texts"].get(key, {})
        parts = []
        for part in sorted(set(before) | set(after)):
            if before.get(part) != after.get(part):
                parts.append(dict(part=part, before=part in before, after=part in after))
        entries.append(dict(guid=key, path=new["paths"].get(key, old["paths"].get(key)),
                            notes=notes, parts=parts))
    # Validate exactly the report format used by existing workspaces. Render
    # again from the export data so translations never touch ST or user paths.
    with language(None):
        canonical = compare_exports(old, new)["text"]
    if canonical != text:
        raise ValueError(message("The saved diff does not match the exports.", "Сохранённый diff расходится с экспортами."))
    report = compare_exports(old, new)
    return dict(changed=report["changed"], objects=entries, text=report["text"])


class ComparisonState(DesktopState):
    def select_base(self, tree, displayed):
        def update(state):
            if state != displayed:
                raise ValueError(message("The comparison changed. Refresh the panel.", "Состояние сравнения изменилось. Обновите панель."))
            state.update(base=_reference(load_export(tree)), candidate=None, report=None)
            self._publish(state)
        self._locked(update)

    def snapshot(self):
        state, report = self.view()
        old, new = [load_export(ref["tree"], ref["fingerprint"]) if ref else None
                    for ref in (state["base"], state["candidate"])]
        return dict(state=state, base=describe(old) if old else None,
                    candidate=describe(new) if new else None,
                    diff=structured_comparison(old, new, report) if new else None)


def copy_draft(package, destination):
    stage = new_output(destination + ".partial", package["root"])
    os.mkdir(stage)
    for relative, expected in sorted(package["file_hashes"].items()):
        source = confined_path(package["root"], relative)
        target = confined_path(stage, relative)
        raw = read_bytes(source)
        if digest(raw) != expected:
            raise ValueError(message("The export changed while it was being copied: ", "Экспорт изменился во время копирования: ") + source)
        parent = os.path.dirname(target)
        if not os.path.isdir(parent):
            os.makedirs(parent)
        _write_new(target, raw)
    if load_export(stage)["fingerprint"] != package["fingerprint"]:
        raise ValueError(message("The draft copy differs from the export.", "Копия черновика отличается от экспорта."))
    os.rename(stage, destination)
    return describe(load_package(destination))


def checked_draft_path(store, tree, release):
    tree = _checked_absolute(tree)
    state = store.read()
    for ref in (state["base"], state["candidate"]):
        if ref and (_contains(ref["tree"], tree) or _contains(tree, ref["tree"])):
            raise ValueError(message("Editing requires a separate copy of the tree: ", "Для редактирования нужна отдельная копия дерева: ") + tree)
    if _contains(release, tree) or _contains(tree, release):
        raise ValueError(message("The draft overlaps the installation: ", "Черновик пересекается с поставкой: ") + tree)
    outside_artifacts(os.path.dirname(tree))
    return tree


def load_draft(store, tree, release):
    return load_package(checked_draft_path(store, tree, release))


def reviewed_draft(receipt):
    draft = ReviewedDraft.__new__(ReviewedDraft)
    draft.package = _checked_absolute(receipt["package"])
    draft.plan = _checked_absolute(receipt["plan"])
    draft.status = receipt["status"]
    draft.fingerprint = receipt["fingerprint"]
    draft.plan_hash = receipt["plan_hash"]
    return draft


def merge_draft_issue(package, proof):
    expected, actual = proof["expected"], package["file_hashes"]
    editable = proof.get("editable") or []
    if not isinstance(editable, list):
        editable = [editable]  # Earlier single-conflict drafts.
    for name in editable:
        if not name.endswith("/implementation.st") or name not in expected or name not in actual:
            return message("Missing conflicting ST implementation: ", "Отсутствует конфликтная реализация ST: ") + name
    differences = sorted(name for name in set(expected) | set(actual)
                         if name not in editable and actual.get(name) != expected.get(name))
    if differences:
        return (message("The merge draft changed outside the supported profile: ", "Черновик слияния изменился за пределами согласованного профиля: ") +
                ", ".join(differences))
    return None


def transfer_proof(request):
    root = _checked_absolute(request["result"])
    raw = read_bytes(confined_path(root, "completion.json"))
    completion = digest(raw)
    if completion != request["completion_sha256"]:
        raise ValueError(message("The Result manifest differs from the manifest saved by Apply: ", "Манифест Result отличается от сохранённого при Apply: ") + root)
    manifest = json.loads(raw.decode("utf-8-sig"))
    if (manifest["input_fingerprint"] != request["fingerprint"] or
            manifest["plan_sha256"] != request["plan_hash"]):
        raise ValueError(message("The frozen input or Result plan differs from Review: ", "Замороженный вход или план Result отличается от Review: ") + root)
    result = inspect_result(root)
    if result["completion_sha256"] != completion:
        raise ValueError(message("The Result manifest changed during verification: ", "Манифест Result изменился во время проверки: ") + root)
    hashes = manifest["file_hashes"]
    tree = {name[5:]: value for name, value in hashes.items() if name.startswith("tree/")}
    if PROJECT_SNAPSHOT not in tree or tree[PROJECT_SNAPSHOT] != hashes.get("result.project"):
        raise ValueError(message("The Result tree must contain a snapshot of the built .project: ", "Дерево Result должно содержать снимок собранного .project: ") + result["tree"])
    hashes["completion.json"] = completion
    return dict(tree=result["tree"], file_hashes=tree, completion_sha256=completion,
                result_file_hashes=hashes)


def merge_request(request, workspace, release, project, store):
    repo = _checked_absolute(request["repo"])
    protected = [repo, project]
    state = store.read()
    protected.extend(ref["tree"] for ref in (state["base"], state["candidate"]) if ref)
    output = new_output(request["output"], release, *protected)
    if os.path.dirname(output) != workspace or not os.path.basename(output).startswith("merge-draft-"):
        raise ValueError(message("Choose a new merge-draft directory inside the working directory.", "Нужен новый каталог merge-draft внутри рабочего каталога."))
    action = request["action"]
    if action == "mergeTarget":
        return {}
    stage = _checked_absolute(request["stage"])
    if os.path.dirname(stage) != workspace or not os.path.basename(stage).startswith("merge-"):
        raise ValueError(message("Invalid temporary merge directory: ", "Неверный временный каталог слияния: ") + stage)
    if action == "mergeDraft":
        draft = _checked_absolute(request["draft"])
        if draft != confined_path(stage, "package/tree"):
            raise ValueError(message("Invalid temporary draft path: ", "Неверный путь временного черновика: ") + draft)
        package = load_package(draft)
        if package["file_hashes"] != request["expected"]:
            raise ValueError(message("The temporary draft changed: ", "Временный черновик изменился: ") + draft)
        return describe(package)
    packages = {}
    for side in ("base", "left", "right"):
        try:
            root = _checked_absolute(request["inputs"][side])
            if root != confined_path(stage, side[0]):
                raise ValueError(message("Invalid temporary export path: ", "Неверный путь временного экспорта: ") + root)
            packages[side] = load_export(root)
        except (ValueError, IOError, OSError) as error:
            raise ValueError(request["labels"][side] + " — " + str(error))
    edits, hardware = prove_merge_branches(packages, request["labels"])
    return dict(edits=edits, hardware=hardware,
                hashes={side: package["file_hashes"] for side, package in packages.items()})


def prove_merge_branches(packages, labels):
    base = packages["base"]
    sides = ("left", "right")
    edits, errors = {}, {}
    for side in sides:
        try:
            edits[side] = prove(base, packages[side])
        except ValueError as error:
            errors[side] = error
    if not errors:
        return edits, None
    hardware = hardware_candidates(base, [(side, packages[side], labels[side]) for side in sides if side in errors])
    if len(hardware) > 1:
        raise ValueError(message("The EtherCAT profile allows hardware changes on only one branch.", "Профиль EtherCAT допускает изменение оборудования только в одной ветке."))
    source = hardware[0] if hardware else None
    other = next(side for side in sides if side != source and (source or side in errors))
    if other in errors:
        raise ValueError(labels[other] + " — " + str(errors[other]))
    try:
        hardware_symbols = prove_hardware(base, packages[source])
    except ValueError as error:
        raise ValueError(labels[source] + " — " + str(error))
    try:
        if len(edits[other]) != 1:
            raise ValueError(message("The other branch must change one ST PROGRAM implementation.", "Вторая ветка должна менять одну реализацию ST PROGRAM."))
        require_independent_st(base, packages[other], edits[other][0], hardware_symbols)
    except ValueError as error:
        raise ValueError(labels[other] + " — " + str(error))
    edits[source] = []
    return edits, source


def execute(request, backend, codesys):
    from System.Diagnostics import FileVersionInfo

    action = request["action"]
    workspace = _checked_absolute(request["workspace"])
    release = os.path.dirname(backend)
    if not os.path.isdir(workspace) or _contains(release, workspace):
        raise ValueError(message("Choose an existing, separate working directory.", "Нужен отдельный существующий рабочий каталог."))
    outside_artifacts(workspace)
    project = _checked_absolute(request["project"])
    if not os.path.isfile(project):
        raise ValueError(message("Select an existing, saved .project: ", "Выберите существующий сохранённый .project: ") + project)
    store = ComparisonState(workspace, project)
    if action == "view":
        return store.snapshot()
    if action == "state":
        return store.read()
    if action in ("mergeTarget", "mergeProof", "mergeDraft"):
        return merge_request(request, workspace, release, project, store)
    if action in ("gitValidate", "gitExport"):
        target = _checked_absolute(request["target"])
        if os.path.basename(target) != "tree":
            raise ValueError(message("The tree directory must be at the Git repository root.", "Нужен каталог tree непосредственно в корне Git."))
        repo = os.path.dirname(target)
        for name in (".gitattributes", ".gitignore"):
            confined_path(repo, name)
        git = os.path.join(repo, ".git")
        _checked_absolute(git)
        for name in ("HEAD", "index", "config", "info/attributes", "objects", "refs"):
            confined_path(git, name)
        state = store.read()
        protected = [workspace, project, release]
        protected.extend(ref["tree"] for ref in (state["base"], state["candidate"]) if ref)
        if request.get("draft"):
            protected.append(_checked_absolute(request["draft"]))
        for other in protected:
            if _contains(target, other) or _contains(other, target):
                raise ValueError(message("The Git tree overlaps a protected path: ", "Дерево Git пересекается с защищённым путём: ") + other)
        if action == "gitValidate":
            for relative in request.get("paths", ()):
                confined_path(target, relative)
            if request.get("existing"):
                package = load_export(target)
                return {"file_hashes": package["file_hashes"]}
            return {}
    if action == "base":
        store.select_base(_checked_absolute(request["tree"]), request["displayed"])
        return store.snapshot()
    if action == "promote":
        store.promote(request["displayed"])
        return store.snapshot()
    if action == "draft" and request.get("tree"):
        return describe(load_draft(store, request["tree"], release))
    if action == "result":
        return inspect_result(request["result"])
    if action == "transferProof":
        return transfer_proof(request)
    exe = confined_path(codesys, "Common/CODESYS.exe")
    if action in ("export", "gitExport", "apply", "inspection"):
        if not os.path.isfile(exe) or FileVersionInfo.GetVersionInfo(exe).FileVersion != VERSION:
            raise ValueError(message("CODESYS SP21 Patch 4 is required (", "Требуется CODESYS SP21 Patch 4 (") + VERSION + "): " + exe)
    if action == "export":
        store.export(lambda source, output: run_worker(exe, backend, output, source=source))
        return store.snapshot()
    if action == "gitExport":
        output = new_output(request["output"], release, project, target)
        if os.path.dirname(output) != workspace or not os.path.basename(output).startswith("git-export-"):
            raise ValueError(message("Choose a separate operation directory inside the working directory.", "Выберите отдельный каталог операции в рабочем каталоге."))
        result = run_worker(exe, backend, output, source=project)
        package = load_export(result["tree"], result["tree_fingerprint"])
        if request.get("describe"):
            result["descriptor"] = describe(package)
            for node in result["descriptor"]["objects"]:
                node["directory"] = package["paths"][node["guid"]]
            if request.get("base_xml"):
                base_xml = confined_path(workspace, request["base_xml"])
                raw = read_bytes(base_xml)
                if digest(raw) != request["base_xml_sha256"]:
                    raise ValueError(message("The copy of native XML from the commit changed.", "Копия native XML из коммита изменилась."))
                if raw != package["native_xml"]:
                    try:
                        from codesys_git.tree_package import _native_root
                        keys = set(entry.find("Single[@Name='MetaObject']/Single[@Name='Guid']").text
                                   for entry in _native_root(raw).findall(ENTRY_PATH))
                        matched, notes = _native_changes(raw, package["native_xml"], keys & set(package["objects"]))
                        result["native_changes"] = dict(guids=matched, notes=notes)
                    except (ValueError, KeyError, AttributeError, ET.ParseError) as error:
                        result["native_changes"] = dict(guids=[], notes=[message("XML comparison unavailable: ", "Сопоставление XML недоступно: ") + str(error)])
        return dict(result, file_hashes=package["file_hashes"],
                    project_sha256=read_json(result["report"])["project_sha256"])
    protected = [project]
    state = store.read()
    for ref in (state["base"], state["candidate"]):
        if ref:
            protected.append(ref["tree"])
    receipt = request.get("receipt")
    if receipt:
        protected.extend([_checked_absolute(receipt["package"]), _checked_absolute(receipt["plan"])])
    if request.get("result"):
        protected.append(_checked_absolute(request["result"]))
    if request.get("draft"):
        protected.append(_checked_absolute(request["draft"]))
    output = new_output(request["output"], release, *protected)
    if output.lower().endswith(".partial"):
        raise ValueError(message("The .partial suffix is reserved for temporary directories: ", "Суффикс .partial зарезервирован для временных каталогов: ") + output)
    outside_artifacts(os.path.dirname(output))
    if action == "draft":
        ref = request["source"]
        if ref not in [state["base"], state["candidate"]]:
            raise ValueError(message("The selected export is no longer displayed. Refresh the panel.", "Выбранный экспорт больше не отображается. Обновите панель."))
        return copy_draft(load_export(ref["tree"], ref["fingerprint"]), output)
    if action == "review":
        package = load_draft(store, request["draft"], release)
        proof = request.get("mergeDraft")
        issue = merge_draft_issue(package, proof) if proof is not None else None
        draft = ReviewedDraft(package["root"], output, loaded_package=package)
        if proof is not None and draft.fingerprint != package["fingerprint"]:
            raise ValueError(message("The merge draft changed during Review: ", "Черновик слияния изменился во время Review: ") + draft.package)
        result = dict(package=draft.package, status=draft.status, text=draft.text,
                      plan=draft.plan, plan_hash=draft.plan_hash, fingerprint=draft.fingerprint)
        if proof is not None:
            result.update(merge_eligible=issue is None, merge_ineligibility=issue)
        return result
    if action == "apply":
        checked_draft_path(store, receipt["package"], release)
        draft = reviewed_draft(receipt)
        published = run_worker(exe, backend, output, reviewed=draft, timeout_ms=540000)
        result = inspect_result(output)
        if result["completion_sha256"] != published["completion_sha256"]:
            raise ValueError(message("Result changed after Apply published it: ", "Result изменился после публикации Apply: ") + output)
        return result
    if action == "inspection":
        result = inspect_result(request["result"])
        if result["completion_sha256"] != request["completion_sha256"]:
            raise ValueError(message("The result changed. Run Result again.", "Результат изменился. Повторите Result."))
        return {"project": copy_for_inspection(result, output), "exe": exe}
    raise ValueError(message("Unknown action: ", "Неизвестное действие: ") + action)


def run(request, backend, codesys):
    from System.Threading import AbandonedMutexException, Mutex

    mutex = Mutex(False, r"Local\CODESYS-Git-VSCode-Worker")
    locked = False
    try:
        try:
            locked = mutex.WaitOne(0)
        except AbandonedMutexException:
            locked = True
        with language(request.get("locale", "en")):
            if not locked:
                raise ValueError(message("Another STWeave operation is still running in VS Code.", "Другая операция STWeave для VS Code ещё выполняется."))
            return execute(request, backend, codesys)
    finally:
        if locked:
            mutex.ReleaseMutex()
        mutex.Dispose()
