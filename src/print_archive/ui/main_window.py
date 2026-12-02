from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, timedelta
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_foreign("cairo")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk

from .. import APP_NAME
from ..core.preview import render_pdf_page
from ..core.preferences import AppPreferencesStore
from ..core.preview_view import (
    MAX_ZOOM_PERCENT,
    MIN_ZOOM_PERCENT,
    ZOOM_STEP_PERCENT,
    fit_zoom_percent,
    normalize_rotation,
    stepped_zoom,
    zoomed_dimensions,
)
from ..models import PreparedJob, PrintJob, ReprintResult
from ..util.async_runner import AsyncRunner
from ..util.i18n import _
from .about import show_about_dialog
from .authentication import CupsAuthenticationDialog
from .dialogs import confirm, show_message
from .printer_filter import PrinterFilterMenu
from .reprint_dialog import ReprintDialog
from .settings import SettingsWindow
from .widgets import labeled_button


FILTERS = ("All jobs", "Completed", "Active", "Canceled or aborted")


def _translation_markers() -> tuple[str, ...]:
    """Keep dynamic filter and IPP-state labels visible to xgettext."""
    return (
        _("All jobs"),
        _("Completed"),
        _("Active"),
        _("Canceled or aborted"),
        _("Waiting"),
        _("Held"),
        _("Printing"),
        _("Stopped"),
        _("Canceled"),
        _("Aborted"),
    )


class MainWindow(Adw.ApplicationWindow):
    def __init__(
        self,
        application: Gtk.Application,
        service: object | None,
        runner: AsyncRunner,
        *,
        preferences: AppPreferencesStore,
        startup_error: str | None = None,
    ) -> None:
        super().__init__(application=application, title=APP_NAME)
        self.set_default_size(1120, 720)
        self.service = service
        self.runner = runner
        self.preferences = preferences
        self.settings_window: SettingsWindow | None = None
        self.jobs: list[PrintJob] = []
        self._jobs_initialized = False
        self._jobs_by_id: dict[int, PrintJob] = {}
        self._updating_job_model = False
        self._job_search_text: dict[int, str] = {}
        self._prepared_cache: dict[int, PreparedJob] = {}
        self._postscript_conversions: set[int] = set()
        self.current_job: PrintJob | None = None
        self.current_prepared: PreparedJob | None = None
        self.current_page = 1
        self._selection_generation = 0
        self._refresh_in_progress = False
        self._cups_restart_in_progress = False
        self._refresh_timer: int | None = None
        self._preview_source_pixbuf: GdkPixbuf.Pixbuf | None = None
        self._preview_rotated_pixbuf: GdkPixbuf.Pixbuf | None = None
        self._preview_rotation = 0
        self._preview_zoom_percent = 100.0
        self._preview_fit = True
        self._preview_zoom_updating = False
        self._preview_resize_source: int | None = None
        self._preview_scroll_restore_source: int | None = None
        self._preview_viewport_size = (0, 0)
        self._preview_drag_start = (0.0, 0.0)
        self.authentication: CupsAuthenticationDialog | None = None
        if self.service is not None:
            self.authentication = CupsAuthenticationDialog(self)
            self.service.set_auth_provider(self.authentication.request_credentials)

        self.toast_overlay = Adw.ToastOverlay()
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=APP_NAME))
        toolbar.add_top_bar(header)

        refresh = Gtk.Button(
            icon_name="pycups-view-refresh-symbolic",
            tooltip_text=_("Refresh (Ctrl+R)"),
        )
        refresh.set_action_name("app.refresh")
        header.pack_start(refresh)

        menu_model = Gio.Menu()
        menu_model.append(_("Settings"), "app.settings")
        menu_model.append(_("Welcome and initial setup"), "app.onboarding")
        menu_model.append(_("Check for updates"), "app.check-update")
        menu_model.append(_("About {app_name}").format(app_name=APP_NAME), "app.about")
        menu_model.append(_("Quit"), "app.quit")
        menu = Gtk.MenuButton(
            icon_name="pycups-open-menu-symbolic",
            tooltip_text=_("Main menu"),
            menu_model=menu_model,
        )
        header.pack_end(menu)

        toolbar.set_content(self._build_content())
        self.toast_overlay.set_child(toolbar)
        self.set_content(self.toast_overlay)

        if startup_error:
            self._show_startup_error(startup_error)
        else:
            self.refresh()
            self._refresh_timer = GLib.timeout_add_seconds(10, self._auto_refresh)
            self.connect("close-request", self._closing)

    def _build_content(self) -> Gtk.Widget:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        filters = Gtk.Box(spacing=8)
        filters.set_margin_top(12)
        filters.set_margin_bottom(12)
        filters.set_margin_start(12)
        filters.set_margin_end(12)
        self.search = Gtk.SearchEntry(
            hexpand=True,
            placeholder_text=_("Search by name, user, printer, or job number"),
        )
        self.search.connect("search-changed", self._filters_changed)
        filters.append(self.search)

        self.printer_filter = PrinterFilterMenu(self._filters_changed)
        filters.append(self.printer_filter.button)

        self.filter_dropdown = Gtk.DropDown.new_from_strings([_(label) for label in FILTERS])
        self.filter_dropdown.set_tooltip_text(_("Filter by job state"))
        self.filter_dropdown.connect(
            "notify::selected", self._filters_changed
        )
        filters.append(self.filter_dropdown)
        filters.append(self._build_date_filter())
        root.append(filters)

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True)
        paned.set_position(430)
        paned.set_resize_start_child(True)
        paned.set_shrink_start_child(False)
        paned.set_resize_end_child(True)
        paned.set_shrink_end_child(False)
        paned.set_start_child(self._build_job_browser())
        paned.set_end_child(self._build_details())
        root.append(paned)
        paned.set_vexpand(True)
        return root

    def _build_job_browser(self) -> Gtk.Widget:
        self.list_stack = Gtk.Stack()
        self.list_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        self.job_items = Gtk.StringList.new([])
        self.job_selection = Gtk.SingleSelection.new(None)
        self.job_selection.set_autoselect(False)
        self.job_selection.set_can_unselect(True)
        self.job_selection.set_model(self.job_items)
        self.job_selection.connect("notify::selected-item", self._job_selected)
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup_job_row)
        factory.connect("bind", self._bind_job_row)
        self.job_list = Gtk.ListView.new(self.job_selection, factory)
        self.job_list.add_css_class("rich-list")
        self.job_list.set_show_separators(True)
        scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroller.set_margin_start(12)
        scroller.set_margin_end(6)
        scroller.set_margin_bottom(12)
        scroller.set_child(self.job_list)
        self.list_stack.add_named(scroller, "jobs")

        loading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        loading_box.set_valign(Gtk.Align.CENTER)
        spinner = Gtk.Spinner(spinning=True, width_request=32, height_request=32)
        spinner.set_halign(Gtk.Align.CENTER)
        loading_box.append(spinner)
        loading_box.append(Gtk.Label(label=_("Loading print history…"), css_classes=["dim-label"]))
        self.list_stack.add_named(loading_box, "loading")

        self.empty_page = Adw.StatusPage(
            icon_name="pycups-printer-symbolic",
            title=_("No print jobs"),
            description=_("Jobs retained by the local CUPS service will appear here."),
        )
        self.list_stack.add_named(self.empty_page, "empty")
        return self.list_stack

    def _build_details(self) -> Gtk.Widget:
        self.detail_stack = Gtk.Stack()
        self.detail_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        welcome = Adw.StatusPage(
            icon_name="pycups-document-print-preview-symbolic",
            title=_("Select a print job"),
            description=_("Preview its retained file, export it, or reprint all or selected PDF pages."),
        )
        self.detail_stack.add_named(welcome, "welcome")

        self.detail_error = Adw.StatusPage(
            icon_name="pycups-dialog-error-symbolic",
            title=_("Print service unavailable"),
        )
        self.detail_stack.add_named(self.detail_error, "error")

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        self.detail_title = Gtk.Label(
            xalign=0,
            ellipsize=3,
            selectable=True,
            css_classes=["title-2"],
        )
        content.append(self.detail_title)
        self.detail_meta = Gtk.Label(xalign=0, wrap=True, selectable=True, css_classes=["dim-label"])
        content.append(self.detail_meta)

        self.preview_stack = Gtk.Stack(vexpand=True, hexpand=True)
        self.preview_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        preview_loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        preview_loading.set_valign(Gtk.Align.CENTER)
        preview_spinner = Gtk.Spinner(spinning=True, width_request=32, height_request=32)
        preview_spinner.set_halign(Gtk.Align.CENTER)
        preview_loading.append(preview_spinner)
        self.preview_loading_label = Gtk.Label(
            label=_("Retrieving the retained file…"),
            css_classes=["dim-label"],
        )
        preview_loading.append(self.preview_loading_label)
        self.preview_stack.add_named(preview_loading, "loading")

        self.preview_picture = Gtk.DrawingArea(
            content_width=1,
            content_height=1,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
            tooltip_text=_(
                "Use the mouse wheel to zoom; drag to move an enlarged preview."
            ),
        )
        self.preview_picture.set_draw_func(self._draw_preview)
        self.preview_canvas = Gtk.Box(
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
            hexpand=True,
            vexpand=True,
        )
        self.preview_canvas.set_margin_top(12)
        self.preview_canvas.set_margin_bottom(12)
        self.preview_canvas.set_margin_start(12)
        self.preview_canvas.set_margin_end(12)
        self.preview_canvas.append(self.preview_picture)
        self.preview_scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        self.preview_scroller.set_child(self.preview_canvas)

        scroll_zoom = Gtk.EventControllerScroll.new(
            Gtk.EventControllerScrollFlags.VERTICAL
            | Gtk.EventControllerScrollFlags.DISCRETE
        )
        scroll_zoom.connect("scroll", self._preview_scrolled)
        self.preview_scroller.add_controller(scroll_zoom)

        drag = Gtk.GestureDrag.new()
        drag.connect("drag-begin", self._preview_drag_begin)
        drag.connect("drag-update", self._preview_drag_update)
        drag.connect("drag-end", self._preview_drag_end)
        # Keep drag coordinates relative to the fixed viewport. Attaching this
        # gesture to the moving picture feeds each scroll adjustment back into
        # Gtk.GestureDrag's offsets and makes the preview jitter.
        self.preview_scroller.add_controller(drag)

        preview_container = Gtk.Overlay(vexpand=True, hexpand=True)
        preview_container.set_child(self.preview_scroller)
        resize_observer = Gtk.DrawingArea(
            can_target=False,
            hexpand=True,
            vexpand=True,
        )
        resize_observer.connect("resize", self._preview_view_resized)
        preview_container.add_overlay(resize_observer)
        self.preview_stack.add_named(preview_container, "picture")

        self.text_buffer = Gtk.TextBuffer()
        text_view = Gtk.TextView(
            buffer=self.text_buffer,
            editable=False,
            cursor_visible=False,
            monospace=True,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            left_margin=12,
            right_margin=12,
            top_margin=12,
            bottom_margin=12,
        )
        text_scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        text_scroller.set_child(text_view)
        self.preview_stack.add_named(text_scroller, "text")

        self.preview_status = Adw.StatusPage(
            icon_name="pycups-document-print-symbolic",
            title=_("Preview unavailable"),
        )
        self.preview_stack.add_named(self.preview_status, "status")

        self.postscript_status = Adw.StatusPage(
            icon_name="pycups-document-print-preview-symbolic",
            title=_("PostScript preview"),
            description=_(
                "Convert this retained PostScript job to a temporary PDF to preview it. "
                "The original spool file is not changed."
            ),
        )
        self.postscript_convert_button = labeled_button(
            _("Convert and preview"),
            "pycups-document-send-symbolic",
            halign=Gtk.Align.CENTER,
            css_classes=["suggested-action"],
        )
        self.postscript_convert_button.connect(
            "clicked", self._convert_current_postscript
        )
        self.postscript_status.set_child(self.postscript_convert_button)
        self.preview_stack.add_named(self.postscript_status, "postscript")
        content.append(self.preview_stack)

        self.preview_controls = Gtk.Box(
            spacing=6,
            halign=Gtk.Align.CENTER,
            visible=False,
        )
        rotate_left = Gtk.Button(
            icon_name="pycups-object-rotate-left-symbolic",
            tooltip_text=_("Rotate preview left"),
        )
        rotate_left.connect("clicked", lambda _button: self._rotate_preview(-90))
        self.preview_controls.append(rotate_left)
        rotate_right = Gtk.Button(
            icon_name="pycups-object-rotate-right-symbolic",
            tooltip_text=_("Rotate preview right"),
        )
        rotate_right.connect("clicked", lambda _button: self._rotate_preview(90))
        self.preview_controls.append(rotate_right)

        separator = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        separator.set_margin_top(6)
        separator.set_margin_bottom(6)
        self.preview_controls.append(separator)

        zoom_out = Gtk.Button(
            icon_name="pycups-zoom-out-symbolic",
            tooltip_text=_("Zoom out"),
        )
        zoom_out.connect("clicked", lambda _button: self._step_preview_zoom(-1))
        self.preview_controls.append(zoom_out)
        zoom_adjustment = Gtk.Adjustment(
            value=100,
            lower=MIN_ZOOM_PERCENT,
            upper=MAX_ZOOM_PERCENT,
            step_increment=ZOOM_STEP_PERCENT,
            page_increment=25,
        )
        self.preview_zoom = Gtk.SpinButton(
            adjustment=zoom_adjustment,
            digits=0,
            numeric=True,
            width_chars=4,
            tooltip_text=_("Zoom percentage"),
        )
        self.preview_zoom.set_update_policy(Gtk.SpinButtonUpdatePolicy.IF_VALID)
        self.preview_zoom.connect("value-changed", self._preview_zoom_changed)
        self.preview_controls.append(self.preview_zoom)
        self.preview_controls.append(Gtk.Label(label="%", css_classes=["dim-label"]))
        zoom_in = Gtk.Button(
            icon_name="pycups-zoom-in-symbolic",
            tooltip_text=_("Zoom in"),
        )
        zoom_in.connect("clicked", lambda _button: self._step_preview_zoom(1))
        self.preview_controls.append(zoom_in)
        fit = Gtk.Button(
            icon_name="pycups-zoom-fit-best-symbolic",
            tooltip_text=_("Fit preview to window"),
        )
        fit.connect("clicked", lambda _button: self._fit_preview())
        self.preview_controls.append(fit)
        actual_size = labeled_button(
            _("100%"),
            "pycups-zoom-original-symbolic",
            tooltip_text=_("Show preview at actual pixel size"),
        )
        actual_size.connect("clicked", lambda _button: self._set_actual_preview_size())
        self.preview_controls.append(actual_size)

        self.page_separator = Gtk.Separator(
            orientation=Gtk.Orientation.VERTICAL,
            visible=False,
        )
        self.page_separator.set_margin_top(6)
        self.page_separator.set_margin_bottom(6)
        self.preview_controls.append(self.page_separator)

        self.page_controls = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        self.previous_page = Gtk.Button(icon_name="pycups-go-previous-symbolic", tooltip_text=_("Previous page"))
        self.previous_page.connect("clicked", lambda _button: self._show_pdf_page(self.current_page - 1))
        self.page_controls.append(self.previous_page)
        self.page_label = Gtk.Label(label=_("Page 1 of 1"))
        self.page_controls.append(self.page_label)
        self.next_page = Gtk.Button(icon_name="pycups-go-next-symbolic", tooltip_text=_("Next page"))
        self.next_page.connect("clicked", lambda _button: self._show_pdf_page(self.current_page + 1))
        self.page_controls.append(self.next_page)
        self.page_controls.set_visible(False)
        self.preview_controls.append(self.page_controls)
        content.append(self.preview_controls)

        actions = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        self.delete_button = Gtk.Button(
            icon_name="pycups-user-trash-symbolic",
            tooltip_text=_("Permanently delete this retained job"),
            css_classes=["destructive-action"],
        )
        self.delete_button.connect("clicked", self._confirm_delete)
        actions.append(self.delete_button)
        self.export_button = labeled_button(
            _("Export original"),
            "pycups-document-save-symbolic",
            sensitive=False,
        )
        self.export_button.connect("clicked", self._export)
        actions.append(self.export_button)
        self.reprint_button = labeled_button(
            _("Reprint"),
            "pycups-document-print-symbolic",
            sensitive=False,
            css_classes=["suggested-action"],
        )
        self.reprint_button.connect("clicked", self._open_reprint)
        actions.append(self.reprint_button)
        content.append(actions)

        self.detail_stack.add_named(content, "details")
        self.detail_stack.set_visible_child_name("welcome")
        return self.detail_stack

    def refresh(self) -> None:
        if (
            self.service is None
            or self._refresh_in_progress
            or self._cups_restart_in_progress
        ):
            return
        self._refresh_in_progress = True
        if not self.jobs:
            self.list_stack.set_visible_child_name("loading")
        self.runner.submit(self.service.list_jobs, self._jobs_loaded, self._jobs_failed)

    def _jobs_loaded(self, jobs: list[PrintJob]) -> None:
        self._refresh_in_progress = False
        if self._cups_restart_in_progress:
            return
        if self._jobs_initialized and jobs == self.jobs:
            # CUPS is polled periodically. Avoid destroying and rebuilding
            # hundreds of GTK widgets when no job metadata actually changed.
            self.list_stack.set_visible_child_name("jobs" if jobs else "empty")
            return
        self._jobs_by_id = {job.job_id: job for job in jobs}
        self.jobs = jobs
        self._jobs_initialized = True
        self._job_search_text = {
            job.job_id: " ".join(
                (str(job.job_id), job.title, job.user, job.printer, job.state_label)
            ).casefold()
            for job in jobs
        }
        self.printer_filter.update_printers([job.printer for job in jobs])
        self._filters_changed()
        self.list_stack.set_visible_child_name("jobs" if jobs else "empty")

    def _jobs_failed(self, error: BaseException) -> None:
        self._refresh_in_progress = False
        if self._cups_restart_in_progress:
            return
        self.empty_page.set_title(_("Could not load print history"))
        self.empty_page.set_description(str(error))
        self.empty_page.set_icon_name("pycups-dialog-error-symbolic")
        self.list_stack.set_visible_child_name("empty")
        self.detail_error.set_description(str(error))
        self.detail_stack.set_visible_child_name("error")

    def _show_startup_error(self, error: str) -> None:
        self.empty_page.set_title(_("Print service unavailable"))
        self.empty_page.set_description(error)
        self.empty_page.set_icon_name("pycups-dialog-error-symbolic")
        self.list_stack.set_visible_child_name("empty")
        self.detail_error.set_description(error)
        self.detail_stack.set_visible_child_name("error")

    def _setup_job_row(self, _factory, item: Gtk.ListItem) -> None:
        row = Adw.ActionRow(icon_name="pycups-document-print-symbolic", use_markup=False)
        row.status_label = Gtk.Label(valign=Gtk.Align.CENTER, css_classes=["caption"])
        row.add_suffix(row.status_label)
        item.set_child(row)

    def _bind_job_row(self, _factory, item: Gtk.ListItem) -> None:
        job = self._jobs_by_id[int(item.get_item().get_string())]
        row = item.get_child()
        date = _format_date(job.date)
        pages = (
            _("{count} pages").format(count=job.pages)
            if job.pages is not None
            else _("page count unknown")
        )
        row.set_title(job.title)
        row.set_subtitle(
            f"#{job.job_id} · {date}\n{job.printer} · {job.user} · {pages}"
        )
        row.status_label.set_text(_(job.state_label))

    def _matches_job(self, job: PrintJob, query: str, selected_filter: int) -> bool:
        haystack = self._job_search_text.get(job.job_id, "")
        if query and query not in haystack:
            return False
        if not self.printer_filter.matches(job.printer):
            return False
        if selected_filter == 1:
            return job.state == 9
        if selected_filter == 2:
            return job.state in {3, 4, 5, 6}
        if selected_filter == 3:
            return job.state in {7, 8}
        return True

    def _job_dates(self) -> set[date]:
        return {job.date.date() for job in self.jobs if job.date is not None}

    def _build_date_filter(self) -> Gtk.MenuButton:
        self._date_range: tuple[date, date] | None = None
        self._recent_days: int | None = None
        self.date_filter = Gtk.MenuButton(label=_("All dates"))
        self.date_filter.set_tooltip_text(_("Filter by job date"))
        popover = Gtk.Popover()
        self.date_filter.set_popover(popover)
        popover.connect("show", self._populate_date_filter)
        return self.date_filter

    def _populate_date_filter(self, popover: Gtk.Popover) -> None:
        available = self._job_dates()
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for edge in ("top", "bottom", "start", "end"):
            panel.set_property(f"margin-{edge}", 12)
        popover.set_child(panel)

        clear = Gtk.Button(label=_("All dates"))
        clear.connect("clicked", lambda _button: self._apply_date_filter(_("All dates")))
        panel.append(clear)
        if not available:
            panel.append(Gtk.Label(label=_("No jobs with dates")))
            return

        oldest, newest = min(available), max(available)
        span = (newest - oldest).days + 1
        shortcuts = Gtk.Box(spacing=6, homogeneous=True)
        panel.append(shortcuts)
        for days in sorted({(span * part + 2) // 3 for part in (1, 2, 3)}):
            label = _("Last {days} days").format(days=days) if days > 1 else _("Last day")
            button = Gtk.Button(label=label)
            button.connect("clicked", lambda _button, days=days, label=label:
                           self._apply_date_filter(label, recent_days=days))
            shortcuts.append(button)

        header = Gtk.Box(spacing=6)
        previous = Gtk.Button(icon_name="pycups-go-previous-symbolic", tooltip_text=_("Previous month"))
        following = Gtk.Button(icon_name="pycups-go-next-symbolic", tooltip_text=_("Next month"))
        month_label = Gtk.Label(hexpand=True)
        for widget in (previous, month_label, following):
            header.append(widget)
        panel.append(header)
        grid = Gtk.Grid(column_homogeneous=True, row_spacing=3, column_spacing=3)
        panel.append(grid)
        hint = Gtk.Label(label=_("Choose the first day"), wrap=True)
        panel.append(hint)
        month = (self._date_range[0] if self._date_range else newest).replace(day=1)
        first_month, last_month = oldest.replace(day=1), newest.replace(day=1)
        month = min(max(month, first_month), last_month)
        anchor: date | None = None
        day_buttons: dict[date, Gtk.Button] = {}
        colors = Gtk.CssProvider()
        colors.load_from_data(b"""
            button.range-endpoint {
                background: #b6450b;
                color: #ffffff;
            }
            button.range-interior {
                background: alpha(#f07824, 0.28);
            }
        """)

        def highlight(target: date | None = None) -> None:
            bounds = sorted((anchor, target or anchor)) if anchor is not None else None
            for day, button in day_buttons.items():
                button.remove_css_class("range-endpoint")
                button.remove_css_class("range-interior")
                if bounds and day in bounds:
                    button.add_css_class("range-endpoint")
                elif bounds and bounds[0] < day < bounds[1]:
                    button.add_css_class("range-interior")

        def choose(_button: Gtk.Button, day: date) -> None:
            nonlocal anchor
            current_dates = self._job_dates()
            if day not in current_dates:
                self._populate_date_filter(popover)
                return
            if anchor is None or anchor not in current_dates:
                anchor = day
                highlight()
                hint.set_label(_("Choose the last day, or click the same day again"))
                return
            first, last = sorted((anchor, day))
            label = first.strftime("%x") if first == last else f"{first:%x} – {last:%x}"
            self._apply_date_filter(label, date_range=(first, last))

        def draw() -> None:
            day_buttons.clear()
            while child := grid.get_first_child():
                grid.remove(child)
            month_label.set_label(month.strftime("%B %Y"))
            previous.set_sensitive(month > first_month)
            following.set_sensitive(month < last_month)
            monday = date(2024, 1, 1)
            for index in range(7):
                caption = (monday + timedelta(days=index)).strftime("%a")
                grid.attach(Gtk.Label(label=caption), index, 0, 1, 1)
            for day_number in range(1, monthrange(month.year, month.month)[1] + 1):
                day = month.replace(day=day_number)
                index = month.weekday() + day_number - 1
                button = Gtk.Button(label=str(day_number), sensitive=day in available)
                button.set_tooltip_text(day.strftime("%x"))
                button.get_style_context().add_provider(colors, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
                day_buttons[day] = button
                if day in available:
                    motion = Gtk.EventControllerMotion()
                    motion.connect("enter", lambda _motion, _x, _y, day=day: highlight(day))
                    motion.connect("leave", lambda _motion: highlight())
                    button.add_controller(motion)
                button.connect("clicked", choose, day)
                grid.attach(button, index % 7, 1 + index // 7, 1, 1)
            highlight()

        def move(_button: Gtk.Button, direction: int) -> None:
            nonlocal month
            boundary = first_month if direction < 0 else last_month
            if month == boundary:
                return
            offset = -1 if direction < 0 else monthrange(month.year, month.month)[1]
            month = (month + timedelta(days=offset)).replace(day=1)
            draw()

        previous.connect("clicked", move, -1)
        following.connect("clicked", move, 1)
        draw()

    def _apply_date_filter(
        self, label: str, *, recent_days: int | None = None,
        date_range: tuple[date, date] | None = None,
    ) -> None:
        self._recent_days = recent_days
        self._date_range = date_range
        self.date_filter.set_label(label)
        self.date_filter.popdown()
        self._filters_changed()

    def _filters_changed(self, *_args: object) -> None:
        query = self.search.get_text().strip().casefold()
        state = self.filter_dropdown.get_selected()
        date_range = self._date_range
        if self._recent_days and (available := self._job_dates()):
            newest = max(available)
            date_range = (newest - timedelta(days=self._recent_days - 1), newest)
        ids = [
            str(job.job_id) for job in self.jobs
            if self._matches_job(job, query, state)
            and (date_range is None or (
                job.date is not None and date_range[0] <= job.date.date() <= date_range[1]
            ))
        ]
        selected = str(self.current_job.job_id) if self.current_job else None
        self._updating_job_model = True
        try:
            self.job_items.splice(0, self.job_items.get_n_items(), ids)
            if selected in ids:
                self.job_selection.set_selected(ids.index(selected))
        finally:
            self._updating_job_model = False
        self._job_selected()

    def _auto_refresh(self) -> bool:
        if self.get_mapped():
            self.refresh()
        return GLib.SOURCE_CONTINUE

    def _closing(self, _window: Gtk.Window) -> bool:
        if self._refresh_timer is not None:
            GLib.source_remove(self._refresh_timer)
            self._refresh_timer = None
        if self._preview_resize_source is not None:
            GLib.source_remove(self._preview_resize_source)
            self._preview_resize_source = None
        self._cancel_preview_scroll_restore()
        return False

    def _job_selected(self, *_args: object) -> None:
        if self._updating_job_model:
            return
        item = self.job_selection.get_selected_item()
        if item is None:
            self._selection_generation += 1
            self.current_job = None
            self.current_prepared = None
            self.detail_stack.set_visible_child_name("welcome")
            return
        job = self._jobs_by_id[int(item.get_string())]
        if (
            self.current_job is not None
            and self.current_job.job_id == job.job_id
            and self.current_job.state == job.state
            and self.current_job.preserved == job.preserved
            and self.current_prepared is not None
            and self.current_prepared.preview_kind != "unavailable"
        ):
            self.current_job = job
            return
        self._selection_generation += 1
        generation = self._selection_generation
        self.current_job = job
        self.current_prepared = None
        self.current_page = 1
        self._reset_preview_view()
        self.detail_title.set_text(job.title)
        preserved = _("yes") if job.preserved is True else _("no") if job.preserved is False else _("unknown")
        size = f"{job.size_kib} KiB" if job.size_kib is not None else _("unknown size")
        self.detail_meta.set_text(
            _("Job #{job_id} · {state} · {printer} · {user}\n"
              "Created {created} · CUPS retention flag: {preserved} · {size}").format(
                job_id=job.job_id,
                state=_(job.state_label),
                printer=job.printer,
                user=job.user,
                created=_format_date(job.created_at),
                preserved=preserved,
                size=size,
            )
        )
        self.detail_stack.set_visible_child_name("details")
        self.preview_loading_label.set_text(_("Retrieving the retained file…"))
        self.preview_stack.set_visible_child_name("loading")
        self._set_page_navigation_visible(False)
        self.reprint_button.set_sensitive(False)
        self.export_button.set_sensitive(False)
        self.delete_button.set_sensitive(True)

        cached = self._prepared_cache.get(job.job_id)
        if cached is not None:
            self._prepared(job, cached, generation)
            return
        self.runner.submit(
            lambda: self.service.retrieve_job(job),
            lambda prepared: self._prepared(job, prepared, generation),
            lambda error: self._prepare_failed(job, error, generation),
        )

    def _prepared(self, job: PrintJob, prepared: PreparedJob, generation: int) -> None:
        self._prepared_cache[job.job_id] = prepared
        if generation != self._selection_generation or self.current_job != job:
            return
        self.current_prepared = prepared
        self.reprint_button.set_sensitive(job.can_restart)
        self.export_button.set_sensitive(prepared.export_path is not None)
        self._display_prepared(prepared)

    def _prepare_failed(self, job: PrintJob, error: BaseException, generation: int) -> None:
        unavailable = PreparedJob(job, (), None, None, "unavailable")
        if generation != self._selection_generation or self.current_job != job:
            return
        self.current_prepared = unavailable
        self.reprint_button.set_sensitive(job.can_restart)
        self.preview_status.set_title(_("Could not access the retained file"))
        self.preview_status.set_description(str(error))
        self.preview_status.set_icon_name("pycups-dialog-warning-symbolic")
        self.preview_stack.set_visible_child_name("status")

    def _display_prepared(self, prepared: PreparedJob) -> None:
        self._set_page_navigation_visible(False)
        if prepared.preview_kind == "pdf" and prepared.printable_path and prepared.total_pages:
            self._set_page_navigation_visible(True)
            self._show_pdf_page(1)
        elif prepared.preview_kind == "image" and prepared.printable_path:
            self._show_visual_preview(prepared.printable_path)
        elif prepared.preview_kind == "text" and prepared.printable_path:
            self.preview_controls.set_visible(False)
            with prepared.printable_path.open("rb") as stream:
                data = stream.read(262_144)
            text = data.decode("utf-8", errors="replace")
            if prepared.printable_path.stat().st_size > len(data):
                text += "\n\n[Preview truncated at 256 KiB]"
            self.text_buffer.set_text(text)
            self.preview_stack.set_visible_child_name("text")
        elif prepared.preview_kind == "postscript":
            if self.preferences.load().auto_convert_postscript:
                self._convert_postscript(prepared)
            else:
                self._show_postscript_prompt()
        else:
            self.preview_controls.set_visible(False)
            descriptions = {
                "raw": _("The retained format can be reprinted, but this version cannot render it safely."),
                "mixed": _("This multi-document job contains mixed formats and has no combined preview."),
                "unavailable": _("CUPS no longer has the spool file. Metadata remains visible."),
            }
            self.preview_status.set_title(_("Preview unavailable"))
            self.preview_status.set_description(
                descriptions.get(prepared.preview_kind, _("No preview is available for this job."))
            )
            self.preview_status.set_icon_name("pycups-document-print-symbolic")
            self.preview_stack.set_visible_child_name("status")

    def _show_postscript_prompt(self, error: BaseException | None = None) -> None:
        self.preview_controls.set_visible(False)
        self._set_page_navigation_visible(False)
        self.postscript_convert_button.set_sensitive(True)
        if error is None:
            self.postscript_status.set_title(_("PostScript preview"))
            self.postscript_status.set_description(
                _(
                    "Convert this retained PostScript job to a temporary PDF to preview it. "
                    "The original spool file is not changed."
                )
            )
            self.postscript_status.set_icon_name("pycups-document-print-preview-symbolic")
        else:
            self.postscript_status.set_title(_("Could not convert this PostScript job"))
            self.postscript_status.set_description(
                GLib.markup_escape_text(str(error))
            )
            self.postscript_status.set_icon_name("pycups-dialog-warning-symbolic")
        self.preview_stack.set_visible_child_name("postscript")

    def _convert_current_postscript(self, _button: Gtk.Button) -> None:
        prepared = self.current_prepared
        if prepared is not None and prepared.preview_kind == "postscript":
            self._convert_postscript(prepared)

    def _convert_postscript(self, prepared: PreparedJob) -> None:
        if self.service is None or prepared.preview_kind != "postscript":
            return
        job_id = prepared.job.job_id
        if job_id in self._postscript_conversions:
            self.preview_loading_label.set_text(_("Converting PostScript to PDF…"))
            self.preview_stack.set_visible_child_name("loading")
            return
        self._postscript_conversions.add(job_id)
        self.postscript_convert_button.set_sensitive(False)
        self.preview_controls.set_visible(False)
        self.preview_loading_label.set_text(_("Converting PostScript to PDF…"))
        self.preview_stack.set_visible_child_name("loading")
        self.runner.submit(
            lambda: self.service.convert_postscript(prepared),
            lambda converted: self._postscript_converted(converted, job_id),
            lambda error: self._postscript_conversion_failed(error, job_id),
        )

    def _postscript_converted(
        self,
        converted: PreparedJob,
        job_id: int,
    ) -> None:
        self._postscript_conversions.discard(job_id)
        self._prepared_cache[job_id] = converted
        if (
            self.current_job is None
            or self.current_job.job_id != job_id
        ):
            return
        self.current_prepared = converted
        self.export_button.set_sensitive(converted.export_path is not None)
        self.reprint_button.set_sensitive(converted.job.can_restart)
        self._display_prepared(converted)

    def _postscript_conversion_failed(
        self,
        error: BaseException,
        job_id: int,
    ) -> None:
        self._postscript_conversions.discard(job_id)
        if (
            self.current_job is None
            or self.current_job.job_id != job_id
        ):
            return
        self._show_postscript_prompt(error)

    def _preview_preferences_changed(self, auto_convert_postscript: bool) -> None:
        prepared = self.current_prepared
        if (
            auto_convert_postscript
            and prepared is not None
            and prepared.preview_kind == "postscript"
        ):
            self._convert_postscript(prepared)

    def _set_page_navigation_visible(self, visible: bool) -> None:
        self.page_separator.set_visible(visible)
        self.page_controls.set_visible(visible)

    def _show_pdf_page(self, page: int) -> None:
        prepared = self.current_prepared
        if not prepared or not prepared.printable_path or not prepared.total_pages:
            return
        page = max(1, min(page, prepared.total_pages))
        self.current_page = page
        self.page_label.set_text(
            _("Page {page} of {total}").format(page=page, total=prepared.total_pages)
        )
        self.previous_page.set_sensitive(page > 1)
        self.next_page.set_sensitive(page < prepared.total_pages)
        self.preview_loading_label.set_text(_("Rendering PDF preview…"))
        self.preview_stack.set_visible_child_name("loading")
        generation = self._selection_generation
        job_id = prepared.job.job_id
        self.runner.submit(
            lambda: render_pdf_page(prepared.printable_path, page, self.service.store),
            lambda path: self._pdf_rendered(path, page, job_id, generation),
            lambda error: self._pdf_render_failed(error, job_id, generation),
        )

    def _pdf_rendered(self, path: Path, page: int, job_id: int, generation: int) -> None:
        if (
            generation != self._selection_generation
            or self.current_job is None
            or self.current_job.job_id != job_id
            or self.current_page != page
        ):
            return
        self._show_visual_preview(path)

    def _pdf_render_failed(self, error: BaseException, job_id: int, generation: int) -> None:
        if (
            generation != self._selection_generation
            or self.current_job is None
            or self.current_job.job_id != job_id
        ):
            return
        self.preview_status.set_title(_("Could not render this PDF"))
        self.preview_status.set_description(str(error))
        self.preview_status.set_icon_name("pycups-dialog-warning-symbolic")
        self.preview_controls.set_visible(False)
        self.preview_stack.set_visible_child_name("status")

    def _reset_preview_view(self) -> None:
        self._cancel_preview_scroll_restore()
        self._preview_source_pixbuf = None
        self._preview_rotated_pixbuf = None
        self._preview_rotation = 0
        self._preview_zoom_percent = 100.0
        self._preview_fit = True
        self.preview_picture.set_content_width(1)
        self.preview_picture.set_content_height(1)
        self.preview_picture.queue_draw()
        self.preview_controls.set_visible(False)
        self._update_zoom_control(100.0)

    def _show_visual_preview(self, path: Path) -> None:
        try:
            source = GdkPixbuf.Pixbuf.new_from_file(str(path))
        except Exception as error:
            self.preview_status.set_title(_("Could not render this preview"))
            self.preview_status.set_description(str(error))
            self.preview_status.set_icon_name("pycups-dialog-warning-symbolic")
            self.preview_controls.set_visible(False)
            self.preview_stack.set_visible_child_name("status")
            return
        self._preview_source_pixbuf = source
        self._preview_rotated_pixbuf = None
        self._apply_preview_transform()
        self.preview_controls.set_visible(True)
        self.preview_stack.set_visible_child_name("picture")

    def _rotated_preview(self) -> GdkPixbuf.Pixbuf | None:
        source = self._preview_source_pixbuf
        if source is None:
            return None
        if self._preview_rotated_pixbuf is not None:
            return self._preview_rotated_pixbuf
        rotations = {
            90: GdkPixbuf.PixbufRotation.CLOCKWISE,
            180: GdkPixbuf.PixbufRotation.UPSIDEDOWN,
            270: GdkPixbuf.PixbufRotation.COUNTERCLOCKWISE,
        }
        rotation = rotations.get(self._preview_rotation)
        rotated = source if rotation is None else source.rotate_simple(rotation)
        self._preview_rotated_pixbuf = rotated or source
        return self._preview_rotated_pixbuf

    def _apply_preview_transform(self) -> bool:
        pixbuf = self._rotated_preview()
        if pixbuf is None:
            return GLib.SOURCE_REMOVE
        center = self._preview_scroll_center()
        if self._preview_fit:
            self._preview_zoom_percent = fit_zoom_percent(
                pixbuf.get_width(),
                pixbuf.get_height(),
                self._preview_viewport_size[0],
                self._preview_viewport_size[1],
            )
        width, height = zoomed_dimensions(
            pixbuf.get_width(),
            pixbuf.get_height(),
            self._preview_zoom_percent,
        )
        self.preview_picture.set_content_width(width)
        self.preview_picture.set_content_height(height)
        self.preview_picture.queue_draw()
        self._update_zoom_control(self._preview_zoom_percent)
        self._queue_preview_scroll_center_restore(center)
        return GLib.SOURCE_REMOVE

    def _draw_preview(
        self,
        _area: Gtk.DrawingArea,
        context: object,
        width: int,
        height: int,
    ) -> None:
        pixbuf = self._rotated_preview()
        if pixbuf is None or width <= 0 or height <= 0:
            return
        context.save()
        context.scale(
            width / pixbuf.get_width(),
            height / pixbuf.get_height(),
        )
        Gdk.cairo_set_source_pixbuf(context, pixbuf, 0, 0)
        context.paint()
        context.restore()

    def _update_zoom_control(self, percent: float) -> None:
        self._preview_zoom_updating = True
        self.preview_zoom.set_value(round(percent))
        self._preview_zoom_updating = False

    def _preview_zoom_changed(self, _spin: Gtk.SpinButton) -> None:
        if self._preview_zoom_updating or self._preview_source_pixbuf is None:
            return
        self._preview_fit = False
        self._preview_zoom_percent = self.preview_zoom.get_value()
        self._apply_preview_transform()

    def _step_preview_zoom(self, steps: int) -> None:
        if self._preview_source_pixbuf is None:
            return
        self._preview_fit = False
        self._preview_zoom_percent = stepped_zoom(self._preview_zoom_percent, steps)
        self._apply_preview_transform()

    def _preview_scrolled(
        self,
        _controller: Gtk.EventControllerScroll,
        _delta_x: float,
        delta_y: float,
    ) -> bool:
        if self._preview_source_pixbuf is None or delta_y == 0:
            return False
        self._step_preview_zoom(1 if delta_y < 0 else -1)
        return True

    def _fit_preview(self) -> None:
        if self._preview_source_pixbuf is None:
            return
        self._preview_fit = True
        self._apply_preview_transform()

    def _set_actual_preview_size(self) -> None:
        if self._preview_source_pixbuf is None:
            return
        self._preview_fit = False
        self._preview_zoom_percent = 100.0
        self._apply_preview_transform()

    def _rotate_preview(self, degrees: int) -> None:
        if self._preview_source_pixbuf is None:
            return
        self._preview_rotation = normalize_rotation(self._preview_rotation + degrees)
        self._preview_rotated_pixbuf = None
        self._apply_preview_transform()

    def _preview_view_resized(
        self,
        _observer: Gtk.DrawingArea,
        width: int,
        height: int,
    ) -> None:
        self._preview_viewport_size = (width, height)
        if (
            not self._preview_fit
            or self._preview_source_pixbuf is None
            or self._preview_resize_source is not None
        ):
            return
        self._preview_resize_source = GLib.idle_add(self._fit_preview_after_resize)

    def _fit_preview_after_resize(self) -> bool:
        self._preview_resize_source = None
        if self._preview_fit:
            self._apply_preview_transform()
        return GLib.SOURCE_REMOVE

    def _preview_scroll_center(self) -> tuple[float, float]:
        horizontal = self.preview_scroller.get_hadjustment()
        vertical = self.preview_scroller.get_vadjustment()
        return (
            (horizontal.get_value() + horizontal.get_page_size() / 2)
            / max(1.0, horizontal.get_upper()),
            (vertical.get_value() + vertical.get_page_size() / 2)
            / max(1.0, vertical.get_upper()),
        )

    def _cancel_preview_scroll_restore(self) -> None:
        if self._preview_scroll_restore_source is None:
            return
        GLib.source_remove(self._preview_scroll_restore_source)
        self._preview_scroll_restore_source = None

    def _queue_preview_scroll_center_restore(
        self,
        center: tuple[float, float],
    ) -> None:
        self._cancel_preview_scroll_restore()
        self._preview_scroll_restore_source = GLib.idle_add(
            self._restore_preview_scroll_center,
            center,
        )

    def _restore_preview_scroll_center(self, center: tuple[float, float]) -> bool:
        self._preview_scroll_restore_source = None
        for adjustment, position in zip(
            (
                self.preview_scroller.get_hadjustment(),
                self.preview_scroller.get_vadjustment(),
            ),
            center,
        ):
            value = position * adjustment.get_upper() - adjustment.get_page_size() / 2
            maximum = max(adjustment.get_lower(), adjustment.get_upper() - adjustment.get_page_size())
            adjustment.set_value(max(adjustment.get_lower(), min(maximum, value)))
        return GLib.SOURCE_REMOVE

    def _preview_drag_begin(
        self,
        _gesture: Gtk.GestureDrag,
        _start_x: float,
        _start_y: float,
    ) -> None:
        # A queued zoom/rotation center restore must not compete with a drag
        # the user has already started.
        self._cancel_preview_scroll_restore()
        self._preview_drag_start = (
            self.preview_scroller.get_hadjustment().get_value(),
            self.preview_scroller.get_vadjustment().get_value(),
        )
        self.preview_scroller.set_cursor_from_name("grabbing")

    def _preview_drag_update(
        self,
        _gesture: Gtk.GestureDrag,
        offset_x: float,
        offset_y: float,
    ) -> None:
        horizontal = self.preview_scroller.get_hadjustment()
        vertical = self.preview_scroller.get_vadjustment()
        horizontal.set_value(self._preview_drag_start[0] - offset_x)
        vertical.set_value(self._preview_drag_start[1] - offset_y)

    def _preview_drag_end(
        self,
        _gesture: Gtk.GestureDrag,
        _offset_x: float,
        _offset_y: float,
    ) -> None:
        self.preview_scroller.set_cursor_from_name("grab")

    def _open_reprint(self, _button: Gtk.Button) -> None:
        if self.current_prepared is None:
            return
        self.reprint_button.set_sensitive(False)
        self.runner.submit(
            self.service.list_reprint_destinations,
            self._printers_loaded,
            self._printers_failed,
        )

    def _printers_loaded(self, result: tuple[list[str], dict[str, object]]) -> None:
        self.reprint_button.set_sensitive(True)
        prepared = self.current_prepared
        if prepared is None:
            return
        printers, capabilities = result
        if prepared.job.printer not in printers:
            printers.insert(0, prepared.job.printer)
        dialog = ReprintDialog(
            prepared,
            printers,
            capabilities,
            self.service,
            self.runner,
            self._reprint_complete,
        )
        dialog.present(self)

    def _printers_failed(self, error: BaseException) -> None:
        self.reprint_button.set_sensitive(True)
        show_message(self, _("Could not list printers"), str(error))

    def _reprint_complete(self, result: ReprintResult) -> None:
        if result.restarted_original:
            message = _("Job #{job_id} was restarted with all pages.").format(job_id=result.job_id)
        else:
            message = _("New job #{job_id} was created for pages {pages}.").format(
                job_id=result.job_id, pages=result.page_description
            )
        self.toast_overlay.add_toast(Adw.Toast(title=message, timeout=6))
        self.refresh()

    def _export(self, _button: Gtk.Button) -> None:
        prepared = self.current_prepared
        if not prepared or not prepared.export_path:
            return
        source = prepared.export_path
        name = _safe_export_name(prepared.job.title, source.suffix)
        dialog = Gtk.FileDialog(title=_("Export retained document"), initial_name=name)

        def chosen(source_dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
            try:
                file = source_dialog.save_finish(result)
            except Exception:
                return
            destination = Path(file.get_path())
            self.runner.submit(
                lambda: self.service.export_original(prepared, destination),
                lambda path: self.toast_overlay.add_toast(
                    Adw.Toast(title=_("Exported to {name}").format(name=path.name), timeout=5)
                ),
                lambda error: show_message(self, _("Could not export this job"), str(error)),
            )

        dialog.save(self, None, chosen)

    def _confirm_delete(self, _button: Gtk.Button) -> None:
        job = self.current_job
        if job is None:
            return
        confirm(
            self,
            _("Delete job #{job_id}?").format(job_id=job.job_id),
            _("The retained file and its history metadata will be permanently purged from CUPS."),
            _("Delete"),
            lambda: self._delete_job(job),
        )

    def _delete_job(self, job: PrintJob) -> None:
        self.delete_button.set_sensitive(False)
        self.runner.submit(
            lambda: self.service.purge_job(job.job_id),
            lambda _result: self._deleted(job),
            lambda error: self._delete_failed(error),
        )

    def _deleted(self, job: PrintJob) -> None:
        self._prepared_cache.pop(job.job_id, None)
        self.toast_overlay.add_toast(
            Adw.Toast(title=_("Job #{job_id} deleted").format(job_id=job.job_id), timeout=5)
        )
        self.detail_stack.set_visible_child_name("welcome")
        self.refresh()

    def _delete_failed(self, error: BaseException) -> None:
        self.delete_button.set_sensitive(True)
        show_message(self, _("Could not delete this job"), str(error))

    def show_settings(self) -> None:
        if self.service is None:
            return
        if self.settings_window is None:
            application = self.get_application()
            wait_for_cups_restart = getattr(
                application,
                "wait_for_cups_restart",
            )
            self.settings_window = SettingsWindow(
                application,
                self.service,
                self.runner,
                self.preferences,
                self.refresh,
                self._preview_preferences_changed,
                wait_for_cups_restart,
            )
            self.settings_window.connect("close-request", self._settings_closed)
        self.settings_window.present()

    def set_cups_restart_in_progress(self, active: bool) -> None:
        self._cups_restart_in_progress = active
        if not active:
            self.refresh()

    def _settings_closed(self, _window: Gtk.Window) -> bool:
        self.settings_window = None
        return False

    def show_about(self) -> None:
        application = self.get_application()
        check_for_updates = getattr(application, "check_for_updates", None)
        show_about_dialog(self, check_for_updates, self.service)


def _format_date(value: datetime | None) -> str:
    if value is None:
        return _("unknown date")
    return value.strftime("%Y-%m-%d %H:%M")


def _safe_export_name(title: str, suffix: str) -> str:
    safe = "".join(character if character.isalnum() or character in " ._-" else "_" for character in title)
    safe = safe.strip(" .") or "print-job"
    if not suffix:
        suffix = ".bin"
    if not safe.lower().endswith(suffix.lower()):
        safe += suffix
    return safe
