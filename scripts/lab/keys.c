#define _GNU_SOURCE
// wtype assigns synthetic keycodes. AnyKeys needs the original evdev codes.
#include <stdlib.h>
#include <stdio.h>
#include <linux/input-event-codes.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include <string.h>
#include <wayland-client.h>
#include <xkbcommon/xkbcommon.h>

static const struct wl_message key_requests[] = {
    {"keymap", "uhu", NULL}, {"key", "uuu", NULL}, {"modifiers","uuuu",NULL},
};
static const struct wl_interface keyboard = {
    "zwp_virtual_keyboard_v1", 1, 3, key_requests, 0, NULL
};
static const struct wl_interface *create_types[] = {&wl_seat_interface, &keyboard};
static const struct wl_message manager_requests[] = {
    {"create_virtual_keyboard", "on", create_types}
};
static const struct wl_interface manager = {
    "zwp_virtual_keyboard_manager_v1", 1, 1, manager_requests, 0, NULL
};
static const struct wl_message pointer_req[] = {{"motion","uff",NULL},{"motion_absolute","uuuuu",NULL},{"button","uuu",NULL},{"axis","uuf",NULL},{"frame","",NULL}};
static const struct wl_interface pointer={"zwlr_virtual_pointer_v1",1,5,pointer_req,0,NULL};
static const struct wl_interface *ptypes[]={&wl_seat_interface,&pointer};
static const struct wl_message pm_req[]={{"create_virtual_pointer","?on",ptypes}};
static const struct wl_interface pm={"zwlr_virtual_pointer_manager_v1",1,1,pm_req,0,NULL};
static struct wl_proxy *pf;
static struct wl_proxy *factory;
static struct wl_seat *seat;

static void global(void *data, struct wl_registry *registry, uint32_t id,
                   const char *name, uint32_t version) {
    if (!strcmp(name,pm.name)) pf=wl_registry_bind(registry,id,&pm,1);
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
    struct xkb_rule_names names = {.layout = getenv("LAYOUT") ?: "us"};
    struct xkb_keymap *map = xkb_keymap_new_from_names(ctx, &names, 0);
    if (!map || !kbd) return 3;
    char *text = xkb_keymap_get_as_string(map, XKB_KEYMAP_FORMAT_TEXT_V1);
    int fd = memfd_create("us", 0);
    uint32_t size = strlen(text) + 1;
    if (write(fd, text, size) != size) return 4;
    wl_proxy_marshal(kbd, 0, WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1, fd, size);
    close(fd);
    struct wl_proxy *mouse=pf?wl_proxy_marshal_constructor(pf,0,&pointer,seat,NULL):NULL;
    unsigned mods=0, caps=0;
    int code;
    while(scanf("%d",&code)==1){
        if(!code){ puts("ok"); fflush(stdout); continue; }
        if(code==700){wl_proxy_marshal(kbd,2,0u,0u,0u,1u);wl_display_roundtrip(display);continue;}
        if(abs(code)>=1000){usleep(abs(code)*100);continue;}
        struct timespec now;
        clock_gettime(CLOCK_MONOTONIC, &now);
        uint32_t ms=now.tv_sec*1000+now.tv_nsec/1000000;
        if(abs(code)==272){
            if(!mouse)return 7;
            wl_proxy_marshal(mouse,2,ms,272u,(uint32_t)(code>0));
            wl_proxy_marshal(mouse,4);
        } else {
            wl_proxy_marshal(kbd,1,ms,abs(code),(uint32_t)(code>0));
            unsigned bit=abs(code)==29?4:abs(code)==56?8:abs(code)==42?1:0;
            if(code==58)caps^=2;
            if(code>0) mods|=bit; else mods&=~bit;
            if(bit || code==58)wl_proxy_marshal(kbd,2,mods,0u,caps,0u);
        }
        if(wl_display_roundtrip(display)<0)return 5;
        usleep(12000);
    }
}
