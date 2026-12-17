#include <hyprland/src/Compositor.hpp>
#include <hyprland/src/plugins/PluginAPI.hpp>
#include <hyprland/src/managers/input/InputManager.hpp>
#include <hyprland/src/managers/SessionLockManager.hpp>
#include <hyprland/src/ipc/s2/S2.hpp>

#include <hyprland/src/keybinds/Manager.hpp>
#include "capture.hpp"

static bool occupied(uint32_t code, uint8_t mods) {
    using namespace Keybinds;
    const auto index = code <= 68 ? code - 59 : code - 77;
    const SResolvedKey leader{.sym = XKB_KEY_F1 + index, .code = code + 8};
    for (const auto& bind : mgr()->registry().binds()) {
        if (!bind->enabled() || (!bind->hasFlag(BIND_FLAG_IGNORE_MODS) && bind->modifierMask() != Input::ModifierMask{mods}))
            continue;
        if (!bind->metadata().submap.empty() && !bind->hasFlag(BIND_FLAG_SUBMAP_UNIVERSAL) &&
            bind->metadata().submap != mgr()->currentSubmap())
            continue;
        if (bind->containsKey(leader) || bind->hasFlag(BIND_FLAG_CATCH_ALL))
            return true;
    }
    return false;
}

static std::unique_ptr<Capture> capture;

APICALL EXPORT std::string PLUGIN_API_VERSION() { return HYPRLAND_API_VERSION; }

APICALL EXPORT PLUGIN_DESCRIPTION_INFO PLUGIN_INIT(HANDLE) {
    if (std::string(__hyprland_api_get_hash()) != __hyprland_api_get_client_hash())
        throw std::runtime_error("Rebuild AnyKeys for this Hyprland version");
    for (const auto& bind : Keybinds::mgr()->registry().binds())
        if (bind->metadata().description.value_or("").starts_with("AnyKeys Lua") || bind->metadata().submap == "anykeys-lua" || bind->metadata().submap == "anykeys-poc")
            throw std::runtime_error("AnyKeys Lua already configured");
    capture = std::make_unique<Capture>(
        wl_display_get_event_loop(g_pCompositor->m_wlDisplay), Event::bus()->m_events.input, g_pSessionLockManager->m_events.lock,
        [] { return g_pSessionLockManager->isSessionLocked(); },
        [] { return static_cast<uint8_t>(g_pInputManager->getModsFromAllKBs()); },
        occupied,
        [](const char* json, size_t length) {
            IPC::Socket2::sock()->postEvent({"anykeys", std::string(json, length)});
        });
    return {"anykeys", "Physical key sequences", "AnyKeys", "1.1.3"};
}

APICALL EXPORT void PLUGIN_EXIT() {
    capture.reset();
}
