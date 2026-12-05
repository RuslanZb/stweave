'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

function generate(destination) {
    if (!destination) throw new Error('Usage: node demo/create.cjs <new-directory>');
    const output = path.resolve(destination);
    fs.mkdirSync(output); // Refuse existing directories, including unfinished attempts.
    const repo = path.join(output, 'repo');
    const codesys = 'C:/Program Files/CODESYS 3.5.21.40/CODESYS/Common/CODESYS.exe';
    const script = path.join(__dirname, 'create_projects.py');
    const log = execFileSync(codesys, ['--profile="CODESYS V3.5 SP21 Patch 4"', '--culture=en',
        '--runscript="' + script + '"', '--noUI'], { cwd: output, windowsHide: true,
        windowsVerbatimArguments: true, env: { ...process.env, CODESYS_DEMO_OUTPUT: output },
        timeout: 240000, encoding: 'utf8' });
    if (!log.includes('DEMO_PROJECTS_VERIFIED')) throw new Error('CODESYS: ' + log);
    const env = { ...process.env };
    for (const key of Object.keys(env)) if (/^GIT_/i.test(key)) delete env[key];
    Object.assign(env, { GIT_CONFIG_GLOBAL: 'NUL', GIT_CONFIG_NOSYSTEM: '1', GIT_TERMINAL_PROMPT: '0' });
    fs.mkdirSync(repo);
    const git = (...args) => execFileSync('git.exe', ['-C', repo, ...args], { windowsHide: true, env });
    git('init', '-q', '--template=', '-b', 'base');
    for (const [key, value] of Object.entries({ 'core.hooksPath': 'NUL', 'core.autocrlf': 'false',
        'commit.gpgSign': 'false', 'user.name': 'Demo', 'user.email': 'demo@example.invalid' })) {
        git('config', key, value);
    }
    fs.writeFileSync(path.join(repo, '.gitattributes'),
        '/tree/** -text -filter -ident -working-tree-encoding -crlf -eol\n/tree/**/*.st diff\n/tree/**/*.project -diff\n');
    const exporter = path.resolve(__dirname, '../vscode/backend/tools/project.ps1');
    for (const branch of ['base', 'tiles', 'edges']) {
        const project = path.join(output, branch + '.project');
        const exported = path.join(output, 'export-' + branch);
        execFileSync('powershell.exe', ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', exporter,
            '-Action', 'Export', '-Project', project, '-Output', exported], { windowsHide: true, stdio: 'inherit' });
        const tree = path.join(exported, 'tree');
        if (!fs.readFileSync(path.join(tree, '.native/baseline.project')).equals(fs.readFileSync(project))) {
            throw new Error('Snapshot differs from ' + branch);
        }
        if (branch !== 'base') git('switch', '-qc', branch, 'base');
        fs.cpSync(tree, path.join(repo, 'tree'), { recursive: true });
        git('add', '--', '.gitattributes', 'tree');
        git('commit', '-qm', { base: 'Add tile arithmetic example', tiles: 'Count eight rows of tiles',
            edges: 'Count six horizontal edges' }[branch]);
    }
    git('switch', '-q', 'tiles');
    if (git('status', '--porcelain').length || git('remote').length) throw new Error('Unexpected repository state');
    console.log('Open folder: ' + repo + '\nSelect project: ' + path.join(output, 'tiles.project') +
        '\nMerge incoming branch: edges');
}

try { generate(process.argv[2]); }
catch (error) { console.error(error); process.exitCode = 1; }
