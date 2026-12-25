//! Windows system tray icon, native balloon notifications and tray command channel.
//!
//! GPUI 0.3 does not expose a tray API, so this module owns a dedicated hidden
//! Win32 message window on its own thread. The icon is loaded from resource ID 1
//! (embedded by `build.rs`), so the tray matches the exe and taskbar icon.
//!
//! Behavior:
//! - Left click / double click: restore and foreground the main window.
//! - Right click: context menu (open, new thread, live status/stop, sandbox mode,
//!   minimize-to-tray toggle, quit).
//! - Native balloon notifications (`NIF_INFO`) show in the Windows notification
//!   center without needing an AppUserModelID shortcut; clicking one focuses the
//!   app via `NIN_BALLOONUSERCLICK`.

use std::sync::atomic::{AtomicBool, AtomicIsize, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock, mpsc};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrayCommand {
    ShowMain,
    NewThread,
    ToggleSandbox,
    StopTask,
    OpenApprovals,
    ToggleMinimize,
    Quit,
}

pub struct TrayShared {
    pub running: AtomicBool,
    pub pending: AtomicUsize,
    pub sandbox_strict: AtomicBool,
    pub minimize_to_tray: AtomicBool,
    pub quit_requested: AtomicBool,
    pub tray_hwnd: AtomicIsize,
    pub notifications: Mutex<Vec<(String, String)>>,
}

static GLOBAL_TRAY: OnceLock<Arc<TrayShared>> = OnceLock::new();

fn shared_state() -> Arc<TrayShared> {
    GLOBAL_TRAY
        .get_or_init(|| {
            Arc::new(TrayShared {
                running: AtomicBool::new(false),
                pending: AtomicUsize::new(0),
                sandbox_strict: AtomicBool::new(false),
                minimize_to_tray: AtomicBool::new(true),
                quit_requested: AtomicBool::new(false),
                tray_hwnd: AtomicIsize::new(0),
                notifications: Mutex::new(Vec::new()),
            })
        })
        .clone()
}

pub fn shared_flags() -> Arc<TrayShared> {
    shared_state()
}

pub fn is_main_window_foreground() -> bool {
    win::is_main_foreground()
}

pub fn show_main_window() {
    win::show_main();
}

pub fn hide_main_window() {
    win::hide_main();
}

#[cfg(windows)]
mod win {
    use super::*;
    use std::ffi::c_void;

    type HWND = isize;
    type HICON = isize;
    type HMENU = isize;
    type LRESULT = isize;
    type WPARAM = usize;
    type LPARAM = isize;
    type BOOL = i32;

    const WM_TRAYICON: u32 = 0x8000 + 1; // WM_APP + 1
    const WM_APP: u32 = 0x8000;
    const WM_TRAY_FLUSH: u32 = WM_APP + 2;
    const NIM_ADD: u32 = 0;
    const NIM_MODIFY: u32 = 1;
    const NIM_DELETE: u32 = 2;
    const NIF_MESSAGE: u32 = 0x1;
    const NIF_ICON: u32 = 0x2;
    const NIF_TIP: u32 = 0x4;
    const NIF_INFO: u32 = 0x10;
    const NIIF_INFO: u32 = 0x1;
    const NIN_BALLOONUSERCLICK: u32 = 0x0405; // WM_USER + 5
    const IMAGE_ICON: u32 = 1;
    const WM_DESTROY: u32 = 0x0002;
    const WM_CLOSE: u32 = 0x0010;
    const WM_LBUTTONUP: u32 = 0x0202;
    const WM_LBUTTONDBLCLK: u32 = 0x0203;
    const WM_RBUTTONUP: u32 = 0x0205;
    const SW_RESTORE: i32 = 9;
    const SW_SHOW: i32 = 5;
    const SW_HIDE: i32 = 0;
    const MF_STRING: u32 = 0;
    const MF_CHECKED: u32 = 0x0008;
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
            lp_param: *mut c_void,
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
        fn IsWindowVisible(hwnd: HWND) -> BOOL;
        fn IsIconic(hwnd: HWND) -> BOOL;
        fn LoadImageW(h_inst: isize, name: *const u16, kind: u32, cx: i32, cy: i32, load: u32) -> HICON;
        fn GetModuleHandleW(lp_module_name: *const u16) -> isize;
        fn CreatePopupMenu() -> HMENU;
        fn AppendMenuW(h_menu: HMENU, u_flags: u32, u_id_new_item: usize, lp_new_item: *const u16) -> BOOL;
        fn TrackPopupMenu(h_menu: HMENU, u_flags: u32, x: i32, y: i32, n_reserved: i32, hwnd: HWND, lp_rect: *const c_void) -> u32;
        fn GetCursorPos(lp_point: *mut POINT) -> BOOL;
        fn DestroyMenu(h_menu: HMENU) -> BOOL;
        fn GetWindowTextW(hwnd: HWND, lp_string: *mut u16, n_max_count: i32) -> i32;
        fn GetForegroundWindow() -> HWND;
    }

    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    fn write_wide(buf: &mut [u16], text: &str) {
        for (slot, ch) in buf.iter_mut().zip(text.encode_utf16()) {
            *slot = ch;
        }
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

    pub fn show_main() {
        let target = main_window();
        if target != 0 {
            unsafe {
                ShowWindow(target, SW_SHOW);
                ShowWindow(target, SW_RESTORE);
                SetForegroundWindow(target);
            }
        }
    }

    pub fn hide_main() {
        let target = main_window();
        if target != 0 {
            unsafe { ShowWindow(target, SW_HIDE) };
        }
    }

    pub fn is_main_foreground() -> bool {
        let target = main_window();
        if target == 0 {
            return false;
        }
        unsafe {
            let fg = GetForegroundWindow();
            fg == target && IsWindowVisible(target) != 0 && IsIconic(target) == 0
        }
    }

    pub fn request_close_main() {
        let target = main_window();
        if target != 0 {
            unsafe { PostMessageW(target, WM_CLOSE, 0, 0) };
        }
    }

    pub fn flush_notifications(shared: &Arc<TrayShared>) {
        let hwnd = shared.tray_hwnd.load(Ordering::SeqCst);
        if hwnd != 0 {
            unsafe { PostMessageW(hwnd, WM_TRAY_FLUSH, 0, 0) };
        }
    }

    static CMD_TX: OnceLock<Mutex<Option<mpsc::Sender<TrayCommand>>>> = OnceLock::new();

    fn send_cmd(cmd: TrayCommand) {
        if let Some(slot) = CMD_TX.get() {
            if let Ok(guard) = slot.lock() {
                if let Some(tx) = guard.as_ref() {
                    let _ = tx.send(cmd);
                }
            }
        }
    }

    fn append_item(menu: HMENU, id: usize, label: &str, checked: bool) {
        let wide_label = wide(label);
        let flags = if checked { MF_STRING | MF_CHECKED } else { MF_STRING };
        unsafe { AppendMenuW(menu, flags, id, wide_label.as_ptr()) };
    }

    fn show_menu(hwnd: HWND, shared: &Arc<TrayShared>) {
        let menu = unsafe { CreatePopupMenu() };
        if menu == 0 {
            return;
        }
        let running = shared.running.load(Ordering::SeqCst);
        let pending = shared.pending.load(Ordering::SeqCst);
        let strict = shared.sandbox_strict.load(Ordering::SeqCst);
        let minimize = shared.minimize_to_tray.load(Ordering::SeqCst);

        append_item(menu, 1, "打开 AgenticOS", false);
        append_item(menu, 3, "新建会话", false);
        let status_label = if pending > 0 {
            format!("待审批 {pending} 项 · 点击处理")
        } else if running {
            "Agent 运行中 · 点击停止".to_string()
        } else {
            "当前空闲 · 点击聚焦窗口".to_string()
        };
        append_item(menu, 4, &status_label, running && pending == 0);
        append_item(
            menu,
            5,
            if strict { "本地沙箱：严格模式（点击切标准）" } else { "本地沙箱：标准模式（点击切严格）" },
            strict,
        );
        append_item(menu, 6, "关窗最小化到托盘（后台继续任务）", minimize);
        append_item(menu, 2, "退出 AgenticOS", false);

        let choice = unsafe {
            SetForegroundWindow(hwnd);
            let mut pt = POINT { x: 0, y: 0 };
            GetCursorPos(&mut pt);
            let c = TrackPopupMenu(menu, TPM_LEFTALIGN | TPM_RETURNCMD, pt.x, pt.y, 0, hwnd, std::ptr::null());
            DestroyMenu(menu);
            c
        };
        match choice {
            1 => {
                show_main();
                send_cmd(TrayCommand::ShowMain);
            }
            2 => {
                shared.quit_requested.store(true, Ordering::SeqCst);
                show_main();
                send_cmd(TrayCommand::Quit);
                request_close_main();
            }
            3 => {
                show_main();
                send_cmd(TrayCommand::NewThread);
            }
            4 => {
                show_main();
                if pending > 0 {
                    send_cmd(TrayCommand::OpenApprovals);
                } else if running {
                    send_cmd(TrayCommand::StopTask);
                } else {
                    send_cmd(TrayCommand::ShowMain);
                }
            }
            5 => send_cmd(TrayCommand::ToggleSandbox),
            6 => send_cmd(TrayCommand::ToggleMinimize),
            _ => {}
        }
    }

    fn drain_notifications(shared: &Arc<TrayShared>) {
        for _ in 0..3 {
            let next = shared.notifications.lock().ok().and_then(|mut q| {
                if q.is_empty() { None } else { Some(q.remove(0)) }
            });
            let Some((title, body)) = next else { break };
            let hwnd = shared.tray_hwnd.load(Ordering::SeqCst);
            if hwnd == 0 {
                return;
            }
            let mut nid = icon_data(hwnd);
            nid.u_flags = NIF_INFO;
            nid.dw_info_flags = NIIF_INFO;
            nid.u_timeout = 8;
            write_wide(&mut nid.sz_info_title, &title);
            write_wide(&mut nid.sz_info, &body);
            unsafe { Shell_NotifyIconW(NIM_MODIFY, &mut nid) };
        }
    }

    unsafe extern "system" fn wnd_proc(hwnd: HWND, msg: u32, w_param: WPARAM, l_param: LPARAM) -> LRESULT {
        let shared = shared_state();
        match msg {
            WM_TRAYICON => {
                let event = (l_param as u32) & 0xffff;
                match event {
                    NIN_BALLOONUSERCLICK | WM_LBUTTONUP | WM_LBUTTONDBLCLK => {
                        show_main();
                        send_cmd(TrayCommand::ShowMain);
                    }
                    WM_RBUTTONUP => {
                        let mut nid = icon_data(hwnd);
                        let module = unsafe { GetModuleHandleW(std::ptr::null()) };
                        nid.h_icon = unsafe { LoadImageW(module, 1 as *const u16, IMAGE_ICON, 16, 16, 0) };
                        unsafe { Shell_NotifyIconW(NIM_MODIFY, &mut nid) };
                        show_menu(hwnd, &shared);
                    }
                    _ => {}
                }
                0
            }
            WM_TRAY_FLUSH => {
                drain_notifications(&shared);
                0
            }
            WM_DESTROY => {
                let mut nid = icon_data(hwnd);
                unsafe { Shell_NotifyIconW(NIM_DELETE, &mut nid) };
                shared.tray_hwnd.store(0, Ordering::SeqCst);
                unsafe { PostQuitMessage(0) };
                0
            }
            _ => unsafe { DefWindowProcW(hwnd, msg, w_param, l_param) },
        }
    }

    fn icon_data(hwnd: HWND) -> NOTIFYICONDATAW {
        let mut tip = [0u16; 128];
        write_wide(&mut tip, "AgenticOS");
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

    pub struct Win32TrayGuard {
        hwnd: Arc<AtomicIsize>,
    }

    impl Drop for Win32TrayGuard {
        fn drop(&mut self) {
            let hwnd = self.hwnd.load(Ordering::SeqCst);
            if hwnd != 0 {
                unsafe { PostMessageW(hwnd, WM_CLOSE, 0, 0) };
            }
        }
    }

    pub fn spawn_tray_inner(tx: mpsc::Sender<TrayCommand>) -> Option<Win32TrayGuard> {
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
            CreateWindowExW(0, class_name.as_ptr(), std::ptr::null(), 0, 0, 0, 0, 0, 0, 0, wc.h_instance, std::ptr::null_mut())
        };
        if hwnd == 0 {
            return None;
        }
        let _ = CMD_TX.set(Mutex::new(Some(tx)));
        let shared = shared_state();
        let mut nid = icon_data(hwnd);
        if unsafe { Shell_NotifyIconW(NIM_ADD, &mut nid) } == 0 {
            unsafe { DestroyWindow(hwnd) };
            return None;
        }
        shared.tray_hwnd.store(hwnd, Ordering::SeqCst);
        let thread_hwnd = Arc::new(AtomicIsize::new(hwnd));
        let guard_hwnd = thread_hwnd.clone();
        std::thread::spawn(move || {
            let mut msg = MSG { hwnd: 0, message: 0, w_param: 0, l_param: 0, time: 0, pt: POINT { x: 0, y: 0 }, l_private: 0 };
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
        Some(Win32TrayGuard { hwnd: guard_hwnd })
    }
}

#[cfg(windows)]
type Win32TrayGuard = win::Win32TrayGuard;
#[cfg(not(windows))]
struct Win32TrayGuard;

#[cfg(not(windows))]
mod win {
    use super::*;
    pub fn show_main() {}
    pub fn hide_main() {}
    pub fn is_main_foreground() -> bool {
        true
    }
    pub fn flush_notifications(_: &Arc<TrayShared>) {}
}

pub struct TrayHandle {
    pub(crate) receiver: mpsc::Receiver<TrayCommand>,
    shared: Arc<TrayShared>,
    _guard: Option<Win32TrayGuard>,
}

impl TrayHandle {
    pub fn set_status(&self, running: bool, pending: usize, strict: bool) {
        self.shared.running.store(running, Ordering::SeqCst);
        self.shared.pending.store(pending, Ordering::SeqCst);
        self.shared.sandbox_strict.store(strict, Ordering::SeqCst);
    }

    pub fn set_minimize_to_tray(&self, minimize: bool) {
        self.shared.minimize_to_tray.store(minimize, Ordering::SeqCst);
    }

    /// Enqueue a native Windows notification; safe from any thread.
    pub fn notify(&self, title: &str, body: &str) {
        if let Ok(mut queue) = self.shared.notifications.lock() {
            queue.push((title.chars().take(60).collect(), body.chars().take(240).collect()));
        }
        win::flush_notifications(&self.shared);
    }

}

pub fn spawn_tray() -> TrayHandle {
    let (tx, rx) = mpsc::channel();
    let shared = shared_state();
    shared.quit_requested.store(false, Ordering::SeqCst);
    #[cfg(windows)]
    let guard = win::spawn_tray_inner(tx.clone());
    #[cfg(not(windows))]
    let guard = None;
    TrayHandle { receiver: rx, shared, _guard: guard }
}
