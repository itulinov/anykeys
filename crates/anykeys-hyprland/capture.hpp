#pragma once
#include <hyprland/src/event/EventBus.hpp>
#include <memory>
#include <wayland-server-core.h>

extern "C" {
struct PluginState;
PluginState* anykeys_init(bool (*occupied)(uint32_t, uint8_t));
void anykeys_free(PluginState*);
bool anykeys_waiting_layout(PluginState*);
void anykeys_layout(PluginState*);
void anykeys_layout_idle(PluginState*);
void anykeys_lock(PluginState*);
void anykeys_cancel(PluginState*);
void anykeys_pointer_press(PluginState*);
bool anykeys_key(PluginState*, uint32_t, uint32_t, bool, uint8_t, bool (*)(uint32_t, uint8_t), void (*)(const char*, size_t));
}


struct Capture {
    std::unique_ptr<PluginState, decltype(&anykeys_free)> adapter;
    CHyprSignalListener key, lock, focus, button, layout;

    std::unique_ptr<wl_event_source, decltype(&wl_event_source_remove)> confirmation{nullptr, wl_event_source_remove};

    Capture(wl_event_loop* loop, auto& input, CSignalT<>& locked, bool (*isLocked)(), uint8_t (*mods)(),
            bool (*occupied)(uint32_t, uint8_t), void (*emit)(const char*, size_t))
        : adapter(anykeys_init(occupied), anykeys_free) {
        if (!adapter)
            throw std::runtime_error("Cannot load AnyKeys configuration");

        auto cancel = [this] { anykeys_cancel(adapter.get()); };
        lock = locked.listen([this] { anykeys_lock(adapter.get()); });
        layout = input.keyboard.layout.listen([this](SP<IKeyboard>, const std::string&) {
            if (confirmation) {
                confirmation.reset();
                anykeys_layout(adapter.get());
            }
        });
        focus = input.keyboard.focus.listen(cancel);
        button = input.mouse.button.listen([this](const IPointer::SButtonEvent& event,
                                                  Event::SCallbackInfo&) {
            if (event.state == WL_POINTER_BUTTON_STATE_PRESSED)
                anykeys_pointer_press(adapter.get());
        });
        key = input.keyboard.key.listen([this, loop, isLocked, mods, occupied, emit](const IKeyboard::SKeyEvent& event,
                                                             Event::SCallbackInfo& info) {
            confirmation.reset();
            if (info.cancelled || isLocked())
                return;
            info.cancelled = anykeys_key(adapter.get(), event.timeMs, event.keycode,
                                         event.state == WL_KEYBOARD_KEY_STATE_PRESSED, mods(), occupied, emit);
            // Hyprland processes bindings after the key callback. Ignore layout
            // notifications from later dispatches, even if no further key arrives.
            if (!info.cancelled && anykeys_waiting_layout(adapter.get())) {
                confirmation.reset(wl_event_loop_add_idle(loop, [](void* data) {
                    // Wayland removes the idle source after the callback.
                    auto* capture = static_cast<Capture*>(data);
                    capture->confirmation.release();
                    anykeys_layout_idle(capture->adapter.get());
                }, this));
            }
        });
    }
};
