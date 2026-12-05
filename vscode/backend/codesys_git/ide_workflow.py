# -*- coding: utf-8 -*-
"""IDE workflow state and filesystem checks, independent of WinForms."""
from __future__ import unicode_literals

from .messages import message

import os

from .apply_io import _checked_absolute, _contains, _write_new, new_directory_path
from .cli import run_request
from .tree_package import confined_path, digest, load_package, read_bytes, read_json


def require_saved(primary):
    if primary is None:
        return None
    if primary.dirty or not primary.path or not os.path.isfile(primary.path):
        raise ValueError(message("Save the current project in CODESYS and run the script again.", "Сохраните текущий проект средствами CODESYS и снова запустите скрипт."))
    return _checked_absolute(primary.path)


def new_output(path, release, *protected):
    target = new_directory_path(path)
    for candidate in (target, target + ".partial"):
        _checked_absolute(candidate)
        for root in (release,) + protected:
            if root and (_contains(root, candidate) or _contains(candidate, root)):
                raise ValueError(message("The destination overlaps a protected path: ", "Назначение пересекается с защищённым путём: ") + root)
    return target


class ReviewedDraft(object):
    def __init__(self, package, output, loaded_package=None):
        self.package = _checked_absolute(package)
        if loaded_package is None:
            report = run_request(dict(action="review", package=self.package, output=output))
        else:
            from .project_review import review_package
            if loaded_package["root"] != self.package:
                raise ValueError("Review package location changed")
            report = review_package(loaded_package, output)
        self.status = report["status"]
        self.text = read_bytes(report["report"]).decode("utf-8")
        self.plan = report["plan"]
        details = read_json(report["details"])
        self.fingerprint = details["input_fingerprint"]
        raw = read_bytes(self.plan)
        if read_json(self.plan)["input_fingerprint"] != self.fingerprint:
            raise ValueError(message("The plan does not match the displayed Review.", "План не соответствует показанному Review."))
        self.plan_hash = digest(raw)

    def require_review_passed(self):
        if self.status != "offline_review_passed":
            raise ValueError(message("Run Review with eligible changes before Apply.", "Для Apply нужен Review с допустимыми изменениями."))

    def check(self):
        self.require_review_passed()
        if (load_package(self.package)["fingerprint"] != self.fingerprint or
                digest(read_bytes(_checked_absolute(self.plan))) != self.plan_hash):
            raise ValueError(message("The draft or plan changed. Run Review again.", "Черновик или план изменился. Повторите Review."))

    def check_frozen(self, session):
        if (session["package"]["fingerprint"] != self.fingerprint or
                session["plan_hash"] != self.plan_hash):
            raise ValueError(message("The Apply copy differs from Review. Run Review again.", "Копия для Apply отличается от Review. Повторите Review."))


def copy_for_inspection(result, output):
    raw = read_bytes(result["project"])
    current = run_request(dict(action="result", package=result["destination"]))
    if current["completion_sha256"] != result["completion_sha256"]:
        raise ValueError(message("The result changed. Run Result again.", "Результат изменился. Повторите Result."))
    manifest = read_json(confined_path(result["destination"], "completion.json"))
    if digest(raw) != manifest["file_hashes"]["result.project"]:
        raise ValueError(message("The result file changed while it was being copied.", "Файл результата изменился во время копирования."))
    target = confined_path(output, "inspection.project")
    os.mkdir(output)
    _write_new(target, raw)
    return target
