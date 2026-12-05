# -*- coding: utf-8 -*-
"""Build a new offline example from the two ST files in this directory."""
from __future__ import print_function, unicode_literals

import io
import json
import os
import shutil

from scriptengine import ImplementationLanguages, PouType, device_repository, projects, system


def sources(name):
    with io.open(os.path.join(os.path.dirname(__file__), name + ".st"), encoding="utf-8-sig") as src:
        declaration, implementation = src.read().replace("\r\n", "\n").split("END_VAR\n")
    return declaration + "END_VAR", implementation.rstrip("\n")


def main():
    root = os.environ["CODESYS_DEMO_OUTPUT"]
    if system.ui_present or list(projects.all) or os.listdir(root):
        raise ValueError("Expected an empty demo directory and a dedicated offline IDE")
    devices = [d for d in device_repository.get_all_devices()
               if unicode(d.device_info.name) == "CODESYS Control Win V3 x64"
               and str(d.device_id.version) == "3.5.21.40"]
    if len(devices) != 1:
        raise ValueError("Install the CODESYS Control Win V3 x64 3.5.21.40 description")
    base = os.path.join(root, "base.project")
    project = projects.create(base)
    try:
        project.add(name="Device", device=devices[0].device_id)
        info = project.get_project_info()
        info.author = "Demo"
        info.company = "Demo"
        info.title = "Tile arithmetic"
        info.description = "Two independent arithmetic changes"
        app = project.active_application
        task = app.create_task_configuration().create_task("MainTask")
        task.interval = "t#20ms"
        for name in ("CountTiles", "CountEdges"):
            pou = app.create_pou(name=name, type=PouType.Program, language=ImplementationLanguages.st)
            decl, impl = sources(name)
            pou.textual_declaration.replace(decl)
            pou.textual_implementation.replace(impl)
            task.pous.add(name)
        project.save()
    finally:
        project.close()
    fields = {}
    for branch, name, changed in (("tiles", "CountTiles", "Tiles := 8 * 4;"),
                                  ("edges", "CountEdges", "Edges := 6 + 4;")):
        filename = os.path.join(root, branch + ".project")
        shutil.copyfile(base, filename)
        project = projects.open(filename)
        try:
            pou, = project.active_application.find(name, False)
            if pou.textual_implementation.text.strip() != sources(name)[1]:
                raise ValueError("Unexpected baseline for " + name)
            pou.textual_implementation.replace_line(0, changed)
            project.save()
        finally:
            project.close()
    for branch in ("base", "tiles", "edges"):
        project = projects.open(os.path.join(root, branch + ".project"))
        try:
            info = project.get_project_info()
            fields[branch] = {key: unicode(getattr(info, key)) for key in
                              ("title", "company", "author", "description", "version", "default_namespace")}
            fields[branch]["released"] = bool(info.released)
            for name in ("CountTiles", "CountEdges"):
                pou, = project.active_application.find(name, False)
                expected = sources(name)[1]
                if branch == "tiles" and name == "CountTiles":
                    expected = "Tiles := 8 * 4;"
                if branch == "edges" and name == "CountEdges":
                    expected = "Edges := 6 + 4;"
                if pou.textual_implementation.text.strip() != expected:
                    raise ValueError("Unexpected reopened ST: " + name)
        finally:
            project.close()
    with open(os.path.join(root, "project-info.json"), "wb") as stream:
        stream.write(json.dumps(fields, sort_keys=True, indent=2).encode("ascii"))
    print("DEMO_PROJECTS_VERIFIED")


main()
