//! 仅在独立 Windows 桌面创建虚构窗口。无主站、设备凭据或受管进程。
use super::*;
use windows::Win32::System::StationsAndDesktops::*;
use windows::Win32::System::Threading::GetCurrentThreadId;

#[test]
#[ignore = "仅隔离桌面，虚构两项授权与员工操作"]
fn clipboard_permissions() {
    unsafe {
        let original = GetThreadDesktop(GetCurrentThreadId()).unwrap();
        let name = wide(&format!("SI-Paste-{}", std::process::id()));
        let isolated = CreateDesktopW(
            PCWSTR(name.as_ptr()),
            None,
            None,
            Default::default(),
            0x01ff,
            None,
        )
        .unwrap();
        SetThreadDesktop(isolated).unwrap();
        let mut s = StatusBarSnapshot {
            admin_display_name: "王磊".into(),
            granted_mode: "control".into(),
            screen_id: "Display0".into(),
            screen_label: "主显示器　1920 × 1080".into(),
            elapsed_seconds: Some(4106),
            extras: vec!["clipboard".into(), "files".into()],
        };
        let open = |view| {
            let win = Window::open(view, Arc::new(AtomicBool::new(false))).unwrap();
            assert!(win.layout(
                RECT {
                    left: 0,
                    top: 0,
                    right: 1024,
                    bottom: 600
                },
                96
            ));
            win
        };
        let (tx, rx) = std::sync::mpsc::channel();
        let notify: Arc<dyn Fn(StatusBarAction) + Send + Sync> =
            Arc::new(move |action| tx.send(action).unwrap());
        let bar = open(View::Bar(Arc::new(Mutex::new(s.clone())), notify.clone()));
        capture(&bar, "28-bar");
        for (id, item) in [(STOP_TEXT, "clipboard"), (STOP_FILES, "files")] {
            let access = open(View::Permissions(s.clone(), notify.clone()));
            if id == STOP_TEXT {
                capture(&access, "28-access");
            } else {
                assert!(access.button(STOP_TEXT).is_none());
            }
            SendMessageW(access.button(id).unwrap(), BM_CLICK, None, None);
            assert_eq!(rx.try_recv(), Ok(StatusBarAction::Revoke(item)));
            s.extras.retain(|extra| extra != item);
            bar.refresh(&s);
        }
        s.granted_mode = "view_only".into();
        s.elapsed_seconds = Some(4107);
        bar.refresh(&s);
        assert!(bar.button(REVOKE).is_none());
        capture(&bar, "29-read");
        drop(bar);
        SetThreadDesktop(original).unwrap();
        CloseDesktop(isolated).unwrap();
    }
}

#[test]
#[ignore = "仅在交互式 Windows 上显式运行员工原生窗口"]
fn employee_windows() {
    unsafe {
        let original = GetThreadDesktop(GetCurrentThreadId()).unwrap();
        let name = wide(&format!("SI-Fiction-{}", std::process::id()));
        let isolated = CreateDesktopW(
            PCWSTR(name.as_ptr()),
            None,
            None,
            Default::default(),
            0x01ff,
            None,
        )
        .unwrap();
        SetThreadDesktop(isolated).unwrap();
        let main = CreateWindowExW(
            Default::default(),
            w!("STATIC"),
            w!("虚构主窗口"),
            WS_POPUP,
            0,
            0,
            300,
            200,
            None,
            None,
            None,
            None,
        )
        .unwrap();
        assert!(!IsWindowVisible(main).as_bool());
        let cancel = Arc::new(AtomicBool::new(false));
        let open = |view| {
            let win = Window::open(view, cancel.clone()).unwrap();
            // 隔离桌面有自己的默认 DPI，对照截图统一使用原稿的 96 DPI。
            assert!(win.layout(
                RECT {
                    left: 0,
                    top: 0,
                    right: 1024,
                    bottom: 564
                },
                96
            ));
            win
        };
        let mut prompt = InvitePromptData {
            admin_display_name: "王磊".into(),
            admin_device_name: "IT-HELP01".into(),
            admin_ip: Some("192.0.2.9".into()),
            reason_label: "打印排查".into(),
            reason_note: Some("一起检查打印设置，解决报销单右侧内容打印不全的问题。".into()),
            deadline: Instant::now() + Duration::from_secs(43),
            screen_label: "主显示器　1920 × 1080".into(),
        };
        let invite = open(View::Invite(prompt.clone()));
        capture(&invite, "05-request");
        assert!(!IsWindowVisible(main).as_bool());
        cancel.store(true, Ordering::Release);
        assert_eq!(invite.run(), PromptDecision::CancelledExternally);
        cancel.store(false, Ordering::Release);
        prompt.reason_note = Some("请检查纸张和缩放设置。".chars().cycle().take(120).collect());
        for dpi in [96, 120, 144, 192] {
            let win = open(View::Invite(prompt.clone()));
            let area = RECT {
                left: -1024,
                top: 0,
                right: 0,
                bottom: 560,
            };
            assert!(win.layout(area, dpi));
            assert!(win.controls_visible());
            if dpi == 96 {
                capture(&win, "06-request-all");
            }
            PostMessageW(
                Some(win.hwnd),
                WM_KEYDOWN,
                WPARAM(VK_ESCAPE.0 as usize),
                LPARAM(0),
            )
            .unwrap();
            assert_eq!(win.run(), PromptDecision::Reject);
        }
        let mut snap = StatusBarSnapshot {
            extras: vec![],
            admin_display_name: "王磊".into(),
            granted_mode: "view_only".into(),
            screen_id: "Display0".into(),
            screen_label: prompt.screen_label,
            elapsed_seconds: Some(4106),
        };
        let bar = |s| View::Bar(Arc::new(Mutex::new(s)), Arc::new(|_| {}));
        let mut absent = snap.clone();
        absent.screen_id = "Display999".into();
        assert!(Window::open(bar(absent), cancel.clone()).is_none());
        let strip = open(bar(snap.clone()));
        assert!(strip.controls_visible());
        assert!(visible(strip.hwnd.0 as isize));
        capture(&strip, "27-share");
        let access = open(View::Permissions(snap.clone(), Arc::new(|_| {})));
        capture(&access, "28-access");
        drop(access);
        snap.elapsed_seconds = Some(4107);
        strip.refresh(&snap);
        capture(&strip, "29-read");
        let idle = open(View::Idle(snap, Instant::now() + Duration::from_secs(30)));
        capture(&idle, "30-idle");
        PostMessageW(
            Some(idle.button(PRIMARY).unwrap()),
            BM_CLICK,
            WPARAM(0),
            LPARAM(0),
        )
        .unwrap();
        assert_eq!(idle.run(), PromptDecision::Accept);
        drop(strip);
        for (reason, elapsed, file) in [
            ("target_ended", Some(4107), "31-end"),
            ("target_rejected", None, "33-refused"),
        ] {
            let result = open(View::Result(Feedback {
                admin: "王磊".into(),
                device: "FIN-LAPTOP".into(),
                category: "打印排查".into(),
                reason: reason.into(),
                elapsed,
            }));
            capture(&result, file);
            PostMessageW(Some(result.hwnd), WM_CLOSE, WPARAM(0), LPARAM(0)).unwrap();
            assert_eq!(result.run(), PromptDecision::Reject);
        }
        DestroyWindow(main).unwrap();
        SetThreadDesktop(original).unwrap();
        CloseDesktop(isolated).unwrap();
    }
}

// PrintWindow 的目标只能是本测试创建的 Window。仅写当前 HWND 的客户区，无屏幕 DC。
unsafe fn capture(win: &Window, file: &str) {
    use windows::Win32::Storage::Xps::{PrintWindow, PW_CLIENTONLY};
    let Some(dir) = std::env::var_os("RA2_WINDOW_DIR") else {
        return;
    };
    let mut r = RECT::default();
    GetClientRect(win.hwnd, &mut r).unwrap();
    let (width, height) = (r.right, r.bottom);
    let dc = CreateCompatibleDC(None);
    let mut data = std::ptr::null_mut();
    let mut info = BITMAPINFO::default();
    info.bmiHeader.biSize = size_of::<BITMAPINFOHEADER>() as u32;
    info.bmiHeader.biWidth = width;
    info.bmiHeader.biHeight = -height;
    info.bmiHeader.biPlanes = 1;
    info.bmiHeader.biBitCount = 32;
    let bmp = CreateDIBSection(Some(dc), &info, DIB_RGB_COLORS, &mut data, None, 0).unwrap();
    let old = SelectObject(dc, bmp.into());
    assert!(PrintWindow(win.hwnd, dc, PW_CLIENTONLY).as_bool());
    // PrintWindow 返回矩形，窗口裁剪区以外没有界面，沿用证据页底色。
    let region = CreateRectRgn(0, 0, 0, 0);
    GetWindowRgn(win.hwnd, region);
    ExtSelectClipRgn(dc, Some(region), RGN_DIFF);
    let background = CreateSolidBrush(COLORREF(0xf2f0e8));
    FillRect(dc, &r, background);
    DeleteObject(background.into()).ok().unwrap();
    DeleteObject(region.into()).ok().unwrap();
    GdiFlush().ok().unwrap();
    let bytes = std::slice::from_raw_parts(data.cast::<u8>(), (width * height * 4) as usize);
    let path = std::path::PathBuf::from(dir).join(format!("{file}-{width}x{height}.bgra"));
    std::fs::write(path, bytes).unwrap();
    SelectObject(dc, old);
    DeleteObject(bmp.into()).ok().unwrap();
    DeleteDC(dc).ok().unwrap();
}
