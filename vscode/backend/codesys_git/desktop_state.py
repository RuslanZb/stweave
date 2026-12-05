# -*- coding: utf-8 -*-
"""Persistent comparison state scoped to a workspace and a saved project path."""
from __future__ import unicode_literals

from .messages import language, message

import os
import re
import uuid

from .apply_io import _checked_absolute, _write_new
from .export_compare import compare_exports, load_export
from .tree_package import confined_path, digest, json_bytes, read_bytes, read_json, string_types


def _reference(package):
    return {"tree": package["root"], "fingerprint": package["fingerprint"]}


def _checked_reference(value):
    if (not isinstance(value, dict) or set(value) != {"tree", "fingerprint"} or
            not isinstance(value["tree"], string_types) or not os.path.isabs(value["tree"]) or
            not isinstance(value["fingerprint"], string_types) or
            not re.match(r"^[0-9a-f]{64}\Z", value["fingerprint"])):
        raise ValueError(message("Invalid export reference in the working directory state.", "Повреждена ссылка на экспорт в состоянии рабочего каталога."))


class DesktopState(object):
    def __init__(self, workspace, project):
        self.workspace = _checked_absolute(workspace)
        self.project = _checked_absolute(project)
        if not os.path.isdir(self.workspace):
            raise ValueError(message("Select an existing working directory.", "Нужен существующий рабочий каталог."))
        if not self.project.lower().endswith(".project"):
            raise ValueError(message("Select a CODESYS .project file.", "Выберите файл CODESYS .project."))
        self.identity = os.path.normcase(self.project)
        self.prefix = "compare-" + digest(self.identity.encode("utf-8"))[:20]
        self.path = confined_path(self.workspace, self.prefix + ".json")

    def read(self):
        if not os.path.exists(self.path):
            return dict(project=self.identity, base=None, candidate=None, report=None)
        state = read_json(_checked_absolute(self.path))
        if (not isinstance(state, dict) or set(state) != {"project", "base", "candidate", "report"} or
                state["project"] != self.identity):
            raise ValueError(message("Invalid project state ", "Повреждено состояние проекта ") + self.path)
        _checked_reference(state["base"])
        if state["candidate"] is not None:
            _checked_reference(state["candidate"])
        report = state["report"]
        if report is not None and (not isinstance(report, dict) or set(report) != {"path", "sha256"} or
                not isinstance(report["path"], string_types) or not re.match(
                    r"^diff-[0-9a-f]{32}\.txt\Z", report["path"])):
            raise ValueError(message("Invalid saved diff reference ", "Повреждена ссылка на сохранённый diff ") + self.path)
        if (state["candidate"] is None) != (report is None):
            raise ValueError(message("Inconsistent comparison state ", "Несогласованное состояние сравнения ") + self.path)
        return state

    def view(self, state=None):
        state = self.read() if state is None else state
        report = state["report"]
        if report is None:
            return state, None
        path = confined_path(self.workspace, report["path"])
        raw = read_bytes(path)
        if digest(raw) != report["sha256"]:
            raise ValueError(message("Saved diff changed ", "Сохранённый diff изменился ") + path)
        return state, raw.decode("utf-8")

    def _locked(self, operation):
        from System.IO import FileAccess, FileMode, FileShare, FileStream

        # The lock file persists. Closing its handle releases the exclusive lock
        # even after a crash, without removing or overwriting any export.
        path = confined_path(self.workspace, self.prefix + ".lock")
        stream = FileStream(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, getattr(FileShare, "None"))
        try:
            return operation(self.read())
        finally:
            stream.Dispose()

    def _publish(self, state):
        from System.IO import File

        temp = confined_path(self.workspace, self.prefix + "-" + uuid.uuid4().hex + ".tmp")
        _write_new(temp, json_bytes(state))
        if os.path.exists(self.path):
            File.Replace(temp, _checked_absolute(self.path), None)
        else:
            File.Move(temp, self.path)

    def export(self, run_export):
        def update(state):
            base = state["base"]
            old = load_export(base["tree"], base["fingerprint"]) if base else None
            output = confined_path(self.workspace, "export-" + uuid.uuid4().hex[:16])
            run_export(self.project, output)
            new = load_export(confined_path(output, "tree"))
            if old is None:
                state["base"] = _reference(new)
                self._publish(state)
                return state, None
            # Keep persisted comparison reports compatible across display languages.
            with language(None):
                comparison = compare_exports(old, new)["text"]
            name = "diff-" + uuid.uuid4().hex + ".txt"
            raw = comparison.encode("utf-8")
            _write_new(confined_path(self.workspace, name), raw)
            state.update(candidate=_reference(new), report={"path": name, "sha256": digest(raw)})
            self._publish(state)
            return state, comparison
        return self._locked(update)

    def promote(self, displayed):
        def update(state):
            if state != displayed or state["candidate"] is None:
                raise ValueError(message("State changed. Review it again before changing the baseline.", "Состояние изменилось. Повторите просмотр перед сменой базы."))
            for ref in (state["base"], state["candidate"]):
                load_export(ref["tree"], ref["fingerprint"])
            state.update(base=state["candidate"], candidate=None, report=None)
            self._publish(state)
            return state, None
        return self._locked(update)
