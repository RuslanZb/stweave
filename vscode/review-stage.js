'use strict';

const { t } = require('./i18n');

const fs = require('node:fs/promises');
const { constants } = require('node:fs');
const { createHash } = require('node:crypto');
const path = require('node:path');
const { inside, stat, requireDirectory, gitClient, gitRecords, checkGitOperation, readTree, stagedBlobHash,
    verifyHashes, moveDirectory } = require('./git-export');
const { openRepository, regularBytes, indexEntries, stageIndex } = require('./git-transfer');

const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const same = (left, right) => JSON.stringify(left) === JSON.stringify(right);
const attributeTemplate = '/tree/** -text -filter -ident -working-tree-encoding -eol -crlf\n' +
    '/tree/**/*.st diff\n/tree/**/*.project -diff\n';
const attributeHelp = t('Add these rules to the root .gitattributes and commit them:\n{0}Then show changes again.', attributeTemplate);

async function readIndex(index) {
    return await stat(index) ? regularBytes(index) : null;
}

function equalIndex(left, right) {
    return left === null ? right === null : right !== null && left.equals(right);
}

async function checkRef(git, branch, head) {
    const current = (await git(['symbolic-ref', '-q', 'HEAD'], undefined, [0, 1])).trimEnd();
    const commit = (await git(['rev-parse', '--verify', '--quiet', 'HEAD^{commit}'], undefined, [0, 1])).trimEnd();
    if (current !== branch || (commit || null) !== head) {
        throw new Error(t('The branch or HEAD changed. Show changes again.'));
    }
}

async function inspectIndex(git, index, format, head) {
    const before = await readIndex(index);
    const [listing, base, shared] = await Promise.all([
        git(['ls-files', '-z', '-v', '--stage']),
        head ? git(['ls-tree', '-rz', head]) : '',
        git(['rev-parse', '--shared-index-path']),
    ]);
    if (shared.trim()) throw new Error(t('A split Git index is unsupported.'));
    if (!equalIndex(before, await readIndex(index))) throw new Error(t('The Git index changed during the read.'));
    const entries = indexEntries(listing, format === 'sha1' ? 40 : 64);
    const indexed = entries.map(({ mode, oid, name }) =>
        mode + ' ' + (mode === '160000' ? 'commit' : 'blob') + ' ' + oid + '\t' + name);
    if (entries.some(entry => entry.stage !== '0') || !same(indexed, gitRecords(base))) {
        throw new Error(t('The index already contains changes. Review them in Source Control first.'));
    }
    return { before, entries };
}

async function checkRules(git, sources, names) {
    const files = names.map(name => 'tree/' + name);
    const rules = ['filter', 'working-tree-encoding', 'ident', 'text', 'crlf', 'eol'];
    const input = files.join('\0') + '\0';
    for (const source of sources) {
        const records = gitRecords(await git(['check-attr', ...source, '-z', '--stdin', ...rules], input));
        if (records.length !== files.length * rules.length * 3) throw new Error(t('Incomplete response from git check-attr.'));
        for (let offset = 0; offset < records.length; offset += 3) {
            const [file, rule, value] = records.slice(offset, offset + 3);
            if (value !== 'unset' && !(value === 'unspecified' && ['crlf', 'eol'].includes(rule))) {
                throw new Error(t('Git attribute for {0}: {1}={2}. {3}', file, rule, value, attributeHelp));
            }
        }
    }
}

async function checkAttributes(git, head, names) {
    await checkRules(git, [[], ['--cached'], ['--source=' + head]], names);
    const input = names.map(name => 'tree/' + name).join('\0') + '\0';
    const ignored = gitRecords(await git(['check-ignore', '--no-index', '-z', '--stdin'], input, [0, 1]));
    if (ignored.length) throw new Error(t('Git ignores the export path: {0}', ignored[0]));
}

async function checkCommittedRules(git, executable, head, names, output) {
    const [entry] = gitRecords(await git(['ls-tree', '-z', head, '--', '.gitattributes']));
    if (!/^100644 blob [a-f0-9]+\t\.gitattributes$/.test(entry || '')) throw new Error(attributeHelp);
    const { bytes } = await git(['cat-file', 'blob', head + ':.gitattributes'], undefined, [0], true);
    // Rules below tree/ are prohibited. The root file is the only committed attributes
    // source applicable here. Git itself evaluates its patterns with no machine-specific rules.
    const directory = path.join(output, 'attributes');
    await fs.mkdir(directory);
    const portable = gitClient(executable, directory, undefined, true);
    await portable(['init', '--quiet', '--template=', '.']);
    await fs.writeFile(path.join(directory, '.gitattributes'), bytes, { flag: 'wx' });
    await checkRules(portable, [[]], names);
}

// Read the blobs via stage-0 path names in the exact index that will be installed.
// Bound each batch by its input sizes so an ordinary multi-file export can exceed the Git client's output limit.
async function verifyStageBytes(git, candidate, source, hashLargeBlob) {
    let batch = [];
    let size = 0;
    async function verifyBatch() {
        const input = batch.map(([name]) => ':tree/' + name).join('\n') + '\n';
        const { bytes } = await git(['cat-file', '--batch'], input, [0], true);
        let offset = 0;
        for (const [name, info] of batch) {
            const newline = bytes.indexOf(10, offset);
            const match = newline >= 0 && /^([a-f0-9]+) blob (\d+)$/.exec(bytes.toString('ascii', offset, newline));
            const end = match ? newline + 1 + Number(match[2]) : -1;
            if (!match || match[1] !== info.oid || bytes[end] !== 10 ||
                digest(bytes.subarray(newline + 1, end)) !== info.sha256) {
                throw new Error(t('Staged bytes differ from the reviewed file: {0}', name));
            }
            offset = end + 1;
        }
        if (offset !== bytes.length) throw new Error(t('Git cat-file returned extra bytes.'));
        batch = [];
        size = 0;
    }
    for (const entry of candidate.files) {
        const length = (await fs.stat(path.join(source, entry[0]))).size + 96;
        if (batch.length && size + length > 16 * 1024 * 1024) await verifyBatch();
        if (length > 16 * 1024 * 1024) {
            if (await hashLargeBlob(entry[0]) !== entry[1].sha256) {
                throw new Error(t('Staged bytes differ from the reviewed file: {0}', entry[0]));
            }
            continue;
        }
        batch.push(entry);
        size += length;
    }
    if (batch.length) await verifyBatch();
}

async function stageReviewed({ repo, workspace, project, branch, head, tree, fileHashes, projectHash,
    checkBuffers = () => {}, validate = async () => {}, log = () => {} }) {
    workspace = path.resolve(workspace);
    const source = path.resolve(tree);
    const projectPath = path.resolve(project);
    if (!inside(workspace, source) || source === workspace || inside(source, projectPath)) {
        throw new Error(t('A separate verified export in the working directory is required.'));
    }
    const repository = await openRepository({ repo }, workspace, source);
    const { git, format, target, gitDir, executable } = repository;
    if (inside(target, projectPath) || inside(gitDir, projectPath)) {
        throw new Error(t('The source .project overlaps the destination directory.'));
    }
    const ref = branch.startsWith('refs/heads/') ? branch : 'refs/heads/' + branch;
    const index = path.join(gitDir, 'index');
    const lockPath = index + '.lock';
    const candidate = await readTree(source, format);
    verifyHashes(candidate, fileHashes);
    if (!candidate.files.length) throw new Error(t('The reviewed export is empty.'));
    const checkProject = async () => {
        if (digest(await regularBytes(projectPath)) !== projectHash) {
            throw new Error(t('The source .project changed. Show changes again.'));
        }
    };
    checkBuffers();
    await Promise.all([checkRef(git, ref, head), checkProject(), checkGitOperation(gitDir)]);
    if (!head) throw new Error(t('The branch has no commits yet. {0}', attributeHelp));
    const initial = await inspectIndex(git, index, format, head);
    const previous = await readTree(target, format);
    const existing = new Map(initial.entries.filter(entry => entry.name.startsWith('tree/'))
        .map(entry => [entry.name.slice(5), entry.oid]));
    if (existing.size !== previous.files.length ||
        previous.files.some(([name, info]) => existing.get(name) !== info.oid)) {
        throw new Error(t('The working tree directory differs from HEAD or contains unexpected files.'));
    }
    const paths = [...new Set([...existing.keys(), ...candidate.files.map(([name]) => name)])];
    const invalid = paths.find(name => /(?:^|\/)(?:\.gitattributes|\.gitignore)$/i.test(name) ||
        path.join(target, name).length >= 260);
    if (invalid) throw new Error(t('Unsupported path in tree: {0}', invalid));
    const validateTarget = async () => {
        const existing = previous.files.length > 0;
        const receipt = await validate(paths, existing);
        if (existing) {
            if (!receipt?.file_hashes) throw new Error(t('Verification of the existing tree export is missing.'));
            verifyHashes(previous, receipt.file_hashes);
        }
    };
    await validateTarget();
    const output = await fs.mkdtemp(path.join(workspace, 'prepare-'));
    await checkCommittedRules(git, executable, head, paths, output);
    await checkAttributes(git, head, paths);
    const staged = path.join(output, 'publish');
    const backup = path.join(output, 'previous');
    const tempIndex = path.join(output, 'review.index');
    const isolatedGit = gitClient(executable, repository.repo, tempIndex);
    const isolated = (args, ...rest) => isolatedGit(['-c', 'core.hooksPath=NUL', ...args], ...rest);
    await fs.mkdir(staged);
    for (const [name] of candidate.files) {
        const file = path.join(staged, name);
        await fs.mkdir(path.dirname(file), { recursive: true });
        await requireDirectory(path.dirname(file));
        await fs.copyFile(path.join(source, name), file, constants.COPYFILE_EXCL);
    }
    verifyHashes(await readTree(staged, format), fileHashes);
    const nextIndex = await stageIndex(git, isolated, tempIndex, initial, candidate, staged, format);
    await verifyStageBytes(isolated, candidate, staged,
        name => stagedBlobHash(executable, repository.repo, tempIndex, name));
    const checkState = async () => {
        await Promise.all([checkGitOperation(gitDir, ['index.lock']), checkRef(git, ref, head), checkProject()]);
        if (!equalIndex(initial.before, await readIndex(index))) throw new Error(t('The Git index changed after verification.'));
        verifyHashes(await readTree(source, format), fileHashes);
        checkBuffers();
    };
    let lock;
    let lockInfo;
    let installed = false;
    let moved = false;
    let committed = false;
    try {
        lock = await fs.open(lockPath, 'wx');
        lockInfo = await lock.stat({ bigint: true });
        await lock.writeFile(nextIndex);
        await lock.sync();
        if (initial.before !== null) await fs.writeFile(path.join(output, 'previous.index'), initial.before, { flag: 'wx' });
        log(t('Staging the reviewed export: {0}', output));
        await validateTarget();
        await checkState();
        if (!same(previous, await readTree(target, format))) throw new Error(t('The working tree changed after verification.'));
        if (previous.exists) {
            await moveDirectory(target, backup);
            moved = true;
            if (!same(previous, await readTree(backup, format))) throw new Error(t('The tree changed during backup.'));
        }
        await moveDirectory(staged, target);
        installed = true;
        await checkAttributes(git, head, paths);
        verifyHashes(await readTree(target, format), fileHashes);
        if (await isolated(['diff', '--name-only', '-z', '--no-ext-diff', '--no-textconv', '--', 'tree'])) {
            throw new Error(t('Git reports unstaged changes in the replacement tree.'));
        }
        if (!(await regularBytes(lockPath)).equals(nextIndex)) throw new Error(t('The prepared Git index changed.'));
        await checkState();
        await lock.close();
        await fs.rename(lockPath, index);
        committed = true;
    } catch (error) {
        try {
            if (installed) await moveDirectory(target, staged);
            if (moved) await moveDirectory(backup, target);
        } catch (restore) {
            throw new Error(t('Staging failed: {0}. Could not restore {1}: {2}. Original tree backup: {3}. Prepared files: {4}', error.message, target, restore.message, backup, staged));
        }
        throw new Error(t('Could not stage {0}: {1}. Operation directory: {2}', target, error.message, output));
    } finally {
        if (lock && !committed) {
            await lock.close();
            const info = await stat(lockPath);
            if (info && lockInfo && info.ino === lockInfo.ino && info.dev === lockInfo.dev) await fs.unlink(lockPath);
        }
    }
    return { target, head, branch, files: candidate.files.length, backup: moved ? backup : null, output };
}

module.exports = { stageReviewed, attributeTemplate };
