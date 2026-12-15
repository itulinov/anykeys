// wtype assigns synthetic keycodes. AnyKeys needs the original evdev codes.
#define _GNU_SOURCE
#include <linux/input-event-codes.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include <string.h>
#include <wayland-client.h>
#include <xkbcommon/xkbcommon.h>

static const struct wl_message key_requests[] = {
    {"keymap", "uhu", NULL}, {"key", "uuu", NULL},
};
static const struct wl_interface keyboard = {
    "zwp_virtual_keyboard_v1", 1, 2, key_requests, 0, NULL
};
static const struct wl_interface *create_types[] = {&wl_seat_interface, &keyboard};
static const struct wl_message manager_requests[] = {
    {"create_virtual_keyboard", "on", create_types}
};
static const struct wl_interface manager = {
    "zwp_virtual_keyboard_manager_v1", 1, 1, manager_requests, 0, NULL
};
static struct wl_proxy *factory;
static struct wl_seat *seat;

static void global(void *data, struct wl_registry *registry, uint32_t id,
                   const char *name, uint32_t version) {
    if (!strcmp(name, manager.name))
        factory = wl_registry_bind(registry, id, &manager, 1);
    if (!strcmp(name, "wl_seat"))
        seat = wl_registry_bind(registry, id, &wl_seat_interface, 1);
}

int main(void) {
    struct wl_display *display = wl_display_connect(NULL);
    if (!display) return 1;
    struct wl_registry *registry = wl_display_get_registry(display);
    const struct wl_registry_listener listener = {.global = global};
    wl_registry_add_listener(registry, &listener, NULL);
    if (wl_display_roundtrip(display) < 0 || !seat || !factory) return 2;
    struct wl_proxy *kbd = wl_proxy_marshal_constructor(factory, 0, &keyboard, seat, NULL);
    struct xkb_context *ctx = xkb_context_new(0);
    struct xkb_rule_names names = {.layout = "us"};
    struct xkb_keymap *map = xkb_keymap_new_from_names(ctx, &names, 0);
    if (!map || !kbd) return 3;
    char *text = xkb_keymap_get_as_string(map, XKB_KEYMAP_FORMAT_TEXT_V1);
    int fd = memfd_create("us", 0);
    uint32_t size = strlen(text) + 1;
    if (write(fd, text, size) != size) return 4;
    wl_proxy_marshal(kbd, 0, WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1, fd, size);
    close(fd);
    uint32_t codes[] = {KEY_F8, KEY_W, KEY_M};
    for (int i = 0; i < 6; ++i) {
        struct timespec now;
        clock_gettime(CLOCK_MONOTONIC, &now);
        uint32_t ms = now.tv_sec * 1000 + now.tv_nsec / 1000000;
        wl_proxy_marshal(kbd, 1, ms, codes[i / 2], (uint32_t)(1 - i % 2));
        if (wl_display_roundtrip(display) < 0) return 5;
        usleep(60000);
    }
    sleep(1);
    wl_display_disconnect(display);
}
