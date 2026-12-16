#pragma once

// Hyprland 0.57.2 Actions::pass ends with sendKeyboardMods(0,0,0,0).
// Restore the client in the same compositor callback, even on an error reply.
template<class Seat, class State, class Dispatch>
bool pasteAndRestore(Seat& seat, State state, Dispatch dispatch) {
    const bool ok = dispatch();
    seat.sendKeyboardMods(state.depressed, state.latched, state.locked, state.group);
    return ok;
}
