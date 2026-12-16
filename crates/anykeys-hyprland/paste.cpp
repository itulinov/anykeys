// Stateless Lua entry point for Socket1. No capture hooks or plugin registration.
#include <hyprland/src/Compositor.hpp>
#include <hyprland/src/plugins/PluginAPI.hpp>
#include <hyprland/src/config/shared/actions/ConfigActions.hpp>
#include <hyprland/src/desktop/state/FocusState.hpp>
#include <hyprland/src/devices/IKeyboard.hpp>
#include <hyprland/src/keybinds/Resolver.hpp>
#include <hyprland/src/managers/SeatManager.hpp>
#include <hyprland/src/managers/SessionLockManager.hpp>
#include <hyprland/src/managers/input/InputManager.hpp>
#include <lua.hpp>
#include "paste.hpp"

static bool paste(std::string_view address, std::string_view mods, lua_Integer code) {
    if (std::string_view(__hyprland_api_get_hash()) != __hyprland_api_get_client_hash())
        return false;
    if (!(code == 143 && mods.empty()) && !(code == 55 && (mods == "CTRL" || mods == "CTRL SHIFT")))
        return false;
    const auto window = Desktop::focusState()->window();
    const auto keyboard = g_pSeatManager->m_keyboard.lock();
    if (!window || !keyboard || g_pSessionLockManager->isSessionLocked() ||
        address != std::format("0x{:x}", reinterpret_cast<uintptr_t>(window.get())) ||
        g_pSeatManager->m_state.keyboardFocus.lock() != window->wlSurface()->resource())
        return false;

    auto state = keyboard->m_modifiersState;
    state.depressed |= g_pInputManager->hyprlandModsToXkb(keyboard, g_pInputManager->getModsFromAllKBs());
    return pasteAndRestore(*g_pSeatManager, state, [&] {
        return Config::Actions::pass(Keybinds::modMaskFromString(std::string(mods)), code, window).has_value();
    });
}

extern "C" int anykeys_paste(lua_State* L) {
    const auto address = luaL_checkstring(L, 1);
    const auto mods = luaL_checkstring(L, 2);
    const auto code = luaL_checkinteger(L, 3);
    if (!paste(address, mods, code))
        return luaL_error(L, "AnyKeys: incompatible Hyprland, unavailable target or failed paste");
    return 0;
}
