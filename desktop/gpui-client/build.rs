//! Embed the Windows application icon as resource ID 1.
//!
//! GPUI's Windows backend calls `LoadImageW(module, MAKEINTRESOURCE(1), IMAGE_ICON, ...)`
//! for the window class icon, so the same resource drives both the exe icon in
//! Explorer/taskbar and the icon in the window title bar.

use std::path::PathBuf;
use std::process::Command;

fn main() {
    let manifest = PathBuf::from(std::env::var("CARGO_MANIFEST_DIR").expect("CARGO_MANIFEST_DIR"));
    let ico = manifest.join("assets").join("app_icon.ico");
    println!("cargo:rerun-if-changed={}", ico.display());
    assert!(ico.exists(), "missing app icon: {}", ico.display());

    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("windows") {
        return;
    }

    let out = PathBuf::from(std::env::var("OUT_DIR").expect("OUT_DIR"));
    let rc = out.join("app_icon.rc");
    let ico_path = ico.to_string_lossy().replace('\\', "/");
    std::fs::write(&rc, format!("1 ICON \"{ico_path}\"\n")).expect("write rc");

    // MinGW / GNU toolchain: windres produces a COFF object directly.
    let windres = std::env::var("WINDRES").unwrap_or_else(|_| "windres".into());
    let obj = out.join("app_icon.o");
    match Command::new(&windres)
        .args(["-O", "coff", "-i"])
        .arg(&rc)
        .arg("-o")
        .arg(&obj)
        .status()
    {
        Ok(status) if status.success() => {
            println!("cargo:rustc-link-arg={}", obj.display());
            return;
        }
        Ok(status) => panic!("{windres} failed: {status}"),
        Err(_) => {}
    }

    // MSVC toolchain: rc.exe -> cvtres.exe.
    let res = out.join("app_icon.res");
    let rc_status = Command::new("rc.exe")
        .args(["/nologo", "/fo"])
        .arg(&res)
        .arg(&rc)
        .status();
    if !matches!(rc_status, Ok(s) if s.success()) {
        println!("cargo:warning=Windows icon resource skipped: neither windres nor rc.exe is available");
        return;
    }
    let machine = match std::env::var("CARGO_CFG_TARGET_ARCH").as_deref() {
        Ok("x86") => "x86",
        Ok("aarch64") => "arm64",
        _ => "x64",
    };
    let obj = out.join("app_icon.obj");
    let cvt_status = Command::new("cvtres.exe")
        .args([
            "/nologo".to_string(),
            format!("/machine:{machine}"),
            format!("/out:{}", obj.display()),
        ])
        .arg(&res)
        .status();
    assert!(matches!(cvt_status, Ok(s) if s.success()), "cvtres.exe failed");
    println!("cargo:rustc-link-arg={}", obj.display());
}
