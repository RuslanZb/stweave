'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const { execFileSync } = require('node:child_process');
const Module = require('node:module');

async function exercise(language) {
    const ru = language === 'ru';
    const result = path.resolve('Станция {1}', 'implementation.st');
    let editorArgs;
    class MergeInput { constructor() { this.result = { fsPath: result }; } }
    const api = {
        env: { language }, ThemeIcon: class {}, TabInputTextMerge: MergeInput,
        Uri: { file: fsPath => ({ fsPath }) },
        window: { tabGroups: { all: [{ tabs: [{ input: new MergeInput() }] }] } },
        commands: { getCommands: async () => ['_open.mergeEditor'],
            executeCommand: async (id, args) => { assert.equal(id, '_open.mergeEditor'); editorArgs = args; } },
    };
    const load = Module._load;
    Module._load = function (id, ...args) {
        return id === 'vscode' ? api : load.call(this, id, ...args);
    };
    const { changeRows, documentText } = require('../vscode/review-view');
    const { openMergeEditor } = require('../vscode/merge-editor');
    const { conflictInputs } = require('../vscode/git-merge');
    const { gitRecords } = require('../vscode/git-export');
    const { t } = require('../vscode/i18n');

    for (const [english, russian] of Object.entries(require('../vscode/runtime-strings'))) {
        const slots = text => (text.match(/\{\d+\}/g) || []).sort();
        assert.deepEqual(slots(english), slots(russian), english);
        const args = slots(english).map((_, index) => 'значение ' + index + ' {0}');
        const expected = (ru ? russian : english).replace(/\{(\d+)\}/g, (_, index) => args[index]);
        assert.equal(t(english, ...args), expected, english);
    }

    const directory = 'objects/Станция {1}';
    const name = directory + '/implementation.st';
    const [objects, config, other] = changeRows({
        id: 'check', entries: [name],
        changes: [name, '.native/baseline.export', 'project.json'].map(name => ({ name, status: 'modified' })),
        descriptor: { objects: [{ name: 'Станция {1}', directory }] },
    });
    assert.deepEqual([objects.label, config.label, other.label], ru ?
        ['Объекты', 'Конфигурация', 'Остальные файлы'] : ['Objects', 'Configuration', 'Other files']);
    const [station] = objects.children;
    const [item] = station.children;
    assert.equal(station.label, 'Станция {1}');
    assert.equal(item.label, ru ? 'Реализация' : 'Implementation');
    assert.equal(item.description, ru ? 'Изменён' : 'Modified');
    assert.equal(item.command.title, (ru ? 'Открыть сравнение ' : 'Open comparison for ') + name);
    assert.deepEqual(item.command.arguments, ['check', name]);
    const st = '// Проверка {1}\r\nN := 12;';
    assert.equal(documentText(Buffer.from(st), name), st);
    const digest = documentText(Buffer.from([0]), 'Станция.project', () => 'abcdef');
    assert.equal(digest, ru ? 'Файл Станция.project\nРазмер в байтах: 1\nSHA-256: abcdef\n' :
        'File: Станция.project\nSize in bytes: 1\nSHA-256: abcdef\n');
    assert.throws(() => gitRecords('partial'), {
        message: ru ? 'Неполный ответ Git.' : 'Git returned an incomplete response.',
    });
    await assert.rejects(conflictInputs({ base: result }, () => true), {
        message: (ru ? 'Вход Merge Editor содержит несохранённые изменения: ' :
            'A Merge Editor input has unsaved changes: ') + result,
    });
    const inputs = { base: 'base', left: 'left', right: 'right' };
    await openMergeEditor({ result }, 'Участок A', 'Line B', inputs);
    assert.deepEqual(editorArgs, { base: 'base', input1: { uri: 'left', title: 'Участок A' },
        input2: { uri: 'right', title: 'Line B' }, output: { fsPath: result } });
    api.commands.getCommands = async () => [];
    await assert.rejects(openMergeEditor({ result }, 'A', 'B', inputs), {
        message: ru ? 'Команда Merge Editor недоступна в этой версии VS Code.' :
            'The Merge Editor command is unavailable in this version of VS Code.',
    });
}

if (process.argv[2]) {
    exercise(process.argv[2]).catch(error => { console.error(error); process.exitCode = 1; });
} else {
    for (const language of ['en', 'ru', 'de']) {
        test('Review, Git and Merge Editor UI in ' + language, () => {
            execFileSync(process.execPath, [__filename, language], { stdio: 'inherit' });
        });
    }
}
