'use strict';

const { t } = require('./i18n');

const fs = require('node:fs/promises');
const { constants } = require('node:fs');
const { createHash } = require('node:crypto');
const { execFile: execFileCallback, spawn } = require('node:child_process');
const { promisify } = require('node:util');
const path = require('node:path');
const execFile = promisify(execFileCallback);

const TREE = 'tree';
const MAX_OUTPUT = 32 * 1024 * 1024;
const fromGit = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true });
const same = (left, right) => JSON.stringify(left) === JSON.stringify(right);
const byPath = ([left], [right]) => left < right ? -1 : left > right ? 1 : 0;
const sha256 = raw => createHash('sha256').update(raw).digest('hex');

function inside(root, file) {
    const relative = path.relative(root, file);
    return !relative || (!path.isAbsolute(relative) && relative !== '..' && !relative.startsWith('..' + path.sep));
}

async function stat(file) {
    try {
        return await fs.lstat(file, { bigint: true });
    } catch (error) {
        if (error.code !== 'ENOENT') throw error;
        return null;
    }
}

async function requireDirectory(directory) {
    if (!(await stat(directory))?.isDirectory() ||
        path.normalize(await fs.realpath(directory)).toLowerCase() !== directory.toLowerCase()) {
        throw new Error(t('Expected a regular directory without links: {0}', directory));
    }
}

async function gitExecutable(repo) {
    for (const entry of (process.env.PATH || '').split(path.delimiter)) {
        const directory = entry.replace(/^"(.*)"$/, '$1');
        if (!path.isAbsolute(directory)) continue;
        const file = path.join(directory, 'git.exe');
        if (!(await stat(file))?.isFile()) continue;
        const actual = await fs.realpath(file);
        if (!inside(repo, actual)) return actual;
    }
    throw new Error(t('Git for Windows (git.exe) must be on PATH.'));
}

function gitEnvironment(index) {
    const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !/^GIT_/i.test(key)));
    Object.assign(env, { GIT_OPTIONAL_LOCKS: '0', GIT_NO_LAZY_FETCH: '1', GIT_NO_REPLACE_OBJECTS: '1',
        GIT_TERMINAL_PROMPT: '0' });
    if (index) env.GIT_INDEX_FILE = index;
    return env;
}

function stagedBlobHash(executable, repo, index, name) {
    return new Promise((resolve, reject) => {
        const child = spawn(executable, ['--no-pager', '-C', repo, 'cat-file', 'blob', ':tree/' + name], {
            cwd: path.dirname(executable), env: gitEnvironment(index), shell: false, windowsHide: true,
            stdio: ['ignore', 'pipe', 'pipe'], timeout: 60000,
        });
        const hash = createHash('sha256');
        let diagnostic = '';
        child.stdout.on('data', chunk => hash.update(chunk));
        child.stderr.setEncoding('utf8').on('data', chunk => { diagnostic = (diagnostic + chunk).slice(-4096); });
        child.on('error', reject);
        child.on('close', code => {
            if (code === 0) resolve(hash.digest('hex'));
            else reject(new Error('Git cat-file :tree/' + name + ' — ' + (diagnostic.trim() || t('exit code {0}', code))));
        });
    });
}

function gitClient(executable, repo, index, portableAttributes = false) {
    const env = gitEnvironment(index);
    if (portableAttributes) Object.assign(env, {
        GIT_ATTR_NOSYSTEM: '1', GIT_CONFIG_NOSYSTEM: '1', GIT_CONFIG_GLOBAL: 'NUL',
    });
    return (args, input, allowed = [0], binary = false, maxBuffer = MAX_OUTPUT) => new Promise((resolve, reject) => {
        const command = ['--no-pager', '-c', 'core.fsmonitor=false',
            ...(portableAttributes ? ['-c', 'core.attributesFile=NUL'] : []), '-C', repo, ...args];
        const child = execFileCallback(executable, command, {
            cwd: path.dirname(executable), env, shell: false, windowsHide: true,
            encoding: 'buffer', maxBuffer, timeout: 30000,
        }, (error, stdout, stderr) => {
            if (error && !allowed.includes(error.code)) {
                reject(new Error(`Git ${args[0]} — ${stderr.toString('utf8').trim() || error.message}`));
            } else {
                try {
                    resolve(binary ? { bytes: stdout, stderr: stderr.toString('utf8'), code: error?.code || 0 } :
                        fromGit.decode(stdout));
                } catch (error) { reject(error); }
            }
        });
        child.stdin.on('error', error => { if (error.code !== 'EPIPE') reject(error); });
        child.stdin.end(input);
    });
}

function gitRecords(output) {
    if (!output) return [];
    if (!output.endsWith('\0')) throw new Error(t('Git returned an incomplete response.'));
    return output.slice(0, -1).split('\0');
}

function listEntries(output, index, hashLength) {
    const entries = [];
    for (const record of gitRecords(output)) {
        const tab = record.indexOf('\t');
        const name = record.slice(tab + 1);
        const fields = record.slice(0, tab).split(' ');
        const [flag, mode, oid, stage] = index ? fields : [null, fields[0], fields[2], '0'];
        if (stage !== '0') throw new Error(t('The Git index contains a conflict: {0}', name));
        if (!/^tree(?:\/|$)/i.test(name)) continue;
        if (!name.startsWith(TREE + '/') || mode !== '100644' ||
            (index && flag !== 'H') || !/^[a-f0-9]+$/.test(oid) || oid.length !== hashLength) {
            throw new Error(t('Unsupported Git path, mode or flag: {0}', name));
        }
        entries.push([name.slice(TREE.length + 1), oid]);
    }
    return entries.sort(byPath);
}

function namesOfParents(files) {
    const parents = new Set();
    for (const [file] of files) {
        for (let parent = path.posix.dirname(file); parent !== '.'; parent = path.posix.dirname(parent)) {
            parents.add(parent);
        }
    }
    return [...parents].sort();
}

async function readTree(root, format) {
    const rootStat = await stat(root);
    if (!rootStat) return { exists: false, files: [] };
    await requireDirectory(root);
    const files = [];
    const directories = [];
    const aliases = new Set();
    async function walk(relative) {
        for (const name of await fs.readdir(path.join(root, relative))) {
            const child = relative ? relative + '/' + name : name;
            const full = path.join(root, child);
            const info = await stat(full);
            const alias = child.normalize('NFC').toLowerCase();
            if (/^\.git$/i.test(name) || /[<>:"|?*\\\x00-\x1f]|[ .]$/.test(name) || aliases.has(alias) ||
                !info || info.isSymbolicLink()) {
                throw new Error(t('Invalid path or link: {0}', full));
            }
            aliases.add(alias);
            if (info.isDirectory()) {
                await requireDirectory(full);
                directories.push(child);
                await walk(child);
            } else {
                if (!info.isFile() || info.nlink !== 1n ||
                    path.normalize(await fs.realpath(full)).toLowerCase() !== full.toLowerCase()) {
                    throw new Error(t('Expected a regular file without links: {0}', full));
                }
                const raw = await fs.readFile(full);
                const oid = createHash(format).update(`blob ${raw.length}\0`).update(raw).digest('hex');
                files.push([child, { sha256: sha256(raw), oid }]);
            }
        }
    }
    await walk('');
    if (!same(directories.sort(), namesOfParents(files))) {
        throw new Error(t('Unexpected empty subdirectory: {0}', root));
    }
    return { exists: true, files: files.sort(byPath) };
}

function fileHashes(tree) {
    return tree.files.map(([name, info]) => [name, info.sha256]);
}

function verifyHashes(tree, expected) {
    if (!tree.exists || !same(fileHashes(tree), Object.entries(expected).sort(byPath))) {
        throw new Error(t('The files differ from the validated export.'));
    }
}

async function checkGitOperation(gitDir, allowed = []) {
    for (const name of ['index.lock', 'MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD',
        'rebase-apply', 'rebase-merge', 'sequencer', 'commondir', 'BISECT_START', 'MERGE_AUTOSTASH']) {
        if (!allowed.includes(name) && await stat(path.join(gitDir, name))) {
            throw new Error(t('A Git operation or special configuration is active: {0}', name));
        }
    }
}

async function inspect(git, repo, gitDir, target) {
    await checkGitOperation(gitDir);
    const [top, absoluteGit, format, head] = await Promise.all([
        git(['rev-parse', '--show-toplevel']), git(['rev-parse', '--absolute-git-dir']),
        git(['rev-parse', '--show-object-format']), git(['rev-parse', '--verify', 'HEAD^{commit}']),
    ]).then(values => values.map(value => value.replace(/\r?\n$/, '')));
    if (path.normalize(top).toLowerCase() !== repo.toLowerCase() ||
        path.normalize(absoluteGit).toLowerCase() !== gitDir.toLowerCase() ||
        !['sha1', 'sha256'].includes(format)) {
        throw new Error(t('Select the root of a regular local Git repository: {0}', repo));
    }
    if ((await git(['config', '--type=bool', '--get', 'core.sparseCheckout'], undefined, [0, 1])).trim() === 'true') {
        throw new Error(t('Sparse checkout is unsupported.'));
    }
    const [headListing, indexListing, tree] = await Promise.all([
        git(['ls-tree', '-rz', head]), git(['ls-files', '-z', '-v', '--stage']), readTree(target, format),
    ]);
    const expected = listEntries(headListing, false, head.length);
    const indexed = listEntries(indexListing, true, head.length);
    if (!same(expected, indexed)) throw new Error(t('The index entries for tree differ from HEAD: {0}', target));
    if (!same(expected, tree.files.map(([name, info]) => [name, info.oid]))) {
        throw new Error(t('The working tree differs from HEAD or contains extra files: {0}', target));
    }
    return { head, format, indexHash: sha256(indexListing), tree };
}

async function attributes(git, head, names, extraHeads = [], forMerge = false) {
    const files = [...new Set(names)].sort().map(name => TREE + '/' + name);
    if (!files.length) return;
    const stdin = files.join('\0') + '\0';
    const rules = ['text', 'filter', 'ident', 'working-tree-encoding', 'eol', 'crlf', 'diff'];
    if (forMerge) rules.push('merge');
    for (const source of [[], ['--cached'], ...[head, ...extraHeads].map(oid => ['--source=' + oid])]) {
        const records = gitRecords(await git(['check-attr', ...source, '-z', '--stdin', ...rules], stdin));
        let offset = 0;
        for (const file of files) {
            for (const rule of rules) {
                const [name, attribute, value] = records.slice(offset, offset + 3);
                offset += 3;
                const standard = value === 'unset' ||
                    (['eol', 'crlf'].includes(rule) && value === 'unspecified');
                const valid = rule === 'merge' ? ['unset', 'unspecified'].includes(value) :
                    rule === 'diff' && !/\.project$/i.test(file)
                    ? (/\.st$/i.test(file) ? value === 'set' : ['set', 'unset', 'unspecified'].includes(value))
                    : standard;
                if (name !== file || attribute !== rule || !valid) {
                    throw new Error(t('Git attribute {0} for {1} ({2}): {3}. Check .gitattributes.', rule, file, source[0] || t('working copy'), value));
                }
            }
        }
        if (offset !== records.length) throw new Error(t('Unexpected response from git check-attr.'));
    }
    const ignored = gitRecords(await git(['check-ignore', '--no-index', '-z', '--stdin'], stdin, [0, 1]));
    if (ignored.length) throw new Error(t('Git ignores an export path: {0}', ignored[0]));
}

function changes(previous, next) {
    const before = new Map(fileHashes(previous));
    const after = new Map(fileHashes(next));
    return {
        added: [...after.keys()].filter(name => !before.has(name)),
        removed: [...before.keys()].filter(name => !after.has(name)),
        modified: [...after.keys()].filter(name => before.has(name) && before.get(name) !== after.get(name)),
    };
}

async function moveDirectory(source, destination) {
    // Directory.Move refuses any pre-existing destination, including an empty directory.
    const exe = path.join(process.env.SystemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
    try {
        await execFile(exe, ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
            '-File', path.join(__dirname, 'move-directory.ps1'), '-Source', source, '-Destination', destination],
        { cwd: __dirname, windowsHide: true, shell: false });
    } catch (error) {
        throw new Error(error.stderr?.trim() || error.message);
    }
}

async function publish(target, staged, backup, previous, expected, format, beforeInstall, move = moveDirectory) {
    let moved = false;
    try {
        if (previous.exists) {
            await move(target, backup);
            moved = true;
            if (!same(await readTree(backup, format), previous)) {
                throw new Error(t('The tree changed while it was being moved to the backup.'));
            }
        }
        verifyHashes(await readTree(staged, format), expected);
        if (await stat(target)) throw new Error(t('The destination path appeared during the operation.'));
        await beforeInstall();
        await move(staged, target);
    } catch (error) {
        if (moved) {
            try {
                if (await stat(target)) throw new Error(t('The path is already in use.'));
                await move(backup, target);
            } catch (restore) {
                throw new Error(t('Could not replace {0}: {1}. Recovery failed: {2}. Backup: {3}.', target, error.message, restore.message, backup));
            }
        }
        throw new Error(t('Could not replace {0}: {1}. Prepared tree: {2}.', target, error.message, staged));
    }
}

async function updateGitExport({ repo, workspace, project, output, worker, checkBuffers, log }) {
    repo = path.resolve(repo);
    workspace = path.resolve(workspace);
    const target = path.join(repo, TREE);
    const gitDir = path.join(repo, '.git');
    if (inside(workspace, repo) || inside(repo, workspace)) {
        throw new Error(t('The STWeave working directory and repository must be separate.'));
    }
    await Promise.all([requireDirectory(repo), requireDirectory(gitDir), requireDirectory(workspace)]);
    if ((await stat(workspace)).dev !== (await stat(repo)).dev) {
        throw new Error(t('The working directory and repository must be on the same volume.'));
    }
    checkBuffers();
    await worker('gitValidate', { target });
    const git = gitClient(await gitExecutable(repo), repo);
    const previous = await inspect(git, repo, gitDir, target);
    const existing = previous.tree.files.length > 0;
    if (existing) verifyHashes(previous.tree, (await worker('gitValidate', { target, existing })).file_hashes);
    const oldNames = previous.tree.files.map(([name]) => name);
    await attributes(git, previous.head, oldNames);
    log(t('Git: {0}\nOriginal HEAD: {1}\nOperation directory: {2}', target, previous.head, output));
    const exported = await worker('gitExport', { target, output });
    const candidate = await readTree(exported.tree, previous.format);
    verifyHashes(candidate, exported.file_hashes);
    const backup = path.join(output, 'previous');
    const staged = path.join(output, 'publish');
    const summary = changes(previous.tree, candidate);
    const changed = Object.values(summary).some(items => items.length);
    if (changed) {
        await fs.mkdir(staged);
        for (const [name] of candidate.files) {
            const to = path.join(staged, name);
            await fs.mkdir(path.dirname(to), { recursive: true });
            await fs.copyFile(path.join(exported.tree, name), to, constants.COPYFILE_EXCL);
        }
        verifyHashes(await readTree(staged, previous.format), exported.file_hashes);
    }
    const names = [...oldNames, ...candidate.files.map(([name]) => name)];
    await worker('gitValidate', { target, existing, paths: candidate.files.map(([name]) => name) });
    await attributes(git, previous.head, names);
    if (!same(await inspect(git, repo, gitDir, target), previous)) {
        throw new Error(t('HEAD, the index or the tree changed during export: {0}', target));
    }
    if (sha256(await fs.readFile(project)) !== exported.project_sha256) {
        throw new Error(t('The source project changed during export: {0}', project));
    }
    checkBuffers();
    const result = { target, head: previous.head, changed, ...summary, output,
        backup: changed && previous.tree.exists ? backup : null };
    if (changed) {
        log(t('Prepared tree: {0}\nReplacement backup: {1}', staged, result.backup || t('first export')));
        await publish(target, staged, backup, previous.tree, exported.file_hashes, previous.format, async () => {
            const [head, index] = await Promise.all([
                git(['rev-parse', '--verify', 'HEAD^{commit}']), git(['ls-files', '-z', '-v', '--stage']),
                attributes(git, previous.head, names), checkGitOperation(gitDir),
            ]);
            if (head.trim() !== previous.head || sha256(index) !== previous.indexHash) {
                throw new Error(t('HEAD or the index changed during replacement.'));
            }
            checkBuffers();
        });
    }
    log(JSON.stringify(result, null, 2));
    return result;
}

module.exports = { updateGitExport, publish, readTree, inside, stat, requireDirectory, stagedBlobHash,
    gitExecutable, gitClient, gitRecords, checkGitOperation, verifyHashes, moveDirectory, attributes };
