'use strict';

// Each test file runs in its own Node test process. Git invoked by the product
// and by the fixture must both use the fixture's repository and local identity.
for (const key of Object.keys(process.env)) {
    if (/^GIT_/i.test(key)) delete process.env[key];
}
Object.assign(process.env, {
    GIT_CONFIG_GLOBAL: 'NUL', GIT_CONFIG_NOSYSTEM: '1', GIT_TERMINAL_PROMPT: '0',
});
module.exports = require('node:fs').realpathSync.native(require('node:os').tmpdir());
