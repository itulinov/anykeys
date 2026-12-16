-- POC-001. Только для отдельного экземпляра Hyprland.
return function(hl, report)
    -- XKB = evdev + 8. Событие наблюдения не даёт права поглощать ввод.
    local F8, W, M = 74, 25, 58
    local map = "anykeys-poc"
    local enter, leave = hl.dsp.submap(map), hl.dsp.submap("reset")
    local current, matches = nil, 0

    local enabled, bindings, subscriptions = true, {}, {}

    local function stop(timer)
        if timer then timer:set_enabled(false) end
    end

    local function reset()
        local old = current
        current = nil
        if old or hl.get_current_submap() == map then
            hl.dispatch(leave)
        end
        if old then
            stop(old.hard)
            stop(old.gap)
        end
    end

    local function guarded(fn)
        return function(...)
            if not enabled then return end
            if not pcall(fn, ...) then
                reset()
                report(matches, "ошибка обработчика")
            end
        end
    end

    local function finish(s)
        if next(s.down) then return end
        local window = hl.get_active_window()
        local success = s.phase == "complete" and window and window.address == s.target
        reset()
        if success then matches = matches + 1 end
        report(matches, success and "совпадение" or "отмена")
    end

    local function cancel()
        if not current then return end
        current.phase = "cancel"
        stop(current.gap)
        current.gap = nil
        finish(current)
    end

    local function wait_for(s, code)
        s.phase = code
        stop(s.gap)
        local timer
        timer = hl.timer(guarded(function()
            if current == s and s.gap == timer then cancel() end
        end), { timeout = 2000, type = "oneshot" })
        s.gap = assert(timer)
    end

    local function start()
        local window = hl.get_active_window()
        if current or not window then return end
        local s = { target = window.address, phase = "leader", down = { [F8] = true } }
        current = s
        s.hard = assert(hl.timer(guarded(function()
            if current == s then
                reset()
                report(matches, "аварийный сброс")
            end
        end), { timeout = 10000, type = "oneshot" }))
        hl.dispatch(enter)
        assert(hl.get_current_submap() == map)
    end

    local function press(code)
        local s = current
        if not s or s.down[code] then return end
        s.down[code] = true
        if s.phase ~= code then
            cancel() -- включая Esc, модификаторы и ввод до отпускания F8
        elseif code == W then
            wait_for(s, M)
        else
            stop(s.gap)
            s.gap = nil
            s.phase = "complete"
        end
    end

    local function release(code)
        local s = current
        if not s or not s.down[code] then return end
        s.down[code] = nil
        if s.phase == "leader" then
            wait_for(s, W)
        elseif s.phase == "complete" or s.phase == "cancel" then
            finish(s)
        end
    end

    local function bind(...)
        bindings[#bindings + 1] = assert(hl.bind(...))
    end

    local function on(name, fn)
        subscriptions[#subscriptions + 1] = assert(hl.on(name, guarded(fn)))
    end

    local function off()
        if not enabled then return end
        enabled = false
        reset()
        for _, sub in ipairs(subscriptions) do sub:remove() end
        for _, binding in ipairs(bindings) do binding:unbind() end
        subscriptions, bindings = {}, {}
    end

    local function bind_pair(code, down)
        local key = "code:" .. code
        bind(key, guarded(down), { ignore_mods = true })
        bind(key, guarded(function() release(code) end),
            { ignore_mods = true, release = true })
    end

    reset()
    bind("code:" .. F8, guarded(start))
    -- Отпускание лидера может относиться к исходной карте.
    bind("code:" .. F8, guarded(function() release(F8) end), { release = true })
    hl.define_submap(map, function()
        for code = 9, 255 do
            bind_pair(code, function() press(code) end)
        end
        bind("catchall", guarded(cancel), { ignore_mods = true })
        for button = 272, 279 do
            bind("mouse:" .. button, guarded(cancel), { ignore_mods = true })
        end
    end)
    -- В HL.EventName нет отдельного события блокировки. При потере
    -- фокуса без нового окна отпускания могут уже не прийти.
    on("window.active", function(window)
        if window then cancel() else reset() end
    end)
    on("window.close", cancel)
    on("config.unload", reset)
    on("config.reloaded", reset)
    on("hyprland.shutdown", reset)

    -- Диагностика формата без записи или вывода произвольных кодов.
    local observed = false
    on("input.keyboard.key", function(event, state)
        if observed or not current or current.phase ~= "leader" then return end
        local key = event
        if type(event) == "table" then
            key, state = event.keycode or event.key, event.state
        end
        if state == 0 or state == false or state == "released" then
            observed = true
            report(matches, key == F8 - 8 and "F8 evdev 66" or
                key == F8 and "F8 XKB 74" or "формат события не подтверждён")
        end
    end)
    return off
end
