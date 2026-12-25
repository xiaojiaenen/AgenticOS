//! Codex-style UI: single customizable sidebar, minimal center, one composer.
//! State lives in `state`; tool execution and policy are driven by `agenticos-core`.
use crate::{
    ACCENT, ACTION, BORDER, BORDER_STRONG, DANGER, Dialog, HOVER, INK, MUTED, SELECTED,
    SIDE, SOFT_BG, SUCCESS, TEXT2, WARNING, Workbench,
    state::{ApprovalPolicy, Format, Item, ItemKind, RunMode, ThreadStatus},
};
use gpui_kit::assets::IconName;
use gpui_kit::component::Sizable as _;
use gpui_kit::component::Icon;
use gpui_kit::component::input::Textarea;
use gpui_kit::prelude::FluentBuilder as _;
use gpui_kit::*;

pub fn v() -> Div {
    div().flex().flex_col()
}
pub fn h() -> Div {
    div().flex().flex_row().items_center()
}
pub(crate) fn semibold() -> FontWeight {
    FontWeight::SEMIBOLD
}

pub(crate) fn icon(name: IconName, size: f32, color: u32) -> Icon {
    Icon::new(name).with_size(px(size)).text_color(rgb(color))
}

/// Official AgenticOS mascot, shared with the web app (`frontend/public/favicon.svg`).
pub(crate) fn brand_mark(size: f32) -> Div {
    use std::sync::Arc;
    const LOGO: &[u8] = include_bytes!("../assets/brand_mark.png");
    let source = ImageSource::Image(Arc::new(Image::from_bytes(ImageFormat::Png, LOGO.to_vec())));
    div()
        .w(px(size))
        .h(px(size))
        .flex_shrink_0()
        .child(img(source).w(px(size)).h(px(size)))
}

pub(crate) fn icon_btn(
    id: impl Into<ElementId>,
    glyph: IconName,
    cx: &mut Context<Workbench>,
    listener: impl Fn(&mut Workbench, &gpui_kit::ClickEvent, &mut Window, &mut Context<Workbench>) + 'static,
) -> Stateful<Div> {
    icon_btn_color(id, glyph, 15., TEXT2, cx, listener)
}

pub(crate) fn icon_btn_color(
    id: impl Into<ElementId>,
    glyph: IconName,
    size: f32,
    color: u32,
    cx: &mut Context<Workbench>,
    listener: impl Fn(&mut Workbench, &gpui_kit::ClickEvent, &mut Window, &mut Context<Workbench>) + 'static,
) -> Stateful<Div> {
    div()
        .id(id)
        .w(px(28.))
        .h(px(28.))
        .rounded(px(7.))
        .cursor_pointer()
        .flex()
        .items_center()
        .justify_center()
        .flex_shrink_0()
        .hover(|s| s.bg(rgb(HOVER)))
        .on_click(cx.listener(listener))
        .child(icon(glyph, size, color))
}

pub(crate) fn btn_primary(
    id: impl Into<ElementId>,
    label: impl Into<SharedString>,
    glyph: Option<IconName>,
    cx: &mut Context<Workbench>,
    listener: impl Fn(&mut Workbench, &gpui_kit::ClickEvent, &mut Window, &mut Context<Workbench>) + 'static,
) -> Stateful<Div> {
    let mut b = div()
        .id(id)
        .h(px(34.))
        .px(px(14.))
        .rounded(px(9.))
        .bg(rgb(ACTION))
        .text_color(rgb(0xffffff))
        .font_weight(FontWeight::MEDIUM)
        .text_size(px(12.))
        .flex()
        .items_center()
        .justify_center()
        .gap_2()
        .cursor_pointer()
        .hover(|s| s.bg(rgb(0x2e2e34)))
        .on_click(cx.listener(listener));
    if let Some(g) = glyph {
        b = b.child(icon(g, 14., 0xffffff));
    }
    b.child(label.into())
}

pub(crate) fn btn_secondary(
    id: impl Into<ElementId>,
    label: impl Into<SharedString>,
    glyph: Option<IconName>,
    cx: &mut Context<Workbench>,
    listener: impl Fn(&mut Workbench, &gpui_kit::ClickEvent, &mut Window, &mut Context<Workbench>) + 'static,
) -> Stateful<Div> {
    let mut b = div()
        .id(id)
        .h(px(34.))
        .px(px(13.))
        .rounded(px(9.))
        .bg(rgb(0xffffff))
        .border_1()
        .border_color(rgb(BORDER))
        .text_color(rgb(INK))
        .font_weight(FontWeight::MEDIUM)
        .text_size(px(12.))
        .flex()
        .items_center()
        .justify_center()
        .gap_2()
        .cursor_pointer()
        .hover(|s| s.bg(rgb(SIDE)).border_color(rgb(BORDER_STRONG)))
        .on_click(cx.listener(listener));
    if let Some(g) = glyph {
        b = b.child(icon(g, 13., TEXT2));
    }
    b.child(label.into())
}

pub(crate) fn btn_ghost(
    id: impl Into<ElementId>,
    label: impl Into<SharedString>,
    glyph: Option<IconName>,
    cx: &mut Context<Workbench>,
    listener: impl Fn(&mut Workbench, &gpui_kit::ClickEvent, &mut Window, &mut Context<Workbench>) + 'static,
) -> Stateful<Div> {
    let mut b = div()
        .id(id)
        .h(px(30.))
        .px(px(9.))
        .rounded(px(7.))
        .text_color(rgb(TEXT2))
        .font_weight(FontWeight::MEDIUM)
        .text_size(px(11.))
        .flex()
        .items_center()
        .justify_center()
        .gap_1p5()
        .cursor_pointer()
        .hover(|s| s.bg(rgb(HOVER)).text_color(rgb(INK)))
        .on_click(cx.listener(listener));
    if let Some(g) = glyph {
        b = b.child(icon(g, 13., MUTED));
    }
    b.child(label.into())
}

pub(crate) fn tag(label: impl Into<SharedString>, bg: u32, fg: u32) -> Div {
    div()
        .px(px(6.))
        .py(px(1.))
        .rounded(px(4.))
        .bg(rgb(bg))
        .text_color(rgb(fg))
        .text_size(px(10.))
        .font_weight(FontWeight::MEDIUM)
        .flex_shrink_0()
        .child(label.into())
}

pub(crate) fn format_style(format: Format) -> (u32, u32, &'static str) {
    match format {
        Format::Ppt => (0xfff7ed, 0xea580c, "PPT"),
        Format::Word => (0xeff6ff, 0x2563eb, "DOC"),
        Format::Sheet => (0xf0fdf4, 0x16a34a, "XLS"),
    }
}

fn next_policy(current: ApprovalPolicy) -> ApprovalPolicy {
    match current {
        ApprovalPolicy::Ask => ApprovalPolicy::Auto,
        ApprovalPolicy::Auto => ApprovalPolicy::Full,
        ApprovalPolicy::Full => ApprovalPolicy::Ask,
    }
}

fn next_workspace(state: &crate::state::AppState) -> Option<usize> {
    let count = state.workspaces.len() + 1;
    match state.composer.workspace {
        None => Some(0),
        Some(i) if i + 1 < count => Some(i + 1),
        Some(_) => None,
    }
}

fn policy_style(policy: ApprovalPolicy) -> (IconName, u32, u32, u32) {
    // (icon, pill bg, text/icon color, hover bg)
    match policy {
        ApprovalPolicy::Ask => (IconName::ShieldCheck, 0xf3f3f0, 0x3f3f46, 0xe8e7e2),
        ApprovalPolicy::Auto => (IconName::Zap, 0xeff6ff, 0x1d4ed8, 0xdbeafe),
        ApprovalPolicy::Full => (IconName::ShieldAlert, 0xfffbeb, 0xb45309, 0xfef3c7),
    }
}

fn mode_icon(mode: RunMode) -> IconName {
    match mode {
        RunMode::Local => IconName::Laptop,
        RunMode::Worktree => IconName::GitBranch,
        RunMode::Cloud => IconName::Cloud,
    }
}

impl Render for Workbench {
    fn render(&mut self, _window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let mut root = div()
            .size_full()
            .relative()
            .flex()
            .flex_col()
            .bg(rgb(0xffffff))
            .text_color(rgb(INK))
            .font_family("Segoe UI Variable")
            .text_size(px(13.))
            .track_focus(&self.focus)
            .key_context("Workbench")
            .on_action(cx.listener(|_this, _: &crate::Quit, _, cx| cx.quit()))
            .on_action(cx.listener(|this, _: &crate::NewTask, w, cx| {
                if this.authenticated() {
                    this.home(w, cx);
                }
            }))
            .on_action(cx.listener(|this, _: &crate::StopTask, w, cx| this.stop(w, cx)))
            .on_action(cx.listener(|this, _: &crate::ToggleLibrary, w, cx| this.open_library(w, cx)))
            .on_action(cx.listener(|this, _: &crate::OpenSettings, _, cx| {
                if this.authenticated() {
                    this.dialog = Some(Dialog::Settings);
                    cx.notify();
                }
            }))
            .on_action(cx.listener(|this, _: &crate::OpenHelp, _, cx| {
                this.dialog = Some(Dialog::Help);
                cx.notify();
            }))
            .on_action(cx.listener(|this, _: &crate::ToggleSidebar, _, cx| {
                this.sidebar = !this.sidebar;
                cx.notify();
            }))
            .on_action(cx.listener(|this, _: &crate::TogglePolicy, _, cx| {
                this.state.composer.policy = next_policy(this.state.composer.policy);
                this.persist_prefs();
                cx.notify();
            }))
            .on_action(cx.listener(|this, _: &crate::ToggleModel, w, cx| {
                this.set_notice("主模型由服务端统一配置，客户端自动同步", w, cx);
            }))
            .on_action(cx.listener(|this, _: &crate::ToggleWorkspace, _, cx| {
                this.state.composer.workspace = next_workspace(&this.state);
                this.persist_prefs();
                cx.notify();
            }))
            .on_action(cx.listener(|this, _: &crate::ToggleReview, _, cx| {
                this.state.review_open = !this.state.review_open;
                cx.notify();
            }))
            .on_action(cx.listener(|this, _: &crate::CloseDialog, w, cx| {
                if !this.authenticated() {
                    return;
                }
                if this.dialog.take().is_some() {
                    cx.notify();
                } else {
                    this.home(w, cx);
                }
            }));

        root = root.child(self.titlebar(cx));

        let logged_in = self.authenticated();
        if logged_in {
            root = root.child(
                h()
                    .flex_1()
                    .min_h_0()
                    .items_stretch()
                    .when(self.sidebar, |d| d.child(self.sidebar(cx)))
                    .child(self.content(cx)),
            );
        } else {
            root = root.child(self.login_gate(cx));
        }
        if !self.state.notice.is_empty() {
            root = root.child(
                div()
                    .absolute()
                    .bottom(px(22.))
                    .left(px(0.))
                    .right(px(0.))
                    .flex()
                    .justify_center()
                    .child(
                        div()
                            .flex()
                            .items_center()
                            .gap_2()
                            .bg(rgb(0x27272a))
                            .text_color(rgb(0xffffff))
                            .text_size(px(12.))
                            .rounded_full()
                            .px(px(14.))
                            .py(px(8.))
                            .shadow_lg()
                            .child(icon(IconName::Info, 13., 0xa1a1aa))
                            .child(self.state.notice.clone()),
                    ),
            );
        }
        if logged_in {
            if let Some(dialog) = self.dialog.clone() {
                root = root.child(self.overlay(dialog, cx));
            }
        }
        root
    }
}

impl Workbench {
    fn titlebar(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let logged_in = self.authenticated();
        let mut left = h().h_full().gap_2().pl(px(10.));
        if logged_in {
            left = left.child(icon_btn(
                "toggle-sidebar",
                if self.sidebar {
                    IconName::PanelLeftClose
                } else {
                    IconName::PanelLeftOpen
                },
                cx,
                |this, _, _, cx| {
                    this.sidebar = !this.sidebar;
                    cx.notify();
                },
            ));
        }
        left = left.child(
            h()
                .h_full()
                .gap_2()
                .pr_2()
                .window_control_area(WindowControlArea::Drag)
                .child(brand_mark(20.))
                .child(
                    div()
                        .text_size(px(12.))
                        .font_weight(semibold())
                        .text_color(rgb(INK))
                        .child("AgenticOS"),
                ),
        );

        let mut center = div()
            .flex_1()
            .h_full()
            .min_w_0()
            .window_control_area(WindowControlArea::Drag)
            .flex()
            .items_center()
            .justify_center()
            .text_size(px(11.))
            .text_color(rgb(MUTED));
        if logged_in {
            let crumb = if self.plugins_page {
                "插件与技能".to_string()
            } else if self.state.library_page {
                "成果与最近".to_string()
            } else if let Some(t) = self.state.current_thread() {
                t.title.clone()
            } else {
                String::new()
            };
            center = center.child(div().overflow_hidden().whitespace_nowrap().text_ellipsis().child(crumb));
        }

        let mut right = h().h_full().gap_1().pr_1();
        if logged_in {
            let model = self.state.composer.model.clone();
            right = right.child(
                div()
                    .id("titlebar-model")
                    .h(px(24.))
                    .mr_2()
                    .px(px(9.))
                    .rounded_full()
                    .bg(rgb(0xffffff))
                    .border_1()
                    .border_color(rgb(BORDER))
                    .flex()
                    .items_center()
                    .gap_1p5()
                    .cursor_pointer()
                    .text_size(px(11.))
                    .text_color(rgb(TEXT2))
                    .hover(|s| s.border_color(rgb(BORDER_STRONG)))
                    .on_click(cx.listener(|this, _, w, cx| {
                        this.set_notice("主模型由服务端统一配置，客户端自动同步", w, cx);
                    }))
                    .child(div().w(px(6.)).h(px(6.)).rounded_full().bg(rgb(SUCCESS)))
                    .child(div().max_w(px(160.)).overflow_hidden().whitespace_nowrap().text_ellipsis().child(model)),
            );
        }
        right = right
            .child(
                div()
                    .id("win-min")
                    .w(px(40.))
                    .h(px(28.))
                    .rounded(px(5.))
                    .flex()
                    .items_center()
                    .justify_center()
                    .cursor_pointer()
                    .hover(|s| s.bg(rgb(HOVER)))
                    .window_control_area(WindowControlArea::Min)
                    .child(icon(IconName::Minus, 14., TEXT2)),
            )
            .child(
                div()
                    .id("win-max")
                    .w(px(40.))
                    .h(px(28.))
                    .rounded(px(5.))
                    .flex()
                    .items_center()
                    .justify_center()
                    .cursor_pointer()
                    .hover(|s| s.bg(rgb(HOVER)))
                    .window_control_area(WindowControlArea::Max)
                    .child(icon(IconName::Square, 11., TEXT2)),
            )
            .child(
                div()
                    .id("win-close")
                    .w(px(40.))
                    .h(px(28.))
                    .rounded(px(5.))
                    .flex()
                    .items_center()
                    .justify_center()
                    .cursor_pointer()
                    .hover(|s| s.bg(rgb(0xfee2e2)))
                    .window_control_area(WindowControlArea::Close)
                    .child(icon(IconName::X, 14., TEXT2)),
            );

        h()
            .h(px(38.))
            .flex_shrink_0()
            .justify_between()
            .bg(rgb(SIDE))
            .border_b_1()
            .border_color(rgb(BORDER))
            .child(left)
            .child(center)
            .child(right)
    }

    fn nav_row(
        &self,
        id: &'static str,
        glyph: IconName,
        label: &'static str,
        trailing: Option<&'static str>,
        active: bool,
        cx: &mut Context<Self>,
        listener: impl Fn(&mut Workbench, &gpui_kit::ClickEvent, &mut Window, &mut Context<Self>) + 'static,
    ) -> Stateful<Div> {
        let fg = if active { INK } else { 0x3f3f46 };
        let ig = if active { INK } else { 0x71717a };
        let mut row = div()
            .id(id)
            .h(px(31.))
            .px(px(9.))
            .rounded(px(8.))
            .cursor_pointer()
            .flex()
            .items_center()
            .gap(px(9.))
            .bg(rgb(if active { SELECTED } else { SIDE }))
            .hover(|s| s.bg(rgb(HOVER)))
            .on_click(cx.listener(listener))
            .child(icon(glyph, 15., ig))
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .text_size(px(12.5))
                    .font_weight(if active { FontWeight::MEDIUM } else { FontWeight::NORMAL })
                    .text_color(rgb(fg))
                    .overflow_hidden()
                    .whitespace_nowrap()
                    .text_ellipsis()
                    .child(label),
            );
        if let Some(t) = trailing {
            row = row.child(div().text_size(px(10.)).text_color(rgb(MUTED)).child(t));
        }
        row
    }

    fn sidebar(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let workspaces = self.state.workspaces.clone();
        let mut column = v()
            .w(px(248.))
            .flex_shrink_0()
            .min_h_0()
            .bg(rgb(SIDE))
            .border_r_1()
            .border_color(rgb(BORDER))
            .px(px(8.))
            .pt(px(10.))
            .pb(px(8.));

        let mut top = v().gap_1().flex_shrink_0().child(self.nav_row(
            "nav-new",
            IconName::SquarePen,
            "新对话",
            Some("Ctrl N"),
            self.state.active.is_none() && !self.plugins_page && !self.state.library_page,
            cx,
            |this, _, w, cx| this.home(w, cx),
        ));

        // Search input pill
        top = top.child(
            h()
                .h(px(31.))
                .mx(px(2.))
                .my(px(3.))
                .px(px(8.))
                .rounded(px(8.))
                .bg(rgb(0xffffff))
                .border_1()
                .border_color(rgb(BORDER))
                .gap_2()
                .child(icon(IconName::Search, 13., MUTED))
                .child(
                    div()
                        .flex_1()
                        .min_w_0()
                        .text_size(px(12.))
                        .child(Textarea::new(&self.search).small().bordered(false).appearance(false).aria_label("搜索对话")),
                ),
        );

        top = top
            .child(self.nav_row(
                "nav-plugins",
                IconName::Blocks,
                "插件与技能",
                None,
                self.plugins_page,
                cx,
                |this, _, w, cx| this.open_plugins(w, cx),
            ))
            .child(self.nav_row(
                "nav-library",
                IconName::Layers,
                "成果与最近",
                None,
                self.state.library_page && !self.plugins_page,
                cx,
                |this, _, w, cx| this.open_library(w, cx),
            ))
            .child(self.nav_row(
                "nav-automations",
                IconName::Clock,
                "自动化",
                Some("即将上线"),
                false,
                cx,
                |this, _, w, cx| this.set_notice("定时任务在服务端管理，本版未接入", w, cx),
            ));
        column = column.child(top);

        // Scrollable middle: projects + threads
        let mut mid = v().flex_1().min_h_0().gap_0p5().id("sidebar-scroll").overflow_y_scroll();
        mid = mid.child(
            h()
                .justify_between()
                .pl(px(9.))
                .pr(px(4.))
                .pt(px(16.))
                .pb(px(5.))
                .child(div().text_size(px(11.)).font_weight(semibold()).text_color(rgb(MUTED)).child("项目"))
                .child(icon_btn("workspace-add", IconName::Plus, cx, |this, _, _, cx| {
                    let idx = this.state.workspaces.len() + 1;
                    let path = this.workspace.clone();
                    this.state.add_workspace(format!("工作区 {idx}"), path);
                    this.persist_store();
                    cx.notify();
                })),
        );

        for (wi, workspace) in workspaces.iter().enumerate() {
            let picked = self.state.composer.workspace == Some(wi);
            let title = workspace.name.clone();
            let collapsed = workspace.collapsed;
            let ws_row = div()
                .id(format!("workspace-{wi}"))
                .h(px(30.))
                .px(px(8.))
                .rounded(px(7.))
                .cursor_pointer()
                .flex()
                .items_center()
                .gap_1p5()
                .bg(rgb(if picked { HOVER } else { SIDE }))
                .hover(|s| s.bg(rgb(HOVER)))
                .on_click(cx.listener(move |this, _, _, cx| {
                    this.state.composer.workspace = Some(wi);
                    this.persist_prefs();
                    cx.notify();
                }))
                .child(
                    div()
                        .id(format!("workspace-toggle-{wi}"))
                        .w(px(18.))
                        .h(px(18.))
                        .flex()
                        .items_center()
                        .justify_center()
                        .rounded(px(4.))
                        .hover(|s| s.bg(rgb(SELECTED)))
                        .on_click(cx.listener(move |this, _, _, cx| {
                            cx.stop_propagation();
                            this.state.toggle_workspace(wi);
                            this.persist_store();
                            cx.notify();
                        }))
                        .child(icon(
                            if collapsed { IconName::ChevronRight } else { IconName::ChevronDown },
                            12.,
                            MUTED,
                        )),
                )
                .child(icon(if collapsed { IconName::Folder } else { IconName::FolderOpen }, 14., if picked { TEXT2 } else { MUTED }))
                .child(
                    div()
                        .flex_1()
                        .min_w_0()
                        .text_size(px(12.))
                        .text_color(rgb(if picked { INK } else { TEXT2 }))
                        .overflow_hidden()
                        .whitespace_nowrap()
                        .text_ellipsis()
                        .child(title),
                );
            mid = mid.child(ws_row);
            if !collapsed {
                let list = self.state.threads_in(wi);
                if list.is_empty() {
                    mid = mid.child(
                        div()
                            .pl(px(34.))
                            .py_1()
                            .text_size(px(11.))
                            .text_color(rgb(MUTED))
                            .child("暂无对话"),
                    );
                }
                for index in list {
                    let thread = &self.state.threads[index];
                    mid = mid.child(self.thread_row(index, thread.title.clone(), thread.status, true, cx));
                }
            }
        }

        let ungrouped = self.state.ungrouped_threads();
        mid = mid.child(
            h()
                .justify_between()
                .pl(px(9.))
                .pr(px(9.))
                .pt(px(16.))
                .pb(px(5.))
                .child(div().text_size(px(11.)).font_weight(semibold()).text_color(rgb(MUTED)).child("对话"))
                .child(div().text_size(px(10.)).text_color(rgb(MUTED)).child(format!("{}", ungrouped.len()))),
        );
        if ungrouped.is_empty() {
            mid = mid.child(
                div()
                    .px(px(9.))
                    .py_2()
                    .text_size(px(11.))
                    .text_color(rgb(MUTED))
                    .child(if self.state.query.trim().is_empty() {
                        "还没有对话，从首页发起第一个任务"
                    } else {
                        "没有匹配的对话"
                    }),
            );
        }
        for index in ungrouped {
            let thread = &self.state.threads[index];
            mid = mid.child(self.thread_row(index, thread.title.clone(), thread.status, false, cx));
        }
        column = column.child(mid);

        // User footer card
        let initial = self
            .user_name
            .chars()
            .next()
            .or_else(|| self.user_email.chars().next())
            .unwrap_or('A')
            .to_uppercase()
            .collect::<String>();
        let display = if self.user_name.is_empty() { "AgenticOS 账号" } else { &self.user_name };
        column.child(
            div()
                .flex_shrink_0()
                .pt_2()
                .border_t_1()
                .border_color(rgb(BORDER))
                .child(
                    div()
                        .id("nav-account")
                        .px_2()
                        .py_2()
                        .rounded(px(10.))
                        .cursor_pointer()
                        .flex()
                        .items_center()
                        .gap_2()
                        .hover(|s| s.bg(rgb(HOVER)))
                        .on_click(cx.listener(|this, _, _, cx| {
                            this.dialog = Some(Dialog::Settings);
                            cx.notify();
                        }))
                        .child(
                            div()
                                .w(px(28.))
                                .h(px(28.))
                                .rounded_full()
                                .bg(rgb(ACTION))
                                .text_color(rgb(0xffffff))
                                .flex()
                                .items_center()
                                .justify_center()
                                .text_size(px(12.))
                                .font_weight(semibold())
                                .flex_shrink_0()
                                .child(initial),
                        )
                        .child(
                            v()
                                .flex_1()
                                .min_w_0()
                                .gap_0p5()
                                .child(
                                    div()
                                        .text_size(px(12.))
                                        .font_weight(FontWeight::MEDIUM)
                                        .text_color(rgb(INK))
                                        .overflow_hidden()
                                        .whitespace_nowrap()
                                        .text_ellipsis()
                                        .child(display.to_string()),
                                )
                                .child(
                                    h()
                                        .gap_1p5()
                                        .child(div().w(px(5.)).h(px(5.)).rounded_full().bg(rgb(SUCCESS)))
                                        .child(div().text_size(px(10.)).text_color(rgb(MUTED)).child("已连接云端控制面")),
                                ),
                        )
                        .child(icon(IconName::Settings, 15., MUTED)),
                ),
        )
    }

    fn thread_row(
        &self,
        index: usize,
        title: String,
        status: ThreadStatus,
        indent: bool,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let picked = self.state.active == Some(index);
        let (dot_color, show_dot) = match status {
            ThreadStatus::Running => (ACCENT, true),
            ThreadStatus::WaitingApproval => (0xd97706, true),
            ThreadStatus::Error => (DANGER, true),
            _ => (MUTED, false),
        };
        let mut row = div()
            .id(format!("thread-row-{index}"))
            .h(px(29.))
            .flex_shrink_0()
            .flex()
            .items_center()
            .gap_2()
            .pl(px(if indent { 26. } else { 10. }))
            .pr(px(8.))
            .rounded(px(7.))
            .cursor_pointer()
            .bg(rgb(if picked { SELECTED } else { SIDE }))
            .hover(|s| s.bg(rgb(HOVER)))
            .on_click(cx.listener(move |this, _, w, cx| this.select(index, w, cx)));

        if show_dot {
            row = row.child(div().w(px(12.)).flex().items_center().justify_center().child(
                div().w(px(6.)).h(px(6.)).rounded_full().bg(rgb(dot_color)),
            ));
        } else {
            row = row.child(
                div()
                    .w(px(12.))
                    .flex()
                    .items_center()
                    .justify_center()
                    .child(icon(IconName::MessageSquare, 11.5, if picked { TEXT2 } else { MUTED })),
            );
        }
        row.child(
            div()
                .flex_1()
                .min_w_0()
                .overflow_hidden()
                .whitespace_nowrap()
                .text_ellipsis()
                .text_size(px(12.))
                .text_color(rgb(if picked { INK } else { 0x3f3f46 }))
                .child(title),
        )
    }

    fn content(&mut self, cx: &mut Context<Self>) -> impl IntoElement {
        if self.plugins_page {
            return div().flex_1().min_w_0().min_h_0().child(self.plugins_view(cx));
        }
        if self.state.library_page {
            return div().flex_1().min_w_0().min_h_0().child(self.library_view(cx));
        }
        if let Some(index) = self.state.active {
            return div().flex_1().min_w_0().min_h_0().child(self.thread(index, cx));
        }
        div()
            .flex_1()
            .min_w_0()
            .min_h_0()
            .bg(rgb(0xffffff))
            .child(
                div()
                    .id("home-scroll")
                    .size_full()
                    .overflow_y_scroll()
                    .flex()
                    .justify_center()
                    .px_6()
                    .child(
                        v()
                            .w_full()
                            .max_w(px(680.))
                            .pt(px(64.))
                            .pb(px(32.))
                            .child(
                                div()
                                    .flex()
                                    .justify_center()
                                    .mb_4()
                                    .child(
                                        div()
                                            .w(px(44.))
                                            .h(px(44.))
                                            .rounded(px(13.))
                                            .bg(rgb(SIDE))
                                            .border_1()
                                            .border_color(rgb(BORDER))
                                            .flex()
                                            .items_center()
                                            .justify_center()
                                            .child(icon(IconName::Sparkles, 22., INK)),
                                    ),
                            )
                            .child(
                                div()
                                    .text_center()
                                    .text_size(px(26.))
                                    .font_weight(semibold())
                                    .text_color(rgb(INK))
                                    .mb_2()
                                    .child("我们该做什么？"),
                            )
                            .child(
                                div()
                                    .text_center()
                                    .text_size(px(12.5))
                                    .text_color(rgb(MUTED))
                                    .mb_7()
                                    .child("在本机运行 Agent，随时调用云端授权的工具、Skill 与 MCP"),
                            )
                            .child(self.composer(true, cx))
                            .child(self.suggestions(cx))
                            .child(
                                h()
                                    .mt_6()
                                    .justify_center()
                                    .gap_1p5()
                                    .child(icon(IconName::ShieldCheck, 12., MUTED))
                                    .child(
                                        div()
                                            .text_size(px(11.))
                                            .text_color(rgb(MUTED))
                                            .child("本机 Agent 运行 · 服务端在线鉴权 · 工作区隔离"),
                                    ),
                            ),
                    ),
            )
    }

    fn suggestions(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let items = [
            ("代码与构建", "编写图像标注工具，并给出实现方案。", IconName::Code, 0xeff6ff, 0x2563eb),
            ("创意与游戏", "制作一个浏览器小游戏，保存到 outputs/。", IconName::Gamepad2, 0xf5f3ff, 0x7c3aed),
            ("办公与邮件", "总结未读邮件并起草回复。", IconName::Mail, 0xf0fdf4, 0x16a34a),
        ];
        h().mt_7().items_stretch().gap_3().children(items.into_iter().enumerate().map(
            |(i, (title, prompt, glyph, bg, fg))| {
                div()
                    .id(format!("suggestion-{i}"))
                    .flex_1()
                    .min_w_0()
                    .p_3()
                    .rounded(px(12.))
                    .bg(rgb(0xffffff))
                    .border_1()
                    .border_color(rgb(BORDER))
                    .cursor_pointer()
                    .hover(|s| s.bg(rgb(SOFT_BG)).border_color(rgb(BORDER_STRONG)))
                    .on_click(cx.listener(move |this, _, w, cx| {
                        this.draft.update(cx, |s, cx| s.set_value(prompt, w, cx));
                        let f = this.draft.focus_handle(cx);
                        w.focus(&f, cx);
                    }))
                    .child(v().gap_2().child(
                        div()
                            .w(px(28.))
                            .h(px(28.))
                            .rounded(px(8.))
                            .bg(rgb(bg))
                            .flex()
                            .items_center()
                            .justify_center()
                            .child(icon(glyph, 15., fg)),
                    ).child(
                        div()
                            .text_size(px(12.))
                            .font_weight(FontWeight::MEDIUM)
                            .text_color(rgb(INK))
                            .child(title),
                    ).child(
                        div()
                            .text_size(px(11.))
                            .text_color(rgb(MUTED))
                            .whitespace_normal()
                            .child(prompt),
                    ))
            },
        ))
    }

    fn composer(&mut self, home: bool, cx: &mut Context<Self>) -> impl IntoElement {
        let policy = self.state.composer.policy;
        let model = self.state.composer.model.clone();
        let workspace = self
            .state
            .composer
            .workspace
            .and_then(|i| self.state.workspaces.get(i))
            .map(|w| w.name.clone())
            .unwrap_or_else(|| "无项目对话".into());
        let mode = self.state.composer.mode;
        let running = self.state.current_thread().is_some_and(|t| t.running());

        let input = if home {
            Textarea::new(&self.draft)
                .h(px(72.))
                .text_size(px(13.5))
                .bordered(false)
                .appearance(false)
                .aria_label("描述任务")
                .into_any_element()
        } else {
            Textarea::new(&self.followup)
                .h(px(42.))
                .text_size(px(13.))
                .bordered(false)
                .appearance(false)
                .aria_label("追加要求")
                .into_any_element()
        };

        let send = if running && !home {
            div()
                .id("follow-stop")
                .w(px(30.))
                .h(px(30.))
                .rounded_full()
                .bg(rgb(ACTION))
                .flex()
                .items_center()
                .justify_center()
                .cursor_pointer()
                .hover(|s| s.bg(rgb(0x2e2e34)))
                .on_click(cx.listener(|this, _, w, cx| this.stop(w, cx)))
                .child(icon(IconName::Square, 11., 0xffffff))
                .into_any_element()
        } else {
            div()
                .id(if home { "home-send" } else { "follow-send" })
                .w(px(30.))
                .h(px(30.))
                .rounded_full()
                .bg(rgb(ACTION))
                .flex()
                .items_center()
                .justify_center()
                .cursor_pointer()
                .hover(|s| s.bg(rgb(0x2e2e34)))
                .on_click(cx.listener(move |this, _, w, cx| {
                    if home {
                        let p = this.draft.read(cx).value().to_string();
                        this.begin_task(p, w, cx);
                    } else {
                        let p = this.followup.read(cx).value().to_string();
                        this.followup(p, w, cx);
                    }
                }))
                .child(icon(IconName::ArrowUp, 16., 0xffffff))
                .into_any_element()
        };

        let (pglyph, pbg, pfg, phover) = policy_style(policy);
        let policy_pill = h()
            .id(if home { "policy-home" } else { "policy-follow" })
            .h(px(26.))
            .px(px(8.))
            .rounded(px(7.))
            .bg(rgb(pbg))
            .cursor_pointer()
            .flex()
            .items_center()
            .gap_1()
            .text_size(px(11.))
            .text_color(rgb(pfg))
            .hover(move |s| s.bg(rgb(phover)))
            .on_click(cx.listener(|this, _, _, cx| {
                this.state.composer.policy = next_policy(this.state.composer.policy);
                this.persist_prefs();
                cx.notify();
            }))
            .child(icon(pglyph, 12., pfg))
            .child(policy.label())
            .child(icon(IconName::ChevronDown, 11., pfg));

        let model_pill = h()
            .id(if home { "model-home" } else { "model-follow" })
            .h(px(26.))
            .px(px(8.))
            .rounded(px(7.))
            .cursor_pointer()
            .flex()
            .items_center()
            .gap_1p5()
            .text_size(px(11.5))
            .text_color(rgb(TEXT2))
            .hover(|s| s.bg(rgb(HOVER)))
            .on_click(cx.listener(|this, _, w, cx| {
                this.set_notice("主模型由服务端统一配置，客户端自动同步", w, cx);
            }))
            .child(icon(IconName::Cpu, 12., MUTED))
            .child(div().max_w(px(130.)).overflow_hidden().whitespace_nowrap().text_ellipsis().child(model))
            .child(icon(IconName::Lock, 10., MUTED));

        div()
            .w_full()
            .rounded(px(16.))
            .bg(rgb(0xffffff))
            .border_1()
            .border_color(rgb(BORDER_STRONG))
            .shadow_sm()
            .overflow_hidden()
            .child(v().px_3().pt_3().pb_2().child(input).child(
                h()
                    .justify_between()
                    .pt_1()
                    .child(
                        h()
                            .gap_2()
                            .child(
                                div()
                                    .id(if home { "attach-home" } else { "attach-follow" })
                                    .w(px(26.))
                                    .h(px(26.))
                                    .rounded(px(7.))
                                    .flex()
                                    .items_center()
                                    .justify_center()
                                    .cursor_pointer()
                                    .hover(|s| s.bg(rgb(HOVER)))
                                    .on_click(cx.listener(|this, _, w, cx| {
                                        this.set_notice("附加本地文件在服务端接入后开放", w, cx);
                                    }))
                                    .child(icon(IconName::Plus, 16., TEXT2)),
                            )
                            .child(policy_pill),
                    )
                    .child(h().gap_2().child(model_pill).child(send)),
            ))
            .child(
                h()
                    .justify_between()
                    .px(px(10.))
                    .py(px(6.))
                    .bg(rgb(SOFT_BG))
                    .border_t_1()
                    .border_color(rgb(0xf0efeb))
                    .child(
                        div()
                            .id("workspace-pick")
                            .h(px(24.))
                            .px_2()
                            .rounded(px(6.))
                            .flex()
                            .items_center()
                            .gap_1p5()
                            .cursor_pointer()
                            .text_size(px(11.))
                            .text_color(rgb(TEXT2))
                            .hover(|s| s.bg(rgb(HOVER)))
                            .on_click(cx.listener(|this, _, _, cx| {
                                this.state.composer.workspace = next_workspace(&this.state);
                                this.persist_prefs();
                                cx.notify();
                            }))
                            .child(icon(IconName::Folder, 12., MUTED))
                            .child(div().max_w(px(200.)).overflow_hidden().whitespace_nowrap().text_ellipsis().child(workspace))
                            .child(icon(IconName::ChevronDown, 11., MUTED)),
                    )
                    .child(
                        div()
                            .id("mode-pick")
                            .h(px(24.))
                            .px_2()
                            .rounded(px(6.))
                            .flex()
                            .items_center()
                            .gap_1p5()
                            .cursor_pointer()
                            .text_size(px(11.))
                            .text_color(rgb(TEXT2))
                            .hover(|s| s.bg(rgb(HOVER)))
                            .on_click(cx.listener(|this, _, _, cx| {
                                this.state.composer.mode = match this.state.composer.mode {
                                    RunMode::Local => RunMode::Worktree,
                                    RunMode::Worktree => RunMode::Cloud,
                                    RunMode::Cloud => RunMode::Local,
                                };
                                cx.notify();
                            }))
                            .child(icon(mode_icon(mode), 12., MUTED))
                            .child(mode.label())
                            .child(icon(IconName::ChevronDown, 11., MUTED)),
                    ),
            )
    }

    fn thread(&mut self, index: usize, cx: &mut Context<Self>) -> impl IntoElement {
        let thread = self.state.threads[index].clone();
        let workspace = thread
            .workspace
            .and_then(|i| self.state.workspaces.get(i))
            .map(|w| w.name.clone())
            .unwrap_or_else(|| "无项目对话".into());
        let running = thread.running();

        let status_badge = match thread.status {
            ThreadStatus::Running => Some(tag("● 执行中", 0xeff6ff, ACCENT)),
            ThreadStatus::WaitingApproval => Some(tag("● 待审批", 0xfffbeb, WARNING)),
            ThreadStatus::Error => Some(tag("● 出错", 0xfef2f2, DANGER)),
            ThreadStatus::Done if !thread.turns.is_empty() => Some(tag("已完成", 0xf4f4f5, TEXT2)),
            _ => None,
        };

        let mut header_right = h().gap_2();
        if running {
            header_right = header_right.child(
                div()
                    .id("stop-run")
                    .h(px(30.))
                    .px(px(11.))
                    .rounded(px(8.))
                    .bg(rgb(0xfef2f2))
                    .text_color(rgb(DANGER))
                    .border_1()
                    .border_color(rgb(0xfecaca))
                    .flex()
                    .items_center()
                    .gap_1p5()
                    .cursor_pointer()
                    .text_size(px(11.))
                    .font_weight(FontWeight::MEDIUM)
                    .hover(|s| s.bg(rgb(0xfee2e2)))
                    .on_click(cx.listener(|this, _, w, cx| this.stop(w, cx)))
                    .child(icon(IconName::Square, 10., DANGER))
                    .child("停止"),
            );
        }
        let review_on = self.state.review_open && thread.deliverable().is_some();
        header_right = header_right.child(
            div()
                .id("toggle-review")
                .h(px(30.))
                .px(px(11.))
                .rounded(px(8.))
                .bg(rgb(if review_on { SELECTED } else { 0xffffff }))
                .text_color(rgb(TEXT2))
                .border_1()
                .border_color(rgb(BORDER))
                .flex()
                .items_center()
                .gap_1p5()
                .cursor_pointer()
                .text_size(px(11.))
                .hover(|s| s.bg(rgb(HOVER)))
                .on_click(cx.listener(|this, _, _, cx| {
                    this.state.review_open = !this.state.review_open;
                    cx.notify();
                }))
                .child(icon(IconName::PanelRight, 13., TEXT2))
                .child("审阅"),
        );

        let header = h()
            .h(px(50.))
            .flex_shrink_0()
            .px_5()
            .gap_3()
            .border_b_1()
            .border_color(rgb(BORDER))
            .child(
                div()
                    .max_w(px(360.))
                    .overflow_hidden()
                    .whitespace_nowrap()
                    .text_ellipsis()
                    .font_weight(semibold())
                    .text_size(px(13.))
                    .child(thread.title.clone()),
            )
            .child(
                h()
                    .px_2()
                    .py_0p5()
                    .rounded_full()
                    .bg(rgb(SIDE))
                    .border_1()
                    .border_color(rgb(BORDER))
                    .gap_1()
                    .child(icon(IconName::Folder, 11., MUTED))
                    .child(div().text_size(px(10.5)).text_color(rgb(TEXT2)).child(workspace)),
            )
            .children(status_badge)
            .child(div().flex_1())
            .child(header_right);

        let mut entries: Vec<AnyElement> = Vec::new();
        for turn in &thread.turns {
            for item in &turn.items {
                entries.push(self.item_view(item, cx));
            }
        }
        let flow = v().gap_3().pb_6().children(entries);
        let scroller = h()
            .flex_1()
            .min_h_0()
            .items_stretch()
            .child(
                div()
                    .id("activity-scroll")
                    .flex_1()
                    .min_w_0()
                    .overflow_y_scroll()
                    .flex()
                    .justify_center()
                    .px_5()
                    .child(v().w_full().max_w(px(760.)).pt_6().child(flow)),
            )
            .when(self.state.review_open && thread.deliverable().is_some(), |d| {
                d.child(self.review_panel(index, cx))
            });
        let footer = h()
            .justify_center()
            .px_5()
            .pt_2()
            .pb_4()
            .child(div().w_full().max_w(px(760.)).child(self.composer(false, cx)));
        v().flex_1().min_w_0().min_h_0().bg(rgb(0xffffff)).child(header).child(scroller).child(footer)
    }

    fn item_view(&self, item: &Item, cx: &mut Context<Self>) -> AnyElement {
        match &item.kind {
            ItemKind::UserMessage(text) => div()
                .flex()
                .justify_end()
                .child(
                    div()
                        .max_w(relative(0.8))
                        .bg(rgb(0xf3f3ef))
                        .rounded(px(14.))
                        .px(px(15.))
                        .py(px(9.))
                        .text_size(px(13.))
                        .text_color(rgb(INK))
                        .whitespace_normal()
                        .child(text.clone()),
                )
                .into_any_element(),
            ItemKind::Reasoning(text) => h()
                .items_start()
                .gap_2p5()
                .pl_1()
                .child(div().pt_0p5().child(icon(IconName::Sparkles, 12., MUTED)))
                .child(
                    v()
                        .flex_1()
                        .min_w_0()
                        .gap_1()
                        .child(div().text_size(px(11.)).font_weight(FontWeight::MEDIUM).text_color(rgb(MUTED)).child("思考过程"))
                        .child(
                            div()
                                .pl_2()
                                .border_l_2()
                                .border_color(rgb(BORDER))
                                .text_size(px(11.5))
                                .text_color(rgb(0x71717a))
                                .whitespace_normal()
                                .child(text.clone()),
                        ),
                )
                .into_any_element(),
            ItemKind::Text(text) => div()
                .px_1()
                .text_size(px(13.5))
                .text_color(rgb(INK))
                .whitespace_normal()
                .child(text.clone())
                .into_any_element(),
            ItemKind::ToolCall { tool, detail } => h()
                .mx_1()
                .gap_2()
                .px_3()
                .py_2()
                .rounded(px(9.))
                .bg(rgb(SOFT_BG))
                .border_1()
                .border_color(rgb(0xf0efeb))
                .text_size(px(11.5))
                .child(icon(IconName::SquareTerminal, 13., TEXT2))
                .child(
                    div()
                        .font_family("Consolas")
                        .font_weight(FontWeight::MEDIUM)
                        .text_color(rgb(INK))
                        .flex_shrink_0()
                        .child(tool.clone()),
                )
                .child(
                    div()
                        .flex_1()
                        .min_w_0()
                        .overflow_hidden()
                        .whitespace_nowrap()
                        .text_ellipsis()
                        .text_color(rgb(MUTED))
                        .child(detail.clone()),
                )
                .into_any_element(),
            ItemKind::ToolResult { tool, detail, ok } => h()
                .mx_1()
                .gap_2()
                .px_3()
                .py_1p5()
                .rounded(px(9.))
                .bg(rgb(0xffffff))
                .border_1()
                .border_color(rgb(0xf0efeb))
                .text_size(px(11.))
                .child(icon(if *ok { IconName::CircleCheck } else { IconName::CircleX }, 13., if *ok { SUCCESS } else { DANGER }))
                .child(
                    div()
                        .font_family("Consolas")
                        .text_color(rgb(TEXT2))
                        .flex_shrink_0()
                        .child(tool.clone()),
                )
                .child(
                    div()
                        .flex_1()
                        .min_w_0()
                        .overflow_hidden()
                        .whitespace_nowrap()
                        .text_ellipsis()
                        .text_color(rgb(MUTED))
                        .child(detail.clone()),
                )
                .into_any_element(),
            ItemKind::Artifact(file) => {
                let index = self.state.library.iter().position(|d| {
                    d.name == file.name && d.revision == file.revision
                }).unwrap_or(0);
                self.deliverable_row(file.clone(), index, cx).into_any_element()
            }
            ItemKind::Approval(req) => self.inline_approval(req.clone(), cx).into_any_element(),
            ItemKind::Error(text) => div()
                .flex()
                .items_start()
                .gap_2p5()
                .bg(rgb(0xfef2f2))
                .border_1()
                .border_color(rgb(0xfecaca))
                .rounded(px(10.))
                .px_3()
                .py_2p5()
                .text_size(px(12.))
                .text_color(rgb(0xb91c1c))
                .child(div().pt_0p5().child(icon(IconName::CircleAlert, 14., DANGER)))
                .child(div().flex_1().whitespace_normal().child(text.clone()))
                .into_any_element(),
            ItemKind::Status(text) => h()
                .px_1()
                .gap_1p5()
                .text_size(px(11.))
                .text_color(rgb(MUTED))
                .child(icon(IconName::Info, 12., MUTED))
                .child(text.clone())
                .into_any_element(),
        }
    }

    fn deliverable_row(&self, file: crate::state::Deliverable, index: usize, cx: &mut Context<Self>) -> impl IntoElement {
        let rev = file.revision;
        let (bg, fg, short) = format_style(file.format);
        h()
            .gap_3()
            .p_3()
            .bg(rgb(0xffffff))
            .border_1()
            .border_color(rgb(BORDER))
            .rounded(px(12.))
            .shadow_sm()
            .child(
                div()
                    .w_10()
                    .h_10()
                    .flex()
                    .items_center()
                    .justify_center()
                    .bg(rgb(bg))
                    .rounded(px(8.))
                    .text_size(px(10.))
                    .text_color(rgb(fg))
                    .font_weight(semibold())
                    .child(short),
            )
            .child(
                v()
                    .gap_1()
                    .min_w_0()
                    .flex_1()
                    .child(
                        div()
                            .font_weight(semibold())
                            .text_size(px(12.5))
                            .overflow_hidden()
                            .whitespace_nowrap()
                            .text_ellipsis()
                            .child(file.name.clone()),
                    )
                    .child(div().text_size(px(11.)).text_color(rgb(MUTED)).child(format!("{} · 版本 {}", file.label(), rev))),
            )
            .child(btn_secondary(format!("preview-{rev}"), "预览", Some(IconName::Eye), cx, move |this, _, _, cx| {
                this.dialog = Some(Dialog::Preview { file: index, revision: rev });
                cx.notify();
            }))
    }
}
