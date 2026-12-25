//! Native OS folder picker (Windows `SHBrowseForFolderW`).
//!
//! Used by the workspace dialog so users never have to type a path by hand.

use std::path::PathBuf;

#[cfg(target_os = "windows")]
pub fn pick_folder() -> Option<PathBuf> {
    use std::ffi::{OsStr, OsString, c_void};
    use std::os::windows::ffi::{OsStrExt, OsStringExt};
    use std::ptr::null_mut;

    #[repr(C)]
    struct BrowseInfoW {
        hwnd_owner: *mut c_void,
        pidl_root: *mut c_void,
        lpsz_display_name: *const u16,
        lpsz_title: *const u16,
        ul_flags: u32,
        lpfn_callback: Option<unsafe extern "system" fn(*mut c_void, u32, usize, usize) -> isize>,
        l_param: usize,
        i_image: i32,
    }

    const BIF_RETURNONLYFSDIRS: u32 = 0x0001;
    const BIF_NEWDIALOGSTYLE: u32 = 0x0040;
    const BIF_EDITBOX: u32 = 0x0010;
    const MAX_PATH: usize = 260;

    unsafe extern "system" {
        fn SHBrowseForFolderW(lpbi: *mut BrowseInfoW) -> *mut c_void;
        fn SHGetPathFromIDListW(pidl: *const c_void, psz_path: *mut u16) -> i32;
        fn CoTaskMemFree(pv: *mut c_void);
        fn CoInitializeEx(pv_reserved: *mut c_void, dw_co_init: u32) -> i32;
        fn CoUninitialize();
    }

    let title: Vec<u16> = OsStr::new("选择工作区文件夹\0").encode_wide().collect();
    let display: Vec<u16> = OsStr::new("选择要作为工作区的文件夹\0").encode_wide().collect();

    // SHBrowseForFolderW with BIF_NEWDIALOGSTYLE needs COM initialized on this thread.
    // RPC_E_CHANGED_MODE means COM was already initialized with a different model;
    // ignore that and only balance a successful initialization.
    let com_ok = unsafe { CoInitializeEx(null_mut(), 0) } >= 0;
    let info = BrowseInfoW {
        hwnd_owner: null_mut(),
        pidl_root: null_mut(),
        lpsz_display_name: display.as_ptr(),
        lpsz_title: title.as_ptr(),
        ul_flags: BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE | BIF_EDITBOX,
        lpfn_callback: None,
        l_param: 0,
        i_image: 0,
    };
    let pidl = unsafe { SHBrowseForFolderW(&info as *const _ as *mut _) };
    let mut result = None;
    if !pidl.is_null() {
        let mut buf = vec![0u16; MAX_PATH];
        if unsafe { SHGetPathFromIDListW(pidl, buf.as_mut_ptr()) } != 0 {
            let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
            let path = PathBuf::from(OsString::from_wide(&buf[..len]));
            if path.is_dir() {
                result = Some(path);
            }
        }
        unsafe { CoTaskMemFree(pidl) };
    }
    if com_ok {
        unsafe { CoUninitialize() };
    }
    result
}

/// Native OS file picker (Windows `GetOpenFileNameW`), used to attach a local
/// file as an `@path` reference in the composer.
#[cfg(target_os = "windows")]
pub fn pick_file() -> Option<PathBuf> {
    use std::ffi::{OsStr, OsString, c_void};
    use std::os::windows::ffi::{OsStrExt, OsStringExt};
    use std::ptr::null_mut;

    #[repr(C)]
    struct OpenFileNameW {
        l_struct_size: u32,
        hwnd_owner: *mut c_void,
        h_instance: *mut c_void,
        lpstr_filter: *const u16,
        lpstr_custom_filter: *mut u16,
        n_max_custom_filter: u32,
        lpstr_file: *mut u16,
        n_max_file: u32,
        lpstr_file_title: *mut u16,
        n_max_file_title: u32,
        lpstr_initial_dir: *const u16,
        lpstr_title: *const u16,
        flags: u32,
        n_file_offset: u16,
        n_file_extension: u16,
        lpstr_def_ext: *const u16,
        l_cust_data: usize,
        lpfn_hook: *mut c_void,
        lp_template_name: *const u16,
    }

    #[link(name = "comdlg32")]
    unsafe extern "system" {
        fn GetOpenFileNameW(lpofn: *mut OpenFileNameW) -> i32;
    }

    const OFN_PATHMUSTEXIST: u32 = 0x0000_0800;
    const OFN_FILEMUSTEXIST: u32 = 0x0000_1000;
    const OFN_EXPLORER: u32 = 0x0008_0000;
    const OFN_LONGNAMES: u32 = 0x0020_0000;
    const MAX_FILE: usize = 8192;

    let filter: Vec<u16> = OsStr::new("所有文件\0*.*\0\0").encode_wide().collect();
    let title: Vec<u16> = OsStr::new("选择要引用的本地文件\0").encode_wide().collect();
    let mut buf = vec![0u16; MAX_FILE];
    let mut ofn = OpenFileNameW {
        l_struct_size: std::mem::size_of::<OpenFileNameW>() as u32,
        hwnd_owner: null_mut(),
        h_instance: null_mut(),
        lpstr_filter: filter.as_ptr(),
        lpstr_custom_filter: null_mut(),
        n_max_custom_filter: 0,
        lpstr_file: buf.as_mut_ptr(),
        n_max_file: MAX_FILE as u32,
        lpstr_file_title: null_mut(),
        n_max_file_title: 0,
        lpstr_initial_dir: null_mut(),
        lpstr_title: title.as_ptr(),
        flags: OFN_PATHMUSTEXIST | OFN_FILEMUSTEXIST | OFN_EXPLORER | OFN_LONGNAMES,
        n_file_offset: 0,
        n_file_extension: 0,
        lpstr_def_ext: null_mut(),
        l_cust_data: 0,
        lpfn_hook: null_mut(),
        lp_template_name: null_mut(),
    };
    if unsafe { GetOpenFileNameW(&mut ofn) } == 0 {
        return None;
    }
    let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    let path = PathBuf::from(OsString::from_wide(&buf[..len]));
    path.is_file().then_some(path)
}

#[cfg(not(target_os = "windows"))]
pub fn pick_folder() -> Option<PathBuf> {
    None
}

#[cfg(not(target_os = "windows"))]
pub fn pick_file() -> Option<PathBuf> {
    None
}
