'use strict';

const vscode = require('vscode');
const { t } = require('./i18n');
const fs = require('node:fs/promises');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { createHash, randomUUID } = require('node:crypto');
const { updateGitExport, readTree, verifyHashes, requireDirectory, gitExecutable, gitClient } = require('./git-export');
const { repositoryRoot, readHead, readTip, compareFiles, blob, newWorkspace } = require('./review-head');
const { stageReviewed, attributeTemplate } = require('./review-stage');
const { changeRows, documentText, icon } = require('./review-view');
const { localBranches, prepareMerge, conflictInputs } = require('./git-merge');
const { startMerge, transferResult } = require('./git-transfer');
const { openMergeEditor } = require('./merge-editor');

const scheme = 'stweave-readonly';
const prefix = 'stweave.';
const mergeResultKey = 'mergeResult.v1';
const actions = {
    chooseProject: t('Choose CODESYS Project'),
    showChanges: t('Show My Changes'),
    stageReviewed: t('Stage Reviewed Version'),
    attributeTemplate: t('Open .gitattributes Template'),
    configure: t('Select Project and Working Directory'),
    refresh: t('Refresh Panel'),
    base: t('Select Base Export'),
    export: t('Show Changes'),
    gitExport: t('Update Git Export'),
    prepareMerge: t('Prepare CODESYS Merge'),
    mergeBranch: t('Merge with Branch…'),
    leaveMerge: t('Exit Merge Workflow'),
    startMerge: t('Start Git Merge Without Committing'),
    transferResult: t('Transfer Result to Merge Branch'),
    promote: t('Use New Export as Base'),
    diffReport: t('Open Comparison Report'),
    createDraft: t('Create Draft'),
    selectDraft: t('Select Draft'),
    review: 'Review',
    reviewReport: t('Open Review Report'),
    apply: 'Apply',
    result: 'Result',
    openCopy: t('Open Copy in CODESYS'),
    log: t('Show Log'),
    userGuide: t('Open User Guide'),
    openST: t('Open ST File'),
    openDiff: t('Open ST Comparison'),
    openReviewedDiff: t('Open Reviewed File Comparison'),
};

const resultLabels = {
    'baseline': 'Baseline',
    'after_operations': 'After operations',
    'reopened': 'After reopening',
    'reimported': 'After reimport',
    'reimported_reopened': 'Reopened after reimport',
    'snapshot_restored': 'After restoring the snapshot',
    'snapshot_reopened': 'Reopened snapshot',
    'edit_text': 'Edit text',
    'rename': 'Rename',
    'move': 'Move',
    'declaration': 'Declaration',
    'implementation': 'Implementation',
    'blocked': 'Blocked',
    'no_changes': 'No changes.',
    'offline_review_passed': 'Offline review passed',
    'baseline restore': 'Restore baseline',
    'baseline build': 'Build baseline',
    'build save reopen': 'Build, save, and reopen',
    'final project snapshot restore': 'Restore final project snapshot',
    'final tree reimport': 'Reimport final tree',
};

function resultLabel(value) {
    if (!value) return '';
    const operation = /^operation-(\d+)$/.exec(value);
    if (operation) return t('Operation {0}', operation[1]);
    return Object.hasOwn(resultLabels, value) ? t(resultLabels[value]) : value;
}

function hash(bytes) {
    return createHash('sha256').update(bytes).digest('hex');
}

function inside(root, file) {
    const relative = path.relative(root, file);
    return !relative || (!path.isAbsolute(relative) && relative !== '..' && !relative.startsWith('..' + path.sep));
}

function samePath(left, right) {
    return typeof left === 'string' && typeof right === 'string' && path.relative(left, right) === '';
}

function canonicalPath(value) {
    return typeof value === 'string' && /^[a-z]:\\/i.test(value) &&
        !/[\x00-\x1f]/.test(value) && path.normalize(value) === value;
}

function validMergeResult(record, config, selected) {
    const { version, project, workspace, binding, result, completion_sha256, fingerprint, plan_hash } = record || {};
    if (version !== 1 || ![project, workspace, binding?.repo, result].every(canonicalPath) ||
        !samePath(project, config.project) || !samePath(workspace, config.workspace) ||
        !samePath(result, selected?.destination) || selected.completion_sha256 !== completion_sha256 ||
        ![completion_sha256, fingerprint, plan_hash].every(value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value))) {
        return false;
    }
    const { repo, current, selected: incoming, base, left, right } = binding;
    const oid = typeof left === 'string' && [40, 64].includes(left.length) && new RegExp('^[a-f0-9]{' + left.length + '}$');
    const localRef = ref => typeof ref === 'string' && /^refs\/heads\/[^\s\x00-\x1f]+$/.test(ref);
    return oid && [base, left, right].every(value => typeof value === 'string' && oid.test(value)) &&
        localRef(current) && localRef(incoming) && current !== incoming &&
        !inside(repo, workspace) && !inside(workspace, repo) && !inside(repo, result) && !inside(result, repo) &&
        !inside(result, project) && !inside(result, workspace);
}

async function checkedFile(root, relative) {
    const file = path.join(root, relative);
    const actual = await fs.realpath(file);
    if (!inside(root, file) || path.normalize(actual).toLowerCase() !== path.normalize(file).toLowerCase()) {
        throw new Error(t('The file path changed: {0}', file));
    }
    return file;
}

function runWorker(extension, request, log) {
    const powershell = path.join(process.env.SystemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
    const args = ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', path.join(extension, 'worker.ps1')];
    return new Promise((resolve, reject) => {
        const child = spawn(powershell, args, { cwd: extension, windowsHide: true, shell: false });
        let stdout = '';
        let stderr = '';
        child.stdout.setEncoding('utf8').on('data', chunk => { stdout += chunk; });
        child.stderr.setEncoding('utf8').on('data', chunk => { stderr += chunk; });
        child.stdin.on('error', reject);
        child.once('error', reject);
        child.once('close', code => {
            if (stderr.trim()) log.appendLine(stderr.trim());
            if (code !== 0) {
                const message = stderr.match(/^STWeave: (.*)$/m)?.[1] || stderr.trim().split(/\r?\n/)[0];
                reject(new Error(t('Worker ({0}): {1}', code, message || t('exited without a diagnostic'))));
                return;
            }
            try {
                resolve(JSON.parse(stdout));
            } catch {
                reject(new Error(t('Invalid worker response: {0}', stdout.slice(0, 400))));
            }
        });
        child.stdin.end(JSON.stringify({ ...request, locale: vscode.env.language }), 'utf8');
    });
}

class Documents {
    constructor() {
        this.entries = new Map();
    }

    uri(key, name, entry) {
        const uri = vscode.Uri.from({ scheme, path: '/' + key + '/' + name });
        this.entries.set(uri.toString(), entry);
        return uri;
    }

    async provideTextDocumentContent(uri) {
        const entry = this.entries.get(uri.toString());
        if (!entry) throw new Error(t('Open the document from the STWeave panel.'));
        if (!entry.root) return entry.text;
        const file = await checkedFile(entry.root, entry.relative);
        const bytes = await fs.readFile(file);
        if (hash(bytes) !== entry.hash) throw new Error(t('The export file changed: {0}', file));
        return bytes.toString('utf8').replace(/^\uFEFF/, '');
    }

    st(tree, guid, part, present) {
        const object = tree.objects.find(item => item.guid === guid);
        const version = hash(tree.tree + '\0' + tree.fingerprint);
        const entry = present ? {
            root: tree.tree, relative: object.files[part], hash: object.file_hashes[part],
        } : { text: '' };
        return this.uri(version + '/' + guid, part + '.st', entry);
    }

    async show(title, text) {
        const uri = this.uri(hash(text), title + '.txt', { text });
        return vscode.window.showTextDocument(uri, { preview: false });
    }
}

function item(label, options = {}) {
    return { label, ...options };
}

function action(id, args = [], label = actions[id]) {
    return item(label, { command: { title: label, command: prefix + id, arguments: args } });
}

class Panel {
    constructor(workflow) {
        this.workflow = workflow;
        this.events = new vscode.EventEmitter();
        this.onDidChangeTreeData = this.events.event;
    }

    getTreeItem(node) {
        const state = !node.children?.length ? vscode.TreeItemCollapsibleState.None : node.expanded
            ? vscode.TreeItemCollapsibleState.Expanded : vscode.TreeItemCollapsibleState.Collapsed;
        const treeItem = new vscode.TreeItem(node.label, state);
        for (const key of ['command', 'description', 'tooltip', 'id', 'iconPath']) {
            if (node[key]) treeItem[key] = node[key];
        }
        return treeItem;
    }

    getChildren(node) {
        return node ? node.children || [] : this.workflow.rows();
    }
}

function treeRows(tree, editable) {
    const groups = new Map([[null, []]]);
    for (const object of tree.objects) groups.set(object.guid, []);
    for (const object of tree.objects) {
        const children = groups.get(object.guid);
        const parts = Object.entries(object.files).map(([part, relative]) => ({
            ...action('openST', [tree.tree, tree.fingerprint, object.guid, part, editable], part + '.st'),
            tooltip: path.join(tree.tree, relative),
        }));
        children.push(...parts);
        if (object.task_calls) {
            const calls = object.task_calls.map(([name, comment]) => item(name, { tooltip: comment }));
            children.push(item(t('Task Calls'), { children: calls, description: String(calls.length) }));
        }
        const storage = object.storage === 'native_plus_text' ? t('Native XML and ST') : t('Native XML only');
        groups.get(object.parent_guid).push(item(object.name, {
            id: (editable ? 'draft:' : 'export:') + tree.tree + ':' + object.guid,
            children, description: t(object.kind),
            command: (parts.find(row => row.label === 'implementation.st') || parts[0])?.command,
            tooltip: [t(object.kind), storage, object.guid, object.type_guid].join('\n'),
        }));
    }
    for (const object of tree.unserialized) {
        groups.get(object.parent_guid).push(item(object.name, {
            description: t('Outside Native XML'), tooltip: object.type_guid,
        }));
    }
    return groups.get(null);
}

class Workflow {
    constructor(context, log, documents, window = vscode.window) {
        this.context = context;
        this.log = log;
        this.documents = documents;
        this.window = window;
        this.panel = new Panel(this);
        this.busy = false;
        this.config = context.workspaceState.get('project');
        this.draft = null;
        this.receipt = null;
        this.lastResult = null;
        this.mergeDrafts = new Map();
        this.comparison = null;
    }

    rows() {
        if (!this.config) return this.busy ? [item(t('Opening project…'))] : [];
        const { project, repo, workspace } = this.config;
        const rows = [item(path.basename(project), { description: project, tooltip: project, iconPath: icon('file') })];
        if (repo) {
            rows.push(item(this.tip?.branch || t('Branch unknown'), {
                description: repo, tooltip: repo, iconPath: icon('git-branch'),
            }), { ...action('showChanges'), iconPath: icon('diff') });
        } else rows.push(action('chooseProject'));
        rows.push({ ...action('mergeBranch', [], this.guided ? t('Continue Merge…') : actions.mergeBranch),
            iconPath: icon('git-merge'), description: this.guided?.direction });
        if (this.busy) rows.push(item(t('Operation in progress…'), { iconPath: icon('sync~spin') }));
        const review = this.reviewed;
        if (review) {
            const count = review.changes.length;
            rows.push(item(review.head ? t('Base Commit') : t('No commits yet'), {
                description: review.head?.slice(0, 12), tooltip: review.head || repo, iconPath: icon('git-commit'),
            }), item(t('Checked'), { description: new Date(review.checkedAt).toLocaleString(vscode.env.language), iconPath: icon('clock') }));
            rows.push(item(count ? (review.entries.length ? t('Changes') : t('First Export')) : t('No Changes'), {
                description: count ? String(count) : undefined, expanded: !!review.entries.length,
                children: changeRows(review), iconPath: icon('diff'),
            }));
            if (count && !review.prepared) rows.push({ ...action('stageReviewed'), iconPath: icon('add') });
            if (review.prepared) rows.push(item(t('Reviewed Version Staged'), { iconPath: icon('check') }));
            rows.push(item(t('Project Tree'), { children: treeRows(review.descriptor, false), iconPath: icon('list-tree') }),
                item(t('Review Details'), { iconPath: icon('info'), children: [
                    item(t('Saved Project'), { description: project, tooltip: review.projectHash }),
                    item(t('Reviewed Export'), { description: review.tree, tooltip: review.tree }),
                    item(t('Files in Export'), { description: String(Object.keys(review.fileHashes).length) }),
                    item(t('Outside Native XML'), { description: String(review.descriptor.unserialized.length) }),
                ] }));
        }
        rows.push(item(t('Additional Actions'), { iconPath: icon('tools'), tooltip: workspace,
            children: [...(this.guided ? [action('leaveMerge')] : []),
                action('chooseProject', [], t('Change Project')), action('attributeTemplate'), ...this.advancedRows()] }));
        rows.push({ ...action('userGuide'), iconPath: icon('book') });
        return rows;
    }

    advancedRows() {
        const rows = [action('configure')];
        if (this.config) {
            const { project, workspace } = this.config;
            rows.push(item(path.basename(project), { description: workspace, tooltip: project }),
                action('refresh'), action('base'), action('export'), action('gitExport'), action('prepareMerge'));
        }
        const comparison = this.comparison;
        if (comparison?.base) {
            rows.push(item(t('Base'), { description: comparison.base.tree, tooltip: comparison.base.tree }));
            const tree = comparison.candidate || comparison.base;
            rows.push(item(t('Project Tree'), { description: tree.tree, children: treeRows(tree, false) }));
            if (comparison.candidate) {
                rows.push(action('promote'), action('diffReport'));
                const version = comparison.state.report.sha256;
                const changes = comparison.diff.objects.map(change => {
                    const children = change.parts.map(part =>
                        action('openDiff', [version, change.guid, part.part], part.part + '.st'));
                    return item(path.basename(change.path), {
                        tooltip: change.notes.join('\n'), description: change.path,
                        children, command: children.length === 1 ? children[0].command : undefined,
                    });
                });
                rows.push(item(comparison.diff.changed ? t('Export Differences') : t('Exported data is identical'), {
                    children: changes, description: String(changes.length),
                }));
            }
            rows.push(action('createDraft'));
        }
        if (this.config) rows.push(action('selectDraft'));
        if (this.draft) {
            rows.push(item(t('Draft'), { tooltip: this.draft.tree, description: this.draft.tree,
                children: treeRows(this.draft, true) }), action('review'));
        }
        if (this.receipt) {
            rows.push(action('reviewReport', [], 'Review · ' + resultLabel(this.receipt.status)));
            if (this.receipt.status === 'offline_review_passed' && !this.busy && !this.dirtyDraft()) rows.push(action('apply'));
        }
        if (this.config) rows.push(action('result'));
        if (this.lastResult) rows.push(action('openCopy'));
        if (this.config) rows.push(action('startMerge'), action('transferResult'));
        rows.push(action('log'));
        return rows;
    }

    refreshRows() {
        this.panel.events.fire(undefined);
    }

    async operation(id, args = []) {
        if (id === 'userGuide') return this.userGuide();
        if (this.busy) throw new Error(t('Wait for the current operation to finish.'));
        if (!vscode.workspace.isTrusted || process.platform !== 'win32' || vscode.env.remoteName) {
            throw new Error(t('Open a trusted local workspace in VS Code Desktop on Windows.'));
        }
        if (!this.config && !['chooseProject', 'configure', 'log', 'refresh'].includes(id)) {
            throw new Error(t('Choose a saved CODESYS project first.'));
        }
        this.busy = true;
        this.refreshRows();
        try {
            return await this[id](...args);
        } finally {
            this.busy = false;
            this.refreshRows();
        }
    }

    async userGuide() {
        const russian = /^ru(?:-|$)/i.test(vscode.env.language);
        const filename = russian ? 'README.ru.md' : 'README.md';
        const extension = this.context.extensionPath;
        const candidates = [path.join(extension, russian ? filename : 'readme.md')];
        if (this.context.extensionMode === vscode.ExtensionMode.Development) {
            candidates.push(path.resolve(extension, '../packaging/public', filename),
                path.resolve(extension, '..', filename));
        }
        for (const candidate of candidates) {
            try {
                await fs.access(candidate);
            } catch (error) {
                if (error.code === 'ENOENT') continue;
                throw error;
            }
            return vscode.commands.executeCommand('markdown.showPreview', vscode.Uri.file(candidate));
        }
        throw new Error(t('The user guide is missing: {0}', candidates[0]));
    }

    async worker(action, fields = {}, config = this.config) {
        this.log.appendLine(`[${new Date().toISOString()}] ${action} ${fields.output || config.project}`);
        try {
            return await runWorker(this.context.extensionPath, { ...config, ...fields, action }, this.log);
        } catch (error) {
            this.log.appendLine(error.message);
            throw error;
        }
    }

    async pick(title, file = false, filters, defaultPath) {
        const result = await this.window.showOpenDialog({
            title, filters, canSelectFiles: file, canSelectFolders: !file, canSelectMany: false,
            defaultUri: defaultPath ? vscode.Uri.file(defaultPath) : undefined,
        });
        return result?.[0]?.fsPath;
    }

    async destination(name) {
        const value = await this.window.showInputBox({
            title: t('New Directory Path'),
            value: path.join(this.config.workspace, name + '-' + randomUUID().slice(0, 12)),
            validateInput: input => {
                if (!path.isAbsolute(input)) return t('Enter an absolute path.');
                if (path.normalize(input).replace(/[\\/]+$/, '').toLowerCase().endsWith('.partial')) {
                    return t('The .partial suffix is reserved.');
                }
            },
        });
        return value && path.normalize(value);
    }

    async confirm(message) {
        return (await this.window.showWarningMessage(message, { modal: true }, t('Continue'))) === t('Continue');
    }

    async configure() {
        const project = await this.pick(t('Saved CODESYS Project'), true, { CODESYS: ['project'] }, this.config?.project);
        if (!project) return;
        const workspace = await this.pick(t('STWeave Working Directory'), false, undefined, this.config?.workspace);
        if (!workspace) return;
        await this.bind({ project, workspace });
        await this.refresh();
    }

    async bind(config) {
        await this.worker('state', {}, config);
        await this.context.workspaceState.update('project', config);
        this.stopWatching();
        this.config = config;
        this.reviewed = this.tip = null;
        this.comparison = null;
        this.draft = this.receipt = this.lastResult = this.lastResultPath = null;
        this.mergeDrafts.clear();
        this.guided = null;
        if (config.repo) this.watchBranch();
    }

    async refresh() {
        if (this.config?.repo) await this.refreshTip();
        if (this.config) this.comparison = await this.worker('view');
    }

    async currentRepo() {
        const folders = vscode.workspace.workspaceFolders;
        if (!folders?.length) throw new Error(t('Open the Git repository folder in VS Code.'));
        const folder = folders.length === 1 ? folders[0] : await vscode.window.showWorkspaceFolderPick({
            placeHolder: t('Select the STWeave repository folder'),
        });
        if (!folder) return;
        if (folder.uri.scheme !== 'file') throw new Error(t('Choose a local Git repository folder.'));
        return repositoryRoot(folder.uri.fsPath);
    }

    async chooseProject() {
        const repo = await this.currentRepo();
        if (!repo) return;
        const tip = await readTip(repo);
        const selected = await this.pick(t('Saved CODESYS Project'), true, { CODESYS: ['project'] }, this.config?.project || repo);
        if (!selected) return;
        const project = path.resolve(selected);
        if (!/\.project$/i.test(project) || inside(path.join(repo, 'tree'), project) || inside(path.join(repo, '.git'), project)) {
            throw new Error(t('Select a source .project file outside the tree and .git directories.'));
        }
        const reuse = samePath(repo, this.config?.repo) && samePath(project, this.config?.project);
        const workspace = reuse ? this.config.workspace : await newWorkspace(repo);
        await this.bind({ project, workspace, repo });
        this.tip = tip;
    }

    stopWatching() {
        clearTimeout(this.refTimer);
        this.watcher?.dispose();
        this.watcher = null;
    }

    watchBranch() {
        this.stopWatching();
        const watcher = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(
            vscode.Uri.file(this.config.repo), '.git/{HEAD,packed-refs,refs/heads/**}'));
        const changed = () => {
            clearTimeout(this.refTimer);
            this.refTimer = setTimeout(() => this.refreshTip().catch(error => this.log.appendLine(error.message)), 200);
        };
        watcher.onDidChange(changed);
        watcher.onDidCreate(changed);
        watcher.onDidDelete(changed);
        this.watcher = watcher;
    }

    async refreshTip() {
        const config = this.config;
        if (!config?.repo) return;
        let tip;
        try {
            tip = await readTip(config.repo);
        } finally {
            if (this.config === config) {
                this.tip = tip;
                if (this.reviewed && (!tip || tip.branch !== this.reviewed.branch || tip.head !== this.reviewed.head)) {
                    this.reviewed = null;
                }
                this.refreshRows();
            }
        }
        return tip;
    }

    async showChanges() {
        if (!this.config.repo) throw new Error(t('Choose a CODESYS project for the open repository first.'));
        const { repo, workspace, project } = this.config;
        this.reviewed = null;
        this.refreshRows();
        const base = await readHead(repo);
        this.tip = base;
        const projectHash = hash(await fs.readFile(project));
        const id = randomUUID();
        const target = path.join(repo, 'tree');
        const output = path.join(workspace, 'git-export-' + id.slice(0, 12));
        const before = new Map(base.entries);
        const parameters = { target, output, describe: true, draft: this.draft?.tree };
        if (before.has('.native/baseline.export')) {
            const xml = await blob(repo, before.get('.native/baseline.export'), base.format);
            parameters.base_xml = 'head-' + id + '.export';
            parameters.base_xml_sha256 = hash(xml);
            await requireDirectory(workspace);
            await fs.writeFile(path.join(workspace, parameters.base_xml), xml, { flag: 'wx' });
        }
        const exported = await this.worker('gitExport', parameters);
        if (!samePath(exported.tree, path.join(output, 'tree'))) throw new Error(t('Unexpected export path.'));
        const files = await readTree(exported.tree, base.format);
        verifyHashes(files, exported.file_hashes);
        const tip = await this.refreshTip();
        if (tip.branch !== base.branch || tip.head !== base.head || projectHash !== exported.project_sha256 ||
            hash(await fs.readFile(project)) !== projectHash) {
            throw new Error(t('The project, branch, or HEAD changed during review. Run Show My Changes again.'));
        }
        this.reviewed = { ...base, id, tree: exported.tree, repo, workspace, project, projectHash, before,
            fileHashes: exported.file_hashes, changes: compareFiles(base.entries, files.files),
            descriptor: exported.descriptor, nativeChanges: exported.native_changes, checkedAt: Date.now() };
        return this.reviewed;
    }

    async openReviewedDiff(id, name) {
        const review = this.reviewed;
        if (review?.id !== id || !review.changes.some(change => change.name === name)) {
            throw new Error(t('The comparison changed. Select the entry again.'));
        }
        const oid = review.before.get(name);
        const old = oid ? await blob(review.repo, oid, review.format) : null;
        let next;
        if (Object.hasOwn(review.fileHashes, name)) {
            next = await fs.readFile(await checkedFile(review.tree, name));
            if (hash(next) !== review.fileHashes[name]) throw new Error(t('The reviewed file changed: {0}', name));
        }
        const binary = name.toLowerCase().endsWith('.project');
        const filename = path.posix.basename(name) + (binary ? '.sha256.txt' : '');
        const document = (side, bytes) => this.documents.uri(review.id + '/' + side + '/' + hash(name),
            filename, { text: documentText(bytes, name, hash) });
        return vscode.commands.executeCommand('vscode.diff', document('head', old), document('export', next),
            t('{0} ({1} ↔ project)', name, review.head?.slice(0, 8) || t('first export')), { preview: false });
    }

    async stageReviewed() {
        const review = this.reviewed;
        if (!review?.changes.length || review.prepared) throw new Error(t('Run Show My Changes first.'));
        const target = path.join(review.repo, 'tree');
        const result = await stageReviewed({ ...review, branch: 'refs/heads/' + review.branch,
            validate: (paths, existing) => this.worker('gitValidate', { target, paths, existing, draft: this.draft?.tree }),
            checkBuffers: () => this.checkGitBuffers(review.repo),
            log: message => this.log.appendLine(message) });
        review.prepared = true;
        try {
            await vscode.commands.executeCommand('workbench.view.scm');
        } catch (error) {
            this.log.appendLine(error.message);
            vscode.window.showWarningMessage(t('The reviewed version is staged. Open Source Control to inspect the index.'));
        }
        return result;
    }

    async attributeTemplate() {
        return this.documents.show(t('.gitattributes Template'), attributeTemplate);
    }

    async base() {
        const displayed = this.comparison?.state || await this.worker('state');
        const tree = await this.pick(t('Clean Export Tree to Use as Base'), false, undefined, displayed.base?.tree);
        if (!tree || !await this.confirm(t('Use {0} as the base?', tree))) return;
        if (this.draft && (inside(tree, this.draft.tree) || inside(this.draft.tree, tree))) {
            throw new Error(t('Select a different draft first.'));
        }
        this.comparison = await this.worker('base', { tree, displayed });
    }

    async export() {
        this.comparison = await this.worker('export');
    }

    checkGitBuffers(repo) {
        const target = path.join(repo, 'tree');
        const inTree = uri => uri?.scheme === 'file' && inside(target, uri.fsPath);
        for (const document of vscode.workspace.textDocuments) {
            if (document.isDirty && document.uri.scheme === 'file' &&
                (inside(target, document.uri.fsPath) || inside(this.config.project, document.uri.fsPath) ||
                    ['.gitattributes', '.gitignore'].some(name => inside(path.join(repo, name), document.uri.fsPath)))) {
                throw new Error(t('Save open changes: {0}', document.uri.fsPath));
            }
        }
        // A directory rename can leave an open clean editor backed by the old file.
        for (const group of vscode.window.tabGroups.all) {
            for (const { input } of group.tabs) {
                const uri = [input?.uri, input?.original, input?.modified].find(inTree);
                if (uri) throw new Error(t('Close the export tree tab: {0}', uri.fsPath));
            }
        }
    }

    async gitExport() {
        const repo = await this.pick(t('Local Git Repository Root for the tree Directory'),
            false, undefined, vscode.workspace.workspaceFolders?.[0]?.uri.fsPath);
        if (!repo) return;
        const target = path.join(repo, 'tree');
        if (!await this.confirm(t('Update the export in {0}?', target))) return;
        const result = await updateGitExport({
            repo, workspace: this.config.workspace, project: this.config.project,
            output: path.join(this.config.workspace, 'git-export-' + randomUUID().slice(0, 12)),
            worker: (id, fields) => this.worker(id, { ...fields, draft: this.draft?.tree }),
            checkBuffers: () => this.checkGitBuffers(repo), log: message => this.log.appendLine(message),
        });
        const counts = `+${result.added.length} −${result.removed.length} ~${result.modified.length}`;
        this.window.showInformationMessage(result.changed
            ? t('Export updated ({0}) · {1}', counts, result.target)
            : t('No changes · {0}', result.target));
        return result;
    }

    async prepareMerge() {
        const repo = await this.pick(t('Local Git Repository Root'), false, undefined,
            vscode.workspace.workspaceFolders?.[0]?.uri.fsPath);
        if (!repo) return;
        const result = await this.prepareBranches(repo);
        if (!result) return;
        if (result.conflicts.length) {
            this.guided = this.mergeSession(result);
            await this.openConflict(result.conflicts[0], this.guided);
        } else this.window.showInformationMessage(t('Draft ready for Review · {0}', this.draft.tree));
        return result;
    }

    async prepareBranches(repo, progress) {
        const repository = await localBranches(repo, this.config.workspace);
        const choices = [...repository.branches].filter(([ref]) => ref !== repository.current)
            .map(([ref, description]) => ({ label: ref.slice(11), description, ref }));
        if (!choices.length) throw new Error(t('There is no other local Git branch.'));
        const current = repository.current.slice(11);
        const selected = await this.window.showQuickPick(choices, { title: t('Which branch do you want to merge into {0}?', current) });
        if (!selected) return;
        progress?.report({ message: t('{0} → {1} · comparing exports against the common ancestor', selected.label, current) });
        const output = path.join(this.config.workspace, 'merge-draft-' + randomUUID().slice(0, 8));
        const result = await prepareMerge(repository, selected.ref, output, this.worker.bind(this));
        this.guided = null;
        this.draft = result.draft;
        this.mergeDrafts.set(path.normalize(result.draft.tree).toLowerCase(), {
            binding: result.binding, mergeDraft: result.mergeDraft,
        });
        this.receipt = null;
        this.log.appendLine(t('Git merge: {0} → {1} + {2}\nDraft: {3}', result.base, result.left, result.right, this.draft.tree));
        const mixed = result.hardware &&
            t('Hardware branch: {0} · ST: {1}', result.hardware.branch, result.hardware.implementation);
        if (mixed) this.log.appendLine(mixed);
        return result;
    }

    mergeSession(prepared) {
        const left = prepared.binding.current.slice(11);
        const right = prepared.binding.selected.slice(11);
        return { prepared, left, right, direction: right + ' → ' + left };
    }

    async openConflict(conflict, session) {
        const index = session.prepared.conflicts.indexOf(conflict) + 1;
        this.log.appendLine(t('ST conflict: {0}', conflict.path));
        const snapshots = await conflictInputs(conflict, file => vscode.workspace.textDocuments.some(doc =>
            doc.isDirty && doc.uri.scheme === 'file' && samePath(doc.uri.fsPath, file)));
        const inputs = {};
        for (const [side, text] of Object.entries(snapshots)) {
            const uri = vscode.Uri.file(conflict[side]).with({ scheme, query: conflict.hashes[side] });
            this.documents.entries.set(uri.toString(), { text });
            inputs[side] = uri;
        }
        try {
            await openMergeEditor(conflict, session.left, session.right, inputs);
        } catch (error) {
            this.log.appendLine(error.message);
            await vscode.window.showTextDocument(vscode.Uri.file(conflict.result), { preview: false });
        }
        this.window.showInformationMessage(t('Conflict {0}/{1}: {2}. Save the resolution, complete the merge in the Merge Editor, and select “Continue Merge…”.', index, session.prepared.conflicts.length, conflict.path));
    }

    async mergeBranch(progress) {
        const repo = this.config.repo || await this.currentRepo();
        if (!repo) return;
        if (!this.guided) {
            const record = this.context.workspaceState.get(mergeResultKey);
            const tip = await readTip(repo);
            if (validMergeResult(record, this.config, { destination: record?.result, completion_sha256: record?.completion_sha256 }) &&
                samePath(repo, record.binding.repo) && record.binding.left === tip.head &&
                record.binding.current === 'refs/heads/' + tip.branch &&
                (await gitClient(await gitExecutable(repo), repo)(['show-ref', '--hash', '--verify', record.binding.selected],
                    undefined, [0, 1, 128])).trim() === record.binding.right) {
                const resume = t('Resume from Verified Result');
                const choice = await this.window.showQuickPick([resume, t('Select a Branch for a New Merge')],
                    { title: t('Previous merge · {0}', record.result) });
                if (!choice) return;
                if (choice === resume) {
                    await this.showResult(await this.worker('result', { result: record.result }));
                    this.gitResult();
                    return this.finishMerge(progress);
                }
            }
            const prepared = await this.prepareBranches(repo, progress);
            if (!prepared) return;
            this.guided = this.mergeSession(prepared);
        }
        const session = this.guided;
        this.draft = session.prepared.draft;
        this.requireSavedDraft();
        for (const conflict of session.prepared.conflicts) {
            const file = await checkedFile(this.draft.tree, conflict.path);
            if ((await fs.stat(file)).nlink !== 1) throw new Error(t('The conflict file is hard-linked to another file: {0}', file));
            if (/^(?:<{7,}|={7,}|>{7,}|\|{7,})(?:[ \t]|\r?$)/m.test(await fs.readFile(file, 'utf8'))) {
                await this.openConflict(conflict, session);
                return;
            }
        }
        progress?.report({ message: session.direction + ' · Review' });
        await this.review(path.join(this.config.workspace, 'review-' + randomUUID().slice(0, 12)));
        if (!this.receipt?.merge_eligible || this.receipt.status !== 'offline_review_passed') {
            throw new Error(this.receipt?.merge_ineligibility || t('Review blocked the merge. Open the Review report for details.'));
        }
        progress?.report({ message: t('{0} · applying changes and verifying Result', session.direction) });
        await this.applyReviewed(path.join(this.config.workspace, 'result-' + randomUUID().slice(0, 12)));
        this.guided = null;
        return this.finishMerge(progress);
    }

    async finishMerge(progress) {
        const request = this.gitResult();
        const { current, selected, repo } = request.binding;
        const transfer = t('Send to Source Control');
        const open = t('Open Verified Copy');
        const choice = await this.window.showInformationMessage(
            t('Result verified. {0} → {1} · {2}. Sending it to Source Control starts or resumes the Git merge and stages the full tree. You can then review and commit it.', selected.slice(11), current.slice(11), repo), transfer, open);
        if (choice === open) return this.openCopy();
        if (choice !== transfer) return;
        progress?.report({ message: t('Starting or resuming the Git merge') });
        request.confirm = async () => true; // Explicit acceptance above covers both Git steps for this bound Result.
        const started = await startMerge({ ...request, proof: await request.recheck() });
        this.log.appendLine(JSON.stringify(started));
        progress?.report({ message: t('Staging the verified Result tree') });
        return this.transferVerified(request);
    }

    leaveMerge() {
        if (!this.guided) return;
        const tree = this.guided.prepared.draft.tree;
        this.guided = null;
        this.window.showInformationMessage(t('Merge workflow closed. Draft saved: {0}', tree));
    }

    async promote() {
        if (!this.comparison?.candidate) throw new Error(t('Run a comparison first.'));
        const { candidate, state } = this.comparison;
        if (await this.confirm(t('Replace the base with export {0}?', candidate.tree))) {
            this.comparison = await this.worker('promote', { displayed: state });
        }
    }

    async diffReport() {
        await this.refresh();
        if (!this.comparison.diff) throw new Error(t('Run a comparison first.'));
        return this.documents.show(t('Export Comparison'), this.comparison.diff.text);
    }

    async openDiff(version, guid, name) {
        await this.refresh();
        const { state, base, candidate, diff } = this.comparison;
        if (state.report?.sha256 !== version) throw new Error(t('The comparison changed. Select the entry again.'));
        const change = diff?.objects.find(object => object.guid === guid);
        const part = change?.parts.find(entry => entry.part === name);
        if (!part) throw new Error(t('This ST section is missing from the current comparison.'));
        const old = this.documents.st(base, guid, name, part.before);
        const current = this.documents.st(candidate, guid, name, part.after);
        return vscode.commands.executeCommand('vscode.diff', old, current,
            t('{0} / {1}.st (base ↔ export)', path.basename(change.path), name), { preview: false });
    }

    async openST(tree, fingerprint, guid, part, editable) {
        const active = editable ? this.draft : [this.reviewed?.descriptor, this.comparison?.candidate, this.comparison?.base]
            .find(entry => entry?.tree === tree && entry.fingerprint === fingerprint);
        const node = active?.objects.find(entry => entry.guid === guid);
        if (!node?.files[part] || active.tree !== tree || active.fingerprint !== fingerprint) {
            throw new Error(t('The tree changed. Open the file from the current tree.'));
        }
        if (editable) {
            const draft = await this.worker('draft', { tree: active.tree });
            const relative = draft.objects.find(entry => entry.guid === guid)?.files[part];
            if (relative !== node.files[part]) throw new Error(t('The ST path changed. Select the draft again.'));
            const file = await checkedFile(active.tree, relative);
            if ((await fs.stat(file)).nlink !== 1) throw new Error(t('The draft ST file is hard-linked to another file: {0}', file));
            return vscode.window.showTextDocument(vscode.Uri.file(file), { preview: false });
        }
        return vscode.window.showTextDocument(this.documents.st(active, guid, part, true), { preview: false });
    }

    async createDraft() {
        const { base, candidate } = this.comparison || {};
        const versions = [candidate, base].filter(Boolean);
        if (!versions.length) throw new Error(t('Prepare an export first.'));
        const selection = await this.window.showQuickPick(versions.map(tree => ({
            label: tree === candidate ? t('New Export') : t('Base'), description: tree.tree, tree,
        })), { title: t('Draft Source') });
        if (!selection) return;
        const output = await this.destination('draft');
        if (!output) return;
        const { tree, fingerprint } = selection.tree;
        this.draft = await this.worker('draft', { output, source: { tree, fingerprint } });
        this.receipt = null;
    }

    async selectDraft() {
        const tree = await this.pick(t('Separate Draft Tree'), false, undefined, this.draft?.tree);
        if (!tree) return;
        this.draft = await this.worker('draft', { tree });
        this.receipt = null;
    }

    dirtyDraft() {
        return this.draft && vscode.workspace.textDocuments.some(document =>
            document.uri.scheme === 'file' && document.isDirty && inside(this.draft.tree, document.uri.fsPath));
    }

    requireSavedDraft() {
        if (!this.draft) throw new Error(t('Select or create a draft first.'));
        if (vscode.window.tabGroups.all.some(group => group.tabs.some(tab =>
            tab.input instanceof vscode.TabInputTextMerge && tab.input.result.scheme === 'file' &&
            inside(this.draft.tree, tab.input.result.fsPath)))) {
            throw new Error(t('Resolve the conflict and complete the merge in the Merge Editor before Review or Apply.'));
        }
        if (this.dirtyDraft()) throw new Error(t('Save all open draft changes.'));
    }

    async review(output) {
        this.requireSavedDraft();
        output = output || await this.destination('review');
        if (!output) return;
        this.requireSavedDraft();
        this.receipt = null;
        const merge = this.mergeDrafts.get(path.normalize(this.draft.tree).toLowerCase());
        const receipt = await this.worker('review', { draft: this.draft.tree, output, mergeDraft: merge?.mergeDraft });
        this.requireSavedDraft();
        this.receipt = receipt;
        await this.reviewReport();
    }

    async reviewReport() {
        if (!this.receipt) throw new Error(t('Run Review first.'));
        return this.documents.show('Review', this.receipt.text);
    }

    async apply() {
        return this.applyReviewed();
    }

    async applyReviewed(output) {
        this.requireSavedDraft();
        const receipt = this.receipt;
        if (receipt?.status !== 'offline_review_passed') throw new Error(t('Run Review with eligible changes first.'));
        if (!output) {
            output = await this.destination('result');
            if (!output || !await this.confirm(t('Apply the reviewed plan to a separate copy?\n{0}\n{1}', receipt.package, output))) return;
        }
        this.requireSavedDraft();
        if (this.receipt !== receipt) throw new Error(t('The draft changed. Run Review again.'));
        this.receipt = null;
        const result = await this.worker('apply', { receipt, output });
        const merge = this.mergeDrafts.get(path.normalize(receipt.package).toLowerCase());
        if (merge && receipt.merge_eligible) {
            await this.context.workspaceState.update(mergeResultKey, {
                version: 1,
                project: path.normalize(this.config.project),
                workspace: path.normalize(this.config.workspace),
                binding: merge.binding,
                result: path.normalize(result.destination),
                completion_sha256: result.completion_sha256,
                fingerprint: receipt.fingerprint,
                plan_hash: receipt.plan_hash,
            });
        }
        await this.showResult(result);
        return result;
    }

    async result() {
        const selected = await this.pick(t('Verified Result Directory'), false, undefined, this.lastResultPath || this.config.workspace);
        if (selected) await this.showResult(await this.worker('result', { result: selected }));
    }

    async showResult(result) {
        this.lastResult = result;
        this.lastResultPath = result.destination;
        const builds = result.builds.map(build => `${resultLabel(build.phase)}  ${build.errors}/${build.warnings}`).join('\n');
        const changes = result.changes.map(change =>
            `${[resultLabel(change.operation), resultLabel(change.part)].filter(Boolean).join(' ')} ${change.before_path} → ${change.after_path} [${change.guid}]`).join('\n');
        await this.documents.show('Result', [result.summary, changes, t('Builds (errors/warnings)'),
            builds, t('Preservation checks: {0}', result.preservation_checks.map(resultLabel).join(', ')),
            t('Repeat export matched'), result.project, result.tree,
            result.completion_sha256, result.limitations].join('\n\n'));
    }

    gitResult() {
        const selected = this.lastResult;
        const record = this.context.workspaceState.get(mergeResultKey);
        if (!validMergeResult(record, this.config, selected)) {
            throw new Error(t('Use Result to select the last verified merge Apply for this window, project, and working directory. The saved association is missing, outdated, or damaged.'));
        }
        const { binding } = record;
        const repo = binding.repo;
        const target = path.join(repo, 'tree');
        const workFolders = vscode.workspace.workspaceFolders || [];
        if (!workFolders.some(folder => folder.uri.scheme === 'file' &&
            samePath(repo, folder.uri.fsPath))) {
            throw new Error(t('Open the repository root in the current VS Code window: {0}', repo));
        }
        const protectedPaths = [target, selected.destination, path.join(repo, '.git')];
        const under = (root, uri) => uri?.scheme === 'file' && inside(root, uri.fsPath);
        const checkBuffers = () => {
            const dirty = vscode.workspace.textDocuments.find(document => document.isDirty &&
                [...protectedPaths, path.join(repo, '.gitattributes'), path.join(repo, '.gitignore')]
                    .some(root => under(root, document.uri)));
            if (dirty) throw new Error(t('Save open changes: {0}', dirty.uri.fsPath));
            for (const group of vscode.window.tabGroups.all) {
                for (const { input } of group.tabs) {
                    const file = [input?.uri, input?.original, input?.modified, input?.result, input?.base, input?.input1, input?.input2]
                        .find(uri => under(target, uri));
                    if (file) throw new Error(t('Close the export tree tab: {0}', file.fsPath));
                }
            }
        };
        const { result, completion_sha256, fingerprint, plan_hash } = record;
        const recheck = () => this.worker('transferProof', { result, completion_sha256, fingerprint, plan_hash });
        return { binding, workspace: this.config.workspace, recheck, confirm: message => this.confirm(message), checkBuffers,
            validate: paths => this.worker('gitValidate', { target, paths, draft: this.draft?.tree }) };
    }

    async startMerge() {
        const request = this.gitResult();
        const result = await startMerge({ ...request, proof: await request.recheck() });
        if (result) {
            this.log.appendLine(JSON.stringify(result, null, 2));
            const state = result.alreadyPending ? t('The Git merge is already in progress') : t('The Git merge started without a commit');
            this.window.showInformationMessage(t('{0} · conflicting paths: {1}. Transfer the verified Result.', state, result.conflicts));
        }
        return result;
    }

    async transferResult() {
        return this.transferVerified(this.gitResult());
    }

    async transferVerified(request) {
        const result = await transferResult({
            ...request,
            output: path.join(this.config.workspace, 'transfer-result-' + randomUUID().slice(0, 12)),
            proof: await request.recheck(),
            log: message => this.log.appendLine(message),
        });
        if (result) {
            this.log.appendLine(JSON.stringify(result, null, 2));
            this.window.showInformationMessage(t('Files staged: {0}. Confirm the commit in Source Control.', result.files) + ' ' +
                (result.backup ? t('Backup: {0}', result.backup) : t('Operation directory: {0}', result.output)));
            await vscode.commands.executeCommand('workbench.view.scm');
        }
        return result;
    }

    async openCopy() {
        const result = this.lastResult;
        if (!result) throw new Error(t('Run Result first.'));
        const output = await this.destination('inspection');
        if (!output) return;
        const copy = await this.worker('inspection', {
            result: result.destination, completion_sha256: result.completion_sha256, output,
        });
        // CODESYS expects quotes around the value, rather than the whole flag.
        // The bridge validates the inspection path as a Windows filesystem path.
        const args = ['--profile="CODESYS V3.5 SP21 Patch 4"', '--project="' + copy.project + '"'];
        return new Promise((resolve, reject) => {
            const child = spawn(copy.exe, args, {
                cwd: output, detached: true, stdio: 'ignore', shell: false, windowsVerbatimArguments: true,
            });
            child.once('error', reject);
            child.once('spawn', () => {
                this.log.appendLine(`CODESYS PID ${child.pid} ${copy.project}`);
                child.unref();
                resolve({ pid: child.pid, project: copy.project });
            });
        });
    }

    invalidate(event) {
        if (this.draft && event.document.uri.scheme === 'file' &&
            event.contentChanges.length && inside(this.draft.tree, event.document.uri.fsPath)) {
            this.receipt = null;
            this.refreshRows();
        }
    }
}

async function activate(context) {
    const log = vscode.window.createOutputChannel('STWeave');
    const documents = new Documents();
    const workflow = new Workflow(context, log, documents);
    const run = async (id, args) => {
        try {
            if (id === 'log') return log.show();
            if (['showChanges', 'stageReviewed', 'mergeBranch'].includes(id)) {
                return await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: actions[id] },
                    progress => workflow.operation(id, id === 'mergeBranch' ? [progress] : args));
            }
            return await workflow.operation(id, args);
        } catch (error) {
            const message = (actions[id] || id) + ' — ' + error.message;
            log.appendLine(message);
            if (id === 'stageReviewed' && error.message.includes(attributeTemplate)) {
                const title = actions.attributeTemplate;
                vscode.window.showErrorMessage(message, title).then(choice => {
                    if (choice === title) return vscode.commands.executeCommand(prefix + 'attributeTemplate');
                });
            } else vscode.window.showErrorMessage(message);
        }
    };
    context.subscriptions.push(log, workflow.panel.events, { dispose: () => workflow.stopWatching() },
        vscode.workspace.registerTextDocumentContentProvider(scheme, documents),
        vscode.window.registerTreeDataProvider('stweave.workflow', workflow.panel),
        vscode.workspace.onDidChangeTextDocument(event => workflow.invalidate(event)));
    for (const id of Object.keys(actions)) {
        context.subscriptions.push(vscode.commands.registerCommand(prefix + id, (...args) => run(id, args)));
    }
    if (workflow.config?.repo) workflow.watchBranch();
    if (workflow.config) await run('refresh');
    return workflow;
}

module.exports = { activate };
