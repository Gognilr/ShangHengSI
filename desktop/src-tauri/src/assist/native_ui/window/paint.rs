//! 原生员工窗的 96 DPI 逻辑尺寸及衡线色板。正文可滚动，倒计时和操作区固定。
use super::*;
use windows::Win32::System::Registry::*;

const TEAL: u32 = 0x028370;
const WHITE: u32 = 0xffffff;
const BAR: u32 = 0x113039;
const MINT: u32 = 0x88efdd;
const GOLD: u32 = 0xffda97;

pub(super) fn dark_mode() -> bool {
    let mut light = 1u32;
    unsafe {
        let _ = RegGetValueW(
            HKEY_CURRENT_USER,
            w!("Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize"),
            w!("AppsUseLightTheme"),
            RRF_RT_REG_DWORD,
            None,
            Some((&mut light as *mut u32).cast()),
            Some(&mut 4),
        );
    }
    light == 0
}

fn color(rgb: u32) -> COLORREF {
    COLORREF(rgb.swap_bytes() >> 8)
}

struct Canvas {
    dc: HDC,
    l: Layout,
    bg: u32,
    ink: u32,
    muted: u32,
    line: u32,
    soft: u32,
    accent: u32,
    tint: u32,
    warm: u32,
    orange: u32,
}

impl Canvas {
    fn new(dc: HDC, l: Layout, dark: bool) -> Self {
        unsafe {
            let _ = SetBkMode(dc, TRANSPARENT);
        }
        if dark {
            Self {
                dc,
                l,
                bg: 0x161d26,
                ink: 0xedf1f6,
                muted: 0xc6cfda,
                line: 0x2f3a48,
                soft: 0x1a222c,
                accent: 0x5ed6bf,
                tint: 0x183c39,
                warm: 0x423325,
                orange: GOLD,
            }
        } else {
            Self {
                dc,
                l,
                bg: WHITE,
                ink: 0x14263a,
                muted: 0x50637a,
                line: 0xdbe4ed,
                soft: 0xf6f8fa,
                accent: TEAL,
                tint: 0xe6f7f2,
                warm: 0xfff5e7,
                orange: 0xa94b07,
            }
        }
    }
    fn px(&self, n: i32) -> i32 {
        self.l.px(n)
    }
    fn rect(&self, x: i32, y: i32, w: i32, h: i32) -> RECT {
        RECT {
            left: self.px(x),
            top: self.px(y),
            right: self.px(x + w),
            bottom: self.px(y + h),
        }
    }
    #[allow(clippy::too_many_arguments)]
    fn rounded(&self, x: i32, y: i32, w: i32, h: i32, r: i32, fill: u32, edge: u32) {
        unsafe {
            let brush = CreateSolidBrush(color(fill));
            let pen = CreatePen(PS_SOLID, 1, color(edge));
            let b = SelectObject(self.dc, brush.into());
            let p = SelectObject(self.dc, pen.into());
            let a = self.rect(x, y, w, h);
            let _ = RoundRect(
                self.dc,
                a.left,
                a.top,
                a.right,
                a.bottom,
                self.px(2 * r),
                self.px(2 * r),
            );
            SelectObject(self.dc, b);
            SelectObject(self.dc, p);
            let _ = DeleteObject(brush.into());
            let _ = DeleteObject(pen.into());
        }
    }
    fn path(&self, x: i32, y: i32, points: &[(i32, i32)], ink: u32, stroke: i32) {
        let line: Vec<_> = points
            .iter()
            .map(|(a, b)| POINT {
                x: self.px(x + a),
                y: self.px(y + b),
            })
            .collect();
        unsafe {
            let pen = CreatePen(PS_SOLID, self.px(stroke), color(ink));
            let prev = SelectObject(self.dc, pen.into());
            let _ = Polyline(self.dc, &line);
            SelectObject(self.dc, prev);
            let _ = DeleteObject(pen.into());
        }
    }
    fn rule(&self, y: i32) {
        self.path(0, y, &[(0, 0), (self.l.width, 0)], self.line, 1);
    }
    fn font<T>(&self, size: i32, bold: bool, f: impl FnOnce() -> T) -> T {
        unsafe {
            let font = CreateFontW(
                -self.px(size),
                0,
                0,
                0,
                if bold { 700 } else { 400 },
                0,
                0,
                0,
                DEFAULT_CHARSET,
                OUT_DEFAULT_PRECIS,
                CLIP_DEFAULT_PRECIS,
                CLEARTYPE_QUALITY,
                0,
                w!("Microsoft YaHei UI"),
            );
            let old = SelectObject(self.dc, font.into());
            let result = f();
            SelectObject(self.dc, old);
            let _ = DeleteObject(font.into());
            result
        }
    }
    #[allow(clippy::too_many_arguments)]
    fn text(
        &self,
        x: i32,
        y: i32,
        width: i32,
        t: &str,
        size: i32,
        bold: bool,
        ink: u32,
        align: DRAW_TEXT_FORMAT,
    ) {
        let mut words: Vec<_> = t.encode_utf16().collect();
        self.font(size, bold, || unsafe {
            let mut r = self.rect(x, y - 15, width, 30);
            SetTextColor(self.dc, color(ink));
            DrawTextW(
                self.dc,
                &mut words,
                &mut r,
                DT_NOPREFIX | DT_SINGLELINE | DT_END_ELLIPSIS | DT_VCENTER | align,
            );
        });
    }
    fn center(&self, y: i32, t: &str, size: i32, bold: bool, ink: u32) {
        self.text(15, y, self.l.width - 30, t, size, bold, ink, DT_CENTER);
    }
    // 按实际字体断行，连续英文、设备名和中文都不依赖空格或省略号。
    fn wrap(&self, t: &str, width: i32, size: i32, bold: bool) -> Vec<String> {
        self.font(size, bold, || {
            let mut lines = vec![];
            let mut buf = String::new();
            for ch in t.chars() {
                let mut extent = Default::default();
                let pos = buf.len();
                buf.push(ch);
                let utf16: Vec<_> = buf.encode_utf16().collect();
                unsafe {
                    let _ = GetTextExtentPoint32W(self.dc, &utf16, &mut extent);
                }
                if (extent.cx > self.px(width) || ch == '\n') && pos > 0 {
                    buf.truncate(pos);
                    lines.push(std::mem::take(&mut buf));
                    if ch != '\n' {
                        buf.push(ch);
                    }
                }
            }
            lines.push(buf);
            lines
        })
    }

    fn shield(&self, x: i32, y: i32, ink: u32) {
        self.path(
            x,
            y,
            &[
                (6, 0),
                (11, 2),
                (11, 6),
                (10, 9),
                (6, 12),
                (2, 9),
                (1, 6),
                (1, 2),
                (6, 0),
            ],
            ink,
            1,
        );
        self.path(x, y, &[(4, 6), (6, 8), (9, 4)], ink, 1);
    }
    fn header(&self) {
        let a = self.accent;
        self.path(
            28,
            20,
            &[
                (8, 0),
                (2, 0),
                (1, 2),
                (1, 18),
                (2, 20),
                (12, 20),
                (13, 18),
                (13, 9),
            ],
            a,
            2,
        );
        self.path(26, 30, &[(0, 0), (17, 0)], a, 3);
        self.path(41, 20, &[(-3, 2), (3, 2)], 0x7f68ee, 2);
        self.path(41, 20, &[(0, -1), (0, 5)], 0x7f68ee, 2);
        self.text(53, 30, 64, "商衡 SI", 16, true, self.ink, DT_LEFT);
        self.path(118, 22, &[(0, 0), (0, 16)], self.line, 1);
        self.text(132, 30, 95, "远程协助", 13, false, self.muted, DT_LEFT);
        self.rule(59);
    }

    fn invite(&self, p: &InvitePromptData, draw: bool) -> i32 {
        let w = self.l.width;
        let names = self.wrap(
            &format!("{}请求远程协助", p.admin_display_name),
            w - 122,
            21,
            true,
        );
        let machine = self.wrap(
            &format!(
                "{}   {}",
                p.admin_device_name,
                p.admin_ip.as_deref().unwrap_or("")
            ),
            w - 214,
            13,
            false,
        );
        let reason_w = if p.reason_label.chars().count() > 4 {
            135
        } else {
            66
        };
        let note = self.wrap(
            p.reason_note.as_deref().unwrap_or(""),
            w - 54 - reason_w,
            13,
            false,
        );
        let device_y = 124 + 27 * (names.len() as i32 - 1);
        let reason_y = device_y + 39 + 21 * (machine.len() as i32 - 1);
        let box_y = reason_y + 25 + 21 * (note.len() as i32 - 1);
        let has = |key: &str| p.extras.iter().any(|e| e == key);
        let mut details = Vec::new();
        if p.control {
            let mut copy = Vec::new();
            if has("clipboard") {
                copy.push("文字、图片");
            }
            if has("files") {
                copy.push("文件和文件夹");
            }
            if !copy.is_empty() {
                details.extend(self.wrap(
                    &format!("双方可复制粘贴{}。", copy.join("、")),
                    w - 106,
                    13,
                    false,
                ));
            }
        }
        let mut options = Vec::new();
        if has("system_audio") {
            options.push("听到电脑的系统声音");
        }
        if p.control && has("microphone") {
            options.push("将管理员的麦克风声音传到这台电脑");
        }
        if p.control && has("display_settings") {
            options.push("临时调整分辨率和缩放比例");
        }
        if !options.is_empty() {
            details.extend(self.wrap(&format!("还可{}。", options.join("、")), w - 106, 13, false));
        }
        let box_h = if details.is_empty() {
            68
        } else {
            49 + 21 * details.len() as i32
        };
        let screen_y = box_y + box_h + 27;
        let screen = self.wrap(&p.screen_label, w - 163, 13, false);
        if draw {
            self.rounded(27, 82, 52, 52, 26, 0xcaf0e6, 0xcaf0e6);
            self.text(
                27,
                108,
                52,
                &p.admin_display_name.chars().take(1).collect::<String>(),
                22,
                true,
                0x07695e,
                DT_CENTER,
            );
            self.rounded(62, 115, 20, 20, 10, TEAL, WHITE);
            self.path(68, 123, &[(0, 2), (3, 5), (8, 0)], WHITE, 1);
            for (i, t) in names.iter().enumerate() {
                self.text(
                    93,
                    95 + 27 * i as i32,
                    w - 120,
                    t,
                    21,
                    true,
                    self.ink,
                    DT_LEFT,
                );
            }
            self.shield(94, device_y - 6, self.accent);
            self.text(
                112,
                device_y,
                70,
                "系统管理员",
                13,
                false,
                self.accent,
                DT_LEFT,
            );
            for (i, t) in machine.iter().enumerate() {
                self.text(
                    186,
                    device_y + 21 * i as i32,
                    w - 213,
                    t,
                    13,
                    false,
                    self.muted,
                    DT_LEFT,
                );
            }
            self.text(
                27,
                reason_y,
                reason_w,
                &p.reason_label,
                13,
                true,
                self.ink,
                DT_LEFT,
            );
            for (i, t) in note.iter().enumerate() {
                self.text(
                    27 + reason_w,
                    reason_y + 21 * i as i32,
                    w - 54 - reason_w,
                    t,
                    13,
                    false,
                    self.muted,
                    DT_LEFT,
                );
            }
            let (bg, ink) = if p.control {
                (self.warm, self.orange)
            } else {
                (self.tint, self.accent)
            };
            self.rounded(27, box_y, w - 54, box_h, 11, bg, bg);
            let title_y = box_y + if details.is_empty() { 34 } else { 22 };
            if p.control {
                self.path(
                    44,
                    title_y - 6,
                    &[
                        (0, 0),
                        (12, 5),
                        (7, 6),
                        (11, 11),
                        (9, 12),
                        (5, 8),
                        (4, 13),
                        (0, 0),
                    ],
                    ink,
                    1,
                );
            } else {
                self.eye(44, title_y - 7, ink);
            }
            self.text(
                71,
                title_y,
                w - 106,
                if p.control {
                    "查看屏幕并操作鼠标和键盘"
                } else {
                    "仅查看屏幕"
                },
                if p.control { 13 } else { 14 },
                true,
                ink,
                DT_LEFT,
            );
            for (i, text) in details.iter().enumerate() {
                self.text(
                    71,
                    box_y + 46 + 21 * i as i32,
                    w - 106,
                    text,
                    13,
                    false,
                    ink,
                    DT_LEFT,
                );
            }
            self.monitor(29, screen_y - 6);
            self.text(48, screen_y, 85, "共享屏幕", 13, false, self.muted, DT_LEFT);
            for (i, t) in screen.iter().enumerate() {
                self.text(
                    134,
                    screen_y + 21 * i as i32,
                    w - 161,
                    t,
                    13,
                    false,
                    self.ink,
                    DT_RIGHT,
                );
            }
        }
        screen_y + 18 + 21 * (screen.len() as i32 - 1) - 60
    }

    fn eye(&self, x: i32, y: i32, c: u32) {
        self.path(
            x,
            y,
            &[
                (0, 6),
                (3, 2),
                (7, 1),
                (11, 2),
                (14, 6),
                (11, 10),
                (7, 11),
                (3, 10),
                (0, 6),
            ],
            c,
            1,
        );
        self.rounded(x + 5, y + 4, 5, 5, 3, c, c);
    }

    fn monitor(&self, x: i32, y: i32) {
        self.rounded(x, y, 13, 10, 2, self.bg, self.muted);
        self.path(x, y, &[(6, 10), (6, 12), (3, 12), (10, 12)], self.muted, 1);
    }

    fn countdown(&self, n: i64) {
        let Layout {
            width: w,
            height: h,
            ..
        } = self.l;
        let y = h - 111;
        self.shield(28, y - 6, self.muted);
        self.text(
            47,
            y,
            117,
            "你可随时结束协助",
            12,
            false,
            self.muted,
            DT_LEFT,
        );
        self.rounded(w - 140, y - 8, 17, 17, 9, self.bg, self.line);
        let arc: Vec<_> = (0..=n.clamp(0, 60))
            .map(|i| {
                let angle = std::f64::consts::TAU * i as f64 / 60.0;
                (
                    (7.0 * angle.sin()).round() as i32,
                    -(7.0 * angle.cos()).round() as i32,
                )
            })
            .collect();
        self.path(w - 132, y, &arc, self.accent, 2);
        self.text(
            w - 121,
            y,
            94,
            &format!("{n} 秒后自动拒绝"),
            12,
            false,
            self.muted,
            DT_RIGHT,
        );
        self.rule(h - 81);
    }

    fn bar(&self, win: &Window) {
        let Layout {
            width: w,
            height: h,
            compact,
            ..
        } = self.l;
        self.rounded(0, 0, w, h, 12, BAR, 0x34535c);
        let snap = win.snapshot.borrow();
        let Some(s) = snap.as_ref() else {
            return;
        };
        let control = s.granted_mode == "control";
        self.rounded(19, 25, 15, 15, 8, 0x1d5656, 0x1d5656);
        self.rounded(23, 29, 7, 7, 4, 0x66efbb, 0x66efbb);
        let extra = w - if control { 739 } else { 603 };
        let identity = if compact { w - 55 } else { 132 + extra };
        let name = &s.admin_display_name;
        let active = s.elapsed_seconds.is_some();
        let line = if active {
            format!("{name}正在协助你")
        } else {
            format!("正在连接 · {name}")
        };
        let title = self.wrap(&line, identity, 14, true);
        for (i, part) in title.iter().enumerate() {
            self.text(
                41,
                22 + 19 * i as i32,
                identity,
                part,
                14,
                true,
                WHITE,
                DT_LEFT,
            );
        }
        let screen = s.screen_label.replace('　', " ").replace(" × ", "×");
        self.text(
            41,
            43 + 19 * (title.len() as i32 - 1),
            identity,
            &screen,
            12,
            false,
            0xdcebea,
            DT_LEFT,
        );
        let (x, y) = if compact {
            ((w - 232) / 2, h - 69)
        } else {
            self.path(179 + extra, 20, &[(0, 0), (0, 24)], 0x486069, 1);
            (198 + extra, 32)
        };
        let audio = [
            ("system_audio", "正在共享系统声音"),
            ("microphone", "正在接收麦克风声音"),
        ]
        .into_iter()
        .filter(|(key, _)| s.active_media.iter().any(|e| e == key))
        .map(|(_, label)| label)
        .collect::<Vec<_>>()
        .join(" · ");
        let y = if audio.is_empty() {
            y
        } else {
            self.text(x, y + 10, 232, &audio, 12, true, MINT, DT_LEFT);
            y - 10
        };
        if control {
            self.path(
                x,
                y - 6,
                &[
                    (0, 0),
                    (12, 5),
                    (7, 6),
                    (11, 11),
                    (9, 12),
                    (5, 8),
                    (4, 13),
                    (0, 0),
                ],
                GOLD,
                1,
            );
            self.text(x + 20, y, 95, "可查看和操作", 14, true, GOLD, DT_LEFT);
        } else {
            self.eye(x, y - 6, MINT);
            self.text(x + 20, y, 66, "仅可查看", 14, true, MINT, DT_LEFT);
        }
        let time = x + if control { 118 } else { 93 };
        if active {
            self.text(time, y, 42, "已协助", 13, false, 0xc8dddf, DT_LEFT);
            self.text(
                time + 44,
                y,
                73,
                &duration_text(win.seconds.get()),
                14,
                true,
                WHITE,
                DT_LEFT,
            );
        } else {
            self.text(time, y, 104, "连接中", 13, false, WHITE, DT_LEFT);
        }
    }

    fn rows(&self, top: i32, rows: &[(&str, &str)], draw: bool) -> i32 {
        let w = self.l.width;
        let pad = if w >= 455 { 31 } else { 26 };
        let values: Vec<_> = rows
            .iter()
            .map(|(_, v)| self.wrap(v, w - 2 * pad - 117, 14, true))
            .collect();
        let height = 18
            + values
                .iter()
                .map(|lines| 37 + 21 * (lines.len() as i32 - 1))
                .sum::<i32>();
        if draw {
            self.rounded(pad, top, w - pad * 2, height, 11, self.soft, self.soft);
            let mut y = top + 30;
            for ((key, _), lines) in rows.iter().zip(values) {
                self.text(pad + 16, y, 85, key, 13, false, self.muted, DT_LEFT);
                for line in lines {
                    self.text(
                        pad + 100,
                        y,
                        w - 2 * pad - 116,
                        &line,
                        14,
                        true,
                        self.ink,
                        DT_RIGHT,
                    );
                    y += 21;
                }
                y += 16;
            }
        }
        top + height
    }

    fn feedback(&self, f: &Feedback, draw: bool) -> i32 {
        let started = f.elapsed.is_some();
        let seconds = duration_text(f.elapsed.unwrap_or(0));
        let (title, cause) = match f.reason.as_str() {
            "target_rejected" => ("已拒绝本次邀请", "员工已拒绝邀请"),
            "admin_cancelled" => ("邀请已撤回", "管理员已撤回邀请"),
            "invite_expired" => ("邀请已超时", "邀请已超时"),
            "connect_timeout" => ("连接超时", "连接超时"),
            "connect_failed" => ("远程协助连接失败", "连接中断"),
            "heartbeat_timeout" => ("远程协助连接失败", "失联已断开"),
            "admin_ended" => ("管理员已结束协助", "管理员已结束协助"),
            "target_ended" => ("已取消连接", "员工已结束协助"),
            "idle_timeout" => ("远程协助已结束", "空闲超时"),
            "screen_locked" => ("邀请已失效", "屏幕已锁定"),
            "permission_revoked" => ("邀请已失效", "协助权限已收回"),
            "device_changed" | "ip_changed" => ("邀请已失效，请重新申请", "设备或显示范围已变化"),
            "client_exit" => ("已取消连接", "客户端已退出"),
            _ => ("邀请已失效，请重新申请", "会话失效"),
        };
        let middle = self.l.width / 2;
        let mut rows = vec![
            ("协助人", f.admin.as_str()),
            ("目标电脑", f.device.as_str()),
        ];
        let (y, text) = if started {
            rows.extend([("协助时长", seconds.as_str()), ("结束原因", cause)]);
            (
                216,
                format!("已停止共享。{}无法再查看或操作你的电脑。", f.admin),
            )
        } else {
            rows.push(("协助原因", f.category.as_str()));
            (216, "你的屏幕没有共享。".to_string())
        };
        let description = self.wrap(&text, self.l.width - 52, 13, false);
        if draw {
            if started {
                self.rounded(middle - 38, 82, 76, 76, 38, self.tint, self.tint);
                self.path(
                    middle - 11,
                    106,
                    &[
                        (11, 0),
                        (21, 4),
                        (21, 16),
                        (17, 22),
                        (11, 26),
                        (5, 22),
                        (1, 16),
                        (1, 4),
                        (11, 0),
                    ],
                    self.accent,
                    2,
                );
                self.path(middle - 5, 116, &[(0, 2), (4, 6), (10, 0)], self.accent, 2);
            } else {
                self.rounded(middle - 30, 90, 60, 60, 30, self.warm, self.warm);
                for radius in [13, 12] {
                    self.rounded(
                        middle - radius,
                        120 - radius,
                        2 * radius + 1,
                        2 * radius + 1,
                        radius + 1,
                        self.warm,
                        self.orange,
                    );
                }
                self.path(middle - 9, 111, &[(0, 0), (18, 18)], self.orange, 2);
            }
            self.center(
                185,
                if started {
                    "远程协助已结束"
                } else {
                    title
                },
                21,
                true,
                self.ink,
            );
            for (i, t) in description.iter().enumerate() {
                self.center(y + i as i32 * 21, t, 13, false, self.muted);
            }
        }
        self.rows(246 + (description.len() as i32 - 1) * 21, &rows, draw) - 60
    }

    fn body(&self, win: &Window, draw: bool) -> i32 {
        match &win.view {
            View::Invite(p) => self.invite(p, draw),
            View::Bar(..) => 0,
            View::Permissions(s, _) => {
                let count = permissions(s).count() as i32;
                if draw {
                    self.text(
                        27,
                        96,
                        self.l.width - 54,
                        "本次共享权限",
                        21,
                        true,
                        self.ink,
                        DT_LEFT,
                    );
                    self.text(
                        27,
                        126,
                        self.l.width - 54,
                        "停止共享后，如需再次开启，请重新邀请。",
                        13,
                        false,
                        self.muted,
                        DT_LEFT,
                    );
                    if count > 0 {
                        for (row, (id, key, name)) in permissions(s).enumerate() {
                            let y = 167 + 85 * row as i32;
                            let status = if matches!(id, STOP_TEXT | STOP_FILES)
                                || s.active_media.iter().any(|e| e == key)
                            {
                                "本次协助已开启"
                            } else {
                                "已授权，尚未开启"
                            };
                            self.text(27, y, self.l.width - 137, name, 14, true, self.ink, DT_LEFT);
                            self.text(
                                27,
                                y + 20,
                                self.l.width - 137,
                                status,
                                12,
                                false,
                                self.muted,
                                DT_LEFT,
                            );
                            self.path(27, y + 45, &[(0, 0), (self.l.width - 54, 0)], self.line, 1);
                        }
                    } else {
                        self.text(
                            27,
                            168,
                            self.l.width - 54,
                            "本次协助未开启附加权限",
                            14,
                            true,
                            self.ink,
                            DT_LEFT,
                        );
                        self.text(
                            27,
                            191,
                            self.l.width - 54,
                            &s.screen_label,
                            12,
                            false,
                            self.muted,
                            DT_LEFT,
                        );
                        self.path(27, 214, &[(0, 0), (self.l.width - 54, 0)], self.line, 1);
                    }
                }
                155 + 85 * (count - 1).max(0)
            }
            View::Idle(s, _) => {
                let mid = self.l.width / 2;
                let seconds = win.seconds.get();
                let lines = self.wrap(
                    &format!("双方已 5 分钟没有操作，{seconds} 秒内未确认将自动结束。"),
                    self.l.width - 40,
                    13,
                    false,
                );
                if draw {
                    self.rounded(mid - 30, 85, 60, 60, 30, self.warm, self.warm);
                    for r in [12, 11] {
                        self.rounded(
                            mid - r,
                            115 - r,
                            r * 2 + 1,
                            r * 2 + 1,
                            r + 1,
                            self.warm,
                            self.orange,
                        );
                    }
                    self.path(mid, 109, &[(0, 0), (0, 6), (5, 9)], self.orange, 2);
                    self.center(180, "还需要继续协助吗？", 21, true, self.ink);
                    if lines.len() == 1 {
                        self.text(
                            0,
                            211,
                            mid - 8,
                            "双方已 5 分钟没有操作，",
                            13,
                            false,
                            self.muted,
                            DT_RIGHT,
                        );
                        self.text(
                            mid - 9,
                            211,
                            18,
                            &seconds.to_string(),
                            13,
                            true,
                            self.orange,
                            DT_CENTER,
                        );
                        self.text(
                            mid + 11,
                            211,
                            mid - 11,
                            "秒内未确认将自动结束。",
                            13,
                            false,
                            self.muted,
                            DT_LEFT,
                        );
                    } else {
                        for (i, t) in lines.iter().enumerate() {
                            self.center(211 + i as i32 * 21, t, 13, false, self.muted);
                        }
                    }
                }
                self.rows(
                    241 + 21 * (lines.len() as i32 - 1),
                    &[
                        ("协助人", &s.admin_display_name),
                        (
                            "当前权限",
                            if win.control() {
                                "查看和操作"
                            } else {
                                "仅查看"
                            },
                        ),
                    ],
                    draw,
                ) - 60
            }
            View::Result(f) => self.feedback(f, draw),
        }
    }
}

pub(super) fn body_height(win: &Window, l: Layout) -> i32 {
    unsafe {
        let dc = GetDC(Some(win.hwnd));
        let n = Canvas::new(dc, l, win.dark).body(win, false);
        ReleaseDC(Some(win.hwnd), dc);
        n
    }
}

pub(super) fn draw(win: &Window, dc: HDC) {
    let l = win.layout.get();
    let c = Canvas::new(dc, l, win.dark);
    if matches!(win.view, View::Bar(..)) {
        c.bar(win);
        return;
    }
    let (w, h) = (l.width, l.height);
    c.rounded(0, 0, w, h, 17, c.bg, c.line);
    c.header();
    unsafe {
        let saved = SaveDC(dc);
        let bottom = h - l.footer;
        let _ = IntersectClipRect(dc, 1, l.px(60), l.px(w) - 1, l.px(bottom));
        let _ = SetViewportOrgEx(dc, 0, -l.px(l.scroll), None);
        c.body(win, true);
        let _ = RestoreDC(dc, saved);
        let overflow = l.overflow();
        if overflow > 0 {
            let track = bottom - 64;
            let thumb = (track * track / l.body).max(12);
            c.rounded(
                w - 8,
                62 + (track - thumb) * l.scroll / overflow,
                4,
                thumb,
                2,
                c.muted,
                c.muted,
            );
        }
    }
    if matches!(win.view, View::Invite(_)) {
        c.countdown(win.seconds.get());
    }
}

pub(super) unsafe fn draw_button(win: &Window, item: &DRAWITEMSTRUCT) {
    let id = item.CtlID as i32;
    let Some((_, label, _, _, w, h)) = win.buttons().into_iter().find(|b| b.0 == id) else {
        return;
    };
    let c = Canvas::new(item.hDC, win.layout.get(), win.dark);
    let (fill, edge, ink) = match id {
        PRIMARY => (TEAL, TEAL, WHITE),
        CLOSE => (c.bg, c.bg, c.muted),
        END => (0xc83b41, 0xd95a60, WHITE),
        REVOKE | ACCESS => (0x294952, 0x668089, WHITE),
        _ => (c.bg, c.line, c.ink),
    };
    let background = if matches!(win.view, View::Bar(..)) {
        BAR
    } else {
        c.bg
    };
    let brush = CreateSolidBrush(color(background));
    FillRect(c.dc, &item.rcItem, brush);
    let _ = DeleteObject(brush.into());
    let down = item.itemState.0 & ODS_SELECTED.0 != 0;
    c.rounded(0, 0, w, h, 8, if down { edge } else { fill }, edge);
    if id == CLOSE {
        c.path(13, 13, &[(0, 0), (10, 10)], ink, 1);
        c.path(13, 13, &[(0, 10), (10, 0)], ink, 1);
    } else {
        let offset = match id {
            ACCESS => {
                c.shield(14, 11, ink);
                18
            }
            END => {
                c.rounded(16, 13, 9, 9, 1, fill, ink);
                16
            }
            REVOKE => {
                c.path(
                    13,
                    10,
                    &[
                        (0, 6),
                        (5, 12),
                        (9, 12),
                        (12, 9),
                        (12, 4),
                        (9, 4),
                        (8, 0),
                        (6, 1),
                        (6, 7),
                        (3, 4),
                        (0, 6),
                    ],
                    ink,
                    1,
                );
                18
            }
            _ => 0,
        };
        c.text(
            offset,
            h / 2 + down as i32,
            w - offset,
            label,
            if w > 110 { 15 } else { 13 },
            true,
            ink,
            DT_CENTER,
        );
    }
    if item.itemState.0 & ODS_FOCUS.0 != 0 && !down {
        let _ = DrawFocusRect(c.dc, &c.rect(4, 4, w - 8, h - 8));
    }
}
