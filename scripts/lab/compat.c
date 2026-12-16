#define _GNU_SOURCE
#include <wayland-client.h>
#include <dlfcn.h>
#include <stdarg.h>
#include <string.h>
// Only negotiate the parent xdg-shell version supported by headless Sway.
struct wl_proxy *wl_proxy_marshal_flags(struct wl_proxy *p, uint32_t op, const struct wl_interface *iface, uint32_t v, uint32_t flags, ...) {
 void *args=__builtin_apply_args();
 typeof(&wl_proxy_marshal_flags) orig=dlsym(RTLD_NEXT,"wl_proxy_marshal_flags");
 if(iface && !strcmp(iface->name,"xdg_wm_base") && !strcmp(wl_proxy_get_class(p),"wl_registry") && v>5){
  va_list a; va_start(a,flags); uint32_t id=va_arg(a,uint32_t); va_end(a);
  return orig(p,op,iface,5,flags,id,iface->name,5,NULL);
 }
 __builtin_return(__builtin_apply((void(*)())orig,args,128));
}
