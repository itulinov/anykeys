#include "../capture.hpp"
#include <cassert>
#include <linux/input-event-codes.h>


// EventBus.hpp also initializes unrelated compositor globals.
Log::CLogger::CLogger() = default;
CHyprColor::CHyprColor(float, float, float, float) {}

static bool locked, occupied;
static unsigned matches;

int main() {
    decltype(Event::bus()->m_events.input) input;
    auto& keyboard = input.keyboard;
    CSignalT<> lock;
    auto loop = wl_event_loop_create();
    uint32_t timeMs = UINT32_MAX - 10;
    auto tap = [&](uint32_t code, bool consumed = true) {
        for (auto state : {WL_KEYBOARD_KEY_STATE_PRESSED, WL_KEYBOARD_KEY_STATE_RELEASED}) {
            Event::SCallbackInfo info;
            keyboard.key.emit({.timeMs = timeMs, .keycode = code, .state = state}, info);
            assert(info.cancelled == consumed);
        }
    };
    {
        Capture capture(loop, input, lock, [] { return locked; }, [] { return uint8_t{0}; },
            [](uint32_t code, uint8_t mods) { return occupied && code == KEY_F8 && !mods; },
            [](const char* data, size_t len) {
                assert(std::string_view(data, len) == "\"example\"");
                ++matches;
            });

        occupied = true;
        tap(KEY_F8, false);
        tap(KEY_W, false);
        occupied = false;
        auto ctx = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
        xkb_rule_names names{.layout = "us,ru"};
        auto map = xkb_keymap_new_from_names(ctx, &names, XKB_KEYMAP_COMPILE_NO_FLAGS);
        assert(map);
        auto state = xkb_state_new(map);
        for (unsigned group : {0u, 1u}) {
            xkb_state_update_mask(state, 0, 0, 0, 0, 0, group);
            assert(xkb_state_key_get_utf32(state, KEY_W + 8) == (group ? U'ц' : U'w'));
            assert(xkb_state_key_get_utf32(state, KEY_M + 8) == (group ? U'ь' : U'm'));
            tap(KEY_F8);
            tap(KEY_W);
            tap(KEY_M);
            assert(matches == group * 2 + 1);
            tap(KEY_F8);
            tap(KEY_W);
            const uint32_t modifier = group ? KEY_LEFTCTRL : KEY_LEFTALT;
            Event::SCallbackInfo info;
            keyboard.key.emit({.timeMs = timeMs, .keycode = modifier, .state = WL_KEYBOARD_KEY_STATE_PRESSED}, info);
            assert(!info.cancelled);
            tap(KEY_LEFTSHIFT, false);
            keyboard.layout.emit({}, group ? "us" : "ru");
            keyboard.key.emit({.timeMs = timeMs, .keycode = modifier, .state = WL_KEYBOARD_KEY_STATE_RELEASED}, info);
            assert(!info.cancelled);
            xkb_state_update_mask(state, 0, 0, 0, 0, 0, 1 - group);
            tap(KEY_M);
            assert(matches == group * 2 + 2);
            tap(KEY_W, false);
        }
        xkb_state_unref(state);
        xkb_keymap_unref(map);
        xkb_context_unref(ctx);

        tap(KEY_F8);
        tap(KEY_W);
        Event::SCallbackInfo click;
        input.mouse.button.emit({.button = BTN_LEFT, .state = WL_POINTER_BUTTON_STATE_PRESSED}, click);
        assert(!click.cancelled);
        tap(KEY_M, false);
        tap(KEY_F8);
        tap(KEY_ESC);
        tap(KEY_W, false);
        tap(KEY_F8);
        tap(KEY_W);
        locked = true;
        lock.emit();
        tap(KEY_F8, false);
        tap(KEY_W, false);
        tap(KEY_M, false);
        locked = false;
        lock.emit();
        tap(KEY_M, false);
        assert(matches == 4);
        tap(KEY_W, false);
        tap(KEY_F8);
        Event::SCallbackInfo press, release;
        keyboard.key.emit({.timeMs = timeMs, .keycode = KEY_W, .state = WL_KEYBOARD_KEY_STATE_PRESSED}, press);
        assert(press.cancelled);
        keyboard.focus.emit({});
        keyboard.key.emit({.timeMs = timeMs, .keycode = KEY_W, .state = WL_KEYBOARD_KEY_STATE_RELEASED}, release);
        assert(release.cancelled);
        tap(KEY_M, false);
        tap(KEY_F8);
        tap(KEY_W);
        tap(KEY_CAPSLOCK, false);
        wl_event_loop_dispatch_idle(loop);
        keyboard.layout.emit({}, "ru");
        tap(KEY_M, false);
        tap(KEY_W, false);
        tap(KEY_F8);
        // Deliver queued events without sleeping, including a counter wrap.
        timeMs += 3000;
        tap(KEY_W, false);
        tap(KEY_F8);
        tap(KEY_W);
        timeMs += 3000;
        tap(KEY_M, false);
        assert(matches == 4);

        timeMs = UINT32_MAX - 10;
        tap(KEY_F8);
        timeMs += 20;
        tap(KEY_W);
        tap(KEY_M);
        assert(matches == 5);

        tap(KEY_F8);
        tap(KEY_W);
        tap(KEY_F7, false);
        keyboard.layout.emit({}, "ru");
        tap(KEY_M);
        assert(matches == 6);
    }
    tap(KEY_F8, false);
    wl_event_loop_destroy(loop);
}
