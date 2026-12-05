'use strict';

const temp = require('./git-environment.cjs');

const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const test = require('node:test');
const { execFileSync } = require('node:child_process');
const { localBranches, prepareMerge, conflictInputs } = require('../vscode/git-merge');
const { readTree } = require('../vscode/git-export');

test('preserves independent and identical edits alongside two separate verified conflicts', async (t) => {
    const root = await fs.mkdtemp(path.join(temp, 'codesys-merge-'));
    t.after(() => fs.rm(root, { recursive: true, force: true }));
    const repo = path.join(root, 'repo');
    const work = path.join(root, 'work');
    await fs.mkdir(repo);
    await fs.mkdir(work);
    const git = (...args) => execFileSync('git.exe', ['-C', repo, ...args], { windowsHide: true });
    git('init', '-qb', 'base', '--template=');
    git('config', 'core.hooksPath', 'NUL');
    git('config', 'core.autocrlf', 'false');
    git('config', 'user.name', 'Demo');
    git('config', 'user.email', 'demo@example.invalid');
    const names = ['A', 'B', 'C', 'D', 'E'].map(s => s + '/implementation.st');
    const edits = { left: names.slice(0, 4), right: [names[0], names[1], names[2], names[4]] };
    for (const side of ['base', 'left', 'right']) {
        if (side !== 'base') git('switch', '-qc', side, 'base');
        for (const name of edits[side] || names) {
            const file = path.join(repo, 'tree', name);
            await fs.mkdir(path.dirname(file), { recursive: true });
            await fs.writeFile(file, name === names[2] && side !== 'base' ? 'same\n' : side + '\n');
        }
        git('add', '--', 'tree');
        git('commit', '-qm', side);
    }
    git('switch', '-q', 'left');
    const repository = await localBranches(repo, work);
    const draft = await prepareMerge(repository, 'refs/heads/right', path.join(work, 'merge-draft-test'),
        async (action, fields) => {
            if (action !== 'mergeProof') return {};
            const hashes = {};
            for (const [side, root] of Object.entries(fields.inputs)) {
                hashes[side] = Object.fromEntries((await readTree(root, 'sha1')).files.map(([n, f]) => [n, f.sha256]));
            }
            return { edits, hashes };
        });
    assert.deepEqual(draft.mergeDraft.editable, names.slice(0, 2));
    assert.deepEqual(draft.conflicts.map(c => c.path), names.slice(0, 2));
    for (const conflict of draft.conflicts) {
        assert.deepEqual(await conflictInputs(conflict, () => false), { base: 'base\n', left: 'left\n', right: 'right\n' });
        assert.match(await fs.readFile(conflict.result, 'utf8'), /^<<<<<<< /m);
    }
    for (const [name, expected] of [[names[2], 'same'], [names[3], 'left'], [names[4], 'right']]) {
        assert.equal(await fs.readFile(path.join(draft.draft.tree, name), 'utf8'), expected + '\n');
    }
    const [first, second] = draft.conflicts;
    await fs.writeFile(first.result, 'reviewed\n');
    await assert.rejects(conflictInputs(second, file => file === second.left), /unsaved/);
    await fs.writeFile(second.right, 'tampered\n');
    await assert.rejects(conflictInputs(second, () => false), /changed/);
    assert.equal(await fs.readFile(first.result, 'utf8'), 'reviewed\n');
    assert.equal(git('status', '--porcelain').length, 0);
    assert.equal(git('remote').length, 0);
});
