//! 开机自动启动管理（V39-A-02）：
//! - 默认关闭，不自动写入注册表；
//! - 仅在用户主动开启时写入当前用户级 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`；
//! - 启动参数附带 `--autostart`，用于区分用户手动打开与开机静默启动（未登录绝不访问企业数据）。

use std::path::Path;

pub const AUTOSTART_ARG: &str = "--autostart";

#[cfg(windows)]
const RUN_SUBKEY: &str = "Software\\Microsoft\\Windows\\CurrentVersion\\Run";
#[cfg(windows)]
const RUN_VALUE_NAME: &str = "ShanghengSI";

/// 构造写入 Windows Run 注册表项的安全命令行（对含空格或中文路径加双引号）。
pub fn build_autostart_command(exe_path: &Path) -> String {
    let raw = exe_path.to_string_lossy();
    let trimmed = raw.trim().trim_matches('"');
    format!("\"{trimmed}\" {AUTOSTART_ARG}")
}

/// 检查给定参数列表是否包含开机自启标志。
pub fn has_autostart_arg<I, S>(args: I) -> bool
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    args.into_iter().any(|a| a.as_ref() == AUTOSTART_ARG)
}

/// 当前进程是否由开机自启拉起。
pub fn is_autostart_launch() -> bool {
    has_autostart_arg(std::env::args().skip(1))
}

#[cfg(windows)]
fn to_wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

/// 查询当前用户是否已开启开机自启。
pub fn is_enabled() -> bool {
    #[cfg(windows)]
    {
        use windows::core::PCWSTR;
        use windows::Win32::System::Registry::{
            RegCloseKey, RegOpenKeyExW, RegQueryValueExW, HKEY, HKEY_CURRENT_USER, KEY_READ,
            REG_VALUE_TYPE,
        };
        let subkey_w = to_wide(RUN_SUBKEY);
        let name_w = to_wide(RUN_VALUE_NAME);
        let mut hkey = HKEY::default();
        unsafe {
            if RegOpenKeyExW(
                HKEY_CURRENT_USER,
                PCWSTR(subkey_w.as_ptr()),
                Some(0),
                KEY_READ,
                &mut hkey,
            )
            .is_err()
            {
                return false;
            }
            let mut value_type = REG_VALUE_TYPE::default();
            let mut byte_len = 0u32;
            let ok = RegQueryValueExW(
                hkey,
                PCWSTR(name_w.as_ptr()),
                None,
                Some(&mut value_type),
                None,
                Some(&mut byte_len),
            )
            .is_ok()
                && byte_len > 2;
            let _ = RegCloseKey(hkey);
            return ok;
        }
    }
    #[cfg(not(windows))]
    {
        false
    }
}

/// 开启或关闭当前用户的开机自启。
pub fn set_enabled(enabled: bool) -> Result<bool, String> {
    #[cfg(windows)]
    {
        use windows::core::PCWSTR;
        use windows::Win32::Foundation::ERROR_FILE_NOT_FOUND;
        use windows::Win32::System::Registry::{
            RegCloseKey, RegCreateKeyExW, RegDeleteValueW, RegSetValueExW, HKEY, HKEY_CURRENT_USER,
            KEY_WRITE, REG_OPTION_NON_VOLATILE, REG_SZ,
        };

        let subkey_w = to_wide(RUN_SUBKEY);
        let name_w = to_wide(RUN_VALUE_NAME);
        let mut hkey = HKEY::default();
        unsafe {
            RegCreateKeyExW(
                HKEY_CURRENT_USER,
                PCWSTR(subkey_w.as_ptr()),
                Some(0),
                None,
                REG_OPTION_NON_VOLATILE,
                KEY_WRITE,
                None,
                &mut hkey,
                None,
            )
            .ok()
            .map_err(|e| format!("打开开机自启注册表项失败: {e}"))?;

            let res = if enabled {
                let exe = std::env::current_exe()
                    .map_err(|e| format!("获取当前客户端路径失败: {e}"))?;
                let cmd = build_autostart_command(&exe);
                let cmd_w = to_wide(&cmd);
                let bytes = std::slice::from_raw_parts(
                    cmd_w.as_ptr() as *const u8,
                    cmd_w.len() * std::mem::size_of::<u16>(),
                );
                RegSetValueExW(hkey, PCWSTR(name_w.as_ptr()), Some(0), REG_SZ, Some(bytes))
                    .ok()
                    .map(|_| true)
                    .map_err(|e| format!("写入开机自启配置失败: {e}"))
            } else {
                let err = RegDeleteValueW(hkey, PCWSTR(name_w.as_ptr()));
                if err.is_ok() || err == ERROR_FILE_NOT_FOUND {
                    Ok(false)
                } else {
                    Err(format!("关闭开机自启失败: {err:?}"))
                }
            };

            let _ = RegCloseKey(hkey);
            return res;
        }
    }
    #[cfg(not(windows))]
    {
        Ok(enabled)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    #[test]
    fn build_autostart_command_quotes_spaces_and_cjk_paths() {
        let p = PathBuf::from(r"C:\Program Files\商衡SI\shangheng-si.exe");
        assert_eq!(
            build_autostart_command(&p),
            "\"C:\\Program Files\\商衡SI\\shangheng-si.exe\" --autostart"
        );
    }

    #[test]
    fn has_autostart_arg_detects_flag_precisely() {
        assert!(has_autostart_arg(["--autostart"]));
        assert!(has_autostart_arg(["--foo", "--autostart"]));
        assert!(!has_autostart_arg(["--autostart=1"]));
        assert!(!has_autostart_arg(Vec::<String>::new()));
    }
}
