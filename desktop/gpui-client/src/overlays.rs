//! Inline approvals, the review panel, Recents/library, plugins catalog, and dialogs.
use agenticos_core::{SandboxMode, list_transcripts};
use crate::{
    ACCENT, BORDER, BORDER_STRONG, DANGER, Dialog, HOVER, INK, MUTED, PANEL, SIDE, SOFT_BG, SUCCESS,
    TEXT2, WARNING, Workbench,
    state::{ApprovalRequest, ApprovalState, Format, ReviewTab, Verbosity},
    ui::{
        brand_mark, btn_ghost, btn_primary, btn_secondary, format_style, h, icon, icon_btn,
        semibold, tag, v,
    },
};
use gpui_kit::assets::IconName;
use gpui_kit::component::Sizable as _;
use gpui_kit::component::input::Textarea;
use gpui_kit::*;
use gpui_kit::prelude::FluentBuilder as _;

fn context_row(label: &'static str, value: String) -> Div {
    h()
        .justify_between()
        .gap_2()
        .child(div().text_size(px(11.)).text_color(rgb(MUTED)).child(label))
        .child(
            div()
                .max_w(px(170.))
                .text_size(px(11.))
                .text_color(rgb(INK))
                .overflow_hidden()
                .whitespace_nowrap()
                .text_ellipsis()
                .child(value),
        )
}

fn render_code_block(lines: &[String]) -> Div {
    let mut block = v()
        .bg(rgb(SIDE))
        .border_1()
        .border_color(rgb(BORDER))
        .rounded(px(8.))
        .p_3()
        .gap_0p5();
    for line in lines {
        block = block.child(
            div().text_size(px(11.5)).text_color(rgb(INK)).whitespace_nowrap().child(line.clone()),
        );
    }
    block
}

/// Render artifact text as structured blocks instead of one raw text blob.
fn render_rich_content(body: &str, format: &Format) -> Div {
    let mut out = v().gap_2();
    let mut in_code = false;
    let mut code_lines: Vec<String> = Vec::new();
    let mut slide = 1;
    for line in body.lines() {
        let trimmed = line.trim();
        if trimmed.starts_with("```") {
            if in_code {
                out = out.child(render_code_block(&code_lines));
                code_lines.clear();
                in_code = false;
            } else {
                in_code = true;
            }
            continue;
        }
        if in_code {
            code_lines.push(line.to_string());
            continue;
        }
        if trimmed.is_empty() {
            out = out.child(div().h(px(6.)));
            continue;
        }
        if *format == Format::Ppt && trimmed == "---" {
            slide += 1;
            out = out.child(
                h()
                    .gap_2()
                    .items_center()
                    .child(div().w(px(24.)).h(px(2.)).rounded_full().bg(rgb(0xf97316)))
                    .child(div().text_size(px(10.)).text_color(rgb(MUTED)).child(format!("第 {slide} 页"))),
            );
            continue;
        }
        if let Some(heading) = trimmed
            .strip_prefix("### ")
            .or_else(|| trimmed.strip_prefix("## "))
            .or_else(|| trimmed.strip_prefix("# "))
        {
            let size = if trimmed.starts_with("# ") { 16. } else if trimmed.starts_with("## ") { 14. } else { 12.5 };
            out = out.child(
                div()
                    .text_size(px(size))
                    .font_weight(semibold())
                    .text_color(rgb(INK))
                    .whitespace_normal()
                    .child(heading.to_string()),
            );
            continue;
        }
        if let Some(bullet) = trimmed.strip_prefix("- ").or_else(|| trimmed.strip_prefix("* ")) {
            out = out.child(
                h()
                    .gap_2()
                    .child(div().text_color(rgb(ACCENT)).child("•"))
                    .child(div().flex_1().text_size(px(12.5)).text_color(rgb(TEXT2)).whitespace_normal().child(bullet.to_string())),
            );
            continue;
        }
        if trimmed.starts_with('|') && trimmed.ends_with('|') && trimmed.len() > 2 {
            let cells: Vec<&str> = trimmed[1..trimmed.len() - 1].split('|').map(str::trim).collect();
            if cells.iter().all(|c| c.chars().all(|ch| ch == '-' || ch == ':' || ch == ' ')) {
                continue;
            }
            let mut row = h().gap_2().border_b_1().border_color(rgb(BORDER)).pb_1();
            for cell in cells {
                row = row.child(div().flex_1().min_w_0().text_size(px(11.5)).text_color(rgb(TEXT2)).whitespace_normal().child(cell.to_string()));
            }
            out = out.child(row);
            continue;
        }
        out = out.child(
            div().text_size(px(12.5)).text_color(rgb(TEXT2)).whitespace_normal().child(line.to_string()),
        );
    }
    if in_code && !code_lines.is_empty() {
        out = out.child(render_code_block(&code_lines));
    }
    out
}

fn section_label(text: &'static str) -> Div {
    div()
        .text_size(px(11.))
        .font_weight(semibold())
        .text_color(rgb(MUTED))
        .child(text)
}

fn btn_danger_ghost(
    id: impl Into<ElementId>,
    label: &'static str,
    glyph: IconName,
    cx: &mut Context<Workbench>,
    listener: impl Fn(&mut Workbench, &gpui_kit::ClickEvent, &mut Window, &mut Context<Workbench>) + 'static,
) -> Stateful<Div> {
    div()
        .id(id)
        .h(px(30.))
        .px(px(9.))
        .rounded(px(7.))
        .text_color(rgb(DANGER))
        .font_weight(FontWeight::MEDIUM)
        .text_size(px(11.5))
        .flex()
        .items_center()
        .gap_1p5()
        .cursor_pointer()
        .hover(|s| s.bg(rgb(0xfef2f2)))
        .on_click(cx.listener(listener))
        .child(icon(glyph, 13., DANGER))
        .child(label)
}

fn page_header(
    glyph: IconName,
    title: &'static str,
    subtitle: &'static str,
) -> Div {
    h()
        .items_start()
        .gap_3()
        .child(
            div()
                .w(px(40.))
                .h(px(40.))
                .rounded(px(11.))
                .bg(rgb(SIDE))
                .border_1()
                .border_color(rgb(BORDER))
                .flex()
                .items_center()
                .justify_center()
                .flex_shrink_0()
                .child(icon(glyph, 19., INK)),
        )
        .child(
            v()
                .gap_1()
                .child(div().text_size(px(21.)).font_weight(semibold()).text_color(rgb(INK)).child(title))
                .child(div().text_size(px(12.)).text_color(rgb(MUTED)).whitespace_normal().child(subtitle)),
        )
}

fn empty_state(glyph: IconName, title: &'static str, hint: &'static str) -> Div {
    v()
        .items_center()
        .justify_center()
        .gap_2()
        .py_8()
        .px_4()
        .rounded(px(12.))
        .bg(rgb(SOFT_BG))
        .border_1()
        .border_color(rgb(BORDER))
        .child(icon(glyph, 22., MUTED))
        .child(div().text_size(px(12.5)).font_weight(FontWeight::MEDIUM).text_color(rgb(TEXT2)).child(title))
        .child(div().text_size(px(11.)).text_color(rgb(MUTED)).text_center().child(hint))
}

impl Workbench {
    pub(crate) fn inline_approval(
        &self,
        req: ApprovalRequest,
        cx: &mut Context<Self>,
    ) -> impl IntoElement {
        let id = req.id;
        let saving = req.state == ApprovalState::Saving;
        let pending = req.pending();
        let done = matches!(req.state, ApprovalState::Saved | ApprovalState::Rejected);
        let approved = req.state == ApprovalState::Saved;

        let card_border = if pending { 0xf59e0b } else { BORDER };
        let head_bg = if pending { 0xfffbef } else { SOFT_BG };

        let status_badge = if pending {
            tag("待你决定", 0xfef3c7, 0xb45309)
        } else if approved {
            tag("已批准", 0xdcfce7, 0x15803d)
        } else {
            tag("已拒绝", 0xf4f4f5, TEXT2)
        };

        v()
            .mt_1()
            .rounded(px(12.))
            .border_1()
            .border_color(rgb(card_border))
            .bg(rgb(0xffffff))
            .overflow_hidden()
            .shadow_sm()
            .child(
                h()
                    .justify_between()
                    .px_3()
                    .py_2p5()
                    .bg(rgb(head_bg))
                    .border_b_1()
                    .border_color(rgb(if pending { 0xfef3c7 } else { BORDER }))
                    .child(
                        h()
                            .gap_2()
                            .child(icon(if pending { IconName::ShieldAlert } else if approved { IconName::CircleCheck } else { IconName::CircleX }, 15., if pending { WARNING } else if approved { SUCCESS } else { MUTED }))
                            .child(div().font_weight(semibold()).text_size(px(12.5)).text_color(rgb(INK)).child("工具执行审批"))
                            .child(tag(req.tool.clone(), 0xffffff, TEXT2)),
                    )
                    .child(status_badge),
            )
            .child(
                v()
                    .p_3()
                    .gap_3()
                    .child(
                        v()
                            .gap_1()
                            .rounded(px(8.))
                            .bg(rgb(SOFT_BG))
                            .border_1()
                            .border_color(rgb(0xf0efeb))
                            .px_3()
                            .py_2()
                            .font_family("Consolas")
                            .text_size(px(11.5))
                            .child(div().text_color(rgb(INK)).whitespace_normal().child(format!("{}   {}", req.target, req.diff))),
                    )
                    .when(pending, |d| {
                        d.child(
                            h()
                                .gap_2()
                                .flex_wrap()
                                .child(btn_primary(format!("approve-{id}"), "批准执行", Some(IconName::Check), cx, |this, _, w, cx| this.approve_action(w, cx)))
                                .child(btn_secondary("approval-modify", "修改参数", Some(IconName::Pencil), cx, |this, _, w, cx| {
                                    this.open_approval_args(w, cx);
                                }))
                                .child(btn_ghost("approval-respond", "代答回复", Some(IconName::MessageSquare), cx, |this, _, w, cx| {
                                    this.open_approval_response(w, cx);
                                }))
                                .child(btn_danger_ghost("approval-reject", "拒绝", IconName::X, cx, |this, _, w, cx| this.reject(w, cx)))
                                .child(btn_ghost("approval-reject-reason", "拒绝并说明理由", Some(IconName::MessageSquare), cx, |this, _, w, cx| {
                                    this.open_reject_approval(w, cx);
                                })),
                        )
                    })
                    .when(saving, |d| {
                        d.child(h().gap_1p5().text_size(px(11.)).text_color(rgb(MUTED)).child(icon(IconName::LoaderCircle, 12., MUTED)).child("正在确认保存…"))
                    })
                    .when(done, |d| {
                        d.child(
                            div()
                                .text_size(px(11.))
                                .text_color(rgb(MUTED))
                                .child(if approved {
                                    "权限已在线复核通过，结果已写入。".to_string()
                                } else if let Some(reason) = req.reason.as_deref() {
                                    format!("已拒绝：{reason}。工具未执行。")
                                } else {
                                    "已拒绝本次调用，工具未执行。".to_string()
                                }),
                        )
                    }),
            )
    }

    pub(crate) fn review_panel(&self, index: usize, cx: &mut Context<Self>) -> impl IntoElement {
        let tab = self.state.review_tab;
        let width = self.state.review_width;
        let mut tab_row = h()
            .h(px(36.))
            .flex_shrink_0()
            .px_2()
            .gap_1()
            .border_b_1()
            .border_color(rgb(BORDER));
        for (id, label, target) in [
            ("review-tab-changes", "审阅", ReviewTab::Changes),
            ("review-tab-context", "上下文", ReviewTab::Context),
            ("review-tab-artifacts", "产物", ReviewTab::Artifacts),
        ] {
            let active = tab == target;
            tab_row = tab_row.child(
                div()
                    .id(id)
                    .flex_1()
                    .py_2()
                    .text_align(TextAlign::Center)
                    .text_size(px(11.5))
                    .font_weight(if active { FontWeight::MEDIUM } else { FontWeight::NORMAL })
                    .text_color(rgb(if active { INK } else { MUTED }))
                    .border_b_2()
                    .border_color(rgb(if active { crate::ACTION } else { BORDER }))
                    .cursor_pointer()
                    .hover(|s| s.bg(rgb(HOVER)))
                    .on_click(cx.listener(move |this, _, _, cx| this.set_review_tab(target, cx)))
                    .child(label),
            );
        }
        let body: AnyElement = match tab {
            ReviewTab::Changes => self.review_changes_body(index, cx),
            ReviewTab::Context => self.review_context_body(index),
            ReviewTab::Artifacts => self.review_artifacts_body(index, cx),
        };
        v()
            .w(px(width))
            .flex_shrink_0()
            .h_full()
            .min_h_0()
            .border_l_1()
            .border_color(rgb(BORDER))
            .bg(rgb(PANEL))
            .child(
                h()
                    .h(px(50.))
                    .flex_shrink_0()
                    .px_4()
                    .justify_between()
                    .border_b_1()
                    .border_color(rgb(BORDER))
                    .child(
                        h()
                            .gap_2()
                            .child(icon(IconName::PanelRight, 14., TEXT2))
                            .child(div().font_weight(semibold()).text_size(px(12.)).child("会话面板")),
                    )
                    .child(
                        h()
                            .gap_1()
                            .child(icon_btn("review-width", IconName::Minus, cx, |this, _, _, cx| this.cycle_review_width(cx)))
                            .child(icon_btn("close-review", IconName::X, cx, |this, _, _, cx| {
                                this.state.review_open = false;
                                cx.notify();
                            })),
                    ),
            )
            .child(tab_row)
            .child(body)
    }

    fn review_changes_body(&self, index: usize, cx: &mut Context<Self>) -> AnyElement {
        let thread = &self.state.threads[index];
        let file = thread.deliverable().cloned();
        let approval = thread.approval().cloned();
        v()
            .flex_1()
            .min_h_0()
            .id("review-changes-scroll")
            .overflow_y_scroll()
            .child(
                h()
                    .px_4()
                    .py_3()
                    .gap_2()
                    .child(tag(format!("变更集 #{}", thread.id), 0xffffff, TEXT2))
                    .child(tag(
                        if thread.status == crate::state::ThreadStatus::WaitingApproval { "待确认" } else { "已处理" },
                        if thread.status == crate::state::ThreadStatus::WaitingApproval { 0xfffbeb } else { 0xf0fdf4 },
                        if thread.status == crate::state::ThreadStatus::WaitingApproval { WARNING } else { SUCCESS },
                    )),
            )
            .when_some(file, |d, f| {
                d.child(
                    h()
                        .px_4()
                        .py_2()
                        .gap_2()
                        .child(icon(IconName::FileText, 13., TEXT2))
                        .child(
                            div()
                                .flex_1()
                                .min_w_0()
                                .text_size(px(11.5))
                                .font_weight(FontWeight::MEDIUM)
                                .overflow_hidden()
                                .whitespace_nowrap()
                                .text_ellipsis()
                                .child(f.name),
                        )
                        .child(div().text_size(px(10.5)).text_color(rgb(SUCCESS)).child("+42"))
                        .child(div().text_size(px(10.5)).text_color(rgb(DANGER)).child("−0")),
                )
                .child(
                    div()
                        .flex_1()
                        .min_h_0()
                        .mx_3()
                        .mb_3()
                        .id("review-code-scroll")
                        .p_3()
                        .rounded(px(8.))
                        .bg(rgb(0xffffff))
                        .border_1()
                        .border_color(rgb(BORDER))
                        .overflow_y_scroll()
                        .child(
                            div()
                                .font_family("Consolas")
                                .text_size(px(10.5))
                                .text_color(rgb(TEXT2))
                                .whitespace_normal()
                                .child(f.body.clone()),
                        ),
                )
                .child(
                    h()
                        .border_t_1()
                        .border_color(rgb(BORDER))
                        .px_3()
                        .py_3()
                        .justify_between()
                        .child(btn_ghost("review-discard", "撤销", Some(IconName::RotateCcw), cx, |this, _, w, cx| this.reject(w, cx)))
                        .when(approval.as_ref().is_some_and(|a| a.pending()), |d| {
                            d.child(btn_primary("review-apply", "应用变更", Some(IconName::Check), cx, |this, _, w, cx| this.approve_action(w, cx)))
                        }),
                )
            })
            .into_any_element()
    }

    fn review_context_body(&self, index: usize) -> AnyElement {
        let thread = &self.state.threads[index];
        let tokens = thread.estimated_context_tokens();
        const REFERENCE_LIMIT: usize = 128_000;
        let pct = (tokens * 100 / REFERENCE_LIMIT).min(100) as f32 / 100.;
        let warn = pct > 0.7;
        let workspace = thread
            .workspace
            .and_then(|i| self.state.workspaces.get(i))
            .map(|w| w.name.clone())
            .unwrap_or_else(|| "无项目对话".into());
        let skills = self.catalog.as_ref().map(|c| c.installed_skills.len()).unwrap_or(0);
        v()
            .flex_1()
            .min_h_0()
            .id("review-context-scroll")
            .overflow_y_scroll()
            .p_4()
            .gap_4()
            .child(section_label("上下文用量（本地估算）"))
            .child(
                v()
                    .gap_2()
                    .p_3p5()
                    .rounded(px(11.))
                    .bg(rgb(0xffffff))
                    .border_1()
                    .border_color(rgb(BORDER))
                    .child(
                        h()
                            .justify_between()
                            .child(div().text_size(px(12.)).font_weight(semibold()).text_color(rgb(INK)).child(format!("约 {tokens} tokens")))
                            .child(div().text_size(px(10.5)).text_color(rgb(if warn { WARNING } else { MUTED })).child(format!("{:.0}% / 128k", pct * 100.))),
                    )
                    .child(
                        div().h(px(6.)).rounded_full().bg(rgb(SIDE)).overflow_hidden()
                            .child(div().h_full().w(relative(pct.max(0.01))).rounded_full().bg(rgb(if warn { WARNING } else { ACCENT }))),
                    )
                    .child(
                        div().text_size(px(10.5)).text_color(rgb(MUTED)).whitespace_normal().child(
                            "真实计费与自动压缩由服务端执行；此处仅按当前会话文本估算，方便观察上下文增长。",
                        ),
                    )
                    .when(warn, |d| {
                        d.child(
                            div().text_size(px(10.5)).text_color(rgb(WARNING)).whitespace_normal()
                                .child("已接近参考上限，服务端会自动压缩历史并回填工具配对。"),
                        )
                    }),
            )
            .child(section_label("当前会话"))
            .child(
                v()
                    .gap_2()
                    .p_3p5()
                    .rounded(px(11.))
                    .bg(rgb(0xffffff))
                    .border_1()
                    .border_color(rgb(BORDER))
                    .child(context_row("工作区", workspace))
                    .child(context_row("模型", self.state.composer.model.clone()))
                    .child(context_row("对话轮数", format!("{}", thread.turns.len())))
                    .child(context_row("已装技能", format!("{skills} 个")))
                    .child(context_row("显示密度", self.state.verbosity.label().into())),
            )
            .into_any_element()
    }

    fn review_artifacts_body(&self, index: usize, cx: &mut Context<Self>) -> AnyElement {
        let thread = &self.state.threads[index];
        let artifacts = thread.session_artifacts();
        let mut list = v().gap_3();
        list = list.child(section_label("本会话产物"));
        if artifacts.is_empty() {
            list = list.child(
                div().p_3().rounded(px(10.)).bg(rgb(0xffffff)).border_1().border_color(rgb(BORDER))
                    .text_size(px(11.)).text_color(rgb(MUTED)).child("本会话还没有生成文档或表格产物。"),
            );
        } else {
            for (i, file) in artifacts.iter().enumerate() {
                let name = file.name.clone();
                let label = file.label().to_string();
                let revision = file.revision;
                let global = self.state.library.iter().position(|d| d.name == name && d.revision == revision).unwrap_or(0);
                list = list.child(
                    h().gap_2().p_3().rounded(px(10.)).bg(rgb(0xffffff)).border_1().border_color(rgb(BORDER))
                        .child(v().flex_1().min_w_0().gap_0p5()
                            .child(div().text_size(px(12.)).font_weight(FontWeight::MEDIUM).text_color(rgb(INK))
                                .overflow_hidden().whitespace_nowrap().text_ellipsis().child(name))
                            .child(div().text_size(px(10.5)).text_color(rgb(MUTED)).child(format!("{label} · 版本 {revision}"))))
                        .child(btn_secondary(format!("panel-preview-{i}-{revision}"), "预览", Some(IconName::Eye), cx,
                            move |this, _, _, cx| {
                                this.dialog = Some(Dialog::Preview { file: global, revision });
                                cx.notify();
                            })),
                );
            }
        }
        list = list.child(section_label("本机工作台 HTML"));
        for (i, item) in self.workbench_items.iter().take(8).enumerate() {
            let name = item.name.clone();
            list = list.child(
                h().gap_2().p_2p5().rounded(px(9.)).bg(rgb(0xffffff)).border_1().border_color(rgb(BORDER))
                    .child(icon(IconName::LayoutDashboard, 13., MUTED))
                    .child(div().flex_1().min_w_0().text_size(px(11.5)).text_color(rgb(INK))
                        .overflow_hidden().whitespace_nowrap().text_ellipsis().child(name))
                    .child(btn_ghost(format!("panel-wb-{i}"), "打开", Some(IconName::ExternalLink), cx,
                        move |this, _, w, cx| this.launch_workbench(i, w, cx))),
            );
        }
        v().flex_1().min_h_0().id("review-artifacts-scroll").overflow_y_scroll().p_4().child(list).into_any_element()
    }

    pub(crate) fn library_view(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let mut deliverables = v().gap_2();
        if self.state.library.is_empty() {
            deliverables = deliverables.child(empty_state(IconName::FileText, "还没有成果文件", "完成需要导出文档的任务后，成果会显示在这里"));
        } else {
            for (i, f) in self.state.library.iter().enumerate() {
                let revision = f.revision;
                let (bg, fg, short) = format_style(f.format);
                deliverables = deliverables.child(
                    h()
                        .gap_3()
                        .px_3()
                        .py_3()
                        .bg(rgb(0xffffff))
                        .border_1()
                        .border_color(rgb(BORDER))
                        .rounded(px(11.))
                        .child(
                            div()
                                .w(px(36.))
                                .h(px(36.))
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
                                .gap_0p5()
                                .min_w_0()
                                .flex_1()
                                .child(div().font_weight(semibold()).text_size(px(12.5)).child(f.name.clone()))
                                .child(div().text_color(rgb(MUTED)).text_size(px(10.5)).child(format!("{} · 版本 {}", f.label(), revision))),
                        )
                        .child(btn_secondary(format!("lib-preview-{i}-{revision}"), "预览", Some(IconName::Eye), cx, move |this, _, _, cx| {
                            this.dialog = Some(Dialog::Preview { file: i, revision });
                            cx.notify();
                        })),
                );
            }
        }

        let mut threads_col = v().gap_1p5();
        if self.state.threads.is_empty() {
            threads_col = threads_col.child(empty_state(IconName::MessageSquare, "暂无历史对话", "对话记录会按账号保存在本机 SQLite 中"));
        } else {
            for (i, t) in self.state.threads.iter().enumerate().rev() {
                let (status_text, status_color) = match t.status {
                    crate::state::ThreadStatus::Running => ("进行中", ACCENT),
                    crate::state::ThreadStatus::WaitingApproval => ("待审批", WARNING),
                    crate::state::ThreadStatus::Error => ("出错", DANGER),
                    _ => ("已结束", MUTED),
                };
                threads_col = threads_col.child(
                    div()
                        .id(format!("lib-thread-{i}"))
                        .flex()
                        .items_center()
                        .py_2p5()
                        .px_3()
                        .gap_3()
                        .rounded(px(9.))
                        .bg(rgb(0xffffff))
                        .border_1()
                        .border_color(rgb(0xf0efeb))
                        .cursor_pointer()
                        .hover(|s| s.bg(rgb(HOVER)))
                        .on_click(cx.listener(move |this, _, w, cx| this.select(i, w, cx)))
                        .child(icon(IconName::MessageSquare, 14., MUTED))
                        .child(
                            div()
                                .flex_1()
                                .min_w_0()
                                .text_size(px(12.5))
                                .font_weight(FontWeight::MEDIUM)
                                .overflow_hidden()
                                .whitespace_nowrap()
                                .text_ellipsis()
                                .child(t.title.clone()),
                        )
                        .child(tag(status_text, SOFT_BG, status_color))
                        .child(icon(IconName::ChevronRight, 13., MUTED)),
                );
            }
        }

        div()
            .size_full()
            .flex()
            .flex_col()
            .bg(rgb(0xffffff))
            .child(
                div()
                    .id("library-scroll")
                    .flex_1()
                    .min_h_0()
                    .overflow_y_scroll()
                    .px_8()
                    .py_7()
                    .child(
                        v()
                            .w_full()
                            .max_w(px(820.))
                            .mx_auto()
                            .gap_3()
                            .child(page_header(IconName::Layers, "成果与最近", "对话与生成的演示文稿、文档、表格都汇集在这里，本地记录按账号隔离。"))
                            .child(h().mt_4().mb_1().gap_2().child(section_label("成果文件")).child(tag(format!("{}", self.state.library.len()), SIDE, MUTED)))
                            .child(deliverables)
                            .child(h().mt_6().mb_1().gap_2().child(section_label("最近对话")).child(tag(format!("{}", self.state.threads.len()), SIDE, MUTED)))
                            .child(threads_col),
                    ),
            )
    }

    pub(crate) fn plugins_view(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let header = h()
            .justify_between()
            .items_start()
            .mb_5()
            .child(page_header(IconName::Blocks, "插件与技能", "目录与权限由云端按角色控制；安装后由本机运行时加载，每次调用仍在线鉴权。"))
            .child(btn_secondary("plugins-refresh", "刷新目录", Some(IconName::RefreshCw), cx, |this, _, _, cx| {
                this.refresh_catalog(cx);
                cx.notify();
            }));

        let body: AnyElement = if let Some(catalog) = self.catalog.clone() {
            let installed_skills = catalog.installed_skills.clone();
            let installed_mcp = catalog.installed_mcp.clone();

            let mut skills = v().gap_2p5();
            for skill in &catalog.skills {
                let picked = installed_skills.contains(&skill.id);
                let id = skill.id;
                skills = skills.child(
                    h()
                        .gap_3()
                        .px_4()
                        .py_3p5()
                        .bg(rgb(0xffffff))
                        .border_1()
                        .border_color(rgb(BORDER))
                        .rounded(px(12.))
                        .hover(|s| s.border_color(rgb(BORDER_STRONG)))
                        .child(
                            div()
                                .w(px(36.))
                                .h(px(36.))
                                .rounded(px(9.))
                                .bg(rgb(0xeff6ff))
                                .flex()
                                .items_center()
                                .justify_center()
                                .flex_shrink_0()
                                .child(icon(IconName::Zap, 17., 0x2563eb)),
                        )
                        .child(
                            v()
                                .flex_1()
                                .min_w_0()
                                .gap_1()
                                .child(
                                    h()
                                        .gap_2()
                                        .child(div().font_weight(semibold()).text_size(px(12.5)).text_color(rgb(INK)).child(skill.name.clone()))
                                        .child(tag(skill.runtime.clone(), SIDE, MUTED))
                                        .child(tag(skill.permission.clone(), SIDE, MUTED)),
                                )
                                .child(div().text_size(px(11.5)).text_color(rgb(TEXT2)).whitespace_normal().child(skill.description.clone())),
                        )
                        .child(
                            h()
                                .gap_2()
                                .flex_shrink_0()
                                .when(picked, |d| d.child(h().gap_1().px_1().text_size(px(10.5)).text_color(rgb(SUCCESS)).child(icon(IconName::CircleCheck, 12., SUCCESS)).child("已启用")))
                                .child(if picked {
                                    btn_ghost(format!("skill-install-{id}"), "卸载", Some(IconName::X), cx, move |this, _, _, cx| {
                                        this.toggle_install(cx, "skill", id, !picked);
                                    })
                                    .into_any_element()
                                } else {
                                    btn_primary(format!("skill-install-{id}"), "安装", Some(IconName::Download), cx, move |this, _, _, cx| {
                                        this.toggle_install(cx, "skill", id, !picked);
                                    })
                                    .into_any_element()
                                }),
                        ),
                );
            }

            let mut mcps = v().gap_2p5();
            for mcp in &catalog.mcp_servers {
                let picked = installed_mcp.contains(&mcp.id);
                let id = mcp.id;
                mcps = mcps.child(
                    h()
                        .gap_3()
                        .px_4()
                        .py_3p5()
                        .bg(rgb(0xffffff))
                        .border_1()
                        .border_color(rgb(BORDER))
                        .rounded(px(12.))
                        .hover(|s| s.border_color(rgb(BORDER_STRONG)))
                        .child(
                            div()
                                .w(px(36.))
                                .h(px(36.))
                                .rounded(px(9.))
                                .bg(rgb(0xf5f3ff))
                                .flex()
                                .items_center()
                                .justify_center()
                                .flex_shrink_0()
                                .child(icon(IconName::Plug, 17., 0x7c3aed)),
                        )
                        .child(
                            v()
                                .flex_1()
                                .min_w_0()
                                .gap_1()
                                .child(
                                    h()
                                        .gap_2()
                                        .flex_wrap()
                                        .child(div().font_weight(semibold()).text_size(px(12.5)).text_color(rgb(INK)).child(mcp.name.clone()))
                                        .child(tag(mcp.transport.clone(), SIDE, MUTED))
                                        .child(tag(mcp.permission.clone(), SIDE, MUTED)),
                                )
                                .child(div().text_size(px(11.5)).text_color(rgb(TEXT2)).whitespace_normal().child(mcp.description.clone())),
                        )
                        .child(
                            h()
                                .gap_2()
                                .flex_shrink_0()
                                .when(picked, |d| d.child(h().gap_1().px_1().text_size(px(10.5)).text_color(rgb(SUCCESS)).child(icon(IconName::CircleCheck, 12., SUCCESS)).child("已启用")))
                                .child(if picked {
                                    btn_ghost(format!("mcp-install-{id}"), "卸载", Some(IconName::X), cx, move |this, _, _, cx| {
                                        this.toggle_install(cx, "mcp", id, !picked);
                                    })
                                    .into_any_element()
                                } else {
                                    btn_primary(format!("mcp-install-{id}"), "安装", Some(IconName::Download), cx, move |this, _, _, cx| {
                                        this.toggle_install(cx, "mcp", id, !picked);
                                    })
                                    .into_any_element()
                                }),
                        ),
                );
            }

            v()
                .w_full()
                .max_w(px(820.))
                .mx_auto()
                .child(header)
                .child(
                    h()
                        .mb_5()
                        .px_3p5()
                        .py_2p5()
                        .rounded(px(10.))
                        .bg(rgb(SOFT_BG))
                        .border_1()
                        .border_color(rgb(BORDER))
                        .gap_2()
                        .child(icon(IconName::Cpu, 14., TEXT2))
                        .child(div().text_size(px(11.5)).text_color(rgb(TEXT2)).child(format!("当前主模型：{}", self.state.composer.model)))
                        .child(div().text_size(px(10.5)).text_color(rgb(MUTED)).child("· 与服务端自动同步"))
                        .child(div().flex_1())
                        .child(icon(IconName::ShieldCheck, 13., SUCCESS)),
                )
                .child(h().mb_2p5().gap_2().child(icon(IconName::Zap, 14., TEXT2)).child(section_label("Skill 技能")).child(tag(format!("{}", catalog.skills.len()), SIDE, MUTED)))
                .child(skills)
                .child(h().mt_7().mb_2p5().gap_2().child(icon(IconName::Plug, 14., TEXT2)).child(section_label("MCP 服务")).child(tag(format!("{}", catalog.mcp_servers.len()), SIDE, MUTED)))
                .child(mcps)
                .into_any_element()
        } else {
            div()
                .w_full()
                .max_w(px(820.))
                .mx_auto()
                .child(header)
                .child(empty_state(IconName::LoaderCircle, "正在加载云端目录…", "按当前账号角色拉取可用的 Skill 与 MCP 服务"))
                .into_any_element()
        };

        div()
            .size_full()
            .flex()
            .flex_col()
            .bg(rgb(0xffffff))
            .child(div().id("plugins-scroll").flex_1().min_h_0().overflow_y_scroll().px_8().py_7().child(body))
    }

    /// Local HTML workbenches: loopback-only launch + shared web publish flow.
    pub(crate) fn workbench_view(&self, cx: &mut Context<Self>) -> impl IntoElement {
        let header = h()
            .justify_between()
            .items_start()
            .mb_4()
            .child(page_header(
                IconName::LayoutDashboard,
                "工作台",
                "用户生成的 HTML 工作台只在本机 127.0.0.1 打开；共享时接入网页端同一发布与审批流程。",
            ))
            .child(
                h()
                    .gap_2()
                    .child(btn_secondary(
                        "workbench-refresh",
                        "刷新列表",
                        Some(IconName::RefreshCw),
                        cx,
                        |this, _, w, cx| this.refresh_workbenches(w, cx),
                    ))
                    .child(btn_primary(
                        "workbench-new",
                        "新建工作台",
                        Some(IconName::Plus),
                        cx,
                        |this, _, w, cx| this.open_new_workbench(w, cx),
                    )),
            );

        let notice = self.workbench_notice.clone().unwrap_or_else(|| {
            "本机服务只绑定 127.0.0.1，局域网内其他设备无法访问；「发布共享」需经管理员审批后进入作品库。"
                .to_string()
        });
        let banner = h()
            .gap_2()
            .items_center()
            .px_3p5()
            .py_2p5()
            .mb_4()
            .rounded(px(10.))
            .bg(rgb(SOFT_BG))
            .border_1()
            .border_color(rgb(BORDER))
            .child(icon(IconName::ShieldCheck, 14., SUCCESS))
            .child(div().text_size(px(11.5)).text_color(rgb(TEXT2)).whitespace_normal().child(notice));

        let mut list = v().gap_2p5();
        if self.workbench_items.is_empty() {
            list = list.child(empty_state(
                IconName::LayoutDashboard,
                "还没有生成的工作台 HTML",
                "点右上角「新建工作台」从模板创建，或在对话里让 Agent 将 HTML 保存到 workbenches/ 目录",
            ));
        } else {
            for (i, item) in self.workbench_items.iter().enumerate() {
                let path = item.path.to_string_lossy().into_owned();
                list = list.child(
                    h()
                        .gap_3()
                        .px_4()
                        .py_3p5()
                        .bg(rgb(0xffffff))
                        .border_1()
                        .border_color(rgb(BORDER))
                        .rounded(px(12.))
                        .hover(|s| s.border_color(rgb(BORDER_STRONG)))
                        .child(
                            div()
                                .w(px(36.))
                                .h(px(36.))
                                .rounded(px(9.))
                                .bg(rgb(0xeff6ff))
                                .flex()
                                .items_center()
                                .justify_center()
                                .flex_shrink_0()
                                .child(icon(IconName::AppWindow, 17., ACCENT)),
                        )
                        .child(
                            v()
                                .flex_1()
                                .min_w_0()
                                .gap_1()
                                .child(
                                    div()
                                        .font_weight(semibold())
                                        .text_size(px(12.5))
                                        .text_color(rgb(INK))
                                        .overflow_hidden()
                                        .whitespace_nowrap()
                                        .text_ellipsis()
                                        .child(item.name.clone()),
                                )
                                .child(
                                    div()
                                        .text_size(px(11.))
                                        .text_color(rgb(MUTED))
                                        .overflow_hidden()
                                        .whitespace_nowrap()
                                        .text_ellipsis()
                                        .child(path),
                                ),
                        )
                        .child(
                            h()
                                .gap_2()
                                .flex_shrink_0()
                                .child(btn_secondary(
                                    format!("workbench-open-{i}"),
                                    "本机打开",
                                    Some(IconName::ExternalLink),
                                    cx,
                                    move |this, _, w, cx| this.launch_workbench(i, w, cx),
                                ))
                                .child(btn_ghost(
                                    format!("workbench-share-{i}"),
                                    "发布共享",
                                    Some(IconName::Share2),
                                    cx,
                                    move |this, _, w, cx| this.share_workbench(i, w, cx),
                                )),
                        ),
                );
            }
        }

        div()
            .size_full()
            .flex()
            .flex_col()
            .bg(rgb(0xffffff))
            .child(
                div()
                    .id("workbench-scroll")
                    .flex_1()
                    .min_h_0()
                    .overflow_y_scroll()
                    .px_8()
                    .py_7()
                    .child(
                        v()
                            .w_full()
                            .max_w(px(820.))
                            .mx_auto()
                            .child(header)
                            .child(banner)
                            .child(list),
                    ),
            )
    }

    /// Full-window login gate shown whenever the client has no session.
    pub(crate) fn login_gate(&self, cx: &mut Context<Self>) -> impl IntoElement {
        fn field(glyph: IconName, textarea: Textarea, label: &'static str) -> Div {
            v()
                .gap_1p5()
                .child(div().text_size(px(11.)).font_weight(FontWeight::MEDIUM).text_color(rgb(TEXT2)).child(label))
                .child(
                    h()
                        .h(px(34.))
                        .px_2p5()
                        .gap_2()
                        .rounded(px(8.))
                        .bg(rgb(0xffffff))
                        .border_1()
                        .border_color(rgb(BORDER))
                        .child(icon(glyph, 13., MUTED))
                        .child(div().flex_1().min_w_0().child(textarea.small().bordered(false).appearance(false))),
                )
        }

        let mut card = v()
            .w(px(440.))
            .max_w(relative(0.92))
            .p_7()
            .rounded(px(20.))
            .bg(rgb(0xffffff))
            .border_1()
            .border_color(rgb(BORDER))
            .shadow_xl()
            .gap_4()
            .child(
                h()
                    .gap_3()
                    .child(brand_mark(40.))
                    .child(
                        v()
                            .gap_0p5()
                            .child(div().text_size(px(16.)).font_weight(semibold()).text_color(rgb(INK)).child("AgenticOS"))
                            .child(div().text_size(px(11.)).text_color(rgb(MUTED)).child("本机 Agent 工作台")),
                    ),
            )
            .child(
                v()
                    .mt_1()
                    .gap_1p5()
                    .child(div().text_size(px(21.)).font_weight(semibold()).text_color(rgb(INK)).child("登录以继续"))
                    .child(div().text_size(px(12.)).text_color(rgb(TEXT2)).whitespace_normal().child("在浏览器中完成账号登录后，会自动回到这里。模型、工具与插件权限由服务端按角色同步。")),
            )
            .child(
                v()
                    .p_3()
                    .gap_2p5()
                    .rounded(px(12.))
                    .bg(rgb(SOFT_BG))
                    .border_1()
                    .border_color(rgb(0xf0efeb))
                    .child(field(IconName::Server, Textarea::new(&self.login_url).aria_label("服务端地址"), "服务端 API 地址"))
                    .child(field(IconName::Globe, Textarea::new(&self.login_web_url).aria_label("网页登录地址"), "网页登录地址")),
            );

        if self.web_login_pending {
            card = card.child(
                v()
                    .p_3p5()
                    .gap_3()
                    .rounded(px(12.))
                    .bg(rgb(0xeff6ff))
                    .border_1()
                    .border_color(rgb(0xbfdbfe))
                    .child(
                        h()
                            .gap_2()
                            .child(icon(IconName::LoaderCircle, 15., ACCENT))
                            .child(div().text_size(px(12.5)).font_weight(semibold()).text_color(rgb(0x1e40af)).child("正在等待浏览器登录完成…")),
                    )
                    .child(div().text_size(px(11.)).text_color(rgb(0x1d4ed8)).whitespace_normal().child("若浏览器已登录会直接授权并自动返回；否则完成网页登录后自动跳回客户端。"))
                    .child(
                        h()
                            .gap_2()
                            .child(btn_secondary("reopen-web-login", "重新打开浏览器", Some(IconName::ExternalLink), cx, |this, _, w, cx| this.reopen_web_login(w, cx)))
                            .child(btn_ghost("cancel-web-login", "取消等待", Some(IconName::X), cx, |this, _, w, cx| this.cancel_web_login(w, cx))),
                    ),
            );
        } else {
            card = card.child(
                div()
                    .id("do-web-login")
                    .w_full()
                    .h(px(42.))
                    .px_4()
                    .rounded(px(10.))
                    .bg(rgb(crate::ACTION))
                    .text_color(rgb(0xffffff))
                    .flex()
                    .items_center()
                    .justify_between()
                    .cursor_pointer()
                    .hover(|s| s.bg(rgb(0x2e2e34)))
                    .on_click(cx.listener(|this, _, w, cx| this.start_web_login(w, cx)))
                    .child(
                        h()
                            .gap_2()
                            .child(icon(IconName::Globe, 15., 0xffffff))
                            .child(div().text_size(px(13.)).font_weight(semibold()).child("使用网页登录")),
                    )
                    .child(icon(IconName::ArrowRight, 15., 0xffffff)),
            );
        }

        card = card
            .child(
                h()
                    .gap_3()
                    .child(div().flex_1().h_0().border_b_1().border_color(rgb(BORDER)))
                    .child(div().text_size(px(10.)).text_color(rgb(MUTED)).child("备用方式"))
                    .child(div().flex_1().h_0().border_b_1().border_color(rgb(BORDER))),
            )
            .child(
                h()
                    .justify_center()
                    .child(
                        div()
                            .id("toggle-password-login")
                            .h(px(28.))
                            .px_2p5()
                            .rounded(px(7.))
                            .flex()
                            .items_center()
                            .gap_1p5()
                            .cursor_pointer()
                            .text_size(px(11.))
                            .text_color(rgb(TEXT2))
                            .hover(|s| s.bg(rgb(HOVER)))
                            .on_click(cx.listener(|this, _, _, cx| this.toggle_password_mode(cx)))
                            .child(icon(IconName::KeyRound, 12., MUTED))
                            .child(if self.login_password_mode { "收起账号密码登录" } else { "使用账号密码登录" }),
                    ),
            )
            .when(self.login_password_mode, |d| {
                d.child(
                    v()
                        .gap_3()
                        .child(field(IconName::Mail, Textarea::new(&self.login_email).aria_label("邮箱"), "邮箱"))
                        .child(field(IconName::Lock, Textarea::new(&self.login_password).aria_label("密码"), "密码"))
                        .child(
                            div()
                                .id("do-login")
                                .w_full()
                                .h(px(38.))
                                .rounded(px(9.))
                                .bg(rgb(crate::ACTION))
                                .text_color(rgb(0xffffff))
                                .flex()
                                .items_center()
                                .justify_center()
                                .gap_2()
                                .cursor_pointer()
                                .hover(|s| s.bg(rgb(0x2e2e34)))
                                .on_click(cx.listener(|this, _, w, cx| this.login(w, cx)))
                                .child(icon(IconName::LogIn, 14., 0xffffff))
                                .child(div().text_size(px(12.5)).font_weight(FontWeight::MEDIUM).child("登录")),
                        ),
                )
            });

        div()
            .id("login-gate")
            .flex_1()
            .min_h_0()
            .w_full()
            .flex()
            .flex_col()
            .items_center()
            .justify_center()
            .overflow_y_scroll()
            .py_6()
            .bg(rgb(SOFT_BG))
            .child(card)
            .child(
                h()
                    .mt_5()
                    .gap_1p5()
                    .items_center()
                    .child(icon(IconName::ShieldCheck, 12., MUTED))
                    .child(div().text_size(px(10.5)).text_color(rgb(MUTED)).child("每次工具调用前在线校验权限 · 断网或权限被撤销时立即拒绝执行")),
            )
    }

    pub(crate) fn overlay(&mut self, dialog: Dialog, cx: &mut Context<Self>) -> impl IntoElement {
        let (glyph, title) = match dialog {
            Dialog::Preview { .. } => (IconName::Eye, "成果预览"),
            Dialog::Update { .. } => (IconName::ArrowUpRight, "发现新版本"),
            Dialog::Settings => (IconName::Settings, "设置"),
            Dialog::Help => (IconName::BookOpen, "快速上手"),
            Dialog::WorkspacePicker => (IconName::Folder, "选择工作区"),
            Dialog::NewWorkbench => (IconName::LayoutDashboard, "新建工作台"),
            Dialog::EditApproval { .. } => (IconName::Pencil, "修改工具参数"),
            Dialog::RespondApproval { .. } => (IconName::MessageSquare, "人工代答"),
            Dialog::RejectApproval => (IconName::CircleX, "拒绝并说明理由"),
            Dialog::RenameThread { .. } => (IconName::SquarePen, "重命名会话"),
            Dialog::TranscriptViewer => (IconName::Eye, "本地运行轨迹回放与对比"),
            Dialog::LocalChecks => (IconName::ShieldCheck, "本地验证闭环"),
            Dialog::SkillForge => (IconName::Zap, "工作流沉淀为 Agent Skill"),
        };
        let body: Div = match dialog {
            Dialog::Preview { file, revision } => self.preview(file, revision, cx),
            Dialog::Update { version, url, notes } => self.update_dialog(&version, url.as_deref(), &notes, cx),
            Dialog::Settings => self.settings(cx),
            Dialog::Help => self.help(),
            Dialog::WorkspacePicker => self.workspace_picker(cx),
            Dialog::NewWorkbench => self.new_workbench_form(cx),
            Dialog::EditApproval { .. } => self.edit_approval_form(cx),
            Dialog::RespondApproval { .. } => self.respond_approval_form(cx),
            Dialog::RejectApproval => self.reject_approval_form(cx),
            Dialog::RenameThread { index } => self.rename_thread_form(index, cx),
            Dialog::TranscriptViewer => self.transcript_viewer(cx),
            Dialog::LocalChecks => self.local_checks_dialog(cx),
            Dialog::SkillForge => self.skill_forge_form(cx),
        };
        div()
            .id("dialog-backdrop")
            .absolute()
            .size_full()
            .inset_0()
            .flex()
            .items_center()
            .justify_center()
            .bg(hsla(0., 0., 0., 0.32))
            .occlude()
            .child(
                div()
                    .w(px(560.))
                    .max_w(relative(0.92))
                    .max_h(relative(0.88))
                    .flex()
                    .flex_col()
                    .overflow_hidden()
                    .bg(rgb(0xffffff))
                    .border_1()
                    .border_color(rgb(BORDER))
                    .rounded(px(16.))
                    .shadow_xl()
                    .child(
                        h()
                            .h(px(54.))
                            .flex_shrink_0()
                            .px_5()
                            .justify_between()
                            .border_b_1()
                            .border_color(rgb(BORDER))
                            .child(
                                h()
                                    .gap_2p5()
                                    .child(
                                        div()
                                            .w(px(28.))
                                            .h(px(28.))
                                            .rounded(px(8.))
                                            .bg(rgb(SIDE))
                                            .flex()
                                            .items_center()
                                            .justify_center()
                                            .child(icon(glyph, 14., TEXT2)),
                                    )
                                    .child(div().text_size(px(14.)).font_weight(semibold()).text_color(rgb(INK)).child(title)),
                            )
                            .child(icon_btn("close-dialog", IconName::X, cx, |this, _, _, cx| {
                                this.dialog = None;
                                cx.notify();
                            })),
                    )
                    .child(div().id("dialog-scroll").flex_1().min_h_0().overflow_y_scroll().p_5().child(body)),
            )
    }

    fn update_dialog(
        &mut self,
        version: &str,
        url: Option<&str>,
        notes: &str,
        cx: &mut Context<Workbench>,
    ) -> Div {
        let url_owned = url.map(ToOwned::to_owned);
        v()
            .gap_4()
            .child(
                div()
                    .text_size(px(13.))
                    .text_color(rgb(TEXT2))
                    .whitespace_normal()
                    .child(format!(
                        "服务端配置了桌面端新版本 {version}（当前 {}）。桌面端不会自动下载或安装未签名程序，请确认后手动更新。",
                        env!("CARGO_PKG_VERSION")
                    )),
            )
            .child(if notes.trim().is_empty() {
                div()
            } else {
                div()
                    .bg(rgb(SIDE))
                    .border_1()
                    .border_color(rgb(BORDER))
                    .rounded(px(10.))
                    .p_3()
                    .text_size(px(12.))
                    .text_color(rgb(TEXT2))
                    .whitespace_normal()
                    .child(notes.to_string())
            })
            .child(
                h()
                    .gap_2()
                    .child(btn_primary("update-dismiss", "稍后再说", None, cx, |this, _, _, cx| {
                        this.dialog = None;
                        cx.notify();
                    }))
                    .child(if let Some(link) = url_owned {
                        btn_secondary("update-download", "前往下载", Some(IconName::ExternalLink), cx, move |this, _, window, cx| {
                            let result = if cfg!(windows) {
                                let mut cmd = std::process::Command::new("cmd");
                                cmd.arg("/C").arg("start").arg("").arg(&link);
                                cmd.spawn().map(|_| ())
                            } else if cfg!(target_os = "macos") {
                                std::process::Command::new("open").arg(&link).spawn().map(|_| ())
                            } else {
                                std::process::Command::new("xdg-open").arg(&link).spawn().map(|_| ())
                            };
                            if result.is_err() {
                                this.set_notice(&format!("无法打开下载链接：{link}"), window, cx);
                            }
                        }).into_any_element()
                    } else {
                        div().into_any_element()
                    }),
            )
    }

    fn preview(&mut self, file: usize, revision: u32, cx: &mut Context<Workbench>) -> Div {
        let Some(d) = self.state.library.get(file).filter(|d| d.revision == revision).cloned() else {
            return div().text_size(px(12.)).text_color(rgb(MUTED)).child("没有找到这一版本的演示内容。");
        };
        let (bg, fg, short) = format_style(d.format);
        let has_path = d.path.is_some();
        let body_len = d.body.len();
        let source = d.path.clone().unwrap_or_else(|| "仅存在于当前会话，尚未写入工作区".into());
        v()
            .gap_3()
            .child(
                h()
                    .gap_2()
                    .child(tag(d.label(), bg, fg))
                    .child(tag(format!("版本 {}", d.revision), SIDE, TEXT2))
                    .child(tag(if d.persisted { "已确认" } else { "待确认" }, if d.persisted { 0xf0fdf4 } else { 0xfffbeb }, if d.persisted { SUCCESS } else { WARNING }))
                    .child(div().flex_1())
                    .child(div().text_size(px(10.)).text_color(rgb(MUTED)).child(short)),
            )
            .child(
                div()
                    .bg(rgb(SIDE))
                    .border_1()
                    .border_color(rgb(BORDER))
                    .rounded(px(12.))
                    .p_4()
                    .child(
                        v()
                            .bg(rgb(0xffffff))
                            .rounded(px(8.))
                            .border_1()
                            .border_color(rgb(BORDER))
                            .shadow_sm()
                            .p_5()
                            .min_h(px(230.))
                            .gap_3()
                            .child(
                                div()
                                    .text_size(px(10.5))
                                    .text_color(rgb(MUTED))
                                    .child(match d.format {
                                        Format::Ppt => "演示文稿 · 按 --- 分页渲染",
                                        Format::Word => "文本文档 · Markdown 渲染",
                                        Format::Sheet => "电子表格 · 表格 / 文本渲染",
                                    }),
                            )
                            .child(div().text_size(px(18.)).font_weight(semibold()).text_color(rgb(INK)).whitespace_normal().child(d.name.clone()))
                            .child(div().w(px(28.)).h(px(3.)).rounded_full().bg(rgb(fg)))
                            .child(render_rich_content(&d.body, &d.format)),
                    ),
            )
            .child(
                h()
                    .gap_2()
                    .items_center()
                    .child(btn_secondary("export-deliverable", "导出到工作区", Some(IconName::Download), cx, move |this, _, window, cx| {
                        this.export_deliverable(file, revision, window, cx);
                    }))
                    .child(if has_path {
                        btn_secondary("open-deliverable", "用系统程序打开", Some(IconName::ExternalLink), cx, move |this, _, window, cx| {
                            this.open_deliverable(file, revision, window, cx);
                        }).into_any_element()
                    } else {
                        div().into_any_element()
                    })
                    .child(div().flex_1())
                    .child(div().text_size(px(10.)).text_color(rgb(MUTED)).child(format!("{body_len} 字节 · {source}"))),
            )
            .child(div().text_size(px(10.)).text_color(rgb(MUTED)).child(
                "导出会写入工作区 artifacts/ 目录；PPTX/DOCX/XLSX 的二进制文件需由服务端生成，本地导出的是文本内容。"
            ))
    }

    pub(crate) fn export_deliverable(
        &mut self,
        file: usize,
        revision: u32,
        window: &mut Window,
        cx: &mut Context<Workbench>,
    ) {
        let Some(d) = self.state.library.get(file).filter(|d| d.revision == revision).cloned() else {
            return;
        };
        let root = self.workspace_root();
        let dir = root.join("artifacts");
        if std::fs::create_dir_all(&dir).is_err() {
            self.set_notice("无法创建工作区 artifacts 目录", window, cx);
            return;
        }
        let mut name: String = d.name.chars()
            .map(|c| if c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '_') || !c.is_ascii() { c } else { '_' })
            .collect();
        if name.trim().is_empty() || name == "." || name == ".." {
            name = "artifact.txt".into();
        }
        let target = dir.join(format!("rev{revision}_{name}"));
        if let Err(err) = std::fs::write(&target, &d.body) {
            self.set_notice(&format!("导出失败：{err}"), window, cx);
            return;
        }
        let rel = format!("artifacts/rev{revision}_{name}");
        if let Some(item) = self.state.library.get_mut(file) {
            item.path = Some(rel.clone());
        }
        self.persist_store();
        self.set_notice(&format!("已导出到工作区：{rel}"), window, cx);
        cx.notify();
    }

    pub(crate) fn open_deliverable(
        &mut self,
        file: usize,
        revision: u32,
        window: &mut Window,
        cx: &mut Context<Workbench>,
    ) {
        let Some(rel) = self.state.library.get(file).filter(|d| d.revision == revision).and_then(|d| d.path.clone()) else {
            return;
        };
        let root = self.workspace_root();
        let path = if std::path::Path::new(&rel).is_absolute() {
            std::path::PathBuf::from(&rel)
        } else {
            root.join(&rel)
        };
        if !path.starts_with(&root) || !path.is_file() {
            self.set_notice("成果文件不存在或不在当前工作区内", window, cx);
            return;
        }
        let result = if cfg!(windows) {
            let mut cmd = std::process::Command::new("cmd");
            cmd.arg("/C").arg("start").arg("").arg(path.as_os_str());
            cmd.spawn().map(|_| ())
        } else if cfg!(target_os = "macos") {
            std::process::Command::new("open").arg(&path).spawn().map(|_| ())
        } else {
            std::process::Command::new("xdg-open").arg(&path).spawn().map(|_| ())
        };
        match result {
            Ok(()) => self.set_notice(&format!("已用系统默认程序打开：{rel}"), window, cx),
            Err(err) => self.set_notice(&format!("打开失败：{err}"), window, cx),
        }
    }

    fn skill_forge_form(&self, cx: &mut Context<Self>) -> Div {
        let name = self.skill_name_input.read(cx).value().to_string();
        let desc = self.skill_desc_input.read(cx).value().to_string();
        let name_check = agenticos_core::validate_skill_name(name.trim());
        let desc_check = agenticos_core::validate_skill_description(desc.trim());
        let (name_msg, name_color) = match &name_check {
            Ok(()) => ("名称符合官方规范（与保存目录同名）".to_string(), SUCCESS),
            Err(e) => (e.clone(), DANGER),
        };
        let desc_msg = match &desc_check {
            Ok(()) => format!("触发描述 {} / 1024 字 · 写得越具体，AI 自动调用越准", desc.trim().chars().count()),
            Err(e) => e.clone(),
        };
        let desc_color = if desc_check.is_ok() { MUTED } else { DANGER };
        let can_save = name_check.is_ok() && desc_check.is_ok();

        v()
            .gap_3()
            .text_size(px(12.))
            .child(
                div()
                    .text_size(px(11.))
                    .text_color(rgb(MUTED))
                    .whitespace_normal()
                    .child("已根据当前会话的执行轨迹自动生成 SKILL.md 草稿（敏感参数已脱敏）。保存后立即加入「已装技能」：AI 会按描述自动匹配调用 load_skill，你也可随时输入 /技能名 手动调用。"),
            )
            .child(section_label("技能名称 name（英文小写字母、数字、连字符）"))
            .child(
                v().gap_1()
                    .child(div().border_1().border_color(rgb(BORDER)).rounded(px(9.)).p_2().child(
                        Textarea::new(&self.skill_name_input).small().bordered(false).appearance(false).aria_label("技能名称"),
                    ))
                    .child(div().text_size(px(10.)).text_color(rgb(name_color)).child(name_msg)),
            )
            .child(section_label("触发描述 description（做什么 + 何时使用）"))
            .child(
                v().gap_1()
                    .child(div().border_1().border_color(rgb(BORDER)).rounded(px(9.)).p_2().child(
                        Textarea::new(&self.skill_desc_input).small().bordered(false).appearance(false).aria_label("技能描述"),
                    ))
                    .child(div().text_size(px(10.)).text_color(rgb(desc_color)).child(desc_msg)),
            )
            .child(section_label("保存范围"))
            .child(
                h().gap_2().children([(false, "仅当前工作区（团队共享目录）"), (true, "用户全局（所有工作区可用）")].into_iter().map(|(val, label)| {
                    let active = self.skill_scope_user == val;
                    btn_secondary(
                        format!("skill-scope-{val}"),
                        if active { format!("✓ {label}") } else { label.to_string() },
                        None,
                        cx,
                        move |this, _, _, cx| this.set_skill_scope_user(val, cx),
                    )
                })),
            )
            .child(section_label("标准操作流程正文（支持 {{参数名}} 占位说明）"))
            .child(
                v().id("skill-body-scroll").max_h(px(180.)).overflow_y_scroll().child(
                    div().border_1().border_color(rgb(BORDER)).rounded(px(9.)).p_2().child(
                        Textarea::new(&self.skill_body_input).small().bordered(false).appearance(false).aria_label("技能正文"),
                    ),
                ),
            )
            .child(
                h().justify_end()
                    .child(if can_save {
                        btn_primary("save-skill-submit", "保存并立即启用", Some(IconName::Check), cx, |this, _, w, cx| this.save_skill_from_form(w, cx)).into_any_element()
                    } else {
                        btn_secondary("save-skill-blocked", "请先修正名称/描述", None, cx, |this, _, _, cx| {
                            this.schedule_notice("请先按上方红字提示修正技能名称或描述", cx);
                        }).into_any_element()
                    }),
            )
    }

    fn transcript_viewer(&self, cx: &mut Context<Self>) -> Div {
        let mut list = v()
            .id("transcript-run-list")
            .max_h(px(150.))
            .overflow_y_scroll()
            .gap_1();
        if self.transcript_runs.is_empty() {
            list = list.child(div().py_3().text_size(px(12.)).text_color(rgb(MUTED)).child("当前工作区还没有本地轨迹。与 Agent 对话一次后会自动生成 JSONL 轨迹。"));
        }
        for (i, run) in self.transcript_runs.iter().take(10).enumerate() {
            let selected = i == self.transcript_selected;
            list = list.child(
                div()
                    .id(format!("transcript-item-{i}"))
                    .px_3()
                    .py_1p5()
                    .rounded(px(7.))
                    .flex()
                    .justify_between()
                    .items_center()
                    .cursor_pointer()
                    .bg(rgb(if selected { 0xeff6ff } else { SOFT_BG }))
                    .border_1()
                    .border_color(rgb(if selected { 0xbfdbfe } else { BORDER }))
                    .hover(|s| s.bg(rgb(HOVER)))
                    .on_click(cx.listener(move |this, _, _, cx| this.select_transcript(i, cx)))
                    .child(
                        div()
                            .text_size(px(11.))
                            .text_color(rgb(INK))
                            .child(format!("{} · {} · 事件 {} / 工具 {} / 错误 {}", run.session, run.run, run.events, run.tool_calls, run.errors)),
                    )
                    .child(
                        div()
                            .text_size(px(10.))
                            .text_color(rgb(if run.errors > 0 || run.interrupted { DANGER } else { SUCCESS }))
                            .child(if run.errors > 0 || run.interrupted { "中断/错误" } else { "正常" }),
                    ),
            );
        }

        let detail: Div = if self.transcript_compare {
            if let Some(diff) = &self.transcript_diff {
                let mut d = v().gap_2().child(div().text_size(px(11.5)).font_weight(semibold()).text_color(rgb(INK)).child(diff.summary.clone()));
                for s in &diff.removed_steps {
                    d = d.child(div().text_size(px(11.)).text_color(rgb(DANGER)).whitespace_normal().child(format!("- 减少：{s}")));
                }
                for s in &diff.added_steps {
                    d = d.child(div().text_size(px(11.)).text_color(rgb(SUCCESS)).whitespace_normal().child(format!("+ 新增：{s}")));
                }
                if diff.answer_changed {
                    d = d
                        .child(div().text_size(px(11.)).font_weight(semibold()).text_color(rgb(MUTED)).pt_1().child("上一次回复："))
                        .child(div().text_size(px(11.)).text_color(rgb(TEXT2)).whitespace_normal().child(diff.answer_left.clone()))
                        .child(div().text_size(px(11.)).font_weight(semibold()).text_color(rgb(MUTED)).pt_1().child("本次回复："))
                        .child(div().text_size(px(11.)).text_color(rgb(INK)).whitespace_normal().child(diff.answer_right.clone()));
                } else {
                    d = d.child(div().text_size(px(11.)).text_color(rgb(MUTED)).child("两次最终回复一致。"));
                }
                d
            } else {
                v().child(div().text_size(px(11.5)).text_color(rgb(MUTED)).child("没有更早的一次运行可用于对比。"))
            }
        } else if let Some(r) = &self.transcript_replay {
            let mut d = v()
                .gap_2()
                .child(div().text_size(px(11.)).text_color(rgb(MUTED)).child(format!("目标：{}（耗时 {}ms）", r.prompt, r.duration_ms)))
                .child(div().text_size(px(11.5)).font_weight(semibold()).text_color(rgb(INK)).child(format!("工具调用 {} 步", r.steps.len())));
            for step in &r.steps {
                let (mark, color) = match step.ok {
                    Some(true) => ("✓", SUCCESS),
                    Some(false) => ("✗", DANGER),
                    None => ("…", MUTED),
                };
                d = d.child(
                    v().px_2().py_1p5().rounded(px(6.)).bg(rgb(SOFT_BG)).gap_0p5()
                        .child(div().text_size(px(11.)).text_color(rgb(color)).child(format!("{mark} {}", step.tool)))
                        .child(div().text_size(px(10.)).text_color(rgb(MUTED)).whitespace_normal().child(step.args_summary.clone()))
                        .when(!step.output_summary.is_empty(), |v| v.child(div().text_size(px(10.)).text_color(rgb(TEXT2)).whitespace_normal().child(step.output_summary.clone()))),
                );
            }
            for err in &r.errors {
                d = d.child(div().text_size(px(11.)).text_color(rgb(DANGER)).whitespace_normal().child(format!("错误：{err}")));
            }
            if !r.answer.is_empty() {
                d = d
                    .child(div().text_size(px(11.)).font_weight(semibold()).text_color(rgb(MUTED)).pt_1().child("最终回复："))
                    .child(div().text_size(px(11.)).text_color(rgb(INK)).whitespace_normal().child(r.answer.clone()));
            }
            d
        } else {
            v().child(div().text_size(px(11.5)).text_color(rgb(MUTED)).child("未选中轨迹。"))
        };

        let has_earlier = self.transcript_selected + 1 < self.transcript_runs.len();
        v()
            .gap_3()
            .text_size(px(12.))
            .child(
                h().justify_between().items_center()
                    .child(div().text_size(px(11.)).text_color(rgb(MUTED)).child("选择一条历史运行查看回放；或开启对比查看它与上一次的工具链/回复差异。"))
                    .when(has_earlier, |row| {
                        row.child(btn_secondary(
                            "toggle-transcript-compare",
                            if self.transcript_compare { "关闭对比" } else { "与上一次对比" },
                            None,
                            cx,
                            |this, _, _, cx| this.toggle_transcript_compare(cx),
                        ))
                    }),
            )
            .child(list)
            .child(div().w_full().border_t_1().border_color(rgb(BORDER)).pt_2())
            .child(v().id("transcript-detail-scroll").max_h(px(320.)).overflow_y_scroll().child(detail))
    }

    fn local_checks_dialog(&self, cx: &mut Context<Self>) -> Div {
        let running_now = self.state.active
            .and_then(|i| self.state.threads.get(i))
            .map(|t| t.running())
            .unwrap_or(false);
        let mut specs_box = v().gap_1();
        if self.check_preview.is_empty() {
            specs_box = specs_box.child(div().text_size(px(11.5)).text_color(rgb(MUTED)).child("当前工作区未检测到检查项。放入 Cargo.toml / package.json / pytest 测试或 Makefile 后即可自动识别。"));
        } else {
            for s in &self.check_preview {
                specs_box = specs_box.child(div().text_size(px(11.)).text_color(rgb(TEXT2)).child(format!("• {s}")));
            }
        }

        let mut results_box = v().gap_2();
        if self.verifying {
            results_box = results_box.child(div().text_size(px(12.)).text_color(rgb(ACCENT)).child("正在本地沙箱内执行检查…"));
        }
        if let Some(report) = &self.verify_report {
            let summary_color = if report.failed == 0 { SUCCESS } else { DANGER };
            results_box = results_box.child(
                div().text_size(px(12.)).font_weight(semibold()).text_color(rgb(summary_color))
                    .child(format!("结果：通过 {} 项 / 失败 {} 项", report.passed, report.failed)),
            );
            for item in &report.results {
                let (mark, color) = if item.passed { ("✓", SUCCESS) } else { ("✗", DANGER) };
                let preview: String = item.output.chars().take(320).collect();
                results_box = results_box.child(
                    v().gap_1().p_2().rounded(px(8.)).bg(rgb(SOFT_BG))
                        .child(div().text_size(px(11.5)).text_color(rgb(color)).child(format!("{mark} {} ({})", item.name, item.command)))
                        .when(!preview.trim().is_empty(), |v| {
                            v.child(div().text_size(px(10.)).text_color(rgb(TEXT2)).whitespace_normal().child(preview))
                        }),
                );
            }
        }

        let run_enabled = !self.verifying && !running_now && !self.check_preview.is_empty();
        v()
            .gap_3()
            .text_size(px(12.))
            .child(
                div().text_size(px(11.)).text_color(rgb(MUTED)).whitespace_normal()
                    .child("所有检查命令均在本机桌面沙箱内执行，不调用云端沙箱。自动模式下，Agent 修改代码且本轮完成后会自动跑检查，发现失败时最多自动发起 2 轮修复。"),
            )
            .child(section_label("将执行的检查项"))
            .child(specs_box)
            .child(
                h().gap_2().items_center()
                    .child(if run_enabled {
                        btn_primary("run-checks-now", "立即运行检查", Some(IconName::ShieldCheck), cx, |this, _, _, cx| this.run_local_checks(false, cx)).into_any_element()
                    } else {
                        btn_secondary("run-checks-disabled", if running_now { "会话运行中（稍后验证）" } else { "立即运行检查" }, None, cx, |this, _, _, cx| {
                            if !this.verifying {
                                this.schedule_notice("请等待当前会话完成后再手动运行检查，或开启自动验证", cx);
                            }
                        }).into_any_element()
                    })
                    .child(btn_secondary(
                        "toggle-auto-verify",
                        if self.auto_verify { "自动检查修复：已开启（点击关闭）" } else { "自动检查修复：已关闭（点击开启）" },
                        None,
                        cx,
                        |this, _, _, cx| {
                            let next = !this.auto_verify;
                            this.set_auto_verify(next, cx);
                        },
                    )),
            )
            .child(div().w_full().border_t_1().border_color(rgb(BORDER)).pt_1())
            .child(v().id("checks-results-scroll").max_h(px(300.)).overflow_y_scroll().child(results_box))
    }

    pub(crate) fn workspace_root(&self) -> std::path::PathBuf {
        let index = self.state.composer.workspace.unwrap_or(0);
        self.state.workspaces.get(index)
            .map(|w| w.path.clone())
            .unwrap_or_else(|| std::env::current_dir().unwrap_or_else(|_| std::path::PathBuf::from(".")))
    }

    fn edit_approval_form(&self, cx: &mut Context<Self>) -> Div {
        v()
            .gap_4()
            .text_size(px(12.))
            .child(
                h()
                    .gap_2()
                    .p_3()
                    .rounded(px(10.))
                    .bg(rgb(0xfffbeb))
                    .border_1()
                    .border_color(rgb(0xfef3c7))
                    .child(icon(IconName::ShieldAlert, 14., WARNING))
                    .child(div().flex_1().text_size(px(11.5)).text_color(rgb(TEXT2)).whitespace_normal().child("修改参数后会重新提交服务端在线权限校验；越权参数仍会被拒绝。")),
            )
            .child(
                div()
                    .border_1()
                    .border_color(rgb(BORDER))
                    .rounded(px(10.))
                    .p_3()
                    .bg(rgb(SOFT_BG))
                    .font_family("Consolas")
                    .child(Textarea::new(&self.approval_args).small().bordered(false).appearance(false).aria_label("工具参数 JSON")),
            )
            .child(
                h()
                    .justify_end()
                    .gap_2()
                    .child(btn_ghost("approval-args-cancel", "取消", None, cx, |this, _, _, cx| {
                        this.dialog = None;
                        cx.notify();
                    }))
                    .child(btn_primary("approval-args-submit", "按此参数批准", Some(IconName::Check), cx, |this, _, w, cx| this.submit_approval_args(w, cx))),
            )
    }

    fn reject_approval_form(&self, cx: &mut Context<Self>) -> Div {
        v()
            .gap_4()
            .text_size(px(12.))
            .child(
                h()
                    .gap_2()
                    .p_3()
                    .rounded(px(10.))
                    .bg(rgb(SOFT_BG))
                    .border_1()
                    .border_color(rgb(BORDER))
                    .child(icon(IconName::ShieldAlert, 14., WARNING))
                    .child(div().flex_1().text_size(px(11.5)).text_color(rgb(TEXT2)).whitespace_normal().child(
                        "说明拒绝原因（可选），例如「只改配置文件，不要删文件」。理由会附在在线审批审计中。",
                    )),
            )
            .child(
                div()
                    .border_1()
                    .border_color(rgb(BORDER))
                    .rounded(px(10.))
                    .p_3()
                    .child(Textarea::new(&self.approval_response).small().bordered(false).appearance(false).aria_label("拒绝理由")),
            )
            .child(
                h()
                    .justify_end()
                    .gap_2()
                    .child(btn_secondary("reject-cancel", "取消", None, cx, |this, _, _, cx| {
                        this.dialog = None;
                        cx.notify();
                    }))
                    .child(btn_primary("reject-confirm", "确认拒绝", None, cx, |this, _, w, cx| {
                        this.commit_reject_approval(w, cx);
                    })),
            )
    }

    fn respond_approval_form(&self, cx: &mut Context<Self>) -> Div {
        v()
            .gap_4()
            .text_size(px(12.))
            .child(
                h()
                    .gap_2()
                    .p_3()
                    .rounded(px(10.))
                    .bg(rgb(SOFT_BG))
                    .border_1()
                    .border_color(rgb(BORDER))
                    .child(icon(IconName::Info, 14., TEXT2))
                    .child(div().flex_1().text_size(px(11.5)).text_color(rgb(TEXT2)).whitespace_normal().child("直接把你的答复交给模型，本次工具调用不会执行。")),
            )
            .child(
                div()
                    .border_1()
                    .border_color(rgb(BORDER))
                    .rounded(px(10.))
                    .p_3()
                    .child(Textarea::new(&self.approval_response).small().bordered(false).appearance(false).aria_label("代答内容")),
            )
            .child(
                h()
                    .justify_end()
                    .gap_2()
                    .child(btn_ghost("approval-respond-cancel", "取消", None, cx, |this, _, _, cx| {
                        this.dialog = None;
                        cx.notify();
                    }))
                    .child(btn_primary("approval-respond-submit", "发送答复", Some(IconName::ArrowUp), cx, |this, _, w, cx| this.submit_approval_response(w, cx))),
            )
    }

    fn workspace_picker(&self, cx: &mut Context<Self>) -> Div {
        let mut list = v().gap_2();
        for (i, ws) in self.state.workspaces.iter().enumerate() {
            let current = self.state.composer.workspace == Some(i);
            let name = ws.name.clone();
            let path = ws.path.to_string_lossy().into_owned();
            list = list.child(
                h()
                    .gap_3()
                    .items_center()
                    .px_3p5()
                    .py_2p5()
                    .rounded(px(10.))
                    .bg(rgb(SOFT_BG))
                    .border_1()
                    .border_color(rgb(BORDER))
                    .child(
                        v()
                            .flex_1()
                            .min_w_0()
                            .gap_0p5()
                            .child(div().text_size(px(12.)).font_weight(semibold()).text_color(rgb(INK)).child(name))
                            .child(div().text_size(px(10.5)).text_color(rgb(MUTED)).overflow_hidden().whitespace_nowrap().text_ellipsis().child(path)),
                    )
                    .child(if current {
                        div().text_size(px(11.)).text_color(rgb(SUCCESS)).child("当前").into_any_element()
                    } else {
                        btn_secondary(
                            format!("workspace-use-{i}"),
                            "切换",
                            None,
                            cx,
                            move |this, _, w, cx| this.select_workspace(i, w, cx),
                        )
                        .into_any_element()
                    }),
            );
        }
        v()
            .gap_3()
            .child(section_label("选择工作方式"))
            .child(
                h()
                    .gap_2()
                    .items_center()
                    .child(btn_primary(
                        "workspace-pick-folder",
                        "选择文件夹…",
                        Some(IconName::FolderOpen),
                        cx,
                        |this, _, w, cx| this.pick_workspace_folder(w, cx),
                    ))
                    .child(btn_secondary(
                        "workspace-clear",
                        "不选择工作区（纯对话）",
                        None,
                        cx,
                        |this, _, w, cx| this.clear_workspace(w, cx),
                    )),
            )
            .child(section_label("已保存的工作区"))
            .child(list)
            .child(
                div()
                    .text_size(px(11.))
                    .text_color(rgb(MUTED))
                    .whitespace_normal()
                    .child("选择文件夹后本地工具只在该目录内读写，每次调用仍由服务端在线鉴权；纯对话模式下本地文件工具被隔离，当前会话历史不受影响。"),
            )
    }

    fn rename_thread_form(&self, index: usize, cx: &mut Context<Self>) -> Div {
        v()
            .gap_3()
            .child(div().text_size(px(11.5)).text_color(rgb(TEXT2)).whitespace_normal().child("给这个会话起个更容易找回的名字："))
            .child(
                div()
                    .child(Textarea::new(&self.rename_input).small().bordered(true).aria_label("会话名称")),
            )
            .child(
                h()
                    .justify_end()
                    .gap_2()
                    .child(btn_secondary("rename-cancel", "取消", None, cx, |this, _, _, cx| {
                        this.dialog = None;
                        cx.notify();
                    }))
                    .child(btn_primary("rename-save", "保存", None, cx, move |this, _, w, cx| {
                        this.commit_rename_thread(index, w, cx);
                    })),
            )
    }

    fn new_workbench_form(&self, cx: &mut Context<Self>) -> Div {
        let mut list = v().gap_2p5();
        for template in crate::workbench::WorkbenchTemplate::ALL {
            let label = template.label().to_string();
            let desc = template.description().to_string();
            list = list.child(
                h()
                    .gap_3()
                    .items_center()
                    .px_3p5()
                    .py_3()
                    .rounded(px(11.))
                    .bg(rgb(SOFT_BG))
                    .border_1()
                    .border_color(rgb(BORDER))
                    .child(
                        v()
                            .flex_1()
                            .min_w_0()
                            .gap_1()
                            .child(div().text_size(px(12.5)).font_weight(semibold()).text_color(rgb(INK)).child(label))
                            .child(div().text_size(px(11.)).text_color(rgb(MUTED)).whitespace_normal().child(desc)),
                    )
                    .child(btn_primary(
                        format!("workbench-create-{template:?}"),
                        "创建",
                        None,
                        cx,
                        move |this, _, w, cx| this.create_new_workbench(template, w, cx),
                    )),
            );
        }
        v()
            .gap_3()
            .child(div().text_size(px(11.5)).text_color(rgb(TEXT2)).whitespace_normal().child(
                "选择模板后会在当前工作区的 workbenches/ 目录生成独立 HTML；创建后可用「本机打开」以浏览器独立窗口运行（仅 127.0.0.1），也可在对话中让 Agent 继续补全，或用「发布共享」提交到网页端审批流程。",
            ))
            .child(list)
    }

    fn settings(&self, cx: &mut Context<Self>) -> Div {
        let initial = self
            .user_name
            .chars()
            .next()
            .or_else(|| self.user_email.chars().next())
            .unwrap_or('A')
            .to_uppercase()
            .collect::<String>();
        let info_card = |glyph: IconName, title: String, desc: String| -> Div {
            h()
                .items_start()
                .gap_3()
                .p_3p5()
                .rounded(px(11.))
                .bg(rgb(SOFT_BG))
                .border_1()
                .border_color(rgb(BORDER))
                .child(
                    div()
                        .w(px(30.))
                        .h(px(30.))
                        .rounded(px(8.))
                        .bg(rgb(0xffffff))
                        .border_1()
                        .border_color(rgb(BORDER))
                        .flex()
                        .items_center()
                        .justify_center()
                        .flex_shrink_0()
                        .child(icon(glyph, 14., TEXT2)),
                )
                .child(
                    v()
                        .flex_1()
                        .min_w_0()
                        .gap_1()
                        .child(div().text_size(px(12.)).font_weight(semibold()).text_color(rgb(INK)).child(title))
                        .child(div().text_size(px(11.)).text_color(rgb(MUTED)).whitespace_normal().child(desc)),
                )
        };

        v()
            .gap_4()
            .child(section_label("账号与连接"))
            .child(
                h()
                    .items_center()
                    .gap_3()
                    .p_3p5()
                    .rounded(px(12.))
                    .bg(rgb(0xffffff))
                    .border_1()
                    .border_color(rgb(BORDER))
                    .child(
                        div()
                            .w(px(38.))
                            .h(px(38.))
                            .rounded_full()
                            .bg(rgb(crate::ACTION))
                            .text_color(rgb(0xffffff))
                            .flex()
                            .items_center()
                            .justify_center()
                            .text_size(px(14.))
                            .font_weight(semibold())
                            .child(initial),
                    )
                    .child(
                        v()
                            .flex_1()
                            .min_w_0()
                            .gap_1()
                            .child(div().text_size(px(12.5)).font_weight(semibold()).text_color(rgb(INK)).overflow_hidden().whitespace_nowrap().text_ellipsis().child(self.user_name.clone()))
                            .child(div().text_size(px(11.)).text_color(rgb(MUTED)).overflow_hidden().whitespace_nowrap().text_ellipsis().child(self.user_email.clone())),
                    )
                    .child(tag("● 在线鉴权中", 0xf0fdf4, SUCCESS)),
            )
            .when(self.authenticated(), |d| {
                d.child(
                    h()
                        .justify_end()
                        .child(btn_danger_ghost("do-logout", "退出当前账号", IconName::LogOut, cx, |this, _, w, cx| this.logout(w, cx))),
                )
            })
            .child(section_label("显示密度"))
            .child(
                h()
                    .gap_2()
                    .children([Verbosity::Compact, Verbosity::Standard, Verbosity::Detailed].into_iter().map(|mode| {
                        let active = self.state.verbosity == mode;
                        div()
                            .id(format!("verbosity-{:?}", mode))
                            .flex_1()
                            .py_2()
                            .rounded(px(9.))
                            .cursor_pointer()
                            .text_align(TextAlign::Center)
                            .text_size(px(11.5))
                            .font_weight(if active { FontWeight::MEDIUM } else { FontWeight::NORMAL })
                            .text_color(rgb(if active { ACCENT } else { TEXT2 }))
                            .bg(rgb(if active { 0xeff6ff } else { SOFT_BG }))
                            .border_1()
                            .border_color(rgb(if active { 0xbfdbfe } else { BORDER }))
                            .hover(|s| s.bg(rgb(HOVER)))
                            .on_click(cx.listener(move |this, _, _, cx| this.set_verbosity(mode, cx)))
                            .child(mode.label())
                    })),
            )
            .child(
                div()
                    .text_size(px(10.5))
                    .text_color(rgb(MUTED))
                    .whitespace_normal()
                    .child("精简只显示结论；标准把思考与工具收成可展开摘要；详细默认展开全部细节。"),
            )
            .child(section_label("本地沙箱（纯本机执行 · 不调用云端沙箱）"))
            .child(
                h()
                    .gap_2()
                    .children([SandboxMode::Standard, SandboxMode::Strict].into_iter().map(|mode| {
                        let active = self.sandbox_mode == mode;
                        let label = if mode == SandboxMode::Strict { "严格 · 命令白名单" } else { "标准 · 工作区隔离" };
                        div()
                            .id(format!("sandbox-{:?}", mode))
                            .flex_1()
                            .py_2()
                            .rounded(px(9.))
                            .cursor_pointer()
                            .text_align(TextAlign::Center)
                            .text_size(px(11.5))
                            .font_weight(if active { FontWeight::MEDIUM } else { FontWeight::NORMAL })
                            .text_color(rgb(if active { ACCENT } else { TEXT2 }))
                            .bg(rgb(if active { 0xeff6ff } else { SOFT_BG }))
                            .border_1()
                            .border_color(rgb(if active { 0xbfdbfe } else { BORDER }))
                            .hover(|s| s.bg(rgb(HOVER)))
                            .on_click(cx.listener(move |this, _, _, cx| this.set_sandbox_mode(mode, cx)))
                            .child(label)
                    })),
            )
            .child(
                div()
                    .text_size(px(10.5))
                    .text_color(rgb(MUTED))
                    .whitespace_normal()
                    .child("路径越界与符号链接逃逸、危险命令、单次写入与输出大小、命令超时均在桌面本地拦截；严格模式额外限制可执行文件白名单。"),
            )
            .child(section_label("后台运行与快捷唤起"))
            .child(
                h()
                    .gap_2()
                    .child(btn_secondary(
                        "toggle-minimize-to-tray",
                        if self.minimize_to_tray { "最小化到托盘：开（点击关闭）" } else { "最小化到托盘：关（点击开启）" },
                        None,
                        cx,
                        |this, _, _, cx| {
                            let next = !this.minimize_to_tray;
                            this.set_minimize_to_tray(next, cx);
                        },
                    ))
                    .child(btn_secondary(
                        "toggle-global-hotkey",
                        if self.hotkey_enabled { "热键 Ctrl+Shift+Space：开" } else { "热键 Ctrl+Shift+Space：关" },
                        None,
                        cx,
                        |this, _, _, cx| {
                            let next = !this.hotkey_enabled;
                            this.set_hotkey_enabled(next, cx);
                        },
                    )),
            )
            .child(section_label("模型容错 · 备选模型链"))
            .child(
                v()
                    .gap_2()
                    .child(
                        div()
                            .border_1()
                            .border_color(rgb(BORDER))
                            .rounded(px(10.))
                            .p_2()
                            .child(Textarea::new(&self.fallback_input).small().bordered(false).appearance(false).aria_label("备选模型")),
                    )
                    .child(
                        h()
                            .justify_between()
                            .items_center()
                            .child(
                                div()
                                    .text_size(px(10.5))
                                    .text_color(rgb(MUTED))
                                    .whitespace_normal()
                                    .child("主模型失败且尚未产生输出时自动切换备选模型（仍走服务端模型网关与配额）。逗号分隔，可用 /resume 断点续跑。"),
                            )
                            .child(btn_secondary("save-fallback-models", "保存备选模型", None, cx, |this, _, _, cx| this.save_fallback_models(cx))),
                    ),
            )
            .child(section_label("模型与存储"))
            .child(info_card(
                IconName::Cpu,
                format!("主模型：{}", self.state.composer.model),
                "主模型由服务端统一配置并自动同步，直接消耗服务端账号的完整配额。".into(),
            ))
            .child(info_card(
                IconName::HardDrive,
                "本地 SQLite 隔离存储".into(),
                "对话与工作区偏好保存在本机 %LOCALAPPDATA%\\AgenticOS\\desktop.db，按账号隔离，不与云端 MySQL 混用。".into(),
            ))
            .child(info_card(
                IconName::ShieldCheck,
                "本地沙箱 · 云端权限权威".into(),
                "ADK-Rust 本地运行时 + 纯本地沙箱（路径/命令/输出/超时护栏），不调用云端沙箱；每次工具调用仍经服务端在线鉴权与审计。".into(),
            ))
            .child({
                let runs = list_transcripts(&self.workspace_root());
                let errors: usize = runs.iter().map(|r| r.errors).sum();
                let events: usize = runs.iter().map(|r| r.events).sum();
                info_card(
                    IconName::Info,
                    format!("本地运行轨迹：{} 次 / {} 条事件", runs.len(), events),
                    format!("错误 {} 条；JSONL 落盘于工作区 .agenticos/transcripts，可离线回放与评测，单文件上限 8 MiB。", errors),
                )
            })
            .child(
                div()
                    .pt_1()
                    .text_size(px(10.))
                    .text_color(rgb(MUTED))
                    .child("AgenticOS Desktop · GPUI 0.3 原生渲染"),
            )
    }

    fn help(&self) -> Div {
        let steps = [
            (IconName::Globe, "网页登录，自动回跳", "点击「使用网页登录」在浏览器完成授权，客户端自动同步主模型与角色权限。"),
            (IconName::SquarePen, "发起本机任务", "首页输入任务，权限档位、工作区与运行方式在输入框内切换；Ctrl+N 新对话，Ctrl+B 收起侧栏。"),
            (IconName::ShieldCheck, "在线审批与鉴权", "敏感工具会弹出审批卡，可批准、改参、代答或拒绝；每次工具调用都经云端在线鉴权。"),
            (IconName::Blocks, "按需安装插件", "在「插件与技能」查看角色可用的 Skill 与 MCP 目录，安装后由本机运行时加载。"),
        ];
        v().gap_3().children(steps.into_iter().map(|(glyph, title, desc)| {
            h()
                .items_start()
                .gap_3()
                .p_3()
                .rounded(px(11.))
                .bg(rgb(SOFT_BG))
                .border_1()
                .border_color(rgb(BORDER))
                .child(
                    div()
                        .w(px(32.))
                        .h(px(32.))
                        .rounded(px(9.))
                        .bg(rgb(0xffffff))
                        .border_1()
                        .border_color(rgb(BORDER))
                        .flex()
                        .items_center()
                        .justify_center()
                        .flex_shrink_0()
                        .child(icon(glyph, 15., INK)),
                )
                .child(
                    v()
                        .flex_1()
                        .min_w_0()
                        .gap_1()
                        .child(div().text_size(px(12.5)).font_weight(semibold()).text_color(rgb(INK)).child(title))
                        .child(div().text_size(px(11.5)).text_color(rgb(MUTED)).whitespace_normal().child(desc)),
                )
        }))
    }
}
