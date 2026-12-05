'use strict';

const { t } = require('./i18n');

const fs = require('node:fs/promises');
const { constants } = require('node:fs');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { inside, stat, requireDirectory, gitExecutable, gitClient, gitRecords, checkGitOperation,
    readTree, verifyHashes, moveDirectory, attributes } = require('./git-export');
const { mergeBase, exportEntries } = require('./git-merge');

const same = (left, right) => JSON.stringify(left) === JSON.stringify(right);
const digest = raw => createHash('sha256').update(raw).digest('hex');
const inTree = name => /^tree(?:\/|$)/i.test(name);
const overlaps = (left, right) => inside(left, right) || inside(right, left);
const rulesFile = name => /(?:^|\/)(?:\.gitattributes|\.gitignore)$/i.test(name);

async function regularBytes(file) {
    const info = await stat(file);
    if (!info?.isFile() || info.nlink !== 1n ||
        path.normalize(await fs.realpath(file)).toLowerCase() !== file.toLowerCase()) {
        throw new Error(t('Expected a regular file without links: {0}', file));
    }
    return fs.readFile(file);
}

function indexEntries(listing, length) {
    return gitRecords(listing).map(record => {
        const match = /^(\S) ([0-7]{6}) ([a-f0-9]+) ([0-3])\t([^\0]+)$/s.exec(record);
        if (!match || match[3].length !== length) throw new Error(t('Invalid Git index entry: {0}', record));
        const [, flag, mode, oid, stage, name] = match;
        if (inTree(name) && (!name.startsWith('tree/') || mode !== '100644' ||
            !['H', 'M'].includes(flag) || rulesFile(name))) {
            throw new Error(t('Unsupported Git index path, mode, flag or attributes: {0}', name));
        }
        return { mode, oid, stage, name, record };
    });
}

async function boundRefs(git, binding) {
    const [branch, head, refs] = await Promise.all([
        git(['symbolic-ref', '-q', 'HEAD'], undefined, [0, 1]), git(['rev-parse', '--verify', 'HEAD^{commit}']),
        git(['for-each-ref', '--format=%(objectname)%09%(refname)']),
    ]);
    const lines = new Set(refs.trimEnd().split(/\r?\n/));
    if (binding.current === binding.selected || branch.trim() !== binding.current || head.trim() !== binding.left ||
        !lines.has(binding.left + '\t' + binding.current) || !lines.has(binding.right + '\t' + binding.selected)) {
        throw new Error(t('The Git branch or tips differ from the prepared draft.'));
    }
    return refs;
}

async function pending(git, gitDir, binding, ownLock) {
    await checkGitOperation(gitDir, ownLock ? ['MERGE_HEAD', 'index.lock'] : ['MERGE_HEAD']);
    if (!await stat(path.join(gitDir, 'MERGE_HEAD'))) {
        throw new Error(t('A merge in progress with MERGE_HEAD is required.'));
    }
    const [mergeHead, mergeMode, mergeMessage] = await Promise.all(['MERGE_HEAD', 'MERGE_MODE', 'MERGE_MSG']
        .map(name => regularBytes(path.join(gitDir, name))));
    const refs = await boundRefs(git, binding);
    if (![binding.right + '\n', binding.right + '\r\n'].includes(mergeHead.toString('ascii'))) {
        throw new Error(t('MERGE_HEAD differs from the prepared draft.'));
    }
    return { refs, mergeMode: digest(mergeMode), mergeMessage: digest(mergeMessage) };
}

async function inspect(git, gitDir, target, binding, format, ownLock = false) {
    const index = path.join(gitDir, 'index');
    const state = await pending(git, gitDir, binding, ownLock);
    const before = await regularBytes(index);
    const [listing, shared, tree] = await Promise.all([
        git(['ls-files', '-z', '-v', '--stage']), git(['rev-parse', '--shared-index-path']), readTree(target, format),
    ]);
    if (shared.trim()) throw new Error(t('A split Git index is unsupported.'));
    if (!(await regularBytes(index)).equals(before)) throw new Error(t('The Git index changed while it was being read.'));
    const entries = indexEntries(listing, binding.left.length);
    const outside = entries.filter(entry => !inTree(entry.name));
    const conflict = outside.find(entry => entry.stage !== '0');
    if (conflict) throw new Error(t('Conflict outside tree: {0}', conflict.name));
    const base = gitRecords(await git(['ls-tree', '-rz', binding.left]))
        .filter(record => !inTree(record.slice(record.indexOf('\t') + 1)));
    const formatEntry = entry => `${entry.mode} ${entry.mode === '160000' ? 'commit' : 'blob'} ${entry.oid}\t${entry.name}`;
    const staged = gitRecords(await git(['diff', '--cached', '--name-only', '-z', '--no-renames', binding.left, '--']))
        .find(name => !inTree(name));
    if (staged || !same(base, outside.map(formatEntry))) {
        throw new Error(t('The index contains staged changes outside tree.{0}', staged ? t(' Path: {0}', staged) : ''));
    }
    return { state, before, entries, tree };
}

async function stageIndex(git, isolated, index, initial, candidate, staged, format) {
    const files = candidate.files.map(([name]) => path.join(staged, name));
    const written = (await git(['hash-object', '-w', '--no-filters', '--stdin-paths'], files.join('\n') + '\n'))
        .trimEnd().split(/\r?\n/);
    if (!same(written, candidate.files.map(([, info]) => info.oid))) {
        throw new Error(t('The prepared tree changed while Git was writing the blobs.'));
    }
    await fs.writeFile(index, initial.before, { flag: 'wx' });
    const old = [...new Set(initial.entries.filter(entry => inTree(entry.name)).map(entry => entry.name))];
    const remove = old.map(name => '0 ' + '0'.repeat(format === 'sha1' ? 40 : 64) + '\t' + name);
    const add = candidate.files.map(([name, info]) => '100644 ' + info.oid + '\ttree/' + name);
    await isolated(['update-index', '-z', '--index-info'], [...remove, ...add].join('\0') + '\0');
    const outside = initial.entries.filter(entry => !inTree(entry.name)).map(entry => entry.record);
    const entries = indexEntries(await isolated(['ls-files', '-z', '-v', '--stage']), written[0].length);
    const expected = new Map(candidate.files.map(([name, info]) => ['tree/' + name, info.oid]));
    const indexed = entries.filter(entry => inTree(entry.name));
    if (!same(outside, entries.filter(entry => !inTree(entry.name)).map(entry => entry.record)) ||
        indexed.length !== expected.size ||
        indexed.some(entry => entry.stage !== '0' || entry.oid !== expected.get(entry.name))) {
        throw new Error(t('The prepared index differs from Result or contains changed entries outside tree.'));
    }
    return regularBytes(index);
}

async function openRepository(binding, workspace, source) {
    const repo = path.resolve(binding.repo);
    const target = path.join(repo, 'tree');
    const gitDir = path.join(repo, '.git');
    if (overlaps(repo, workspace) || overlaps(repo, path.dirname(source))) {
        throw new Error(t('The repository, working directory and Result must be separate.'));
    }
    await Promise.all([repo, gitDir, workspace, source].map(requireDirectory));
    if ((await stat(repo)).dev !== (await stat(workspace)).dev) throw new Error(t('The tree and its backup must be on the same volume.'));
    const executable = await gitExecutable(repo);
    const git = gitClient(executable, repo);
    const [top, absoluteGit, format, shallow, sparse, split] = (await Promise.all([
        git(['rev-parse', '--show-toplevel']), git(['rev-parse', '--absolute-git-dir']),
        git(['rev-parse', '--show-object-format']), git(['rev-parse', '--is-shallow-repository']),
        git(['config', '--type=bool', '--get', 'core.sparseCheckout'], undefined, [0, 1]),
        git(['config', '--type=bool', '--get', 'core.splitIndex'], undefined, [0, 1]),
    ])).map(value => value.trimEnd());
    if (!samePath(top, repo) || !samePath(absoluteGit, gitDir) || !['sha1', 'sha256'].includes(format) ||
        shallow !== 'false' || sparse === 'true' || split === 'true' || await stat(path.join(gitDir, 'info', 'grafts'))) {
        throw new Error(t('Use a regular local Git repository with full history, a full checkout and an unsplit index.'));
    }
    return { repo, target, gitDir, executable, git, format };
}

const samePath = (a, b) => path.normalize(a).toLowerCase() === b.toLowerCase();

async function mergeTrees(git, format, binding) {
    const trees = await Promise.all([binding.base, binding.left, binding.right].map(async oid => {
        const roots = await git(['ls-tree', '-z', oid]);
        const listing = gitRecords(await git(['ls-tree', '-rz', oid]));
        const insideTree = await git(['ls-tree', '-rzt', oid + ':tree']);
        const { files } = exportEntries(roots, insideTree, format);
        return { listing, files, outside: listing.filter(record => !inTree(record.slice(record.indexOf('\t') + 1))) };
    }));
    if (!same(trees[0].outside, trees[1].outside) || !same(trees[1].outside, trees[2].outside)) {
        throw new Error(t('The merge base or branch tips change files outside tree.'));
    }
    return { left: trees[1], names: [...new Set(trees.flatMap(tree => tree.files.map(file => file.name)))] };
}

async function outsideFiles(git, repo, outside) {
    const names = outside.map(record => {
        if (!/^100644 blob [a-f0-9]+\t/.test(record)) throw new Error(t('Special file outside tree: {0}', record));
        const name = record.slice(record.indexOf('\t') + 1);
        const resolved = path.join(repo, name);
        if (!inside(repo, resolved) || /[<>:"|?*\\\x00-\x1f]/.test(name)) {
            throw new Error(t('Invalid path outside tree: {0}', name));
        }
        return name;
    });
    if (names.length) {
        const attrs = gitRecords(await git(['check-attr', '-z', '--stdin', 'filter'], names.join('\0') + '\0'));
        for (const [index, name] of names.entries()) {
            if (attrs[3 * index] !== name || attrs[3 * index + 1] !== 'filter' ||
                !['unset', 'unspecified'].includes(attrs[3 * index + 2])) {
                throw new Error(t('Git filter outside tree: {0}', name));
            }
        }
    }
    return Promise.all(names.map(async name => digest(await regularBytes(path.join(repo, name)))));
}

async function startMerge({ binding, workspace, proof, recheck, confirm, checkBuffers, validate = async () => {} }) {
    const source = path.resolve(proof.tree);
    const { repo, target, gitDir, git, format } = await openRepository(binding, path.resolve(workspace), source);
    const currentState = async () => {
        await checkGitOperation(gitDir, ['MERGE_HEAD']);
        const refs = await boundRefs(git, binding);
        const base = await mergeBase(git, binding.left, binding.right, format);
        if (base !== binding.base) throw new Error(t('The Git merge base differs from the prepared draft.'));
        if (base === binding.right) throw new Error(t('The current branch already contains the incoming tip.'));
        return refs;
    };
    const refs = await currentState();
    const { left, names } = await mergeTrees(git, format, binding);
    const paths = [...new Set([...names, ...Object.keys(proof.file_hashes)])];
    const invalid = paths.find(name => rulesFile(name) || path.join(target, name).length >= 260);
    if (invalid) throw new Error(t('Unsupported path or attributes file: {0}', invalid));
    const checkProof = async () => {
        const latest = await recheck();
        if (latest.completion_sha256 !== proof.completion_sha256 || !samePath(latest.tree, source)) {
            throw new Error(t('Result changed before the Git merge: {0}', source));
        }
        const tree = await readTree(source, format);
        verifyHashes(tree, latest.file_hashes);
        verifyHashes(tree, proof.file_hashes);
        if (proof.result_file_hashes) {
            verifyHashes(await readTree(path.dirname(source), format), proof.result_file_hashes);
        }
    };
    const inspectPending = async alreadyPending => {
        const state = await inspect(git, gitDir, target, binding, format);
        if (state.state.refs !== refs) throw new Error(t('Git refs changed while the merge was starting.'));
        return { alreadyPending, conflicts: new Set(state.entries.filter(entry => entry.stage !== '0')
            .map(entry => entry.name)).size, left: binding.left, right: binding.right };
    };
    const preflight = async () => {
        await validate(paths);
        const config = gitRecords(await git(['config', '--null', '--name-only', '--list']));
        const unusual = config.find(name => /^(branch\..*\.mergeoptions|merge\.(?!autostash$).*|core\.(worktree|ignorestat)|extensions\.partialclone|remote\..*\.promisor)$/i.test(name));
        if (unusual) throw new Error(t('Unsupported Git setting for this merge: {0}', unusual));
        await attributes(git, binding.left, paths, [binding.base, binding.right], true);
    };
    checkBuffers();
    await checkProof();
    await preflight();
    if (await stat(path.join(gitDir, 'MERGE_HEAD'))) return inspectPending(true);

    const checkClean = async () => {
        await checkGitOperation(gitDir);
        const [listing, shared, tree] = await Promise.all([
            git(['ls-files', '-z', '-v', '--stage']), git(['rev-parse', '--shared-index-path']), readTree(target, format),
        ]);
        const entries = indexEntries(listing, binding.left.length);
        const records = entries.map(({ mode, oid, name }) => `${mode} blob ${oid}\t${name}`);
        if (shared.trim() || entries.some(entry => !entry.record.startsWith('H ') || entry.stage !== '0') ||
            !same(records, left.listing)) {
            throw new Error(t('The Git index differs from HEAD or contains special entries.'));
        }
        const expected = left.files.map(({ name, oid }) => [name, oid]).sort();
        const working = tree.files.map(([name, info]) => [name, info.oid]).sort();
        if (!same(expected, working)) throw new Error(t('The tree directory differs from HEAD or contains extra files.'));
        const outside = await outsideFiles(git, repo, left.outside);
        if (await git(['diff-files', '-z', '--name-only', '--no-ext-diff', '--no-textconv', '--'])) {
            throw new Error(t('Tracked Git files have local changes.'));
        }
        return outside;
    };
    const outside = await checkClean();
    const prompt = t('Start a Git merge without committing?\nRepository: {0}\n{1}: {2}\n{3}: {4}\nMerge base: {5}',
        repo, binding.current, binding.left, binding.selected, binding.right, binding.base);
    if (!await confirm(prompt)) return;

    await checkProof();
    await preflight();
    if (!same(outside, await checkClean()) || await currentState() !== refs) {
        throw new Error(t('The repository changed after confirmation.'));
    }
    checkBuffers();
    await checkGitOperation(gitDir);
    const run = await git(['-c', 'core.hooksPath=NUL', '-c', 'rerere.enabled=false',
        '-c', 'maintenance.auto=false', '-c', 'gc.auto=0', 'merge', '--no-commit', '--no-ff',
        '--no-edit', '--no-verify', '--no-verify-signatures', '--no-autostash', '--no-overwrite-ignore',
        '--strategy=ort', '--', binding.right], undefined, [0, 1], true);
    const diagnostics = [run.stderr.trim(), run.bytes.toString('utf8').trim()].filter(Boolean).join('\n');
    if (!await stat(path.join(gitDir, 'MERGE_HEAD'))) {
        throw new Error(t('Git did not start a pending merge. {0}', diagnostics));
    }
    const started = await inspectPending(false);
    if ((run.code === 1) !== (started.conflicts > 0) || !same(outside, await outsideFiles(git, repo, left.outside))) {
        throw new Error(t('Git left an unsupported merge state. Check the index and working tree. {0}', diagnostics));
    }
    return started;
}

async function transferResult({ binding, workspace, output, proof, recheck, confirm, checkBuffers, log,
    validate = async () => {}, move = moveDirectory }) {
    workspace = path.resolve(workspace);
    output = path.resolve(output);
    const source = path.resolve(proof.tree);
    if (overlaps(output, path.dirname(source)) || path.dirname(output) !== workspace ||
        !path.basename(output).startsWith('transfer-result-')) {
        throw new Error(t('The repository, Result and operation directory must be separate.'));
    }
    const { repo, target, gitDir, executable, git, format } = await openRepository(binding, workspace, source);
    const index = path.join(gitDir, 'index');
    const lockPath = index + '.lock';
    checkBuffers();
    const previous = await inspect(git, gitDir, target, binding, format);
    if (await mergeBase(git, binding.left, binding.right, format) !== binding.base) {
        throw new Error(t('The Git merge base differs from the prepared draft.'));
    }
    const candidate = await readTree(source, format);
    verifyHashes(candidate, proof.file_hashes);
    if (!candidate.files.length) throw new Error(t('Result contains an empty tree: {0}', source));
    const paths = candidate.files.map(([name]) => name);
    const names = [...paths, ...previous.tree.files.map(([name]) => name),
        ...previous.entries.filter(entry => inTree(entry.name)).map(entry => entry.name.slice(5))];
    const invalid = names.find(name => rulesFile(name) || path.join(target, name).length >= 260);
    if (invalid) throw new Error(t('Unsupported path or attributes file: {0}', invalid));
    await validate(names);
    const checkAttributes = () => attributes(git, binding.left, names, [binding.right]);
    await checkAttributes();
    const backup = path.join(output, 'previous');
    const backupMessage = previous.tree.exists ? t('The current tree will be replaced and backed up to {0}', backup) :
        t('The tree directory will be created.');
    const answer = await confirm(t('Transfer the full Result and stage its files for commit in Source Control?' +
        '\nResult: {0}\nDestination directory: {1}\n{2}: {3}\n{4}: {5}\nMerge base: {6}\n{7}',
        path.dirname(source), target, binding.current, binding.left, binding.selected, binding.right, binding.base, backupMessage));
    if (!answer) return;
    checkBuffers();
    const staged = path.join(output, 'publish');
    const savedIndex = path.join(output, 'previous.index');
    const tempIndex = path.join(output, 'result.index');
    await requireDirectory(workspace);
    await fs.mkdir(output);
    await fs.mkdir(staged);
    for (const name of paths) {
        const file = path.join(staged, name);
        await fs.mkdir(path.dirname(file), { recursive: true });
        await requireDirectory(path.dirname(file));
        await fs.copyFile(path.join(source, name), file, constants.COPYFILE_EXCL);
    }
    verifyHashes(await readTree(staged, format), proof.file_hashes);
    const checkSource = async () => {
        if (proof.result_file_hashes) {
            verifyHashes(await readTree(path.dirname(source), format), proof.result_file_hashes);
        } else {
            const latest = await recheck();
            if (latest.completion_sha256 !== proof.completion_sha256 || !samePath(latest.tree, source)) {
                throw new Error(t('Result changed before transfer: {0}', source));
            }
            verifyHashes(candidate, latest.file_hashes);
            verifyHashes(await readTree(source, format), proof.file_hashes);
        }
    };
    await checkSource();

    const sameInitial = current => same(current.state, previous.state) && current.before.equals(previous.before) &&
        same(current.tree, previous.tree);
    const isolated = gitClient(executable, repo, tempIndex);
    let lock;
    let lockInfo;
    let committed = false;
    let movedOld = false;
    let installed = false;
    try {
        lock = await fs.open(lockPath, 'wx');
        lockInfo = await lock.stat({ bigint: true });
        if (!sameInitial(await inspect(git, gitDir, target, binding, format, true))) {
            throw new Error(t('Git, the index or the working tree changed after confirmation.'));
        }
        await fs.writeFile(savedIndex, previous.before, { flag: 'wx' });
        const nextIndex = await stageIndex(git, isolated, tempIndex, previous, candidate, staged, format);
        await lock.writeFile(nextIndex);
        await lock.sync();
        await validate(names);
        await checkAttributes();
        if (!sameInitial(await inspect(git, gitDir, target, binding, format, true))) {
            throw new Error(t('Git, the index or the working tree changed before installation.'));
        }
        checkBuffers();
        log(t('Installing: {0}\nTree backup: {1}\nIndex backup: {2}\nPrepared index: {3}', target, backup, savedIndex, tempIndex));
        if (previous.tree.exists) {
            await move(target, backup);
            movedOld = true;
            if (!same(await readTree(backup, format), previous.tree)) {
                throw new Error(t('The working tree changed while it was being moved to the backup.'));
            }
        }
        await move(staged, target);
        installed = true;
        await checkAttributes();
        if (await isolated(['diff', '--no-ext-diff', '--name-only', '-z', '--', 'tree'])) {
            throw new Error(t('Git reports unstaged changes in the installed tree.'));
        }
        await checkSource();
        verifyHashes(await readTree(target, format), proof.file_hashes);
        if (!same(await pending(git, gitDir, binding, true), previous.state) ||
            !(await regularBytes(index)).equals(previous.before) ||
            !(await regularBytes(lockPath)).equals(nextIndex)) {
            throw new Error(t('Git or the index changed during installation.'));
        }
        checkBuffers();
        await lock.close();
        await fs.rename(lockPath, index);
        committed = true;
    } catch (error) {
        try {
            if (installed) await move(target, staged);
            if (movedOld) await move(backup, target);
        } catch (restore) {
            throw new Error(t('Could not transfer {0}: {1}. Recovery failed: {2}. Tree backup: {3}. Prepared tree: {4}. ' +
                'Indexes: {5} and {6}. Compare the tree and index with Result before committing.',
                target, error.message, restore.message, backup, staged, savedIndex, tempIndex));
        }
        throw new Error(t('Could not transfer {0}: {1}. Operation directory: {2}.', target, error.message, output));
    } finally {
        if (lock && !committed) {
            await lock.close();
            const info = await stat(lockPath);
            if (info && info.ino === lockInfo?.ino && info.dev === lockInfo.dev) await fs.unlink(lockPath);
        }
    }
    return { target, backup: movedOld ? backup : null, head: binding.left, incoming: binding.right,
        files: paths.length, output };
}

module.exports = { startMerge, transferResult, openRepository, regularBytes, indexEntries, stageIndex };
