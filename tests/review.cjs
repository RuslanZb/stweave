'use strict';

const temp = require('./git-environment.cjs');

const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const fs = require('node:fs/promises');
const { existsSync, readFileSync } = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { repositoryRoot, readHead, compareFiles, blob } = require('../vscode/review-head');
const { readTree } = require('../vscode/git-export');
const { stageReviewed } = require('../vscode/review-stage');

const local = temp;
const declaration = 'objects/Main/declaration.st';
const implementation = 'objects/Main/implementation.st';
const snapshot = '.native/baseline.project';
const obsolete = 'objects/Old/meta.json';
const windows = { skip: process.platform !== 'win32' };
const portableAttributes = '/tree/** -text -filter -ident -working-tree-encoding -crlf -eol\n' +
    '/tree/**/*.st diff\n/tree/**/*.project -diff\n';
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const projectBytes = Buffer.from([0, 0x80, 0xff, 13, 10, 0]);
const reviewed = new Map([
    [snapshot, projectBytes],
    [declaration, Buffer.from('\uFEFFPROGRAM Main\r\n')],
    [implementation, Buffer.from('// проверенная реализация\r\ncount := 2;\n')],
    ['hardware/ethercat.xml', Buffer.from('<module id="2"/>\r\n')],
]);

async function write(root, relative, bytes) {
    const file = path.join(root, relative);
    await fs.mkdir(path.dirname(file), { recursive: true });
    await fs.writeFile(file, bytes);
}

async function optionalBytes(file) {
    try { return await fs.readFile(file); }
    catch (error) {
        if (error.code === 'ENOENT') return null;
        throw error;
    }
}

async function fixture(t, { unborn = false, bareTree = false, attributes = portableAttributes } = {}) {
    await fs.mkdir(local, { recursive: true });
    assert.equal((await fs.realpath(local)).toLowerCase(), local.toLowerCase());
    const root = await fs.mkdtemp(path.join(local, 'codesys-review-'));
    t.after(async () => {
        const absolute = await fs.realpath(root);
        assert.equal(absolute.toLowerCase(), root.toLowerCase());
        assert.equal(path.dirname(absolute).toLowerCase(), local.toLowerCase());
        assert.match(path.basename(absolute), /^codesys-review-/);
        await fs.rm(absolute, { recursive: true });
    });
    const repo = path.join(root, 'repo');
    const workspace = path.join(root, 'work');
    const project = path.join(root, 'engineer.project');
    const tree = path.join(workspace, 'review-1', 'tree');
    const target = path.join(repo, 'tree');
    const gitDir = path.join(repo, '.git');
    const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !/^GIT_/i.test(key)));
    Object.assign(env, { GIT_OPTIONAL_LOCKS: '0', GIT_CONFIG_GLOBAL: 'NUL', GIT_CONFIG_NOSYSTEM: '1' });
    function git(...args) {
        const proc = spawnSync('git.exe', ['-C', repo, ...args],
            { windowsHide: true, env, maxBuffer: 64 * 1024 * 1024 });
        assert.equal(proc.status, 0, String(proc.error || proc.stderr));
        return proc.stdout;
    }
    await fs.mkdir(repo);
    await fs.writeFile(project, projectBytes);
    for (const [file, bytes] of reviewed) await write(tree, file, bytes);
    git('init', '-b', 'engineer');
    git('config', 'core.hooksPath', 'NUL');
    git('config', 'commit.gpgsign', 'false');
    git('config', 'user.name', 'Demo');
    git('config', 'user.email', 'demo@example.invalid');
    git('config', 'core.autocrlf', 'true');
    if (!unborn) {
        await write(repo, '.gitattributes', attributes);
        await write(repo, 'notes.txt', 'tracked outside tree\r\n');
        if (!bareTree) {
            await write(target, obsolete, '{}\r\n');
            await write(target, declaration, reviewed.get(declaration));
            await write(target, implementation, 'count := 1;\r\n');
        }
        git('add', '--all');
        git('commit', '-m', 'Isolated base');
    }
    const base = await readHead(repo);
    assert.equal(base.branch, 'engineer');
    assert.equal(base.head, unborn ? null : git('rev-parse', 'HEAD').toString().trim());
    const fileHashes = Object.fromEntries([...reviewed].map(([file, bytes]) => [file, sha(bytes)]));
    // This unit fixture simulates the worker's previous-export validation receipt.
    const previous = await readTree(target, base.format);
    const previousHashes = Object.fromEntries(previous.files.map(([file, info]) => [file, info.sha256]));
    const options = { repo, workspace, project, branch: base.branch, head: base.head, tree,
        fileHashes, projectHash: sha(projectBytes), log() {}, checkBuffers() {},
        async validate(paths, existing) {
            assert.ok(paths.includes(implementation));
            assert.equal(existing, previous.files.length > 0);
            return existing ? { file_hashes: previousHashes } : {};
        } };
    const stage = (overrides = {}) => stageReviewed({ ...options, ...overrides });
    const state = async () => ({
        head: await fs.readFile(path.join(gitDir, 'HEAD')),
        refs: git('for-each-ref', '--format=%(refname) %(objectname)'),
        index: await optionalBytes(path.join(gitDir, 'index')),
        lock: await optionalBytes(path.join(gitDir, 'index.lock')),
        entries: git('ls-files', '-v', '-z', '--stage'),
        work: await readTree(target, base.format),
        notes: await optionalBytes(path.join(repo, 'notes.txt')),
        project: await fs.readFile(project),
        candidate: await readTree(tree, base.format),
    });
    async function refuses(overrides, message) {
        const before = await state();
        await assert.rejects(stage(overrides), message);
        assert.deepEqual(await state(), before);
    }
    return { base, git, root, repo, target, project, gitDir, tree, stage, refuses };
}

async function verifyStage(f) {
    await f.stage();
    assert.deepEqual(f.git('ls-files', '-z', '--', 'tree').toString().split('\0').filter(Boolean),
        [...reviewed.keys()].sort().map(file => 'tree/' + file));
    for (const [file, bytes] of reviewed) {
        assert.deepEqual(f.git('cat-file', 'blob', ':tree/' + file), bytes, 'staged ' + file);
        assert.deepEqual(await fs.readFile(path.join(f.target, file)), bytes, 'worktree ' + file);
        assert.deepEqual(await fs.readFile(path.join(f.tree, file)), bytes, 'reviewed ' + file);
    }
    const after = await readHead(f.repo);
    assert.equal(after.head, f.base.head);
    assert.equal(after.branch, f.base.branch);
    assert.equal(f.git('diff', '--name-only', '--', 'tree').length, 0);
    assert.equal(await optionalBytes(path.join(f.gitDir, 'index.lock')), null);
}

test('one committed base, complete reviewed blobs, unchanged unrelated edit, repeated comparison', windows, async t => {
    const f = await fixture(t);
    const outside = Buffer.from('engineer has not staged this\r\n');
    await write(f.repo, 'notes.txt', outside);
    const candidate = await readTree(f.tree, f.base.format);
    assert.equal(await repositoryRoot(path.join(f.target, 'objects')), f.repo);
    const diff = compareFiles(f.base.entries, candidate.files);
    assert.deepEqual(Object.fromEntries(diff.map(item => [item.name, item.status])), {
        [snapshot]: 'added', 'hardware/ethercat.xml': 'added', [implementation]: 'modified', [obsolete]: 'removed',
    });
    await verifyStage(f);
    assert.deepEqual(await fs.readFile(path.join(f.repo, 'notes.txt')), outside);
    assert.equal(f.git('diff', '--cached', '--name-only', '--', 'notes.txt').length, 0);
    f.git('commit', '-m', 'Engineer accepts reviewed tree in isolated fixture');
    assert.deepEqual(compareFiles((await readHead(f.repo)).entries, candidate.files), []);
    const clone = path.join(f.root, 'fresh-clone');
    await fs.mkdir(clone);
    f.git('-C', clone, 'init', '--template=');
    f.git('-C', clone, 'config', 'core.autocrlf', 'true');
    f.git('-C', clone, 'fetch', '--no-tags', '--', f.repo, 'HEAD');
    f.git('-C', clone, 'checkout', '--detach', 'FETCH_HEAD');
    assert.equal(f.git('-C', clone, 'remote').length, 0);
    for (const [file, bytes] of reviewed) {
        assert.deepEqual(await fs.readFile(path.join(clone, 'tree', file)), bytes, 'fresh checkout ' + file);
    }
    assert.equal(await optionalBytes(path.join(clone, 'tree', obsolete)), null);
});

test('complete first tree on an existing commit with portable attributes', windows, async t => {
    const f = await fixture(t, { bareTree: true });
    assert.equal(f.base.entries.length, 0);
    const results = compareFiles(f.base.entries, (await readTree(f.tree, f.base.format)).files);
    assert.deepEqual(results.map(item => item.status), [...reviewed.keys()].map(() => 'added'));
    await verifyStage(f);
});

test('one binary project snapshot larger than the Git batch buffer stages byte for byte', windows, async t => {
    const f = await fixture(t, { bareTree: true });
    const bytes = Buffer.alloc(33 * 1024 * 1024, 0x9a);
    bytes.writeUInt32LE(42, bytes.length - 4);
    await fs.writeFile(f.project, bytes);
    await write(f.tree, snapshot, bytes);
    const fileHashes = Object.fromEntries([...reviewed].map(([file, value]) => [file, sha(value)]));
    fileHashes[snapshot] = sha(bytes);
    await f.stage({ fileHashes, projectHash: fileHashes[snapshot] });
    assert.deepEqual(f.git('cat-file', 'blob', ':tree/' + snapshot), bytes);
    assert.deepEqual(await fs.readFile(path.join(f.target, snapshot)), bytes);
    f.git('commit', '-m', 'Isolated large snapshot');
    const committed = await readHead(f.repo);
    const oid = new Map(committed.entries).get(snapshot);
    assert.deepEqual(await blob(f.repo, oid, committed.format), bytes);
});

test('unborn branch can be reviewed and requires committed checkout rules before staging', windows, async t => {
    const f = await fixture(t, { unborn: true, bareTree: true });
    assert.equal(f.base.entries.length, 0);
    const results = compareFiles(f.base.entries, (await readTree(f.tree, f.base.format)).files);
    assert.deepEqual(results.map(item => item.status), [...reviewed.keys()].map(() => 'added'));
    await f.refuses({}, /\.gitattributes/i);
});

test('local info attributes do not substitute for rules in the committed tree', windows, async t => {
    const f = await fixture(t, { bareTree: true, attributes: '*.png -text\n' });
    await write(f.gitDir, 'info/attributes', portableAttributes);
    assert.match(f.git('check-attr', '--source=HEAD', 'text', '--', 'tree/objects/Main/declaration.st').toString(), /unset/);
    await f.refuses({}, /\.gitattributes/i);
    assert.equal(await fs.readFile(path.join(f.gitDir, 'info', 'attributes'), 'utf8'), portableAttributes);
});

test('same-tip branch switch and moving HEAD invalidate the review', windows, async t => {
    const f = await fixture(t);
    f.git('switch', '-c', 'another-engineer');
    await f.refuses({}, /branch|HEAD/i);
    f.git('switch', 'engineer');
    f.git('commit', '--allow-empty', '-m', 'Intervening commit');
    await f.refuses({}, /branch|HEAD|commit/i);
});

test('saved project, reviewed bytes and newly added export files invalidate the review', windows, async t => {
    const f = await fixture(t);
    await fs.appendFile(f.project, 'saved again');
    await f.refuses({}, /project/i);
    await fs.writeFile(f.project, projectBytes);
    await write(f.tree, implementation, 'external edit');
    await f.refuses({}, /export|reviewed|file/i);
    await write(f.tree, implementation, reviewed.get(implementation));
    await write(f.tree, 'extra.txt', 'extra');
    await f.refuses({}, /export|reviewed|file/i);
});

test('dirty tree and index never become the comparison base and survive refusal byte for byte', windows, async t => {
    const f = await fixture(t);
    await write(f.target, implementation, 'hand edited');
    await f.refuses({}, /working|tree|changes/i);
    f.git('add', '--', 'tree/' + implementation);
    await write(f.target, implementation, 'different unstaged edit');
    await f.refuses({}, /index|stage/i);
    const stillCommitted = await readHead(f.repo);
    assert.deepEqual(stillCommitted.entries, f.base.entries);
    const original = new Map(stillCommitted.entries).get(implementation);
    assert.deepEqual(await blob(f.repo, original, f.base.format), Buffer.from('count := 1;\r\n'));
    f.git('restore', '--source=HEAD', '--staged', '--worktree', '--', 'tree/' + implementation);
    await write(f.target, 'manual.txt', 'untracked tree addition');
    await f.refuses({}, /working|tree|changes/i);
    await fs.unlink(path.join(f.target, 'manual.txt'));
    await write(f.repo, 'notes.txt', 'staged outside tree\r\n');
    f.git('add', '--', 'notes.txt');
    await write(f.repo, 'notes.txt', 'second edit outside tree\r\n');
    await f.refuses({}, /index|stage/i);
});

test('final buffer guard failure after tree installation restores files and exact original index', windows, async t => {
    const f = await fixture(t);
    const file = path.join(f.target, implementation);
    let injected = false;
    await f.refuses({ checkBuffers() {
        if (existsSync(file) && readFileSync(file).equals(reviewed.get(implementation))) {
            injected = true;
            throw new Error('injected final buffer check');
        }
    } }, /injected final buffer check/);
    assert.equal(injected, true);
});

test('existing tree requires the worker receipt for every previous export file', windows, async t => {
    const f = await fixture(t);
    await f.refuses({ validate: async () => ({}) }, /verification|export/i);
    await f.refuses({ validate: async () => ({ file_hashes: { [implementation]: sha('other') } }) },
        /validated|differ|export/i);
});

test('foreign index lock and file conversion rules survive refused staging', windows, async t => {
    const f = await fixture(t);
    const lock = path.join(f.gitDir, 'index.lock');
    await fs.writeFile(lock, 'existing lock', { flag: 'wx' });
    await f.refuses({}, /index\.lock|Git operation/i);
    await fs.unlink(lock);
    const attributes = path.join(f.repo, '.gitattributes');
    await fs.appendFile(attributes, '/tree/**/*.st filter=custom\n');
    const before = await fs.readFile(attributes);
    await f.refuses({}, /filter/);
    assert.deepEqual(await fs.readFile(attributes), before);
});
