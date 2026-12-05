'use strict';

const { t } = require('./i18n');

const fs = require('node:fs/promises');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { requireDirectory, gitExecutable, gitClient, gitRecords } = require('./git-export');
const { exportEntries } = require('./git-merge');

async function repositoryRoot(folder) {
    await requireDirectory(folder);
    const git = gitClient(await gitExecutable(folder), folder);
    const root = path.normalize((await git(['rev-parse', '--show-toplevel'])).trimEnd());
    await requireDirectory(root);
    return root;
}

async function readTip(repo) {
    await Promise.all([requireDirectory(repo), requireDirectory(path.join(repo, '.git'))]);
    const git = gitClient(await gitExecutable(repo), repo);
    const [absoluteGit, format, ref] = (await Promise.all([
        git(['rev-parse', '--absolute-git-dir']), git(['rev-parse', '--show-object-format']),
        git(['symbolic-ref', '-q', 'HEAD'], undefined, [0, 1]),
    ])).map(value => value.trimEnd());
    if (path.relative(absoluteGit, path.join(repo, '.git')) !== '' || !['sha1', 'sha256'].includes(format)) {
        throw new Error(t('A regular local Git repository is required: {0}', repo));
    }
    if (!ref.startsWith('refs/heads/')) throw new Error(t('Select a local Git branch for comparison.'));
    const result = await git(['rev-parse', '--verify', '--quiet', ref + '^{commit}'], undefined, [0, 1], true);
    const head = result.code === 0 ? result.bytes.toString('ascii').trim() : null;
    if (!head && (await git(['show-ref', '--exists', ref], undefined, [0, 2], true)).code !== 2) {
        throw new Error(t('Could not read the commit for branch {0}', ref));
    }
    return { branch: ref.slice(11), head, format };
}

async function readHead(repo) {
    const tip = await readTip(repo);
    const entries = [];
    if (tip.head) {
        const git = gitClient(await gitExecutable(repo), repo);
        const listing = await git(['ls-tree', '-z', tip.head]);
        if (gitRecords(listing).some(record => record.slice(record.indexOf('\t') + 1).toLowerCase() === 'tree')) {
            const recursive = await git(['ls-tree', '-rzt', tip.head + ':tree']);
            for (const { name, oid } of exportEntries(listing, recursive, tip.format).files) entries.push([name, oid]);
        }
    }
    return { ...tip, entries };
}

function compareFiles(entries, files) {
    const previous = new Map(entries);
    const next = new Map(files.map(([name, file]) => [name, file.oid]));
    const changes = [];
    for (const name of [...new Set([...previous.keys(), ...next.keys()])].sort()) {
        if (previous.get(name) === next.get(name)) continue;
        changes.push({ name, status: !previous.has(name) ? 'added' : !next.has(name) ? 'removed' : 'modified' });
    }
    return changes;
}

async function blob(repo, oid, format) {
    const git = gitClient(await gitExecutable(repo), repo);
    const size = Number((await git(['cat-file', '-s', oid])).trim());
    if (!Number.isSafeInteger(size) || size < 0) throw new Error(t('Invalid Git blob size: {0}', oid));
    const { bytes } = await git(['cat-file', 'blob', oid], undefined, [0], true, Math.max(4096, size + 1));
    const actual = createHash(format).update('blob ' + bytes.length + '\0').update(bytes).digest('hex');
    if (actual !== oid) throw new Error(t('Git blob contents changed: {0}', oid));
    return bytes;
}

async function newWorkspace(repo) {
    const parent = path.dirname(repo);
    if (parent === repo) throw new Error(t('Use a repository in its own directory on disk.'));
    await requireDirectory(parent);
    return fs.mkdtemp(path.join(parent, 'cg-'));
}

module.exports = { repositoryRoot, readHead, readTip, compareFiles, blob, newWorkspace };
