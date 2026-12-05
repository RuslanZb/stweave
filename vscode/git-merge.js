'use strict';

const { t } = require('./i18n');

const fs = require('node:fs/promises');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { inside, stat, requireDirectory, gitExecutable, gitClient, gitRecords, checkGitOperation,
    readTree, verifyHashes, moveDirectory } = require('./git-export');

const validOid = (oid, format) => /^[a-f0-9]+$/.test(oid) && oid.length === (format === 'sha1' ? 40 : 64);

function parseEntry(record, format) {
    const match = /^([0-7]{6}) (tree|blob|commit) ([a-f0-9]+)\t([^\0]+)$/s.exec(record);
    if (!match || !validOid(match[3], format)) throw new Error(t('Invalid Git entry: {0}', record));
    const [, mode, type, oid, name] = match;
    return { mode, type, oid, name };
}

function exportEntries(rootListing, listing, format) {
    const roots = gitRecords(rootListing).map(record => parseEntry(record, format))
        .filter(entry => entry.name.toLowerCase() === 'tree');
    if (roots.length !== 1 || roots[0].name !== 'tree' || roots[0].mode !== '040000' || roots[0].type !== 'tree') {
        throw new Error(t('The commit must contain one regular tree directory named tree.'));
    }
    const aliases = new Set();
    const directories = new Set();
    const parents = new Set();
    const files = [];
    for (const record of gitRecords(listing)) {
        const { mode, type, oid, name } = parseEntry(record, format);
        const alias = name.normalize('NFC').toLowerCase();
        const parts = name.split('/');
        if (parts.some(part => !part || /^[.]{1,2}$/.test(part) || /^\.git$/i.test(part) ||
            /^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³]|conin\$|conout\$)(?:\.|$)/i.test(part.split('.')[0].trimEnd()) ||
            /[<>:"|?*\\\x00-\x1f]|[ .]$/.test(part) || part.length > 255 ||
            (part.includes('~') && !/^[^~]+~[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(part))) ||
            aliases.has(alias)) {
            throw new Error(t('Invalid or ambiguous Git path: {0}', name));
        }
        aliases.add(alias);
        if (mode === '040000' && type === 'tree') {
            directories.add(name);
        } else if (mode === '100644' && type === 'blob') {
            files.push({ name, oid });
        } else {
            throw new Error(t('Unsupported Git mode for {0}: {1}', name, mode));
        }
        if (parts.length > 1) parents.add(path.posix.dirname(name));
    }
    if (!files.length || [...parents].some(name => !directories.has(name)) ||
        [...directories].some(name => !parents.has(name))) {
        throw new Error(t('The Git export has missing or empty directories.'));
    }
    return { files, directories };
}

async function extract(git, oid, format, root) {
    const rootListing = await git(['ls-tree', '-z', oid]);
    const directory = gitRecords(rootListing).map(record => parseEntry(record, format))
        .find(entry => entry.name === 'tree' && entry.mode === '040000' && entry.type === 'tree');
    const { files, directories } = exportEntries(rootListing,
        directory ? await git(['ls-tree', '-rzt', directory.oid]) : '', format);
    await fs.mkdir(root);
    for (const name of [...directories].sort()) {
        const target = path.join(root, name);
        if (target.length >= 260) throw new Error(t('The export path is too long: {0}', target));
        await fs.mkdir(target);
        await requireDirectory(target);
    }
    const { bytes } = await git(['cat-file', '--batch'], files.map(file => file.oid).join('\n') + '\n', [0], true);
    let offset = 0;
    for (const { name, oid } of files) {
        const target = path.join(root, name);
        const newline = bytes.indexOf(10, offset);
        const match = newline >= 0 && /^([a-f0-9]+) blob ([0-9]+)$/.exec(bytes.toString('ascii', offset, newline));
        const end = match ? newline + 1 + Number(match[2]) : -1;
        if (!match || match[1] !== oid || end < newline + 1 || bytes[end] !== 10 || target.length >= 260) {
            throw new Error(t('Invalid Git blob bytes or path: {0}', name));
        }
        const raw = bytes.subarray(newline + 1, end);
        if (createHash(format).update(`blob ${raw.length}\0`).update(raw).digest('hex') !== oid) {
            throw new Error(t('Git blob hash mismatch: {0}', name));
        }
        await requireDirectory(path.dirname(target));
        await fs.writeFile(target, raw, { flag: 'wx' });
        offset = end + 1;
    }
    if (offset !== bytes.length) throw new Error(t('Git cat-file returned extra data.'));
}

async function localBranches(repo, workspace) {
    repo = path.resolve(repo);
    if (inside(repo, workspace) || inside(workspace, repo)) {
        throw new Error(t('The STWeave working directory and repository must be separate.'));
    }
    const gitDir = path.join(repo, '.git');
    await Promise.all([requireDirectory(repo), requireDirectory(gitDir), requireDirectory(workspace)]);
    const git = gitClient(await gitExecutable(repo), repo);
    const idle = async () => {
        try {
            await checkGitOperation(gitDir);
        } catch (error) {
            throw new Error(t('Prepare a separate draft before starting the Git merge. {0}', error.message));
        }
    };
    await idle();
    const [top, absoluteGit, format, shallow] = (await Promise.all([
        git(['rev-parse', '--show-toplevel']), git(['rev-parse', '--absolute-git-dir']),
        git(['rev-parse', '--show-object-format']), git(['rev-parse', '--is-shallow-repository']),
    ])).map(value => value.trimEnd());
    if (path.normalize(top).toLowerCase() !== repo.toLowerCase() ||
        path.normalize(absoluteGit).toLowerCase() !== gitDir.toLowerCase() ||
        !['sha1', 'sha256'].includes(format) || shallow !== 'false' ||
        await stat(path.join(gitDir, 'info', 'grafts'))) {
        throw new Error(t('Select the root of a regular local Git repository with full history: {0}', repo));
    }
    async function refs() {
        await idle();
        const current = (await git(['symbolic-ref', '-q', 'HEAD'], undefined, [0, 1])).trimEnd();
        const listing = await git(['for-each-ref', '--format=%(objectname)%09%(refname)', 'refs/heads/']);
        const branches = new Map();
        for (const line of listing.trimEnd().split(/\r?\n/).filter(Boolean)) {
            const [oid, ref] = line.split('\t');
            if (!validOid(oid, format) || !ref?.startsWith('refs/heads/')) {
                throw new Error(t('Invalid local Git branch: {0}', line));
            }
            branches.set(ref, oid);
        }
        if (!branches.has(current)) throw new Error(t('Check out a local branch that has a commit.'));
        return { current, branches };
    }
    return { repo, git, format, refs, ...await refs() };
}

async function mergeBase(git, left, right, format) {
    const result = (await git(['merge-base', '--all', left, right], undefined, [0, 1])).trim();
    if (!validOid(result, format)) throw new Error(t('Exactly one Git merge base is required. Found: {0}', result || '0'));
    return result;
}

async function prepareMerge(repository, selected, output, worker) {
    const { repo, git, format, refs, current, branches } = repository;
    const left = branches.get(current);
    const right = branches.get(selected);
    if (!right || current === selected) throw new Error(t('Select a second local branch.'));
    async function checkRefs() {
        const latest = await refs();
        if (latest.current !== current || latest.branches.get(current) !== left || latest.branches.get(selected) !== right) {
            throw new Error(t('The selected branch tips changed. Prepare the draft again.'));
        }
    }
    await checkRefs();
    const base = await mergeBase(git, left, right, format);
    await worker('mergeTarget', { repo, output });
    const stage = await fs.mkdtemp(path.join(path.dirname(output), 'merge-'));
    const inputs = { base: path.join(stage, 'b'), left: path.join(stage, 'l'), right: path.join(stage, 'r') };
    const labels = { base, left: current.slice(11), right: selected.slice(11) };
    try {
        for (const [side, oid] of Object.entries({ base, left, right })) {
            try {
                await extract(git, oid, format, inputs[side]);
            } catch (error) {
                throw new Error(labels[side] + ' — ' + error.message);
            }
        }
        const proof = await worker('mergeProof', { repo, output, stage, inputs, labels });
        for (const [side, input] of Object.entries(inputs)) {
            verifyHashes(await readTree(input, format), proof.hashes[side]);
        }
        const packageRoot = path.join(stage, 'package');
        await fs.mkdir(packageRoot);
        const draft = path.join(packageRoot, 'tree');
        const source = proof.hardware || 'base';
        const expected = { ...proof.hashes[source] };
        const conflicts = [];
        const edits = new Map();
        const leftPaths = new Set(proof.edits.left);
        const rightPaths = new Set(proof.edits.right);
        for (const relative of [...new Set([...leftPaths, ...rightPaths])].sort()) {
            if (!Object.hasOwn(expected, relative)) throw new Error(t('The draft base is missing an ST implementation: {0}', relative));
            if (!leftPaths.has(relative) || !rightPaths.has(relative) ||
                proof.hashes.left[relative] === proof.hashes.right[relative]) {
                edits.set(relative, leftPaths.has(relative) ? 'left' : 'right');
                continue;
            }
            const directory = 'conflict-' + (conflicts.length + 1);
            const copies = path.join(packageRoot, directory);
            await fs.mkdir(copies);
            const variants = {};
            for (const [side, root] of Object.entries(inputs)) {
                const file = path.join(copies, side + '.st');
                await fs.writeFile(file, await readVerified(root, relative, proof.hashes[side]), { flag: 'wx' });
                variants[side] = file;
            }
            const { bytes, code } = await git(['merge-file', '--stdout', '--diff3',
                '-L', labels.left, '-L', 'base', '-L', labels.right, variants.left, variants.base, variants.right],
            undefined, Array.from({ length: 128 }, (_, i) => i), true);
            if (code > 0) {
                const saved = side => path.join(output, directory, side + '.st');
                conflicts.push({ path: relative, base: saved('base'), left: saved('left'), right: saved('right'),
                    hashes: Object.fromEntries(Object.keys(inputs).map(side => [side, proof.hashes[side][relative]])),
                    result: path.join(output, 'tree', relative) });
            } else {
                for (const file of Object.values(variants)) await fs.unlink(file);
                await fs.rmdir(copies);
            }
            edits.set(relative, bytes);
        }
        await fs.mkdir(draft);
        for (const name of Object.keys(expected).sort()) {
            const edit = edits.get(name);
            const side = typeof edit === 'string' ? edit : source;
            const raw = Buffer.isBuffer(edit) ? edit : await readVerified(inputs[side], name, proof.hashes[side]);
            const file = path.join(draft, name);
            if (path.join(output, 'tree', name).length >= 260) throw new Error(t('The draft path is too long: {0}', name));
            await fs.mkdir(path.dirname(file), { recursive: true });
            await requireDirectory(path.dirname(file));
            await fs.writeFile(file, raw, { flag: 'wx' });
            expected[name] = sha256(raw);
        }
        verifyHashes(await readTree(draft, format), expected);
        const descriptor = await worker('mergeDraft', { repo, output, stage, draft, expected });
        await checkRefs();
        await requireDirectory(packageRoot);
        await requireDirectory(path.dirname(output));
        await moveDirectory(packageRoot, output);
        const hardware = proof.hardware ? {
            branch: labels[source], implementation: proof.edits[source === 'left' ? 'right' : 'left'][0],
        } : null;
        return { draft: { ...descriptor, tree: path.join(output, 'tree') }, conflicts, conflict: conflicts[0] || null,
            base, left, right, hardware,
            binding: { repo, current, selected, base, left, right },
            mergeDraft: { expected, editable: conflicts.map(conflict => conflict.path) } };
    } finally {
        // Only remove our fresh temporary directory; retain an already published draft.
        await requireDirectory(stage);
        await fs.rm(stage, { recursive: true });
    }
}

const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');

async function readVerified(root, name, hashes) {
    const target = path.join(root, name);
    await requireDirectory(path.dirname(target));
    const info = await stat(target);
    if (!info?.isFile() || info.nlink !== 1n) throw new Error(t('The export file became a link: {0}', target));
    const bytes = await fs.readFile(target);
    if (sha256(bytes) !== hashes[name]) throw new Error(t('The export changed while it was being read: {0}', target));
    return bytes;
}

async function conflictInputs(conflict, dirty) {
    const inputs = {};
    for (const side of ['base', 'left', 'right']) {
        const file = conflict[side];
        if (dirty(file)) throw new Error(t('A Merge Editor input has unsaved changes: {0}', file));
        const name = path.basename(file);
        const raw = await readVerified(path.dirname(file), name, { [name]: conflict.hashes[side] });
        inputs[side] = raw.toString('utf8');
    }
    return inputs;
}

module.exports = { localBranches, prepareMerge, mergeBase, exportEntries, conflictInputs };
