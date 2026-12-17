//! Hyprland only. Ayatana exports the SNI and DBusMenu and watches for
//! org.kde.StatusNotifierWatcher to return when the panel restarts.
use libloading::Library;
use std::ffi::{c_char, c_void, CString};
use std::os::unix::ffi::OsStrExt;
use std::process::Command;
use std::ptr::null_mut;

pub fn is_hyprland() -> bool {
    let desktop = std::env::var("XDG_CURRENT_DESKTOP").unwrap_or_default();
    if desktop.is_empty() {
        return std::env::var_os("HYPRLAND_INSTANCE_SIGNATURE").is_some_and(|s| !s.is_empty());
    }
    desktop
        .split(':')
        .any(|name| name.eq_ignore_ascii_case("Hyprland"))
}

type Object = *mut c_void;
type Str = *const c_char;
type Callback = extern "C" fn(Object, Object);
type Quit = unsafe extern "C" fn();

extern "C" fn settings(_: Object, _: Object) {
    // Serialize the fork with the package activation cgroup snapshot.
    let _guard = if std::path::Path::new("/usr/lib/anykeys/session").is_file() {
        let Some(runtime) = std::env::var_os("XDG_RUNTIME_DIR") else {
            return;
        };
        let lock = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(std::path::PathBuf::from(runtime).join("anykeys-activation.lock"));
        match lock.and_then(|file| file.try_lock_shared().map(|()| file).map_err(Into::into)) {
            Ok(file) => Some(file),
            Err(err) => {
                eprintln!("Не удалось открыть настройки AnyKeys: {err}");
                return;
            }
        }
    } else {
        None
    };
    // Keep the running image executable even after a package replacement.
    let child = Command::new("/proc/self/exe").arg("--settings").spawn();
    match child {
        Ok(mut child) => {
            if let Err(err) = std::thread::Builder::new().spawn(move || {
                let _ = child.wait();
            }) {
                eprintln!("Не удалось запустить ожидание редактора: {err}");
            }
        }
        Err(err) => eprintln!("Не удалось открыть настройки AnyKeys: {err}"),
    }
}

extern "C" fn exit(_: Object, data: Object) {
    // The callback data points to a process-lifetime Quit function pointer.
    unsafe { (*data.cast::<Quit>())() }
}

pub fn run() -> Result<(), Box<dyn std::error::Error>> {
    // Load only in the tray process. Keep GTK and its dependencies loaded until
    // process exit, including while GLib's D-Bus worker threads are shutting down.
    // SAFETY: signatures below match GTK 3, GIO and Ayatana's C ABI. GTK calls
    // and both signal handlers run on the main thread.
    unsafe {
        let lib = Box::leak(Box::new(Library::new("libayatana-appindicator3.so.1")?));
        macro_rules! api {
            ($name:ident, ($($arg:ty),*) $(-> $ret:ty)?) => {
                let $name = *lib.get::<unsafe extern "C" fn($($arg),*) $(-> $ret)?>(
                    stringify!($name).as_bytes()
                )?;
            };
        }
        api!(g_application_new, (Str, u32) -> Object);
        api!(g_application_register, (Object, Object, Object) -> i32);
        api!(g_application_get_dbus_connection, (Object) -> Object);
        api!(g_application_get_is_remote, (Object) -> i32);
        api!(gtk_init_check, (Object, Object) -> i32);
        api!(gtk_menu_new, () -> Object);
        api!(gtk_menu_item_new_with_label, (Str) -> Object);
        api!(gtk_menu_shell_append, (Object, Object));
        api!(gtk_widget_show_all, (Object));
        api!(g_signal_connect_data, (Object, Str, Callback, Object, Object, u32) -> std::ffi::c_ulong);
        api!(gtk_main, ());
        api!(gtk_main_quit, ());
        api!(app_indicator_new_with_path, (Str, Str, i32, Str) -> Object);
        api!(app_indicator_set_menu, (Object, Object));
        api!(app_indicator_set_status, (Object, i32));

        // Keep the registered application alive until this process terminates.
        let app = g_application_new(c"local.anykeys.Tray".as_ptr(), 0);
        if app.is_null()
            || g_application_register(app, null_mut(), null_mut()) == 0
            || g_application_get_dbus_connection(app).is_null()
        {
            return Err(
                "Не удалось зарегистрировать AnyKeys на пользовательской шине D-Bus".into(),
            );
        }
        if g_application_get_is_remote(app) != 0 {
            return Ok(());
        }
        if gtk_init_check(null_mut(), null_mut()) == 0 {
            return Err("Не удалось подключиться к дисплею GTK".into());
        }

        // IconThemePath also works for a standalone binary without installed icons.
        let icons = tempfile::Builder::new().prefix("anykeys-").tempdir()?;
        std::fs::write(
            icons.path().join("anykeys.png"),
            include_bytes!("../../../icon/default.png"),
        )?;
        let path = CString::new(icons.path().as_os_str().as_bytes())?;
        let indicator =
            app_indicator_new_with_path(c"anykeys".as_ptr(), c"anykeys".as_ptr(), 0, path.as_ptr());
        if indicator.is_null() {
            return Err("Не удалось создать индикатор AnyKeys".into());
        }
        let menu = gtk_menu_new();
        let quit: *mut Quit = Box::leak(Box::new(gtk_main_quit));
        for (label, callback, data) in [
            (c"Настройки", settings as Callback, null_mut()),
            (c"Выход", exit as Callback, quit.cast()),
        ] {
            let item = gtk_menu_item_new_with_label(label.as_ptr());
            g_signal_connect_data(item, c"activate".as_ptr(), callback, data, null_mut(), 0);
            gtk_menu_shell_append(menu, item);
        }
        gtk_widget_show_all(menu);
        app_indicator_set_menu(indicator, menu);
        app_indicator_set_status(indicator, 1); // APP_INDICATOR_STATUS_ACTIVE
        gtk_main();
        app_indicator_set_status(indicator, 0); // PASSIVE
    }
    Ok(())
}
