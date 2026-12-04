import GLib from 'gi://GLib';
import {compile, physicalKeys} from '../extension/sequences.js';
function json(path) {
    return JSON.parse(new TextDecoder().decode(GLib.file_get_contents(path)[1]));
}
const defaults = json('extension/default.json');
for (const test of json('tests/fixtures/sequences.json')) {
    const rules = test.rules.map((sequence, i) => ({...defaults.rules[0], id: String(i), sequence}));
    let valid = true;
    try { compile({...defaults, rules}); } catch { valid = false; }
    if (valid !== test.ok)
        throw Error('Validation mismatch: ' + JSON.stringify(test));
}
for (const [code, key] of json('tests/fixtures/keycodes.json')) {
    if (physicalKeys.get(code) !== key)
        throw Error('Unexpected physical code: ' + code);
}
