# STWeave 0.9.2

English | [Русский](README.ru.md)

STWeave is an independent open-source extension for VS Code. It exports a saved `.project` as a tree of files so you can review Structured Text (ST) changes in Git. When two branches edit the bodies of existing ST programs, you can merge their changes in VS Code. The extension builds a separate project copy in CODESYS and checks its exported files before you stage the result.

The project is unaffiliated with CODESYS Group and has no official endorsement or support from the company. Its code and demo use the [MIT license](LICENSE).

## Why use it?

A folder full of dated `.project` copies makes it hard to tell which version contains a fix. Suppose an engineer corrects `CountTiles` in CODESYS, saves the project, reviews the one-line diff in VS Code and commits it with the message “Count all eight rows.” Once that commit is in the team's shared Git repository, a colleague can open its diff and see how and when the calculation changed. A Git tag can name the revision selected for a release. When the team downloads a project to a PLC, recording the tag or commit alongside the controller in the deployment log tells colleagues which version was installed there.

## Why VS Code?

VS Code puts the exported project tree, side-by-side diffs and Git Source Control in the same window. When ST edits conflict, its Merge Editor shows both versions and their common ancestor. You review the merge, then choose when to commit and push.

The local CODESYS IDE uses its installed device descriptions to open and build a separate copy offline. The extension exports the copy again and checks the files before you stage the result. Any later connection to equipment or download to a PLC is a separate engineering operation in CODESYS.

## Install on Windows

1. Install Git for Windows and VS Code Desktop (tested with 1.105.1). Install Node.js to generate the demo, run tests or build the extension.
2. Export and merge require **CODESYS 3.5 SP21 Patch 4** (3.5.21.40), the `CODESYS V3.5 SP21 Patch 4` profile, ScriptEngine and the CODESYS Control Win V3 x64 device description version 3.5.21.40. The extension expects `C:\Program Files\CODESYS 3.5.21.40\CODESYS`, including ScriptLib 4.1.0.0, the bundled IronPython 2.7.12 and locally available standard libraries.
3. Download the full release bundle [stweave-0.9.2.zip](https://github.com/RuslanZb/stweave/releases/download/v0.9.2/stweave-0.9.2.zip) and extract it to a short path such as `C:\cg\src`. In VS Code, open **Extensions → … → Install from VSIX…** and select `stweave-0.9.2.vsix` from the ZIP. Reload the window if prompted. If you have a Git clone or GitHub's automatic **Source code (zip)** archive, build the VSIX using the [contributing guide](CONTRIBUTING.md).

The extension follows the VS Code display language. To switch between English and Russian, run the display language configuration command in the Command Palette, select the language and restart VS Code when prompted. Russian requires the Russian Language Pack for Visual Studio Code. Project names, ST code and external tool output retain their original text.

To browse the guides offline from the installed extension, choose **Open User Guide** in the STWeave panel. It opens the guide in your display language. Use the language link at the top or follow the link to the contributing guide.

## Moving from CODESYS Git 0.9.1

1. If a merge is in progress in 0.9.1, finish sending its verified result to Source Control and commit before switching. Record the path to the Result folder that contains `completion.json`. Keep that folder intact.
2. Install STWeave from the VSIX. In Extensions, find **CODESYS Git** (version 0.9.1), disable it and reload the window. VS Code installs `ruslanzb.stweave` separately. It has its own commands and workspace state.
3. Open the same Git repository. In **STWeave → Choose CODESYS Project**, select your saved `.project` again.
4. To read a saved 0.9.1 Result, choose **Additional Actions → Result** and select the folder containing `completion.json`. After the report is verified, **Open Copy in CODESYS** creates a separate inspection copy. Sending a merge to Source Control requires the association STWeave records during its own Apply. To stage an earlier result, finish the transfer in 0.9.1 or start a fresh merge in STWeave from a clean repository.

## Try your first merge

Open PowerShell in the extracted source directory. Use an existing parent directory and a fresh destination name for each run.

```powershell
node demo/create.cjs ..\tiles-demo
code ..\tiles-demo\repo
```

The generator creates a local repository with two branches from `base`. On `tiles`, CountTiles counts eight rows instead of six. On `edges`, CountEdges counts six horizontal edges instead of four. MainTask calls both programs. The generator creates the project snapshots and export trees locally. See `project-info.json` in the demo directory for properties read from all three saved projects.

1. Trust the demo repository folder in VS Code. Open **STWeave → Choose CODESYS Project** and select `tiles.project` beside the `repo` folder. The current branch is `tiles`.
2. Choose **Merge with Branch…** and select `edges`. The two branches change different programs, so Review and Apply run automatically. When edits overlap in another example, resolve the conflict in the Merge Editor, save and complete the merge in that editor, then choose **Continue Merge…** in STWeave.
3. Review **Result**. Look for five builds with zero errors and warnings and a matching repeated export. To inspect the merged project in CODESYS, choose **Open Verified Copy**. Its program bodies should include `Tiles := 8 * 4;` and `Edges := 6 + 4;`. To reopen a verified Result before committing, choose **Merge with Branch… → Resume from Verified Result**.
4. Choose **Send to Source Control**, inspect the staged files, enter a commit message and commit in Source Control. Run the following in the `repo` folder. The second command should show the new commit followed by both parent hashes. The third should produce no output.

```powershell
git log --graph --oneline --all
git rev-list --parents -1 HEAD
git status --short
```

Continue working in the verified project copy. The project selected before the merge remains a separate file. To inspect a failed operation, run **STWeave: Show Log** from the Command Palette.

## Review your own project

Open the root of a local Git repository and select a separately saved working copy of the `.project`. Before staging the first export, choose **Open .gitattributes Template**, copy the rules for `tree/` into the repository's root `.gitattributes` and commit that file. The demo generator does this for you. Choose **Show My Changes** to compare the saved project with the latest commit on your current branch. Open a changed program to read its diff. **Stage Reviewed Version** stages the whole reviewed export. Inspect the staged files and commit in Source Control.

For routine branch merges, use **Merge with Branch…** as in the demo. **Additional Actions** also lets you select a base export, prepare a draft and run Review and Apply separately.

## What has been tested?

- **ST programs.** Each branch can edit the bodies of several existing ST `PROGRAM` objects. Tests covered independent edits and a conflict on the same `IF` line resolved in the Merge Editor. Changes to declarations, new programs and changes to other kinds of code objects fall outside this branch merge workflow.
- **EtherCAT and I/O.** A separate offline scenario took the complete hardware configuration from one branch and a change to one existing ST `PROGRAM` from the other. The ST change had to be independent of the hardware changes. Earlier tests reopened copies with a single EtherCAT master and checked the saved I/O mappings for Xinje LC3-AP, ifm AL1430 with SICK SIG300, and ICP DAS digital and analog I/O. Edits to hardware on both branches, arbitrary device configurations and ST dependencies through direct I/O addresses or dynamic references are outside the tested scope.
- **Verification.** On Windows with VS Code 1.105.1 and CODESYS 3.5 SP21 Patch 4, the supplied demo passed in English and Russian. On each copy all five offline builds finished with zero errors and warnings. All 19 files in the repeated export matched the staged files, and the final Git commit had both branch tips as parents. User permissions, security IDs, bookmarks, other CODESYS versions and full restoration of every object type still require verification.

**Required for branch merges.** The common ancestor and both branch tips must each contain a complete, compatible export in `tree/`, including a nonempty `.native/baseline.project` snapshot created by the exporter. Some minimal projects export without this snapshot and cannot use branch merge. The demo includes the standard Project Information object and produces the required snapshot.

## Where next?

The next step is to try the workflow on copies of engineers' own projects. Tell us the CODESYS version, the object or device involved, which step you tried and what happened. If you got stuck, a small neutral example or an anonymized log excerpt helps us reproduce it.

The first priority is to use those reports to improve everyday ST reviews and merges, for example by making it clear which input blocked a merge. Requests from engineers can then guide tests of other CODESYS versions, device configurations and object types. If teams need to merge `FUNCTION_BLOCK` bodies, that would be a candidate for its own build and re-export tests.

## Related projects

- For CODESYS toolbar scripts that export project logic to text files and import it back, see [CodeScribe](https://github.com/greenforge-labs/codescribe).
- To synchronize a CODESYS project with ST files you can edit on disk, see [cds-text-sync](https://github.com/ArthurkaX/cds-text-sync).

## Source and license

The source repository is [RuslanZb/stweave](https://github.com/RuslanZb/stweave). In the source ZIP, `vscode/` contains the extension, `vscode/backend/` the backend it uses, `demo/` the example and `tests/` the standalone tests. See [Contributing](CONTRIBUTING.md) to test, rebuild the VSIX or propose changes. Copyright (c) 2026 Ruslan Zubairov. The full license is in `LICENSE` in the source ZIP and `LICENSE.txt` in the installed extension.

Thanks to OpenAI Codex for help developing and testing STWeave.
