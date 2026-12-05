'use strict';

const { t } = require('./i18n');

const vscode = require('vscode');
const path = require('node:path');

const labels = {
    'declaration.st': t('Declaration'), 'implementation.st': t('Implementation'),
    '_object.json': t('Object properties'), 'task-calls.json': t('Task calls'),
    '.native/baseline.export': t('Configuration and objects (native XML)'),
    '.native/inventory.json': t('Project inventory'), '.native/baseline.project': t('.project snapshot'),
    'project.json': t('Export information'),
};
const statuses = { added: t('Added'), modified: t('Modified'), removed: t('Removed') };
const icons = { added: 'diff-added', modified: 'diff-modified', removed: 'diff-removed' };
const icon = name => new vscode.ThemeIcon(name);

function changeRows(review) {
    const objects = new Map(), config = [], other = [];
    for (const { name, status } of review.changes) {
        const leaf = path.posix.basename(name);
        const label = labels[name] || labels[leaf] || name;
        const row = { label, description: statuses[status], tooltip: name, iconPath: icon(icons[status]),
            command: { title: t('Open comparison for {0}', name), command: 'stweave.openReviewedDiff',
                arguments: [review.id, name] } };
        if (name.startsWith('objects/')) {
            const directory = path.posix.dirname(name);
            if (!objects.has(directory)) objects.set(directory, []);
            objects.get(directory).push(row);
        } else if (['.native/baseline.export', '.native/inventory.json'].includes(name)) config.push(row);
        else other.push(row);
    }
    const section = (label, children, symbol) => ({ label, children, description: String(children.length), iconPath: icon(symbol) });
    const xml = config.find(row => row.tooltip === '.native/baseline.export');
    if (xml && review.nativeChanges) {
        const changed = new Set(review.nativeChanges.guids);
        xml.children = review.descriptor.objects.filter(node => changed.has(node.guid)).map(node => ({
            label: node.name, description: t(node.kind), tooltip: node.guid, command: xml.command,
        }));
        xml.children.push(...review.nativeChanges.notes.map(label => ({ label, command: xml.command })));
    }
    const descriptors = new Map(review.descriptor.objects.map(node => [node.directory, node]));
    const rows = [...objects].map(([directory, children]) => {
        const st = children.filter(row => row.tooltip.endsWith('.st'));
        const primary = st.length === 1 ? st[0] : children.length === 1 ? children[0] : null;
        return { label: descriptors.get(directory)?.name || path.posix.basename(directory),
            description: path.posix.dirname(directory).replace(/^objects\/?/, ''),
            tooltip: directory, children, iconPath: icon('symbol-object'), command: primary?.command };
    });
    return [{ ...section(t('Objects'), rows, 'symbol-namespace'), expanded: !!review.entries.length },
        section(t('Configuration'), config, 'settings-gear'),
        section(t('Other files'), other, 'files')].filter(row => row.children.length);
}

function documentText(bytes, name, sha256) {
    if (!bytes) return '';
    const summary = () => t('File: {0}\nSize in bytes: {1}\nSHA-256: {2}\n', name, bytes.length, sha256(bytes));
    if (name.toLowerCase().endsWith('.project')) return summary();
    const bom = bytes.subarray(0, 2).toString('hex');
    const encoding = { fffe: 'utf-16le', feff: 'utf-16be' }[bom] || 'utf-8';
    try {
        const text = new TextDecoder(encoding, { fatal: true }).decode(bytes);
        return text.includes('\0') ? summary() : text;
    } catch { return summary(); }
}

module.exports = { changeRows, documentText, icon };
