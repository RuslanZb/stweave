# -*- coding: utf-8 -*-
"""Run one isolated CODESYS worker and close its logs before publication."""
from __future__ import unicode_literals

from .messages import message

from .apply_io import _write_new
from .cli import run_request
from .tree_package import confined_path, json_bytes, read_json

PROFILE = "CODESYS V3.5 SP21 Patch 4"
VERSION = "3.5.21.40"


def execute(exe, script, variable, session, stage, timeout_ms=300000):
    from System.Diagnostics import Process, ProcessStartInfo, ProcessWindowStyle
    from System.Text import Encoding

    info = ProcessStartInfo(exe, '--profile="{0}" --culture=en --runscript="{1}" --noUI'.format(PROFILE, script))
    info.UseShellExecute = False
    info.CreateNoWindow = True
    info.WindowStyle = ProcessWindowStyle.Hidden
    info.RedirectStandardOutput = True
    info.RedirectStandardError = True
    info.StandardOutputEncoding = Encoding.UTF8
    info.StandardErrorEncoding = Encoding.UTF8
    info.EnvironmentVariables[variable] = session

    launch = dict(status="starting", profile=PROFILE, version=VERSION)
    process = Process()
    process.StartInfo = info
    started = False
    logs = {}
    try:
        if not process.Start():
            raise RuntimeError(message("Could not start CODESYS.", "Не удалось запустить процесс CODESYS."))
        started = True
        launch["process_id"] = process.Id
        logs["stdout.log"] = process.StandardOutput.ReadToEndAsync()
        logs["stderr.log"] = process.StandardError.ReadToEndAsync()
        if not process.WaitForExit(timeout_ms):
            launch["status"] = "timeout"
            raise RuntimeError(message("CODESYS timed out ({0} s).", "Превышено время ожидания CODESYS ({0} с).").format(timeout_ms // 1000))
        launch["exit_code"] = process.ExitCode
        if process.ExitCode != 0:
            raise RuntimeError(message("CODESYS exited with code {0}.", "Процесс CODESYS завершился с кодом {0}.").format(process.ExitCode))
        launch["status"] = "process_finished"
    except Exception as error:
        if launch["status"] != "timeout":
            launch["status"] = "failed"
        launch["error"] = unicode(error)
        raise
    finally:
        try:
            if started and not process.HasExited:
                process.Kill()
                process.WaitForExit()
        finally:
            try:
                for name in ("stdout.log", "stderr.log"):
                    task = logs.get(name)
                    if task is not None and not task.Wait(5000):
                        launch["status"] = "failed"
                        launch["error"] = "Worker log pipe remained open after CODESYS exited."
                        raise RuntimeError(launch["error"])
                    _write_new(confined_path(stage, name), task.Result.encode("utf-8") if task else b"")
            finally:
                process.Dispose()
                _write_new(confined_path(stage, "launch.json"), json_bytes(launch))


def run_worker(exe, release, output, source=None, reviewed=None, timeout_ms=300000):
    export = reviewed is None
    if export:
        prepared = run_request(dict(action="prepareexport", package=source, output=output))
    else:
        reviewed.require_review_passed()
        prepared = run_request(dict(action="prepareapply", package=reviewed.package,
                                    plan_file=reviewed.plan, output=output,
                                    expected_fingerprint=reviewed.fingerprint,
                                    expected_plan_hash=reviewed.plan_hash))
    stage = prepared["staging"]
    session = confined_path(stage, "session.json")
    if not export:
        reviewed.check_frozen(read_json(session))
    mode = "export" if export else "apply"
    script = confined_path(release, "tools/" + mode + "_tree.py")
    try:
        execute(exe, script, "CODESYS_GIT_" + mode.upper() + "_SESSION", session, stage, timeout_ms)
        return run_request(dict(action="finishexport" if export else "publishapply",
                                session_file=session))
    except Exception as error:
        raise RuntimeError(message("{0}\nDiagnostics: {1}\nFiles: stdout.log, stderr.log, launch.json", "{0}\nДиагностика: {1}\nФайлы: stdout.log, stderr.log, launch.json").format(error, stage))
