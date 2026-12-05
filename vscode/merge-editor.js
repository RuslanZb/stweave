'use strict';

const { t } = require('./i18n');

const vscode = require('vscode');
const path = require('node:path');

function isMergeTab(tab, result) {
    return tab.input instanceof vscode.TabInputTextMerge &&
        path.relative(tab.input.result.fsPath, result) === '';
}

function hasMergeTab(result) {
    return vscode.window.tabGroups.all.some(group => group.tabs.some(tab => isMergeTab(tab, result)));
}

async function openMergeEditor(conflict, left, right, inputs) {
    const command = '_open.mergeEditor';
    if (!(await vscode.commands.getCommands()).includes(command)) {
        throw new Error(t('The Merge Editor command is unavailable in this version of VS Code.'));
    }
    // This internal command returns before the workbench has opened the tab.
    await vscode.commands.executeCommand(command, {
        base: inputs.base,
        input1: { uri: inputs.left, title: left },
        input2: { uri: inputs.right, title: right },
        output: vscode.Uri.file(conflict.result),
    });
    for (let attempt = 0; attempt < 40; attempt++) {
        if (hasMergeTab(conflict.result)) return;
        await new Promise(resolve => setTimeout(resolve, 50));
    }
    throw new Error(t('VS Code did not open a Merge Editor tab.'));
}

module.exports = { openMergeEditor };
