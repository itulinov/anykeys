local install = require("anykeys")
if hl then
    hl.monitor({ output = "", mode = "preferred", position = "auto", scale = "1" })
    hl.config({
        input = { kb_layout = "us,ru", kb_options = "grp:alt_shift_toggle" },
        ecosystem = { no_update_news = true, no_donation_nag = true },
        xwayland = { enabled = false },
    })
    local off = install(hl, function(count, status)
        hl.notification.create({ text = "AnyKeys · " .. count .. " · " .. status, timeout = 1200 })
    end)
    hl.bind("CTRL + ALT + F12", hl.dsp.exit(), { submap_universal = true })
    hl.bind("F6", hl.dsp.reload_config(), { submap_universal = true })
    hl.bind("F7", function() hl.exec_cmd('bash "$HOME/run.sh" client') end)
    hl.on("hyprland.start", function() hl.exec_cmd('bash "$HOME/run.sh" client') end)
    hl.bind("F4", off, { submap_universal = true })
    -- F5 до F8. За три секунды начать цепочку и удерживать M.
    -- Блокировщик не вызывает никаких функций адаптера.
    hl.bind("F5", function()
        hl.exec_cmd("sleep 3 && swaylock -c 202020")
    end, { submap_universal = true })
    return
end

-- Модель проверяет автомат, но не доставку событий композитором.
local api, hooks, maps, timers = {}, {}, { reset = {} }, {}
local map, target, total = "reset", "a", 0
function api.get_active_window() return { address = target } end
function api.get_current_submap() return map end
api.dsp = { submap = function(name) return name end }
function api.dispatch(name) map = name end
function api.define_submap(name, fn)
    maps[name], map = {}, name
    fn()
    map = "reset"
end
local marker
function api.bind(key, fn, opts)
    if opts and opts.description then marker = opts.description end
    local owner, id = maps[map], key .. (opts and opts.release and "-" or "+")
    owner[id] = fn
    return { unbind = function() owner[id] = nil end }
end
function api.on(name, fn)
    hooks[name] = fn
    return { remove = function() hooks[name] = nil end }
end
function api.timer(fn, opts)
    local t = { fire = fn, enabled = true }
    function t:set_enabled(value) self.enabled = value end
    timers[opts.timeout] = t
    return t
end
local off = install(api, function(count) total = count end)
local function send(seq)
    for token in seq:gmatch("%S+") do
        local key = token:gsub("^(%d+)", "code:%1")
        assert(maps[map][key], token)()
    end
end
local function idle(n)
    assert(map == "reset" and total == n)
    for _, t in pairs(timers) do assert(not t.enabled) end
end
send("74+ 74+ 74- 25+ 25+ 58+ 58+ 58-")
assert(total == 0)
send("25-")
idle(1)
send("74+ 74- 25+ 25- 58+ 58-")
idle(2)
for _, seq in ipairs({
    "74+ 74- 9+ 9-", "74+ 74- 25+ 9+ 9- 25-", "74+ 25+ 74- 25-",
    "74+ 74- 50+ 50-", "74+ 74- 38+ 38-", "74+ 74- mouse:272+",
}) do
    send(seq)
    idle(2)
end
send("74+ 74-")
local stale = timers[2000]
send("25+")
stale.fire()
assert(map ~= "reset" and not stale.enabled)
timers[2000].fire()
send("25-")
idle(2)
for _, seq in ipairs({"74+", "74+ 74- 25+ 58+", "74+ 9+"}) do
    send(seq)
    timers[10000].fire()
    idle(2)
end
for _, event in ipairs({"window.active", "window.close", "config.unload", "config.reloaded"}) do
    send("74+ 74-")
    hooks[event]()
    idle(2)
end
send("74+ 74- 25+ 25- 58+")
target = "b"
send("58-")
idle(2)
-- Потеря фокуса без отпусканий, включая ожидание после совпадения.
for _, seq in ipairs({"74+", "74+ 74- 25+", "74+ 74- 25+ 58+"}) do
    send(seq)
    hooks["window.active"](nil)
    idle(2)
end
local timer = api.timer
api.timer = function() error("test") end
send("74+")
idle(2)
api.timer = timer

local leader = maps.reset["code:74+"]
send("74+ 74-")
assert(map ~= "reset" and timers[2000].enabled)
off()
off()
idle(2)
assert(next(hooks) == nil)
for _, keys in pairs(maps) do assert(next(keys) == nil) end
-- Даже уже поставленный в очередь вызов F8 не должен начать захват.
leader()
idle(2)
print("Модель Lua пройдена")

-- Проверяем поставляемую карту отдельно от модели интеграции.
local capture = dofile("crates/anykeys-hyprland/capture.lua")
function api.get_loaded_plugins() return {} end
local disable = capture(api, 67, 2000, "test", {[0]={38,39}, [1]={38,38}})
assert(marker == "AnyKeys Lua 1.1 test")
for _, code in ipairs({9, 38, 39, 67}) do
    for _, suffix in ipairs({"+", "-"}) do
        assert(maps["anykeys-lua"]["code:" .. code .. suffix])
    end
end
disable()
assert(next(maps["anykeys-lua"]) == nil)
assert(maps.reset["CTRL + ALT + SHIFT + F12+"])
