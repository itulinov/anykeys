-- Loaded only from an explicitly generated AnyKeys configuration.
return function(api, leader, timeout, revision, rules)
    for _, plugin in ipairs(api.get_loaded_plugins()) do
        assert(plugin.name ~= "anykeys", "AnyKeys native plugin active. Start a fresh session.")
    end
    assert(not _G.anykeysLua, "Duplicate AnyKeys Lua configuration")
    local root, map = {}, "anykeys-lua"
    local keys = {[leader]=true, [9]=true}
    for index, sequence in pairs(rules) do
        local node = root
        for _, code in ipairs(sequence) do
            keys[code] = true
            node[code] = node[code] or {}
            node = node[code]
        end
        node.index = index
    end

    local current, enabled = nil, true
    local bindings, hooks = {}, {}
    local enter, leave = api.dsp.submap(map), api.dsp.submap("reset")
    local function stop(t)
        if t then t:set_enabled(false) end
    end
    local function reset()
        local old = current
        current = nil
        if api.get_current_submap() == map then api.dispatch(leave) end
        if old then
            stop(old.hard)
            stop(old.poll)
            stop(old.gap)
        end
    end
    local function guarded(fn)
        return function(...)
            if enabled and not pcall(fn, ...) then reset() end
        end
    end
    local function off()
        if not enabled then return end
        enabled = false
        reset()
        for _, binding in ipairs(bindings) do binding:unbind() end
        for _, hook in ipairs(hooks) do hook:remove() end
    end
    local function bind(key, fn, opts)
        bindings[#bindings+1] = assert(api.bind(key, guarded(fn), opts))
    end
    local function wait(s)
        stop(s.gap)
        local timer
        timer = assert(api.timer(guarded(function()
            if current == s and s.gap == timer then reset() end
        end), {timeout=timeout, type="oneshot"}))
        s.gap = timer
    end
    local function start()
        local w = api.get_active_window()
        if current or not w then return end
        local s = {address=w.address, previous=api.get_current_submap(), down={[leader]=true}}
        current = s
        s.hard = assert(api.timer(guarded(function()
            if current == s then reset() end
        end), {timeout=10000, type="oneshot"}))
        api.dispatch(enter)
        assert(api.get_current_submap() == map)
    end
    local function release(code)
        local s = current
        if not s or not s.down[code] then return end
        s.down[code] = nil
        if code == leader then
            s.node = root
            wait(s)
        elseif s.node.index and not next(s.down) then
            local w = api.get_active_window()
            reset()
            if api.get_current_submap() == s.previous and w and w.address == s.address then
                api.dispatch(api.dsp.event(("anykeys.lua.v1,%s,%d,%s"):format(
                    revision, s.node.index, s.address)))
            end
        end
    end

    local function press(code)
        local s = current
        if not s or s.down[code] then return end
        local overlap = next(s.down) ~= nil
        s.down[code] = true
        s.node = s.node and s.node[code]
        if not s.node then
            reset()
        elseif s.node.index then
            stop(s.gap)
            s.gap = nil
            if overlap then
                -- A chord can suppress individual release bindings. Reconcile
                -- held XKB codes outside the keybind callback as a fallback.
                s.poll = assert(api.timer(guarded(function()
                    if current ~= s then return end
                    for held in pairs(s.down) do
                        if not api.is_key_down(held) then release(held) end
                    end
                end), {timeout=10, type="repeat"}))
            end
        else
            wait(s)
        end
    end

    -- Keep this marker after emergency disable so a service restart stays in Lua mode.
    _G.anykeysLua = {off=off}
    _G.anykeysLua.marker = assert(api.bind("CTRL + ALT + SHIFT + F12", off,
        {submap_universal=true, description="AnyKeys Lua 1.1 " .. revision}))
    _G.anykeysLua.start = assert(api.on("hyprland.start", function()
        api.exec_cmd("/usr/bin/anykeys-hyprland --start")
    end))
    if not next(root) then return off end
    local function install()
        for _, name in ipairs({"window.active","window.close","config.unload",
                              "config.reloaded","hyprland.shutdown","layer.opened"}) do
            hooks[#hooks+1] = assert(api.on(name, guarded(reset)))
        end
        local ready = false
        api.define_submap(map, function()
            for code in pairs(keys) do
                bind("code:"..code, function() press(code) end, {ignore_mods=true})
                bind("code:"..code, function() release(code) end, {ignore_mods=true, release=true})
            end
            bind("catchall", reset, {ignore_mods=true})
            for button=272,279 do bind("mouse:"..button, reset, {ignore_mods=true}) end
            ready = true
        end)
        assert(ready, "AnyKeys Lua submap registration failed")
        bind("code:"..leader, function() release(leader) end, {release=true})
        bind("code:"..leader, start)
    end
    local ok, err = pcall(install)
    if not ok then off(); error(err) end
    return off
end
