//! Keep Python, Qt and the tray icon in WinLauncher's own process image.
//!
//! `winlauncher.cfg` beside the executable names the interpreter, its DLL and the
//! package directory. The executable itself stays the shipped one, byte for byte,
//! on every computer: virus scanners distrust a program that each installation
//! rewrites, and only an identical file can be known to them.

#![windows_subsystem = "windows"]

use std::ffi::{c_void, OsStr};
use std::io;
use std::os::windows::ffi::OsStrExt;
use std::path::PathBuf;
use std::ptr::null_mut;

const LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR: u32 = 0x100;
const LOAD_LIBRARY_SEARCH_DEFAULT_DIRS: u32 = 0x1000;
const MB_ICONERROR: u32 = 0x10;
const CONFIGURATION_EXTENSION: &str = "cfg";
const ENTRY_MODULE: &str = "winlauncher";
const REPAIR_HINT: &str = "Start WinLauncher through Python to repair its launcher.";

#[link(name = "kernel32")]
extern "system" {
    fn SetDefaultDllDirectories(flags: u32) -> i32;
    fn AddDllDirectory(path: *const u16) -> *mut c_void;
    fn LoadLibraryExW(path: *const u16, file: *mut c_void, flags: u32) -> *mut c_void;
    fn GetProcAddress(module: *mut c_void, name: *const u8) -> *const c_void;
}

#[link(name = "user32")]
extern "system" {
    fn MessageBoxW(window: *mut c_void, text: *const u16, title: *const u16, flags: u32) -> i32;
}

fn wide(text: &OsStr) -> Vec<u16> {
    text.encode_wide().chain(Some(0)).collect()
}

/// Where this installation keeps Python and WinLauncher's package.
#[derive(Debug, PartialEq)]
struct Runtime {
    python: PathBuf,
    library: PathBuf,
    package: PathBuf,
}

impl Runtime {
    fn load() -> Result<Self, String> {
        let file = std::env::current_exe()
            .map_err(|error| error.to_string())?
            .with_extension(CONFIGURATION_EXTENSION);
        let text = std::fs::read_to_string(&file)
            .map_err(|error| format!("Cannot read {}: {error}. {REPAIR_HINT}", file.display()))?;
        let runtime = Self::parse(&text)?;
        if !runtime.python.is_file() || !runtime.library.is_file() || !runtime.package.is_dir() {
            return Err(format!(
                "WinLauncher's Python installation has moved or was removed. {REPAIR_HINT}"
            ));
        }
        Ok(runtime)
    }

    /// Read `name = value` lines, as in Python's own `pyvenv.cfg`.
    fn parse(text: &str) -> Result<Self, String> {
        let path = |name: &str| {
            text.lines()
                .filter_map(|line| line.split_once('='))
                .find(|(key, _)| key.trim() == name)
                .map(|(_, value)| PathBuf::from(value.trim()))
                .ok_or_else(|| format!("The launcher configuration lacks {name}. {REPAIR_HINT}"))
        };
        Ok(Self {
            python: path("python")?,
            library: path("library")?,
            package: path("package")?,
        })
    }
}

fn run() -> Result<i32, String> {
    let Runtime {
        python,
        library,
        package,
    } = Runtime::load()?;
    std::env::set_current_dir(&package).map_err(|error| error.to_string())?;
    // CPython consumes this during path initialization, preserving the real venv
    // interpreter for pip and Python subprocesses rather than the branded host.
    std::env::set_var("__PYVENV_LAUNCHER__", &python);
    let directory = wide(
        library
            .parent()
            .ok_or("Python DLL has no directory")?
            .as_os_str(),
    );
    let library = wide(library.as_os_str());
    unsafe {
        if SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_DEFAULT_DIRS) == 0
            || AddDllDirectory(directory.as_ptr()).is_null()
        {
            return Err(format!(
                "Cannot configure Python's DLL directory: {}",
                io::Error::last_os_error()
            ));
        }
        let module = LoadLibraryExW(
            library.as_ptr(),
            null_mut(),
            LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS,
        );
        if module.is_null() {
            return Err(format!(
                "Cannot load Python: {}",
                io::Error::last_os_error()
            ));
        }
        let address = GetProcAddress(module, c"Py_Main".as_ptr().cast());
        if address.is_null() {
            return Err("The Python DLL does not export Py_Main.".into());
        }
        let py_main: unsafe extern "C" fn(i32, *mut *mut u16) -> i32 = std::mem::transmute(address);
        let arguments = [python.into_os_string(), "-m".into(), ENTRY_MODULE.into()]
            .into_iter()
            .chain(std::env::args_os().skip(1));
        let mut strings: Vec<Vec<u16>> = arguments.map(|text| wide(&text)).collect();
        let mut pointers: Vec<*mut u16> =
            strings.iter_mut().map(|text| text.as_mut_ptr()).collect();
        // Python and its extension modules remain loaded until process exit.
        Ok(py_main(pointers.len() as i32, pointers.as_mut_ptr()))
    }
}

fn main() {
    let result = match run() {
        Ok(code) => code,
        Err(error) => {
            let text = wide(OsStr::new(&error));
            let title = wide(OsStr::new("WinLauncher cannot start"));
            unsafe { MessageBoxW(null_mut(), text.as_ptr(), title.as_ptr(), MB_ICONERROR) };
            1
        }
    };
    std::process::exit(result);
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::OsString;
    use std::os::windows::ffi::OsStringExt;

    #[test]
    fn windows_arguments_preserve_unicode_and_spaces() {
        let original = OsStr::new("C:\\Grüße 日本語\\a folder\\");
        let encoded = wide(original);
        assert_eq!(encoded.last(), Some(&0));
        assert_eq!(OsString::from_wide(&encoded[..encoded.len() - 1]), original);
    }

    #[test]
    fn configuration_preserves_unicode_spaces_and_equal_signs() {
        let text = "# A comment\r\npython = C:\\Grüße 日本語\\a=b\\pythonw.exe\r\n\
                    library = C:\\python312.dll\r\npackage = D:\\Win Launcher\r\n";
        let expected = Runtime {
            python: "C:\\Grüße 日本語\\a=b\\pythonw.exe".into(),
            library: "C:\\python312.dll".into(),
            package: "D:\\Win Launcher".into(),
        };
        assert_eq!(Runtime::parse(text), Ok(expected));
    }

    #[test]
    fn configuration_names_what_is_missing() {
        let error = Runtime::parse("python = C:\\pythonw.exe\npackage = D:\\App").unwrap_err();
        assert!(error.contains("lacks library"), "{error}");
    }
}
