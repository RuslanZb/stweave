# Contributing to STWeave

English | [Русский](CONTRIBUTING.ru.md) · [Engineer guide](README.md)

## Run standalone tests

Clone [RuslanZb/stweave](https://github.com/RuslanZb/stweave) or extract the source ZIP to a short path on Windows and open PowerShell in its root directory. The review, staging and merge tests require Node.js and Git for Windows on PATH. The reference environment uses Node.js 26.13.0 and Git 2.55.0.windows.5.

```powershell
node --test tests/review.cjs tests/merge.cjs
node --test tests/runtime-locales.cjs
```

The Git tests create temporary local repositories and exercise change review, staging, independent edits and protection of conflict inputs. The localization tests check the runtime interface in English and Russian. To run the XML checks with Python 3 installed, use the same source directory.

```powershell
$env:PYTHONPATH = (Resolve-Path .\vscode\backend).Path
python -m unittest discover -s tests -p test_native_guard.py
```

## Build and verify the VSIX

Use Node.js with npm and @vscode/vsce 3.6.0. The first command downloads the packager from the npm registry. For an offline build with an existing installation, skip the download and pass the full path to its `@vscode/vsce/vsce` file after the output filename.

```powershell
npm install --prefix . --no-save --package-lock=false @vscode/vsce@3.6.0
node build.cjs .\stweave-0.9.2.vsix
Get-FileHash .\stweave-0.9.2.vsix -Algorithm SHA256
```

Use a new output filename if the release ZIP already contains this VSIX. The build stages the sources listed in `files.json`, the English and Russian documentation and the MIT license. To verify the package in VS Code, install the resulting VSIX in a test profile and follow the first merge in the [engineer guide](README.md). Repeat with the other display language and a freshly generated demo repository. Check the command labels against the matching guide, both lines of ST in the verified copy, the five build results and both parents of the merge commit. Record VS Code and CODESYS versions and the test results.

## Propose a change

Once the repository is published, fork it and clone your fork. Start a branch from the current base, make one focused change and add a regression test for any reproducible defect. Run the relevant checks. Commit the change, push your branch to your fork with `git push -u origin HEAD` and open a pull request against the upstream repository. Include expected and actual behavior, a neutral example that reproduces the issue, tool versions and the test commands. Share ST text and anonymized log excerpts. A full export contains a binary project snapshot and IDE metadata.
