//! Windows system tray icon backed by the embedded application icon.
//!
//! GPUI 0.3 does not expose a tray API, so this module owns a dedicated hidden
//! Win32 message window on its own thread. The icon is loaded from resource ID 1
//! (embedded by `build.rs`), so the tray matches the exe and taskbar icon.

#[cfg(windows)]
mod win {
    use std::sync::atomic::{AtomicIsize, Ordering};
    use std::sync::Arc;

    type HWND = isize;
    type HICON = isize;
    type HMENU = isize;
    type LRESULT = isize;
    type WPARAM = usize;
    type LPARAM = isize;
    type BOOL = i32;

    const NIM_ADD: u32 = 0;
    const NIM_DELETE: u32 = 2;
    const NIF_MESSAGE: u32 = 0x1;
    const NIF_ICON: u32 = 0x2;
    const NIF_TIP: u32 = 0x4;
    const IMAGE_ICON: u32 = 1;
    const WM_APP: u32 = 0x8000;
    const WM_TRAYICON: u32 = WM_APP + 1;
    const WM_DESTROY: u32 = 0x0002;
    const WM_CLOSE: u32 = 0x0010;
    const WM_COMMAND: u32 = 0x0111;
    const WM_LBUTTONUP: u32 = 0x0202;
    const WM_LBUTTONDBLCLK: u32 = 0x0203;
    const WM_RBUTTONUP: u32 = 0x0205;
    const SW_RESTORE: i32 = 9;
    const MF_STRING: u32 = 0;
    const TPM_LEFTALIGN: u32 = 0;
    const TPM_RETURNCMD: u32 = 0x0100;

    #[repr(C)]
    struct POINT {
        x: i32,
        y: i32,
    }

    #[repr(C)]
    struct MSG {
        hwnd: HWND,
        message: u32,
        w_param: WPARAM,
        l_param: LPARAM,
        time: u32,
        pt: POINT,
        l_private: u32,
    }

    #[repr(C)]
    struct WNDCLASSEXW {
        cb_size: u32,
        style: u32,
        lpfn_wnd_proc: Option<unsafe extern "system" fn(HWND, u32, WPARAM, LPARAM) -> LRESULT>,
        cb_cls_extra: i32,
        cb_wnd_extra: i32,
        h_instance: isize,
        h_icon: HICON,
        h_cursor: isize,
        hbr_background: isize,
        lpsz_menu_name: *const u16,
        lpsz_class_name: *const u16,
        h_icon_sm: HICON,
    }

    #[repr(C)]
    struct NOTIFYICONDATAW {
        cb_size: u32,
        hwnd: HWND,
        u_id: u32,
        u_flags: u32,
        u_callback_message: u32,
        h_icon: HICON,
        sz_tip: [u16; 128],
        dw_state: u32,
        dw_state_mask: u32,
        sz_info: [u16; 256],
        u_timeout: u32,
        u_version: u32,
        sz_info_title: [u16; 64],
        dw_info_flags: u32,
        h_balloon_icon: HICON,
    }

    #[link(name = "shell32")]
    unsafe extern "system" {
        fn Shell_NotifyIconW(message: u32, data: *mut NOTIFYICONDATAW) -> BOOL;
    }

    #[link(name = "user32")]
    unsafe extern "system" {
        fn RegisterClassExW(lpwcx: *const WNDCLASSEXW) -> u16;
        fn CreateWindowExW(
            dw_ex_style: u32,
            lp_class_name: *const u16,
            lp_window_name: *const u16,
            dw_style: u32,
            x: i32,
            y: i32,
            n_width: i32,
            n_height: i32,
            hwnd_parent: HWND,
            h_menu: HMENU,
            h_instance: isize,
            lp_param: *mut std::ffi::c_void,
        ) -> HWND;
        fn DestroyWindow(hwnd: HWND) -> BOOL;
        fn DefWindowProcW(hwnd: HWND, msg: u32, w_param: WPARAM, l_param: LPARAM) -> LRESULT;
        fn GetMessageW(lp_msg: *mut MSG, hwnd: HWND, min: u32, max: u32) -> BOOL;
        fn TranslateMessage(lp_msg: *const MSG) -> BOOL;
        fn DispatchMessageW(lp_msg: *const MSG) -> LRESULT;
        fn PostQuitMessage(exit_code: i32);
        fn PostMessageW(hwnd: HWND, msg: u32, w_param: WPARAM, l_param: LPARAM) -> BOOL;
        fn FindWindowW(lp_class_name: *const u16, lp_window_name: *const u16) -> HWND;
        fn ShowWindow(hwnd: HWND, n_cmd_show: i32) -> BOOL;
        fn SetForegroundWindow(hwnd: HWND) -> BOOL;
        fn LoadImageW(
            h_inst: isize,
            name: *const u16,
            kind: u32,
            cx: i32,
            cy: i32,
            load: u32,
        ) -> HICON;
        fn GetModuleHandleW(lp_module_name: *const u16) -> isize;
        fn CreatePopupMenu() -> HMENU;
        fn AppendMenuW(h_menu: HMENU, u_flags: u32, u_id_new_item: usize, lp_new_item: *const u16) -> BOOL;
        fn TrackPopupMenu(
            h_menu: HMENU,
            u_flags: u32,
            x: i32,
            y: i32,
            n_reserved: i32,
            hwnd: HWND,
            lp_rect: *const std::ffi::c_void,
        ) -> u32;
        fn GetCursorPos(lp_point: *mut POINT) -> BOOL;
        fn DestroyMenu(h_menu: HMENU) -> BOOL;
        fn GetWindowTextW(hwnd: HWND, lp_string: *mut u16, n_max_count: i32) -> i32;
    }

    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    fn main_window() -> HWND {
        let class = wide("Zed::Window");
        let hwnd = unsafe { FindWindowW(class.as_ptr(), std::ptr::null()) };
        if hwnd == 0 {
            return 0;
        }
        let mut buf = [0u16; 256];
        let len = unsafe { GetWindowTextW(hwnd, buf.as_mut_ptr(), buf.len() as i32) } as usize;
        let title = String::from_utf16_lossy(&buf[..len.min(buf.len())]);
        if title.contains("AgenticOS") { hwnd } else { 0 }
    }

    unsafe extern "system" fn wnd_proc(hwnd: HWND, msg: u32, w_param: WPARAM, l_param: LPARAM) -> LRESULT {
        match msg {
            WM_TRAYICON => {
                if matches!(l_param as u32, WM_LBUTTONUP | WM_LBUTTONDBLCLK | WM_RBUTTONUP) {
                    let mut nid = icon_data(hwnd);
                    // Update the icon in case the exe changed on disk.
                    let module = unsafe { GetModuleHandleW(std::ptr::null()) };
                    nid.h_icon = unsafe { LoadImageW(module, 1 as *const u16, IMAGE_ICON, 16, 16, 0) };
                    unsafe { Shell_NotifyIconW(1, &mut nid) };

                    let menu = unsafe { CreatePopupMenu() };
                    if menu != 0 {
                        let open = wide("打开 AgenticOS");
                        let quit = wide("退出");
                        unsafe {
                            AppendMenuW(menu, MF_STRING, 1, open.as_ptr());
                            AppendMenuW(menu, MF_STRING, 2, quit.as_ptr());
                            SetForegroundWindow(hwnd);
                            let mut pt = POINT { x: 0, y: 0 };
                            GetCursorPos(&mut pt);
                            let choice = TrackPopupMenu(
                                menu,
                                TPM_LEFTALIGN | TPM_RETURNCMD,
                                pt.x,
                                pt.y,
                                0,
                                hwnd,
                                std::ptr::null(),
                            );
                            DestroyMenu(menu);
                            match choice {
                                1 => {
                                    let target = main_window();
                                    if target != 0 {
                                        ShowWindow(target, SW_RESTORE);
                                        SetForegroundWindow(target);
                                    }
                                }
                                2 => {
                                    let target = main_window();
                                    if target != 0 {
                                        PostMessageW(target, WM_CLOSE, 0, 0);
                                    }
                                }
                                _ => {}
                            }
                        }
                    }
                }
                0
            }
            WM_COMMAND => 0,
            WM_DESTROY => {
                let mut nid = icon_data(hwnd);
                unsafe { Shell_NotifyIconW(NIM_DELETE, &mut nid) };
                unsafe { PostQuitMessage(0) };
                0
            }
            _ => unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) },
        }
    }

    fn icon_data(hwnd: HWND) -> NOTIFYICONDATAW {
        let mut tip = [0u16; 128];
        for (slot, ch) in tip.iter_mut().zip("AgenticOS".encode_utf16()) {
            *slot = ch;
        }
        let module = unsafe { GetModuleHandleW(std::ptr::null()) };
        let h_icon = unsafe { LoadImageW(module, 1 as *const u16, IMAGE_ICON, 16, 16, 0) };
        NOTIFYICONDATAW {
            cb_size: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
            hwnd,
            u_id: 1,
            u_flags: NIF_MESSAGE | NIF_ICON | NIF_TIP,
            u_callback_message: WM_TRAYICON,
            h_icon,
            sz_tip: tip,
            dw_state: 0,
            dw_state_mask: 0,
            sz_info: [0; 256],
            u_timeout: 0,
            u_version: 4,
            sz_info_title: [0; 64],
            dw_info_flags: 0,
            h_balloon_icon: 0,
        }
    }

    /// A live tray icon; dropping the guard removes it from the notification area.
    pub struct TrayGuard {
        hwnd: Arc<AtomicIsize>,
    }

    impl Drop for TrayGuard {
        fn drop(&mut self) {
            let hwnd = self.hwnd.load(Ordering::SeqCst);
            if hwnd != 0 {
                unsafe { PostMessageW(hwnd, WM_CLOSE, 0, 0) };
            }
        }
    }

    pub fn spawn_tray() -> Option<TrayGuard> {
        let class_name = wide("AgenticOS::Tray");
        let wc = WNDCLASSEXW {
            cb_size: std::mem::size_of::<WNDCLASSEXW>() as u32,
            style: 0,
            lpfn_wnd_proc: Some(wnd_proc),
            cb_cls_extra: 0,
            cb_wnd_extra: 0,
            h_instance: unsafe { GetModuleHandleW(std::ptr::null()) },
            h_icon: 0,
            h_cursor: 0,
            hbr_background: 0,
            lpsz_menu_name: std::ptr::null(),
            lpsz_class_name: class_name.as_ptr(),
            h_icon_sm: 0,
        };
        unsafe { RegisterClassExW(&wc) };

        let hwnd = unsafe {
            CreateWindowExW(
                0,
                class_name.as_ptr(),
                std::ptr::null(),
                0,
                0,
                0,
                0,
                0,
                0,
                0,
                wc.h_instance,
                std::ptr::null_mut(),
            )
        };
        if hwnd == 0 {
            return None;
        }
        let mut nid = icon_data(hwnd);
        if unsafe { Shell_NotifyIconW(NIM_ADD, &mut nid) } == 0 {
            unsafe { DestroyWindow(hwnd) };
            return None;
        }
        let shared = Arc::new(AtomicIsize::new(hwnd));
        let thread_hwnd = shared.clone();
        std::thread::spawn(move || {
            let mut msg = MSG {
                hwnd: 0,
                message: 0,
                w_param: 0,
                l_param: 0,
                time: 0,
                pt: POINT { x: 0, y: 0 },
                l_private: 0,
            };
            loop {
                let ret = unsafe { GetMessageW(&mut msg, 0, 0, 0) };
                if ret <= 0 {
                    break;
                }
                unsafe {
                    TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
            }
            thread_hwnd.store(0, Ordering::SeqCst);
        });
        Some(TrayGuard { hwnd: shared })
    }
}

#[cfg(windows)]
pub(crate) use win::{TrayGuard, spawn_tray};

#[cfg(not(windows))]
pub(crate) struct TrayGuard;

#[cfg(not(windows))]
pub(crate) fn spawn_tray() -> Option<TrayGuard> {
    None
}
