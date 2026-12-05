'use strict';

const russian = { ...require('./panel-strings'), ...require('./runtime-strings') };

// Core Git operations also run in standalone Node.js tests, outside an extension host.
let language = 'en';
try {
    language = require('vscode').env.language;
} catch (error) {
    if (error.code !== 'MODULE_NOT_FOUND') throw error;
}

function t(english, ...values) {
    const template = /^ru(?:-|$)/i.test(language) && Object.hasOwn(russian, english)
        ? russian[english] : english;
    return template.replace(/\{(\d+)\}/g, (token, index) =>
        Number(index) < values.length ? String(values[index]) : token);
}

module.exports = { t };

