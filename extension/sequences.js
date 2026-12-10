// Hardware codes delivered by Clutter on the native Wayland backend.
export const physicalKeys = new Map();
for (const [first, row] of [[10, '1234567890'], [24, 'QWERTYUIOP'], [38, 'ASDFGHJKL'], [52, 'ZXCVBNM']]) {
    [...row].forEach((letter, offset) => physicalKeys.set(first + offset, 'KEY_' + letter));
}
const keys = new Set(physicalKeys.values());
const modifiers = new Set(['Ctrl', 'Shift', 'Alt', 'Super']);

export function accelerator(leader) {
    if (typeof leader !== 'string')
        throw Error('Некорректный лидер');
    const parts = leader.split('+');
    const key = parts.pop();
    if (!/^F([1-9]|1[0-2])$/.test(key) || parts.some(p => !modifiers.has(p)) ||
        new Set(parts).size !== parts.length)
        throw Error('Выберите F1–F12 и допустимые модификаторы');
    return [...modifiers].filter(m => parts.includes(m)).map(m => '<' + m + '>').join('') + key;
}

export function compile(config) {
    if (config?.version !== 1 || typeof config.enabled !== 'boolean' ||
        typeof config.revision !== 'string' ||
        !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(config.revision) ||
        !Number.isInteger(config.timeout_ms) || config.timeout_ms < 1 || config.timeout_ms > 10000 ||
        !Array.isArray(config.rules))
        throw Error('Некорректная версия, редакция или поля конфигурации');
    accelerator(config.leader);
    if (config.chatgpt_script !== undefined && config.chatgpt_script !== null &&
        (typeof config.chatgpt_script !== 'string' || config.chatgpt_script.includes('\0')))
        throw Error('Некорректный скрипт Python');
    const overrides = config.paste_overrides;
    if (!overrides || typeof overrides !== 'object' || Array.isArray(overrides) ||
        Object.entries(overrides).some(([id, chord]) => !id.trim() ||
            !['Ctrl+V', 'Ctrl+Shift+V'].includes(chord)))
        throw Error('Некорректное сочетание вставки');
    const root = {next: new Map()};
    const ids = new Set();
    for (const rule of config.rules) {
        if (!rule || typeof rule.id !== 'string' || !rule.id.trim() || ids.has(rule.id) ||
            typeof rule.name !== 'string' || typeof rule.enabled !== 'boolean' ||
            (rule.action !== undefined && !['paste', 'chatgpt'].includes(rule.action)) ||
            typeof rule.text !== 'string' || rule.text.includes('\0') ||
            !Array.isArray(rule.sequence) || rule.sequence.length < 1 || rule.sequence.length > 8 ||
            rule.sequence.some(key => !keys.has(key)))
            throw Error('Некорректные поля правила или последовательность');
        ids.add(rule.id);
        if (!rule.enabled)
            continue;
        let node = root;
        for (const key of rule.sequence) {
            if (node.rule)
                throw Error('Одна цепочка является началом другой');
            if (!node.next.has(key))
                node.next.set(key, {next: new Map()});
            node = node.next.get(key);
        }
        if (node.rule || node.next.size)
            throw Error('Совпадение или конфликт начала цепочки');
        node.rule = rule;
    }
    return root;
}
