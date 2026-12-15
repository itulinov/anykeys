use serde_json::Value;
use std::{io, process::Command};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Window {
    pub(super) address: String,
    pub(super) pid: Option<u32>,
    pub(super) class: String,
    pub(super) initial: String,
}

pub(super) fn hyprctl(args: &[&str]) -> io::Result<String> {
    let output = Command::new("hyprctl").args(args).output()?;
    if !output.status.success() {
        return Err(io::Error::other(format!("hyprctl: {}", output.status)));
    }
    String::from_utf8(output.stdout).map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))
}

impl Window {
    pub fn address(&self) -> &str {
        &self.address
    }
    pub fn focused_address() -> io::Result<Option<String>> {
        let data: Value = serde_json::from_str(&hyprctl(&["-j", "activewindow"])?)?;
        if data.as_object().is_some_and(|obj| obj.is_empty()) {
            return Ok(None);
        }
        Self::parse(&data).map(|w| Some(w.address))
    }

    pub fn active() -> io::Result<Self> {
        let data: Value = serde_json::from_str(&hyprctl(&["-j", "activewindow"])?)?;
        let window = Self::parse(&data)?;
        let state: Value = serde_json::from_str(&hyprctl(&["-j", "locked"])?)?;
        if state["locked"] != false {
            return Err(io::ErrorKind::PermissionDenied.into());
        }
        Ok(window)
    }

    pub(super) fn parse(data: &Value) -> io::Result<Self> {
        let address = data["address"].as_str().unwrap_or_default();
        if !address
            .strip_prefix("0x")
            .and_then(|s| u64::from_str_radix(s, 16).ok())
            .is_some_and(|n| n != 0)
        {
            return Err(io::ErrorKind::NotFound.into());
        }
        Ok(Self {
            address: address.to_owned(),
            pid: data["pid"].as_u64().and_then(|n| u32::try_from(n).ok()),
            class: data["class"].as_str().unwrap_or_default().into(),
            initial: data["initialClass"].as_str().unwrap_or_default().into(),
        })
    }

    pub(super) fn check_focus(&self) -> io::Result<()> {
        if Self::active()? != *self {
            return Err(io::Error::other("Окно потеряло фокус"));
        }
        Ok(())
    }
}

// Connect only after the focus queries so an idle Socket1 client cannot
// block Hyprland from answering hyprctl.
pub(super) fn dispatch_socket() -> io::Result<std::os::unix::net::UnixStream> {
    let path = std::path::PathBuf::from(
        std::env::var_os("XDG_RUNTIME_DIR").ok_or(io::ErrorKind::NotFound)?,
    )
    .join("hypr")
    .join(std::env::var_os("HYPRLAND_INSTANCE_SIGNATURE").ok_or(io::ErrorKind::NotFound)?)
    .join(".socket.sock");
    let socket = std::os::unix::net::UnixStream::connect(path)?;
    let timeout = Some(std::time::Duration::from_secs(3));
    socket.set_read_timeout(timeout)?;
    socket.set_write_timeout(timeout)?;
    Ok(socket)
}

pub(super) fn check_reply(mut socket: impl io::Read) -> io::Result<()> {
    let mut reply = String::new();
    socket.read_to_string(&mut reply)?;
    if reply.trim() != "ok" {
        return Err(io::Error::other(format!("Hyprland dispatch: {reply}")));
    }
    Ok(())
}
