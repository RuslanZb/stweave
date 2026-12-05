'use strict';

const path = require('node:path');
const fs = require('node:fs');
const os = require('node:os');
const { execFileSync } = require('node:child_process');

const manifest = require('./vscode/package.json');
const output = path.resolve(process.argv[2] || `${manifest.name}-${manifest.version}.vsix`);
if (fs.existsSync(output)) throw new Error('Output already exists: ' + output);
const entry = process.argv[3] ? path.resolve(process.argv[3]) : require.resolve('@vscode/vsce/vsce');
const version = JSON.parse(fs.readFileSync(path.join(path.dirname(entry), 'package.json'))).version;
if (version !== '3.6.0') throw new Error('Expected @vscode/vsce 3.6.0');
const stage = fs.mkdtempSync(path.join(os.tmpdir(), 'stweave-vsix-'));
try {
    // vsce ignores CONTRIBUTING.md by default even when it is present in the stage.
    fs.writeFileSync(path.join(stage, '.vscodeignore'), '!CONTRIBUTING.md\n');
    for (const relative of require('./files.json')) {
        const file = path.join(stage, relative);
        fs.mkdirSync(path.dirname(file), { recursive: true });
        fs.copyFileSync(path.join(__dirname, 'vscode', relative), file);
    }
    for (const file of ['README.md', 'README.ru.md', 'CONTRIBUTING.md', 'CONTRIBUTING.ru.md', 'LICENSE']) {
        // vsce stores the English README as extension/readme.md.
        const content = fs.readFileSync(path.join(__dirname, file), 'utf8');
        fs.writeFileSync(path.join(stage, file), content.replaceAll('(README.md)', '(readme.md)').replaceAll('(LICENSE)', '(LICENSE.txt)'));
    }
    execFileSync(process.execPath, [entry, 'package', '--no-dependencies',
        '--no-rewrite-relative-links', '--out', output], { cwd: stage, stdio: 'inherit',
        env: { ...process.env, TZ: 'UTC', SOURCE_DATE_EPOCH: '946684800' } });
} finally {
    fs.rmSync(stage, { recursive: true, force: true });
}
